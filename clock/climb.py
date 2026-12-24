"""`climb`: raise the named cards step by step and test the memory at each step.

Two processes. The test process does the work and only ever says how it ended. The keeper, its parent, waits;
whatever ends the test (a verdict, Ctrl-C, a closed terminal, a crash, a kill), the keeper stops the workers
and, unless the verdict is PASS, puts the cards back to stock and verifies them. If the keeper is killed, the
test process notices and does the same. If both are killed at once nobody does: run `restore`, or restart.
"""

import hashlib
import json
import os
import re
import signal
import subprocess as sp
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import cards
from cards import GPU_LIMIT, HIGHEST, MEMORY_LIMIT, SIGNALS, STOCK, Agent, Ending, Kind, Machine, log, megahertz

STEPS = (69, 72, 75, 77, 78)  # 931.5, 972, 1,012.5, 1,039.5 and 1,053 MHz
WORK = Path(__file__).with_name("work.py")
# A worker that dies by itself: what its exit code means. Any other code: the cause is not known.
SETUP_FAULT, WRONG_DATA, TOLD_TO_STOP = 5, 9, 3


@dataclass(frozen=True)
class Times:
    """Seconds."""

    step: float = 60  # sweep at each step
    top: float = 120  # sweep at the last step
    warm: float = 900  # hot sweep; other people's cards failed at 1,053 MHz or above after 5 to 25 minutes
    load_least: float = 600
    load_most: float = 900
    steady: float = 120  # no card's highest reading rises by more than 1 C from one such window to the next
    beat: float = 0.5
    journal: float = 5  # between two looks for an Xid
    start: float = 180  # for a worker to become ready
    overtime: float = 1800  # for a worker to finish beyond its set time
    end: float = 20  # for the workers to end when asked
    heat_pause: float = 0.4
    counters_pause: float = 1
    heat_blind: float = 10  # without a temperature reading
    counters_blind: float = 120  # without a reading of the error counters


TIMES = Times()


def climb(machine: Machine, bdfs: list[str], top: int, go: bool) -> Ending:
    """The keeper."""
    refuse_bad_request(machine, bdfs, top)
    cards.ready_to_write(machine)
    agent = Agent(machine)
    if off := cards.off_clock(agent.read(machine.cards), machine.clocks()):
        raise Ending(Kind.REFUSED, "; ".join(p.text for p in off))
    run = Path.cwd() / time.strftime("climb-%Y%m%d-%H%M%S", time.gmtime())
    run.mkdir()
    cards.log_file = run / "log"
    log("run folder", run)
    (run / "keeper.pid").write_text(str(os.getpid()))
    try:
        ending = keep(run, lambda: Test(machine, bdfs, top, run).all(go), agent, bdfs)
    except Exception as fault:  # a fault of the keeper must not skip the way back either
        ending = own_fault(fault)
    if ending.kind in (Kind.PASS, Kind.PROOF):
        return ending
    if ending.kind is Kind.REFUSED:  # after the start this is a fault of the test, and a clock may have been written
        ending = Ending(Kind.NOT_TESTED, ending.why)
    ending = cards.put_back(agent, bdfs, ending)
    if ending.kind is Kind.XID and (run / "clocks.json").exists():
        raised = json.loads((run / "clocks.json").read_text())
        ending = Ending(
            Kind.XID,
            f"{ending.why} | last raised to: " + ", ".join(f"{bdf} {megahertz(ndiv)}" for bdf, ndiv in raised.items()),
        )
    return ending


def refuse_bad_request(machine: Machine, bdfs: list[str], top: int) -> None:
    if not STOCK < top <= HIGHEST:
        raise Ending(Kind.REFUSED, f"--to takes NDIV {STOCK + 1} to {HIGHEST}")
    if len(set(bdfs)) != len(bdfs):
        raise Ending(Kind.REFUSED, "a card is named twice")
    for bdf in bdfs:
        if bdf not in machine.cards:
            raise Ending(Kind.REFUSED, f"{bdf} is not in machine.json")
        if machine.cards[bdf].ndiv != STOCK:
            raise Ending(Kind.REFUSED, f"{bdf}: only a card listed at stock (ndiv {STOCK}) can climb")


def own_fault(fault: BaseException) -> Ending:
    log(traceback.format_exc())
    return Ending(Kind.NOT_TESTED, f"a fault of this program: {type(fault).__name__}: {fault}")


def keep(run: Path, test: Callable[[], Ending], agent: Agent, bdfs: list[str]) -> Ending:
    """Run the test in a process of its own and wait for it. When this returns, no worker is left."""
    asked: list[str] = []
    keeper = os.getpid()
    child = 0

    def pass_on(number: int, _: object) -> None:
        asked.append(signal.Signals(number).name)
        os.kill(child, signal.SIGTERM)

    signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    child = os.fork()
    if child == 0:
        try:
            os.setsid()  # away from the terminal; the workers and the agent stay in this process group
            signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)
            try:
                ending = test()
            except Ending as raised:
                ending = raised
            except Exception as fault:
                ending = own_fault(fault)
            if os.getppid() != keeper:  # nobody is left to act on the ending
                if ending.kind not in (Kind.PASS, Kind.PROOF):
                    ask_to_stop(run)
                    ending = cards.put_back(agent, bdfs, ending)
                log(f"VERDICT {ending.kind.value[0]}: {ending.why}")
            (run / "ending.new").write_text(json.dumps([ending.kind.name, ending.why]))
            (run / "ending.new").rename(run / "ending.json")
        finally:
            os._exit(0)  # never back into the keeper's code
    for number in SIGNALS:
        signal.signal(number, pass_on)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)
    os.waitid(os.P_PID, child, os.WEXITED | os.WNOWAIT)  # it stays a zombie, so its number is still ours to signal
    for number in SIGNALS:
        signal.signal(number, signal.SIG_IGN)
    status = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    ask_to_stop(run)
    end_group(child)
    if (run / "ending.json").exists():
        name, why = json.loads((run / "ending.json").read_text())
        return Ending(Kind[name], why)
    if asked:
        return Ending(Kind.NOT_TESTED, f"stopped by {asked[0]}")
    return Ending(Kind.NOT_TESTED, f"the test process died (exit {status})")


def ask_to_stop(run: Path) -> None:
    """Every worker looks for this file. If it cannot be written, end_group and put_back still do their part."""
    try:
        (run / "stop").touch()
    except OSError as fault:
        log("the file `stop` could not be written:", fault)


def end_group(group: int) -> None:
    """Wait for the workers, which end by themselves on the file `stop`; then insist."""
    for number in (0, signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(group, number)
            if number:
                log(f"own workers did not end in {TIMES.end:g} s, sent", signal.Signals(number).name)
            deadline = time.monotonic() + TIMES.end
            while time.monotonic() < deadline:
                os.killpg(group, 0)
                time.sleep(0.1)
        except ProcessLookupError:
            return
    log("a worker does not end")  # its card will read as in use, and put_back will say so


class Watcher(threading.Thread):
    """Repeats one reading until something is wrong. Heat and error counters have one each, so that a slow
    reading of the counters never delays the next temperature."""

    def __init__(self, name: str, look: Callable[[], Ending | None], pause: float, blind: float, run: Path) -> None:
        super().__init__(daemon=True)
        self.what, self.look, self.pause, self.blind, self.folder = name, look, pause, blind, run
        self.seen_at = time.monotonic()
        self.alarm: Ending | None = None

    def run(self) -> None:
        while not self.alarm:
            try:
                self.alarm = self.look()
            except Exception as fault:
                self.alarm = Ending(Kind.NOT_TESTED, f"no reading of the {self.what}: {type(fault).__name__}: {fault}")
            self.seen_at = time.monotonic()
            if self.alarm:
                ask_to_stop(self.folder)  # every worker ends on it, without waiting for the main loop
            time.sleep(self.pause)

    def ask(self) -> None:
        if self.alarm:
            raise self.alarm
        if time.monotonic() - self.seen_at > self.blind:
            raise Ending(Kind.NOT_TESTED, f"no reading of the {self.what} for {self.blind:g} s")


class Test:
    """Runs in the test process. Every way out is an Ending; nothing here restores a clock."""

    def __init__(self, machine: Machine, bdfs: list[str], top: int, run: Path) -> None:
        self.machine, self.tested, self.top, self.folder = machine, bdfs, top, run
        self.agent = replace(Agent(machine), own_session=False)
        self.clocks = machine.clocks()  # what every card should run at now
        self.raised = False
        self.stages = 0
        self.keeper = os.getppid()
        self.temperatures: list[tuple[float, dict[str, int]]] = []  # (time, core temperature of every card)
        self.uuids = {bdf: card.uuid for bdf, card in cards.read_cards().cards.items()}
        self.heat = Watcher("temperatures", self.look_at_heat, TIMES.heat_pause, TIMES.heat_blind, run)
        self.counters = Watcher(
            "error counters", self.look_at_counters, TIMES.counters_pause, TIMES.counters_blind, run
        )

    # The order of the test

    def all(self, go: bool) -> Ending:
        self.heat.start()
        self.counters.start()
        self.prove()
        if not go:
            return Ending(
                Kind.PROOF, "every part of the test started on every card at today's clocks; nothing was changed"
            )
        first, rest = self.tested[:1], self.tested[1:]
        self.raise_in_steps(first, "first")
        if rest:
            self.raise_in_steps(rest, "rest")
        self.stage("patterns", dict.fromkeys(self.tested, "patterns-1-3"), "passes=2")
        self.stage("load", dict.fromkeys(self.machine.cards, "load"), r"products=[1-9]\d*", TIMES.load_most + 60)
        self.stage("hot-sweep", dict.fromkeys(self.tested, "sweep"), r"rounds=[1-9]\d*", TIMES.warm)
        self.stage("patterns-again", dict.fromkeys(self.tested, "patterns-0-2"), "passes=2")
        time.sleep(cards.SETTLE)
        self.settle(self.machine.cards)
        self.verify_clocks()
        return Ending(
            Kind.PASS,
            f'{", ".join(self.tested)} passed at {megahertz(self.top)} and stay there. Put "ndiv": {self.top} for them in machine.json. A pass is not a guarantee.',
        )

    def prove(self) -> None:
        """The start-up work of every worker, at today's clocks. It also makes the reference product, on a card at stock."""
        every = {bdf: "prove-memory" if bdf in self.tested else "prove" for bdf in self.machine.cards}
        said = self.stage("proof", every, "products=2")
        digests = {bdf: re.findall(r"^PRODUCT ([0-9a-f]{64})$", text, re.M) for bdf, text in said.items()}
        reference = hashlib.sha256((self.folder / "reference.fp16").read_bytes()).hexdigest()
        if odd := [bdf for bdf, digest in digests.items() if digest != [reference]]:
            raise Ending(
                Kind.NOT_TESTED,
                f"the cards do not agree on the reference product at today's clocks: {', '.join(odd)} differ from the file",
            )

    def raise_in_steps(self, bdfs: list[str], name: str) -> None:
        for ndiv in [n for n in STEPS if n < self.top] + [self.top]:
            log("step", *bdfs, "to", megahertz(ndiv))
            self.clocks.update(dict.fromkeys(bdfs, ndiv))
            # Written before the clock is: after an Xid this file is the only word on what was set.
            (self.folder / "clocks.json").write_text(
                json.dumps({bdf: self.clocks[bdf] for bdf in self.tested if self.clocks[bdf] != STOCK})
            )
            self.raised = True
            self.agent.set(ndiv, bdfs)
            cards.stop_on_xid(self.machine)
            self.verify_clocks()
            self.stage(
                f"sweep-{ndiv}-{name}",
                dict.fromkeys(bdfs, "sweep"),
                r"rounds=[1-9]\d*",
                TIMES.top if ndiv == self.top else TIMES.step,
            )

    def verify_clocks(self) -> None:
        if off := cards.off_clock(self.agent.read(self.clocks), self.clocks):
            raise cards.verdict(off)

    # One stage: a worker on each card, watched until all are done

    def stage(self, name: str, tasks: dict[str, str], receipt: str, seconds: float = 0) -> dict[str, str]:
        """Returns what each worker said. Afterwards the cards are empty and every counter has been read again."""
        self.stages += 1
        folder = self.folder / f"{self.stages:02}-{name}"
        folder.mkdir()
        log("stage", name, "|", self.where())
        workers = {bdf: self.spawn(task, bdf, folder, seconds) for bdf, task in tasks.items()}
        self.watch(name, folder, workers, seconds)
        said = {bdf: self.said(folder, bdf) for bdf in tasks}
        for bdf, text in said.items():
            log("   ", bdf, "".join(text.strip().splitlines()[-1:]))
            if len(re.findall(rf"^DONE {receipt} exact", text, re.M)) != 1:
                raise Ending(
                    self.unexplained(), f"{name}: the worker on {bdf} ended without its receipt | {self.where()}"
                )
        self.settle(tasks)
        return said

    def spawn(self, task: str, bdf: str, folder: Path, seconds: float) -> sp.Popen:
        environment = {
            **os.environ,
            "CUDA_VISIBLE_DEVICES": self.uuids[bdf],
            "CUBLAS_WORKSPACE_CONFIG": ":4096:8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        with (folder / f"{bdf[5:]}.log").open("xb") as out:
            return sp.Popen(
                [sys.executable, "-u", str(WORK), task, bdf, str(self.folder), str(folder), str(seconds)],
                env=environment,
                stdin=sp.DEVNULL,
                stdout=out,
                stderr=sp.STDOUT,
            )

    def watch(self, name: str, folder: Path, workers: dict[str, sp.Popen], seconds: float) -> None:
        born = looked = said = time.monotonic()
        started = 0.0  # when the last worker was ready
        while True:
            now = time.monotonic()
            self.heat.ask()
            self.counters.ask()
            if os.getppid() != self.keeper:
                raise Ending(Kind.NOT_TESTED, "the program that keeps watch over this test was killed")
            codes = {bdf: worker.poll() for bdf, worker in workers.items()}
            if any(codes.values()):
                self.judge(name, folder, codes)
            if now - looked >= TIMES.journal:
                cards.stop_on_xid(self.machine)
                looked = now
            if not started:
                if waiting := [bdf for bdf in workers if not (folder / f"ready-{bdf[5:]}").exists()]:
                    if now - born > TIMES.start:
                        raise Ending(
                            Kind.NOT_TESTED, f"{name}: not ready after {TIMES.start:g} s: {', '.join(waiting)}"
                        )
                else:
                    started = now
                    (folder / "go").touch()
            elif name == "load" and self.load_is_over(started, codes):
                (folder / "stop").touch()
            if now - said >= 30:
                log(
                    "   ",
                    name,
                    f"{now - born:.0f} s",
                    " ".join(f"{bdf[5:]}:{t}" for bdf, t in self.temperatures[-1][1].items()),
                )
                said = now
            if all(code == 0 for code in codes.values()):
                return
            if now - born > TIMES.start + seconds + TIMES.overtime:
                raise Ending(self.unexplained(), f"{name}: not finished after {now - born:.0f} s | {self.where()}")
            time.sleep(TIMES.beat)

    def load_is_over(self, started: float, codes: dict[str, int | None]) -> bool:
        """True once no card gets hotter. All cards work together, because the heat of one depends on its neighbours."""
        now = time.monotonic()
        if 0 in codes.values() and now - started < TIMES.load_least:
            raise Ending(Kind.NOT_TESTED, "the load ended before the test did")
        if now - started < TIMES.load_least:
            return False
        recent = list(self.temperatures)
        last = [row for at, row in recent if at >= now - TIMES.steady]
        before = [row for at, row in recent if now - 2 * TIMES.steady <= at < now - TIMES.steady]
        rising = [
            bdf
            for bdf in self.machine.cards
            if not last or not before or max(r[bdf] for r in last) - max(r[bdf] for r in before) > 1
        ]
        if rising and now - started >= TIMES.load_most:
            raise Ending(
                Kind.FAIL,
                f"heat, not a memory error: still getting hotter after {TIMES.load_most:g} s: {', '.join(rising)} | {self.where()}",
            )
        return not rising

    def judge(self, name: str, folder: Path, codes: dict[str, int | None]) -> None:
        """What it means that a worker ended badly. One that was told to stop has no news of its own."""
        bad = {bdf: code for bdf, code in codes.items() if code not in (None, 0, TOLD_TO_STOP)}
        if not bad:
            time.sleep(TIMES.beat)
            self.heat.ask()
            self.counters.ask()
            raise Ending(self.unexplained(), f"{name}: a worker was stopped, by nobody here | {self.where()}")
        last = "; ".join(
            f"{bdf} (exit {code}): {' '.join(self.said(folder, bdf).strip().splitlines()[-1:])}"
            for bdf, code in bad.items()
        )
        if WRONG_DATA in bad.values():
            raise Ending(Kind.FAIL, f"memory: {name}: {last} | {self.where()}")
        if set(bad.values()) == {SETUP_FAULT}:
            raise Ending(Kind.NOT_TESTED, f"{name}: a worker could not start: {last}")
        raise Ending(self.unexplained(), f"{name}: a worker died, cause not shown: {last} | {self.where()}")

    def settle(self, bdfs: dict) -> None:
        """The cards are empty again and nothing is wrong on any card."""
        still = cards.wait_until_empty(bdfs)
        cards.stop_on_xid(self.machine)
        if found := cards.problems(self.machine, cards.read_cards()):
            raise self.at_clock(cards.verdict(found))
        if still:
            raise Ending(Kind.NOT_TESTED, "; ".join(still))

    # Small things

    def unexplained(self) -> Kind:
        return Kind.INCONCLUSIVE if self.raised else Kind.NOT_TESTED

    def where(self) -> str:
        return "tested cards at " + ", ".join(f"{bdf} {megahertz(self.clocks[bdf])}" for bdf in self.tested)

    def at_clock(self, ending: Ending) -> Ending:
        return Ending(ending.kind, f"{ending.why} | {self.where()}")

    def said(self, folder: Path, bdf: str) -> str:
        return (folder / f"{bdf[5:]}.log").read_text(errors="replace")

    def look_at_heat(self) -> Ending | None:
        fields = ["temperature.gpu", "temperature.memory", "power.draw"]
        rows = cards.query(fields)
        now = time.monotonic()
        row = {bdf: (int(rows[bdf][fields[0]]), int(rows[bdf][fields[1]])) for bdf in self.machine.cards}
        self.temperatures.append((now, {bdf: gpu for bdf, (gpu, _) in row.items()}))
        with (self.folder / "heat.csv").open("a") as out:
            out.write(
                f"{time.time():.1f},"
                + ",".join(f"{bdf[5:]},{gpu},{memory},{rows[bdf]['power.draw']}" for bdf, (gpu, memory) in row.items())
                + "\n"
            )
        hot = [
            f"{bdf} at {gpu} C, memory {memory} C"
            for bdf, (gpu, memory) in row.items()
            if gpu >= GPU_LIMIT or memory >= MEMORY_LIMIT
        ]
        return self.at_clock(Ending(Kind.FAIL, f"heat, not a memory error: {'; '.join(hot)}")) if hot else None

    def look_at_counters(self) -> Ending | None:
        """The memory's own ECC counter of every card, among others: the first corrected error is the only early warning there is."""
        found = cards.problems(self.machine, cards.read_cards())
        return self.at_clock(cards.verdict(found)) if found else None
