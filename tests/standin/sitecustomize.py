"""Test only. Python loads this file by itself because pretend.py puts its folder on PYTHONPATH.

In the main program it shortens climb.py's waits. In a worker it either plays the worker (V100_WORKER=fake)
or lets the real work.py run with the CPU in place of the card (V100_WORKER=cpu). The program itself has no
test switches.
"""

import os
import resource
import sys
import time
from pathlib import Path

root = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(root / "clock"))
words = sys.orig_argv
worker = next((words[i + 1 :] for i, w in enumerate(words) if w.endswith("clock/work.py")), None)


def shorten():
    import climb

    climb.TIMES = climb.Times(
        step=0.1,
        top=0.1,
        warm=0.1,
        load_least=1.0,
        load_most=float(os.environ.get("V100_LOAD_MOST", 6)),
        steady=0.3,
        beat=0.03,
        journal=0.1,
        start=float(os.environ.get("V100_START", 40)),
        overtime=30,
        end=2,
        heat_blind=10,
        counters_blind=20,
        heat_pause=0.05,
        counters_pause=0.05,
    )
    import cards

    cards.EMPTY_WAIT, cards.SETTLE = 3, 0.1


def play(task, bdf, run, stage, seconds):
    """Do what the scenario says for this stage and card, then what a sound worker does."""
    from standin import change

    run, stage = Path(run), Path(stage)
    name = stage.name.split("-", 1)[1]
    order = change(lambda s: s["scenario"].get(f"{name}/{bdf}"))
    say = lambda *a: print(*a, flush=True)
    if order == "never starts":
        time.sleep(60)
        os._exit(3)
    if order == "setup":
        say("SETUP RuntimeError: the card does not answer")
        os._exit(5)
    (stage / f"ready-{bdf[5:]}").touch()
    if order == "mismatch":
        say("MISMATCH 3 words wrong")
        os._exit(9)
    if order == "dies":
        os._exit(1)
    if order == "no receipt":
        os._exit(0)
    if order in ("kill program", "kill keeper", "term program", "close terminal", "fault in the keeper"):
        keeper = int((run / "keeper.pid").read_text())
        if order == "fault in the keeper":
            (run / "ending.json").write_text("{")
        if order in ("kill program", "fault in the keeper"):
            os.kill(os.getppid(), 9)
        else:
            os.kill(keeper, {"kill keeper": 9, "term program": 15, "close terminal": 1}[order])
        time.sleep(20)
        os._exit(3)
    if order == "xid":
        with open(Path(os.environ["V100_STANDIN"]) / "journal", "a") as log:
            log.write("NVRM: Xid (PCI:0000:01:00): 48, pid='<unknown>', name=<unknown>, DBE\n")
        time.sleep(0.3)
        os._exit(1)
    if isinstance(order, dict):  # {"after": seconds, ...fields of the card to change}
        change(lambda s: s["cards"][order.get("card", bdf)].update({k: v for k, v in order.items() if k != "card"}))
        end = time.time() + 8
        while time.time() < end and not (run / "stop").exists() and not order.get("passes"):
            time.sleep(0.02)
        if (run / "stop").exists():
            os._exit(3)
    if task.startswith("prove"):
        if task == "prove-memory":
            try:
                with open(run / "reference.fp16", "xb") as out:
                    out.write(b"reference")
            except FileExistsError:
                pass
        import hashlib

        good = hashlib.sha256(b"reference").hexdigest()
        say("PRODUCT", "0" * 64 if order == "other product" else good)
        say("DONE products=2 exact")
    elif task == "sweep":
        say("DONE rounds=9 exact GB_per_s=900")
    elif task.startswith("patterns"):
        say("DONE passes=2 exact")
    elif task == "load":
        while not (stage / "go").exists():
            time.sleep(0.01)
        while not (stage / "stop").exists() and not (run / "stop").exists():
            time.sleep(0.01)
        say("DONE products=99 exact")
    os._exit(0)


def cpu():
    """The CPU stands in for the card: smaller block, smaller products, and one fault if V100_FAULT asks for it.

    It runs work.main() itself and never returns. Python would otherwise load work.py a second time as the main
    program, with its real 30 GiB block, in the host's memory.
    """
    resource.setrlimit(resource.RLIMIT_DATA, (4 * 2**30, 4 * 2**30))  # whatever goes wrong ends this process only
    import torch

    import memtest
    import work

    fault = os.environ.get("V100_FAULT")
    work.BLOCK_WORDS, work.CHUNK_WORDS, work.ROWS = 40 * 65536, 65536, 4096
    work.PRODUCT = (64, 128)
    empty, mm = torch.empty, torch.mm

    def small(words, device=None, **k):
        if words > work.CHUNK_WORDS * 64:
            raise RuntimeError(f"the stand-in for the card was asked for {words} words")
        return empty(words, **k)

    torch.empty = small
    if fault == "full size":
        work.BLOCK_WORDS = 30 * 2**30 // 4
    torch.Tensor.cuda = lambda self: self
    torch.cuda.synchronize = lambda: None
    torch.cuda.empty_cache = lambda: None
    torch.cuda.device_count = lambda: 1
    torch.cuda.get_device_capability = lambda i: (7, 0)
    torch.cuda.get_device_name = lambda i: "Tesla V100-SXM2-32GB" if fault != "card" else "Tesla P100"
    calls = []

    def product(a, b):
        calls.append(1)
        out = mm(a, b)
        if fault == "product" and len(calls) == 5:
            out[3, 3] += 1
        return out

    torch.mm = product
    if fault == "flip":
        write = memtest.Sweep.write

        def flipped(self):
            write(self)
            self.block[123456] ^= 1 << 9

        memtest.Sweep.write = flipped
    if fault == "memory":

        def full(*a, **k):
            raise torch.OutOfMemoryError("CUDA out of memory")

        torch.empty = full
    sys.argv = [str(root / "clock/work.py"), *worker]
    work.main()
    os._exit(1)


if worker and os.environ.get("V100_WORKER") == "cpu":
    cpu()
elif worker:
    play(*worker)
elif "climb" in words:
    shorten()
