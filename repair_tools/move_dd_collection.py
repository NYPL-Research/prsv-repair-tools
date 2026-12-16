"""Move data disc bags into <movedir>/<collection ID>/ for digarch processing.

The collection ID is read from the first JSON file (by name) in each bag's
data/PreservationMasters. Bags are copied with rsync, which removes each
source file once it is safely copied; the emptied source folders are then
removed. A bag that already exists at the destination is not touched.

Exit codes: 0 every bag moved or skipped for a known reason, 1 a bag could
not be moved, 2 bad arguments.
"""
import argparse
import json
import os
import sys
import re
import subprocess
import glob
from pathlib import Path

from repair_tools.utils.cli import extant_dir

# FOR MOVING DATA DISC FILES TO CENTRAL LOCATION FOR DIGARCH PROCESSING

def find_collection_id(data):
    """
    Recursively search the JSON data for a collection ID key.
    Normalizes keys to match variations like 'cmsCollectionID', 'Collection ID', 'collection_id', etc.
    """
    target_keys = {'cmscollectionid', 'collectionid'}
    
    if isinstance(data, dict):
        for key, value in data.items():
            normalized_key = str(key).lower().replace(" ", "").replace("_", "").replace("-", "")
            
            if normalized_key in target_keys:
                return str(value).strip()
            
            result = find_collection_id(value)
            if result:
                return result
                
    elif isinstance(data, list):
        for item in data:
            result = find_collection_id(item)
            if result:
                return result
                
    return None

def err(message):
    print(message, file=sys.stderr)


def remove_empty_tree(path: Path) -> list:
    """Removes path's folders bottom-up if they are empty; returns any files still left."""
    leftovers = []
    for root, dirs, files in os.walk(path, topdown=False):
        leftovers.extend(Path(root) / f for f in files)
        if not files:
            try:
                os.rmdir(root)
            except OSError:
                pass  # not empty: a leftover below it is already reported
    return leftovers


def move_bag(bag_path: Path, dest_dir: Path) -> bool:
    final_bag_dest = dest_dir / bag_path.name
    if final_bag_dest.exists():
        err(f"Not moving '{bag_path.name}': '{final_bag_dest}' already exists.")
        return False

    dest_dir.mkdir(parents=True, exist_ok=True)
    print(f"Moving '{bag_path.name}' -> '{dest_dir}' using rsync")
    rsync_cmd = ["rsync", "-a", "--remove-source-files", str(bag_path), str(dest_dir)]
    try:
        result = subprocess.run(rsync_cmd, capture_output=True, text=True)
    except OSError as e:
        err(f"Could not run rsync for '{bag_path.name}': {e}")
        return False
    if result.returncode != 0:
        err(f"Error moving '{bag_path.name}' with rsync (exit {result.returncode}): {result.stderr.strip()}")
        return False

    # rsync removed every file it copied; only empty folders should remain.
    # Anything else (e.g. written during the copy) is kept, never deleted.
    leftovers = remove_empty_tree(bag_path)
    if leftovers:
        err(f"'{bag_path.name}' copied, but {len(leftovers)} file(s) were left in the source: "
            + ", ".join(str(f) for f in leftovers[:5]))
        return False
    return True


def process_bags(source_dir, move_dir, dry_run=False) -> int:
    """Moves each bag in source_dir; returns the number of bags that failed."""
    source_path = Path(source_dir)
    move_path = Path(move_dir)
    failures = 0

    if not source_path.is_dir():
        err(f"Error: Source directory '{source_path}' does not exist or is not a directory. Skipping.")
        return 1

    for bag_path in sorted(source_path.iterdir()):
        if not bag_path.is_dir():
            continue
            
        if not re.match(r'^\d{6}$', bag_path.name):
            print(f"Skipping '{bag_path.name}': Directory name is not exactly six digits.")
            continue
            
        pm_dir = bag_path / "data" / "PreservationMasters"
        
        if not pm_dir.is_dir():
            print(f"Skipping '{bag_path.name}': No 'PreservationMasters' directory found.")
            continue
            
        json_files = sorted(pm_dir.glob("*.json"))
        
        if not json_files:
            print(f"Skipping '{bag_path.name}': No JSON file found in 'PreservationMasters'.")
            continue
            
        json_file_path = json_files[0]
        
        try:
            with open(json_file_path, 'r', encoding='utf-8-sig') as f:
                json_data = json.load(f)
        except Exception as e:
            err(f"Error reading JSON at {json_file_path}: {e}")
            failures += 1
            continue
            
        collection_id = find_collection_id(json_data)
        
        if not collection_id or "/" in collection_id or collection_id in {".", ".."}:
            err(f"Skipping '{bag_path.name}': no usable Collection ID in {json_file_path.name} ({collection_id!r}).")
            failures += 1
            continue
            
        dest_dir = move_path / collection_id
        final_bag_dest = dest_dir / bag_path.name
        
        if dry_run:
            if final_bag_dest.exists():
                err(f"[DRY RUN] Would NOT move '{bag_path.name}': '{final_bag_dest}' already exists")
                failures += 1
            else:
                print(f"[DRY RUN] Would create directory (if needed): '{dest_dir}'")
                print(f"[DRY RUN] Would rsync '{bag_path}' -> '{dest_dir}'")
        elif not move_bag(bag_path, dest_dir):
            failures += 1

    if dry_run:
        print(f"\n[DRY RUN] Process complete for '{source_path}'. Would check if empty and delete it if so.")
    else:
        try:
            if not any(source_path.iterdir()):
                print(f"\nSource directory '{source_path}' is empty. Deleting...")
                source_path.rmdir()
            else:
                print(f"\nSource directory '{source_path}' is not empty. Leaving intact.")
        except Exception as e:
            err(f"\nError checking or deleting source directory '{source_path}': {e}")

    return failures

def main() -> int:
    parser = argparse.ArgumentParser(description="Move bag directories based on Collection ID found in PreservationMasters JSON via rsync.")
    parser.add_argument("--source", nargs='+', required=True, help="Path(s) to the source directory containing the bags. Accepts wildcards.")
    parser.add_argument("--movedir", required=True, type=extant_dir, help="Path to the base destination directory (must exist).")
    parser.add_argument("--dry-run", action="store_true", help="Simulate the move without actually moving files or deleting directories.")
    
    args = parser.parse_args()
    
    source_dirs = []
    for src in args.source:
        expanded = glob.glob(src)
        if expanded:
            source_dirs.extend(expanded)
        else:
            source_dirs.append(src)
            
    source_dirs = list(dict.fromkeys(source_dirs))
    
    failures = 0
    for src_dir in source_dirs:
        print(f"\n{'='*50}")
        print(f"Processing Source Directory: {src_dir}")
        print(f"{'='*50}")
        failures += process_bags(src_dir, args.movedir, args.dry_run)

    if failures:
        err(f"\n{failures} bag(s) or source folder(s) could not be processed.")
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())