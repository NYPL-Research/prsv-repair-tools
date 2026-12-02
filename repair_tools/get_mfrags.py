import argparse
import concurrent.futures
import json
import logging
import os
import sys
import threading
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from repair_tools.utils import prsv_api as prsvapi


logger = logging.getLogger("get_mfrags")

AMI_PARENT_UUID_PROD = "183a74b5-7247-4fb2-8184-959366bc0cbc"  
AMI_PARENT_UUID_DEV = "9a99c060-b6cf-4bb1-8385-27ff72c69c78"   
DELETION_PARENT_UUID = "836a114b-839a-4af8-a4e1-001f200d6d40"  


def parse_args():
    parser = argparse.ArgumentParser(
        description="Extract metadata fragments for AMI packages into a wide CSV."
    )
    parser.add_argument(
        "--credentials",
        "-c",
        required=True,
        type=str,
        help="Preservica credential set name (e.g., 'prod', 'test').",  
    )
    parser.add_argument(
        "--package",
        "-p",
        required=False,
        default=None,
        help="Specific AMI package title/ID. If omitted, scans all AMI packages.",  
    )
    parser.add_argument(
        "--parent-uuid",
        required=False,
        default=None,
        help="Custom parent hierarchy UUID to scan. Defaults to AMI.",
    )
    parser.add_argument(
        "--output_dir",
        "-o",
        type=Path,
        default=Path("."),
        help="Directory to save the resulting CSV. Defaults to current directory.",
    )
    parser.add_argument(
        "--include-children",
        action="store_true",
        default=True,
        help="Traverse child SOs (_contents, _metadata) and IOs to gather all fragment keys.",
    )
    parser.add_argument(
        "--max-threads",
        type=int,
        default=12,
        help="Worker thread count for parallel package and child processing (default: 12).",
    )
    return parser.parse_args()


def setup_logger(output_dir: Path) -> logging.Logger:
    log_dir = output_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"get_mfrags_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()

    fh = logging.FileHandler(str(log_file), mode="a", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
    root_logger.addHandler(fh)

    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    root_logger.addHandler(ch)

    return root_logger


def requests_retry_session(
    retries=3,
    backoff_factor=0.3,
    status_forcelist=(500, 502, 503, 504),
    pool_size=32,
    session=None,
) -> requests.Session:
    """Creates a requests session configured with retries and an expanded connection pool."""
    session = session or requests.Session()
    retry = Retry(
        total=retries,
        read=retries,
        connect=retries,
        backoff_factor=backoff_factor,
        status_forcelist=status_forcelist,
    )
    adapter = HTTPAdapter(
        max_retries=retry,
        pool_connections=pool_size,
        pool_maxsize=pool_size,
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


class PreservicaClient:
    """Thread-safe Preservica API client."""

    def __init__(self, credentials: str, max_threads: int = 12):
        if prsvapi is None:
            raise ImportError(
                "Could not import 'repair_tools.utils.prsv_api' or 'prsv_tools.utility.api'."
            )
        self.credentials = credentials
        # Allocate 2x connections per thread to avoid pool starvation
        self.session = requests_retry_session(pool_size=max_threads * 2)
        self.token = prsvapi.get_token(credentials)
        self.version = str(prsvapi.find_apiversion(credentials))
        self.namespaces = {
            "xip": f"http://preservica.com/XIP/v{self.version}",
            "entity": f"http://preservica.com/EntityAPI/v{self.version}",
        }
        self._token_lock = threading.Lock()

    def refresh_token(self):
        """Thread-safe access token refresh."""
        with self._token_lock:
            logger.info("Renewing Preservica access token...")
            self.token = prsvapi.get_token(self.credentials)

    def get_xml(self, url: str) -> Optional[ET.Element]:
        """Performs authenticated GET and returns ElementTree using fast byte parsing."""
        headers = {
            "Preservica-Access-Token": self.token,
            "Accept": "application/xml;charset=UTF-8",
        }
        try:
            res = self.session.get(url, headers=headers, timeout=30)
            if res.status_code == 401:
                self.refresh_token()
                headers["Preservica-Access-Token"] = self.token
                res = self.session.get(url, headers=headers, timeout=30)
            res.raise_for_status()
            return ET.fromstring(res.content)
        except Exception as e:
            logger.error(f"Failed XML GET request for {url}: {e}")
            return None

    def search_within(self, query_params: dict, parent_uuid: str, start: int, max_results: int) -> Optional[dict]:
        """Queries the Preservica Content API search-within endpoint."""
        url = "https://nypl.preservica.com/api/content/search-within"
        params = {
            "q": json.dumps(query_params),
            "parenthierarchy": parent_uuid,
            "start": start,
            "max": max_results,
            "metadata": "xip.title",
        }
        headers = {
            "Preservica-Access-Token": self.token,
            "Accept": "application/json",
        }
        try:
            res = self.session.get(url, headers=headers, params=params, timeout=30)
            if res.status_code == 401:
                self.refresh_token()
                headers["Preservica-Access-Token"] = self.token
                res = self.session.get(url, headers=headers, params=params, timeout=30)
            res.raise_for_status()
            return res.json()
        except Exception as e:
            logger.error(f"Search failed at start index {start}: {e}")
            return None


def get_single_ami_uuid(client: PreservicaClient, ami_id: str, parent_uuid: str) -> Optional[str]:
    """Resolves UUID for an AMI package using title and container identifier."""
    query_params = {
        "q": "",
        "fields": [
            {"name": "xip.title", "values": [ami_id]},
            {"name": "xip.identifier", "values": ["DigitizedAMIContainer"]},
        ],
    }
    data = client.search_within(query_params, parent_uuid, start=0, max_results=10)
    if data and data.get("success") and data.get("value", {}).get("totalHits", 0) > 0:
        obj_id = data["value"]["objectIds"][0]
        return obj_id[-36:]

    # Fallback to SO title search if identifier is missing
    query_fallback = {
        "q": "",
        "fields": [
            {"name": "xip.title", "values": [ami_id]},
            {"name": "xip.document_type", "values": ["SO"]},
        ],
    }
    fb_data = client.search_within(query_fallback, parent_uuid, start=0, max_results=10)
    if fb_data and fb_data.get("success") and fb_data.get("value", {}).get("totalHits", 0) > 0:
        obj_id = fb_data["value"]["objectIds"][0]
        return obj_id[-36:]

    return None


def fetch_all_ami_packages(client: PreservicaClient, parent_uuid: str, max_threads: int = 12) -> List[Tuple[str, str]]:
    """Paginates across the parent folder in parallel to find all DigitizedAMIContainer SOs."""
    query_params = {
        "q": "",
        "fields": [
            {"name": "xip.document_type", "values": ["SO"]},
            {"name": "xip.identifier", "values": ["DigitizedAMIContainer"]},
        ],
    }
    initial_res = client.search_within(query_params, parent_uuid, start=0, max_results=1)
    if not initial_res or not initial_res.get("success"):
        logger.error(f"Failed to query AMI package count in parent {parent_uuid}.")
        return []

    total_hits = initial_res.get("value", {}).get("totalHits", 0)
    logger.info(f"Total AMI Packages found to scan: {total_hits}")
    if total_hits == 0:
        return []

    page_size = 100
    offsets = list(range(0, total_hits, page_size))
    packages = []

    def _page_worker(start_offset):
        items = []
        page_res = client.search_within(query_params, parent_uuid, start_offset, page_size)
        if page_res and page_res.get("success"):
            val = page_res.get("value", {})
            object_ids = val.get("objectIds", [])
            metadata = val.get("metadata", [])
            for i, obj_url in enumerate(object_ids):
                uuid_val = obj_url[-36:]
                title = None
                if i < len(metadata) and metadata[i]:
                    title = metadata[i][0].get("value")
                items.append((title or uuid_val, uuid_val))
        return items

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_threads) as executor:
        futures = {executor.submit(_page_worker, start): start for start in offsets}
        for future in concurrent.futures.as_completed(futures):
            packages.extend(future.result())

    return packages


def get_so_children(client: PreservicaClient, parent_uuid: str) -> List[dict]:
    """Retrieves direct SO and IO children with pagination."""
    children = []
    start = 0
    max_count = 100

    while True:
        url = f"https://nypl.preservica.com/api/entity/structural-objects/{parent_uuid}/children?start={start}&max={max_count}"
        root = client.get_xml(url)
        if root is None:
            break

        new_children = root.findall(".//entity:Child", client.namespaces)
        if not new_children:
            new_children = root.findall(".//entity:Children", client.namespaces)
            if not new_children:
                break

        for child in new_children:
            children.append({
                "ref": child.get("ref"),
                "type": child.get("type"),
                "title": child.get("title", ""),
            })

        paging = root.find(".//entity:Paging", client.namespaces)
        if paging is not None:
            total_elem = paging.find("entity:TotalResults", client.namespaces)
            if total_elem is not None and total_elem.text:
                total = int(total_elem.text)
                start += max_count
                if start >= total:
                    break
            else:
                break
        else:
            break

    return children


def find_all_descendants(client: PreservicaClient, parent_uuid: str, so_list: list, io_list: list):
    """Recursively walks SO hierarchy to accumulate child SOs and IOs."""
    children = get_so_children(client, parent_uuid)
    for c in children:
        ref = c["ref"]
        ctype = c["type"]
        title = c["title"]
        if ctype == "IO":
            io_list.append({"ref": ref, "title": title})
        elif ctype == "SO":
            so_list.append({"ref": ref, "title": title})
            find_all_descendants(client, ref, so_list, io_list)


def extract_entity_mfrags(client: PreservicaClient, entity_type: str, entity_ref: str) -> Dict[str, str]:
    """Downloads and parses all metadata fragments for a single entity (SO or IO)."""
    endpoint = "structural-objects" if entity_type == "SO" else "information-objects"
    url = f"https://nypl.preservica.com/api/entity/{endpoint}/{entity_ref}"
    root = client.get_xml(url)
    if root is None:
        return {}

    fragment_elements = root.findall(
        ".//entity:AdditionalInformation/entity:Metadata/entity:Fragment",
        client.namespaces,
    )
    if not fragment_elements:
        return {}

    mfrag_key_values: Dict[str, str] = {}

    for fragment in fragment_elements:
        mfrag_url = fragment.text
        if not mfrag_url:
            continue

        mfrag_root = client.get_xml(mfrag_url)
        if mfrag_root is None:
            continue

        content_element = mfrag_root.find(".//xip:Content", client.namespaces)
        if content_element is not None and len(content_element) > 0:
            data_container = content_element[0]
            schema_tag = data_container.tag.split("}")[-1]    # e.g., specCollection, catalogObject, specObject, division

            for data_element in data_container:
                field_tag = data_element.tag.split("}")[-1]  
                val = data_element.text.strip() if data_element.text else ""  
                if val:
                    col_key = f"{schema_tag}:{field_tag}"  # Unique schema-qualified mfrag key
                    # If key already observed with a different value, preserve both
                    if col_key in mfrag_key_values and val not in mfrag_key_values[col_key]:
                        mfrag_key_values[col_key] = f"{mfrag_key_values[col_key]} | {val}"
                    else:
                        mfrag_key_values[col_key] = val

    return mfrag_key_values


def collect_package_mfrags(
    client: PreservicaClient,
    ami_id: str,
    pkg_uuid: str,
    include_children: bool,
) -> Dict[str, str]:
    """Collects metadata fragments across top SO and (optionally) child SOs/IOs."""
    package_row: Dict[str, str] = {"AMI ID": ami_id}

    # Top-level SO metadata fragments
    top_so_frags = extract_entity_mfrags(client, "SO", pkg_uuid)  
    package_row.update(top_so_frags)

    # Optional traversal of child structural and information objects
    if include_children:
        child_sos: List[dict] = []
        child_ios: List[dict] = []
        find_all_descendants(client, pkg_uuid, child_sos, child_ios)  

        for so in child_sos:
            so_frags = extract_entity_mfrags(client, "SO", so["ref"])  
            for k, v in so_frags.items():
                if k in package_row and v not in package_row[k]:
                    package_row[k] = f"{package_row[k]} | {v}"
                else:
                    package_row[k] = v

        for io in child_ios:
            io_frags = extract_entity_mfrags(client, "IO", io["ref"])  
            for k, v in io_frags.items():
                if k in package_row and v not in package_row[k]:
                    package_row[k] = f"{package_row[k]} | {v}"
                else:
                    package_row[k] = v

    return package_row


def main():
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    setup_logger(args.output_dir)

    client = PreservicaClient(args.credentials)

    # Determine Parent Hierarchy UUID
    if args.parent_uuid:
        parent_uuid = args.parent_uuid
    elif "test" in args.credentials.lower() or "dev" in args.credentials.lower():  
        parent_uuid = AMI_PARENT_UUID_DEV  
    else:
        parent_uuid = AMI_PARENT_UUID_PROD  

    # Resolve target packages and target CSV name
    packages_to_process: List[Tuple[str, str]] = []

    if args.package:
        ami_id = args.package
        logger.info(f"Targeting single package: {ami_id}")  
        pkg_uuid = get_single_ami_uuid(client, ami_id, parent_uuid)  

        if not pkg_uuid:
            logger.warning(f"Not found in parent {parent_uuid}. Checking deletion folder...")  
            pkg_uuid = get_single_ami_uuid(client, ami_id, DELETION_PARENT_UUID)  

        if not pkg_uuid:
            logger.error(f"Package '{ami_id}' could not be located in Preservica.")
            sys.exit(1)

        packages_to_process.append((ami_id, pkg_uuid))
        output_filename = f"{ami_id}_mfrag.csv"
    else:
        logger.info(f"Scanning parent {parent_uuid} for all AMI packages...")  
        packages_to_process = fetch_all_ami_packages(client, parent_uuid, max_threads=args.max_threads)
        output_filename = "all_ami_mfrag.csv"

    total_pkgs = len(packages_to_process)
    logger.info(f"Total AMI packages to process: {total_pkgs}")

    rows: List[Dict[str, str]] = []
    all_seen_keys: Set[str] = set()

    # Parallelize package extraction across worker threads
    logger.info(f"Processing packages using {args.max_threads} worker threads...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_threads) as executor:
        future_to_pkg = {
            executor.submit(
                collect_package_mfrags,
                client,
                title,
                uuid_val,
                args.include_children,
            ): (title, uuid_val)
            for title, uuid_val in packages_to_process
        }

        completed_count = 0
        for future in concurrent.futures.as_completed(future_to_pkg):
            title, uuid_val = future_to_pkg[future]
            try:
                pkg_mfrag_row = future.result()
                all_seen_keys.update(k for k in pkg_mfrag_row.keys() if k != "AMI ID")
                rows.append(pkg_mfrag_row)
            except Exception as e:
                logger.error(f"Error extracting fragments for package {title} ({uuid_val}): {e}")

            completed_count += 1
            if completed_count % 10 == 0 or completed_count == total_pkgs:
                logger.info(f"Progress: [{completed_count}/{total_pkgs}] packages extracted.")

    if not rows:
        logger.warning("No records were extracted. Exiting without writing CSV.")
        return

    # Build DataFrame ensuring 'AMI ID' is first, followed by sorted mfrag keys
    sorted_mfrag_cols = sorted(list(all_seen_keys))
    column_order = ["AMI ID"] + sorted_mfrag_cols  

    df = pd.DataFrame(rows)
    for col in column_order:
        if col not in df.columns:
            df[col] = ""
    df = df[column_order]

    # Sort rows by AMI ID to guarantee consistent, deterministic output
    df = df.sort_values(by="AMI ID").reset_index(drop=True)

    target_csv_path = args.output_dir / output_filename
    df.to_csv(target_csv_path, index=False, encoding="utf-8")

    logger.info(f"Extraction complete.")
    logger.info(f"Output saved to: {target_csv_path.resolve()}")
    logger.info(f"Rows (AMI IDs): {len(df)}, MFrag Columns: {len(sorted_mfrag_cols)}")


if __name__ == "__main__":
    main()