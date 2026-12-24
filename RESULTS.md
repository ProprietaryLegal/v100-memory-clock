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

Medians of 15 timed trials after 3 warm-ups, in one session, stock first and then raised. Every timed trial showed the core at 1,530 MHz and no throttling. The multiplications are our own low-bit model kernels, which are not in this repository; `check/probe.py bandwidth` repeats the first two rows.

**Not measured:** how much faster a whole model server becomes from this change alone. Expect far less than 20 %, because only part of the work waits for memory.

## Do the cards hold?

| Cards | Test | Result |
|---|---|---|
| One card alone | Four 30 GiB memory passes; 26,248 exact multiplications in 15 minutes | Passed. Peak 73 °C |
| Eight cards, two boards of four | Exact multiplications on all eight together for 10 minutes; 30 GiB memory passes on the four being added | Passed on the second try, below. No ECC error, no new retired page |
| Twelve cards together | 30 GiB memory passes | **One card failed after 10½ minutes** |

Eight cards are in use at 1,053 MHz. The board with the failed card is at stock.

### The card that failed

It passed three full memory passes at 1,053 MHz. Then the driver reported Xid 48 (an uncorrectable memory error), 63 (a page retired) and 154 (reset needed). The card was at 44 °C and 65 W one second earlier, so heat is an unlikely cause. Its lifetime counters now read 1,199 corrected and 3,025 uncorrected errors, with one page retired for good.

We think this card has less margin than the other eleven. We cannot prove it, and the method itself takes margin from every card: the timings are counted in clock ticks, so at the higher clock each is about 17 % shorter in real time.

### The ECC total can say 0 when it is not

After that failure and a restart, the card's *total* lifetime ECC count still read 0, although a page had been retired. We had asked for the total only. Five days later we asked for the total and the memory's own counter together, and both showed the errors above.

[1CatAI](https://1catai.com/results/v100-overclock/) describes the same trap on driver 580.178.04: the total asked for alone returns 0, and asked for together with the memory counter it returns the history. That fits what we saw, but we have not tested it ourselves. Ask for both:

```bash
nvidia-smi --query-gpu=index,ecc.errors.corrected.aggregate.device_memory,ecc.errors.uncorrected.aggregate.device_memory,ecc.errors.corrected.aggregate.total,ecc.errors.uncorrected.aggregate.total --format=csv
```

### Heat

The first eight-card test stopped when one card reached 80 °C after 231 seconds. We turned the fans so that they all blow the same way and repeated it: the same card settled at 56 °C and the hottest card in the machine was at 72 °C. The airflow decided the result, not the clock; some cards became 8 to 11 °C warmer in exchange.
