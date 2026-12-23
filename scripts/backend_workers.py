"""Run unittest modules in independent local processes and combine branch coverage."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


def worker(directory, index):
    # Match the import path of python -m unittest discover.
    sys.path.insert(0, str(Path.cwd()))
    modules = list(unittest.defaultTestLoader.discover("tests", pattern="test_*.py"))
    ids = [[test.id() for test in cases(module)] for module in modules]
    manifest = hashlib.sha256(json.dumps(ids).encode()).hexdigest()
    runner = unittest.TextTestRunner(verbosity=2, durations=10)
    results = []
    claimed = []
    # Each worker discovers the same suite. Atomic claims keep module fixtures together.
    for number in sorted(range(len(modules)), key=lambda n: -len(ids[n])):
        try:
            (directory / str(number)).mkdir()
        except FileExistsError:
            continue
        claimed.append(number)
        # A fresh result also isolates class/module teardown state between claims.
        result = unittest.TextTestResult(runner.stream, True, 2, durations=10)
        unittest.TestSuite([modules[number]]).run(result)
        if not result.wasSuccessful():
            result.printErrors()
            raise SystemExit(1)
        results.append(result)
    durations = [item for result in results for item in result.collectedDurations]
    report = {
        "manifest": manifest,
        "modules": len(modules),
        "claimed": claimed,
        "ran": sum(result.testsRun for result in results),
        "skipped": sum(len(result.skipped) for result in results),
        "durations": sorted(durations, key=lambda x: -x[1])[:10],
    }
    (directory / f"{index}.json").write_text(json.dumps(report))


def main(count):
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)

        def run(index):
            cmd = [sys.executable, "-m", "coverage", "run", "--parallel-mode",
                   str(Path(__file__).resolve()), tmp, str(index)]
            env = dict(os.environ, COVERAGE_FILE=str(directory / ".coverage"))
            return subprocess.run(cmd, env=env, check=False).returncode

        print(f"Running backend tests with {count} workers", flush=True)
        with ThreadPoolExecutor(max_workers=count) as pool:
            codes = list(pool.map(run, range(count)))
        if any(codes):
            raise SystemExit(f"Backend worker exit codes: {codes}")
        reports = [json.loads((directory / f"{i}.json").read_text()) for i in range(count)]
        claimed = sorted(n for r in reports for n in r["claimed"])
        if len({r["manifest"] for r in reports}) != 1 or claimed != list(range(reports[0]["modules"])):
            raise SystemExit("Inconsistent discovery or incomplete backend test run")
        if not any(r["ran"] for r in reports):
            raise SystemExit("No backend tests discovered")
        print("Slowest test durations")
        durations = [item for r in reports for item in r["durations"]]
        for name, seconds in sorted(durations, key=lambda x: -x[1])[:10]:
            print(f"{seconds:.3f}s  {name}")
        print(f"Ran {sum(r['ran'] for r in reports)} tests, skipped {sum(r['skipped'] for r in reports)}")
        subprocess.run([sys.executable, "-m", "coverage", "combine", tmp], check=True)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        main(int(sys.argv[1]))
    else:
        worker(Path(sys.argv[1]), int(sys.argv[2]))
