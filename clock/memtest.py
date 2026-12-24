"""Memory tests that run on any PyTorch device. work.py runs them on a card, the tests on the CPU.

Sweep         at full speed on the card itself; it covers the whole block every second or so and is the main test
pass_patterns slower, checked by the host's CPU, so that a card cannot confirm its own mistake
"""

from collections.abc import Callable

import numpy as np
import torch

SEED = 1219
ROW = 16  # words in one random read: 64 bytes
GROUP = 16  # chunks in one span, so that no single call touches more than 1 GiB


class Wrong(Exception):
    """Data did not read back as written."""


def signed(value: int) -> int:
    """The low 32 bits as an int32."""
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value >> 31 else value


class Sweep:
    """Write a pattern, read it, read random rows, invert every word, read again.

    Every chunk holds the same base pattern XORed with a key of its own, so a word that lands in the wrong
    chunk is seen as well.
    """

    def __init__(self, block: torch.Tensor, words: int, rows: int) -> None:
        if block.dtype != torch.int32 or block.ndim != 1 or block.numel() % words or words % ROW:
            raise RuntimeError("the block must be whole chunks of int32")
        self.block, self.words, self.rows = block, words, rows
        self.chunks = list(block.split(words))
        self.spans = list(block.split(words * GROUP))
        self.next_span = 0
        self.index = torch.arange(words, dtype=torch.int32, device=block.device)
        self.base = torch.empty_like(self.index)
        self.keys: list[int] = []
        self.key_table = self.index[:0]
        self.random = torch.Generator(device=block.device).manual_seed(SEED)
        self.moved = 0  # bytes

    def choose(self, number: int) -> None:
        """Odd numbers: hashed words. Even numbers: runs of 1, 2, 4 .. 32 words of all zeros and all ones, the
        largest swing on the data lines."""
        if number % 2:
            torch.mul(self.index, signed(0x9E3779B1), out=self.base)
            self.base.bitwise_xor_((self.base >> 15).bitwise_and_(0x1FFFF))
            self.keys = [signed(number * 0x1F123BB5 + chunk * 0x6C078965) for chunk in range(len(self.chunks))]
        else:
            torch.bitwise_right_shift(self.index, (number // 2) % 6, out=self.base)
            self.base.bitwise_and_(1).neg_()
            self.keys = [0] * len(self.chunks)
        self.key_table = torch.tensor(self.keys, dtype=torch.int32, device=self.block.device)

    def write(self) -> None:
        for chunk, key in zip(self.chunks, self.keys, strict=True):
            torch.bitwise_xor(self.base, key, out=chunk)
        self.moved += self.block.nbytes

    def invert(self) -> None:
        for chunk in self.chunks:
            chunk.bitwise_not_()
        self.keys = [~key for key in self.keys]
        self.key_table.bitwise_not_()
        self.moved += 2 * self.block.nbytes

    def differs(self, number: int) -> torch.Tensor:
        return (self.chunks[number] ^ self.keys[number]) != self.base

    def read(self) -> None:
        wrong = torch.stack([self.differs(number).sum() for number in range(len(self.chunks))])
        self.moved += self.block.nbytes
        if int(wrong.sum()):
            worst = int(wrong.argmax())
            again = self.differs(worst)
            word = int(again.to(torch.uint8).argmax())
            raise Wrong(
                f"{int(wrong.sum())} words wrong, most in chunk {worst}: {int(wrong[worst])} at first, {int(again.sum())} on a second "
                f"read, first at word {worst * self.words + word}: got {int(self.chunks[worst][word])}, wrote {int(self.base[word]) ^ self.keys[worst]}"
            )

    def read_random_rows(self, times: int) -> None:
        """Nearly every read must open a new row of the memory, where the timings, counted in clock ticks, are shortest."""
        rows_per_chunk = self.words // ROW
        base = self.base.view(-1, ROW)
        wrong = torch.zeros((), dtype=torch.int64, device=self.block.device)
        for _ in range(times):
            span = self.next_span % len(self.spans)
            self.next_span += 1
            rows = self.spans[span].view(-1, ROW)
            keys = self.key_table[span * GROUP :]
            at = torch.randint(rows.size(0), (self.rows,), generator=self.random, device=self.block.device)
            got = rows.index_select(0, at) ^ keys[at // rows_per_chunk].unsqueeze(1)
            wrong += (got != base.index_select(0, at % rows_per_chunk)).sum()
            self.moved += self.rows * ROW * 4
        if int(wrong):
            raise Wrong(f"{int(wrong)} words wrong in random reads")

    def round(self, number: int, times: int = 64, hold: Callable[[], None] = lambda: None) -> None:
        """`hold` runs between the write and the first read."""
        self.choose(number)
        self.write()
        hold()
        self.read()
        self.read_random_rows(times)
        self.invert()
        self.read()
        self.read_random_rows(times)


def pattern(count: int, phase: int, chunk: int) -> torch.Tensor:
    """On the host. Phase 0: zeros; 1: 0x55555555; 2 and above: random words."""
    if phase in (0, 1):
        return torch.full((count,), (0, 0x55555555)[phase], dtype=torch.int32, device="cpu")
    generator = np.random.Generator(np.random.PCG64([SEED, phase, chunk]))
    return torch.from_numpy(generator.integers(-(1 << 31), 1 << 31, count, dtype=np.int32))


def check_chunk(part: torch.Tensor, phase: int, chunk: int, inverted: bool) -> None:
    expected = pattern(part.numel(), phase, chunk)
    if inverted:
        expected.bitwise_not_()
    actual = part.cpu()
    if not torch.equal(actual, expected):
        word = int((actual != expected).to(torch.uint8).argmax())
        raise Wrong(
            f"pattern {phase}, chunk {chunk}, inverted {inverted}: word {word} is {int(actual[word])}, expected {int(expected[word])}"
        )


def pass_patterns(block: torch.Tensor, words: int, phase: int, between: Callable[[], None] = lambda: None) -> None:
    """Write, read and invert upwards, read and invert downwards, read. `between` runs before each chunk is read."""
    if block.dtype != torch.int32 or block.ndim != 1 or block.numel() % words:
        raise RuntimeError("the block must be whole chunks of int32")
    chunks = list(block.split(words))
    for i, part in enumerate(chunks):
        part.copy_(pattern(words, phase, i))
    for inverted, order in ((False, range(len(chunks))), (True, reversed(range(len(chunks))))):
        for i in order:
            between()
            check_chunk(chunks[i], phase, i, inverted)
            chunks[i].bitwise_not_()
    for i, part in enumerate(chunks):
        between()
        check_chunk(part, phase, i, False)
