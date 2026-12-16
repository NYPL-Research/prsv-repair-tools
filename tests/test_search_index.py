import json
from pathlib import Path

import repair_tools.path_tools.search_index as si


def run_main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["search_index", *argv])
    return si.main()


def test_finds_matches(tmp_path: Path, monkeypatch, capsys):
    index = tmp_path / "vol_index.json"
    index.write_text(json.dumps({"coll": {"123456": {"a.flac": None}}}))

    assert run_main(monkeypatch, "-i", str(index), "-s", "123456", "-b", "/mnt/vol") == 0
    assert "/mnt/vol/coll/123456" in capsys.readouterr().out


def test_unreadable_index_exits_1(tmp_path: Path, monkeypatch):
    assert run_main(monkeypatch, "-i", str(tmp_path / "missing.json"), "-s", "x") == 1
    (tmp_path / "bad.json").write_text("{not json")
    assert run_main(monkeypatch, "-i", str(tmp_path / "bad.json"), "-s", "x") == 1
