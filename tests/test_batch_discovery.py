import tempfile
import unittest
from pathlib import Path

from prosperity4bt.batch.discovery import discover_algos


def _write(path: Path, text: str = "x = 1\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class DiscoveryTests(unittest.TestCase):
    def test_directory_expands_sorted_py_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            _write(d / "b.py")
            _write(d / "a.py")
            _write(d / "skip.txt", "not python")

            specs = discover_algos([d])
            names = [s.name for s in specs]

        self.assertEqual(names, ["a", "b"])

    def test_rejects_duplicate_names_across_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d1 = Path(td) / "d1"
            d2 = Path(td) / "d2"
            _write(d1 / "v1.py")
            _write(d2 / "v1.py")
            with self.assertRaises(ValueError) as ctx:
                discover_algos([d1, d2])

        self.assertIn("duplicate algo name 'v1'", str(ctx.exception))

    def test_rejects_non_py_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = _write(Path(td) / "readme.txt", "hi")
            with self.assertRaises(ValueError):
                discover_algos([bad])

    def test_rejects_empty_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                discover_algos([Path(td)])

    def test_mixed_file_and_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            d = base / "algos"
            _write(d / "alpha.py")
            loose = _write(base / "beta.py")
            specs = discover_algos([d, loose])
            self.assertEqual(sorted(s.name for s in specs), ["alpha", "beta"])


if __name__ == "__main__":
    unittest.main()
