"""The real agent in its simulation (no hardware, no root): its words and exit codes are what cards.py expects.

Skipped until the agent is built: cd agent && cargo build --release --locked
V100_AGENT may name another build of it.
"""

import os
import subprocess as sp
import sys
import unittest
from pathlib import Path

from pretend import ROOT

sys.path.insert(0, str(ROOT / "clock"))
import cards  # noqa: E402

AGENT = Path(os.environ.get("V100_AGENT", ROOT / "agent/target/release/v100-unlock"))
SIMULATED = "V100-SXM2-16GB"  # the model its simulated cards have


@unittest.skipUnless(AGENT.exists(), "the agent is not built")
class AgentTest(unittest.TestCase):
    def agent(self, *words: str) -> sp.CompletedProcess:
        return sp.run([str(AGENT), *words], stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT, text=True)

    def test_status_is_read_as_it_is_printed(self) -> None:
        done = self.agent("status", "--simulate", "2")
        self.assertEqual(done.returncode, 0)
        clocks = cards.parse_status(done.stdout, SIMULATED)
        self.assertEqual({bdf: clock.ndiv for bdf, clock in clocks.items()}, {"0000:04:00.0": 65, "0000:05:00.0": 65})
        self.assertAlmostEqual(clocks["0000:04:00.0"].metered, 877.5, delta=1)
        self.assertEqual(cards.parse_status(done.stdout), {})  # another model is no answer

    def test_an_unhealthy_line_is_no_reading(self) -> None:
        line = "04:00.0 · V100-SXM2-32GB · 1053.0 MHz (NDIV 78) · metered 1053.0"
        self.assertEqual(cards.parse_status(line)["0000:04:00.0"].ndiv, 78)
        for wrong in (
            line.replace("metered 1053.0", "metered 1000.4, expected 1053.0"),
            line.replace("NDIV 78", "NDIV 65"),
            line.replace("metered 1053.0", "metered 1051.9"),
        ):
            self.assertEqual(cards.parse_status(wrong), {})

    def test_every_clock_we_allow_is_taken(self) -> None:
        for ndiv in range(cards.STOCK, cards.HIGHEST + 1):
            done = self.agent("apply", "--ndiv", str(ndiv), "--simulate", "1")
            self.assertEqual(done.returncode, 0, done.stdout)
            self.assertIn(cards.megahertz(ndiv), done.stdout)

    def test_restore_and_refusal(self) -> None:
        self.assertEqual(self.agent("restore", "--card", "0000:04:00.0", "--simulate", "1").returncode, 0)
        self.assertEqual(self.agent("apply", "--card", "0000:09:00.0", "--simulate", "1").returncode, 2)


if __name__ == "__main__":
    unittest.main()
