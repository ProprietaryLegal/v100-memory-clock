"""Small CPU acceptance cases. No device calls. Run with CUDA visibility empty."""

import tempfile
import unittest
from pathlib import Path

import torch

import probe


class ProbeTest(unittest.TestCase):
    def test_moving_inversions(self) -> None:
        block = torch.empty(12, dtype=torch.int32)
        probe.pass_memory(block, 4, 0)
        self.assertEqual(block.tolist(), [0] * 12)
        probe.pass_memory(block, 4, 1)
        self.assertEqual(block.tolist(), [1431655765] * 12)
        probe.pass_memory(block, 4, 2)
        self.assertEqual(len(set(block.tolist())), 12)
        block[7] ^= 1
        with self.assertRaisesRegex(ValueError, "mismatch"):
            probe.check_chunk(block[4:8], 2, 1, False)

    def test_raw_product(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stock.fp16"
            a = torch.tensor([[1, 2, 3], [4, 5, 6]], dtype=torch.float16)
            b = torch.tensor([[1, -2], [0, 1], [2, 0]], dtype=torch.float16)
            probe.product(a, b, path, True, 2)
            self.assertEqual(path.read_bytes(), bytes.fromhex("00470000004c00c2"))
            probe.product(a, b, path, False, 2)
            with self.assertRaises(FileExistsError):
                probe.product(a, b, path, True, 1)
            path.write_bytes(bytes.fromhex("00470080004c00c2"))
            with self.assertRaisesRegex(ValueError, "mismatch"):
                probe.product(a, b, path, False, 1)

    def test_effective_bandwidth(self) -> None:
        self.assertEqual(probe.gb_per_s(2_000_000_000, [4, 2, 1]), 1000)
        self.assertEqual(probe.gb_per_s(4_000_000_000, [4, 2, 1]), 2000)
        with self.assertRaises(ValueError):
            probe.gb_per_s(10, [0])

    def test_visibility(self) -> None:
        with self.assertRaises(RuntimeError):
            probe.check_visibility()


if __name__ == "__main__":
    unittest.main()
