"""Generate <dir>/<dir name>_index.json: a JSON tree of a directory's folders
and files (hidden names skipped). Symlinks are listed as files and never
followed, so a link loop can't make the scan run forever.

Exit codes: 0 index written, 1 index not written or some folders could not
be read (the index is still written, but incomplete), 2 bad arguments.
"""
import os
import sys
import json
import argparse
from pathlib import Path

def create_directory_index_json(root_dir: Path) -> int:
    """Writes the index; returns the number of problems (unreadable folders, write failure)."""
    dir_name = root_dir.name
    output_filename = f"{dir_name}_index.json"
    
    output_filepath = root_dir / output_filename
    
    dir_tree = {}
    
    path_to_node_map = {root_dir: dir_tree}

    dir_stack = [root_dir]
    problems = 0

    while dir_stack:
        current_dir_path = dir_stack.pop()
        
        current_node = path_to_node_map.get(current_dir_path)

        if current_node is None:
            print(f"WARNING: Could not find node for path {current_dir_path}. Skipping.")
            continue

        local_dirnames = []
        local_filenames = []
        
        try:
            for p in current_dir_path.iterdir():
                if p.name.startswith('.'):
                    continue
                
                if p.is_dir() and not p.is_symlink():
                    local_dirnames.append(p.name)
                elif p.is_file() or p.is_symlink():
                    if p.name != output_filename:
                        local_filenames.append(p.name)

        except FileNotFoundError:
            print(f"WARNING: Directory {current_dir_path} not found. Skipping.", file=sys.stderr)
            continue
        except OSError as e:
            print(f"WARNING: Could not read directory {current_dir_path}: {e}. Skipping.", file=sys.stderr)
            problems += 1
            continue
            
        local_dirnames.sort()
        local_filenames.sort()
        
        for f in local_filenames:
            current_node[f] = None

        for d in local_dirnames:
            new_dir_node = {}
            current_node[d] = new_dir_node
            
            new_dir_path = current_dir_path / d
            path_to_node_map[new_dir_path] = new_dir_node
            
            dir_stack.append(new_dir_path)
    
    # write to a temp file and rename, so a failed write never leaves a truncated index
    tmp_filepath = output_filepath.with_name(f".{output_filename}.tmp")
    try:
        with tmp_filepath.open('w', encoding='utf-8') as f:
            json.dump(dir_tree, f, indent=2, ensure_ascii=False)
        os.replace(tmp_filepath, output_filepath)
        print(f"Successfully created JSON index at: {output_filepath}")
    except (OSError, TypeError, ValueError) as e:
        print(f"ERROR: Could not write index to {output_filepath}: {e}", file=sys.stderr)
        tmp_filepath.unlink(missing_ok=True)
        problems += 1
    if problems:
        print(f"WARNING: {problems} problem(s); the index may be incomplete.", file=sys.stderr)
    return problems

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    
    parser.add_argument(
        "--path",
        metavar="directory_path",
        type=Path,
        required=True,
        help="The path to the directory you want to index."
    )
    
    args = parser.parse_args()
    
    target_dir = args.path
    
    if not target_dir.is_dir():
        parser.error(f"Path '{target_dir}' is not a valid directory.")
        
    abs_target_dir = target_dir.resolve()
    
    print(f"Scanning directory: {abs_target_dir}...")
    return 1 if create_directory_index_json(abs_target_dir) else 0

if __name__ == "__main__":
    sys.exit(main())

