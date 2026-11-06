"""Bounded collection of kernel FDB events and FRR MAC/DAD snapshots.

The test owns the namespaces. Collection runs outside the move path, and a
single writer saves records and sends UI batches. No debug configuration or
packet probes are used here. FRR queries are serialized and rate limited.
"""

from collections import deque
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import urllib.request
import uuid

from bgp_decode import route_key
from experiment import BMP_PROFILES, FDB_PROFILES
from experiment_results import Assessment, CsvOutputs, save_results
from router_observer import process_sample


class FdbHistory:
    """Recognize remote-VTEP returns in one table context, never across gaps.

    Linux emits both VXLAN destination records and bridge records for a MAC.
    Records without a destination remain useful events, but cannot identify a
    remote location. In particular, a VXLAN interface name is not a VTEP.
    """

    def __init__(self):
        self.entries = {}

    def clear(self, observer):
        self.entries = {key: value for key, value in self.entries.items() if key[0] != observer}

    def update(self, record):
        location = record.get("remote_vtep")
        if record["operation"] == "delete" or not location:
            return False  # A bridge/flag notification supplies no new remote location.
        key = tuple(record.get(k) for k in
                    ("observer", "mac", "ifindex", "master", "vlan", "vni"))
        key += (record.get("flags", 0) & 6,)  # Keep self/master contexts separate.
        history = self.entries.setdefault(key, deque(maxlen=3))
        if history and history[-1] == location:
            return False
        history.append(location)
        return len(history) == 3 and history[0] == history[2] and history[0] != history[1]


def selected_entry(raw, key):
    """Single-MAC JSON is keyed by MAC; single-IP JSON is a flat object."""
    if not isinstance(raw, dict):
        raise ValueError("FRR returned a non-object JSON value")
    entry = raw.get(key, raw)
    if not entry:
        return {"availability": "unknown", "detail": "Empty reply: entry or EVPN/VNI unavailable"}
    if not isinstance(entry, dict) or "type" not in entry:
        raise ValueError("Unexpected FRR entry schema")
    return dict(entry, availability="available")


def selected_bgp(raw):
    """Extract the per-VNI overall best path, never an arbitrary candidate."""
    paths = []
    def walk(value):
        if isinstance(value, list):
            for item in value: walk(item)
        elif isinstance(value, dict):
            best = value.get('bestpath')
            if best is True or isinstance(best, dict) and best.get('overall') is True:
                paths.append(value)
            else:
                for item in value.values(): walk(item)
    walk(raw.get('paths', []))
    if len(paths) != 1:
        return dict(availability='unknown')
    path = paths[0]
    return dict(availability='available', local=path.get('sourced') is True,
                nexthops=[n.get('ip') for n in path.get('nexthops', [])])


class EvpnMonitor:
    def __init__(self, tgen, leaves, post, url, experiment=None, spines=None):
        self.tgen, self.post, self.url = tgen, post, url
        self.experiment = experiment
        self.profile = experiment.profile if experiment else 'full'
        self.collect_fdb = self.profile in FDB_PROFILES
        self.collect_state = self.profile in ('state', 'full')
        self.collect_bmp = self.profile in BMP_PROFILES
        hosts = {host: dict(host=host, ip=addr[0].split('/')[0], mac=addr[1], vni=spec['l2vni'], home_leaf=leaf)
                 for leaf, spec in leaves.items() for host, addr in spec['hosts'].items()}
        names = os.environ.get("EVPN_MONITOR_HOSTS", ','.join(h for h in hosts if h != 'controller')).split(',')
        observers = os.environ.get("EVPN_MONITOR_LEAVES", ','.join(n for n, s in leaves.items() if s['l2vni'] == 1000)).split(',')
        self.hosts = [hosts[name.strip()] for name in names]
        self.by_mac = {h['mac']: h for h in self.hosts}
        self.by_ip = {h['ip']: h for h in self.hosts}
        self.observers = list(dict.fromkeys(name.strip() for name in observers))
        if any(name not in leaves for name in self.observers):
            raise ValueError("EVPN_MONITOR_LEAVES must name lab leaves")
        self.enabled = os.environ.get("ENABLE_EVPN_MONITOR", "true").lower() == "true"
        self.run_id = uuid.uuid4().hex[:12]
        self.started = time.monotonic()
        self.started_utc = time.time()
        self.path = Path(os.environ.get("EVPN_MONITOR_OUTPUT", "/tmp/capstone-monitor")) / self.run_id
        self.path.mkdir(parents=True)
        self.bmp_observers = self.observers + list(spines or {})
        binary = str(Path(next(iter(tgen.routers().values())).daemondir) / 'bgpd')
        build = subprocess.run([binary, '--version'], capture_output=True, text=True, timeout=5).stdout
        self.meta = dict(run_id=self.run_id, hosts=self.hosts, observers=self.observers,
                         started_monotonic=self.started, started_utc=self.started_utc,
                         schema_version=2, output=str(self.path), interval_seconds=5,
                         commands_per_second=2 if self.collect_state else 0,
                         log_utc_offset_seconds=datetime.now().astimezone().utcoffset().total_seconds(), enabled=self.enabled,
                         kernel=os.uname().release, experiment=experiment.as_dict() if experiment else {},
                         profile=self.profile, build=build, coverage_build='--enable-gcov' in build,
                         vteps={n: s['lo'] for n, s in leaves.items()}, bmp_observers=self.bmp_observers,
                         state_coverage='BMP Loc-RIB events for the verdict; vtysh state sampling disabled; kernel FDB collected as a secondary signal',
                         bmp_timestamp_precision_seconds=1, overhead_qualified=False)
        (self.path / 'run.json').write_text(json.dumps(self.meta, indent=2))
        self.queue = queue.Queue(maxsize=8192)
        self.stop_event = threading.Event()
        self.writer_stop = threading.Event()
        self.children = []
        self.readers = []
        self.history = FdbHistory()
        self.lock = threading.Lock()
        self.lost = 0
        self.gaps = 0
        self.sequence = 0
        self.move_number = 0
        self.next_query = 0
        self.extra_children = []
        self.extra_readers = []
        self.bmp_routes = {}
        self.bmp_ready = set()
        self.listeners_stopping = False
        self.sample_cursor = 0
        self.resource_previous = None
        self.assessment = Assessment(self.meta)
        self.writer = threading.Thread(target=self._write, daemon=True)
        self.worker = threading.Thread(target=self._collect, daemon=True)

    def start(self):
        self.post(dict(action='MONITOR_START', **self.meta))
        self.writer.start()
        self.worker.start()

    def write_meta(self):
        (self.path / 'run.json').write_text(json.dumps(self.meta, indent=2))

    def record(self, kind, **fields):
        now = fields.pop('monotonic', time.monotonic())
        with self.lock:
            self.sequence += 1
            if kind == 'health' and fields.get('status') in ('gap', 'error'):
                self.gaps += 1
            record = dict(kind=kind, run_id=self.run_id, sequence=self.sequence,
                          monotonic=now, elapsed=now-self.started,
                          utc=datetime.now(timezone.utc).isoformat(), gaps_total=self.gaps, **fields)
            try:
                self.queue.put_nowait(record)
            except queue.Full:
                self.lost += 1
                self.history.entries.clear()

    def move_callback(self, moves, move_id=None, scheduled=None):
        if move_id is None:
            self.move_number += 1
            move_id = self.move_number
        tracked = {h['host']: h for h in self.hosts}

        def callback(host, phase, error=None, monotonic=None):
            if host in tracked:
                old, new = moves[host]
                self.record('move', **tracked[host], move_id=move_id, phase=phase,
                            old_leaf=old, new_leaf=new, error=error, scheduled_monotonic=scheduled,
                            **({"monotonic": monotonic} if monotonic is not None else {}))
        return callback

    def route_sample(self, event):
        self.record('routes', metrics=event['metrics'])

    def _write(self):
        """Keep file/HTTP latency off the listener and movement threads."""
        csv = CsvOutputs(self.path)
        next_results = 0
        try:
            with (self.path / 'observations.jsonl').open('w') as stream:
                while not self.writer_stop.is_set() or not self.queue.empty():
                    batch = []
                    until = time.monotonic() + 0.5
                    while len(batch) < 512 and time.monotonic() < until:
                        try:
                            batch.append(self.queue.get(timeout=max(0.001, until-time.monotonic())))
                        except queue.Empty:
                            break
                    with self.lock:
                        lost, self.lost = self.lost, 0
                    if lost:
                        self.record('health', status='gap', detail='Collector queue overflow', lost=lost)
                    for record in batch:
                        stream.write(json.dumps(record) + '\n')
                        csv.write(record)
                        self.assessment.ingest(record)
                    stream.flush()
                    csv.flush()
                    if time.monotonic() >= next_results:
                        save_results(self.path, self.assessment)
                        next_results = time.monotonic() + 2
                    if batch:
                        self.post(dict(action='MONITOR_BATCH', run_id=self.run_id, records=batch))
        except Exception as error:
            self.post(dict(action='MONITOR_ERROR', detail='Recording failed: ' + str(error)))
            self.stop_event.set()
        finally:
            csv.close()
            save_results(self.path, self.assessment, final=True)

    def _reader(self, observer, process):
        ready = False
        for line in process.stdout:
            try:
                event = json.loads(line)
                kind = event.pop('kind')
                stamp = event.pop('received_monotonic', event.pop('monotonic', time.monotonic()))
                event.pop('monotonic', None)
                event.pop('utc', None)
                if kind == 'fdb':
                    event['observer'] = observer
                    event['pipeline_lag_ms'] = max(0, (time.monotonic() - stamp) * 1000)
                    with self.lock:
                        returned = self.history.update(event)
                    self.record('fdb', monotonic=stamp, **event,
                                returned=bool(ready and not event['baseline'] and returned))
                else:
                    with self.lock:
                        if kind == 'gap':
                            self.history.clear(observer)
                    ready = kind == 'ready'
                    self.record('health', source='fdb', observer=observer, status=kind, **event)
            except Exception as error:
                self.record('health', source='fdb', observer=observer, status='gap', detail=str(error))
                with self.lock:
                    self.history.clear(observer)
        if not self.stop_event.is_set() and not self.listeners_stopping:
            self.record('health', source='fdb', observer=observer, status='gap', detail='FDB listener stopped')

    def _start_listeners(self):
        self.listeners_stopping = False
        script = str(Path(__file__).with_name('fdb_listener.py'))
        for observer in self.observers:
            process = self.tgen.net[observer].popen(
                [sys.executable, '-u', script] + (['--locations-only'] if self.profile == 'bmp_fdb' else [])
                + [h['mac'] for h in self.hosts],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            reader = threading.Thread(target=self._reader, args=(observer, process), daemon=True)
            self.children.append(process)
            self.readers.append(reader)
            reader.start()

    def _stop_listeners(self):
        self.listeners_stopping = True
        for process in self.children:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for reader in self.readers:
            reader.join(timeout=2)
        self.children.clear()
        self.readers.clear()
        with self.lock:
            self.history.entries.clear()

    def _extra_reader(self, observer, process):
        for line in process.stdout:
            try:
                event = json.loads(line)
                kind = event.pop('kind')
                stamp = event.pop('received_monotonic', event.pop('monotonic', time.monotonic()))
                event.pop('monotonic', None)
                event['observer'] = observer
                event['pipeline_lag_ms'] = max(0, (time.monotonic() - stamp) * 1000)
                host = self.by_mac.get(event.get('mac')) or self.by_ip.get(event.get('ip'))
                if host:
                    event['host'] = host['host']
                duplicate = False
                if event.get('source') == 'bmp':
                    with self.lock:
                        if kind == 'health':
                            if event['status'] == 'ready':
                                self.bmp_ready.add(observer)
                            elif event['status'] in ('gap', 'error'):
                                self.bmp_ready.discard(observer)
                                self.bmp_routes[observer] = {}
                        elif kind == 'rt2':
                            table = self.bmp_routes.setdefault(observer, {})
                            key = route_key(event)
                            if event['operation'] == 'withdraw':
                                table.pop(key, None)
                            else:
                                previous = table.get(key)
                                duplicate = (previous is not None
                                             and previous.get('next_hop') == event.get('next_hop')
                                             and previous.get('mobility_sequence') == event.get('mobility_sequence'))
                                if not duplicate:
                                    table[key] = event
                                if observer in self.bmp_ready and event.get('source_timestamp') is not None:
                                    event['delivery_lag_ms'] = round(
                                        ((stamp - self.started) - (event['source_timestamp'] - self.started_utc)) * 1000)
                    # Preserve received records for auditable RT-2 activity counts.
                self.record(kind, monotonic=stamp, **event)
            except (ValueError, KeyError) as error:
                self.record('health', source='bmp', observer=observer, status='gap', detail=str(error))
        if not self.stop_event.is_set():
            self.record('health', observer=observer, status='gap', detail='Telemetry observer stopped')

    def _start_extra(self, observer, script, arguments):
        process = self.tgen.net[observer].popen(
            [sys.executable, '-u', str(Path(__file__).with_name(script))] + arguments,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        reader = threading.Thread(target=self._extra_reader, args=(observer, process), daemon=True)
        self.extra_children.append(process)
        self.extra_readers.append(reader)
        reader.start()

    def _query(self, observer, command):
        if self.stop_event.wait(max(0, self.next_query-time.monotonic())):
            return None
        started = time.monotonic()
        process = self.tgen.net[observer].popen(
            ['vtysh', '-d', 'bgpd' if command.startswith('show bgp ') else 'zebra', '-c', command], stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)
        try:
            output, error = process.communicate(timeout=2)
            if process.returncode:
                raise ValueError(error.strip() or output.strip() or 'vtysh failed')
            raw = json.loads(output)
            if not isinstance(raw, dict):
                raise ValueError('Expected JSON object')
            return raw
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise ValueError('FRR query timed out')
        finally:
            self.next_query = time.monotonic() + 0.5
            self.record('query', observer=observer, command=command,
                        started_monotonic=started, duration_ms=(time.monotonic()-started)*1000)

    def _control(self):
        try:
            with urllib.request.urlopen(self.url + '/monitor/control', timeout=1) as response:
                control = json.load(response)
            if control.get('run_id') == self.run_id:
                self.enabled = bool(control['enabled'])
        except (OSError, ValueError, KeyError):
            pass  # Keep collecting to disk while the UI is unavailable.

    def _collect(self):
        next_sample = next_config = 0
        restarts = 0
        was_enabled = None
        try:
            if self.collect_bmp:
                for leaf in self.bmp_observers:
                    self._start_extra(leaf, 'bmp_stream.py', ['--raw', str(self.path / (leaf + '.bmp'))])
            for leaf in self.bmp_observers:
                self._start_extra(leaf, 'router_observer.py', ['--log', str(Path(self.tgen.gears[leaf].gearlogdir) / 'zebra.log')])
            while not self.stop_event.is_set():
                self._control()
                if self.enabled != was_enabled:
                    self.record('health', status='collecting' if self.enabled else 'paused',
                                detail='FRR telemetry and FDB monitoring ' + ('enabled' if self.enabled else 'disabled'))
                    was_enabled = self.enabled
                if not self.enabled:
                    if self.children:
                        self._stop_listeners()
                        self.record('health', status='paused', detail='Monitoring disabled')
                    self.stop_event.wait(1)
                    continue
                if any(child.poll() is not None for child in self.children):
                    self._stop_listeners()
                    restarts += 1
                    if restarts > 3:
                        raise RuntimeError('FDB listeners repeatedly failed; restart the run after checking the lab')
                    self.record('health', source='fdb', status='gap', detail='Rebuilding FDB baselines after listener failure')
                    if self.stop_event.wait(1):
                        break
                if self.collect_fdb and not self.children:
                    self._start_listeners()
                    next_sample = next_config = 0
                now = time.monotonic()
                jobs = []
                if self.collect_state and now >= next_config:
                    jobs += [(leaf, 'dad', None, 'show evpn json') for leaf in self.observers]
                    next_config = now + 60
                if self.collect_state and now >= next_sample:
                    # Rotate coverage while keeping the total query rate fixed.
                    count = min(8, len(self.hosts))
                    sampled_hosts = [self.hosts[(self.sample_cursor + i) % len(self.hosts)] for i in range(count)]
                    self.sample_cursor = (self.sample_cursor + count) % len(self.hosts)
                    for leaf in self.observers:
                        for host in sampled_hosts:
                            jobs += [(leaf, 'mac', host, 'show evpn mac vni {} mac {} json'.format(host['vni'], host['mac'])),
                                     (leaf, 'bestpath', host, 'show bgp l2vpn evpn route vni {} mac {} ip {} json'.format(host['vni'], host['mac'], host['ip']))]
                for leaf, source, host, command in jobs:
                    self._control()
                    if self.stop_event.is_set() or not self.enabled:
                        break
                    fields = dict(observer=leaf, source=source, command=command)
                    if host:
                        fields.update(host)
                    try:
                        began = time.monotonic() - self.started
                        raw = self._query(leaf, command)
                        if raw is None:
                            break
                        state = selected_bgp(raw) if source == 'bestpath' else selected_entry(raw, host['mac']) if host else raw
                        self.record('state', **fields, raw=raw, state=state, sample_started_elapsed=began)
                    except Exception as error:
                        self.record('state', **fields, state={'availability': 'error'}, error=str(error))
                if jobs:
                    next_sample = time.monotonic() + 5
                with self.lock:
                    counts = {leaf: len(self.bmp_routes.get(leaf, {})) if leaf in self.bmp_ready else None
                              for leaf in self.bmp_observers}
                if self.collect_bmp:
                    self.record('routes', source='bmp', metrics={'macip': {'per_router': counts}})
                cpu, rss = process_sample(os.getpid())
                now = time.monotonic()
                values = [int(v) for v in Path('/proc/stat').read_text().splitlines()[0].split()[1:]]
                # guest/guest_nice are already included in user/nice.
                total, idle, steal = sum(values[:8]), sum(values[3:5]), values[7]
                old = self.resource_previous
                delta = total-old[2] if old else 0
                self.record('resource', process='collector', pid=os.getpid(), queue_depth=self.queue.qsize(),
                            rss_bytes=rss, cpu_percent=100*(cpu-old[0])/(now-old[1]) if old else None,
                            host_cpu_percent=100*(1-(idle-old[3])/delta) if delta else None,
                            host_steal_percent=100*(steal-old[4])/delta if delta else None)
                self.resource_previous = cpu, now, total, idle, steal
                self.stop_event.wait(0.5)
        except Exception as error:
            self.record('health', status='error', detail=str(error))
        finally:
            self._stop_listeners()
            for process in self.extra_children:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            for reader in self.extra_readers:
                reader.join(timeout=2)

    def stop(self):
        self.stop_event.set()
        self.worker.join(timeout=15)
        import shutil
        for leaf in self.observers:
            log = Path(self.tgen.gears[leaf].gearlogdir) / 'bgpd.log'
            if log.is_file():
                shutil.copyfile(log, self.path / (leaf + '.bgpd.log'))
        self.record('health', status='ended', detail='Run finished')
        self.writer_stop.set()
        self.writer.join(timeout=15)
