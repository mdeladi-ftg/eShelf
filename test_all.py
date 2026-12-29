"""Runs every test side by side: the server, the Kindle app in each style, and the Docker setup if Docker is running."""
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import etch

HERE = Path(__file__).parent
jobs = {"Server": [sys.executable, "test_server.py"]}
for style, name in etch.STYLES.items():
    if style != "random":
        jobs[f"Kindle app, {name}"] = [sys.executable, "kindle/test_app.py", style]


def run(command):
    return subprocess.run(command, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")


try:
    docker = run(["docker", "info"]).returncode == 0
except FileNotFoundError:
    docker = False
if docker:
    jobs["Docker"] = ["docker", "build", "-q", "-t", "eshelf-test", "."]

failed = (HERE / "kindle/eshelf/eshelf.lua").read_bytes() != (HERE / "koreader/eshelf.koplugin/eshelf.lua").read_bytes()
if failed:
    print("FAILED the two copies of eshelf.lua differ: change the one in kindle, then copy it to koreader")
with ThreadPoolExecutor(4) as pool:
    for name, result in zip(jobs, pool.map(run, jobs.values())):
        print(f"{'FAILED' if result.returncode else 'ok':7}{name}", flush=True)
        if result.returncode:
            failed = True
            print(result.stdout)
if not docker:
    print("skipped Docker, which isn't running")
sys.exit(failed)
