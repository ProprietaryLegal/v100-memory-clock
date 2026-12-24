"""A pretend machine for the CPU tests: four V100s, in files. The program under test runs through its real command line."""

import hashlib
import json
import os
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STANDIN = ROOT / "tests/standin"
A, B, RAISED, OLD = "0000:01:00.0", "0000:02:00.0", "0000:03:00.0", "0000:04:00.0"
# The history of a card that had failed and was put back to stock (RESULTS.md).
HISTORY = {"corrected memory": 1199, "uncorrected memory": 3025, "double-bit pages": 1}
OLD_PAGE = ["0x0000000000012345", "Tue Jan  6 10:00:00 2026", "Double Bit ECC"]  # invented


class Machine:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        tools = folder / "bin"
        tools.mkdir()
        for name in ("nvidia-smi", "journalctl", "sudo", "systemctl", "agent"):
            (tools / name).write_text(f"#!{sys.executable} -S\n" + (STANDIN / "standin.py").read_text())
            (tools / name).chmod(0o755)
        self.listing = {
            "agent": str(tools / "agent"),
            "agent_sha256": hashlib.sha256((tools / "agent").read_bytes()).hexdigest(),
            "power_limit_w": 185,
            "acknowledged_xids": str(folder / "acknowledged"),
            "cards": {A: {"ndiv": 65}, B: {"ndiv": 65}, RAISED: {"ndiv": 78}, OLD: {"ndiv": 65, "known": HISTORY}},
        }
        self.state = {"cards": {}, "writes": [], "systemctl": [], "agent_exit": {}, "scenario": {}}
        for i, bdf in enumerate((A, B, RAISED, OLD)):
            self.state["cards"][bdf] = {
                "ndiv": 78 if bdf == RAISED else 65, "device": "0x1DB510DE", "temperature": 40, "memory_temperature": 42,
                "uuid": f"GPU-0000000{i}-0000-0000-0000-000000000000", "used": 0, "clients": [], "ecc": "Enabled",
                "power_limit": 185, "pending": "No", "recovery": "None", "now": {}, "life": {}, "pages": [],
            }  # fmt: skip
        self.state["cards"][OLD].update(
            life={"corrected device_memory": 1199, "uncorrected device_memory": 3025}, pages=[OLD_PAGE]
        )
        self.journal = "kernel: all quiet\n"

    def start(self, *words: str, **env: str) -> sp.Popen:
        (self.folder / "machine.json").write_text(json.dumps(self.listing))
        (self.folder / "state.json").write_text(json.dumps(self.state))
        (self.folder / "journal").write_text(self.journal)
        return sp.Popen(
            [sys.executable, "-B", str(ROOT / "v100-memory-clock"), "--machine", str(self.folder / "machine.json"), *words],
            cwd=self.folder, env=self.environment(**env), stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT, text=True,
        )  # fmt: skip

    def environment(self, **env: str) -> dict[str, str]:
        return {
            **os.environ, "PATH": f"{self.folder}/bin:{os.environ['PATH']}", "PYTHONPATH": str(STANDIN), "PYTHONDONTWRITEBYTECODE": "1",
            "V100_STANDIN": str(self.folder), "CUDA_VISIBLE_DEVICES": "", "OMP_NUM_THREADS": "2", **env,
        }  # fmt: skip

    def run(self, *words: str, **env: str) -> tuple[int, str]:
        """Exit code and everything printed. Afterwards `state` is what the pretend machine has become."""
        process = self.start(*words, **env)
        try:
            printed = process.communicate(timeout=120)[0]
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGKILL)
        self.state = json.loads((self.folder / "state.json").read_text())
        return process.returncode, printed

    def ndiv(self) -> dict[str, int]:
        return {b: c["ndiv"] for b, c in self.state["cards"].items()}


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.machine = Machine(folder)

    def ends(self, code: int, word: str, *words: str, **env: str) -> str:
        """Run the command and check its exit code and the word of its last verdict."""
        got, printed = self.machine.run(*words, **env)
        self.assertEqual(got, code, printed)
        self.assertRegex(printed.strip().splitlines()[-1], rf"VERDICT {word}\b", printed)
        return printed
