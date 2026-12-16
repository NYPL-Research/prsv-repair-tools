"""Find empty folders within package directories, and delete them with --yes.

Folders named PreservationMasters or ServiceCopies (in any spelling) are
never deleted. A folder that only holds empty folders counts as empty.
Without --yes the folders are only listed, so the tool never waits for
input and is safe to run unattended.

Exit codes: 0 done (or nothing found), 1 a folder could not be read or
deleted, 2 bad arguments.
"""
import argparse
import logging
import sys
from pathlib import Path

from repair_tools.utils.cli import ExtendUnique, list_of_paths

logger = logging.getLogger(__name__)

# compared after lowercasing and removing spaces, underscores and hyphens
PROTECTED_NAMES = {"servicecopies", "preservationmasters"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--directory",
        type=list_of_paths,
        dest="directories",
        action=ExtendUnique,
        nargs="+",
        help="path to a directory of packages; every package folder in it is scanned",
        required=True,
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="delete the empty folders found (default: only list them)",
    )
    return parser.parse_args()


def is_protected(folder: Path) -> bool:
    normalized = folder.name.lower().replace(" ", "").replace("_", "").replace("-", "")
    return normalized in PROTECTED_NAMES


def find_empty_folders(directories) -> tuple[list[Path], int]:
    """Empty folders, deepest first, and how many folders could not be read.
    Symlinked folders are never followed or deleted."""
    to_delete: set[Path] = set()
    ordered = []
    errors = 0
    for package_path in sorted(directories):
        folders = [p for p in package_path.rglob("*") if p.is_dir() and not p.is_symlink()]
        for folder in sorted(folders, key=lambda p: len(p.parts), reverse=True):
            if is_protected(folder):
                continue
            try:
                if all(child in to_delete for child in folder.iterdir()):
                    to_delete.add(folder)
                    ordered.append(folder)
            except OSError as e:
                errors += 1
                logger.error(f"Could not read {folder}: {e}")
    return ordered, errors


def manage_empty_folders(directories, delete: bool = False) -> int:
    """Lists (and with delete=True removes) empty folders; returns the number of errors."""
    logger.info("Scanning for empty directories.")
    empty_folders, errors = find_empty_folders(directories)

    if not empty_folders:
        logger.info("No empty folders found.")
        return errors

    logger.info(f"Found {len(empty_folders)} empty folder(s):")
    for f in sorted(empty_folders):
        logger.info(f" - {f}")

    if not delete:
        logger.info("Nothing deleted. Re-run with --yes to delete these folders.")
        return errors

    count = 0
    for f in empty_folders:  # deepest first, so parents are empty by the time we reach them
        try:
            f.rmdir()  # refuses if something was added since the scan
            logger.info(f"Deleted: {f}")
            count += 1
        except OSError as e:
            errors += 1
            logger.error(f"Error deleting {f}: {e}")
    logger.info(f"{count} folder(s) deleted.")
    return errors


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args()

    if not args.directories:
        logger.info("No package folders found in the given directory.")
        return 0

    return 1 if manage_empty_folders(args.directories, delete=args.yes) else 0


if __name__ == "__main__":
    sys.exit(main())
