"""Rename *_em.mp4 files in data/ServiceCopies to *_sc.mp4 and update the
package's BagIt manifests and tagmanifests to match.

If the *_sc.mp4 name is already taken, the *_em.mp4 file is deleted (and
dropped from the manifests) only when both files have the same checksum;
otherwise both are kept and the clash is reported.

Exit codes: 0 done (or nothing to do), 1 a file could not be renamed or a
clash needs review, 2 bad arguments.
"""
import argparse
import hashlib
import logging
import os
import re
import sys
from pathlib import Path

from repair_tools.utils.cli import extant_dir


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--directory",
        "-d",
        type=extant_dir,
        nargs="+",
        required=True,
        help="Path(s) to parent directory containing package directories or individual packages.",
    )
    parser.add_argument(
        "--dry-run",
        "--dryrun",
        dest="dryrun",
        action="store_true",
        help="only report what would change",
    )
    return parser.parse_args()


def calculate_file_hash(filepath: Path, algorithm: str = "md5") -> str:
    """Compute the cryptographic hash of a file."""
    hasher = hashlib.new(algorithm)
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def write_atomically(path: Path, text: str) -> None:
    """Writes to a temp file next to path, then renames it into place."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def manifest_path_of(line: str) -> str:
    parts = re.split(r"\s+", line.strip(), maxsplit=1)
    return parts[1].lstrip("*") if len(parts) == 2 else ""


def update_manifest_file(manifest_path: Path, rename_map: dict, removed=()):
    """Renames ServiceCopies entries per rename_map and drops entries for removed file names."""
    removed_paths = {f"data/ServiceCopies/{name}" for name in removed}
    removed_paths |= {f"data\\ServiceCopies\\{name}" for name in removed}

    lines = manifest_path.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if manifest_path_of(line) not in removed_paths]
    text = "".join(kept)
    for old_name, new_name in rename_map.items():
        text = text.replace(f"data/ServiceCopies/{old_name}", f"data/ServiceCopies/{new_name}")
        text = text.replace(f"data\\ServiceCopies\\{old_name}", f"data\\ServiceCopies\\{new_name}")
    write_atomically(manifest_path, text)


def update_tagmanifest_file(tagmanifest_path: Path, target_filename: str, new_hash: str):
    lines = tagmanifest_path.read_text(encoding="utf-8").splitlines()
    updated_lines = []

    for line in lines:
        if not line.strip():
            updated_lines.append(line)
            continue

        parts = re.split(r"(\s+)", line.strip(), maxsplit=1)
        if len(parts) >= 3 and parts[2].lstrip("*") == target_filename:
            updated_lines.append(f"{new_hash}{parts[1]}{parts[2]}")
        else:
            updated_lines.append(line)

    write_atomically(tagmanifest_path, "\n".join(updated_lines) + "\n")


def update_manifests(pkg_path: Path, rename_map: dict, removed: list) -> None:
    for manifest in sorted(pkg_path.glob("manifest-*.txt")):
        update_manifest_file(manifest, rename_map, removed)

        algo_match = re.match(r"manifest-(.+)\.txt$", manifest.name)
        algo = algo_match.group(1) if algo_match else "md5"

        tagmanifest = pkg_path / f"tagmanifest-{algo}.txt"
        if tagmanifest.is_file():
            new_manifest_hash = calculate_file_hash(manifest, algorithm=algo)
            update_tagmanifest_file(tagmanifest, manifest.name, new_manifest_hash)
    logging.info(f"[{pkg_path.name}] Updated BagIt manifests successfully.")


def fix_service_copy_names(pkg_path: Path, test_mode: bool = False) -> tuple[dict, int]:
    """
    Renames any *_em.mp4 files in data/ServiceCopies to *_sc.mp4 and updates BagIt manifests.
    Returns ({old_name: new_name} for the files renamed, number of problems).
    """
    sc_dir = pkg_path / "data" / "ServiceCopies"
    if not sc_dir.is_dir():
        return {}, 0

    rename_map = {}
    removed = []
    problems = 0
    for src in sorted(sc_dir.glob("*_em.mp4")):
        if not src.is_file() or src.is_symlink():
            continue

        new_name = re.sub(r"_em\.mp4$", "_sc.mp4", src.name)
        dst = src.with_name(new_name)

        try:
            if dst.exists():
                if calculate_file_hash(src) != calculate_file_hash(dst):
                    logging.error(
                        f"[{pkg_path.name}] {dst.name} already exists with different content; "
                        f"keeping both {src.name} and {dst.name} for review."
                    )
                    problems += 1
                    continue
                if test_mode:
                    logging.info(f"[{pkg_path.name}] [TEST] Would delete {src.name}: identical {dst.name} exists")
                else:
                    src.unlink()
                    logging.info(f"[{pkg_path.name}] Deleted {src.name}: identical {dst.name} exists")
                removed.append(src.name)
                continue

            if test_mode:
                logging.info(f"[{pkg_path.name}] [TEST] Would rename {src.name} -> {dst.name}")
            else:
                src.rename(dst)
                logging.info(f"[{pkg_path.name}] Renamed: {src.name} -> {dst.name}")
            rename_map[src.name] = dst.name
        except OSError as e:
            logging.error(f"[{pkg_path.name}] Failed to handle {src.name}: {e}")
            problems += 1

    if (rename_map or removed) and not test_mode:
        try:
            update_manifests(pkg_path, rename_map, removed)
        except OSError as e:
            logging.error(f"[{pkg_path.name}] Files renamed but manifests NOT updated: {e}")
            problems += 1

    return rename_map, problems


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    problems = 0
    for base in args.directory:
        if (base / "data" / "ServiceCopies").is_dir():
            packages = [base]
        else:
            packages = sorted(p for p in base.iterdir() if p.is_dir() and (p / "data" / "ServiceCopies").is_dir())

        for pkg in packages:
            problems += fix_service_copy_names(pkg, test_mode=args.dryrun)[1]

    if problems:
        logging.error(f"{problems} problem(s) need review")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
