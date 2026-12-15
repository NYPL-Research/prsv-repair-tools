import logging
from pathlib import Path
from unittest.mock import Mock
import pytest 
import repair_tools.delete_hidden_files as dh_files

@pytest.fixture
def good_package(tmp_path: Path):
    pkg = tmp_path.joinpath("123456")

    pm_folder = pkg.joinpath("data/PreservationMasters")
    pm_folder.mkdir(parents=True)
    sc_folder = pkg.joinpath("data/ServiceCopies")
    sc_folder.mkdir(parents=True)

    pm_filepath = pm_folder.joinpath("mym_123456_v01_pm.flac")
    pmjson_filepath = pm_folder.joinpath("mym_123456_v01_pm.json")

    sc_filepath = sc_folder.joinpath("mym_123456_v01_sc.mp4")
    scjson_filepath = sc_folder.joinpath("mym_123456_v01_sc.json")

    for file in [
        pm_filepath,
        pmjson_filepath,
        sc_filepath,
        scjson_filepath,
        (pkg / "bagit.txt"),
        (pkg / "manifest-md5.txt"),
    ]:
        file.write_bytes(b"some bytes for object")

    f_metadata = pkg.joinpath("tags")
    f_metadata.mkdir()

    metadata_filepath = f_metadata.joinpath("mym_123456_v01_pm.mkv.xml.gz")
    metadata_filepath.touch()
    metadata_filepath.write_bytes(b"some bytes for metadata")

    return pkg

def test_package_has_hidden_file(good_package: Path, caplog):
    hidden_package = good_package
    folder = hidden_package / "data" / "folder"
    folder.mkdir()
    hidden_file = folder / ".DS_Store"
    hidden_file.touch()

    dh_files.get_hidden_files(hidden_package)

    assert not hidden_file.exists()


def test_package_has_hidden_folder(good_package: Path, caplog):
    hidden_package = good_package
    hidden_folder = hidden_package / "data" / "folder" / ".hidden_f" 
    hidden_folder.mkdir(parents=True)

    dh_files.get_hidden_files(hidden_package)

    assert not hidden_folder.exists()


def test_package_has_hidden_file_permission_denied(good_package: Path, caplog, monkeypatch):
    hidden_package = good_package
    folder = hidden_package / "data" / "folder"
    folder.mkdir()
    hidden_file = folder / ".DS_Store"
    hidden_file.touch()

    # Mock Path.unlink to raise PermissionError
    def mock_unlink(self, *args, **kwargs):
        raise PermissionError("Permission denied simulation")
    
    monkeypatch.setattr(Path, "unlink", mock_unlink)

    # Calling get_hidden_files should not crash, it should just log a warning
    with caplog.at_level(logging.WARNING):
        dh_files.get_hidden_files(hidden_package)
        
    assert hidden_file.exists()  # The file couldn't be deleted
    assert any("Could not remove macOS metadata file" in record.message for record in caplog.records)




def test_dry_run_removes_nothing(good_package: Path):
    hidden_file = good_package / "data" / ".DS_Store"
    hidden_file.touch()

    failures = dh_files.get_hidden_files(good_package, dry_run=True)

    assert failures == 0
    assert hidden_file.exists()


def test_macos_system_folder_removed_with_contents(good_package: Path):
    spotlight = good_package / ".Spotlight-V100" / "Store-V2"
    spotlight.mkdir(parents=True)
    (spotlight / "index").write_bytes(b"x")

    assert dh_files.get_hidden_files(good_package) == 0
    assert not (good_package / ".Spotlight-V100").exists()


def test_hidden_folder_with_ordinary_files_is_kept_and_reported(good_package: Path):
    hidden_folder = good_package / "data" / ".keep"
    hidden_folder.mkdir()
    real_file = hidden_folder / "real.txt"
    real_file.write_text("content")

    assert dh_files.get_hidden_files(good_package) == 1
    assert real_file.exists()


def test_main_exits_nonzero_when_something_is_left(good_package: Path, monkeypatch):
    (good_package / "data" / ".keep").mkdir()
    (good_package / "data" / ".keep" / "real.txt").write_text("content")
    monkeypatch.setattr("sys.argv", ["delete_hidden_files", "--directory", str(good_package)])

    assert dh_files.main() == 1
