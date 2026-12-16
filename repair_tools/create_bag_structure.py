"""Create the empty bag skeleton <bag>/data/PreservationMasters and
<bag>/data/ServiceCopies.

Exit codes: 0 created or already there, 1 could not create, 2 bad arguments.
"""
import argparse
import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--bagpath",
        type=Path,
        required=True,
        help="Path of the bag to create, e.g. /path/to/123456 (its parent must exist)",
    )
    args = parser.parse_args()
    if not args.bagpath.parent.is_dir():
        parser.error(f"parent folder does not exist: {args.bagpath.parent}")
    return args


def create_dir_structure(base_path: Path, ami_id: str):
    """Creates base_path/ami_id/data/{PreservationMasters,ServiceCopies}."""
    bag_path = base_path / ami_id / "data"
    pm_path = bag_path / "PreservationMasters"
    sc_path = bag_path / "ServiceCopies"
    if not pm_path.exists() or not sc_path.exists():
        logger.info(f"Creating bag structure for '{ami_id}' at: '{bag_path}'")
        pm_path.mkdir(parents=True, exist_ok=True)
        sc_path.mkdir(parents=True, exist_ok=True)
    else:
        logger.info(f"Bag structure for '{ami_id}' already exists at: '{bag_path}'")
    return bag_path, pm_path, sc_path


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args()
    bag = args.bagpath.resolve()
    try:
        # same (parent, name) call as expand_excelbags; passing (bag, bag.name)
        # created <bag>/<name>/data, one level too deep
        create_dir_structure(bag.parent, bag.name)
    except OSError as e:
        logger.error(f"Could not create bag structure at {bag}: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
