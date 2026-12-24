"""check, apply, restore and history through the real command line, with a pretend machine."""

import json
import unittest
from pathlib import Path

from pretend import A, B, HISTORY, OLD, RAISED, Case

XID = "NVRM: Xid (PCI:0000:02:00): 31, pid=4242, name=python3, Ch 00000010\n"


class CheckTest(Case):
    def test_as_listed(self) -> None:
        printed = self.ends(0, "PASS", "check")
        self.assertIn("1053.0 MHz", printed)
        self.assertEqual(self.machine.state["writes"], [])

    def test_a_busy_card_is_fine_for_check(self) -> None:
        self.machine.state["cards"][A].update(used=30000, clients=[4242])
        self.ends(0, "PASS", "check")

    def test_everything_that_is_not_as_listed(self) -> None:
        for change, words in (
            ({"ndiv": 78}, "1053.0 MHz"),
            ({"meter_off": True}, "no healthy clock reading"),
            (
                {"now": {"corrected device_memory": 1}},
                "corrected memory 1, corrected total 1 since the driver was loaded",
            ),
            ({"now": {"uncorrected l2_cache": 1}}, "uncorrected L2 1"),
            ({"life": {"corrected device_memory": 7}}, "corrected memory 7 in its life"),
            ({"pages": [["0x1", "now", "Single Bit ECC"]]}, "single-bit pages 1"),
            ({"pending": "Yes"}, "waiting"),
            ({"recovery": "Reset"}, "Reset"),
            ({"power_limit": 300}, "300"),
            ({"ecc": "Disabled"}, "ECC"),
            ({"temperature": 80}, "80 C"),
            ({"memory_temperature": 83}, "83 C"),
            ({"lost": True}, "does not see"),
            ({"device": "0x1DB110DE"}, "not a V100-SXM2-32GB"),
        ):
            with self.subTest(change=change):
                self.setUp()
                self.machine.state["cards"][A].update(change)
                printed = self.ends(1, "FAIL", "check")
                self.assertIn(words, printed)
                self.assertIn(A, printed)

    def test_unlisted_card(self) -> None:
        del self.machine.listing["cards"][B]
        self.assertIn("not in machine.json", self.ends(1, "FAIL", "check"))

    def test_history_that_reads_zero_is_no_fault(self) -> None:
        self.machine.state["cards"][OLD]["life"] = {}
        self.ends(0, "PASS", "check")

    def test_what_cannot_be_read_is_not_a_pass(self) -> None:
        self.machine.state["smi_broken"] = True
        self.ends(6, "INCONCLUSIVE", "check")

    def test_recovery_action_not_given(self) -> None:
        self.machine.state["cards"][A]["recovery"] = "[N/A]"
        self.ends(1, "FAIL", "check")

    def test_xid(self) -> None:
        self.machine.journal += XID
        self.ends(14, "XID", "check")

    def test_acknowledged_xid(self) -> None:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text()
        self.machine.journal += XID
        acknowledged = self.machine.folder / "acknowledged"
        acknowledged.write_text(boot + XID)
        self.ends(0, "PASS", "check")
        self.machine.journal += XID  # the same line a second time is a second fault
        self.ends(14, "XID", "check")
        self.machine.journal = XID
        acknowledged.write_text("another start\n" + XID)
        self.ends(14, "XID", "check")

    def test_empty_kernel_log(self) -> None:
        self.machine.journal = ""
        self.ends(6, "INCONCLUSIVE", "check")

    def test_never_prints_a_card_identifier(self) -> None:
        self.assertNotIn("GPU-", self.ends(0, "PASS", "check") + self.ends(0, "PASS", "history"))


class ApplyTest(Case):
    def setUp(self) -> None:
        super().setUp()
        self.machine.listing["cards"][A]["ndiv"] = 78
        self.machine.listing["cards"][B]["ndiv"] = 74

    def test_a_clock_per_card(self) -> None:
        self.ends(0, "PASS", "apply")
        self.assertEqual(self.machine.state["writes"], [["apply", 74, [B]], ["apply", 78, [A]]])
        self.assertEqual(self.machine.ndiv(), {A: 78, B: 74, RAISED: 78, OLD: 65})
        self.ends(0, "PASS", "check")
        self.ends(0, "PASS", "apply")
        self.assertEqual(len(self.machine.state["writes"]), 2)

    def test_a_card_listed_at_stock_is_brought_there(self) -> None:
        self.machine.listing["cards"][RAISED]["ndiv"] = 65
        self.ends(0, "PASS", "apply")
        self.assertIn(["restore", 65, [RAISED]], self.machine.state["writes"])

    def test_refusals_come_before_any_write(self) -> None:
        for change, code, words in (
            (lambda m: m.state["cards"][OLD].update(used=512), 2, "in use"),
            (lambda m: m.state["cards"][OLD].update(clients=[4242]), 2, "in use"),
            (lambda m: m.state["cards"][OLD].update(ecc="Disabled"), 2, "ECC"),
            (lambda m: m.state["cards"][OLD].update(pending="Yes"), 2, "waiting"),
            (lambda m: m.state["cards"][OLD].update(recovery="Drain and Reset"), 2, "Drain and Reset"),
            (lambda m: m.state["cards"][OLD].update(temperature=80), 2, "80 C"),
            (lambda m: m.state["cards"][OLD].update(lost=True), 2, "does not see"),
            (lambda m: m.state["cards"][OLD].update(now={"corrected device_memory": 1}), 2, "corrected memory 1"),
            (lambda m: m.state["cards"][OLD].update(meter_off=True), 2, "no healthy clock reading"),
            (lambda m: m.listing["cards"].pop(OLD), 2, "not in machine.json"),
            (lambda m: m.listing.update(agent_sha256="0" * 64), 2, "not the agent"),
            (lambda m: setattr(m, "journal", XID), 14, "Xid"),
        ):
            with self.subTest(words=words):
                self.setUp()
                change(self.machine)
                self.assertIn(words, self.ends(code, "XID" if code == 14 else "REFUSED", "apply"))
                self.assertEqual(self.machine.state["writes"], [])

    def test_a_clock_that_does_not_take_puts_the_changed_cards_back(self) -> None:
        self.machine.state["agent_exit"] = {"apply 78": 3}
        self.ends(1, "FAIL", "apply")
        self.assertEqual(self.machine.ndiv(), {A: 65, B: 65, RAISED: 78, OLD: 65})

    def test_a_signal_never_cuts_a_write_short(self) -> None:
        self.machine.state["signal_on"] = "apply 74"
        self.assertIn("SIGTERM", self.ends(1, "FAIL", "apply"))
        self.assertEqual(self.machine.state["writes"], [["apply", 74, [B]], ["restore", 65, [B]]])

    def test_an_agent_that_was_replaced_after_the_first_write(self) -> None:
        """Card B is raised and can no longer be put back: that is an unknown state, not a refusal."""
        self.machine.state["replaced_after"] = "apply 74"
        self.assertIn("not the agent", self.ends(4, "STATE UNKNOWN", "apply"))

    def test_unknown_state(self) -> None:
        self.machine.state["agent_exit"] = {"apply 74": 4}
        self.ends(4, "STATE UNKNOWN", "apply")
        self.assertEqual(self.machine.state["writes"], [["apply", 74, [B]]])

    def test_xid_during_the_change(self) -> None:
        self.machine.state["xid_on"] = "apply 74"
        self.ends(14, "XID", "apply")
        self.assertEqual(self.machine.state["writes"], [["apply", 74, [B]]])


class RestoreTest(Case):
    def test_every_raised_card(self) -> None:
        self.ends(0, "PASS", "restore")
        self.assertEqual(self.machine.state["writes"], [["restore", 65, [RAISED]]])
        self.assertEqual(set(self.machine.ndiv().values()), {65})

    def test_one_card(self) -> None:
        self.machine.state["cards"][A]["ndiv"] = 78
        self.ends(0, "PASS", "restore", A)
        self.assertEqual(self.machine.ndiv()[RAISED], 78)

    def test_a_failing_card_can_still_go_back(self) -> None:
        self.machine.state["cards"][RAISED].update(
            now={"corrected device_memory": 9}, pending="Yes", temperature=81, recovery="Reset"
        )
        self.ends(0, "PASS", "restore")
        self.assertEqual(self.machine.ndiv()[RAISED], 65)

    def test_exit_3_is_not_stock(self) -> None:
        self.machine.state["agent_exit"] = {"restore 65": 3}
        printed = self.ends(4, "STATE UNKNOWN", "restore")
        self.assertIn("1053.0 MHz", printed.strip().splitlines()[-1])

    def test_refused_on_a_busy_card_and_after_an_xid(self) -> None:
        self.machine.state["cards"][RAISED]["used"] = 1
        self.ends(2, "REFUSED", "restore")
        self.machine.journal += XID
        self.ends(14, "XID", "restore")
        self.assertEqual(self.machine.state["writes"], [])


class HistoryTest(Case):
    def test_counts_by_place_and_dates(self) -> None:
        printed = self.ends(0, "PASS", "history")
        self.assertIn("Tue Jan  6 10:00:00 2026", printed)
        self.assertIn("Double Bit ECC", printed)
        [line] = [w for w in printed.splitlines() if '"known"' in w]
        self.assertEqual(json.loads("{" + line.strip() + "}"), {"known": HISTORY})

    def test_the_total_alone_is_never_asked_for(self) -> None:
        self.machine.state["cards"][OLD]["total_silent"] = True
        self.assertIn('"corrected memory": 1199', self.ends(0, "PASS", "history"))


class ListTest(Case):
    def test_machine_json_that_makes_no_sense(self) -> None:
        for change, words in (
            (lambda j: j["cards"][A].update(ndiv=79), "65 to 78"),
            (lambda j: j["cards"][A].update(ndiv=64), "65 to 78"),
            (lambda j: j["cards"][A].update(ndiv=78.0), "65 to 78"),
            (lambda j: j["cards"][A].update(nidv=78), "nidv"),
            (lambda j: j["cards"][A].pop("ndiv"), "ndiv"),
            (lambda j: j["cards"][A].update(known={"corrected memroy": 1}), "corrected memroy"),
            (lambda j: j["cards"].update({"01:00.0": {"ndiv": 65}}), "0000:bb:dd.f"),
            (lambda j: j.update(cards={}), "every V100"),
            (lambda j: j.update(agent_sha256="PUT"), "sha256"),
            (lambda j: j.pop("power_limit_w"), "power_limit_w"),
        ):
            with self.subTest(words=words):
                self.setUp()
                change(self.machine.listing)
                self.assertIn(words, self.ends(2, "REFUSED", "apply"))
                self.assertEqual(self.machine.state["writes"], [])


if __name__ == "__main__":
    unittest.main()
