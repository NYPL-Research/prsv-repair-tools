"""Fix "double bags": packages whose payload sits in data/data/ instead of data/.

For each package:
  1. move everything in data/data/ up into data/ and remove the empty data/data/,
  2. rewrite manifest-md5.txt paths from data/data/... to data/...,
  3. delete tagmanifest-md5.txt, which no longer matches the edited manifest.

Steps 2 and 3 only run when step 1 moved everything; a package with a name
clash between data/ and data/data/ is reported and left alone.

Exit codes: 0 all packages fixed (or nothing to fix), 1 a package could not
be fixed, 2 bad arguments.
"""
import argparse
import logging
import os
import sys
from pathlib import Path

import repair_tools.utils.cli as cli

logger = logging.getLogger(__name__)


def parse_args():
    parser = cli.Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_package()
    parser.add_packagedirectory()
    parser.add_argument("--dry-run", action="store_true", help="only report what would change")
    args = parser.parse_args()
    if not args.packages:
        parser.error("give --package or --directory")
    return args


def find_double_data(directory: Path) -> list[Path]:
    """Every data/data folder at or below directory (exact names, not 'metadata' etc.)."""
    candidates = [directory, *directory.rglob("data")]
    return sorted(
        p / "data" for p in candidates
        if p.name == "data" and (p / "data").is_dir() and not (p / "data").is_symlink()
    )


def edit_manifest(directory: Path, dry_run: bool = False) -> None:
    """Rewrites data/data/ to data/ in every manifest-md5.txt below directory."""
    for manifest in directory.rglob("manifest-md5.txt"):
        lines = manifest.read_text(encoding="utf-8").splitlines(keepends=True)
        fixed = [line.replace("  data/data/", "  data/", 1) for line in lines]
        if fixed == lines:
            continue
        if dry_run:
            logger.info(f"Would rewrite data/data/ paths in {manifest}")
            continue
        tmp = manifest.with_name(f".{manifest.name}.tmp")
        tmp.write_text("".join(fixed), encoding="utf-8")
        os.replace(tmp, manifest)  # never leaves a half-written manifest
        logger.info(f"Rewrote data/data/ paths in {manifest}")


def rm_tagmanifest(directory: Path, dry_run: bool = False) -> None:
    for tag_manifest in directory.rglob("tagmanifest-md5.txt"):
        if dry_run:
            logger.info(f"Would delete {tag_manifest}")
            continue
        tag_manifest.unlink()
        logger.info(f"Deleted {tag_manifest}")


def correct_dbl_bag(directory: Path, dry_run: bool = False) -> bool:
    """Moves data/data/* up into data/; returns False if anything was left behind."""
    ok = True
    for inner in find_double_data(directory):
        outer = inner.parent
        children = sorted(inner.iterdir())
        clashes = [c.name for c in children if (outer / c.name).exists()]
        if clashes:
            logger.error(f"Not fixing {inner}: {', '.join(clashes)} already exist in {outer}")
            ok = False
            continue
        for child in children:
            if dry_run:
                logger.info(f"Would move {child} -> {outer / child.name}")
            else:
                child.rename(outer / child.name)
        if not dry_run:
            inner.rmdir()
            logger.info(f"Moved {len(children)} item(s) from {inner} up into {outer}")
    return ok


def fix_package(package: Path, dry_run: bool = False) -> bool:
    if not find_double_data(package):
        logger.info(f"No data/data/ in {package}; nothing to fix")
        return True
    try:
        if not correct_dbl_bag(package, dry_run=dry_run):
            return False
        edit_manifest(package, dry_run=dry_run)
        rm_tagmanifest(package, dry_run=dry_run)
        return True
    except OSError as e:
        logger.error(f"Could not fix {package}: {e}")
        return False


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s - %(message)s")
    args = parse_args()

    failed = [p for p in sorted(args.packages) if not fix_package(p, dry_run=args.dry_run)]
    if failed:
        logger.error(f"{len(failed)} package(s) not fixed: {', '.join(p.name for p in failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
