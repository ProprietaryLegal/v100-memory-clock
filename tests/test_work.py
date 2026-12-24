"""The real worker, every task and every exit code, with the CPU in place of the card (standin/sitecustomize.py)."""

import hashlib
import re
import subprocess as sp
import sys
import time

from pretend import A, ROOT, Case


class WorkTest(Case):
    def setUp(self) -> None:
        super().setUp()
        self.run_folder = self.machine.folder
        self.stage = self.run_folder / "01-stage"
        self.stage.mkdir()

    def work(self, task: str, seconds: float = 0, wait: bool = True, **env: str) -> tuple[int, str] | sp.Popen:
        worker = sp.Popen(
            [sys.executable, "-B", "-u", str(ROOT / "clock/work.py"), task, A, str(self.run_folder), str(self.stage), str(seconds)],
            env=self.machine.environment(**{"V100_WORKER": "cpu", "CUDA_VISIBLE_DEVICES": "GPU-00000000-0000-0000-0000-000000000000", **env}),
            stdout=sp.PIPE, stderr=sp.STDOUT, text=True,
        )  # fmt: skip
        if not wait:
            return worker
        printed = worker.communicate(timeout=100)[0]
        return worker.returncode, printed

    def reference(self) -> None:
        code, printed = self.work("prove-memory")
        self.assertEqual(code, 0, printed)
        (self.stage / "ready-01:00.0").unlink()

    def test_prove(self) -> None:
        digests = []
        for task in ("prove-memory", "prove"):
            code, printed = self.work(task)
            self.assertEqual(code, 0, printed)
            self.assertRegex(printed, r"(?m)^DONE products=2 exact")
            digests += re.findall(r"^PRODUCT (\w{64})$", printed, re.M)
            (self.stage / "ready-01:00.0").unlink()
        data = (self.run_folder / "reference.fp16").read_bytes()
        self.assertEqual(digests, [hashlib.sha256(data).hexdigest()] * 2)
        self.assertEqual(len(data), 2 * 64 * 64)

    def test_sweep(self) -> None:
        code, printed = self.work("sweep", 1)
        self.assertEqual(code, 0, printed)
        self.assertRegex(printed, r"(?m)^DONE rounds=[1-9]\d* exact GB_per_s=")
        self.assertTrue((self.stage / "ready-01:00.0").exists())

    def test_patterns(self) -> None:
        for task in ("patterns-1-3", "patterns-0-2"):
            code, printed = self.work(task)
            self.assertEqual((code, printed.strip()), (0, "DONE passes=2 exact"))
            (self.stage / "ready-01:00.0").unlink()

    def test_load_until_told(self) -> None:
        self.reference()
        worker = self.work("load", 90, wait=False)
        while not (self.stage / "ready-01:00.0").exists():
            self.assertIsNone(worker.poll())
            time.sleep(0.02)
        (self.stage / "go").touch()
        time.sleep(0.3)
        (self.stage / "stop").touch()
        printed = worker.communicate(timeout=60)[0]
        self.assertEqual(worker.returncode, 0, printed)
        self.assertRegex(printed, r"(?m)^DONE products=[1-9]\d* exact")

    def test_one_flipped_bit(self) -> None:
        code, printed = self.work("sweep", 1, V100_FAULT="flip")
        self.assertEqual(code, 9, printed)
        self.assertIn("first at word 123456", printed)

    def test_one_wrong_product(self) -> None:
        self.reference()
        (self.stage / "go").touch()
        code, printed = self.work("load", 5, V100_FAULT="product")
        self.assertEqual(code, 9, printed)
        self.assertIn("MISMATCH FP16 product 4", printed)

    def test_told_to_stop(self) -> None:
        (self.run_folder / "stop").touch()
        for task in ("sweep", "patterns-1-3", "prove-memory", "prove"):
            self.assertEqual(self.work(task, 5)[0], 3, task)

    def test_ends_when_its_parent_dies(self) -> None:
        parent = "import subprocess as s, sys, time; s.Popen(sys.argv[1:]); time.sleep(3)"
        command = [
            sys.executable,
            "-B",
            "-u",
            str(ROOT / "clock/work.py"),
            "sweep",
            A,
            str(self.run_folder),
            str(self.stage),
            "60",
        ]
        env = self.machine.environment(
            V100_WORKER="cpu", CUDA_VISIBLE_DEVICES="GPU-00000000-0000-0000-0000-000000000000"
        )
        start = time.monotonic()
        # communicate() returns only when the worker has closed its output as well.
        printed = sp.Popen(
            [sys.executable, "-S", "-c", parent, *command], env=env, stdout=sp.PIPE, text=True
        ).communicate(timeout=50)[0]
        self.assertLess(time.monotonic() - start, 40)
        self.assertEqual(printed.strip(), "STOPPED")

    def test_setup_fault(self) -> None:
        for env in ({"V100_FAULT": "card"}, {"CUDA_VISIBLE_DEVICES": "0"}):
            code, printed = self.work("sweep", **env)
            self.assertEqual(code, 5, printed)
            self.assertIn("SETUP", printed)

    def test_the_stand_in_never_takes_the_full_block(self) -> None:
        code, printed = self.work("sweep", V100_FAULT="full size")
        self.assertEqual(code, 1, printed)
        self.assertIn("the stand-in for the card was asked for 8053063680 words", printed)

    def test_unknown_fault(self) -> None:
        code, printed = self.work("sweep", V100_FAULT="memory")
        self.assertEqual(code, 1, printed)
        self.assertIn("UNKNOWN OutOfMemoryError", printed)


class WholeTest(Case):
    def test_climb_with_the_real_workers(self) -> None:
        """Every stage with the real worker; only the card is the CPU."""
        env = {"V100_WORKER": "cpu", "V100_LOAD_MOST": "20", "OMP_NUM_THREADS": "1"}
        printed = self.ends(0, "PASS", "climb", "--go", "--to", "70", A, **env)
        self.assertEqual(self.machine.state["writes"], [["apply", 69, [A]], ["apply", 70, [A]]])
        self.assertRegex(printed, r"DONE rounds=\d+ exact GB_per_s=")

    def test_a_flipped_bit_in_the_real_worker(self) -> None:
        printed = self.ends(1, "FAIL", "climb", "--go", A, V100_WORKER="cpu", V100_FAULT="flip")
        self.assertIn("first at word 123456", printed)


if __name__ == "__main__":
    import unittest

    unittest.main()
