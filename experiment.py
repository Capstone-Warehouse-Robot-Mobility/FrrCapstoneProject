"""Validated experiment settings and a backpressure mobility scheduler.

Each robot has at most one outstanding operation. The scheduler waits for a
free worker instead of dropping a scheduled move, so all requested moves run
and the achieved rate reflects generator capacity rather than silent misses.
The schedule is independent of routing convergence.
"""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import asdict, dataclass
import math
import os
import random
import threading
from itertools import islice
import time

# What each monitoring profile collects. BMP must also be configured on the routers.
BMP_PROFILES = ("bmp", "bmp_fdb", "full")
FDB_PROFILES = ("fdb", "bmp_fdb", "full")


def bmp_mirror_enabled():
    """BMP route mirroring, decoded after the run, so it needs deferred BMP decoding.

    Set CAPSTONE_NO_MIRROR=1 for a comparison run that measures mirroring's own cost.
    """
    return os.environ.get('CAPSTONE_DEFER_BMP') == '1' and os.environ.get('CAPSTONE_NO_MIRROR') != '1'


@dataclass(frozen=True)
class Experiment:
    robots: int = 8
    active: int = 8
    leaves: int = 4
    spines: int = 2
    cycles: int = 5
    interval: float = 10.0
    pattern: str = "burst"
    deadline: float = 2.0
    recovery: float = 15.0
    route_budget_ms: float = 250.0
    seed: int = 1
    profile: str = "full"
    capture: bool = True
    mobility: str = "prewired"
    # Prewired only. "bbm": break before make (old port off, then new port on).
    # "mbb": make before break (handover.py): new port on, old port off mbb_hold s later.
    handover: str = "bbm"
    mbb_hold: float = 1.0
    # The controller pings every moving robot every 20 ms (reachability.json).
    probe: bool = False
    # Multi-plane EVPN: the spines and robot leaves are split into this many independent
    # EVPN fabrics (benchmark_topology.plane_of). Each robot belongs to one plane and only
    # moves between that plane's leaves; the controller has one leg per plane.
    planes: int = 1

    @classmethod
    def parse(cls, value):
        if not isinstance(value, dict):
            raise ValueError("Experiment must be a JSON object")
        unknown = set(value) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError("Unknown settings: " + ', '.join(sorted(unknown)))
        result = cls(**value)
        for name, low, high in (("robots", 1, 4096), ("active", 1, result.robots),
                                ("leaves", 2, 40), ("spines", 1, 20), ("cycles", 1, 1000), ("seed", 0, 2**31-1)):
            v = getattr(result, name)
            if type(v) is not int or not low <= v <= high:
                raise ValueError(f"{name} must be an integer between {low} and {high}")
        for name, low, high in (("interval", .1, 3600), ("deadline", .01, 3600),
                                ("recovery", 1, 3600), ("route_budget_ms", .1, 3600000)):
            v = getattr(result, name)
            if type(v) not in (float, int) or not math.isfinite(v) or not low <= v <= high:
                raise ValueError(f"{name} must be between {low} and {high} seconds")
        if result.active * result.cycles > 100000:
            raise ValueError("Limit each experiment to 100,000 scheduled moves")
        if result.pattern not in ("staggered", "burst"):
            raise ValueError("pattern must be staggered or burst")
        if result.profile not in ("reference", "bmp", "fdb", "bmp_fdb", "state", "full"):
            raise ValueError("profile must be reference, bmp, fdb, bmp_fdb, state or full")
        if result.mobility not in ("prewired", "namespace"):
            raise ValueError("mobility must be prewired or namespace")
        if type(result.capture) is not bool:
            raise ValueError("capture must be a boolean")
        if result.handover not in ("bbm", "mbb"):
            raise ValueError("handover must be bbm or mbb")
        if result.handover == "mbb" and result.mobility != "prewired":
            raise ValueError("handover mbb needs prewired mobility")
        if type(result.mbb_hold) not in (float, int) or not math.isfinite(result.mbb_hold) or not 0 <= result.mbb_hold <= 60:
            raise ValueError("mbb_hold must be between 0 and 60 seconds")
        if type(result.probe) is not bool:
            raise ValueError("probe must be a boolean")
        if type(result.planes) is not int or not 1 <= result.planes <= 20:
            raise ValueError("planes must be an integer between 1 and 20")
        if result.planes > 1:
            if result.leaves % result.planes or result.spines % result.planes:
                raise ValueError("leaves and spines must divide evenly into planes")
            if result.leaves // result.planes < 2:
                raise ValueError("each plane needs at least 2 leaves for robots to move")
            if result.mobility != "prewired":
                raise ValueError("planes need prewired mobility")
        return result

    def as_dict(self):
        return asdict(self)

    def schedule(self, hosts):
        selected = random.Random(self.seed).sample(sorted(hosts), self.active)
        for cycle in range(self.cycles):
            for index, host in enumerate(selected):
                offset = index * self.interval / self.active if self.pattern == 'staggered' else 0
                yield cycle * self.interval + offset, host


def run_schedule(settings, hosts, move, record, clock=time.monotonic, sleep=time.sleep):
    """Run blocking move(host, id, scheduled_time) calls with bounded workers."""
    start = clock()
    if settings.pattern == 'burst':
        # A burst is a coordinated group, not sequential dispatch through busy
        # hosts. Finish moving the previous group before reusing those robots.
        # This does not wait for routing convergence.
        events = iter(enumerate(settings.schedule(hosts), 1))
        errors = []
        with ThreadPoolExecutor(max_workers=settings.active) as pool:
            while True:
                group = list(islice(events, settings.active))
                if not group:
                    break
                scheduled = start + group[0][1][0]
                sleep(max(0, scheduled - clock()))
                gate = threading.Barrier(len(group) + 1)
                def launch(host, move_id, due, barrier):
                    barrier.wait(timeout=15)
                    return move(host, move_id, due)
                futures = [pool.submit(launch, host, move_id, start + offset, gate)
                           for move_id, (offset, host) in group]
                try:
                    gate.wait(timeout=15)
                except threading.BrokenBarrierError:
                    gate.abort()
                    raise RuntimeError('Could not ready all workers for simultaneous burst')
                wait(futures)
                for future in futures:
                    try:
                        future.result()
                    except Exception as error:
                        errors.append(error)
        if errors:
            raise errors[0]
        return start
    # Keep one ready event per host; busy hosts cannot block ready hosts.
    from collections import deque
    import heapq
    per_host = {}
    for move_id, (offset, host) in enumerate(settings.schedule(hosts), 1):
        per_host.setdefault(host, deque()).append((start + offset, move_id, host))
    ready = [events.popleft() for events in per_host.values()]
    heapq.heapify(ready)
    busy, errors = {}, []
    workers = min(settings.active, 64)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while ready or busy:
            for future in list(busy):
                if future.done():
                    host = busy.pop(future)
                    try:
                        future.result()
                    except Exception as error:
                        errors.append(error)
                    if per_host[host]: heapq.heappush(ready, per_host[host].popleft())
            if ready and len(busy) < workers:
                due, move_id, host = ready[0]
                delay = max(0, due-clock())
                if delay:
                    if busy: wait(busy, timeout=delay, return_when=FIRST_COMPLETED)
                    else: sleep(delay)
                    continue
                heapq.heappop(ready)
                busy[pool.submit(move, host, move_id, due)] = host
            elif busy:
                wait(busy, return_when=FIRST_COMPLETED)
        if errors: raise errors[0]
    return start
