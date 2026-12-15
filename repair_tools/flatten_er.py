"""Move nested 'ER #' folders up to the top level of a collection.

Every 'ER <number>' folder found below the collection root is moved to
<collection>/<ER name>, given empty 'objects' and 'metadata' folders if
missing, and its old parent is removed if nothing (or only .DS_Store) is
left in it.

Folders are not moved, and are reported as conflicts, when:
  - two or more nested folders share the same ER name,
  - a folder with that name already exists at the collection root, or
  - the ER folder sits inside another ER folder that is being moved.

Exit codes: 0 everything moved (or nothing to do), 1 conflicts or errors,
2 bad arguments.
"""
import argparse
import logging
import sys
from collections import defaultdict
from pathlib import Path

from repair_tools.utils.cli import extant_dir

logger = logging.getLogger(__name__)

REQUIRED_FOLDERS = ["objects", "metadata"]


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--collection",
        "-c",
        type=extant_dir,
        required=True,
        help="Path to collection, ie. M###_XX##",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="only report what would be moved",
    )
    return parser.parse_args()


def get_er(collection: Path) -> tuple[list[Path], list[tuple[Path, str]]]:
    """Returns (ER folders safe to move, [(folder, reason)] for those that are not)."""
    nested = sorted(
        p for p in collection.rglob("ER [0-9]*")
        if p.is_dir() and not p.is_symlink() and p.parent != collection
    )

    by_name = defaultdict(list)
    for er_dir in nested:
        by_name[er_dir.name].append(er_dir)

    movable, conflicts = [], []
    nested_set = set(nested)
    for er_dir in nested:
        if any(parent in nested_set for parent in er_dir.parents):
            conflicts.append((er_dir, "inside another nested ER folder"))
        elif len(by_name[er_dir.name]) > 1:
            others = ", ".join(str(o.parent.relative_to(collection)) for o in by_name[er_dir.name] if o != er_dir)
            conflicts.append((er_dir, f"name also used under: {others}"))
        elif (collection / er_dir.name).exists():
            conflicts.append((er_dir, f"{collection / er_dir.name} already exists"))
        else:
            movable.append(er_dir)
    return movable, conflicts


def remove_if_empty(folder: Path) -> None:
    """Removes folder if it holds nothing, or only .DS_Store files."""
    remaining = list(folder.iterdir())
    if all(item.name == ".DS_Store" and item.is_file() for item in remaining):
        for item in remaining:
            item.unlink()
        folder.rmdir()
        logger.info(f"  Removed empty parent folder: {folder}")


def move_dirs(er_dirs: list, collection: Path, dry_run: bool = False) -> int:
    """Moves each ER folder to the collection root; returns the number of errors."""
    errors = 0
    for er_dir in er_dirs:
        original_parent = er_dir.parent
        target_dir = collection / er_dir.name

        if dry_run:
            logger.info(f"Would move: {er_dir} -> {target_dir}")
            continue

        try:
            if target_dir.exists():
                raise FileExistsError(f"{target_dir} already exists")
            # same filesystem, so this is a rename: the folder is never half-moved
            er_dir.rename(target_dir)
            logger.info(f"Moved: {er_dir} -> {target_dir}")

            for folder_name in REQUIRED_FOLDERS:
                subfolder_path = target_dir / folder_name
                if not subfolder_path.exists():
                    subfolder_path.mkdir(parents=True)
                    logger.info(f"  Created missing required folder [empty]: {subfolder_path.relative_to(collection)}")

            if original_parent != collection and original_parent.exists():
                remove_if_empty(original_parent)
        except OSError as e:
            errors += 1
            logger.error(f"Could not move {er_dir}: {e}")
    return errors


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args()

    er_dirs, conflicts = get_er(args.collection)

    for er_dir, reason in conflicts:
        logger.error(f"Not moving {er_dir}: {reason}")

    if not er_dirs and not conflicts:
        logger.info("No nested 'ER #' directories found to move.")
        return 0

    errors = move_dirs(er_dirs, args.collection, dry_run=args.dry_run)

    if conflicts or errors:
        logger.error(f"{len(conflicts)} conflict(s) and {errors} error(s); those folders were left in place.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
