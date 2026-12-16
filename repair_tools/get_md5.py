import hashlib
import logging
import sys
from pathlib import Path
from repair_tools.utils.cli import Parser
from repair_tools.utils.file_utils import find_package_files

logging.basicConfig(
    level=logging.INFO,
    format='%(levelname)s - %(message)s',
    stream=sys.stderr
)
logger = logging.getLogger(__name__)

def calculate_md5(file_path: Path, block_size: int = 65536) -> str:
    """Calculates the MD5 checksum of a file."""
    md5 = hashlib.md5()
    try:
        with open(file_path, 'rb') as f:
            for chunk in iter(lambda: f.read(block_size), b''):
                md5.update(chunk)
    except (IOError, OSError) as e:
        logger.error(f"Could not read file {file_path} for hashing: {e}")
        return None
    return md5.hexdigest()


def main() -> int:
    # Exit codes: 0 every file hashed, 1 a file could not be read, 2 bad arguments.
    parser = Parser(description='Get MD5 checksums for files in PreservationMasters and/or ServiceCopies subfolders.')
    parser.add_package()
    parser.add_packagedirectory()
    
    parser.add_argument('--pm', action='store_true', help='Include PreservationMasters subfolder')
    parser.add_argument('--sc', action='store_true', help='Include ServiceCopies subfolder')
    parser.add_argument('--all', action='store_true', help='Include both PreservationMasters and ServiceCopies subfolders')
    
    args = parser.parse_args()
    
    if not (args.pm or args.sc or args.all):
        parser.error("At least one flag (--pm, --sc, --all) must be provided.")

    folders = []
    if args.all or args.pm:
        folders.append('PreservationMasters')
    if args.all or args.sc:
        folders.append('ServiceCopies')
        
    if not getattr(args, 'packages', None):
        parser.error("No package or directory provided. Use --package or --directory.")

    unreadable = 0
    for pkg in sorted(args.packages):
        logger.info(f"Scanning package: {pkg}")
        files = find_package_files(pkg, folders)
        
        if not files:
            logger.info(f"No files found in {folders} for package {pkg.name}")
            continue

        for f in sorted(files):
            checksum = calculate_md5(f)
            if checksum is None:
                unreadable += 1
            else:
                try:
                    relative_path = f.relative_to(pkg)
                except ValueError:
                    relative_path = f
                
                print(f"{checksum}  {relative_path}", flush=True)

    if unreadable:
        logger.error(f"{unreadable} file(s) could not be read; their checksums are missing")
        return 1
    return 0

if __name__ == '__main__':
    sys.exit(main())
