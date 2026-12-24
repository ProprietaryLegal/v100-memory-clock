"""Read-only check that the given V100-SXM2-32GB cards run their memory at the stock 877.5 MHz.

Usage (root): python3 stock.py 0000:03:00.0 0000:04:00.0
Register offsets and counter rates are those of the agent's regs.rs and meter.rs (MIT, FBR ROM).
"""

import mmap
import sys
import time
from contextlib import ExitStack
from pathlib import Path


def snapshot(words: memoryview) -> list[tuple[int, int]]:
    if words[0] != 0x140000A1:
        raise RuntimeError("GV100 canary")
    for part in range(16):
        if words[(0x903C98 + part * 0x4000) // 4] != 0x14102:
            raise RuntimeError("Non-stock coefficient")
    values = []
    for pll in range(8):
        lo = (0x130034 + pll * 0x100) // 4
        before = time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW)
        hi = words[lo + 1] & 15
        low = words[lo]
        again = words[lo + 1] & 15
        if hi != again:
            low = words[lo]
        after = time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW)
        values.append(((again << 32) | low, (before + after) // 2))
    if words[0] != 0x140000A1:
        raise RuntimeError("GV100 canary")
    return values


def main(bdfs: list[str]) -> None:
    with ExitStack() as stack:
        maps = {}
        for bdf in bdfs:
            p = Path("/sys/bus/pci/devices") / bdf
            if (p / "vendor").read_text().strip() != "0x10de" or (
                p / "device"
            ).read_text().strip() != "0x1db5":
                raise RuntimeError(f"{bdf} is not a V100-SXM2-32GB")
            fd = stack.enter_context((p / "resource0").open("rb", buffering=0))
            # End well before the multicast window, which must never be read. No writable mapping.
            bar = stack.enter_context(
                mmap.mmap(
                    fd.fileno(), 0x940000, flags=mmap.MAP_SHARED, prot=mmap.PROT_READ
                )
            )
            words = stack.enter_context(memoryview(bar).cast("I"))
            if not words.readonly or words.itemsize != 4:
                raise RuntimeError("Invalid mapping")
            maps[bdf] = words
        first = {bdf: snapshot(words) for bdf, words in maps.items()}
        time.sleep(0.5)
        for bdf, words in maps.items():
            last = snapshot(words)
            rates = [
                ((end - start) % (1 << 36)) * 1000 / (t1 - t0)
                for (start, t0), (end, t1) in zip(first[bdf], last, strict=True)
            ]
            print(f"STOCK {bdf} 65 {sum(rates) / 8:.3f}", flush=True)
            if any(abs(r - 877.5) > 1 for r in rates):
                raise RuntimeError(f"Off target {bdf} {rates}")


if __name__ == "__main__":
    main(sys.argv[1:])
