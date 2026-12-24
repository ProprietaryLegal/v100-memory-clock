"""The two systemd units: one sets the listed clocks at boot, one checks the machine before a model server starts.

Each unit holds cards.py and machine.json inside itself, so root loads nothing at boot from a folder an
ordinary user can change. After a change to either, write and install the units again.
"""

import json
import re
from pathlib import Path

import cards

CLOCK, CHECK = "v100-hbm-clock.service", "v100-hbm-check.service"

UNIT = """[Unit]
Description={description}
{order}{on_failure}
[Service]
Type=oneshot
User=root
Restart=no
TimeoutStartSec=infinity
StandardOutput=journal
StandardError=journal
{more}ExecStart=:/usr/bin/python3 -ISBu -c "{program}"
"""


def embed(command: str, machine_text: str) -> str:
    """cards.py with machine.json and one command, as the argument of `python3 -c` in a unit file."""
    program = Path(cards.__file__).read_text()
    program += f"\n\nraise SystemExit(finish(lambda: {command}(parse_machine({machine_text!r}))))\n"
    lines = program.splitlines()
    # systemd folds a backslash and a line end into one space. It stands before the escaped line end, so the
    # indentation of the program is unaltered.
    compile(" \n".join(lines), "unit", "exec")
    return "\\\n\\n".join(json.dumps(line, ensure_ascii=False)[1:-1] for line in lines).replace("%", "%%")


def build(machine_text: str, on_failure: str) -> cards.Ending:
    if on_failure != "none" and not re.fullmatch(r"[A-Za-z0-9:_.@%\\-]+\.(service|target)", on_failure):
        raise cards.Ending(cards.Kind.REFUSED, f"{on_failure!r} is not the name of a service or target")
    failure = "" if on_failure == "none" else f"OnFailure={on_failure}\n"
    clock = UNIT.format(
        description="Set the listed V100 memory clocks and verify every card",
        order="Requires=nvidia-persistenced.service\nAfter=nvidia-persistenced.service\n",
        on_failure=failure,
        more="RemainAfterExit=yes\n",
        program=embed("apply", machine_text),
    )
    check = UNIT.format(
        description="Check that every V100 is as listed",
        order=f"After={CLOCK}\n",
        on_failure=failure,
        more="",  # it does not stay active, so it runs again at every start of the server that requires it
        program=embed("check", machine_text),
    )
    Path(CLOCK).write_text(clock + "\n[Install]\nWantedBy=multi-user.target\n")
    Path(CHECK).write_text(check)
    return cards.Ending(cards.Kind.PASS, f"wrote {CLOCK} and {CHECK} here; nothing is installed")


def undo(machine: cards.Machine) -> cards.Ending:
    every = list(machine.cards)
    cards.ready_to_restore(machine, every)
    cards.output(cards.privileged(["systemctl", "disable", CLOCK]))
    return cards.restore(machine, every)
