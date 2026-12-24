"""Read and copy speed of one idle card, at whatever clock it runs. Changes nothing.

  CUDA_VISIBLE_DEVICES=0 python3 clock/bandwidth.py

The same measurement gave the first two rows of RESULTS.md. This tidied form of it has not run on a card yet.
"""

import os
import statistics
from collections.abc import Callable

import torch

from memtest import SEED


def gb_per_s(traffic: int, times_ms: list[float]) -> float:
    if not times_ms or min(times_ms) <= 0:
        raise ValueError("invalid timing")
    return traffic / statistics.median(times_ms) / 1e6


def measure(name: str, operation: Callable[[], None], verify: Callable[[], None], traffic: int) -> None:
    """The median of 15 timed runs after 3 to warm up; every result is checked."""
    for _ in range(3):
        operation()
        verify()
    start, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
    times = []
    for _ in range(15):
        start.record()
        operation()
        end.record()
        end.synchronize()
        times.append(start.elapsed_time(end))
        verify()
    print(f"{name}: {gb_per_s(traffic, times):.1f} GB/s, median {statistics.median(times):.3f} ms", flush=True)


def main() -> None:
    generator = torch.Generator(device="cpu").manual_seed(SEED)
    host = torch.randint(-2, 3, (131072, 4096), generator=generator, dtype=torch.float32, device="cpu")
    source = host.cuda()
    target = torch.empty_like(source)
    sums = torch.empty(source.size(0), device="cuda", dtype=torch.float32)
    expected = host.sum(dim=1).cuda()

    def read() -> None:
        torch.sum(source, dim=1, out=sums)

    def check_read() -> None:
        if not torch.equal(sums, expected):
            raise ValueError("read mismatch")
        sums.fill_(float("nan"))

    def copy() -> None:
        target.copy_(source)

    def check_copy() -> None:
        if not torch.equal(target, source):
            raise ValueError("copy mismatch")
        target.fill_(float("nan"))

    measure("read", read, check_read, source.nbytes)
    measure("copy, both directions counted", copy, check_copy, 2 * source.nbytes)


if __name__ == "__main__":
    if not os.environ.get("CUDA_VISIBLE_DEVICES"):
        raise SystemExit("name one card in CUDA_VISIBLE_DEVICES")
    with torch.inference_mode():
        main()
