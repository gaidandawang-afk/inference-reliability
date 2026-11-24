"""Read a container cgroup from its Linux host without entering that cgroup.

Import HostObserver(container, container_pgid), call start(), then stop(). The
returned JSON retains raw counters and read times. It never reads target logs
or changes a container, quota, process, or device. Keep results in memory until
the caller saves the run archive.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import threading
import time


def key_values(path):
    return {key: int(value) for key, value in (line.split() for line in path.read_text().splitlines())}


def process_row(pid):
    root = Path('/proc') / str(pid)
    raw = (root / 'stat').read_text()
    sampled_at = time.monotonic()
    fields = raw.rsplit(') ', 1)[1].split()
    status = dict(line.split(':', 1) for line in (root / 'status').read_text().splitlines())
    verify = (root / 'stat').read_text().rsplit(') ', 1)[1].split()
    if fields[19] != verify[19]:
        raise RuntimeError('PID identity changed')
    return {'host_pid': pid, 'start_time': int(fields[19]),
            'comm': raw[raw.index('(') + 1:raw.rindex(')')],
            'namespace_pgids': [int(value) for value in status['NSpgid'].split()],
            'cpu_seconds': (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK'),
            'cpu_sampled_at': sampled_at}


class HostObserver:
    def __init__(self, container, container_pgid, interval=1.0):
        obj = json.loads(subprocess.check_output(['docker', 'inspect', container], text=True))[0]
        self.container, self.pgid, self.interval = obj['Id'], container_pgid, interval
        initial = obj['State']['Pid']
        group = next(line[3:] for line in Path(f'/proc/{initial}/cgroup').read_text().splitlines()
                     if line.startswith('0::'))
        self.folder = Path('/sys/fs/cgroup') / group.lstrip('/')
        own = Path('/proc/self/cgroup').read_text()
        if '0::' + group in own.splitlines():
            raise RuntimeError('observer must execute outside the target cgroup')
        self.metadata = {'container_id': self.container, 'container_init_host_pid': initial,
                         'container_pgid': container_pgid, 'cgroup': str(self.folder),
                         'observer_pid': os.getpid(), 'observer_cgroup': own.strip(),
                         'clock_ticks': os.sysconf('SC_CLK_TCK'), 'interval': interval,
                         'cpu_max_initial': (self.folder / 'cpu.max').read_text().strip(),
                         'cpuset': (self.folder / 'cpuset.cpus.effective').read_text().strip()}
        self.samples, self.event, self.thread = [], threading.Event(), None

    def sample(self):
        started = time.monotonic()
        cpu = key_values(self.folder / 'cpu.stat')
        cpu_time = time.monotonic()
        memory = key_values(self.folder / 'memory.stat')
        memory_time = time.monotonic()
        procs = set()
        for base, _, _ in os.walk(self.folder):
            procs.update(int(pid) for pid in (Path(base) / 'cgroup.procs').read_text().split())
        rows, errors = [], {}
        for pid in sorted(procs):
            try:
                row = process_row(pid)
                row['target'] = row['namespace_pgids'][-1] == self.pgid
                rows.append(row)
            except (OSError, ValueError, KeyError, RuntimeError) as exc:
                errors[str(pid)] = str(exc)
        return {'started_at': started, 'ended_at': time.monotonic(), 'cpu_stat': cpu,
                'cpu_sampled_at': cpu_time, 'memory_stat': memory, 'memory_sampled_at': memory_time,
                'cpu_max': (self.folder / 'cpu.max').read_text().strip(),
                'processes': rows, 'errors': errors}

    def _run(self):
        start, index = time.monotonic(), 0
        while not self.event.is_set():
            try:
                self.samples.append(self.sample())
            except (OSError, ValueError) as exc:
                self.samples.append({'monotonic_seconds': time.monotonic(), 'error': str(exc)})
            index += 1
            self.event.wait(max(0, start + index * self.interval - time.monotonic()))

    def start(self):
        if self.thread is not None:
            raise RuntimeError('observer already started')
        self.started_cpu = time.process_time()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.event.set()
        self.thread.join()
        self.samples.append(self.sample())
        return {'metadata': self.metadata, 'samples': self.samples,
                'observer_process_cpu_seconds': time.process_time() - self.started_cpu}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('container')
    parser.add_argument('container_pgid', type=int)
    parser.add_argument('--seconds', type=float, default=30)
    parser.add_argument('--interval', type=float, default=1)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    observer = HostObserver(args.container, args.container_pgid, args.interval).start()
    try:
        time.sleep(args.seconds)
    finally:
        args.output.write_text(json.dumps(observer.stop(), indent=2), encoding='utf-8')
