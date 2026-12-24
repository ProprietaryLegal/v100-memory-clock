"""CPU tests of the parts of soak.py that decide something. NVML and the machine are pretend."""

import contextlib
import io
import json
import runpy
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
A, B = "0000:01:00.0", "0000:02:00.0"


class SoakTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        shutil.copytree(HERE / "check", self.dir / "check")
        (self.dir / "machine.json").write_text(
            json.dumps({"agent": "/none", "agent_sha256": "0" * 64, "raised": [A], "stock": [B]})
        )
        with mock.patch.dict(sys.modules, {"pynvml": types.ModuleType("pynvml")}):
            self.g = runpy.run_path(str(self.dir / "check/soak.py"))["main"].__globals__

    def test_clocks(self) -> None:
        line = "01:00.0 · V100-SXM2-32GB · 1053.0 MHz (NDIV 78) · metered 1053.1\n"
        ok = self.g["clocks_ok"]
        self.assertTrue(ok(line, {A: 78}))
        self.assertFalse(ok(line, {A: 65}))
        self.assertFalse(ok(line, {A: 78, B: 78}))
        self.assertFalse(ok(line + line, {A: 78}))
        self.assertFalse(ok(line.replace("1053.1", "1051.0"), {A: 78}))
        self.assertFalse(ok("no answer", {A: 78}))

    def test_steady(self) -> None:
        def run(slope: float) -> list:
            return [(s, {A: 50, B: 50 + slope * s}) for s in range(600)]

        self.assertTrue(self.g["steady"](run(0)))
        self.assertFalse(self.g["steady"](run(0.05)))  # 6 C hotter over 120 s, on one card only
        self.assertFalse(self.g["steady"](run(0)[:100]))

    def test_health_sees_the_memory_counter_when_the_total_is_silent(self) -> None:
        places = (("since load", "total"), ("since load", "memory"), ("lifetime", "memory"))
        clean = {(s, k, p): 0 for s, p in places for k in ("corrected", "uncorrected")}
        old = {**clean, ("lifetime", "corrected", "memory"): 49}
        now = {A: dict(old), B: dict(clean)}
        self.g.update(journal=lambda: None, ecc=lambda b: now[b], pages=lambda b: ((0, 0), 0))
        first = {A: (old, ((0, 0), 0)), B: (clean, ((0, 0), 0))}
        self.assertEqual(self.g["health"](first), [])  # old errors that do not grow
        now[A] = {**old, ("lifetime", "corrected", "memory"): 50}
        self.assertEqual([b[:2] for b in self.g["health"](first)], [(A, "ECC errors")])
        now[A] = dict(old)
        now[B] = {**clean, ("since load", "corrected", "memory"): 1}
        self.assertEqual([b[:2] for b in self.g["health"](first)], [(B, "ECC errors")])

    def test_ecc_never_relies_on_the_lifetime_total(self) -> None:
        nvml = types.SimpleNamespace(
            NVML_MEMORY_LOCATION_DEVICE_MEMORY=2,
            nvmlDeviceGetHandleByPciBusId=lambda b: b,
            nvmlDeviceGetTotalEccErrors=lambda h, kind, scope: 0,  # what we read on the failed card
            nvmlDeviceGetMemoryErrorCounter=lambda h, kind, scope, place: {(0, 1, 2): 1199, (1, 1, 2): 3025}.get((kind, scope, place), 0),
        )
        self.g["nv"] = nvml
        counts = self.g["ecc"](A)
        self.assertNotIn(("lifetime", "corrected", "total"), counts)
        self.assertEqual(counts["lifetime", "corrected", "memory"], 1199)
        self.assertEqual(counts["lifetime", "uncorrected", "memory"], 3025)
        self.assertEqual(counts["since load", "corrected", "total"], 0)

    def test_only_a_stock_card_can_be_tested(self) -> None:
        with mock.patch.object(sys, "argv", ["soak.py", str(self.dir), A]), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(SystemExit, "listed under"):
                self.g["main"]()


if __name__ == "__main__":
    unittest.main()
