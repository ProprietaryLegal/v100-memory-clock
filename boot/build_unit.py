"""Write v100-hbm-clock.service with boot.py, stock.py and machine.json inside it. Installs nothing."""

import json
import re
from pathlib import Path

root = Path(__file__).resolve().parent
machine = json.loads((root.parent / "machine.json").read_text())
if not re.fullmatch(r"[0-9a-f]{64}", machine["agent_sha256"]):
    raise SystemExit("machine.json: agent_sha256 is not a sha256")
program = (root / "boot.py").read_text()
for expression, value in (
    ('json.loads((Path(__file__).resolve().parent.parent / "machine.json").read_text())', machine),
    ('Path(__file__).with_name("stock.py").read_text()', (root / "stock.py").read_text()),
):
    assert program.count(expression) == 1
    program = program.replace(expression, repr(value))
assert "__file__" not in program
lines = program.splitlines()
# systemd folds each backslash-newline to one space. Put it before the
# escaped newline so Python indentation is unaltered.
compile(" \n".join(lines), "unit", "exec")
escaped = "\\\n\\n".join(json.dumps(line, ensure_ascii=False)[1:-1] for line in lines)
escaped = escaped.replace("%", "%%")
(root / "v100-hbm-clock.service").write_text(f"""[Unit]
Description=Raise the V100 memory clock on the listed cards and verify every card
Requires=nvidia-persistenced.service
After=nvidia-persistenced.service

[Service]
Type=oneshot
User=root
RemainAfterExit=yes
Restart=no
TimeoutStartSec=infinity
StandardOutput=journal
StandardError=journal
ExecStart=:/usr/bin/python3 -ISBu -c "{escaped}" apply

[Install]
WantedBy=multi-user.target
""")
print(root / "v100-hbm-clock.service")
