"""Order-balanced, same-VM restores with fresh client state for every arm."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time

root = Path(os.environ['RUNNER_TEMP'])
out = Path(os.environ['BENCH_OUT'])
source = Path(os.environ['SOURCE'])
harness = Path(__file__).resolve().parent
sock = Path.home() / '.local/state/tuist/cas-proxy.sock'
domain = f'gui/{os.getuid()}'
plist = Path.home() / 'Library/LaunchAgents/tuist.cas-proxy.plist'
order = os.environ['BENCH_ORDER']
profiling = os.environ.get('BENCH_PROFILE_CPU') == 'true'
worker_comparison = os.environ.get('BENCH_WORKER_COMPARISON') == 'true'
if profiling and worker_comparison:
    raise ValueError('Single profile and matched worker comparison are mutually exclusive')
if order not in ('ABBA', 'BAAB') and not (profiling and order == 'B'):
    raise ValueError(order)


def hosts():
    rows = subprocess.check_output(['ps', '-axo', 'pid=,comm='], text=True).splitlines()
    return [int(row.split(None, 1)[0]) for row in rows
            if Path(row.split(None, 1)[1]).name in ('SWBBuildService', 'XCBBuildService')]


def stop_hosts():
    # These are dedicated disposable benchmark runners. Restart both arms'
    # build services so a loaded dylib cannot survive a binary switch.
    for pid in hosts():
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 15
    while hosts():
        if time.monotonic() > deadline:
            raise RuntimeError('Build service did not stop')
        time.sleep(0.1)


def listening():
    with socket.socket(socket.AF_UNIX) as client:
        try:
            client.connect(str(sock))
            return True
        except (FileNotFoundError, ConnectionRefusedError):
            return False


def run(command, env, log, verify_plugin=False):
    with log.open('a') as output:
        if not verify_plugin:
            subprocess.run(command, cwd=source, env=env, stdout=output,
                           stderr=subprocess.STDOUT, check=True)
            return
        # Xcode can unload the plugin or exit its service at build completion.
        # Capture identity during the build, not after the process has gone.
        with subprocess.Popen(command, cwd=source, env=env, stdout=output,
                              stderr=subprocess.STDOUT) as process:
            loaded = []
            while process.poll() is None and not loaded:
                for pid in hosts():
                    files = subprocess.run(['lsof', '-p', str(pid), '-Fn'],
                                           capture_output=True, text=True)
                    loaded.extend(line for line in files.stdout.splitlines()
                                  if 'libtuist_cas_plugin.dylib' in line)
                if not loaded:
                    time.sleep(5)
            code = process.wait()
        (Path(env['BENCH_OUT']) / 'loaded-plugins.txt').write_text('\n'.join(loaded) + '\n')
        if code:
            raise subprocess.CalledProcessError(code, command)
        assert loaded and all(env['TUIST_CAS_PLUGIN_PATH'] in line for line in loaded), loaded


def validate(path, reference=None):
    result = json.loads(path.read_text())
    assert result['exit'] == 0 and result['misses'] == 0, result
    assert result['hits'] == result['summary_hits'] == result['cacheable_tasks'] > 0, result
    if reference:
        for task in ('SwiftCompile', 'CompileC', 'Ld'):
            assert result['task_counts'][task] == reference['task_counts'][task], (task, result)
    return result


records = []
phases = list(enumerate(order, 1))
if profiling or worker_comparison:
    phases.insert(0, (0, 'B'))  # Untimed host/toolchain warm-up, never a result.
for position, letter in phases:
    arms = {'A': 'workers8', 'B': 'workers16'} if worker_comparison else {'A': 'shipped', 'B': 'async'}
    arm = arms[letter]
    phase = out / f'{position}-{arm}'
    phase.mkdir(parents=True)
    binaries = root / f'paired-{arm}'
    cas = root / 'benchmark-cas'
    env = dict(os.environ, BENCH_OUT=str(phase), BENCH_PROXY_BIN=str(binaries / 'tuist-cas-proxy'),
               BENCH_MEASURE_DRAIN='true',
               BENCH_PROFILE_CPU='true' if (profiling or worker_comparison) and position > 0 else 'false',
               TUIST_CAS_PLUGIN_PATH=str(binaries / 'libtuist_cas_plugin.dylib'),
               TUIST_CAS_PROXY_PATH=str(binaries / 'tuist-cas-proxy'),
               TUIST_CAS_PROXY_REGISTRY=str(root / 'matched-state' / str(position) / 'registry'),
               TUIST_CAS_LOG=str(phase / 'remote-cas.log'))
    stop_hosts()
    for directory in (Path(env['DERIVED_DATA']), cas):
        if directory.exists():
            shutil.rmtree(directory)
    assert not listening(), 'Previous phase left a proxy running'
    # Separate registry parents also isolate the proxy's persistent chunk cache.
    Path(env['TUIST_CAS_PROXY_REGISTRY']).parent.mkdir(parents=True)
    config = (harness / 'tuist.xcconfig').read_text()
    config += f'\nCOMPILATION_CACHE_PLUGIN_PATH = {env["TUIST_CAS_PLUGIN_PATH"]}\n'
    config += f'COMPILATION_CACHE_CAS_PATH = {cas}\n'
    (phase / 'cache.xcconfig').write_text(config)
    env['XCODE_XCCONFIG_FILE'] = str(phase / 'cache.xcconfig')
    subprocess.run(['uptime'], stdout=(phase / 'uptime-before.txt').open('w'), check=True)
    try:
        run(['tuist', 'setup', 'cache'], env, phase / 'setup.log')
        installed = Path.home() / '.local/state/tuist/libtuist_cas_plugin.dylib'
        assert hashlib.sha256(installed.read_bytes()).digest() == hashlib.sha256(
            Path(env['TUIST_CAS_PLUGIN_PATH']).read_bytes()).digest(), 'Wrong installed plugin'
        run(['launchctl', 'bootout', f'{domain}/tuist.cas-proxy'], env, phase / 'setup.log')
        deadline = time.monotonic() + 60
        while subprocess.run(['launchctl', 'print', f'{domain}/tuist.cas-proxy'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            if time.monotonic() > deadline:
                raise RuntimeError('Proxy did not stop')
            time.sleep(0.1)
        run(['/usr/libexec/PlistBuddy', '-c', 'Set :EnvironmentVariables:TUIST_CAS_PREFETCH full',
             str(plist)], env, phase / 'setup.log')
        run(['launchctl', 'bootstrap', domain, str(plist)], env, phase / 'setup.log')
        deadline = time.monotonic() + 60
        while not listening():
            if time.monotonic() > deadline:
                raise RuntimeError('Proxy did not start')
            time.sleep(0.1)
        run([sys.executable, str(harness / 'build.py'), 'remote'], env, phase / 'driver.log',
            verify_plugin=True)
        remote = validate(phase / 'remote.json', records[0]['remote'] if records else None)
        assert remote['drain_exit'] == 0, remote
    finally:
        # build.py drains within the measured interval. Drain again on any
        # failure before teardown, retaining records rather than hiding errors.
        for spool in cas.rglob('tuist-spool') if cas.exists() else []:
            run([env['BENCH_PROXY_BIN'], '--drain', str(spool.parent), '--timeout-ms', '120000'],
                env, phase / 'cleanup-drain.log')
        run(['tuist', 'teardown', 'cache'], env, phase / 'teardown.log')
    assert not listening(), 'Local floor would still have remote transport'
    stop_hosts()
    shutil.rmtree(Path(env['DERIVED_DATA']))
    local_env = dict(env, TUIST_CAS_UPLOAD='false', BENCH_MEASURE_DRAIN='false',
                     TUIST_CAS_LOG=str(phase / 'local-cas.log'))
    run([sys.executable, str(harness / 'build.py'), 'local'], local_env, phase / 'driver.log')
    local = validate(phase / 'local.json', remote)
    if position == 0:
        # A bounded settling period does not prove the physical host is idle.
        # Retain every load observation and report whether the threshold held.
        deadline = time.monotonic() + 120
        observations = []
        while True:
            load = os.getloadavg()[0]
            observations.append(dict(at=time.time(), load=load))
            if load <= 2 * os.cpu_count() or time.monotonic() >= deadline:
                break
            time.sleep(5)
        (out / 'settling.json').write_text(json.dumps(dict(
            observations=observations, threshold=2 * os.cpu_count(),
            settled=load <= 2 * os.cpu_count()), indent=2))
        continue
    records.append(dict(position=position, arm=arm, remote=remote, local=local))
    (out / 'matched-summary.json').write_text(json.dumps(dict(order=order, records=records), indent=2))
    print(json.dumps(dict(position=position, arm=arm, build=remote['seconds'],
                          build_plus_drain=remote['build_plus_drain_seconds'],
                          local_floor=local['seconds'])), flush=True)
stop_hosts()
