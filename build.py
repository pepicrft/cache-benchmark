"""Measure one build, retaining Xcode's output and independent wall-clock time."""
import json
import os
from pathlib import Path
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
start = time.perf_counter()
with (out / f'{phase}.log').open('w') as log:
    result = subprocess.run(command, cwd=os.environ['SOURCE'], stdout=log, stderr=subprocess.STDOUT)
seconds = time.perf_counter() - start
lines = (out / f'{phase}.log').read_text(errors='replace').splitlines()
record = {
    'phase': phase, 'seconds': seconds, 'exit': result.returncode,
    'hits': sum(line.startswith('Cache hit') for line in lines),
    'misses': sum(line.startswith('Cache miss') for line in lines),
    'command': command,
}
(out / f'{phase}.json').write_text(json.dumps(record, indent=2) + '\n')
print(json.dumps(record), flush=True)
print('\n'.join(lines[-35:]), flush=True)
if result.returncode:
    print('\n'.join(line for line in lines if 'error:' in line), flush=True)
sys.exit(result.returncode)
