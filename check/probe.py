"""One card: memory patterns, exact FP16 products, bandwidth. It watches nothing itself: soak.py does.

  CUDA_VISIBLE_DEVICES=GPU-... python3 probe.py stock --index 0 --bdf 0000:01:00.0
     (at the stock clock: four 30 GiB memory passes, then writes the reference product stock.fp16)
  ... probe.py compare     the same at the raised clock, compared bit for bit with stock.fp16
  ... probe.py bandwidth   read and copy speed
"""

from __future__ import annotations

import argparse
import math
import os
import re
import statistics
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

import numpy as np
import torch

GIB = 1 << 30
SEED = 1219
REFERENCE = Path("stock.fp16")


def check_visibility() -> None:
    visible = os.environ.get("CUDA_VISIBLE_DEVICES", "")
    if not re.fullmatch(
        r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", visible
    ):
        raise RuntimeError("One fully pinned device required")


def check_device(index: int, bdf: str) -> None:
    check_visibility()
    if not re.fullmatch(r"0000:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", bdf):
        raise RuntimeError("Wrong PCI address")
    import pynvml as nv

    nv.nvmlInit()
    handle = nv.nvmlDeviceGetHandleByPciBusId(bdf)
    if (
        nv.nvmlDeviceGetIndex(handle) != index
        or nv.nvmlDeviceGetUUID(handle) != os.environ["CUDA_VISIBLE_DEVICES"]
        or tuple(nv.nvmlDeviceGetEccMode(handle)) != (1, 1)
        or nv.nvmlDeviceGetTemperature(handle, nv.NVML_TEMPERATURE_GPU) >= 80
    ):
        raise RuntimeError("Card selection, ECC or starting temperature unsafe")
    if torch.cuda.device_count() != 1 or torch.cuda.get_device_capability(0) != (7, 0):
        raise RuntimeError("Expected one visible Volta device")
    if "V100-SXM2-32GB" not in torch.cuda.get_device_name(0):
        raise RuntimeError("Unexpected model")
    torch.use_deterministic_algorithms(True)


def pattern(count: int, phase: int, chunk: int) -> torch.Tensor:
    if phase in (0, 1):
        return torch.full(
            (count,), (0, 0x55555555)[phase], dtype=torch.int32, device="cpu"
        )
    generator = np.random.Generator(np.random.PCG64([SEED, phase, chunk]))
    return torch.from_numpy(
        generator.integers(-(1 << 31), 1 << 31, count, dtype=np.int32)
    )


def check_chunk(part: torch.Tensor, phase: int, chunk: int, inverted: bool) -> None:
    expected = pattern(part.numel(), phase, chunk)
    if inverted:
        expected.bitwise_not_()
    actual = part.cpu()
    if not torch.equal(actual, expected):
        offset = int(torch.argmax((actual != expected).to(torch.uint8)).item())
        raise ValueError(
            f"memory mismatch pass={phase} chunk={chunk} inverted={inverted} "
            f"word={offset} got={actual[offset].item()} expected={expected[offset].item()}"
        )


def pass_memory(block: torch.Tensor, words: int, phase: int) -> None:
    if block.numel() % words or block.dtype != torch.int32 or block.ndim != 1:
        raise ValueError("Unaligned buffer")
    chunks = [block[i : i + words] for i in range(0, block.numel(), words)]
    for i, part in enumerate(chunks):
        part.copy_(pattern(words, phase, i))
    for i, part in enumerate(chunks):
        check_chunk(part, phase, i, False)
        part.bitwise_not_()
    for i in reversed(range(len(chunks))):
        check_chunk(chunks[i], phase, i, True)
        chunks[i].bitwise_not_()
    for i, part in enumerate(chunks):
        check_chunk(part, phase, i, False)


def memory() -> None:
    block = torch.empty(30 * GIB // 4, dtype=torch.int32, device="cuda")
    for phase in range(4):
        pass_memory(block, 16 * 1024**2, phase)
        print(f"memory pass={phase} bytes={block.nbytes} exact", flush=True)


def product(
    a: torch.Tensor,
    b: torch.Tensor,
    path: Path,
    baseline: bool,
    repeats: int,
    seconds: int = 0,
) -> None:
    if repeats < 1 or a.dtype != torch.float16 or b.dtype != torch.float16:
        raise ValueError("Expected FP16 product and a positive repetition count")
    if baseline:
        first = torch.mm(a, b).cpu()
        if not torch.isfinite(first).all().item():
            raise ValueError("Nonfinite stock result")
        with path.open("xb") as out:
            out.write(first.numpy().tobytes())
    if path.stat().st_size != 2 * a.size(0) * b.size(1):
        raise ValueError("Incomplete reference")
    raw = np.fromfile(path, dtype="<i2").reshape(a.size(0), b.size(1))
    reference = torch.from_numpy(raw).to(a.device)
    start = time.monotonic()
    done = 0
    while done < repeats or time.monotonic() - start < seconds:
        result = torch.mm(a, b).view(torch.int16)
        if not torch.equal(result, reference):
            raise ValueError(f"FP16 bit mismatch at product {done + 1}")
        done += 1
    print(
        f"FP16 exact products={done} elapsed_s={time.monotonic() - start:.3f}",
        flush=True,
    )


def matrix(baseline: bool, soak: bool) -> None:
    generator = torch.Generator(device="cpu").manual_seed(SEED)

    def operand(rows: int, cols: int) -> torch.Tensor:
        return (
            torch.randn((rows, cols), generator=generator, device="cpu").half().cuda()
        )

    a = operand(8192, 16384)
    b = operand(16384, 8192)
    product(a, b, REFERENCE, baseline, 64, 900 if soak else 0)


def gb_per_s(traffic: int, times_ms: list[float]) -> float:
    if not times_ms or any(t <= 0 or not math.isfinite(t) for t in times_ms):
        raise ValueError("Invalid timing")
    return traffic / statistics.median(times_ms) / 1e6


def measure(
    name: str,
    operation: Callable[[], None],
    verify: Callable[[], None],
    traffic: int,
    batch: int = 1,
) -> None:
    for _ in range(3):
        operation()
        verify()
    event = cast(Callable[[bool], torch.cuda.Event], torch.cuda.Event)
    start, end = event(True), event(True)
    samples = []
    for _ in range(15):
        start.record()
        for _ in range(batch):
            operation()
        end.record()
        end.synchronize()
        samples.append(start.elapsed_time(end) / batch)
        verify()
    print(
        name,
        "ms",
        samples,
        "median_ms",
        statistics.median(samples),
        "GB/s" if traffic else "kernel",
        gb_per_s(traffic, samples) if traffic else name,
        flush=True,
    )


def bandwidth() -> None:
    gen = torch.Generator(device="cpu").manual_seed(SEED)
    cpu = torch.randint(
        -2, 3, (131072, 4096), generator=gen, dtype=torch.float32, device="cpu"
    )
    src = cpu.cuda()
    dst = torch.empty_like(src)
    sums = torch.empty(src.size(0), device="cuda", dtype=torch.float32)
    expected = cpu.sum(dim=1).cuda()

    def read() -> None:
        torch.sum(src, dim=1, out=sums)

    def copy() -> None:
        dst.copy_(src)

    def verify_read() -> None:
        if not torch.equal(sums, expected):
            raise ValueError("Read mismatch")
        sums.fill_(float("nan"))

    def verify_copy() -> None:
        if not torch.equal(dst, src):
            raise ValueError("Copy mismatch")
        dst.fill_(float("nan"))

    measure("row sum read", read, verify_read, src.nbytes)
    measure("device copy", copy, verify_copy, 2 * src.nbytes)
    if not torch.equal(dst.copy_(src).cpu(), cpu):
        raise ValueError("Host copy mismatch")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("stock", "compare", "bandwidth", "load"))
    parser.add_argument("--index", type=int, required=True)
    parser.add_argument("--bdf", required=True)
    args = parser.parse_args()
    os.environ["CUBLAS_WORKSPACE_CONFIG"] = ":4096:8"
    check_device(args.index, args.bdf)
    with torch.inference_mode():
        if args.step in ("stock", "compare"):
            memory()
            torch.cuda.empty_cache()
            matrix(args.step == "stock", False)
        elif args.step == "bandwidth":
            bandwidth()
        elif args.step == "load":
            matrix(False, True)
        else:
            raise ValueError("Unknown step")
    torch.cuda.synchronize()


if __name__ == "__main__":
    main()
