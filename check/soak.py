"""Raise some cards, load the whole machine, test their memory, and put them back to stock if anything is off.

  python3 soak.py RUN_FOLDER                         look only: health, clocks; changes nothing
  python3 soak.py RUN_FOLDER 0000:03:00.0 ...        test these cards (listed under "stock" in machine.json)

RUN_FOLDER must exist and hold stock.fp16 (probe.py stock). Needs passwordless sudo for the agent,
journalctl and stock.py. No other program may use a card. Exit: 0 passed, the cards stay raised;
1 failed, the cards are back at stock and verified; 4 clock state unknown; 14 a new Xid: nothing more is written.
"""

import hashlib
import json
import os
import re
import subprocess as sp
import sys
import time
from pathlib import Path

import pynvml as nv

HERE = Path(__file__).resolve().parent
MACHINE = json.loads((HERE.parent / "machine.json").read_text())
AGENT = MACHINE["agent"]
RAISED, STOCK = MACHINE["raised"], MACHINE["stock"]
GPU_LIMIT, MEMORY_LIMIT = 80, 83  # degrees C
MINIMUM, MAXIMUM = 600, 900  # seconds of load


def log(*a):
    print(time.strftime("%H:%M:%SZ", time.gmtime()), *a, flush=True)


def end(code, *a):
    log(*a)
    Path("stop").touch()
    sys.exit(code)


def journal():
    """The kernel's Xid lines of this boot. Any line at all ends the test before a clock is written."""
    raw = sp.check_output(
        ["sudo", "-n", "journalctl", "-k", "-b", "-q", "--no-pager", "-o", "cat"], text=True, errors="replace"
    )
    if not raw or "Xid" in raw:
        end(14, "STOP: an Xid, or no kernel journal. No clock is written.", [l[:80] for l in raw.splitlines() if "Xid" in l])


def handle(bdf):
    return nv.nvmlDeviceGetHandleByPciBusId(bdf)


def heat(bdf):
    h = handle(bdf)
    memory = nv.nvmlDeviceGetFieldValues(h, [nv.NVML_FI_DEV_MEMORY_TEMP])[0].value.uiVal
    return nv.nvmlDeviceGetTemperature(h, 0), memory, nv.nvmlDeviceGetPowerUsage(h) / 1000


def ecc(bdf):
    """Corrected and uncorrected errors, since the driver loaded and in the card's life.

    The lifetime total is left out: it has read 0 on a card with thousands of errors (RESULTS.md)."""
    h, memory = handle(bdf), nv.NVML_MEMORY_LOCATION_DEVICE_MEMORY
    out = {}
    for scope, since in ((0, "since load"), (1, "lifetime")):
        for kind, name in ((0, "corrected"), (1, "uncorrected")):
            if scope == 0:
                out[since, name, "total"] = nv.nvmlDeviceGetTotalEccErrors(h, kind, scope)
            out[since, name, "memory"] = nv.nvmlDeviceGetMemoryErrorCounter(h, kind, scope, memory)
    return out


def pages(bdf):
    h = handle(bdf)
    return tuple(len(nv.nvmlDeviceGetRetiredPages(h, c)) for c in (0, 1)), nv.nvmlDeviceGetRetiredPagesPendingStatus(h)


def empty(bdf):
    h = handle(bdf)
    return not nv.nvmlDeviceGetComputeRunningProcesses(h) and not nv.nvmlDeviceGetMemoryInfo(h, version=nv.nvmlMemory_v2).used


def health(first):
    """What is wrong now, against the reading taken before anything was changed."""
    journal()
    bad = []
    for bdf, (count, retired) in first.items():
        now = ecc(bdf)
        grown = {k: (count[k], n) for k, n in now.items() if n > count[k] or (k[0] == "since load" and n)}
        if grown:
            bad.append((bdf, "ECC errors", grown))
        if pages(bdf) != retired:
            bad.append((bdf, "retired pages", retired, pages(bdf)))
    return bad


def agent(action, cards):
    if hashlib.sha256(Path(AGENT).read_bytes()).hexdigest() != MACHINE["agent_sha256"]:
        end(3, "STOP: this is not the agent named in machine.json")
    args = [s for b in cards for s in ("--card", b)]
    r = sp.run(["sudo", "-n", AGENT, action] + args, stdout=sp.PIPE, stderr=sp.STDOUT, text=True)
    log("AGENT", action, cards, "exit", r.returncode, "\n" + r.stdout.strip())
    if action != "status" and (r.returncode == 4 or r.returncode < 0):
        end(4, "STATE-UNKNOWN")
    return r.returncode, r.stdout


def clocks_ok(text, want):
    """Every wanted card once, at its NDIV, metered within 1 MHz of 13.5 x NDIV."""
    seen = {}
    for line in text.strip().splitlines():
        m = re.fullmatch(
            r"([0-9a-f]{2}:[0-9a-f]{2}\.[0-7]) · V100-SXM2-32GB · ([0-9.]+) MHz \(NDIV ([0-9]+)\) · metered ([0-9.]+)",
            line.strip(),
        )
        if not m or "0000:" + m[1] in seen:
            return False
        seen["0000:" + m[1]] = (int(m[3]), float(m[4]))
    return set(seen) == set(want) and all(seen[b][0] == n and abs(seen[b][1] - 13.5 * n) <= 1 for b, n in want.items())


def layout(high):
    """True when the cards in `high` run at 1,053 MHz and every other card at 877.5."""
    ok = True
    if high:
        rc, out = agent("status", high)
        ok = rc == 0 and clocks_ok(out, {b: 78 for b in high})
    low = [b for b in RAISED + STOCK if b not in high]
    if low:
        r = sp.run(
            ["sudo", "-n", "/usr/bin/python3", "-ISBu", "-c", (HERE.parent / "boot/stock.py").read_text()] + low,
            stdout=sp.PIPE, text=True,
        )
        log("STOCK CHECK exit", r.returncode, r.stdout.strip().replace("\n", " | "))
        ok = ok and r.returncode == 0
    return ok


def back(why, test):
    log("BACK TO STOCK:", why)
    journal()
    deadline = time.time() + 30
    while not all(empty(b) for b in test):
        if time.time() > deadline:
            end(4, "STATE-UNKNOWN: a tested card is still in use, its clock was not written")
        time.sleep(0.5)
    agent("restore", test)
    if not layout(RAISED):
        end(4, "STATE-UNKNOWN: the clocks could not be verified")
    log("VERDICT FAIL:", why, "- the tested cards are verified at 877.5 MHz")
    sys.exit(1)


def spawn(task, cards):
    kids = {}
    for bdf in cards:
        h = handle(bdf)
        index = str(nv.nvmlDeviceGetIndex(h))
        env = dict(os.environ, CUDA_VISIBLE_DEVICES=nv.nvmlDeviceGetUUID(h))
        out = open(f"{task}-{index}.work", "xb")
        kids[bdf] = sp.Popen([sys.executable, "-Bu", str(HERE / "work.py"), task, index, bdf], env=env, stdout=out, stderr=sp.STDOUT)
    return kids


def finish(kids):
    Path("stop").touch()
    t = time.time()
    while any(k.poll() is None for k in kids.values()) and time.time() - t < 15:
        time.sleep(0.2)
    for bdf, k in kids.items():
        if k.poll() is None:
            log("ending own worker", bdf, k.pid)
            k.terminate()
            k.wait()


def steady(hist):
    """Every card's highest reading of the last 120 s is at most 1 C over that of the 120 s before."""
    now = hist[-1][0]
    last = [row for s, row in hist if s >= now - 120]
    before = [row for s, row in hist if now - 240 <= s < now - 120]
    return bool(before) and all(max(r[b] for r in last) - max(r[b] for r in before) <= 1 for b in hist[-1][1])


def watch(kids, name, first):
    """Heat twice a second, ECC and journal once a minute. None when the test is over, else why it failed."""
    trace = open(f"{name}.heat", "x")
    start, hist, tick, boot = None, [], 0, time.time()
    while True:
        now = time.time()
        row = {b: heat(b) for b in first}
        print(f"{now:.2f}", *(f"{b}:{g}/{m}/{w:.0f}" for b, (g, m, w) in row.items()), file=trace, flush=True)
        hot = [(b, g, m) for b, (g, m, _) in row.items() if g >= GPU_LIMIT or m >= MEMORY_LIMIT]
        if hot or Path("heat80").exists():
            finish(kids)
            return f"heat {hot or Path('guard80.log').read_text().strip()} after {now - (start or now):.0f} s"
        if any(k.poll() not in (None, 0) for k in kids.values()):
            finish(kids)
            return f"a worker failed {[(b, k.poll()) for b, k in kids.items()]}"
        done = all(k.poll() == 0 for k in kids.values())
        if name == "memory" and done:
            return None
        if name == "load" and done:
            return "the load ended before the test did"
        if tick % 120 == 60:
            bad = health(first)
            if bad:
                finish(kids)
                return f"health {bad}"
        if name == "load" and start is None:
            if all(Path(f"ready-{nv.nvmlDeviceGetIndex(handle(b))}").exists() for b in kids):
                Path("all-go").touch()
                start = time.time()
                log("GO")
            elif now - boot > 90:
                finish(kids)
                return "the workers were not ready in 90 s"
        if start:
            hist.append((now - start, {b: v[0] for b, v in row.items()}))
        if tick % 60 == 0:
            log(name, f"{now - (start or boot):.0f} s", " ".join(f"{b[5:7]}:{g}/{m}" for b, (g, m, _) in row.items()))
        if name == "load" and start and now - start >= MINIMUM:
            level = steady(hist)
            if level or now - start >= MAXIMUM:
                finish(kids)
                return None if level else f"still getting hotter at {MAXIMUM} s"
        tick += 1
        time.sleep(max(0, 0.5 - (time.time() - now)))


def exact(task, cards, need, times):
    out = {b: Path(f"{task}-{nv.nvmlDeviceGetIndex(handle(b))}.work").read_text() for b in cards}
    log(task, {b: " ; ".join(o.strip().splitlines()[-2:]) for b, o in out.items()})
    return all(len(re.findall(need, o)) == times and "Error" not in o for o in out.values())


def main():
    folder, *test = sys.argv[1:]
    os.chdir(folder)
    if not set(test) <= set(STOCK) or len(set(test)) != len(test):
        sys.exit('STOP: test only cards listed under "stock" in machine.json')
    if not Path("stock.fp16").is_file() or Path("stop").exists():
        sys.exit("STOP: the run folder needs stock.fp16 and must not hold an earlier run")
    nv.nvmlInit()
    every = RAISED + STOCK
    if nv.nvmlDeviceGetCount() != len(every):
        sys.exit("STOP: machine.json does not list every card")
    first = {b: (ecc(b), pages(b)) for b in every}
    log("BEFORE", first, {b: heat(b) for b in every})
    if health(first) or not all(empty(b) for b in every) or not layout(RAISED):
        sys.exit("STOP before any change: a card is in use, has errors, or is not at its expected clock")
    if not test:
        log("LOOK ONLY, nothing changed")
        return
    if agent("apply", test)[0] or not layout(RAISED + test):
        back("the raised clock was not verified", test)
    guard = sp.Popen(["bash", str(HERE / "guard80.sh")])
    kids = spawn("load", every)
    why = watch(kids, "load", first)
    guard.wait()
    if why:
        back(why, test)
    if not exact("load", every, r"FP16 exact products=[1-9][0-9]* elapsed_s=", 1):
        back("a product was not exact or is missing", test)
    why = watch(spawn("memory", test), "memory", first)
    if why:
        back(why, test)
    if not exact("memory", test, r"memory pass=[13] bytes=32212254720 exact", 2):
        back("a memory pass was not exact or is missing", test)
    time.sleep(2)
    bad = health(first)
    if bad:
        back(str(bad), test)
    if not layout(RAISED + test):
        back("the clock was not verified at the end", test)
    log('VERDICT PASS: these cards stay at 1,053 MHz. Move them to "raised" in machine.json.', test)


if __name__ == "__main__":
    main()
