# What we found reading the agent

We read all of `v100-unlock/` at upstream commit `3cf45c25de06b7cce7c26722f906d30d786ad2ae`, tests included, before running it as root. File names below are in `agent/src/`. The meaning of the registers comes from upstream; we could check the code and the arithmetic, not NVIDIA's undocumented hardware.

**In short:** it does what it says and nothing else. We found no network access, no telemetry, no other program started, no credential read and no unrelated device write. The risk is in what it does by design: it changes live memory timing without the driver knowing.

## What to know before using it

| Finding | Why it matters |
|---|---|
| **No check for a busy card** | It writes even while a program is using the memory. Its lock only keeps out a second copy of itself. We only ever changed idle cards. (`host.rs`, `pll.rs`) |
| **A failed restore can leave the higher clock on** | If the measurement is off target during `restore`, the agent goes back to the value it *started from*, which is then the raised clock, and exits 3. We saw this in simulation. So exit 3 means "back where it started", not "at stock": always read `status` afterwards. Our program does, and trusts only that reading. (`run.rs`) |
| **It measures frequency, not data** | A good reading says nothing about memory contents, ECC counts, Xids or heat. |
| **Without `--card` it takes every V100** | List the cards. |
| **Damage can be permanent** | The clock setting is volatile, but errors at a bad clock can make the driver [retire memory pages](https://docs.nvidia.com/deploy/dynamic-page-retirement/latest/index.html) in the card's own storage. |

## What it writes

One 32-bit register, once per card: the shared coefficient of the memory clock at BAR0 offset `0x98BC98`. Only one field changes:

| | NDIV | Word | Clock (27 MHz × NDIV / 2) |
|---|---:|---|---:|
| Stock | 65 | `0x00014102` | 877.5 MHz |
| Raised | 78 | `0x00014E02` | 1,053 MHz |

`apply --ndiv N`, which `climb` uses for its steps, makes the same single write with another NDIV.

The order (`run.rs`, `pll.rs`, `meter.rs`):

1. Check every selected card before changing any: chip id, and the same coefficient in all 16 memory partitions.
2. For each card in turn: check the chip id, write the word, read it back from one partition.
3. Wait up to 500 ms for all partitions to report lock, then check all 16 coefficients again.
4. Measure eight clock counters over 500 ms; each must be within 1 MHz of the target.
5. On an error, write the starting value back.

It does not touch the VBIOS, fuses, voltage, fans, power or heat limits, the core clock or the ECC mode, and it installs nothing at boot.

## Exit codes

| Code | Meaning |
|---:|---|
| 0 | At the target |
| 1 | `status` only: a reading is not healthy |
| 2 | Refused; nothing changed |
| 3 | Put back to the clock it started from. Not proof of stock |
| 4 | A card is in an unknown state. Do not use the cards; restart the machine |

A hard kill or a machine crash in the middle has no clean-up.

## What it opens

- Reads vendor and device ids under `/sys/bus/pci/devices`, and maps the first 16 MiB of `resource0` of the chosen cards; writable only for `apply` and `restore`.
- Creates `/run/v100-unlock.lock` for a real write.
- One dependency, `libc` 0.2.191.

## Tests

We ran its test suite: 96 passed, 1 ignored (it needs real cards), including 3,000 simulated faults. With rustc 1.100.1 and `CARGO_PROFILE_RELEASE_LTO=true` our build has sha256 `001988487ed94122441b72944ecd4ea5999733ca31d784c438ea08bc2cb049d4`. Another compiler will give another sum.

We did not review upstream's terminal front end, music player, installer or prebuilt binaries for use here, and do not include them.
