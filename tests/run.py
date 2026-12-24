"""Run every test, many at the same time, each in a process of its own. No card, no root, no clock is touched.

python3 tests/run.py [part of a test's name]
"""

import os
import re
import resource
import subprocess as sp
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

here = Path(__file__).resolve().parent
environment = {**os.environ, "CUDA_VISIBLE_DEVICES": "", "PYTHONDONTWRITEBYTECODE": "1"}
sys.dont_write_bytecode = True


def names(suite: unittest.TestSuite) -> list[str]:
    return [name for test in suite for name in (names(test) if isinstance(test, unittest.TestSuite) else [test.id()])]


def run(name: str) -> tuple[str, str, str]:
    done = sp.run(
        [sys.executable, "-m", "unittest", name], cwd=here, env=environment, stdout=sp.PIPE, stderr=sp.STDOUT, text=True
    )
    if done.returncode or not re.search(r"^Ran 1 test", done.stdout, re.M):
        return name, "FAILED", done.stdout
    return name, "skipped" if "skipped=" in done.stdout else "passed", done.stdout


wanted = [name for name in names(unittest.TestLoader().discover(str(here))) if "".join(sys.argv[1:2]) in name]
resource.setrlimit(
    resource.RLIMIT_DATA, (4 * 2**30, 4 * 2**30)
)  # for every test and all it starts: none may fill the host
with ThreadPoolExecutor(min(6, os.cpu_count() or 1)) as pool:
    results = list(pool.map(run, wanted))
for name, result, text in results:
    if result != "passed":
        print(f"{result}: {name}\n{text if result == 'FAILED' else ''}")
count = [result for _, result, _ in results].count
print(f"{len(results)} tests: {count('passed')} passed, {count('skipped')} skipped, {count('FAILED')} failed")
sys.exit(bool(count("FAILED")) or not results)
