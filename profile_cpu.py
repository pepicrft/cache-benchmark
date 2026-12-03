"""Collect process CPU snapshots and macOS sample call trees during a build."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

out = Path(os.environ['BENCH_OUT']) / (sys.argv[1] + '-cpu')
out.mkdir(parents=True, exist_ok=True)
stopping = False
active = {}
last_sample = {}

def stop(signum, frame):
    global stopping
    stopping = True

signal.signal(signal.SIGTERM, stop)
try:
    with (out / 'processes.txt').open('w') as log:
        while not stopping and os.getppid() != 1:
            result = subprocess.run(
                ['ps', '-axo', 'pid=,ppid=,pcpu=,time=,comm='],
                capture_output=True, text=True, check=True,
            )
            log.write(f'\nMONOTONIC {time.monotonic()}\n{result.stdout}')
            log.flush()
            for line in result.stdout.splitlines():
                fields = line.split(None, 4)
                if len(fields) != 5:
                    continue
                pid, _, _, _, command = fields
                name = Path(command).name
                if os.environ.get('BENCH_PROFILE_STACKS') == 'false':
                    continue  # Keep lightweight process CPU records without sample interference.
                if name not in ('XCBBuildService', 'SWBBuildService', 'tuist-cas-proxy',
                                'swift-frontend', 'swift-driver', 'swiftc'):
                    continue
                prior = active.get(pid)
                if prior is not None and prior.poll() is None:
                    continue
                now = time.monotonic()
                if now - last_sample.get(pid, 0) < 15:
                    continue
                last_sample[pid] = now
                path = out / f'{name}-{pid}-{int(now)}.txt'
                with path.with_suffix('.stderr').open('w') as errors:
                    active[pid] = subprocess.Popen(
                        ['sample', pid, '10', '10', '-file', str(path)],
                        stdout=subprocess.DEVNULL, stderr=errors,
                    )
            time.sleep(2)
finally:
    for process in active.values():
        if process.poll() is None:
            process.terminate()
        process.wait()
