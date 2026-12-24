# Results

All figures were measured by us in December 2026 on one machine with twelve Tesla V100-SXM2-32GB cards, driver 580, ECC on. We changed no voltage, core clock or fan setting. The power limit was 190 W for the speed figures and 185 W for the later tests.

## Speed, one card

| Work | 877.5 MHz | 1,053 MHz | Change |
|---|---:|---:|---:|
| Memory read | 868.4 GB/s | 1,039.2 GB/s | **+19.7 %** |
| Memory copy (both directions counted) | 818.6 GB/s | 976.6 GB/s | **+19.3 %** |
| Low-bit matrix multiplication, layer type 1 | 86.4 µs | 80.7 µs | −6.6 % time |
| Low-bit matrix multiplication, layer type 2 | 72.2 µs | 66.7 µs | −7.7 % time |
| Low-bit matrix multiplication, layer type 3 | 65.0 µs | 59.1 µs | −9.2 % time |

Medians of 15 timed trials after 3 warm-ups, in one session, stock first and then raised. Every timed trial showed the core at 1,530 MHz and no throttling. The multiplications are our own low-bit model kernels, which are not in this repository; `clock/bandwidth.py` measures the first two rows; we tidied it since and have not run this form on a card.

**Not measured:** how much faster a whole model server becomes from this change alone. Expect far less than 20 %, because only part of the work waits for memory.

## Do the cards hold?

| Cards | Test | Result |
|---|---|---|
| One card alone | Four 30 GiB memory passes; 26,248 exact multiplications in 15 minutes | Passed. Peak 73 °C |
| Eight cards, two boards of four | Exact multiplications on all eight together for 10 minutes; 30 GiB memory passes on the four being added | Passed on the second try, below. No ECC error, no new retired page |
| Twelve cards together | 30 GiB memory passes | **One card failed after 10½ minutes** |
| That card again, alone, in steps | Full-speed writes and reads, one minute a step | Exact at 931.5, 972 and 1,012.5 MHz. **Failed after 12 seconds at 1,039.5 MHz** |
| Its board of four at 1,012.5 MHz | Five more minutes on that card alone, exact; then our model server | **The same card failed after 8 minutes**, about 40 seconds into the server's first heavy work |

Eight cards are in use at 1,053 MHz. After twelve hours in one start their memory's own ECC counters showed 0 errors; four of them had been raised for all of that time and four for the last seven hours. The board with the failed card is at stock.

Two things to know beside that zero:

- One of the eight carries 7,030 corrected errors in its lifetime count. None of them came in those twelve hours, and its one retired page dates from nine months before we first raised it. We did not read the count before raising the card.
- In those twelve hours the driver reported no memory fault, but it did report program faults (Xid 31 and 43) on raised cards while we tested unfinished programs of our own. For one of them, an Xid 43, we did not find the cause.

The first three tests raised the clock in one jump. The fourth used an earlier form of the stepwise `climb`. The `climb` in this repository has not run on a card yet. The other three cards on the failed card's board have passed no full test at a raised clock.

### The card that failed

| Clock | Temperature | Raised for | Where in the memory |
|---:|---:|---|---|
| 1,053 MHz | 44 °C | 10½ minutes, three full passes exact before it | partition 3, subpartition 0 |
| 1,039.5 MHz | 53 °C | 12 seconds | partition 3, subpartition 0 |
| 1,012.5 MHz | 50 °C, read just after | 8 minutes, five minutes of exact tests before them | partition 3, subpartition 0 |

Each time the driver reported Xid 48 (an uncorrectable memory error), 63 (a page retired) and 154 (reset needed). Three different pages are now retired for good. After the first failure its lifetime counters read 1,199 corrected and 3,025 uncorrected errors; the second added one of each. At stock it has given no error in our use.

Heat does not explain it: the same card passed its tests at up to 61 °C. It has a weak area in its memory: three errors by chance in the same one of 32 sections would be about a one in a thousand event. Retiring single pages did not cure it. Neither did a lower clock.

What we take from it: **a short exact test does not show that a card is safe**, and there was no warning. In the second failure our test read the ECC counters after every round and saw no corrected error first; in the third nothing read them in time.

The other eleven cards have not failed. The method still takes margin from every card: the timings are counted in clock ticks, so at the higher clock each is about 17 % shorter in real time.

### After an Xid 48

We restarted the machine. NVIDIA's documents say a reset of the cards can take the place of a restart:

- [`nvidia-smi --gpu-reset`](https://docs.nvidia.com/deploy/nvidia-smi/index.html) clears card state "that would otherwise require a machine reboot", typically after a double-bit ECC error. On cards older than Ampere, which includes the V100, all cards joined by NVLink must be reset in one command. No program may be using them, and where a card cannot be reset by itself, no compute program may run on any other card of the machine. It is "not guaranteed to work in all cases"; if a card is not healthy afterwards, NVIDIA says to power-cycle the machine.
- The [page retirement guide](https://docs.nvidia.com/deploy/dynamic-page-retirement/latest/blacklisting-and-ecc-error-recovery.html) says a retired page goes out of use only when the driver attaches the card anew. A reset, a reload of the driver or a restart does that.
- The [Xid guide](https://docs.nvidia.com/deploy/gpu-debug-guidelines/latest/gpu-node-triage.html) says to finish the work and reset the card when Xid 48 is followed by 63 or 64.

We have no record of having tried a reset. What it does to a raised memory clock is not documented, so measure every card afterwards.

### The ECC total can say 0 when it is not

After the first failure and a restart, the card's *total* lifetime ECC count still read 0, although a page had been retired. We had asked for the total only. Five days later we asked for the total and the memory's own counter together, and both showed the errors above.

[1CatAI](https://1catai.com/results/v100-overclock/) describes the same trap on driver 580.178.04: the total asked for alone returns 0, and asked for together with the memory counter it returns the history. That fits what we saw, but we have not tested it ourselves. Ask for both:

```bash
nvidia-smi --query-gpu=index,ecc.errors.corrected.aggregate.device_memory,ecc.errors.uncorrected.aggregate.device_memory,ecc.errors.corrected.aggregate.total,ecc.errors.uncorrected.aggregate.total --format=csv
```

### Heat

The first eight-card test stopped when one card reached 80 °C after 231 seconds. We turned the fans so that they all blow the same way and repeated it: the same card settled at 56 °C and the hottest card in the machine was at 72 °C. The airflow decided the result, not the clock; some cards became 8 to 11 °C warmer in exchange.
