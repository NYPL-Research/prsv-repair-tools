#!/usr/bin/env python3
"""
update_mfrags.py

Finds Preservica AMI packages missing a specified metadata fragment field
(or all supported metadata fragment fields when --mfrag is omitted),
resolves missing values from the package's Preservica JSON bitstream(s),
and updates (PUT) or creates (POST) the metadata fragment XML via the
Preservica Entity API. Supports --dry-run CSV export.
"""

import argparse
import concurrent.futures
import json
import logging
import os
import re
import sys
import threading
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# Automatically append the project root directory to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Robust import handling across environments
try:
    from repair_tools.utils import prsv_api as prsvapi
except ImportError:
    try:
        from utils import prsv_api as prsvapi
    except ImportError:
        try:
            import prsv_tools.utility.api as prsvapi
        except ImportError:
            prsvapi = None

logger = logging.getLogger("update_mfrags")

# Known Preservica parent container UUIDs
AMI_PARENT_UUID_PROD = "183a74b5-7247-4fb2-8184-959366bc0cbc"
AMI_PARENT_UUID_DEV = "9a99c060-b6cf-4bb1-8385-27ff72c69c78"
DELETION_PARENT_UUID = "836a114b-839a-4af8-a4e1-001f200d6d40"

# Declarative metadata fragment configuration derived from 1_AMI_PACKAGER_PROD_180526_2.py
MFRAG_CONFIG = {
    "speccollid": {
        "mdfrag_type": "mdfrag1",
        "schema_tag": "specCollection",
        "field_tag": "specCollectionId",
        "namespace": "http://nypl.org/prsv_schemas/specCollection",
        "schema_fields": ["specCollectionId"],
        "target_so": "root",          # Depth 1: Package SO
        "target_io_types": [],        # Not applied at IO level
    },
    "division": {
        "mdfrag_type": "mdfrag3",
        "schema_tag": "division",
        "field_tag": "divisionCode",
        "namespace": "http://nypl.org/prsv_schemas/division",
        "schema_fields": ["divisionCode"],
        "target_so": "root",          # Depth 1: Package SO
        "target_io_types": [],        # Not applied at IO level
    },
    "bibnumber": {
        "mdfrag_type": "mdfrag4",
        "schema_tag": "catalogObject",
        "field_tag": "bNumber",
        "namespace": "http://nypl.org/prsv_schemas/catalogObject",
        "schema_fields": ["bNumber", "classmark"],
        "target_so": "contents",      # Depth 2: <package>_contents SO
        "target_io_types": ["media"], # Applied only to _media IOs
    },
    "classmark": {
        "mdfrag_type": "mdfrag4",
        "schema_tag": "catalogObject",
        "field_tag": "classmark",
        "namespace": "http://nypl.org/prsv_schemas/catalogObject",
        "schema_fields": ["bNumber", "classmark"],
        "target_so": "contents",      # Depth 2: <package>_contents SO
        "target_io_types": ["media"], # Applied only to _media IOs
    },
    "amiid": {
        "mdfrag_type": "mdfrag5",
        "schema_tag": "specObject",
        "field_tag": "amiId",
        "namespace": "http://nypl.org/prsv_schemas/specObject",
        "schema_fields": ["amiId", "barcode", "objectId"],
        "target_so": "contents",      # Depth 2: <package>_contents SO
        "target_io_types": ["media", "captions", "transcripts", "cue"],
    },
    "barcode": {
        "mdfrag_type": "mdfrag5",
        "schema_tag": "specObject",
        "field_tag": "barcode",
        "namespace": "http://nypl.org/prsv_schemas/specObject",
        "schema_fields": ["amiId", "barcode", "objectId"],
        "target_so": "contents",      # Depth 2: <package>_contents SO
        "target_io_types": ["media"], # Left blank on captions/transcripts/cue IOs
    },
}

MEDIA_EXTENSIONS = {".mp4", ".m4a", ".mov", ".dv", ".mkv", ".mka", ".iso", ".wav", ".flac"}
CAPTIONS_EXTENSIONS = {".srt", ".scc", ".vtt", ".ssa"}
TRANSCRIPTS_EXTENSIONS = {".docx", ".pdf"}
CUE_EXTENSIONS = {".cue"}


def parse_args():
    parser = argparse.ArgumentParser(
        description="Find and populate missing AMI metadata fragments from Preservica JSON bitstreams."
    )
    parser.add_argument(
        "--credentials",
        "-c",
        required=True,
        type=str,
        help="Preservica credential set name (e.g., 'prod', 'test'). Requires 'Manage' user permissions.",
    )
    parser.add_argument(
        "--package",
        "-p",
        required=False,
        default=None,
        help="Specific AMI package title/ID. If omitted, scans all AMI packages missing the requested mfrag(s).",
    )
    parser.add_argument(
        "--mfrag",
        "-m",
        required=False,
        nargs="+",
        default=None,
        choices=list(MFRAG_CONFIG.keys()),
        help=(
            "Metadata fragment field(s) to check and update: "
            "[bibnumber, classmark, division, speccollid, amiid, barcode.] "
            "If omitted, checks and updates all metadata fragments."
        ),
    )
    parser.add_argument(
        "--dry-run",
        type=Path,
        default=None,
        help=(
            "Preview updates without modifying Preservica and write would-be results CSV "
            "to this path (directory or .csv file path)."
        ),
    )
    parser.add_argument(
        "--parent-uuid",
        required=False,
        default=None,
        help="Custom parent hierarchy UUID to scan. Defaults to AMI root.",
    )
    parser.add_argument(
        "--output_dir",
        "-o",
        type=Path,
        default=Path("."),
        help="Directory to save logs and live run audit CSV (default: current directory).",
    )
    parser.add_argument(
        "--max-threads",
        type=int,
        default=12,
        help="Worker thread count for parallel package scanning and updates (default: 12).",
    )
    return parser.parse_args()


def setup_logger(log_base_dir: Path) -> logging.Logger:
    log_dir = log_base_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"update_mfrags_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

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
    """Thread-safe Preservica API client supporting GET, PUT, and POST operations."""

    def __init__(self, credentials: str, max_threads: int = 12):
        if prsvapi is None:
            raise ImportError(
                "Could not import 'repair_tools.utils.prsv_api' or 'prsv_tools.utility.api'."
            )
        self.credentials = credentials
        self.session = requests_retry_session(pool_size=max_threads * 2)
        self.token = prsvapi.get_token(credentials)
        self.version = str(prsvapi.find_apiversion(credentials))
        self.namespaces = {
            "xip": f"http://preservica.com/XIP/v{self.version}",
            "entity": f"http://preservica.com/EntityAPI/v{self.version}",
        }
        self._token_lock = threading.Lock()

    def refresh_token(self, old_token: Optional[str] = None):
        """Thread-safe access token refresh."""
        with self._token_lock:
            if old_token and self.token != old_token:
                return
            logger.info("Renewing Preservica access token...")
            token_file = Path(f"{self.credentials}.token.file")
            if token_file.exists():
                try:
                    token_file.unlink()
                except OSError:
                    pass
            self.token = prsvapi.get_token(self.credentials)

    def get_xml(self, url: str) -> Optional[ET.Element]:
        """Performs authenticated GET and returns ElementTree."""
        current_token = self.token
        headers = {
            "Preservica-Access-Token": current_token,
            "Accept": "application/xml;charset=UTF-8",
        }
        try:
            res = self.session.get(url, headers=headers, timeout=30)
            if res.status_code == 401:
                self.refresh_token(current_token)
                headers["Preservica-Access-Token"] = self.token
                res = self.session.get(url, headers=headers, timeout=30)
            res.raise_for_status()
            return ET.fromstring(res.content)
        except Exception as e:
            logger.error(f"Failed XML GET request for {url}: {e}")
            return None

    def get_json_content(self, url: str) -> Optional[dict]:
        """Downloads a JSON bitstream from Preservica and parses it."""
        current_token = self.token
        headers = {
            "Preservica-Access-Token": current_token,
            "Accept": "application/octet-stream",
        }
        try:
            res = self.session.get(url, headers=headers, timeout=60)
            if res.status_code == 401:
                self.refresh_token(current_token)
                headers["Preservica-Access-Token"] = self.token
                res = self.session.get(url, headers=headers, timeout=60)
            res.raise_for_status()
            return json.loads(res.content.decode("utf-8-sig"))
        except Exception as e:
            logger.error(f"Failed JSON download from {url}: {e}")
            return None

    def put_xml(self, url: str, xml_payload: str) -> bool:
        """Updates an existing metadata fragment via HTTP PUT."""
        current_token = self.token
        headers = {
            "Preservica-Access-Token": current_token,
            "Content-Type": "application/xml;charset=UTF-8",
            "Accept": "application/xml;charset=UTF-8",
        }
        try:
            res = self.session.put(url, data=xml_payload.encode("utf-8"), headers=headers, timeout=30)
            if res.status_code == 401:
                self.refresh_token(current_token)
                headers["Preservica-Access-Token"] = self.token
                res = self.session.put(url, data=xml_payload.encode("utf-8"), headers=headers, timeout=30)
            res.raise_for_status()
            return True
        except Exception as e:
            logger.error(f"Failed XML PUT to {url}: {e}")
            return False

    def post_xml(self, url: str, xml_payload: str) -> bool:
        """Creates a new metadata fragment via HTTP POST."""
        current_token = self.token
        headers = {
            "Preservica-Access-Token": current_token,
            "Content-Type": "application/xml;charset=UTF-8",
            "Accept": "application/xml;charset=UTF-8",
        }
        try:
            res = self.session.post(url, data=xml_payload.encode("utf-8"), headers=headers, timeout=30)
            if res.status_code == 401:
                self.refresh_token(current_token)
                headers["Preservica-Access-Token"] = self.token
                res = self.session.post(url, data=xml_payload.encode("utf-8"), headers=headers, timeout=30)
            res.raise_for_status()
            return True
        except Exception as e:
            logger.error(f"Failed XML POST to {url}: {e}")
            return False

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
        current_token = self.token
        headers = {
            "Preservica-Access-Token": current_token,
            "Accept": "application/json",
        }
        try:
            res = self.session.get(url, headers=headers, params=params, timeout=30)
            if res.status_code == 401:
                self.refresh_token(current_token)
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
        return data["value"]["objectIds"][0][-36:]

    query_fallback = {
        "q": "",
        "fields": [
            {"name": "xip.title", "values": [ami_id]},
            {"name": "xip.document_type", "values": ["SO"]},
        ],
    }
    fb_data = client.search_within(query_fallback, parent_uuid, start=0, max_results=10)
    if fb_data and fb_data.get("success") and fb_data.get("value", {}).get("totalHits", 0) > 0:
        return fb_data["value"]["objectIds"][0][-36:]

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


def get_io_bitstream_filenames_and_co(client: PreservicaClient, io_ref: str) -> Tuple[List[str], Optional[str]]:
    """Retrieves bitstream filenames and primary Content Object ref for an Information Object."""
    filenames: List[str] = []
    first_co_ref: Optional[str] = None

    rep_url = f"https://nypl.preservica.com/api/entity/information-objects/{io_ref}/representations"
    rep_root = client.get_xml(rep_url)
    if rep_root is None:
        return filenames, first_co_ref

    type_counts: Dict[str, int] = {}
    for rep in rep_root.findall(".//entity:Representation", client.namespaces):
        base_type = rep.get("type")
        if not base_type:
            continue
        type_counts[base_type] = type_counts.get(base_type, 0) + 1
        suffixed_type = f"{base_type}_{type_counts[base_type]}"

        co_list_url = f"https://nypl.preservica.com/api/entity/information-objects/{io_ref}/representations/{suffixed_type}"
        co_root = client.get_xml(co_list_url)
        if co_root is None:
            continue

        co_refs = []
        for co in co_root.findall(".//xip:ContentObjects/xip:ContentObject", client.namespaces):
            if co.text and co.text.strip():
                co_refs.append(co.text.strip())
        for co in co_root.findall(".//entity:ContentObjects/entity:ContentObject", client.namespaces):
            if co.get("ref"):
                co_refs.append(co.get("ref").strip())

        for co_ref in co_refs:
            if first_co_ref is None:
                first_co_ref = co_ref
            gen_url = f"https://nypl.preservica.com/api/entity/content-objects/{co_ref}/generations/latest-active"
            gen_root = client.get_xml(gen_url)
            if gen_root is None:
                continue

            for bs_elem in gen_root.findall(".//entity:Bitstream", client.namespaces):
                if bs_elem.text:
                    bs_root = client.get_xml(bs_elem.text.strip())
                    if bs_root is not None:
                        fname_elem = bs_root.find(".//xip:Filename", client.namespaces)
                        if fname_elem is not None and fname_elem.text:
                            filenames.append(fname_elem.text.strip())

    return filenames, first_co_ref


def fetch_package_jsons(client: PreservicaClient, metadata_so_refs: List[str]) -> Dict[str, dict]:
    """
    Downloads and parses all .json bitstreams inside the package's _metadata SO(s).
    Returns: { 'json_filename.json': parsed_dict }
    """
    json_map: Dict[str, dict] = {}

    for meta_so in metadata_so_refs:
        children = get_so_children(client, meta_so)
        for child in children:
            if child["type"] != "IO":
                continue
            io_ref = child["ref"]
            io_title = child["title"]

            filenames, co_ref = get_io_bitstream_filenames_and_co(client, io_ref)
            json_fname = next((f for f in filenames if f.lower().endswith(".json")), None)
            if not json_fname and io_title.lower().endswith(".json"):
                json_fname = io_title

            if json_fname and co_ref:
                content_url = (
                    f"https://nypl.preservica.com/api/entity/content-objects/"
                    f"{co_ref}/generations/latest-active/bitstreams/1/content"
                )
                parsed = client.get_json_content(content_url)
                if parsed is not None:
                    json_map[json_fname] = parsed

    return json_map


def clean_str(val: Optional[str]) -> str:
    """Strips whitespace and removes vertical tab control characters."""
    if not val or not isinstance(val, str):
        return ""
    return val.replace("\u000b", " ").replace("\x0b", " ").strip()


def extract_value_from_json(
    json_data: dict,
    mfrag_arg: str,
    ami_id: str,
    json_filename: str = "",
) -> str:
    """
    Maps a parsed Preservica JSON dictionary to the target mfrag value:
      - bibnumber  -> bibnumber / bNumber / catalogBNumber (if not found, leave blank)
      - classmark  -> bibliographic:classmark (if not found, leave blank)
      - division   -> bibliographic:divisionCode (fallback: letters before '_' in asset:referenceFilename)
      - speccollid -> bibliographic:cmsCollectionID
      - amiid      -> bibliographic:primaryID (fallback: package name)
      - barcode    -> bibliographic:barcode
    """
    biblio = json_data.get("bibliographic") if isinstance(json_data.get("bibliographic"), dict) else {}
    asset = json_data.get("asset") if isinstance(json_data.get("asset"), dict) else {}

    if mfrag_arg == "bibnumber":
        for candidate in (
            biblio.get("bibnumber"),
            biblio.get("bNumber"),
            biblio.get("catalogBNumber"),
            json_data.get("bibnumber"),
            json_data.get("bNumber"),
            json_data.get("catalogBNumber"),
        ):
            val = clean_str(candidate)
            if val:
                return val
        return ""

    if mfrag_arg == "classmark":
        return clean_str(biblio.get("classmark"))

    if mfrag_arg == "division":
        div_val = clean_str(biblio.get("divisionCode"))
        if div_val:
            return div_val
        ref_fname = clean_str(asset.get("referenceFilename")) or json_filename
        if "_" in ref_fname:
            prefix = ref_fname.split("_", 1)[0]
            letters = re.match(r"^[A-Za-z]+", prefix)
            return letters.group(0) if letters else prefix
        return ""

    if mfrag_arg == "speccollid":
        return clean_str(biblio.get("cmsCollectionID"))

    if mfrag_arg == "amiid":
        primary_id = clean_str(biblio.get("primaryID"))
        return primary_id if primary_id else ami_id

    if mfrag_arg == "barcode":
        return clean_str(biblio.get("barcode"))

    return ""


def select_json_for_entity(
    json_map: Dict[str, dict],
    entity_bitstream_filenames: Optional[List[str]] = None,
) -> Tuple[Optional[str], Optional[dict]]:
    """
    Selects the appropriate JSON payload:
      - For file-level content IOs: matches JSON by file stem or item base prefix (preferring _pm.json).
      - Otherwise (SOs or unmatched IOs): uses the package's _pm.json (or first sorted .json).
    """
    if not json_map:
        return None, None

    sorted_jsons = sorted(json_map.keys())
    pm_jsons = [f for f in sorted_jsons if Path(f).stem.lower().endswith("_pm")]

    if entity_bitstream_filenames:
        target_stems = {Path(f).stem.lower() for f in entity_bitstream_filenames}
        target_bases = {
            re.sub(r"_(pm|em|mz|sc)$", "", stem, flags=re.IGNORECASE)
            for stem in target_stems
        }

        exact_matches = [f for f in sorted_jsons if Path(f).stem.lower() in target_stems]
        if exact_matches:
            pm_exact = [f for f in exact_matches if f in pm_jsons]
            chosen = pm_exact[0] if pm_exact else exact_matches[0]
            return chosen, json_map[chosen]

        base_matches = [
            f for f in sorted_jsons
            if re.sub(r"_(pm|em|mz|sc)$", "", Path(f).stem.lower(), flags=re.IGNORECASE) in target_bases
        ]
        if base_matches:
            pm_base = [f for f in base_matches if f in pm_jsons]
            chosen = pm_base[0] if pm_base else base_matches[0]
            return chosen, json_map[chosen]

    if pm_jsons:
        chosen = pm_jsons[0]
        return chosen, json_map[chosen]

    chosen = sorted_jsons[0]
    return chosen, json_map[chosen]


def classify_content_io(io_title: str, bitstream_filenames: List[str]) -> str:
    """
    Classifies a content IO according to 1_AMI_PACKAGER_PROD_180526_2.py conventions:
      - 'media' (_media IO)
      - 'captions' (_captions IO)
      - 'transcripts' (_transcripts IO)
      - 'cue' (_cue IO)
      - 'other'
    """
    t_lower = io_title.lower()
    for suffix in ("media", "captions", "transcripts", "cue"):
        if t_lower.endswith(f"_{suffix}"):
            return suffix

    for fname in bitstream_filenames:
        ext = Path(fname).suffix.lower()
        if ext in MEDIA_EXTENSIONS:
            return "media"
        if ext in CAPTIONS_EXTENSIONS:
            return "captions"
        if ext in TRANSCRIPTS_EXTENSIONS:
            return "transcripts"
        if ext in CUE_EXTENSIONS:
            return "cue"

    return "other"


def fetch_entity_fragments_map(
    client: PreservicaClient,
    entity_type: str,
    entity_ref: str,
) -> Dict[str, Tuple[str, ET.Element, Dict[str, str]]]:
    """
    Fetches all attached metadata fragments on an entity once.
    Returns: { schema_tag: (fragment_url, fragment_xml_root, {field_tag: text_val}) }
    """
    endpoint = "structural-objects" if entity_type == "SO" else "information-objects"
    entity_url = f"https://nypl.preservica.com/api/entity/{endpoint}/{entity_ref}"
    root = client.get_xml(entity_url)
    if root is None:
        return {}

    fragment_elements = root.findall(
        ".//entity:AdditionalInformation/entity:Metadata/entity:Fragment",
        client.namespaces,
    )

    fragments_by_schema: Dict[str, Tuple[str, ET.Element, Dict[str, str]]] = {}

    for frag_elem in fragment_elements:
        mfrag_url = frag_elem.text.strip() if frag_elem.text else ""
        if not mfrag_url:
            continue

        mfrag_root = client.get_xml(mfrag_url)
        if mfrag_root is None:
            continue

        content_elem = mfrag_root.find(".//xip:Content", client.namespaces)
        if content_elem is not None and len(content_elem) > 0:
            data_container = content_elem[0]
            schema_tag = data_container.tag.split("}")[-1]
            fields: Dict[str, str] = {}
            for child in data_container:
                ftag = child.tag.split("}")[-1]
                fields[ftag] = child.text.strip() if child.text else ""
            fragments_by_schema[schema_tag] = (mfrag_url, mfrag_root, fields)

    return fragments_by_schema


def build_updated_fragment_xml_multi(
    mfrag_root: ET.Element,
    namespaces: dict,
    schema_uri: str,
    updates: Dict[str, str],
) -> str:
    """
    Updates one or more fields inside an existing fragment's <xip:Content> container
    while preserving sibling elements, and serializes the inner fragment XML.
    """
    content_elem = mfrag_root.find(".//xip:Content", namespaces)
    data_container = content_elem[0]

    existing_elems = {
        child.tag.split("}")[-1]: child
        for child in data_container
    }

    for field_tag, new_value in updates.items():
        if field_tag in existing_elems:
            existing_elems[field_tag].text = new_value
        else:
            new_child = ET.SubElement(data_container, f"{{{schema_uri}}}{field_tag}")
            new_child.text = new_value

    ET.register_namespace("", schema_uri)
    return ET.tostring(data_container, encoding="unicode")


def build_new_fragment_xml_multi(
    schema_tag: str,
    schema_uri: str,
    schema_fields: List[str],
    updates: Dict[str, str],
    json_data: Optional[dict],
    ami_id: str,
    json_filename: str,
    io_kind: Optional[str] = None,
) -> str:
    """
    Constructs a new descriptive metadata fragment XML matching
    fCreateAMIMetadataFragments() in 1_AMI_PACKAGER_PROD_180526_2.py.
    Populates requested fields and sibling schema fields from JSON per packager rules.
    """
    field_values: Dict[str, str] = {f: "" for f in schema_fields}

    # Populate sibling fields from JSON per fCreateAMIMetadataFragments() conventions
    if json_data is not None:
        if schema_tag == "catalogObject":
            field_values["bNumber"] = extract_value_from_json(json_data, "bibnumber", ami_id, json_filename)
            field_values["classmark"] = extract_value_from_json(json_data, "classmark", ami_id, json_filename)
        elif schema_tag == "specObject":
            field_values["amiId"] = extract_value_from_json(json_data, "amiid", ami_id, json_filename)
            if io_kind not in ("captions", "transcripts", "cue"):
                field_values["barcode"] = extract_value_from_json(json_data, "barcode", ami_id, json_filename)

    # Apply explicit updates
    field_values.update(updates)

    ET.register_namespace("", schema_uri)
    root_elem = ET.Element(f"{{{schema_uri}}}{schema_tag}")
    for fname in schema_fields:
        child = ET.SubElement(root_elem, f"{{{schema_uri}}}{fname}")
        child.text = field_values.get(fname, "")
    return ET.tostring(root_elem, encoding="unicode")


def process_package_update(
    client: PreservicaClient,
    ami_id: str,
    pkg_uuid: str,
    target_mfrags: List[str],
    dry_run: bool,
) -> List[dict]:
    """
    Inspects target entities for the given AMI package across all requested mfrag arguments.
    If any requested mfrag field is empty/missing, resolves values from Preservica JSONs
    and either previews (dry-run) or commits (PUT/POST) the update once per entity schema.
    """
    need_root_so = any(MFRAG_CONFIG[m]["target_so"] == "root" for m in target_mfrags)
    need_contents_so = any(MFRAG_CONFIG[m]["target_so"] == "contents" for m in target_mfrags)
    all_target_io_types: Set[str] = set()
    for m in target_mfrags:
        all_target_io_types.update(MFRAG_CONFIG[m]["target_io_types"])

    top_children = get_so_children(client, pkg_uuid)
    contents_sos = []
    metadata_sos = []
    for ch in top_children:
        if ch["type"] == "SO":
            t_low = ch["title"].lower()
            if t_low.endswith("_contents") or "content" in t_low:
                contents_sos.append(ch)
            elif t_low.endswith("_metadata") or "metadata" in t_low:
                metadata_sos.append(ch)

    # Build list of unique entities to inspect:
    # (entity_type, entity_uuid, entity_title, so_role, io_kind, bs_filenames)
    entities_to_inspect: List[Tuple[str, str, str, Optional[str], Optional[str], Optional[List[str]]]] = []

    if need_root_so:
        entities_to_inspect.append(("SO", pkg_uuid, ami_id, "root", None, None))

    if need_contents_so:
        for c_so in contents_sos:
            entities_to_inspect.append(("SO", c_so["ref"], c_so["title"], "contents", None, None))
            if all_target_io_types:
                io_children = get_so_children(client, c_so["ref"])
                for io_ch in io_children:
                    if io_ch["type"] != "IO":
                        continue
                    bs_filenames, _ = get_io_bitstream_filenames_and_co(client, io_ch["ref"])
                    io_kind = classify_content_io(io_ch["title"], bs_filenames)
                    if io_kind in all_target_io_types:
                        entities_to_inspect.append(("IO", io_ch["ref"], io_ch["title"], None, io_kind, bs_filenames))

    # Inspect each entity once and identify missing requested fields grouped by (entity, schema_tag)
    # Key: (ent_type, ent_uuid, schema_tag)
    # Value: dict containing entity info, existing fragment info, and list of missing mfrag_args
    pending_schema_updates: Dict[Tuple[str, str, str], dict] = {}

    for ent_type, ent_uuid, ent_title, so_role, io_kind, bs_filenames in entities_to_inspect:
        applicable_mfrags = []
        for m in target_mfrags:
            cfg = MFRAG_CONFIG[m]
            if ent_type == "SO" and cfg["target_so"] == so_role:
                applicable_mfrags.append(m)
            elif ent_type == "IO" and io_kind in cfg["target_io_types"]:
                applicable_mfrags.append(m)

        if not applicable_mfrags:
            continue

        fragments_map = fetch_entity_fragments_map(client, ent_type, ent_uuid)

        for m in applicable_mfrags:
            cfg = MFRAG_CONFIG[m]
            schema_tag = cfg["schema_tag"]
            field_tag = cfg["field_tag"]

            frag_entry = fragments_map.get(schema_tag)
            frag_url = frag_entry[0] if frag_entry else None
            frag_root = frag_entry[1] if frag_entry else None
            current_val = frag_entry[2].get(field_tag, "") if frag_entry else ""

            if not current_val:
                group_key = (ent_type, ent_uuid, schema_tag)
                if group_key not in pending_schema_updates:
                    pending_schema_updates[group_key] = {
                        "ent_type": ent_type,
                        "ent_uuid": ent_uuid,
                        "ent_title": ent_title,
                        "io_kind": io_kind,
                        "bs_filenames": bs_filenames,
                        "schema_tag": schema_tag,
                        "frag_url": frag_url,
                        "frag_root": frag_root,
                        "missing_mfrags": [],
                    }
                pending_schema_updates[group_key]["missing_mfrags"].append((m, current_val))

    if not pending_schema_updates:
        return []

    # Download JSON bitstreams from _metadata SO(s) only when updates are needed
    json_map = fetch_package_jsons(client, [m["ref"] for m in metadata_sos])
    if not json_map:
        logger.warning(
            f"[{ami_id}] Missing requested mfrag(s) across {len(pending_schema_updates)} schema block(s), "
            f"but no JSON bitstreams found in Preservica."
        )

    results = []
    for group_key, item in pending_schema_updates.items():
        ent_type = item["ent_type"]
        ent_uuid = item["ent_uuid"]
        ent_title = item["ent_title"]
        io_kind = item["io_kind"]
        bs_filenames = item["bs_filenames"]
        schema_tag = item["schema_tag"]
        frag_url = item["frag_url"]
        frag_root = item["frag_root"]
        missing_mfrags = item["missing_mfrags"]

        json_fname, json_data = select_json_for_entity(json_map, bs_filenames)

        resolved_field_updates: Dict[str, str] = {}
        resolved_records_meta: List[Tuple[str, str, str, str]] = []  # (mfrag_arg, mfrag_key, old_val, new_val)

        for mfrag_arg, old_val in missing_mfrags:
            cfg = MFRAG_CONFIG[mfrag_arg]
            field_tag = cfg["field_tag"]
            mfrag_full_key = f"{schema_tag}:{field_tag}"

            if json_data is not None:
                new_val = extract_value_from_json(json_data, mfrag_arg, ami_id, json_fname or "")
            else:
                new_val = ami_id if mfrag_arg == "amiid" else ""

            if not new_val:
                logger.info(
                    f"[{ami_id}] {ent_type} '{ent_title}' ({ent_uuid}): '{mfrag_full_key}' is empty, "
                    f"and JSON ({json_fname or 'None'}) yielded blank value. Leaving blank."
                )
                results.append({
                    "AMI ID": ami_id,
                    "Package UUID": pkg_uuid,
                    "Entity Type": ent_type,
                    "Entity UUID": ent_uuid,
                    "Entity Title": ent_title,
                    "MFrag Arg": mfrag_arg,
                    "MFrag Key": mfrag_full_key,
                    "Action": "SKIPPED_BLANK_JSON_VALUE",
                    "Old Value": old_val,
                    "New Value": "",
                    "Source JSON": json_fname or "",
                    "Fragment URL": frag_url or "NEW_FRAGMENT",
                })
            else:
                resolved_field_updates[field_tag] = new_val
                resolved_records_meta.append((mfrag_arg, mfrag_full_key, old_val, new_val))

        if not resolved_field_updates:
            continue

        sample_cfg = MFRAG_CONFIG[resolved_records_meta[0][0]]
        schema_uri = sample_cfg["namespace"]
        schema_fields = sample_cfg["schema_fields"]
        endpoint = "structural-objects" if ent_type == "SO" else "information-objects"

        if frag_url and frag_root is not None:
            xml_payload = build_updated_fragment_xml_multi(
                frag_root, client.namespaces, schema_uri, resolved_field_updates
            )
            target_url = frag_url
            if dry_run:
                action = "DRY_RUN_PUT"
                logger.info(
                    f"[DRY-RUN] [{ami_id}] Would PUT {resolved_field_updates} "
                    f"on {ent_type} '{ent_title}' ({target_url}) using {json_fname}"
                )
            else:
                ok = client.put_xml(target_url, xml_payload)
                action = "UPDATED_PUT" if ok else "FAILED_PUT"
                logger.info(
                    f"[{action}] [{ami_id}] PUT {resolved_field_updates} "
                    f"on {ent_type} '{ent_title}' ({target_url}) using {json_fname}"
                )
        else:
            xml_payload = build_new_fragment_xml_multi(
                schema_tag,
                schema_uri,
                schema_fields,
                resolved_field_updates,
                json_data,
                ami_id,
                json_fname or "",
                io_kind,
            )
            target_url = f"https://nypl.preservica.com/api/entity/{endpoint}/{ent_uuid}/metadata"
            if dry_run:
                action = "DRY_RUN_POST"
                logger.info(
                    f"[DRY-RUN] [{ami_id}] Would POST new {schema_tag} with {resolved_field_updates} "
                    f"on {ent_type} '{ent_title}' ({target_url}) using {json_fname}"
                )
            else:
                ok = client.post_xml(target_url, xml_payload)
                action = "CREATED_POST" if ok else "FAILED_POST"
                logger.info(
                    f"[{action}] [{ami_id}] New {schema_tag} with {resolved_field_updates} "
                    f"on {ent_type} '{ent_title}' ({target_url}) using {json_fname}"
                )

        for mfrag_arg, mfrag_full_key, old_val, new_val in resolved_records_meta:
            results.append({
                "AMI ID": ami_id,
                "Package UUID": pkg_uuid,
                "Entity Type": ent_type,
                "Entity UUID": ent_uuid,
                "Entity Title": ent_title,
                "MFrag Arg": mfrag_arg,
                "MFrag Key": mfrag_full_key,
                "Action": action,
                "Old Value": old_val,
                "New Value": new_val,
                "Source JSON": json_fname or "",
                "Fragment URL": target_url,
            })

    return results


def resolve_csv_output_path(base_path: Path, package_arg: Optional[str], is_dry_run: bool) -> Path:
    """Resolves the destination CSV file path from either a directory or explicit .csv file path."""
    if base_path.suffix.lower() == ".csv":
        base_path.parent.mkdir(parents=True, exist_ok=True)
        return base_path

    base_path.mkdir(parents=True, exist_ok=True)
    suffix = "dryrun" if is_dry_run else "updated"
    prefix = f"{package_arg}_mfrag" if package_arg else "all_ami_mfrag"
    return base_path / f"{prefix}_{suffix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"


def main():
    args = parse_args()
    is_dry_run = args.dry_run is not None

    target_mfrags = list(dict.fromkeys(args.mfrag)) if args.mfrag else list(MFRAG_CONFIG.keys())
    mfrag_label = ", ".join(target_mfrags) if args.mfrag else "ALL fragments"

    log_dir = args.dry_run.parent if (is_dry_run and args.dry_run.suffix.lower() == ".csv") else (args.dry_run or args.output_dir)
    setup_logger(log_dir)

    client = PreservicaClient(args.credentials, max_threads=args.max_threads)

    if args.parent_uuid:
        parent_uuid = args.parent_uuid
    elif "test" in args.credentials.lower() or "dev" in args.credentials.lower():
        parent_uuid = AMI_PARENT_UUID_DEV
    else:
        parent_uuid = AMI_PARENT_UUID_PROD

    packages_to_process: List[Tuple[str, str]] = []

    if args.package:
        ami_id = args.package
        logger.info(f"Targeting single AMI package: {ami_id} (mfrags: {mfrag_label})")
        pkg_uuid = get_single_ami_uuid(client, ami_id, parent_uuid)

        if not pkg_uuid:
            logger.warning(f"Not found in parent {parent_uuid}. Checking deletion folder...")
            pkg_uuid = get_single_ami_uuid(client, ami_id, DELETION_PARENT_UUID)

        if not pkg_uuid:
            logger.error(f"Package '{ami_id}' could not be located in Preservica.")
            sys.exit(1)

        packages_to_process.append((ami_id, pkg_uuid))
    else:
        logger.info(f"Scanning parent {parent_uuid} for all AMI packages missing [{mfrag_label}]...")
        packages_to_process = fetch_all_ami_packages(client, parent_uuid, max_threads=args.max_threads)

    total_pkgs = len(packages_to_process)
    logger.info(f"Total AMI packages to inspect: {total_pkgs} (Dry-Run: {is_dry_run})")

    all_records: List[dict] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_threads) as executor:
        future_to_pkg = {
            executor.submit(
                process_package_update,
                client,
                title,
                uuid_val,
                target_mfrags,
                is_dry_run,
            ): (title, uuid_val)
            for title, uuid_val in packages_to_process
        }

        completed_count = 0
        for future in concurrent.futures.as_completed(future_to_pkg):
            title, uuid_val = future_to_pkg[future]
            try:
                pkg_records = future.result()
                all_records.extend(pkg_records)
            except Exception as e:
                logger.error(f"Error processing package {title} ({uuid_val}): {e}")

            completed_count += 1
            if completed_count % 25 == 0 or completed_count == total_pkgs:
                logger.info(f"Progress: [{completed_count}/{total_pkgs}] packages inspected.")

    csv_base = args.dry_run if is_dry_run else args.output_dir
    target_csv = resolve_csv_output_path(csv_base, args.package, is_dry_run)

    columns = [
        "AMI ID",
        "Package UUID",
        "Entity Type",
        "Entity UUID",
        "Entity Title",
        "MFrag Arg",
        "MFrag Key",
        "Action",
        "Old Value",
        "New Value",
        "Source JSON",
        "Fragment URL",
    ]

    df = pd.DataFrame(all_records, columns=columns)
    if not df.empty:
        df = df.sort_values(by=["AMI ID", "Entity Type", "Entity Title", "MFrag Key"]).reset_index(drop=True)

    df.to_csv(target_csv, index=False, encoding="utf-8")

    logger.info("Processing complete.")
    logger.info(f"CSV report written to: {target_csv.resolve()}")
    logger.info(f"Total actions recorded: {len(df)}")


if __name__ == "__main__":
    main()