"""One worker on one card, started by climb.py:  work.py TASK ADDRESS RUN_FOLDER STAGE_FOLDER SECONDS

prove         two exact products at today's clock; their sha256
prove-memory  the same after two sweep rounds and a short pattern pass; also writes the reference product
sweep         full-speed sweeps of 30 GiB for SECONDS
patterns-A-B  two passes of 30 GiB with these patterns, checked by the host
load          exact products until the file `stop`, or SECONDS

It says READY by the file ready-ADDRESS, and ends with a line "DONE ... exact". It writes no clock and reads no
counter: climb.py watches the card. Exit: 0 done, 3 told to stop, 5 could not start, 9 wrong data; else unknown.
"""

import hashlib
import os
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import torch

from memtest import SEED, Sweep, Wrong, pass_patterns

DONE, TOLD_TO_STOP, SETUP_FAULT, WRONG_DATA, UNKNOWN = 0, 3, 5, 9, 1
BLOCK_WORDS = 30 * 2**30 // 4
CHUNK_WORDS = 16 * 2**20
ROWS = 2**20  # random rows in one call
PRODUCT = (8192, 16384)  # rows and columns of the first factor

parent = os.getppid()


class Stopped(Exception):
    pass


def leave(code: int, *words: object) -> None:
    """At once: PyTorch's own way out can hang on a card that has failed."""
    print(*words, flush=True)
    os._exit(code)


def check_card() -> None:
    if not re.fullmatch(r"GPU-[0-9a-fA-F-]{36}", os.environ.get("CUDA_VISIBLE_DEVICES", "")):
        raise RuntimeError("exactly one card must be visible, by its identifier")
    if torch.cuda.device_count() != 1 or torch.cuda.get_device_capability(0) != (7, 0):
        raise RuntimeError("PyTorch does not see one Volta card")
    if "V100-SXM2-32GB" not in torch.cuda.get_device_name(0):
        raise RuntimeError("not a V100-SXM2-32GB")


class Worker:
    def __init__(self, task: str, address: str, run: Path, stage: Path, seconds: float) -> None:
        self.task, self.run, self.stage, self.seconds = task, run, stage, seconds
        self.ready_file = stage / f"ready-{address[5:]}"
        self.speed = ""

    def stop_if_asked(self) -> None:
        if (self.run / "stop").exists() or os.getppid() != parent:
            raise Stopped

    def ready(self) -> None:
        self.stop_if_asked()
        torch.cuda.synchronize()
        self.ready_file.touch(exist_ok=False)

    def work(self) -> str:
        """Does the task and returns its receipt."""
        if self.task in ("prove", "prove-memory"):
            return self.prove()
        if self.task == "sweep":
            block = self.block()
            self.ready()
            return self.sweep(block, self.seconds)
        if match := re.fullmatch(r"patterns-(\d)-(\d)", self.task):
            block = self.block()
            self.ready()
            for phase in map(int, match.groups()):
                pass_patterns(block, CHUNK_WORDS, phase, self.stop_if_asked)
            return "passes=2"
        if self.task == "load":
            return self.load()
        raise RuntimeError(f"no such task: {self.task}")

    def block(self) -> torch.Tensor:
        return torch.empty(BLOCK_WORDS, dtype=torch.int32, device="cuda")

    def sweep(self, block: torch.Tensor, seconds: float) -> str:
        sweep = Sweep(block, CHUNK_WORDS, ROWS)
        start = time.monotonic()
        rounds = 0
        while rounds < 2 or time.monotonic() - start < seconds:
            self.stop_if_asked()
            # Once in a timed sweep the first pattern lies still for three seconds, for cells that lose their charge.
            sweep.round(rounds, hold=rest if rounds == 0 and seconds else lambda: None)
            torch.cuda.synchronize()
            rounds += 1
        elapsed = time.monotonic() - start
        self.speed = f"GB_per_s={sweep.moved / 1e9 / elapsed:.0f} elapsed_s={elapsed:.0f}"
        return f"rounds={rounds}"

    def product(self) -> Callable[[], torch.Tensor]:
        """The same two factors on every card, made on the host."""
        rows, columns = PRODUCT
        generator = torch.Generator(device="cpu").manual_seed(SEED)
        a = torch.randn((rows, columns), generator=generator, device="cpu").half().cuda()
        b = torch.randn((columns, rows), generator=generator, device="cpu").half().cuda()
        return lambda: torch.mm(a, b).view(torch.int16)

    def prove(self) -> str:
        if self.task == "prove-memory":
            block = self.block()
            self.ready()
            self.sweep(block, 0)
            pass_patterns(block[: 2 * CHUNK_WORDS], CHUNK_WORDS, 3, self.stop_if_asked)
            del block
            torch.cuda.empty_cache()
            multiply = self.product()
        else:
            multiply = self.product()
            self.ready()
        first = multiply().cpu()
        if not torch.isfinite(first.view(torch.float16)).all():
            raise Wrong("the reference product is not finite")
        if not torch.equal(multiply().cpu(), first):
            raise Wrong("two equal FP16 products differ")
        data = first.numpy().tobytes()
        print("PRODUCT", hashlib.sha256(data).hexdigest(), flush=True)
        if self.task == "prove-memory":
            try:
                with (self.run / "reference.fp16").open(
                    "xb"
                ) as out:  # the first one writes it; climb.py compares them all
                    out.write(data)
            except FileExistsError:
                pass
        return "products=2"

    def load(self) -> str:
        multiply = self.product()
        rows = PRODUCT[0]
        reference = torch.from_numpy(np.fromfile(self.run / "reference.fp16", dtype="<i2").reshape(rows, rows)).cuda()

        def exact(number: int) -> None:
            if not torch.equal(multiply(), reference):
                raise Wrong(f"FP16 product {number} is not bit for bit the reference")

        exact(0)
        self.ready()
        while not (self.stage / "go").exists():
            self.stop_if_asked()
            time.sleep(0.05)
        start = time.monotonic()
        products = 0
        while time.monotonic() - start < self.seconds and not (self.stage / "stop").exists():
            self.stop_if_asked()
            products += 1
            exact(products)
        return f"products={products}"


def rest() -> None:
    torch.cuda.synchronize()
    time.sleep(3)


def main() -> None:
    try:
        task, address, run, stage, seconds = sys.argv[1:]
        check_card()
        torch.use_deterministic_algorithms(True)
        worker = Worker(task, address, Path(run), Path(stage), float(seconds))
    except Exception as fault:
        leave(SETUP_FAULT, "SETUP", type(fault).__name__, fault)
    try:
        with torch.inference_mode():
            receipt = worker.work()
            torch.cuda.synchronize()
        leave(DONE, "DONE", receipt, "exact", worker.speed)
    except Stopped:
        leave(TOLD_TO_STOP, "STOPPED")
    except Wrong as wrong:
        leave(WRONG_DATA, "MISMATCH", wrong)
    except Exception as fault:
        leave(UNKNOWN, "UNKNOWN", type(fault).__name__, fault)


if __name__ == "__main__":
    main()
