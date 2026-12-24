"""Raise the memory clock of the listed V100s to 1,053 MHz at boot, and verify every card.

  boot.py apply    root only: check, write the cards under "raised", verify all cards
  boot.py status   read only: verify all cards
  boot.py raised   print the addresses under "raised" (used by undo.sh)

build_unit.py embeds this file, stock.py and machine.json in the systemd unit, so that nothing
loaded as root at boot comes from a folder an ordinary user can write to.
"""

import hashlib
import json
import os
import re
import subprocess as sp
import sys
from pathlib import Path

# build_unit.py replaces the two expressions below with the reviewed text itself.
machine = json.loads((Path(__file__).resolve().parent.parent / "machine.json").read_text())
stock_program = Path(__file__).with_name("stock.py").read_text()

devices_dir = Path("/sys/bus/pci/devices")
smi = "/usr/bin/nvidia-smi"
csv = "--format=csv,noheader,nounits"
RAISED_NDIV, STOCK_NDIV = 78, 65  # 13.5 MHz a step: 1,053 and 877.5 MHz

agent = Path(machine["agent"])
raised: list[str] = machine["raised"]
stock: list[str] = machine["stock"]


def check_lists() -> None:
    both = raised + stock
    if (
        not raised
        or len(set(both)) != len(both)
        or not all(re.fullmatch(r"0000:[0-9a-f]{2}:[0-9a-f]{2}[.][0-7]", b) for b in both)
    ):
        sys.exit("machine.json: list every V100 once, as 0000:bb:dd.f, and raise at least one")


def guard(prefix: list[str]) -> None:
    log = sp.check_output(
        prefix + ["/usr/bin/journalctl", "-k", "-b", "-q", "--no-pager", "-o", "cat"]
    )
    if not log or b"Xid" in log:
        sys.exit("Xid or unavailable kernel journal. Stop for operator review.")


def discover(idle: bool) -> list[str]:
    """Every card of machine.json is present and no other; with idle=True also empty, cool and with ECC on."""
    devices = set()
    for p in devices_dir.iterdir():
        if (p / "vendor").read_text().strip() == "0x10de" and (
            p / "device"
        ).read_text().strip() == "0x1db5":
            devices.add(p.name)
    if devices != set(raised + stock):
        sys.exit("The V100-SXM2-32GB cards present are not those of machine.json")
    rows = sp.check_output(
        [
            smi,
            "--query-gpu=index,pci.bus_id,memory.used,ecc.mode.current,ecc.mode.pending,temperature.gpu",
            csv,
        ],
        text=True,
    )
    table = {}
    for row in rows.splitlines():
        index, bus, used, ecc, pending, temp = (cell.strip() for cell in row.split(","))
        bdf = bus.lower().removeprefix("0000")
        if bdf not in devices or int(index) in table:
            sys.exit("PCI and driver enumeration disagree")
        if idle and (
            int(used) or ecc != "Enabled" or pending != "Enabled" or int(temp) >= 80
        ):
            sys.exit(
                "Refusing clock change on occupied, hot or ECC-disabled card " + index
            )
        table[int(index)] = bdf
    if set(table) != set(range(len(devices))) or set(table.values()) != devices:
        sys.exit("Incomplete GPU mapping")
    if idle and sp.check_output([smi, "--query-compute-apps=pid", csv]).strip():
        sys.exit("Refusing clock change with active CUDA clients")
    return [table[i] for i in range(len(table))]


def read_clocks(text: str, bdfs: list[str]) -> dict[str, tuple[int, float, float]]:
    clocks = {}
    for line in text.strip().splitlines():
        match = re.fullmatch(
            r"([0-9a-f]{2}:[0-9a-f]{2}[.][0-7]) · V100-SXM2-32GB · ([0-9]+[.][0-9]) MHz [(]NDIV ([0-9]+)[)] · metered ([0-9]+[.][0-9])",
            line,
        )
        if not match:
            raise ValueError("Unexpected clock status")
        address, nominal, ndiv, meter = match.groups()
        bdf = "0000:" + address
        if bdf in clocks:
            raise ValueError("Duplicate GPU status")
        clocks[bdf] = (int(ndiv), float(nominal), float(meter))
    if set(clocks) != set(bdfs):
        raise ValueError("Missing or foreign GPU status")
    return clocks


def stock_status(prefix: list[str]) -> dict[str, tuple[int, float, float]]:
    if not stock:
        return {}
    rows = sp.check_output(
        prefix + ["/usr/bin/python3", "-ISBu", "-c", stock_program] + stock, text=True
    ).splitlines()
    result = {}
    for line in rows:
        kind, bdf, ndiv, meter = line.split()
        if (
            kind != "STOCK"
            or ndiv != str(STOCK_NDIV)
            or abs(float(meter) - 877.5) > 1
            or bdf in result
        ):
            sys.exit("Stock verification failed")
        result[bdf] = (STOCK_NDIV, 877.5, float(meter))
    if set(result) != set(stock):
        sys.exit("Missing stock reading")
    return result


def main() -> None:
    check_lists()
    if sys.argv[1:] == ["raised"]:
        print("\n".join(raised))
        return
    boot = sys.argv[1:] == ["apply"]
    if (boot and os.geteuid() != 0) or (not boot and sys.argv[1:] != ["status"]):
        sys.exit("Expected root apply or status")
    prefix = [] if os.geteuid() == 0 else ["/usr/bin/sudo", "-n"]
    if hashlib.sha256(agent.read_bytes()).hexdigest() != machine["agent_sha256"]:
        sys.exit("Unrecognized clock agent")
    guard(prefix)
    bdfs = discover(boot)
    command = prefix + [str(agent)]
    args = [item for b in bdfs if b in raised for item in ("--card", b)]
    rc = 0
    if boot:
        stock_status(prefix)
        guard(prefix)
        if discover(True) != bdfs:
            sys.exit("Device list changed")
        rc = sp.run(command + ["apply"] + args, check=False).returncode
        if rc == 4 or rc < 0:
            print("STATE-UNKNOWN", file=sys.stderr)
            sys.exit(4)
        guard(prefix)
    result = sp.run(command + ["status"] + args, stdout=sp.PIPE, text=True, check=False)
    if result.returncode:
        print(result.stdout, file=sys.stderr)
        sys.exit(result.returncode)
    clocks = read_clocks(result.stdout, raised)
    guard(prefix)
    clocks.update(stock_status(prefix))
    guard(prefix)
    print("index NDIV metered_MHz")
    failed = []
    for i, b in enumerate(bdfs):
        n, nom, meter = clocks[b]
        print(i, n, f"{meter:.3f}")
        target = RAISED_NDIV if b in raised else STOCK_NDIV
        if n != target or nom != target * 13.5 or abs(meter - nom) > 1:
            failed.append(i)
    if rc or failed:
        sys.exit(f"Apply exit {rc}, off-target indices {failed}")


if __name__ == "__main__":
    main()
