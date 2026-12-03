"""Measure one build, retaining Xcode's output and independent wall-clock time."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

phase = sys.argv[1]
out = Path(os.environ['BENCH_OUT'])
out.mkdir(parents=True, exist_ok=True)
salt = os.environ['BENCH_SALT']
command = [
    'xcodebuild', 'build', '-project', 'Snapzy.xcodeproj', '-scheme', 'Snapzy',
    '-destination', 'generic/platform=macOS', '-derivedDataPath', os.environ['DERIVED_DATA'],
    '-clonedSourcePackagesDirPath', os.environ['PACKAGES'],
    '-disableAutomaticPackageResolution', '-skipMacroValidation', '-skipPackagePluginValidation',
    'CODE_SIGNING_ALLOWED=NO', 'CODE_SIGNING_REQUIRED=NO', 'CODE_SIGN_IDENTITY=',
    'COMPILER_INDEX_STORE_ENABLE=NO',
    f'SWIFT_ACTIVE_COMPILATION_CONDITIONS=$(inherited) BENCH_{salt}',
    f'GCC_PREPROCESSOR_DEFINITIONS=$(inherited) BENCH_SALT={salt}',
    '-showBuildTimingSummary',
]
profiler = None
if os.environ.get('BENCH_PROFILE_CPU') == 'true':
    profiler = subprocess.Popen([sys.executable, str(Path(__file__).with_name('profile_cpu.py')), phase])
start = time.perf_counter()
with (out / f'{phase}.log').open('w') as log:
    result = subprocess.run(command, cwd=os.environ['SOURCE'], stdout=log, stderr=subprocess.STDOUT)
seconds = time.perf_counter() - start
drain_record = {}
if os.environ.get('BENCH_WARMBUILD_CLIENT'):
    drain_start = time.perf_counter()
    with (out / 'timed-drain.log').open('w') as log:
        drained = subprocess.run(
            ['node', os.environ['BENCH_WARMBUILD_CLIENT'], 'stop', '--pid',
             str(Path(os.environ['RUNNER_TEMP']) / 'warmbuild/warmbuild.pid')],
            stdout=log, stderr=subprocess.STDOUT,
        )
    drain_end = time.perf_counter()
    drain_record = {
        'drain_seconds': drain_end - drain_start,
        'build_plus_drain_seconds': drain_end - start,
        'drain_exit': drained.returncode,
    }
elif os.environ.get('BENCH_MEASURE_DRAIN') == 'true':
    drain_start = time.perf_counter()
    proxy = (Path(os.environ['BENCH_PROXY_BIN']) if os.environ.get('BENCH_PROXY_BIN')
             else next((Path(os.environ['RUNNER_TEMP']) / 'tuist-cli').rglob('tuist-cas-proxy')))
    spools = sorted((Path(os.environ['RUNNER_TEMP']) / 'benchmark-cas').rglob('tuist-spool'))
    if not spools:
        raise RuntimeError('No publication spool found; cannot verify drain')
    drain_exit = 0
    with (out / 'timed-drain.log').open('w') as log:
        for spool in spools:
            drained = subprocess.run(
                [str(proxy), '--drain', str(spool.parent), '--timeout-ms', '120000'],
                stdout=log, stderr=subprocess.STDOUT,
            )
            drain_exit = drain_exit or drained.returncode
    drain_end = time.perf_counter()
    drain_record = {
        'drain_seconds': drain_end - drain_start,
        'build_plus_drain_seconds': drain_end - start,
        'drain_exit': drain_exit,
        'spools': [str(spool) for spool in spools],
    }
if profiler is not None:
    profiler.terminate()
    profiler.wait(timeout=30)
lines = (out / f'{phase}.log').read_text(errors='replace').splitlines()
summary = re.search(r'note: (\d+) hits / (\d+) cacheable tasks', '\n'.join(lines))
record = {
    'phase': phase, 'seconds': seconds, 'exit': result.returncode,
    'hits': sum(line.startswith('Cache hit') for line in lines),
    'misses': sum(line.startswith('Cache miss') for line in lines),
    'command': command,
    'profiled': profiler is not None,
    'cacheable_tasks': int(summary[2]) if summary else None,
    'summary_hits': int(summary[1]) if summary else None,
    'task_counts': {
        name: int(count)
        for name, count in re.findall(r'^([\w ]+) \((\d+) tasks\) \|', '\n'.join(lines), re.MULTILINE)
    },
    **drain_record,
}
(out / f'{phase}.json').write_text(json.dumps(record, indent=2) + '\n')
print(json.dumps(record), flush=True)
print('\n'.join(lines[-35:]), flush=True)
if result.returncode:
    print('\n'.join(line for line in lines if 'error:' in line), flush=True)
sys.exit(result.returncode or drain_record.get('drain_exit', 0))
