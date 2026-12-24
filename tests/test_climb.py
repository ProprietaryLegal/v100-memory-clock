"""`climb` from its command line to its verdict, with a pretend machine and pretend workers."""

import json
import re
import time
import unittest

from pretend import A, B, OLD, RAISED, Case

STOCK = {A: 65, B: 65, RAISED: 78, OLD: 65}
STEPS = (69, 72, 75, 77, 78)


class ClimbTest(Case):
    def go(self, code: int, word: str, scenario: dict | None = None, *more: str, **env: str) -> str:
        self.machine.state["scenario"] = scenario or {}
        return self.ends(code, word, "climb", "--go", *more, A, B, **env)

    def back_at_stock(self) -> None:
        self.assertEqual(self.machine.ndiv(), STOCK)
        self.assertEqual(self.machine.state["writes"][-1][0], "restore")

    def test_proof_run_changes_nothing(self) -> None:
        printed = self.ends(0, "PROOF PASSED", "climb", A, B)
        self.assertEqual(self.machine.state["writes"], [])
        self.assertIn("nothing was changed", printed)

    def test_pass_first_card_alone_then_the_rest(self) -> None:
        self.go(0, "PASS")
        self.assertEqual(
            self.machine.state["writes"], [["apply", n, [A]] for n in STEPS] + [["apply", n, [B]] for n in STEPS]
        )
        self.assertEqual(self.machine.ndiv(), {A: 78, B: 78, RAISED: 78, OLD: 65})
        [run] = self.machine.folder.glob("climb-*")
        self.assertEqual(
            [re.sub(r"^\d+-", "", p.name) for p in sorted(run.iterdir()) if p.is_dir()],
            ["proof"]
            + [f"sweep-{n}-first" for n in STEPS]
            + [f"sweep-{n}-rest" for n in STEPS]
            + ["patterns", "load", "hot-sweep", "patterns-again"],
        )

    def test_lower_top(self) -> None:
        self.go(0, "PASS", None, "--to", "74")
        self.assertEqual([w[1] for w in self.machine.state["writes"]], [69, 72, 74] * 2)

    def test_corrected_error_at_a_middle_step(self) -> None:
        printed = self.go(1, "FAIL", {f"sweep-75-first/{A}": {"now": {"corrected device_memory": 1}}})
        self.assertIn("corrected memory 1", printed)
        self.assertIn("1012.5", printed)
        self.assertEqual(
            self.machine.state["writes"], [["apply", n, [A]] for n in (69, 72, 75)] + [["restore", 65, [A]]]
        )
        self.back_at_stock()

    def test_lifetime_count_that_grows_is_a_failure(self) -> None:
        self.go(1, "FAIL", {f"sweep-72-rest/{B}": {"life": {"corrected device_memory": 1}}})
        self.back_at_stock()

    def test_history_that_reads_lower_and_a_total_that_appears_do_not_stop_it(self) -> None:
        self.machine.state["cards"][OLD]["total_silent"] = True
        self.go(0, "PASS", {
            f"sweep-72-first/{A}": {"card": OLD, "life": {}, "passes": True},
            f"sweep-75-first/{A}": {"card": OLD, "life": {"corrected device_memory": 1199, "uncorrected device_memory": 3025}, "total_silent": False, "passes": True},
        })  # fmt: skip

    def test_new_retired_page(self) -> None:
        printed = self.go(1, "FAIL", {f"patterns/{B}": {"pages": [["0x1", "now", "Double Bit ECC"]], "pending": "Yes"}})
        self.assertIn("double-bit pages 1", printed)
        self.back_at_stock()

    def test_wrong_word(self) -> None:
        self.assertIn("3 words wrong", self.go(1, "FAIL", {f"sweep-77-rest/{B}": "mismatch"}))
        self.back_at_stock()

    def test_80_degrees_is_called_heat(self) -> None:
        printed = self.go(1, "FAIL", {f"hot-sweep/{A}": {"temperature": 80}})
        self.assertIn("heat, not a memory error", printed)
        self.back_at_stock()

    def test_hot_memory_is_called_heat(self) -> None:
        self.assertIn("heat, not a memory error", self.go(1, "FAIL", {f"patterns/{A}": {"memory_temperature": 83}}))
        self.back_at_stock()

    def test_xid_writes_no_clock(self) -> None:
        printed = self.go(14, "XID", {f"sweep-78-first/{A}": "xid"})
        self.assertEqual(self.machine.state["writes"][-1], ["apply", 78, [A]])
        self.assertEqual(self.machine.ndiv()[A], 78)
        self.assertIn("1053.0", printed.strip().splitlines()[-1])

    def test_xid_during_the_way_back(self) -> None:
        self.machine.state["xid_on"] = "restore 65"
        self.go(14, "XID", {f"sweep-72-first/{A}": "mismatch"})

    def test_program_killed_at_a_raised_clock(self) -> None:
        self.go(5, "NOT TESTED", {f"patterns/{A}": "kill program"})
        self.back_at_stock()

    def test_a_fault_of_the_keeper_itself(self) -> None:
        self.assertIn("a fault of this program", self.go(5, "NOT TESTED", {f"patterns/{A}": "fault in the keeper"}))
        self.back_at_stock()

    def test_killed_keeper(self) -> None:
        """The test process then does the keeper's work."""
        self.machine.state["scenario"] = {f"patterns/{A}": "kill keeper"}
        self.assertEqual(self.machine.run("climb", "--go", A, B)[0], -9)
        [run] = self.machine.folder.glob("climb-*")
        deadline = time.monotonic() + 60
        while "VERDICT" not in (run / "log").read_text() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertRegex((run / "log").read_text(), "VERDICT NOT TESTED: .*killed.*verified at stock")
        self.machine.state = json.loads((self.machine.folder / "state.json").read_text())
        self.back_at_stock()

    def test_terminated(self) -> None:
        self.assertIn("SIGTERM", self.go(5, "NOT TESTED", {f"patterns/{A}": "term program"}))
        self.back_at_stock()

    def test_closed_terminal(self) -> None:
        self.assertIn("SIGHUP", self.go(5, "NOT TESTED", {f"load/{A}": "close terminal"}))
        self.back_at_stock()

    def test_error_during_a_crash_still_counts_as_a_failure(self) -> None:
        self.machine.state["scenario_note"] = "a count outranks every other word"
        printed = self.go(
            1, "FAIL", {f"patterns/{A}": "kill program", f"patterns/{B}": {"now": {"uncorrected device_memory": 2}}}
        )
        self.assertIn("uncorrected memory 2", printed)
        self.back_at_stock()

    def test_worker_that_never_starts(self) -> None:
        printed = self.go(5, "NOT TESTED", {f"load/{B}": "never starts"}, V100_START="3")
        self.assertIn("not ready", printed)
        self.back_at_stock()

    def test_worker_that_cannot_start_before_any_change(self) -> None:
        self.go(5, "NOT TESTED", {f"proof/{OLD}": "setup"})
        self.assertEqual(self.machine.state["writes"], [])

    def test_worker_that_dies_without_a_reason(self) -> None:
        self.go(6, "INCONCLUSIVE", {f"sweep-78-rest/{B}": "dies"})
        self.back_at_stock()

    def test_worker_that_ends_without_its_receipt(self) -> None:
        self.go(6, "INCONCLUSIVE", {f"sweep-69-first/{A}": "no receipt"})
        self.back_at_stock()

    def test_cards_that_disagree_on_the_reference(self) -> None:
        self.assertIn("do not agree", self.go(5, "NOT TESTED", {f"proof/{OLD}": "other product"}))
        self.assertEqual(self.machine.state["writes"], [])

    def test_step_that_does_not_take(self) -> None:
        self.machine.state["agent_exit"] = {"apply 75": 3}
        self.assertIn("1012.5", self.go(5, "NOT TESTED"))
        self.back_at_stock()

    def test_agent_that_loses_a_card(self) -> None:
        self.machine.state["agent_exit"] = {"apply 75": 4}
        self.go(4, "STATE UNKNOWN")
        self.assertEqual(self.machine.state["writes"][-1], ["apply", 75, [A]])

    def test_restore_that_fails_says_what_the_clock_is(self) -> None:
        self.machine.state["agent_exit"] = {"restore 65": 3}
        printed = self.go(4, "STATE UNKNOWN", {f"sweep-72-first/{A}": "mismatch"})
        self.assertIn("972.0 MHz", printed.strip().splitlines()[-1])

    def test_no_temperature_reading(self) -> None:
        self.go(5, "NOT TESTED", {f"patterns/{A}": {"memory_temperature": "[Unknown Error]"}})

    def test_load_that_never_settles_is_heat(self) -> None:
        # Every reading of the pretend card is hotter than the one before, up to 79 C.
        self.machine.state["cards"][A]["temperature"] = 40
        printed = self.go(1, "FAIL", {f"load/{A}": {"now": {}, "warming": True, "passes": True}}, V100_LOAD_MOST="2")
        self.assertIn("still getting hotter", printed)
        self.back_at_stock()

    def test_refusals_before_any_write(self) -> None:
        for words, message in (
            (["climb", "--go", RAISED], "listed at stock"),
            (["climb", "--go", "0000:09:00.0"], "not in machine.json"),
            (["climb", "--go", A, A], "twice"),
            (["climb", "--go", "--to", "79", A], "66 to 78"),
        ):
            with self.subTest(words=words):
                self.assertIn(message, self.ends(2, "REFUSED", *words))
                self.assertEqual(self.machine.state["writes"], [])

    def test_verdict_is_kept_in_the_run_folder(self) -> None:
        self.go(1, "FAIL", {f"sweep-69-first/{A}": "mismatch"})
        [run] = self.machine.folder.glob("climb-*")
        self.assertIn("VERDICT FAIL", (run / "log").read_text())
        self.assertEqual(json.loads((run / "clocks.json").read_text()), {A: 69})


if __name__ == "__main__":
    unittest.main()
