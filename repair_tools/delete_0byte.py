"""Find 0-byte files in a directory of packages, and delete them with --yes.

Without --yes the files are only listed, so the tool never waits for input
and is safe to run unattended.

Exit codes: 0 done (or nothing found), 1 a file could not be read or
deleted, 2 bad arguments.
"""
import argparse
import logging
import sys
from pathlib import Path

from repair_tools.utils.cli import ExtendUnique, list_of_paths

logger = logging.getLogger(__name__)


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
        help="delete the 0-byte files found (default: only list them)",
    )
    return parser.parse_args()


def find_zero_byte_files(directories) -> tuple[list[Path], int]:
    """Returns the 0-byte files (symlinks are not followed) and how many paths could not be read."""
    zero_byte_files = []
    errors = 0
    for folder in sorted(directories):
        for item in folder.rglob("*"):
            try:
                if item.is_symlink() or not item.is_file():
                    continue
                if item.stat().st_size == 0:
                    zero_byte_files.append(item)
            except OSError as e:
                errors += 1
                logger.error(f"Could not check {item}: {e}")
    return zero_byte_files, errors


def manage_zero_byte_files(directories, delete: bool = False) -> int:
    """Lists (and with delete=True removes) 0-byte files; returns the number of errors."""
    logger.info("Scanning for 0-byte files.")
    zero_byte_files, errors = find_zero_byte_files(directories)

    if not zero_byte_files:
        logger.info("No 0-byte files found.")
        return errors

    logger.info(f"Found {len(zero_byte_files)} file(s) with 0 bytes:")
    for f in zero_byte_files:
        logger.info(f" - {f}")

    if not delete:
        logger.info("Nothing deleted. Re-run with --yes to delete these files.")
        return errors

    count = 0
    for f in zero_byte_files:
        try:
            if f.stat().st_size != 0:
                logger.warning(f"Not deleting {f}: it is no longer empty")
                continue
            f.unlink()
            logger.info(f"Deleted: {f}")
            count += 1
        except OSError as e:
            errors += 1
            logger.error(f"Error deleting {f}: {e}")
    logger.info(f"{count} file(s) deleted.")
    return errors


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args()

    if not args.directories:
        logger.info("No package folders found in the given directory.")
        return 0

    return 1 if manage_zero_byte_files(args.directories, delete=args.yes) else 0


if __name__ == "__main__":
    sys.exit(main())
