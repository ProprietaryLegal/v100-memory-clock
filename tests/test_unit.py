"""The boot unit: written, read back as systemd would, and its embedded program run against the pretend machine."""

import json
import re
import subprocess as sp
import sys
import unittest

from pretend import A, B, OLD, RAISED, ROOT, Case


def embedded(unit: str) -> tuple[list[str], str]:
    """The ExecStart words as systemd understands them: C escapes in double quotes, %% for %, line ends folded to a space."""
    text = unit.replace("\\\n", " ")
    [line] = re.findall(r"^ExecStart=(.*)$", text, re.M)
    match = re.fullmatch(r':(\S+) (\S+) -c "(.*)"', line)
    assert match, line[:200]
    program = re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), match[3].replace("%%", "%"))
    return [match[1], match[2]], program


class UnitTest(Case):
    def build(self, on_failure: str = "tell-me@%n.service") -> tuple[str, str]:
        self.machine.listing["cards"][A]["ndiv"] = 78
        self.ends(0, "PASS", "unit", "--on-failure", on_failure)
        return tuple((self.machine.folder / f"v100-hbm-{name}.service").read_text() for name in ("clock", "check"))

    def run_embedded(self, unit: str) -> sp.CompletedProcess:
        _, program = embedded(unit)
        return sp.run(
            [sys.executable, "-ISBu", "-c", program], cwd="/", env=self.machine.environment(), stdout=sp.PIPE, stderr=sp.STDOUT, text=True
        )  # fmt: skip

    def after(self) -> dict:
        return json.loads((self.machine.folder / "state.json").read_text())

    def test_the_embedded_programs_do_their_work(self) -> None:
        clock, check = self.build()
        early = self.run_embedded(check)
        self.assertEqual(early.returncode, 1, early.stdout)  # card A is not raised yet
        done = self.run_embedded(clock)
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(self.after()["writes"], [["apply", 78, [A]]])
        late = self.run_embedded(check)
        self.assertEqual(late.returncode, 0, late.stdout)

    def test_a_failure_reaches_the_unit_that_was_named(self) -> None:
        for unit in self.build():
            self.assertIn("\nOnFailure=tell-me@%n.service\n", unit)

    def test_silence_must_be_asked_for(self) -> None:
        code, printed = self.machine.run("unit")
        self.assertNotEqual(code, 0)
        self.assertIn("--on-failure", printed)
        for unit in self.build("none"):
            self.assertNotIn("OnFailure", unit)
        self.ends(2, "REFUSED", "unit", "--on-failure", "a.service\nExecStart=/bin/true")

    def test_nothing_is_loaded_from_a_folder(self) -> None:
        for unit in self.build():
            words, program = embedded(unit)
            self.assertEqual(words, ["/usr/bin/python3", "-ISBu"])
            self.assertNotIn("__file__", program)
            self.assertNotIn(str(ROOT), unit)
            self.assertLess(len(program.encode()), 128 * 1024)  # the kernel's limit for one argument

    def test_undo(self) -> None:
        self.machine.listing["cards"][A]["ndiv"] = 78
        self.ends(0, "PASS", "apply")
        self.ends(0, "PASS", "undo")
        self.assertEqual(self.machine.state["systemctl"], [["disable", "v100-hbm-clock.service"]])
        self.assertEqual(self.machine.ndiv(), dict.fromkeys((A, B, RAISED, OLD), 65))

    def test_undo_on_a_busy_card_changes_nothing(self) -> None:
        self.machine.state["cards"][RAISED]["used"] = 5
        self.ends(2, "REFUSED", "undo")
        self.assertEqual((self.machine.state["systemctl"], self.machine.state["writes"]), ([], []))


if __name__ == "__main__":
    unittest.main()
