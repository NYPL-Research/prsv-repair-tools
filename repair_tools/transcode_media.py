"""Losslessly transcode WAV -> FLAC and MOV -> MKV (FFV1) in EditMasters or
PreservationMasters, verify with framemd5, then delete the source.

The source's checksum is checked against manifest-md5.txt first. Output is
written to a hidden .<name>.partial<ext> file and renamed into place only
after the lossless check passes, so an interrupted run never leaves a file
that looks finished, and the source is deleted only after that.

Exit codes: 0 every file transcoded (or nothing to do), 1 a file failed,
2 bad arguments.
"""
import argparse
import signal
import subprocess
import logging
import re
import os
import sys
import hashlib
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from tqdm import tqdm
from repair_tools.utils.cli import Parser
from repair_tools.utils.file_utils import find_package_files

# logging handler to play nice with tqdm
class TqdmLoggingHandler(logging.Handler):
    def emit(self, record):
        try:
            msg = self.format(record)
            tqdm.write(msg)
            self.flush()
        except Exception:
            self.handleError(record)

log_handler = TqdmLoggingHandler()
log_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s', datefmt='%Y-%m-%d %H:%M:%S'))

logger = logging.getLogger(__name__)
logger.addHandler(log_handler)
logger.setLevel(logging.INFO)
logger.propagate = False

TRANSCODERS = {
    'wav': {
        'command_base': ['flac', '--keep-foreign-metadata', '--best', '--preserve-modtime', '--verify'],
        'input_ext': '.wav',
        'output_ext': '.flac',
        'output_flag': '-o',
        'find_pattern': '*.wav',
        'delete_source': True
    },
    'mov': {
        'command_base': ['ffmpeg', '-nostdin', '-y', '-i'],
        'input_ext': '.mov',
        'output_ext': '.mkv',
        'find_pattern': '*.[mM][oO][vV]',
        'delete_source': True,
        'extra_args': ['-map', '0', '-c:v', 'ffv1', '-level', '3', '-g', '1', '-c:a', 'flac'],
        'validate_output': True  # Check if size > 0
    }
}

def parse_args() -> argparse.Namespace:
    parser = Parser()
    parser.add_package()
    parser.add_packagedirectory()
    parser.add_argument(
        '--type',
        choices=['wav', 'mov'],
        help='Optional. Restrict transcoding to a specific file type (wav or mov).'
    )

    parser.add_argument(
        '--all',
        action='store_true',
        help='Optional. Transcode files in both EditMasters and PreservationMasters.'
    )
    
    return parser.parse_args()

def parse_manifest(pkg_path: Path) -> dict:
    """Reads bag manifests into a dictionary mapping resolved paths to (algorithm, hash)."""
    manifest_data = {}
    for manifest_name in ['manifest-md5.txt']:
        manifest_path = pkg_path / manifest_name
        if manifest_path.exists():
            hash_algo = 'md5' if 'md5' in manifest_name else 'sha256'
            try:
                with open(manifest_path, 'r', encoding='utf-8') as f:
                    for line in f:
                        parts = line.strip().split(maxsplit=1)
                        if len(parts) == 2:
                            file_hash, file_rel_path = parts
                            file_rel_path = file_rel_path.lstrip('*')
                            full_path = (pkg_path / file_rel_path).resolve()
                            manifest_data[full_path] = (hash_algo, file_hash.lower())
            except Exception as e:
                logger.error(f"Failed to read manifest {manifest_path.name}: {e}")
    return manifest_data

def verify_file_checksum(file_path: Path, manifest_data: dict) -> bool: # gemini written, double check
    """Hashes the file and compares it against the manifest data."""
    resolved_path = file_path.resolve()
    if resolved_path not in manifest_data:
        logger.warning(f"File not found in manifest, skipping pre-validation: {file_path.name}")
        return True 
        
    algo, expected_hash = manifest_data[resolved_path]
    hasher = hashlib.md5() if algo == 'md5' else hashlib.sha256()
    
    logger.info(f"Validating {algo.upper()} checksum for {file_path}...")
    try:
        with open(file_path, 'rb') as f:
            for chunk in iter(lambda: f.read(4096 * 1024), b""):
                hasher.update(chunk)
        actual_hash = hasher.hexdigest().lower()
        
        if actual_hash == expected_hash:
            return True
        else:
            logger.error(f"Checksum mismatch for {file_path.name}. Expected: {expected_hash}, Got: {actual_hash}")
            return False
    except Exception as e:
        logger.error(f"Error reading file for checksum {file_path.name}: {e}")
        return False

def partial_path_for(output_file: Path) -> Path:
    """Hidden temp name next to the output; keeps the extension so flac/ffmpeg pick the format."""
    return output_file.with_name(f".{output_file.stem}.partial{output_file.suffix}")


def exit_on_sigterm(signum, frame):
    # docker stop sends SIGTERM; raising lets the finally blocks remove partial files
    raise SystemExit(128 + signum)


def transcode_single_file(input_file: Path, output_file: Path, config: dict) -> bool:
    command = config['command_base'] + [str(input_file)]
    
    if 'extra_args' in config:
        command += config['extra_args']
        
    if 'output_flag' in config:
        command += [config['output_flag'], str(output_file)]
    else:
        command += [str(output_file)]
    
    try:
        subprocess.run(command, capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL)
        
        if config.get('validate_output'):
            if not (output_file.exists() and output_file.stat().st_size > 0):
                logger.error(f"Transcoding returned success but output file {output_file.name} is missing or 0 bytes.")
                return False
        
        return True
    except subprocess.CalledProcessError as e:
        logger.error(f"Transcoding failed for {input_file.name}: {e.stderr}")
        return False
    except OSError as e:
        logger.error(f"Could not run {command[0]} for {input_file.name}: {e}")
        return False

def stream_types(file_path: Path) -> set:
    """Codec types present in the file, e.g. {'audio', 'video'}."""
    cmd = ['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', str(file_path)]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL)
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}

def decoded_audio_md5(file_path: Path) -> str:
    """MD5 of all decoded audio, as 32-bit PCM so no bits are dropped."""
    cmd = [
        'ffmpeg', '-nostdin', '-v', 'error', '-i', str(file_path),
        '-map', '0:a', '-c:a', 'pcm_s32le', '-f', 'md5', '-',
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL)
    return result.stdout.strip()

def video_frame_hashes(file_path: Path) -> list:
    """Per-frame MD5s of the decoded video streams (no timestamps, which depend on the container)."""
    cmd = [
        'ffmpeg', '-nostdin', '-v', 'error', '-i', str(file_path),
        '-map', '0:v', '-f', 'framemd5', '-',
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL)
    return [
        (line.split(",")[0].strip(), line.rsplit(",", 1)[-1].strip())  # (stream index, frame hash)
        for line in result.stdout.splitlines()
        if line and not line.startswith("#")
    ]

def verify_lossless(input_file: Path, output_file: Path) -> bool:
    """Verifies lossless integrity between source and output.

    Audio is compared as one MD5 over the whole decoded stream; video as
    per-frame MD5s. framemd5 over all streams can't be used for audio:
    it hashes each packet, and WAV/MOV PCM and FLAC split the same audio
    into different packet sizes, so it never matches.
    """
    logger.info(f"Validating lossless integrity for {output_file.name}...")

    # (an optional -map that matches nothing makes ffmpeg fall back to its
    # default streams, so map only the types each file really has)
    src_types, dst_types = stream_types(input_file), stream_types(output_file)
    src_types &= {"audio", "video"}
    if not src_types:
        logger.error(f"No audio or video stream in {input_file.name}; can't verify")
        return False
    if src_types != dst_types & {"audio", "video"}:
        logger.error(f"Stream types differ: {input_file.name} {sorted(src_types)} vs {output_file.name} {sorted(dst_types)}")
        return False

    if "audio" in src_types:
        src_audio, dst_audio = decoded_audio_md5(input_file), decoded_audio_md5(output_file)
        if not src_audio or src_audio != dst_audio:
            logger.error(f"Decoded audio differs: {input_file.name} {src_audio} vs {output_file.name} {dst_audio}")
            return False

    if "video" in src_types:
        src_video, dst_video = video_frame_hashes(input_file), video_frame_hashes(output_file)
        if not src_video or src_video != dst_video:
            logger.error(f"Video frames differ between {input_file.name} and {output_file.name}")
            return False
    return True

def process_file_worker(input_file: Path, config: dict, manifest_data: dict) -> tuple[Path, bool]:
    output_file = input_file.with_suffix(config['output_ext'])
    
    if output_file.exists():
        logger.info(f"Output file already exists, validating: {output_file.name}")
        if verify_lossless(input_file, output_file):
            logger.info(f"Existing file passed verification: {output_file.name}")
            if config.get('delete_source') and input_file.exists():
                input_file.unlink()
                logger.info(f"Deleted source: {input_file.name}")
            return output_file, True
        else:
            logger.warning(f"Existing file failed verification. Deleting and re-transcoding: {output_file.name}")
            output_file.unlink()
            
    if not verify_file_checksum(input_file, manifest_data):
        logger.error(f"Aborting transcode for {input_file.name} due to checksum failure.")
        return output_file, False
        
    # transcode to a partial file; it gets its final name only once verified
    logger.info(f"Transcoding {input_file} to {output_file}")
    partial_file = partial_path_for(output_file)
    try:
        success = transcode_single_file(input_file, partial_file, config)
        if not success:
            logger.error(f"Failed to transcode: {input_file.name}")
            return output_file, False

        if not verify_lossless(input_file, partial_file):
            logger.error(f"Lossless verification FAILED. Streams do not match for: {input_file.name}")
            return output_file, False

        os.replace(partial_file, output_file)
        logger.info(f"Lossless verification passed for: {output_file.name}")
    finally:
        partial_file.unlink(missing_ok=True)

    if config.get('delete_source') and input_file.exists():
        input_file.unlink()
        logger.info(f"Deleted source: {input_file.name}")
    return output_file, True

def run_transcoding(args: argparse.Namespace, type_filter: str = None) -> int:
    """Returns an exit code: 0 all transcoded or nothing to do, 1 failures, 2 nothing usable given."""
    if getattr(args, 'packages', None) is None:
        logger.warning("No package or directory provided. Please use --package or --directory.")
        return 2

    dir_pattern = re.compile(r"^\d{6}$")
    potential_packages = set()

    for p in args.packages:
        if dir_pattern.match(p.name):
            potential_packages.add(p)
        elif p.is_dir():
            for child in p.iterdir():
                if child.is_dir() and dir_pattern.match(child.name):
                    potential_packages.add(child)

    valid_packages = sorted(list(potential_packages))

    if not valid_packages:
        logger.warning("No valid package directories (matching 6 digits) found to process.")
        return 2

    logger.info(f"Found {len(valid_packages)} valid package(s) to process. Scanning for files...")

    active_types = [type_filter] if type_filter else ([args.type] if args.type else TRANSCODERS.keys())
    
    all_tasks = []
    for pkg in tqdm(valid_packages, desc="Scanning packages", unit="pkg", disable=len(valid_packages) < 5):
        manifest_data = parse_manifest(pkg)
        
        if getattr(args, 'all', False):
            possible_folders = ['EditMasters', 'PreservationMasters']
            target_folders = [
                folder for folder in possible_folders 
                if (pkg / folder).exists() or (pkg / 'data' / folder).exists()
            ]
            
            if not target_folders:
                logger.warning(f"EditMasters and PreservationMasters not found for {pkg.name}")
                continue
                
        else:
            edit_masters_path = pkg / 'data' / 'EditMasters'
            if edit_masters_path.exists() and edit_masters_path.is_dir():
                target_folders = ['EditMasters']
            else:
                target_folders = ['PreservationMasters']

        for t in active_types:
            config = TRANSCODERS[t]
            files = find_package_files(
                pkg, 
                folders=target_folders, 
                valid_exts={config['input_ext']}
            )
            for f in files:
                all_tasks.append((f, config, manifest_data))
    if not all_tasks:
        logger.info("No files found to transcode in any of the provided packages.")
        return 0

    workers = 1 # os.cpu_count() or 4
    logger.info(f"Initiating batch transcoding for {len(all_tasks)} files using {workers} workers.")

    success_count = 0
    failure_count = 0

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(process_file_worker, f, cfg, manifest): f for f, cfg, manifest in all_tasks}
        with tqdm(total=len(futures), desc="Transcoding files", unit="file") as pbar:
            for future in as_completed(futures):
                input_file = futures[future]
                try:
                    _, success = future.result()
                    if success:
                        success_count += 1
                    else:
                        failure_count += 1
                except Exception as e:
                    logger.error(f"Exception raised while processing {input_file.name}: {e}")
                    failure_count += 1
                pbar.update(1)

    logger.info(f"Processing completed: {success_count} successful, {failure_count} failed.")
    return 1 if failure_count else 0

def main() -> int:
    signal.signal(signal.SIGTERM, exit_on_sigterm)
    args = parse_args()
    
    type_filter = None
    cmd_name = Path(sys.argv[0]).name
    if 'wav_to_flac' in cmd_name:
        type_filter = 'wav'
    elif 'mov_to_mkv' in cmd_name:
        type_filter = 'mov'
        
    return run_transcoding(args, type_filter=type_filter)

if __name__ == '__main__':
    sys.exit(main())