"""Delete hidden files and folders (names starting with '.') inside packages.

Hidden folders are removed only once they are empty, except for macOS
system folders (.Spotlight-V100, .Trashes, ...), which are removed with
their contents. A hidden folder that still holds ordinary files is left in
place and reported.

Exit codes: 0 everything removed (or nothing to do), 1 something could not
be removed, 2 bad arguments.
"""
import argparse
import logging
import shutil
import sys
from pathlib import Path

from repair_tools.utils.cli import ExtendUnique, extant_dir

logger = logging.getLogger(__name__)

# macOS system folders that are safe to remove with everything in them
MACOS_SYSTEM_DIRS = {
    ".Spotlight-V100",
    ".Trashes",
    ".fseventsd",
    ".TemporaryItems",
    ".DocumentRevisions-V100",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--directory",
        type=extant_dir,
        dest="directory",
        action=ExtendUnique,
        nargs="+",
        required=True,
        help="path to a package, or a directory of packages (searched recursively)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="only list what would be removed",
    )
    return parser.parse_args()


def find_hidden(directory: Path) -> list[Path]:
    """Hidden entries, deepest first, skipping anything inside a macOS system folder."""
    found = []
    for path in directory.rglob(".*"):
        if any(part in MACOS_SYSTEM_DIRS for part in path.relative_to(directory).parts[:-1]):
            continue  # removed along with its system folder
        found.append(path)
    return sorted(found, key=lambda p: len(p.parts), reverse=True)


def remove_hidden(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        path.unlink()
    elif path.name in MACOS_SYSTEM_DIRS:
        shutil.rmtree(path)
    else:
        path.rmdir()  # fails if it still holds ordinary files


def get_hidden_files(directory: Path, dry_run: bool = False) -> int:
    """Removes hidden files/folders under directory; returns how many could not be removed."""
    failures = 0
    for hidden in find_hidden(directory):
        if dry_run:
            logger.info(f"Would remove: {hidden}")
            continue
        try:
            remove_hidden(hidden)
            logger.info(f"Removed: {hidden}")
        except OSError as e:
            failures += 1
            if hidden.is_dir() and not hidden.is_symlink():
                logger.warning(f"Could not remove hidden folder {hidden} (does it still hold files?): {e}")
            else:
                logger.warning(f"Could not remove macOS metadata file {hidden}: {e}")
    return failures


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s - %(message)s")
    args = parse_args()

    failures = 0
    for package_path in sorted(args.directory):
        failures += get_hidden_files(package_path, dry_run=args.dry_run)

    if failures:
        logger.error(f"{failures} hidden item(s) could not be removed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
