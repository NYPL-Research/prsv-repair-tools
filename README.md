# Repair Tools

A CLI toolkit for auditing, repairing, and managing digital preservation packages for Preservica ingest workflows.

## Overview

This project provides a collection of scripts organized around common package management tasks: checking integrity, cleaning up bag structures, moving packages between locations, transcoding media, and generating checksums and manifests.

Scripts are designed to be run individually from the command line.

## Installation

Requires [Poetry](https://python-poetry.org/) for dependency management.

```bash
git clone <repo_url>
cd repair-tools
poetry install
```

## Features

### Package Auditing
- Check package sizes against a configurable threshold
- Identify and resolve duplicate packages in Preservica by comparing checksums and ingest dates

### Package Repair & Cleanup
- Correct malformed bag structures
- Delete empty folders, zero-byte files, and hidden system files
- Flatten nested media directories
- Remove transient folders from Preservica after ingest is confirmed

### Bag Construction
- Create standard bag directory structures
- Build symlink-based bags pointing to source assets (avoiding duplication)
- Generate and update `manifest-md5.txt` files
- Expand Excel-based package manifests into bag structures with sidecar JSON

### Media Processing
- Generate MD5 checksums for files within a package's data directories
- Transcode media files (WAV → FLAC, MOV → MKV) with lossless verification
- Download or transcode service copy MP4s from S3 or local sources

### Preservica Workflows
- Move packages between folders in Preservica by title
- Delete structural objects from Preservica

## Project Structure

```
repair_tools/
├── utils/           # Shared utilities (logging, CLI parsing, file ops, API helpers)
├── path_tools/      # Path and index searching helpers
└── *.py             # Individual CLI scripts
```

## Usage

Each script supports `--help` for available arguments:

```bash
poetry run <script-name> --help
```

> [!NOTE]
> Some scripts require a `credentials.ini` file with Preservica API credentials configured before use.

## Docker

One image holds the whole package; every script listed under `[tool.poetry.scripts]` is on `PATH`, so the first argument picks the tool. Currently only `join_audio` is set up for container and batch use (see below).

```bash
docker build -t repair-tools:0.1.0 .
# Mount the storage at /data; give paths inside the container.
docker run --rm -v /mnt/storage:/data repair-tools:0.1.0 \
    join_audio -p /data/coll/123456 >> results.jsonl
```

- The image runs as `nobody:nogroup` (65534:65534) to match the ownership of the NFS share. Override with `--user UID:GID` if needed.
- `ffmpeg`/`ffprobe` are included for MP4 service copies.
- No credentials are baked in: `.dockerignore` excludes `*.ini` and token files. Tools that need Preservica credentials are not containerized yet.

### Running the other tools unattended

None of the tools below wait for input, so they run the same way in a terminal, a script or a container. Each one exits **0** when everything worked (or there was nothing to do), **1** when something failed (details on stderr and in the log), and **2** for bad arguments.

| Tool | Changes files? | Preview / apply |
|---|---|---|
| `delete_0byte`, `delete_empty_folders` | deletes | lists by default; `--yes` deletes |
| `delete_hidden_files` | deletes | deletes; `--dry-run` lists |
| `flatten_er`, `flatten_media_dir`, `correct_double_bag`, `rename_sc` | moves, renames, deletes | `--dry-run` reports |
| `move_dd_collection` | moves (rsync) | `--dry-run` reports |
| `mix_streams`, `transcode_media` | writes media | `mix_streams --dry-run`; both write via `.partial` files |
| `create_manifest`, `create_bag_structure`, `expand_excelbags`, `directory_indexer` | writes | `expand_excelbags --debug` |
| `verify_transcode` | only with `--delete-invalid` | |
| `get_md5`, `check_size`, `search_index` | no | |

- `check_size` also uses **1** for "bags over the limit" and **3** for "some folders could not be read, so sizes may be too low".
- Files these tools write (media, manifests, JSON, indexes) go to a temp name first and are renamed into place, so an interrupted run never leaves a half-written file at the real name.
- In the container, give paths under `/data` and pass a writable log folder where a tool keeps logs (`--logpath`, `--log_path`, `--log-dir`); the container user has no home folder.

```bash
docker run --rm -v /mnt/storage:/data repair-tools:0.1.0 delete_0byte --directory /data/coll          # list
docker run --rm -v /mnt/storage:/data repair-tools:0.1.0 delete_0byte --directory /data/coll --yes    # delete
```

Tools that need Preservica or AWS credentials, and the `prsv_webhook` / `prsv_polling` services, are not set up for the container yet.

### join_audio in batch: exit codes and result lines

`join_audio` prints **one JSON line per sequence on stdout** (package, output, parts, status, seams, QC results). Logs go to stderr. A package with nothing to join gets one `nothing_to_do` line.

| Exit code | Status | Meaning | Action |
|---|---|---|---|
| 0 | `joined` / `skipped` / `dry_run` / `nothing_to_do` | Joined, already joined, detection only, or no part files | none |
| 1 | `error` | Unexpected failure (I/O, disk full, bug) | investigate, retry |
| 2 | — | Bad command-line arguments | fix the command |
| 3 | `bad_input` | Package missing; parts missing, non-contiguous, single, unreadable, or sample rate/channel mismatch | fix inputs |
| 4 | `qc_failed` / `needs_review` | Join failed validation and was saved as `_QCFAIL`, or a `_QCFAIL` from an earlier run awaits review | human review |
| 143 | — | Stopped by SIGTERM (`docker stop`); partial files cleaned up | retry |

With several sequences, the worst outcome sets the exit code (1, then 4, then 3).

- Joins are written to a hidden `.<name>.partial.<ext>` file and renamed into place only after validation, so an interrupted run never leaves a file that looks finished.
- A sequence whose joined file (or `_QCFAIL` file) already exists is not re-joined. To retry a `_QCFAIL`, review it and delete it.

## Batch runs on the VM

`scripts/join-audio-batch.sh` finds every package (the folder holding a bag's `data/` folder) under the storage mount that contains `pNN` part files outside `PreservationMasters`, and runs `join_audio` on each in its own container (no network, read-only filesystem, no Linux capabilities).

```bash
sudo mkdir -p /var/log/repair-tools/join-audio && sudo chown "$USER" /var/log/repair-tools/join-audio   # once
scripts/join-audio-batch.sh --mount /mnt/storage --dry-run                # list packages
scripts/join-audio-batch.sh --mount /mnt/storage --jobs 3                 # run
scripts/join-audio-batch.sh --mount /mnt/storage --scan coll --merge-json # one subfolder, merge JSON
scripts/join-audio-batch.sh --mount /mnt/storage --detect-only            # overlaps only, write nothing
scripts/join-audio-batch.sh --mount /mnt/storage -- --min-corr 0.8        # pass other join_audio options
```

- Refuses to run if `--mount` is not a mount point, or if the container cannot write there.
- Only one run at a time (lock file in `/run/lock`).
- Safe to re-run after a failure or interruption: joined sequences are skipped.
- Nothing is dropped silently: part files outside a package are recorded as `not_in_package`, and a container that exits without reporting every sequence is recorded as `container_failed`.
- Each run writes `/var/log/repair-tools/join-audio/<timestamp>/` with `run.info`, `results.jsonl`, `failures.jsonl`, and stderr for any package that failed. Each package also keeps its `*_joinaudiolog_*.log` audit table next to the joined files.
- Exit code: 0 if every sequence joined or skipped, 1 if any failed, 2 bad options, 3 pre-flight failure.
