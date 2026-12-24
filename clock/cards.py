"""The rules of v100-memory-clock: what a sound card is, when a clock may be written, and the way back to stock.

Every command uses these functions, so each rule stands here once. Only the standard library is used:
unit.py writes this whole file into the systemd units, and root then loads nothing from a user's folder.
The register itself is written by one program only, FBR ROM's agent (agent/).
"""

import hashlib
import json
import os
import re
import signal
import subprocess as sp
import time
import traceback
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

STOCK, HIGHEST = 65, 78  # NDIV, 13.5 MHz a step: 877.5 and 1,053 MHz. We have not tested higher.
GPU_LIMIT, MEMORY_LIMIT = 80, 83  # degrees C
MODEL, DEVICE = "V100-SXM2-32GB", 0x1DB510DE  # device and vendor id
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
EMPTY_WAIT = 30  # seconds for a card to become empty after its last program ended
SETTLE = 1.0  # seconds for the kernel log and the counters to catch up with a program that died

# Places the driver counts ECC errors in: our word, and nvidia-smi's.
PLACES = {
    "memory": "device_memory", "registers": "register_file", "L1": "l1_cache", "L2": "l2_cache",
    "texture": "texture_memory", "units": "cbu", "total": "total",
}  # fmt: skip
KINDS = ("corrected", "uncorrected")
SCOPES = ("volatile", "aggregate")  # since the driver was loaded; in the card's life
PAGES = {"single-bit pages": "retired_pages.single_bit_ecc.count", "double-bit pages": "retired_pages.double_bit.count"}
COUNTS = [f"{kind} {place}" for kind in KINDS for place in PLACES if place != "total"] + list(PAGES)


class Kind(Enum):
    """How a command can end: its word and its exit code."""

    PASS = ("PASS", 0)
    PROOF = ("PROOF PASSED", 0)
    FAIL = ("FAIL", 1)  # the memory, the heat, or a machine that is not as listed; the text says which
    REFUSED = ("REFUSED", 2)  # before any write
    UNKNOWN = ("STATE UNKNOWN", 4)
    NOT_TESTED = ("NOT TESTED", 5)  # the test's own fault: nothing was learned about the card
    INCONCLUSIVE = ("INCONCLUSIVE", 6)
    XID = ("XID", 14)  # the driver reported a card error: no clock is written any more


class Ending(Exception):
    def __init__(self, kind: Kind, why: str) -> None:
        super().__init__(why)
        self.kind, self.why = kind, why


log_file: Path | None = None  # climb.py sets it


def log(*words: object, to_terminal: bool = True) -> None:
    """To the terminal and the run's log. A closed terminal or a full disk must not stop the way back to stock."""
    line = (time.strftime("%H:%M:%SZ ", time.gmtime()) + " ".join(map(str, words)) + "\n").encode()
    if to_terminal:
        try:
            os.write(1, line)
        except OSError:
            pass
    if log_file:
        try:
            with log_file.open("ab") as out:
                out.write(line)
        except OSError:
            pass


# machine.json


@dataclass(frozen=True)
class Listed:
    """One card as machine.json describes it. `known` is its history: errors and pages that are no news."""

    ndiv: int
    known: dict[str, int]


@dataclass(frozen=True)
class Machine:
    agent: Path
    agent_sha256: str
    power_limit_w: int
    acknowledged_xids: Path | None
    cards: dict[str, Listed]

    def clocks(self) -> dict[str, int]:
        return {bdf: card.ndiv for bdf, card in self.cards.items()}


def parse_machine(text: str) -> Machine:
    """machine.json with every field checked. Anything missing, misspelled or out of range is refused."""

    def need(ok: bool, why: str) -> None:
        if not ok:
            raise Ending(Kind.REFUSED, f"machine.json: {why}")

    def fields(entry: object, required: set[str], optional: set[str], where: str) -> None:
        need(isinstance(entry, dict), f"{where} must be a JSON object")
        need(required <= set(entry), f"{where} lacks {sorted(required - set(entry))}")
        need(
            set(entry) <= required | optional, f"{where} has unknown fields {sorted(set(entry) - required - optional)}"
        )

    def whole(value: object) -> bool:
        return type(value) is int and value >= 0

    try:
        raw = json.loads(text)
    except ValueError as error:
        raise Ending(Kind.REFUSED, f"machine.json is not JSON: {error}") from error
    fields(raw, {"agent", "agent_sha256", "power_limit_w", "acknowledged_xids", "cards"}, set(), "the file")
    need(isinstance(raw["agent"], str) and raw["agent"].startswith("/"), "agent must be a full path")
    need(bool(re.fullmatch(r"[0-9a-f]{64}", str(raw["agent_sha256"]))), "agent_sha256 is not a sha256")
    need(whole(raw["power_limit_w"]), "power_limit_w must be whole watts")
    acknowledged = raw["acknowledged_xids"]
    need(
        acknowledged is None or isinstance(acknowledged, str) and acknowledged.startswith("/"),
        "acknowledged_xids must be null or a full path",
    )
    need(isinstance(raw["cards"], dict) and bool(raw["cards"]), "cards must list every V100")
    cards = {}
    for bdf, card in raw["cards"].items():
        need(
            bool(re.fullmatch(r"0000:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", bdf)),
            f"{bdf!r} is not an address like 0000:bb:dd.f",
        )
        fields(card, {"ndiv"}, {"known"}, bdf)
        need(whole(card["ndiv"]) and STOCK <= card["ndiv"] <= HIGHEST, f"{bdf}: ndiv must be {STOCK} to {HIGHEST}")
        known = card.get("known", {})
        fields(known, set(), set(COUNTS), f"{bdf} known")
        need(all(map(whole, known.values())), f"{bdf}: known counts must be whole numbers")
        cards[bdf] = Listed(card["ndiv"], known)
    return Machine(
        Path(raw["agent"]),
        raw["agent_sha256"],
        raw["power_limit_w"],
        Path(acknowledged) if acknowledged else None,
        cards,
    )


# What the driver and the kernel say. Reading only.


def output(command: list[str]) -> str:
    """The command's output. A command that fails or hangs is an error, never an empty answer."""
    done = sp.run(
        command,
        stdin=sp.DEVNULL,
        stdout=sp.PIPE,
        stderr=sp.STDOUT,
        text=True,
        errors="replace",
        timeout=60,
        start_new_session=True,
    )
    if done.returncode:
        raise RuntimeError(f"{command[0]} ended with {done.returncode}: {done.stdout.strip()[-300:]}")
    return done.stdout


def privileged(command: list[str]) -> list[str]:
    return command if os.geteuid() == 0 else ["sudo", "-n", *command]


def query(fields: list[str]) -> dict[str, dict[str, str]]:
    """One question to the driver: {address in the form 0000:bb:dd.f: {field: text}}."""
    text = output(["nvidia-smi", "--query-gpu=" + ",".join(["pci.bus_id", *fields]), "--format=csv,noheader,nounits"])
    rows = {}
    for line in text.splitlines():
        address, *cells = (cell.strip() for cell in line.split(","))
        if len(cells) != len(fields):
            raise RuntimeError(f"nvidia-smi: unexpected line {line[:200]!r}")
        rows[address.lower()[-12:]] = dict(zip(fields, cells, strict=True))
    if not rows:
        raise RuntimeError("nvidia-smi shows no card")
    return rows


def ecc_field(kind: str, scope: str, place: str) -> str:
    return f"ecc.errors.{kind}.{scope}.{PLACES[place]}"


def ecc_counts(row: dict[str, str], scope: str) -> dict[str, int]:
    """Errors by place, without zeros. A place this card does not have is left out; the memory's own counter must answer.

    The lifetime total asked for alone has read 0 on a card with thousands of errors (RESULTS.md), so the
    memory's own counter is always in the same question, and no rule below rests on the lifetime total.
    """
    counts = {}
    for kind in KINDS:
        for place in PLACES:
            text = row[ecc_field(kind, scope, place)]
            if text in ("[N/A]", "[Not Supported]") and place not in ("memory", "total"):
                continue
            if int(text):
                counts[f"{kind} {place}"] = int(text)
    return counts


@dataclass(frozen=True)
class Reading:
    """One V100-SXM2-32GB as the driver sees it now."""

    uuid: str  # needed to start a worker on this card; never printed
    temperature: int
    memory_temperature: int
    power_limit: float
    ecc_on: bool
    now: dict[str, int]  # ECC errors since the driver was loaded
    life: dict[str, int]  # ECC errors in the card's life
    pages: dict[str, int]
    page_pending: str
    recovery: str


@dataclass(frozen=True)
class Seen:
    cards: dict[str, Reading]
    other_models: set[str]


def read_cards() -> Seen:
    errors = [ecc_field(kind, scope, place) for kind in KINDS for scope in SCOPES for place in PLACES]
    rows = query([
        "pci.device_id", "uuid", "temperature.gpu", "temperature.memory", "power.limit", "ecc.mode.current",
        "ecc.mode.pending", "retired_pages.pending", "gpu_recovery_action", *PAGES.values(), *errors,
    ])  # fmt: skip
    ours = {bdf: row for bdf, row in rows.items() if int(row["pci.device_id"], 16) == DEVICE}
    cards = {
        bdf: Reading(
            uuid=row["uuid"],
            temperature=int(row["temperature.gpu"]),
            memory_temperature=int(row["temperature.memory"]),
            power_limit=float(row["power.limit"]),
            ecc_on=(row["ecc.mode.current"], row["ecc.mode.pending"]) == ("Enabled", "Enabled"),
            now=ecc_counts(row, "volatile"),
            life=ecc_counts(row, "aggregate"),
            pages={name: int(row[field]) for name, field in PAGES.items()},
            page_pending=row["retired_pages.pending"],
            recovery=row["gpu_recovery_action"],
        )
        for bdf, row in ours.items()
    }
    return Seen(cards, set(rows) - set(ours))


def new_xids(machine: Machine) -> list[str]:
    """The Xid lines (card errors) in the kernel log of this start that the owner has not acknowledged.

    The file of acknowledged lines begins with the id of the start they belong to; for any other start it
    counts as empty. Each line in it covers one line of the log.
    """
    text = output(privileged(["journalctl", "-k", "-b", "-q", "--no-pager", "-o", "cat"]))
    if not text.strip():
        raise RuntimeError("the kernel log of this start is empty, so an Xid could not be seen")
    known: list[str] = []
    if machine.acknowledged_xids and machine.acknowledged_xids.exists():
        start, *lines = machine.acknowledged_xids.read_text().splitlines() or [""]
        if start == Path("/proc/sys/kernel/random/boot_id").read_text().strip():
            known = lines
    new = []
    for line in text.splitlines():
        if "Xid" in line:
            if line in known:
                known.remove(line)
            else:
                new.append(line)
    return new


def stop_on_xid(machine: Machine) -> None:
    if lines := new_xids(machine):
        raise Ending(
            Kind.XID,
            f"the driver reported a card error (Xid): {lines[0][:160]} | no clock is written; see README, After an Xid",
        )


# What is wrong with a card


@dataclass(frozen=True)
class Problem:
    kind: Kind  # what a test that meets it has to say
    text: str


def words(counts: dict[str, int]) -> str:
    return ", ".join(f"{name} {n}" for name, n in counts.items()) or "0"


def problems(machine: Machine, seen: Seen) -> list[Problem]:
    """Everything but the clock that is not as machine.json says."""
    found = [
        Problem(Kind.NOT_TESTED, f"{bdf} is a V100-SXM2-32GB but not in machine.json")
        for bdf in seen.cards
        if bdf not in machine.cards
    ]
    for bdf, listed in machine.cards.items():
        card = seen.cards.get(bdf)
        if card is None:
            what = (
                "is not a V100-SXM2-32GB" if bdf in seen.other_models else "is listed, but the driver does not see it"
            )
            found.append(Problem(Kind.INCONCLUSIVE, f"{bdf} {what}"))
            continue
        # A count that reads lower than before, or a lifetime total that appears, is the reading and no new error.
        grown = {k: n for k, n in card.life.items() if not k.endswith("total") and n > listed.known.get(k, 0)}
        pages = {k: n for k, n in card.pages.items() if n > listed.known.get(k, 0)}
        for wrong, kind, text in (
            (card.now, Kind.FAIL, f"ECC errors, {words(card.now)} since the driver was loaded"),
            (grown, Kind.FAIL, f"ECC errors, {words(grown)} in its life; machine.json knows {words(listed.known)}"),
            (pages, Kind.FAIL, f"retired memory, {words(pages)}; machine.json knows {words(listed.known)}"),
            (
                card.page_pending != "No",
                Kind.FAIL,
                f"a memory page is waiting to be retired (pending: {card.page_pending})",
            ),
            (card.temperature >= GPU_LIMIT, Kind.FAIL, f"heat, not a memory error: {card.temperature} C"),
            (
                card.memory_temperature >= MEMORY_LIMIT,
                Kind.FAIL,
                f"heat, not a memory error: memory at {card.memory_temperature} C",
            ),
            (card.recovery != "None", Kind.INCONCLUSIVE, f"NVIDIA's recovery action is {card.recovery}, not None"),
            (not card.ecc_on, Kind.NOT_TESTED, "ECC is off, or will be after a restart"),
            (
                card.power_limit != machine.power_limit_w,
                Kind.NOT_TESTED,
                f"power limit {card.power_limit:g} W, listed {machine.power_limit_w} W",
            ),
        ):
            if wrong:
                found.append(Problem(kind, f"{bdf}: {text}"))
    return found


def verdict(found: list[Problem]) -> Ending:
    """One ending for several problems: a failure of the card outranks what is unclear, and that a fault of the test."""
    worst = next(kind for kind in (Kind.FAIL, Kind.INCONCLUSIVE, Kind.NOT_TESTED) if any(p.kind is kind for p in found))
    return Ending(worst, "; ".join(p.text for p in found))


def in_use(bdfs: Iterable[str]) -> list[str]:
    """Which of these cards a program is on. A question of its own, so that a card whose temperature or
    counters cannot be read any more can still go back to stock."""
    used = query(["memory.used"])
    programs = output(["nvidia-smi", "--query-compute-apps=gpu_bus_id,pid", "--format=csv,noheader"])
    clients = [line.split(",")[0].strip().lower()[-12:] for line in programs.splitlines()]
    return [
        f"{bdf} is in use ({used[bdf]['memory.used']} MiB, {clients.count(bdf)} programs)"
        for bdf in bdfs
        if bdf in used and (int(used[bdf]["memory.used"]) or bdf in clients)
    ]


def wait_until_empty(bdfs: Iterable[str]) -> list[str]:
    """What is still in use after EMPTY_WAIT seconds at most."""
    wanted = list(bdfs)
    deadline = time.monotonic() + EMPTY_WAIT
    while (still := in_use(wanted)) and time.monotonic() < deadline:
        time.sleep(0.5)
    return still


# The clock agent


@dataclass(frozen=True)
class Clock:
    ndiv: int
    metered: float

    def __str__(self) -> str:
        return f"{megahertz(self.ndiv)} (NDIV {self.ndiv}, metered {self.metered:.1f})"


def megahertz(ndiv: int) -> str:
    return f"{13.5 * ndiv:.1f} MHz"


def parse_status(text: str, model: str = MODEL) -> dict[str, Clock]:
    """The agent's `status` lines as {address: clock}. A line that is not a healthy reading is left out."""
    clocks = {}
    for line in text.splitlines():
        match = re.fullmatch(
            r"([0-9a-f]{2}:[0-9a-f]{2}\.[0-7]) · (\S+) · ([0-9.]+) MHz \(NDIV ([0-9]+)\) · metered ([0-9.]+)",
            line.strip(),
        )
        if not match or match[2] != model:
            continue
        bdf, ndiv, metered = "0000:" + match[1], int(match[4]), float(match[5])
        if bdf in clocks:
            raise RuntimeError(f"the agent named {bdf} twice")
        if float(match[3]) == 13.5 * ndiv and abs(metered - 13.5 * ndiv) <= 1:
            clocks[bdf] = Clock(ndiv, metered)
    return clocks


@dataclass(frozen=True)
class Agent:
    """FBR ROM's program. Nothing else here writes a clock."""

    machine: Machine
    # Its own session, so that Ctrl-C at the terminal cannot stop it half way. The test process of `climb`
    # sets this to False: it has no terminal, and its keeper must be able to see that the agent has ended.
    own_session: bool = True

    def run(self, action: str, bdfs: list[str], *more: str) -> tuple[int, str]:
        if hashlib.sha256(self.machine.agent.read_bytes()).hexdigest() != self.machine.agent_sha256:
            raise Ending(Kind.REFUSED, f"{self.machine.agent} is not the agent named in machine.json")
        command = [str(self.machine.agent), action, *more, *(word for bdf in bdfs for word in ("--card", bdf))]
        # No time limit: a clock change must never be cut short.
        done = sp.run(
            privileged(command),
            stdin=sp.DEVNULL,
            stdout=sp.PIPE,
            stderr=sp.STDOUT,
            text=True,
            start_new_session=self.own_session,
        )
        log(
            "agent",
            action,
            *more,
            *bdfs,
            "| exit",
            done.returncode,
            "\n" + done.stdout.strip(),
            to_terminal=action != "status" or done.returncode != 0,
        )
        return done.returncode, done.stdout

    def read(self, bdfs: Iterable[str]) -> dict[str, Clock]:
        """Read only. A card without a healthy reading is missing from the answer."""
        wanted = list(bdfs)
        clocks = parse_status(self.run("status", wanted)[1])
        return {bdf: clocks[bdf] for bdf in wanted if bdf in clocks}

    def set(self, ndiv: int, bdfs: list[str]) -> None:
        """One write per card. The agent measures the result itself; so does every caller afterwards."""
        if not bdfs or not set(bdfs) <= set(self.machine.cards) or not STOCK <= ndiv <= HIGHEST:
            raise ValueError(f"never written: NDIV {ndiv} on {bdfs}")
        code, _ = self.run("restore", bdfs) if ndiv == STOCK else self.run("apply", bdfs, "--ndiv", str(ndiv))
        if code not in (0, 2, 3):  # 0 done, 2 nothing changed, 3 back where it started
            raise Ending(
                Kind.UNKNOWN,
                f"the agent ended with {code}: do not use {', '.join(bdfs)}, restart the machine | {self.say(bdfs)}",
            )
        if code:
            raise Ending(
                Kind.NOT_TESTED, f"the clock {megahertz(ndiv)} did not take on {', '.join(bdfs)} (agent exit {code})"
            )

    def say(self, bdfs: Iterable[str]) -> str:
        """Read these clocks and put them in words, for a verdict."""
        wanted = list(bdfs)
        clocks = self.read(wanted)
        return ", ".join(
            f"{bdf} at {clocks[bdf]}" if bdf in clocks else f"{bdf}: no healthy clock reading" for bdf in wanted
        )


def off_clock(clocks: dict[str, Clock], want: dict[str, int]) -> list[Problem]:
    """The cards of a reading that are not at the wanted clock."""
    found = []
    for bdf, ndiv in want.items():
        if bdf not in clocks:
            found.append(Problem(Kind.INCONCLUSIVE, f"{bdf}: no healthy clock reading"))
        elif clocks[bdf].ndiv != ndiv:
            found.append(Problem(Kind.NOT_TESTED, f"{bdf} runs at {clocks[bdf]}, expected {megahertz(ndiv)}"))
    return found


# The way back


def to_stock(agent: Agent, bdfs: Iterable[str]) -> None:
    """Restore the cards that are not at stock, then read them all again.

    The agent's exit code is not trusted here: after a failed `restore` it goes back to the clock it started
    from, which is the raised one, and exits 3 (AUDIT.md). Only a reading of 877.5 MHz counts as stock.
    """
    every = list(bdfs)
    clocks = agent.read(every)
    raised = [bdf for bdf in every if bdf not in clocks or clocks[bdf].ndiv != STOCK]
    if not raised:
        return
    try:
        agent.set(STOCK, raised)
    except Ending as ending:
        if ending.kind is not Kind.NOT_TESTED:
            raise
        log("the restore failed:", ending.why)
    if off := off_clock(agent.read(every), dict.fromkeys(every, STOCK)):
        raise Ending(
            Kind.UNKNOWN,
            f"not verified at stock: {'; '.join(p.text for p in off)} | do not use these cards, restart the machine",
        )


def weigh_errors(machine: Machine, ending: Ending) -> Ending:
    """An error count or a retired page outranks whatever else ended the run."""
    try:
        errors = [p for p in problems(machine, read_cards()) if p.kind is Kind.FAIL]
    except Exception as fault:  # this must not keep a card from going back to stock
        return Ending(ending.kind, f"{ending.why} | the error counters could not be read afterwards: {fault}")
    if errors and ending.kind is not Kind.FAIL:
        return Ending(Kind.FAIL, f"{verdict(errors).why} | first seen as: {ending.why}")
    return ending


def put_back(agent: Agent, bdfs: list[str], ending: Ending) -> Ending:
    """The one way out of anything that did not pass: these cards go to stock and are read again.

    Returns what the command has to say in the end. After a new Xid, or a write that left a card in an
    unknown state, nothing more is written.
    """
    for number in SIGNALS:
        signal.signal(number, signal.SIG_IGN)
    log(f"{ending.kind.value[0]}: {ending.why}")
    try:
        if ending.kind in (Kind.XID, Kind.UNKNOWN):
            return ending
        if not bdfs:
            return Ending(ending.kind, f"{ending.why} | no clock was written")
        log("back to stock:", *bdfs)
        time.sleep(SETTLE)
        still = wait_until_empty(bdfs)
        stop_on_xid(agent.machine)
        ending = weigh_errors(agent.machine, ending)
        if still:
            return Ending(
                Kind.UNKNOWN, f"{'; '.join(still)}: its clock was not written | {agent.say(bdfs)} | {ending.why}"
            )
        to_stock(agent, bdfs)
        stop_on_xid(agent.machine)
        return Ending(ending.kind, f"{ending.why} | verified at stock, {megahertz(STOCK)}: {', '.join(bdfs)}")
    except Ending as worse:
        # Anything but an Xid means here that a card may still be raised, whatever word it came with.
        kind = Kind.XID if worse.kind is Kind.XID else Kind.UNKNOWN
        return Ending(kind, f"{worse.why} | before that: {ending.why}")
    except Exception as fault:
        log(traceback.format_exc())
        return Ending(
            Kind.UNKNOWN, f"the way back to stock failed: {type(fault).__name__}: {fault} | before that: {ending.why}"
        )


# Commands


def ready_to_write(machine: Machine) -> None:
    """Every reason not to raise a clock. Raises before anything is written."""
    stop_on_xid(machine)
    found = [p.text for p in problems(machine, read_cards())] + in_use(machine.cards)
    if found:
        raise Ending(Kind.REFUSED, "; ".join(found))


def check(machine: Machine) -> Ending:
    """Read only: is every card as machine.json says?"""
    stop_on_xid(machine)
    seen = read_cards()
    clocks = Agent(machine).read(machine.cards)
    for bdf, card in seen.cards.items():
        log(
            bdf, clocks.get(bdf, "no healthy clock reading"), "| ECC since driver load", words(card.now), "| in its life", words(card.life),
            "| pages", words({k: n for k, n in card.pages.items() if n}), "pending", card.page_pending, "| recovery", card.recovery,
            f"| {card.power_limit:g} W | {card.temperature} C, memory {card.memory_temperature} C",
        )  # fmt: skip
    found = problems(machine, seen) + off_clock(clocks, machine.clocks())
    if found:
        return Ending(Kind.FAIL, "not as listed: " + "; ".join(p.text for p in found))
    return Ending(Kind.PASS, f"all {len(machine.cards)} cards are as machine.json says")


def apply(machine: Machine) -> Ending:
    """Set every card to its listed clock and verify the whole machine."""
    agent = Agent(machine)
    ready_to_write(machine)
    clocks = agent.read(machine.cards)
    if silent := [bdf for bdf in machine.cards if bdf not in clocks]:
        raise Ending(Kind.REFUSED, f"no healthy clock reading: {', '.join(silent)}")
    changed: list[str] = []
    asked: list[str] = []
    # Only noted, and obeyed between two writes: an exception here would kill the agent while it writes.
    for number in SIGNALS:
        signal.signal(number, lambda number, _: asked.append(signal.Signals(number).name))
    try:
        for ndiv in sorted(set(machine.clocks().values())):
            group = [bdf for bdf, listed in machine.cards.items() if listed.ndiv == ndiv and clocks[bdf].ndiv != ndiv]
            if group:
                changed += group
                agent.set(ndiv, group)
                stop_on_xid(machine)
            if asked:
                raise Ending(Kind.FAIL, f"stopped by {asked[0]}")
        result = check(machine)
        if result.kind is not Kind.PASS:
            raise result
        return result
    except Exception as fault:
        if isinstance(fault, Ending):
            # Whatever stopped it, it is a plain failure here: the listed clocks are not set.
            ending = fault if fault.kind in (Kind.XID, Kind.UNKNOWN) else Ending(Kind.FAIL, fault.why)
        else:
            log(traceback.format_exc())
            ending = Ending(Kind.FAIL, f"a fault of this program: {type(fault).__name__}: {fault}")
        return put_back(agent, changed, ending)


def ready_to_restore(machine: Machine, bdfs: list[str]) -> None:
    """Less is asked than for raising a clock: a card with errors, a pending page or too much heat must be able to go back."""
    stop_on_xid(machine)
    models = {bdf: int(row["pci.device_id"], 16) for bdf, row in query(["pci.device_id"]).items()}
    missing = [f"{bdf} is not in machine.json" for bdf in bdfs if bdf not in machine.cards]
    missing += [f"{bdf} is not seen by the driver as a {MODEL}" for bdf in bdfs if models.get(bdf) != DEVICE]
    if found := missing + in_use(bdfs):
        raise Ending(Kind.REFUSED, "; ".join(found))


def restore(machine: Machine, bdfs: list[str]) -> Ending:
    """Put these cards, or all, back to stock and verify them."""
    every = bdfs or list(machine.cards)
    ready_to_restore(machine, every)
    for number in SIGNALS:
        signal.signal(number, signal.SIG_IGN)
    to_stock(Agent(machine), every)
    stop_on_xid(machine)
    return Ending(Kind.PASS, f"verified at stock, {megahertz(STOCK)}: {', '.join(every)}")


def history(machine: Machine) -> Ending:
    """Read only: ECC errors by place and the date of each retired page, and the `known` entry for machine.json."""
    seen = read_cards()
    fields = "gpu_bus_id,retired_pages.address,retired_pages.timestamp,retired_pages.cause"
    pages = output(["nvidia-smi", "--query-retired-pages=" + fields, "--format=csv,noheader"])
    for bdf, card in seen.cards.items():
        log(bdf, "| ECC since driver load", words(card.now), "| in its life", words(card.life))
        for line in pages.splitlines():
            address, *page = (cell.strip() for cell in line.split(","))
            if address.lower()[-12:] == bdf:
                log("   retired page", " | ".join(page))
        known = {k: n for k, n in {**card.life, **card.pages}.items() if k in COUNTS and n}
        if known != (machine.cards[bdf].known if bdf in machine.cards else {}):
            log("   machine.json does not hold this history yet")
        if known:
            os.write(1, f'"known": {json.dumps(known)}\n'.encode())
    return Ending(Kind.PASS, "history read")


def finish(command: Callable[[], Ending]) -> int:
    """Run a command and print its verdict as the last line. Returns the exit code."""
    try:
        ending = command()
    except Ending as raised:
        ending = raised
    except Exception as fault:
        log(traceback.format_exc())
        ending = Ending(Kind.INCONCLUSIVE, f"could not be decided: {type(fault).__name__}: {fault}")
    word, code = ending.kind.value
    log(f"VERDICT {word}: {ending.why}")
    return code
