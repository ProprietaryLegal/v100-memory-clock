"""One child of soak.py per card. load: exact FP16 products until the file `stop` or 900 s. memory: two full 30 GiB passes."""

import os
import sys
import time
from pathlib import Path

import numpy as np
import torch

from probe import GIB, REFERENCE, SEED, check_device, pass_memory


def memory() -> None:
    block = torch.empty(30 * GIB // 4, dtype=torch.int32, device="cuda")
    for phase in (1, 3):
        pass_memory(block, 16 * 1024**2, phase)
        print(f"memory pass={phase} bytes={block.nbytes} exact", flush=True)


def load(index: int) -> None:
    gen = torch.Generator(device="cpu").manual_seed(SEED)
    a = torch.randn((8192, 16384), generator=gen, device="cpu").half().cuda()
    b = torch.randn((16384, 8192), generator=gen, device="cpu").half().cuda()
    raw = np.fromfile(REFERENCE, dtype="<i2").reshape(8192, 8192)
    ref = torch.from_numpy(raw).cuda()
    if not torch.equal(torch.mm(a, b).view(torch.int16), ref):
        raise ValueError("first product differs")
    torch.cuda.synchronize()
    Path(f"ready-{index}").touch(exist_ok=False)
    while not Path("all-go").exists():
        if Path("stop").exists():
            sys.exit(5)
        time.sleep(0.05)
    start = time.monotonic()
    done = 0
    while time.monotonic() - start < 900 and not Path("stop").exists():
        if not torch.equal(torch.mm(a, b).view(torch.int16), ref):
            raise ValueError(f"FP16 bit mismatch at product {done + 1}")
        done += 1
    torch.cuda.synchronize()
    print(f"FP16 exact products={done} elapsed_s={time.monotonic() - start:.1f}", flush=True)


if __name__ == "__main__":
    task, idx, bdf = sys.argv[1:]
    os.environ["CUBLAS_WORKSPACE_CONFIG"] = ":4096:8"
    check_device(int(idx), bdf)
    with torch.inference_mode():
        {"memory": memory, "load": lambda: load(int(idx))}[task]()
