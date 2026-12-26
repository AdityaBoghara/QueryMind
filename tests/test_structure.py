from pathlib import Path


def test_required_runtime_directories_exist():
    root = Path(__file__).resolve().parents[1]
    assert (root / "src" / "querymind").is_dir()
    assert (root / "data" / "databases").is_dir()
    assert (root / "data" / "books").is_dir()
