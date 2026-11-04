"""Validated experiment settings and a backpressure mobility scheduler.

Each robot has at most one outstanding operation. The scheduler waits for a
free worker instead of dropping a scheduled move, so all requested moves run
and the achieved rate reflects generator capacity rather than silent misses.
The schedule is independent of routing convergence.
"""
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass
import math
import random
import time


@dataclass(frozen=True)
class Experiment:
    robots: int = 8
    active: int = 8
    leaves: int = 4
    cycles: int = 5
    interval: float = 10.0
    pattern: str = "staggered"
    deadline: float = 2.0
    recovery: float = 15.0
    seed: int = 1
    profile: str = "full"
    capture: bool = True

    @classmethod
    def parse(cls, value):
        if not isinstance(value, dict):
            raise ValueError("Experiment must be a JSON object")
        unknown = set(value) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError("Unknown settings: " + ', '.join(sorted(unknown)))
        result = cls(**value)
        for name, low, high in (("robots", 1, 4096), ("active", 1, result.robots),
                                ("leaves", 2, 16), ("cycles", 1, 1000), ("seed", 0, 2**31-1)):
            v = getattr(result, name)
            if type(v) is not int or not low <= v <= high:
                raise ValueError(f"{name} must be an integer between {low} and {high}")
        for name, low, high in (("interval", .1, 3600), ("deadline", .01, 3600),
                                ("recovery", 1, 3600)):
            v = getattr(result, name)
            if type(v) not in (float, int) or not math.isfinite(v) or not low <= v <= high:
                raise ValueError(f"{name} must be between {low} and {high} seconds")
        if result.active * result.cycles > 100000:
            raise ValueError("Limit each experiment to 100,000 scheduled moves")
        if result.pattern not in ("staggered", "burst"):
            raise ValueError("pattern must be staggered or burst")
        if result.profile not in ("reference", "bmp", "fdb", "state", "full"):
            raise ValueError("profile must be reference, bmp, fdb, state or full")
        if type(result.capture) is not bool:
            raise ValueError("capture must be a boolean")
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
    busy = {}
    futures = []
    workers = min(settings.active, 64)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for move_id, (offset, host) in enumerate(settings.schedule(hosts), 1):
            scheduled = start + offset
            sleep(max(0, scheduled - clock()))
            busy = {h: f for h, f in busy.items() if not f.done()}
            fields = dict(host=host, move_id=move_id, scheduled_monotonic=scheduled)
            while host in busy or len(busy) >= workers:
                sleep(.001)
                busy = {h: f for h, f in busy.items() if not f.done()}
            future = pool.submit(move, host, move_id, scheduled)
            busy[host] = future
            futures.append(future)
        wait(futures)
        # Surface infrastructure errors after allowing in-flight operations to finish.
        for future in futures:
            future.result()
    return start
