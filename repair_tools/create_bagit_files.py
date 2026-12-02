# runs seperately on 25VM
import argparse
import fnmatch
import hashlib
import math
import os
import shutil
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

DEFAULT_CHUNK_MIB = 8
DEFAULT_WORKERS = 16

_thread_local = threading.local()


class ProgressTracker:
    """Thread-safe, standard-library terminal progress bar with MB/s and ETA."""

    def __init__(
        self,
        total_bytes: int,
        total_files: int,
        prefix: str = "",
        enabled: bool = True,
    ) -> None:
        self.total_bytes = total_bytes
        self.total_files = total_files
        self.prefix = f"{prefix} " if prefix else ""
        self.enabled = enabled and sys.stderr.isatty()
        self.done_bytes = 0
        self.done_files = 0
        self.start_time = time.perf_counter()
        self._last_render = 0.0
        self._lock = threading.Lock()

    def add_bytes(self, num_bytes: int) -> None:
        if not self.enabled:
            return
        with self._lock:
            self.done_bytes += num_bytes
            now = time.perf_counter()
            if now - self._last_render >= 0.065:
                self._render(now)

    def complete_file(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self.done_files += 1
            now = time.perf_counter()
            if now - self._last_render >= 0.065 or self.done_files == self.total_files:
                self._render(now)

    def finish(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._render(time.perf_counter(), final=True)
            sys.stderr.write("\n")
            sys.stderr.flush()

    @staticmethod
    def _fmt_duration(seconds: float) -> str:
        if not math.isfinite(seconds) or seconds < 0:
            return "--:--"
        secs = int(seconds)
        mins, s = divmod(secs, 60)
        hrs, m = divmod(mins, 60)
        return f"{hrs:d}:{m:02d}:{s:02d}" if hrs else f"{m:02d}:{s:02d}"

    def _render(self, now: float, final: bool = False) -> None:
        self._last_render = now
        elapsed = max(now - self.start_time, 1e-6)
        mb_per_sec = (self.done_bytes / (1024 * 1024)) / elapsed

        if self.total_bytes > 0:
            ratio = min(self.done_bytes / self.total_bytes, 1.0)
            remaining_bytes = max(self.total_bytes - self.done_bytes, 0)
            speed_bps = self.done_bytes / elapsed
            eta_str = (
                self._fmt_duration(remaining_bytes / speed_bps)
                if speed_bps > 0
                else "--:--"
            )
        else:
            ratio = 1.0 if final else 0.0
            eta_str = "00:00"

        if final:
            ratio = 1.0
            eta_str = "00:00"

        bar_width = 20
        filled = int(bar_width * ratio)
        bar = "#" * filled + "-" * (bar_width - filled)
        pct = ratio * 100.0

        status = (
            f"\r{self.prefix}[{bar}] {pct:5.1f}% | "
            f"{self.done_files}/{self.total_files} files | "
            f"{format_bag_size(self.done_bytes)}/{format_bag_size(self.total_bytes)} | "
            f"{mb_per_sec:6.1f} MiB/s | ETA {eta_str}"
        )

        term_cols = shutil.get_terminal_size((100, 20)).columns
        max_len = max(term_cols - 1, 1)
        sys.stderr.write(status[:max_len].ljust(min(len(status), max_len)))
        sys.stderr.flush()


def get_worker_buffer(chunk_bytes: int) -> tuple[bytearray, memoryview]:
    """Reuse one pre-allocated buffer per worker thread to prevent GC churn."""
    buf = getattr(_thread_local, "buf", None)
    if buf is None or len(buf) != chunk_bytes:
        buf = bytearray(chunk_bytes)
        _thread_local.buf = buf
        _thread_local.view = memoryview(buf)
    return _thread_local.buf, _thread_local.view


def compute_md5_fast(
    file_path: str,
    chunk_bytes: int,
    progress: ProgressTracker | None = None,
) -> str:
    """Zero-copy chunked MD5 computation with live byte-level progress updates."""
    hasher = hashlib.md5()
    buf, view = get_worker_buffer(chunk_bytes)

    with open(file_path, "rb", buffering=0) as f:
        while n := f.readinto(buf):
            hasher.update(view[:n])
            if progress is not None:
                progress.add_bytes(n)

    if progress is not None:
        progress.complete_file()

    return hasher.hexdigest()


def scan_payload_tree(root_dir: str, bag_root: str) -> list[tuple[str, str, int]]:
    """
    Walk directory via os.scandir() to collect file paths and byte sizes from
    SMB directory listings without redundant stat() calls.
    """
    results: list[tuple[str, str, int]] = []
    stack = [root_dir]
    prefix_len = len(bag_root.rstrip("/\\")) + 1

    while stack:
        current = stack.pop()
        with os.scandir(current) as it:
            for entry in it:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    size = entry.stat(follow_symlinks=False).st_size
                    rel = entry.path[prefix_len:].replace("\\", "/")
                    rel_escaped = (
                        rel.replace("%", "%25")
                        .replace("\r", "%0D")
                        .replace("\n", "%0A")
                    )
                    results.append((entry.path, rel_escaped, size))

    results.sort(key=lambda item: item[1])
    return results


def format_bag_size(num_bytes: int) -> str:
    if num_bytes == 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    idx = min(int(math.log(num_bytes, 1024)), len(units) - 1)
    value = num_bytes / (1024 ** idx)
    return f"{value:.2f} {units[idx]}" if idx > 0 else f"{num_bytes} B"


def expand_cli_roots(raw_paths: list[str]) -> list[Path]:
    """
    Expand CLI directory arguments and wildcards (both quoted and shell-expanded)
    into initial search root directories using single-pass os.scandir() calls.
    """
    roots: list[Path] = []
    seen: set[str] = set()

    def _add_root(p: Path) -> None:
        abs_p = p.resolve()
        key = os.path.normcase(str(abs_p))
        if key not in seen:
            seen.add(key)
            roots.append(abs_p)

    for raw in raw_paths:
        cleaned = raw.rstrip("/\\") if raw not in ("/", "\\") else raw

        if any(ch in cleaned for ch in ("*", "?", "[")):
            p = Path(cleaned)
            parent = p.parent if str(p.parent) != "" else Path(".")
            pattern = p.name

            if any(ch in str(parent) for ch in ("*", "?", "[")):
                for match in sorted(Path().glob(cleaned)):
                    if match.is_dir() and not match.name.startswith("."):
                        _add_root(match)
                continue

            if not parent.is_dir():
                raise FileNotFoundError(f"Parent directory not found: {parent}")

            matched_dirs: list[Path] = []
            with os.scandir(parent) as it:
                for entry in it:
                    if entry.name.startswith("."):
                        continue
                    if entry.is_dir(follow_symlinks=False) and fnmatch.fnmatch(
                        entry.name, pattern
                    ):
                        matched_dirs.append(Path(entry.path))

            for d in sorted(matched_dirs, key=lambda x: x.name):
                _add_root(d)
        else:
            candidate = Path(cleaned)
            if candidate.is_dir():
                if len(raw_paths) > 1 and candidate.name.startswith("."):
                    continue
                _add_root(candidate)
            elif len(raw_paths) > 1 and candidate.exists():
                # Ignore loose files when shell expands '1_repairs/need_checksums/*'
                continue
            else:
                raise FileNotFoundError(f"Directory not found: {candidate}")

    return roots


def discover_bags_under(search_roots: list[Path], show_status: bool = True) -> list[Path]:
    """
    Breadth-first SMB-friendly discovery: inspect each directory with os.scandir().
    If a directory contains a child 'data/' folder, record it as a BagIt root and
    PRUNE traversal so we never crawl inside payload folders. Otherwise, queue its
    subdirectories to find nested bags (e.g., MDR0001517_.../123456).
    """
    discovered: list[Path] = []
    seen_bags: set[str] = set()
    visited_dirs: set[str] = set()

    queue: deque[Path] = deque(search_roots)

    while queue:
        current = queue.popleft()
        norm_curr = os.path.normcase(str(current))
        if norm_curr in visited_dirs:
            continue
        visited_dirs.add(norm_curr)

        if show_status and sys.stderr.isatty():
            term_cols = shutil.get_terminal_size((100, 20)).columns
            msg = f"\rDiscovering bags... ({len(discovered)} found) checking {current.name}"
            max_len = max(term_cols - 1, 1)
            sys.stderr.write(msg[:max_len].ljust(min(len(msg), max_len)))
            sys.stderr.flush()

        subdirs: list[Path] = []
        has_data_dir = False

        try:
            with os.scandir(current) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    # Case-sensitive check for standard BagIt 'data' directory
                    if entry.name == "data":
                        has_data_dir = True
                        break  # Prune immediately: current is a bag root!
                    if not entry.name.startswith("."):
                        subdirs.append(Path(entry.path))
        except OSError as exc:
            print(f"\nWarning: Cannot scan {current}: {exc}", file=sys.stderr)
            continue

        if has_data_dir:
            if norm_curr not in seen_bags:
                seen_bags.add(norm_curr)
                discovered.append(current)
        else:
            # Not a bag itself; search its child directories in sorted order
            for child in sorted(subdirs, key=lambda p: p.name):
                queue.append(child)

    if show_status and sys.stderr.isatty():
        term_cols = shutil.get_terminal_size((100, 20)).columns
        sys.stderr.write("\r" + (" " * max(term_cols - 1, 1)) + "\r")
        sys.stderr.flush()

    return discovered


def resolve_target_bags(raw_paths: list[str], show_status: bool = True) -> list[Path]:
    """Expand CLI paths/wildcards and discover all nested BagIt directories."""
    search_roots = expand_cli_roots(raw_paths)
    return discover_bags_under(search_roots, show_status=show_status)


def complete_bag_smb(
    bag_dir: Path,
    workers: int = DEFAULT_WORKERS,
    chunk_mib: int = DEFAULT_CHUNK_MIB,
    custom_metadata: dict[str, str] | None = None,
    show_progress: bool = True,
    progress_prefix: str = "",
) -> None:
    if not bag_dir.is_dir():
        raise FileNotFoundError(f"Directory not found: {bag_dir}")

    data_dir = bag_dir / "data"
    if not data_dir.is_dir():
        raise FileNotFoundError(f"Missing required 'data/' directory inside: {bag_dir}")

    chunk_bytes = chunk_mib * 1024 * 1024
    bag_root_str = str(bag_dir)

    # 1. Ensure bagit.txt exists
    bagit_txt = bag_dir / "bagit.txt"
    if not bagit_txt.exists():
        bagit_txt.write_text(
            "BagIt-Version: 1.0\nTag-File-Character-Encoding: UTF-8\n",
            encoding="utf-8",
            newline="\n",
        )

    # 2. Fast metadata scan via os.scandir
    if show_progress and sys.stderr.isatty():
        lead = f"{progress_prefix} " if progress_prefix else ""
        sys.stderr.write(f"\r{lead}Scanning {bag_dir.name}/data...")
        sys.stderr.flush()

    payload_records = scan_payload_tree(str(data_dir), bag_root_str)
    total_bytes = sum(size for _, _, size in payload_records)
    file_count = len(payload_records)

    # 3. Concurrent network reads + GIL-free MD5 hashing with live progress
    tracker = ProgressTracker(
        total_bytes,
        file_count,
        prefix=progress_prefix,
        enabled=show_progress,
    )

    def _hash_record(record: tuple[str, str, int]) -> tuple[str, str]:
        abs_path, rel_path, _ = record
        return compute_md5_fast(abs_path, chunk_bytes, progress=tracker), rel_path

    with ThreadPoolExecutor(max_workers=workers) as pool:
        manifest_entries = list(pool.map(_hash_record, payload_records))

    tracker.finish()

    manifest_text = "".join(
        f"{digest}  {rel_path}\n" for digest, rel_path in manifest_entries
    )
    (bag_dir / "manifest-md5.txt").write_text(
        manifest_text, encoding="utf-8", newline="\n"
    )

    # 4. Write bag-info.txt in a single write
    info_fields: dict[str, str] = {
        "Bag-Software-Agent": "custom-bagit-smb.py",
        "Bagging-Date": date.today().isoformat(),
        "Payload-Oxum": f"{total_bytes}.{file_count}",
        "Bag-Size": format_bag_size(total_bytes),
    }
    if custom_metadata:
        info_fields.update(custom_metadata)

    bag_info_text = "".join(f"{k}: {v}\n" for k, v in info_fields.items())
    (bag_dir / "bag-info.txt").write_text(
        bag_info_text, encoding="utf-8", newline="\n"
    )

    # 5. Scan and hash tag files (outside data/, excluding tagmanifest-*.txt)
    tag_records: list[tuple[str, str]] = []
    prefix_len = len(bag_root_str.rstrip("/\\")) + 1
    stack = [bag_root_str]

    while stack:
        current = stack.pop()
        with os.scandir(current) as it:
            for entry in it:
                if entry.is_dir(follow_symlinks=False):
                    if os.path.normcase(entry.path) == os.path.normcase(str(data_dir)):
                        continue
                    stack.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    if entry.name.startswith("tagmanifest-"):
                        continue
                    rel = (
                        entry.path[prefix_len:]
                        .replace("\\", "/")
                        .replace("%", "%25")
                        .replace("\r", "%0D")
                        .replace("\n", "%0A")
                    )
                    tag_records.append((entry.path, rel))

    tag_records.sort(key=lambda item: item[1])

    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(tag_records)))) as pool:
        tag_digests = list(
            pool.map(lambda r: (compute_md5_fast(r[0], chunk_bytes), r[1]), tag_records)
        )

    tagmanifest_text = "".join(
        f"{digest}  {rel_path}\n" for digest, rel_path in tag_digests
    )
    (bag_dir / "tagmanifest-md5.txt").write_text(
        tagmanifest_text, encoding="utf-8", newline="\n"
    )


def parse_key_value(items: list[str]) -> dict[str, str]:
    """Convert KEY=VALUE CLI strings into a dictionary."""
    metadata = {}
    for item in items:
        if "=" not in item:
            raise argparse.ArgumentTypeError(f"Expected KEY=VALUE, got '{item}'")
        k, v = item.split("=", 1)
        metadata[k.strip()] = v.strip()
    return metadata


def build_parser() -> argparse.ArgumentParser:
    """Create and return the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Fast multi-threaded BagIt manifest generator for SMB mounts. "
            "Automatically discovers nested bags (directories containing 'data/') "
            "under any supplied paths or wildcards."
        )
    )
    parser.add_argument(
        "bag_paths",
        nargs="+",
        help="Paths or wildcards to search for bags (e.g. '1_repairs/need_checksums/*')",
    )
    parser.add_argument(
        "-w",
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Concurrent reader threads (default: {DEFAULT_WORKERS})",
    )
    parser.add_argument(
        "-c",
        "--chunk-mib",
        type=int,
        default=DEFAULT_CHUNK_MIB,
        help=f"Read buffer size in MiB per worker (default: {DEFAULT_CHUNK_MIB})",
    )
    parser.add_argument(
        "-m",
        "--meta",
        nargs="*",
        default=[],
        help="Optional bag-info KEY=VALUE pairs",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Disable live progress bar output",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        extra_meta = parse_key_value(args.meta)
        targets = resolve_target_bags(args.bag_paths, show_status=not args.quiet)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    if not targets:
        print("No BagIt directories (containing 'data/') found under the given path(s).", file=sys.stderr)
        sys.exit(1)

    total_bags = len(targets)
    failures: list[tuple[Path, str]] = []

    for idx, bag_dir in enumerate(targets, start=1):
        label = f"{bag_dir.parent.name}/{bag_dir.name}"
        prefix = f"[{idx}/{total_bags}] {label}" if total_bags > 1 else label
        try:
            complete_bag_smb(
                bag_dir,
                workers=args.workers,
                chunk_mib=args.chunk_mib,
                custom_metadata=extra_meta,
                show_progress=not args.quiet,
                progress_prefix=prefix,
            )
            print(f"Completed ({idx}/{total_bags}): {bag_dir}")
        except Exception as exc:
            failures.append((bag_dir, str(exc)))
            print(f"\nFailed {bag_dir}: {exc}", file=sys.stderr)

    if failures:
        print(
            f"\nFinished with {len(failures)} error(s) out of {total_bags} bag(s):",
            file=sys.stderr,
        )
        for failed_dir, reason in failures:
            print(f"  - {failed_dir}: {reason}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()