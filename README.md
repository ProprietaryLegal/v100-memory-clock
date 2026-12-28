# V100 memory clock: +20 %, raised in steps, tested, and watched

![V100 memory clock: 1,053 instead of 877.5 MHz, raised in tested steps, watched, and back to stock at the first error](docs/img/banner.png)

We run the memory of eight Tesla V100-SXM2-32GB cards at **1,053 MHz instead of 877.5 MHz**, with ECC left on. Memory reads went from 868 to 1,039 GB/s (**+19.7 %**). This program raises the clock, tests each card on the way up, and puts the cards back to stock if anything is off.

**One of our twelve cards fails when raised.** It had three uncorrectable memory errors: at 1,053, at 1,039.5 and at 1,012.5 MHz. Each time the driver retired a memory page for good, and we had to restart the machine. Going back to stock does not undo that. A pass is not a guarantee either: before the third error the same card had run five minutes of full-speed tests at that clock without one wrong bit. Keep ECC on: turning it off hides errors, it does not remove them.

| Has run on our cards | Has not run on any card yet: CPU tests only |
|---|---|
| The agent that writes the clock, unchanged | `climb` |
| The boot program this one grew out of, in the form we use ourselves | `check`, `apply`, `restore`, `history` and the boot units in this form |
| Our earlier test, which went to 1,053 MHz in one jump, and its heat test; the first four steps of an earlier form of `climb`, on one card | A clock of its own for each card |

The one part that writes to the card is not ours. It is the agent of **[FBR-ROM/FBR-RAM-Downloader](https://github.com/FBR-ROM/FBR-RAM-Downloader)** (MIT), included unchanged in [`agent/`](agent/). [AUDIT.md](AUDIT.md) is what we found reading it, and [RESULTS.md](RESULTS.md) is what we measured, the failed card included.

## Commands

| Command | What it does |
|---|---|
| `check` | Read only. Clock, ECC errors, retired pages, recovery action, power limit and temperature of every card. Exit 0 only if every card is as `machine.json` says |
| `climb CARD ...` | The proof run: starts every part of the test at today's clocks and changes nothing |
| `climb --go CARD ...` | Raises the cards in steps and tests the memory at each step |
| `apply` | Sets every card to the clock in `machine.json` and verifies all cards |
| `restore [CARD ...]` | Puts cards back to stock and verifies them |
| `history` | Read only. ECC errors by place, and the date of each retired page |
| `unit`, `undo` | Writes the boot units; takes the boot unit out of use and puts every card back to stock |

`apply`, `climb --go`, `restore` and `undo` work on idle cards only.

## Set up

You need Linux, Python 3.11 or newer, Rust to build the agent, and `sudo` that does not ask for a password (or root). `climb` also needs NumPy and a PyTorch that supports Volta. We use driver 580; one that does not report a recovery action is refused. The cards must be **V100-SXM2-32GB** (PCI id `10de:1db5`); others are refused.

**1. Build the agent and install it.**

```bash
cd agent && cargo test --release --locked && CARGO_PROFILE_RELEASE_LTO=true cargo build --release --locked && cd ..
sudo install -o root -g root -m 0755 agent/target/release/v100-unlock /usr/local/sbin/v100-hbm-unlock
sha256sum /usr/local/sbin/v100-hbm-unlock
```

**2. Describe your machine.** Copy `machine.example.json` to `machine.json`. Put in the sha256 and your power limit in watts, and list **every** V100 with `"ndiv": 65`, which is stock. `lspci -D -d 10de:1db5` shows the addresses.

`./v100-memory-clock history` prints a `"known"` entry for a card that already has errors or retired pages. Copy it into that card's line: it tells old errors from new ones. Then `./v100-memory-clock check` must end with `VERDICT PASS`.

The clock is 13.5 MHz x `ndiv`, from 65 (877.5 MHz) to 78 (1,053 MHz). More is refused, because we have not tested it.

## Test the cards

Stop everything on **all** cards first. Test a few cards at a time, and name first the one you trust least: it climbs alone.

```bash
./v100-memory-clock climb 0000:01:00.0 0000:02:00.0        # changes nothing
./v100-memory-clock climb --go 0000:01:00.0 0000:02:00.0   # raises them
```

1. **The proof run**, every time: each worker does its start-up work at today's clocks, and all cards must agree bit for bit on the product used later.
2. **The steps:** 931.5, 972, 1,012.5, 1,039.5 and 1,053 MHz. The first card goes alone, then the others together. At each step 30 GiB are written, read, read in random order and inverted at full speed, for one minute, and for two at the last step.
3. **At the last clock:** patterns checked by the host's CPU; exact multiplications on all cards together until no card gets hotter; 15 minutes of full-speed sweeps; other patterns.

For two cards or more, the sweeps and the load alone take 37 to 42 minutes.

It stops at the first ECC error, corrected or not, a new retired page, a wrong bit, 80 °C, or 83 °C memory temperature. The errors are read from the memory's own counter all the time, because a corrected error is the only early warning there is. There may be none: our card gave none that we saw.

| Verdict | Exit | Meaning | The cards |
|---|---:|---|---|
| `PASS` | 0 | Every part passed. `PROOF PASSED` ends the proof run | Stay raised |
| `FAIL` | 1 | The memory or the heat; the text says which | Back at stock, verified |
| `REFUSED` | 2 | A reason not to start | Nothing written |
| `STATE UNKNOWN` | 4 | A card could not be verified; the text says what its clock is | Do not use them. Restart |
| `NOT TESTED` | 5 | A fault of the test, or you stopped it. Nothing was learned about the cards | Back at stock, verified, if they had been raised |
| `INCONCLUSIVE` | 6 | A worker died at a raised clock and the cause is not shown | Back at stock, verified |
| `XID` | 14 | The driver reported a card error | No clock is written any more. See below |

The other commands use the same words. `check` ends in `FAIL` for anything that is not as listed, and changes nothing. `apply` ends in `FAIL` if a clock does not take, and puts the cards it changed back to stock.

Ctrl-C, a closed terminal or a crash of the program also ends with the cards back at stock and verified. Only a loss of power, or `kill -9` on both of its processes at once, leaves nobody to do that; then run `restore`, or restart. Each run keeps its logs in a folder `climb-...` where you started it.

**After a pass,** put the cards' new `ndiv` in `machine.json`. Then run your real work under supervision before you rely on it. Another owner's card passed a 30 GiB pattern test and then [gave errors under a real model](https://github.com/nvdriver/nvdriver/issues/1538) (at 1,107 MHz, on the PCIe model).

**After a failure of the memory,** leave the card at stock. We looked for a lower clock for ours, and it failed there too, under real work. If you try all the same, restart first, which clears the errors of this start, and put the new `known` entry from `history` in `machine.json`. Then `climb --go --to 73 CARD` ends at 985.5 MHz, for example. We do not know how much room is enough: two steps of 13.5 MHz under the failure was not. The author of [volta-doctor](https://github.com/wjsghk7664/volta-doctor) stays three steps of 13.5 MHz under the first clock that failed, and four if the card has a retired page.

## At every boot

The change is lost at every restart. Two systemd units bring it back and check it:

```bash
./v100-memory-clock unit --on-failure tell-me.service     # writes two files here, installs nothing
sudo install -m 0644 v100-hbm-clock.service v100-hbm-check.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable v100-hbm-clock.service
```

- **`v100-hbm-clock.service`** runs `apply` at boot. If you limit card power with a unit of your own, order this one after it.
- **`v100-hbm-check.service`** runs `check`. Let your model server depend on it. Then the server does not start on a machine that is not as listed, for example after a card reset has brought back the stock clock:

```ini
[Unit]
Requires=v100-hbm-check.service
After=v100-hbm-check.service
```

- **`--on-failure`** names the unit systemd starts when either one fails, so that somebody hears of it. It is yours to write. The smallest useful one:

```ini
[Service]
Type=oneshot
ExecStart=/usr/bin/wall "V100 memory clock: see journalctl -u v100-hbm-clock -u v100-hbm-check"
```

`--on-failure none` leaves it out. Both units hold the whole program and your `machine.json` inside them, so root loads no code at boot from a folder an ordinary user can change. After a change to either, write and install them again.

**Undo:** `./v100-memory-clock undo`.

## What it refuses

No clock is raised if a card is missing or not in `machine.json`, a program is on a card, ECC is off, a card has new errors or a page waiting to be retired, NVIDIA's recovery action is not `None`, a card is at 80 °C or its memory at 83 °C, the power limit is not as listed, the kernel log of this start has an Xid, or the agent is not the file you tested. `restore` asks for less, so that a card with errors can always go back; it still refuses a card in use, and writes nothing after an Xid.

`nvidia-smi` keeps showing 877 MHz at any setting. Only `check`, or the agent's own `status`, tells the truth.

## After an Xid

Stop your programs and restart the machine. For an uncorrectable memory error (Xid 48) a reset of the cards may do instead; [RESULTS.md](RESULTS.md#after-an-xid-48) has what NVIDIA says about it. We have not tried it.

The program writes no clock for the rest of that start. If you know the cause and it was not the card (a program error, for example), you can acknowledge the lines. Name a file in `machine.json`, such as `"acknowledged_xids": "/etc/v100-xids"`, and fill it with the id of this start and the lines:

```bash
{ cat /proc/sys/kernel/random/boot_id; sudo journalctl -k -b -q --no-pager -o cat | grep Xid; } | sudo tee /etc/v100-xids
```

It counts for this start only, and a new line, or the same one again, is a new error.

## Tests of the program

`python3 tests/run.py` runs the real command line against a pretend machine, and the real memory tests on the CPU. It needs PyTorch and NumPy, no card and no root. We also ran both units in systemd with the pretend machine, as an ordinary user. None of this shows how the program behaves on a card: start with `check`, then the proof run.

`clock/bandwidth.py` measures read and copy speed on a card. In this form it has not run on one yet.

## Credits

- **FBR ROM**, [FBR-RAM-Downloader](https://github.com/FBR-ROM/FBR-RAM-Downloader), MIT: the agent and the finding that makes all of this possible. If this is useful to you, star theirs.
- **Cachenetics**, [170tune](https://github.com/cachenetics/170tune), MIT: the write sequence the agent follows ([agent/NOTICE](agent/NOTICE)).
- **[1CatAI](https://1catai.com/results/v100-overclock/)**: the ECC total that reads 0.

Built by PLI Labs. MIT. No warranty: this runs hardware outside its specification, at your own risk.
