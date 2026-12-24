"""The memory tests on CPU memory, with faults put in."""

import sys
import unittest

import torch

from pretend import ROOT

sys.path.insert(0, str(ROOT / "clock"))
import bandwidth  # noqa: E402
import memtest  # noqa: E402
from memtest import Sweep, Wrong  # noqa: E402

CHUNKS, WORDS = 40, 1024


def sweep() -> Sweep:
    return Sweep(torch.zeros(CHUNKS * WORDS, dtype=torch.int32), WORDS, rows=4096)


class SweepTest(unittest.TestCase):
    def test_clean(self) -> None:
        s = sweep()
        for number in range(14):
            s.round(number, 2)

    def test_one_bit_anywhere_in_every_pattern(self) -> None:
        for number in range(13):
            for word, bit in ((0, 0), (3000, 17), (CHUNKS * WORDS - 1, 31)):
                with self.subTest(number=number, word=word):
                    s = sweep()
                    flip = lambda: s.block[word : word + 1].bitwise_xor_(memtest.signed(1 << bit))
                    with self.assertRaisesRegex(Wrong, rf"^1 words wrong.* 1 on a second read, first at word {word}:"):
                        s.round(number, 2, hold=flip)

    def test_random_rows_see_what_the_straight_read_missed(self) -> None:
        for word in (2000, 17 * WORDS + 5, CHUNKS * WORDS - 1):  # one in each span of 16 chunks
            s = sweep()
            s.choose(1)
            s.write()
            s.read()
            s.block[word] ^= 4
            with self.assertRaisesRegex(Wrong, "random"):
                s.read_random_rows(12)

    def test_words_that_were_never_written(self) -> None:
        s = sweep()
        s.choose(3)
        s.write()
        s.choose(5)
        with self.assertRaises(Wrong):
            s.read()

    def test_chunks_that_changed_places(self) -> None:
        s = sweep()
        s.choose(1)
        s.write()
        s.chunks[2].copy_(s.chunks[3].clone())
        with self.assertRaisesRegex(Wrong, "chunk 2"):
            s.read()

    def test_every_data_line_switches(self) -> None:
        s = sweep()
        for number in range(13):
            s.choose(number)
            seen = 0
            for value in (s.base[1:] ^ s.base[:-1]).tolist():
                seen |= value & 0xFFFFFFFF
            self.assertEqual(seen, 0xFFFFFFFF, number)


class PatternTest(unittest.TestCase):
    def test_what_is_left_in_the_memory(self) -> None:
        block = torch.empty(12, dtype=torch.int32)
        memtest.pass_patterns(block, 4, 0)
        self.assertEqual(block.tolist(), [0] * 12)
        memtest.pass_patterns(block, 4, 1)
        self.assertEqual(block.tolist(), [0x55555555] * 12)
        memtest.pass_patterns(block, 4, 2)
        self.assertEqual(len(set(block.tolist())), 12)

    def test_one_bit(self) -> None:
        for at in range(9):  # three chunks, each read three times
            with self.subTest(at=at):
                block, calls = torch.empty(12, dtype=torch.int32), []

                def flip() -> None:
                    if len(calls) == at:
                        block.bitwise_xor_(1 << 9)
                    calls.append(1)

                with self.assertRaisesRegex(Wrong, "word 0"):
                    memtest.pass_patterns(block, 4, 2, flip)


class BandwidthTest(unittest.TestCase):
    def test_arithmetic(self) -> None:
        self.assertEqual(bandwidth.gb_per_s(2_000_000_000, [4, 2, 1]), 1000)
        with self.assertRaises(ValueError):
            bandwidth.gb_per_s(10, [0])


if __name__ == "__main__":
    unittest.main()
