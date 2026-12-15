import pytest

import repair_tools.create_bag_structure as cbs


def run_main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["create_bag_structure", *argv])
    return cbs.main()


def test_creates_skeleton_inside_the_given_bag(tmp_path, monkeypatch):
    bag = tmp_path / "123456"

    assert run_main(monkeypatch, "--bagpath", str(bag)) == 0

    assert (bag / "data" / "PreservationMasters").is_dir()
    assert (bag / "data" / "ServiceCopies").is_dir()
    assert not (bag / "123456").exists()


def test_rerun_is_harmless(tmp_path, monkeypatch):
    bag = tmp_path / "123456"
    run_main(monkeypatch, "--bagpath", str(bag))

    assert run_main(monkeypatch, "--bagpath", str(bag)) == 0


def test_missing_parent_is_usage_error(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, "--bagpath", str(tmp_path / "nope" / "123456"))
    assert exc.value.code == 2
