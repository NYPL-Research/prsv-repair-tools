"""Report bags larger than a size limit.

Bags are the folders two levels below each --directory (<dir>/<group>/<bag>).

Exit codes: 0 no bag over the limit, 1 one or more bags over the limit,
2 bad arguments, 3 some folders could not be read, so sizes may be too low.
"""
import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from repair_tools.utils.cli import extant_dir
from repair_tools.utils.format_utils import print_standard_summary

EXIT_OVER_LIMIT = 1
EXIT_INCOMPLETE = 3

def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument(
        "--directory",
        "-d",
        type=extant_dir,
        nargs='+',
        required=True,
        help="One or more base directories to scan"
    )
    parser.add_argument(
        "--limit", 
        type=float, 
        required=True,
        help="The size threshold in Gigabytes (GB)"
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=os.cpu_count(),
        help="Number of threads to use (default: CPU count)"
    )
    return parser.parse_args()

def warn(message: str) -> None:
    print(message, file=sys.stderr)


def get_bag_size(path: Path) -> tuple[int, int]:
    """Total size of regular files under path (symlinks not followed), and how many entries could not be read."""
    total = 0
    errors = 0
    stack = [path]
    
    while stack:
        current_dir = stack.pop()
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    try:
                        # recursion issues to solve later
                        if entry.is_symlink():
                            continue
                            
                        if entry.is_file():
                            total += entry.stat().st_size
                        elif entry.is_dir():
                            stack.append(entry.path)
                    except FileNotFoundError:
                        continue  # removed while scanning
                    except OSError as e:
                        errors += 1
                        warn(f"Could not read {entry.path}: {e}")
        except FileNotFoundError:
            continue
        except OSError as e:
            errors += 1
            warn(f"Could not read {current_dir}: {e}")

    return total, errors

def check_structure(base_path: Path, size_limit_gb: float, max_workers: int) -> tuple[dict, int]:
    """Returns ({bag path: size in GB} for bags over the limit, number of read errors)."""
    print(f"Scanning bags in '{base_path}'...")
    errors = 0

    bags_to_scan = []
    
    try:
        for group_dir in base_path.iterdir():
            if group_dir.is_dir() and not group_dir.is_symlink():
                try:
                    for bag_dir in group_dir.iterdir():
                        if bag_dir.is_dir() and not bag_dir.is_symlink():
                            bags_to_scan.append(bag_dir)
                except OSError as e:
                    errors += 1
                    warn(f"Could not read {group_dir}: {e}")
    except OSError as e:
        warn(f"Could not read {base_path}: {e}")
        return {}, errors + 1

    bad_dirs = {}
    
    print(f"Found {len(bags_to_scan)} targets. Calculating sizes...")

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_path = {
            executor.submit(get_bag_size, p): p 
            for p in bags_to_scan
        }

        for future in as_completed(future_to_path):
            bag_path = future_to_path[future]
            try:
                size_bytes, bag_errors = future.result()
                errors += bag_errors
                size_gb = size_bytes / (1024**3)

                if size_gb > size_limit_gb:
                    bad_dirs[str(bag_path)] = size_gb
                    
            except Exception as exc:
                errors += 1
                warn(f"Error scanning {bag_path}: {exc}")

    return bad_dirs, errors

def main() -> int:
    args = parse_args()
    if args.limit <= 0 or args.workers < 1:
        print("--limit must be above 0 and --workers at least 1", file=sys.stderr)
        return 2
    bad_dirs = {}
    errors = 0

    for dir_path in args.directory:
        result_dict, dir_errors = check_structure(dir_path, args.limit, args.workers)
        bad_dirs.update(result_dict)
        errors += dir_errors

    if bad_dirs:
        stats = {dirname: f"{total_gb:.2f} GB" for dirname, total_gb in sorted(bad_dirs.items())}
        print_standard_summary("Base dirs containing large bags", stats)
    else:
        print_standard_summary("Limit Check", {"Status": "No bags exceeded the limit."})

    if errors:
        warn(f"{errors} folder(s) or file(s) could not be read; reported sizes may be too low.")
        return EXIT_INCOMPLETE
    return EXIT_OVER_LIMIT if bad_dirs else 0

if __name__ == "__main__":
    sys.exit(main())