#!/usr/bin/env python3
"""Run both offline suites from any directory; never execute production CLIs."""
from pathlib import Path
import importlib.util
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

# 只列测试真正 import 的包。curl_cffi / playwright 允许缺席 ——
# 依赖它们的用例会自己 skip，而不是让整个测试入口报错退出。
REQUIRED = ('exchange_calendars', 'pandas', 'tzdata')

# 生产入口必须能编译，但不必在这里运行（会联网、会写库）。
COMPILE_TARGETS = ('etf_db.py', 'etf_core.py', 'flow_quality.py',
                   'enhanced_etf_report.py', 'scripts', 'market-digest')


def missing_dependencies():
    return [name for name in REQUIRED if importlib.util.find_spec(name) is None]


def checks():
    return [
        (ROOT, ['-m', 'unittest', 'test_etf', 'test_scripts', '-v']),
        (ROOT / 'market-digest', ['-m', 'unittest', 'discover', '-s', 'tests', '-v']),
        (ROOT, ['-m', 'compileall', '-q', *COMPILE_TARGETS]),
    ]


def main():
    missing = missing_dependencies()
    if missing:
        print('Missing test dependencies: ' + ', '.join(missing), file=sys.stderr)
        print('Install from repository root: '
              'python -m pip install -r requirements.txt -r market-digest/requirements.txt',
              file=sys.stderr)
        return 2
    failed = False
    for cwd, args in checks():
        print(f'Checking {cwd.name}: {" ".join(args)}', flush=True)
        failed = subprocess.run([sys.executable, *args], cwd=cwd, check=False).returncode != 0 or failed
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())