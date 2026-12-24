"""Pretend nvidia-smi, journalctl, sudo, systemctl and clock agent, for the CPU tests.

pretend.py links this one file under each of those names. The pretend machine is the file state.json in
the folder V100_STANDIN. The agent's words are those of the real one: test_agent.py holds the two together.
"""

import fcntl
import json
import os
import sys
import time
from pathlib import Path

folder = Path(os.environ["V100_STANDIN"])


def change(edit):
    """Read, edit and write the state under a lock; returns what `edit` returns."""
    with open(folder / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads((folder / "state.json").read_text())
        result = edit(state)
        (folder / "state.new").write_text(json.dumps(state))
        (folder / "state.new").replace(folder / "state.json")
        return result


def state():
    return change(lambda s: s)


def option(name):
    for i, word in enumerate(sys.argv):
        if word == name:
            return sys.argv[i + 1]
        if word.startswith(name + "="):
            return word.split("=", 1)[1]
    return None


def warm_up(s):
    """A card marked "warming" gains 15 C a second, up to 79."""
    for card in s["cards"].values():
        if card.get("warming"):
            since = card.setdefault("warming_since", time.time())
            card["temperature"] = min(79, 40 + int(15 * (time.time() - since)))
    return s


def nvidia_smi():
    now = change(warm_up)
    time.sleep(now.get("smi_delay", 0))
    if now.get("smi_broken"):
        sys.exit("Unable to determine the device handle for GPU: Unknown Error")
    cards = {b: c for b, c in now["cards"].items() if not c.get("lost")}
    if option("--query-compute-apps"):
        for bdf, card in cards.items():
            for pid in card["clients"]:
                print(f"0000{bdf.upper()}, {pid}")
        return
    if option("--query-retired-pages"):
        for bdf, card in cards.items():
            for address, when, cause in card["pages"]:
                print(f"0000{bdf.upper()}, {address}, {when}, {cause}")
        return
    fields = option("--query-gpu").split(",")
    # What 1CatAI saw on driver 580.178.04: the lifetime total reads 0 unless device_memory is asked for too.
    blind = not any(f.endswith("aggregate.device_memory") for f in fields)
    for bdf, card in cards.items():
        print(", ".join(str(value(field, bdf, card, blind)) for field in fields))


def value(field, bdf, card, blind):
    if field.startswith("ecc.errors."):
        _, _, kind, scope, place = field.split(".")
        counts = card["now" if scope == "volatile" else "life"]
        if place == "total":
            own = sum(n for name, n in counts.items() if name.startswith(kind + " "))
            return 0 if scope == "aggregate" and (blind or card.get("total_silent")) else own
        if place == "texture_memory":
            return "[N/A]"
        return counts.get(f"{kind} {place}", 0)
    double = [p for p in card["pages"] if p[2] == "Double Bit ECC"]
    return {
        "pci.bus_id": "0000" + bdf.upper(),
        "pci.device_id": card["device"],
        "uuid": card["uuid"],
        "temperature.gpu": card["temperature"],
        "temperature.memory": card["memory_temperature"],
        "power.draw": "100.00",
        "power.limit": f"{card['power_limit']:.2f}",
        "memory.used": card["used"],
        "ecc.mode.current": card["ecc"],
        "ecc.mode.pending": card["ecc"],
        "retired_pages.single_bit_ecc.count": len(card["pages"]) - len(double),
        "retired_pages.double_bit.count": len(double),
        "retired_pages.pending": card["pending"],
        "gpu_recovery_action": card["recovery"],
    }[field]


def journalctl():
    sys.stdout.write((folder / "journal").read_text())


def sudo():
    words = sys.argv[1:]
    assert words[0] == "-n", "sudo must never ask for a password"
    os.execvp(words[1], words[1:])


def systemctl():
    change(lambda s: s["systemctl"].append(sys.argv[1:]))


def agent():
    action = sys.argv[1]
    cards = [sys.argv[i + 1] for i, word in enumerate(sys.argv) if word == "--card"]
    ndiv = {"apply": int(option("--ndiv") or 78), "restore": 65, "status": None}[action]

    if state().get("signal_on") == f"{action} {ndiv}":
        os.kill(os.getppid(), 15)  # the program, while its agent is still writing
        time.sleep(0.5)

    def act(s):
        if action == "status":
            return 0
        s["writes"].append([action, ndiv, cards])
        code = s["agent_exit"].get(f"{action} {ndiv}", 0)
        if code == 0:
            for bdf in cards:
                s["cards"][bdf]["ndiv"] = ndiv
        if s.get("replaced_after") == f"{action} {ndiv}":
            with open(__file__, "a") as program:
                program.write("# another file now\n")
        if s.get("xid_on") == f"{action} {ndiv}":
            with open(folder / "journal", "a") as log:
                log.write("NVRM: Xid (PCI:0000:01:00): 48, pid='<unknown>', name=<unknown>, DBE\n")
        return code

    code = change(act)
    if action == "status":
        for bdf in sorted(cards):
            at = state()["cards"][bdf]
            mhz = 13.5 * at["ndiv"]
            if at.get("meter_off"):
                print(
                    f"{bdf[5:]} · V100-SXM2-32GB · {mhz:.1f} MHz (NDIV {at['ndiv']}) · metered {mhz * 0.95:.1f}, expected {mhz:.1f}"
                )
                code = 1
            else:
                print(f"{bdf[5:]} · V100-SXM2-32GB · {mhz:.1f} MHz (NDIV {at['ndiv']}) · metered {mhz:.1f}")
    sys.exit(code)


if __name__ == "__main__":
    {"nvidia-smi": nvidia_smi, "journalctl": journalctl, "sudo": sudo, "systemctl": systemctl, "agent": agent}[
        Path(sys.argv[0]).name
    ]()
