import json
from pathlib import Path

import repair_tools.path_tools.directory_indexer as di


def test_index_lists_tree_and_does_not_follow_symlink_loops(tmp_path: Path, monkeypatch):
    root = tmp_path / "vol"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "b" / "f.txt").write_text("x")
    (root / "a" / "loop").symlink_to(root, target_is_directory=True)
    monkeypatch.setattr("sys.argv", ["directory_indexer", "--path", str(root)])

    assert di.main() == 0

    index = json.loads((root / "vol_index.json").read_text())
    assert index == {"a": {"b": {"f.txt": None}, "loop": None}}
    assert not list(root.glob(".*.tmp"))


def test_write_failure_exits_1(tmp_path: Path, monkeypatch):
    def failing_dump(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(di.json, "dump", failing_dump)

    assert di.create_directory_index_json(tmp_path) == 1
    assert not list(tmp_path.glob("*index.json*"))
    assert not list(tmp_path.glob(".*.tmp"))
