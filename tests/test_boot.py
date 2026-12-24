"""CPU tests of the boot program with a pretend machine: no card, no root, no clock is touched.

The status lines are in the form the agent printed on real V100-SXM2-32GB cards.
Run: python3 -m unittest discover -s tests
"""

import contextlib
import hashlib
import io
import json
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
RAISED = ["0000:01:00.0", "0000:02:00.0"]
STOCK = ["0000:03:00.0"]


class Machine:
    """Answers the boot program's commands and records every write."""

    def __init__(self) -> None:
        self.journal = b"kernel: all quiet\n"
        self.ndiv = dict.fromkeys(RAISED + STOCK, 65)
        self.used, self.ecc, self.temp, self.clients = 0, "Enabled", 34, ""
        self.sticks, self.apply_exit, self.writes = True, 0, []

    def check_output(self, cmd: list[str], text: bool = False) -> bytes | str:
        if "/usr/bin/journalctl" in cmd:
            return self.journal
        if "--query-compute-apps=pid" in cmd:
            return self.clients
        if cmd[0] == "/usr/bin/nvidia-smi":
            return "".join(
                f"{i}, 0000{b.upper()}, {self.used}, {self.ecc}, {self.ecc}, {self.temp}\n"
                for i, b in enumerate(self.ndiv)
            )
        if "-c" in cmd:
            cards = cmd[cmd.index("-c") + 2 :]
            return "".join(f"STOCK {b} {self.ndiv[b]} {self.ndiv[b] * 13.5:.3f}\n" for b in cards)
        raise AssertionError(cmd)

    def run(self, cmd: list[str], **_: object) -> subprocess.CompletedProcess:
        cards = [c for c in cmd if c.startswith("0000:")]
        if "apply" in cmd:
            self.writes.append(cards)
            if self.sticks:
                self.ndiv.update(dict.fromkeys(cards, 78))
            return subprocess.CompletedProcess(cmd, self.apply_exit)
        out = "".join(
            f"{b[5:]} · V100-SXM2-32GB · {self.ndiv[b] * 13.5:.1f} MHz (NDIV {self.ndiv[b]}) · metered {self.ndiv[b] * 13.5:.1f}\n"
            for b in cards
        )
        return subprocess.CompletedProcess(cmd, 0, out)


class BootTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        shutil.copytree(HERE / "boot", self.dir / "boot")
        (self.dir / "agent").write_bytes(b"agent")
        self.write(RAISED, STOCK)
        for i, b in enumerate(RAISED + STOCK):
            self.add_card(b, "0x1db5")
        self.add_card("0000:00:1f.0", "0x1234", "0x8086")
        self.machine = Machine()

    def write(self, raised: list[str], stock: list[str]) -> None:
        digest = hashlib.sha256(b"agent").hexdigest()
        (self.dir / "machine.json").write_text(
            json.dumps({"agent": str(self.dir / "agent"), "agent_sha256": digest, "raised": raised, "stock": stock})
        )

    def add_card(self, bdf: str, device: str, vendor: str = "0x10de") -> None:
        p = self.dir / "pci" / bdf
        p.mkdir(parents=True)
        (p / "vendor").write_text(vendor + "\n")
        (p / "device").write_text(device + "\n")

    def boot(self, action: str = "apply", uid: int = 0) -> tuple[object, str]:
        """Returns the exit code or message (None = success) and what was printed."""
        out = io.StringIO()
        program = runpy.run_path(str(self.dir / "boot/boot.py"))
        main = program["main"]
        main.__globals__["devices_dir"] = self.dir / "pci"
        with (
            mock.patch("subprocess.check_output", self.machine.check_output),
            mock.patch("subprocess.run", self.machine.run),
            mock.patch("os.geteuid", return_value=uid),
            mock.patch.object(sys, "argv", ["boot.py", action]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            try:
                main()
            except SystemExit as e:
                return e.code, out.getvalue()
        return None, out.getvalue()

    def refused(self, words: str) -> None:
        code, _ = self.boot()
        self.assertIn(words, str(code))
        self.assertEqual(self.machine.writes, [])

    def test_raises_only_the_listed_cards(self) -> None:
        code, out = self.boot()
        self.assertIsNone(code)
        self.assertEqual(self.machine.writes, [RAISED])
        self.assertEqual(out.splitlines()[1:], ["0 78 1053.000", "1 78 1053.000", "2 65 877.500"])
        self.assertIsNone(self.boot("status", uid=1000)[0])
        self.assertEqual(len(self.machine.writes), 1)

    def test_no_stock_cards(self) -> None:
        self.write(RAISED + STOCK, [])
        self.assertIsNone(self.boot()[0])

    def test_refusals_come_before_any_write(self) -> None:
        for field, value, words in (
            ("journal", b"NVRM: Xid (PCI:0000:01:00): 48\n", "Xid"),
            ("journal", b"", "journal"),
            ("used", 512, "occupied"),
            ("ecc", "Disabled", "ECC-disabled"),
            ("temp", 80, "hot"),
            ("clients", "4242\n", "active CUDA"),
        ):
            with self.subTest(field=field, value=value):
                self.machine = Machine()
                setattr(self.machine, field, value)
                self.refused(words)

    def test_missing_or_unlisted_card(self) -> None:
        self.write(RAISED, [])
        self.refused("not those of machine.json")
        self.write(RAISED, STOCK + ["0000:04:00.0"])
        self.refused("not those of machine.json")

    def test_card_listed_twice(self) -> None:
        self.write(RAISED, RAISED[:1])
        self.refused("list every V100 once")

    def test_another_agent(self) -> None:
        (self.dir / "agent").write_bytes(b"something else")
        self.refused("Unrecognized clock agent")

    def test_stock_card_found_raised(self) -> None:
        self.machine.ndiv[STOCK[0]] = 78
        self.refused("Stock verification failed")

    def test_clock_that_does_not_take(self) -> None:
        self.machine.sticks = False
        self.assertIn("off-target indices [0, 1]", str(self.boot()[0]))

    def test_unknown_state(self) -> None:
        self.machine.apply_exit = 4
        code, out = self.boot()
        self.assertEqual(code, 4)
        self.assertIn("STATE-UNKNOWN", out)

    def test_apply_needs_root(self) -> None:
        self.assertIn("Expected root", str(self.boot(uid=1000)[0]))
        self.assertEqual(self.machine.writes, [])

    def test_unit_holds_the_whole_program(self) -> None:
        subprocess.run([sys.executable, str(self.dir / "boot/build_unit.py")], check=True, stdout=subprocess.PIPE)
        unit = (self.dir / "boot/v100-hbm-clock.service").read_text()
        self.assertNotIn("__file__", unit)
        self.assertNotIn(str(self.dir / "boot"), unit)
        for b in RAISED + STOCK:
            self.assertIn(b, unit)


if __name__ == "__main__":
    unittest.main()
