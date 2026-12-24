# V100 memory clock: +20 %, set and verified at every boot

This is how PLI Labs runs the memory of its Tesla V100-SXM2-32GB cards at **1,053 MHz instead of 877.5 MHz**, with ECC left on. In our tests memory reads went from 868 to 1,039 GB/s (**+19.7 %**).

The tool that changes the clock is not ours. It is the agent of **[FBR-ROM/FBR-RAM-Downloader](https://github.com/FBR-ROM/FBR-RAM-Downloader)** (MIT), included here unchanged. What we add is what we wanted around it before leaving it on:

| Part | What it does | By |
|---|---|---|
| [`agent/`](agent/) | Changes the memory clock live, with no VBIOS flash, and measures it. Source of upstream commit `3cf45c2`; we added only a `Cargo.lock` for this folder and copies of the license and notice | FBR ROM |
| [`AUDIT.md`](AUDIT.md) | What we found reading that source: what it writes, how it can fail | PLI Labs |
| [`boot/`](boot/) | A systemd unit that raises only the cards you list, refuses if anything is off, and verifies **every** card afterwards; an undo script | PLI Labs |
| [`check/`](check/) | Memory patterns, bit-exact multiplications and a heat test, with a return to stock on failure | PLI Labs |
| [`RESULTS.md`](RESULTS.md) | Our measurements, **including the card that failed** | PLI Labs |

## Read this first

- **One of our twelve cards failed at this clock.** After ten minutes it had an uncorrectable memory error, and the driver retired a memory page for good. Going back to stock does not undo that. Test each card, and raise only those that pass.
- **A pass is not a guarantee.** The voltage and the timing settings stay as they were for 877.5 MHz, so every card loses margin.
- **Keep ECC on.** Upstream suggests turning it off. That hides errors, it does not remove them; our scripts refuse to change the clock with ECC off.
- **The agent does not check that a card is idle.** Our boot program does. If you run the agent by hand, stop everything on the cards first.
- `nvidia-smi` keeps showing 877 MHz at any setting. Only the agent's own `status` (or `boot/stock.py`) tells the truth.
- The change is volatile: a restart brings stock clocks back until the unit runs again.

This is for the **V100-SXM2-32GB** (PCI id `10de:1db5`) only; our scripts refuse other cards. You need Linux, root, Python 3.11 or newer, Rust to build the agent, and for `check/` PyTorch with Volta support, NumPy and `nvidia-ml-py`.

## Use

**1. Build the agent and install it.**

```bash
cd agent && cargo test --release --locked && CARGO_PROFILE_RELEASE_LTO=true cargo build --release --locked && cd ..
sudo install -o root -g root -m 0755 agent/target/release/v100-unlock /usr/local/sbin/v100-hbm-unlock
sha256sum /usr/local/sbin/v100-hbm-unlock
```

**2. Describe your machine.** Copy `machine.example.json` to `machine.json`. Put in the sha256, and list **every** V100 under `"stock"` with `"raised": []`. Addresses are in `lspci -D -d 10de:1db5`.

**3. Test.** Everything on the cards must be stopped, and sudo must not ask for a password. Pick a new folder and make the reference on one card at stock, then test a few cards at a time:

```bash
R=$PWD; mkdir /path/to/run1 && cd /path/to/run1
CUDA_VISIBLE_DEVICES=GPU-<uuid> python3 $R/check/probe.py stock --index 0 --bdf 0000:01:00.0
python3 $R/check/soak.py .                      # looks only, changes nothing
python3 $R/check/soak.py . 0000:01:00.0         # raises this card and tests it
```

`soak.py` loads all cards together for 10 to 15 minutes, because the heat of one card depends on its neighbours, then runs memory passes on the tested cards. It stops at 80 °C, at 83 °C memory temperature, at any new ECC error, retired page or Xid, and at any wrong bit. On failure it puts the tested cards back to stock and verifies them. The exception is an Xid: then it writes nothing more, and you should restart the machine. If the script itself dies, the cards may still be raised: use `v100-hbm-unlock restore --card ...`, or restart.

**4. Move the cards that passed** from `"stock"` to `"raised"`. Use a new run folder for the next group.

**5. Install the boot unit.**

```bash
python3 boot/build_unit.py        # writes boot/v100-hbm-clock.service, installs nothing
sudo install -m 0644 boot/v100-hbm-clock.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable v100-hbm-clock.service
```

Raise the clock before your model server starts: give that service `After=` and `Requires=v100-hbm-clock.service`. If you limit card power with a unit of your own, order this one after it. After a restart, `python3 boot/boot.py status` shows every card. After changing `machine.json`, build and install the unit again.

**Undo:** `boot/undo.sh` disables the unit and puts the raised cards back to stock.

## What the boot unit refuses

It changes nothing if a card is missing or not in `machine.json`, a program is on a card, ECC is off, a card is at 80 °C or more, the kernel log of this start has an Xid, the agent is not the file you tested, or a card listed as stock is not at stock. It never tries twice. If a clock does not take, the unit fails and names the cards.

The whole program is written into the unit file itself, so root does not load code at boot from a folder an ordinary user can change.

## What has been run where

- The agent built from this folder is, byte for byte, the program running on our machine.
- The boot program and the checks here are our own with the machine's particulars moved to `machine.json`. **The versions we use have run on our cards; these generalized ones have passed CPU tests only** (`python3 -m unittest discover -s tests`, and `python3 -m unittest test_probe` in `check/`), and systemd has been shown to read the built unit correctly.
- `soak.py` also reads the memory's own ECC counter, which our first version did not. See [RESULTS.md](RESULTS.md) for why.

## Credits

- **FBR ROM**, [FBR-RAM-Downloader](https://github.com/FBR-ROM/FBR-RAM-Downloader), MIT: the agent and the finding that makes all of this possible. If this is useful to you, star theirs.
- **Cachenetics**, [170tune](https://github.com/cachenetics/170tune), MIT: the write sequence the agent follows ([agent/NOTICE](agent/NOTICE)).

Built by PLI Labs. MIT. No warranty: this runs hardware outside its specification, at your own risk.
