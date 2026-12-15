#!/usr/bin/env bash
# join-audio-batch.sh: find packages on the storage mount that hold part files
# (...pNN...) and run join_audio on each in its own repair-tools container,
# a few at a time.
#
# Each run gets a folder under --runs-dir holding:
#   run.info        what ran (image id, options, host, times)
#   packages.list   the packages that were queued
#   results.jsonl   one JSON line per sequence (from join_audio, or from this script)
#   failures.jsonl  the lines whose status is not a success
#   jobs/           per-package results, and stderr for packages that failed
set -euo pipefail

DEFAULT_IMAGE="repair-tools:0.1.0"
DEFAULT_JOBS=2
DEFAULT_RUNS_DIR="/var/log/repair-tools/join-audio"
LOCK_FILE="/run/lock/join-audio-batch.lock"

# Candidate part files: a pNN code somewhere in the name, audio/MP4 extension.
# join_audio decides what it actually joins; this only picks which packages to
# start a container for. PreservationMasters are never joined, so skip them.
FIND_RE='.*/[^/]*p[0-9][0-9][^/]*\.([Ww][Aa][Vv]|[Ff][Ll][Aa][Cc]|[Mm][Pp]4)'
OK_STATUSES='joined|skipped|dry_run|nothing_to_do'

DOCKER_FLAGS=(--rm --init --network none --read-only --cap-drop ALL
              --security-opt no-new-privileges)

usage() {
    cat <<EOF
Usage: $(basename "$0") --mount DIR [options] [-- extra join_audio options]

Finds every package (the folder holding a bag's data/ folder) under the mount
that contains part files, and runs join_audio on each in a repair-tools
container. Outputs land next to the parts. Safe to re-run: sequences whose
joined file already exists are skipped.

Options:
  --mount DIR         Host path of the storage, mounted at /data (required)
  --scan SUBDIR       Only scan this subfolder of the mount (default: all of it)
  --image IMAGE       Image to run (default: $DEFAULT_IMAGE)
  --jobs N            Packages to process at once (default: $DEFAULT_JOBS)
  --no-sc             Don't join ServiceCopies (join_audio --no-servicecopies)
  --merge-json        Merge part JSON sidecars (join_audio --merge-json)
  --detect-only       Detect overlaps only, write nothing (join_audio --dry-run)
  --runs-dir DIR      Where run records are kept (default: $DEFAULT_RUNS_DIR)
  --skip-mount-check  Don't require --mount to be a mount point (testing only)
  --dry-run           List the packages that would be processed, then stop
  -h, --help          Show this help

Exit codes: 0 every sequence joined or skipped, 1 one or more failed,
            2 bad options, 3 pre-flight check failed.
EOF
}

die() { echo "ERROR: $1" >&2; exit "${2:-3}"; }

json_str() {
    local s=${1//\\/\\\\}
    s=${s//\"/\\\"}
    printf '"%s"' "$s"
}

# A result line for packages this script rejects or whose container never reported.
record() {  # record FILE STATUS EXIT_CODE PACKAGE MESSAGE
    printf '{"timestamp": "%s", "package": %s, "output": null, "location": null, "parts": [], "status": "%s", "exit_code": %s, "message": %s}\n' \
        "$(date --iso-8601=seconds)" "$(json_str "$4")" "$2" "$3" "$(json_str "$5")" >>"$1"
}

statuses() {  # one status per line from a JSON-lines file
    sed -n 's/.*"status": "\([a-z0-9_]*\)".*/\1/p' "$1"
}

# ---------------------------------------------------------------------------
# Worker: called by xargs as "$0 __job [join_audio args...] -- INDEX PACKAGE".
# Needs IMAGE, MOUNT, RUN_DIR and TOTAL from the environment.
# ---------------------------------------------------------------------------
if [[ "${1:-}" == "__job" ]]; then
    shift
    tool_args=()
    while [[ "$1" != "--" ]]; do tool_args+=("$1"); shift; done
    shift
    idx=$1 pkg=$2
    out="$RUN_DIR/jobs/$idx.jsonl"
    err="$RUN_DIR/jobs/$idx.stderr"

    rc=0
    docker run "${DOCKER_FLAGS[@]}" -v "$MOUNT:/data" "$IMAGE" \
        join_audio -p "/data/$pkg" "${tool_args[@]}" >"$out" 2>"$err" || rc=$?

    # join_audio exits 0, 1, 3 or 4 after reporting every sequence. Anything
    # else (no result at all, docker error, out of memory, interrupted) means
    # some sequences may be missing; record that so the package isn't lost.
    if ! grep -q '"status"' "$out" 2>/dev/null || [[ ! " 0 1 3 4 " =~ " $rc " ]]; then
        record "$out" container_failed "$rc" "/data/$pkg" \
            "container exited $rc; results may be incomplete; see jobs/$idx.stderr"
    fi
    if [[ $rc -eq 0 ]]; then rm -f "$err"; fi

    summary=$(statuses "$out" | sort | uniq -c | awk '{printf "%s%s:%s", sep, $2, $1; sep=" "}')
    printf '[%s/%s] %-28s %s\n' "$((10#$idx))" "$TOTAL" "$summary" "$pkg" >&2
    exit 0  # keep xargs going; results are tallied from the job files
fi

# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------
MOUNT="" SCAN="" IMAGE=$DEFAULT_IMAGE JOBS=$DEFAULT_JOBS RUNS_DIR=$DEFAULT_RUNS_DIR
DRY_RUN=0 MOUNT_CHECK=1 TOOL_ARGS=() PASSTHROUGH=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --mount) MOUNT=${2:?}; shift 2 ;;
        --scan) SCAN=${2:?}; shift 2 ;;
        --image) IMAGE=${2:?}; shift 2 ;;
        --jobs) JOBS=${2:?}; shift 2 ;;
        --runs-dir) RUNS_DIR=${2:?}; shift 2 ;;
        --no-sc) TOOL_ARGS+=(--no-servicecopies); shift ;;
        --merge-json) TOOL_ARGS+=(--merge-json); shift ;;
        --detect-only) TOOL_ARGS+=(--dry-run); shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --skip-mount-check) MOUNT_CHECK=0; shift ;;
        -h|--help) usage; exit 0 ;;
        --) shift; PASSTHROUGH=("$@"); break ;;
        *) usage >&2; die "unknown option: $1" 2 ;;
    esac
done
[[ -n "$MOUNT" ]] || { usage >&2; die "--mount is required" 2; }
[[ "$JOBS" =~ ^[1-9][0-9]*$ ]] || die "--jobs must be a positive number" 2
TOOL_ARGS+=("${PASSTHROUGH[@]}")

# ---------------------------------------------------------------------------
# Pre-flight: storage is really mounted, nothing else is running
# ---------------------------------------------------------------------------
MOUNT=$(realpath -e "$MOUNT") || die "mount path not found: $MOUNT"
SCAN=${SCAN#/}; SCAN=${SCAN%/}
[[ -d "$MOUNT/$SCAN" ]] || die "scan folder not found: $MOUNT/$SCAN"
if [[ $MOUNT_CHECK -eq 1 ]] && ! mountpoint -q "$MOUNT"; then
    die "$MOUNT is not a mount point. Is the NFS share mounted? (Refusing to run against an empty folder.)"
fi

if [[ $DRY_RUN -eq 0 ]]; then
    command -v docker >/dev/null || die "docker not found"
    exec 9>"$LOCK_FILE" || die "cannot open lock file $LOCK_FILE"
    flock -n 9 || die "another join-audio-batch run is in progress ($LOCK_FILE)"
fi

# ---------------------------------------------------------------------------
# Find packages: the folder above the first /data/ in each part file's path
# ---------------------------------------------------------------------------
echo "Scanning $MOUNT/${SCAN} ..." >&2
mapfile -d '' PARTS < <(cd "$MOUNT" && find "./$SCAN" -type f \
    -regextype posix-extended -regex "$FIND_RE" \
    -not -ipath '*/PreservationMasters/*' -print0 | sort -z)

declare -A SEEN=()
PACKAGES=()   # relative to the mount
REJECTED=()   # path message ...
for p in "${PARTS[@]}"; do
    p=${p#./}; p=${p#/}
    if [[ "$p" == data/* ]]; then
        pkg="."
    elif [[ "$p" == */data/* ]]; then
        pkg=${p%%/data/*}
    else
        REJECTED+=("$p" "part file is not inside a package's data/ folder")
        continue
    fi
    if [[ -z "${SEEN[$pkg]:-}" ]]; then
        SEEN[$pkg]=1
        PACKAGES+=("$pkg")
    fi
done
N_PACKAGES=${#PACKAGES[@]}
N_REJECTED=$(( ${#REJECTED[@]} / 2 ))
TOTAL=$N_PACKAGES
echo "Found $N_PACKAGES package(s) with part files, $N_REJECTED part file(s) outside any package." >&2

if [[ $DRY_RUN -eq 1 ]]; then
    for pkg in "${PACKAGES[@]}"; do printf 'JOIN  %s\n' "$pkg"; done
    for ((i = 0; i < ${#REJECTED[@]}; i += 2)); do
        printf 'SKIP  %s (%s)\n' "${REJECTED[i]}" "${REJECTED[i+1]}"
    done
    exit 0
fi
[[ $(( N_PACKAGES + N_REJECTED )) -gt 0 ]] || { echo "Nothing to do." >&2; exit 0; }

docker image inspect "$IMAGE" >/dev/null 2>&1 || die "image $IMAGE not found; build it first"
# The container (running as nobody) must be able to write next to the parts.
docker run "${DOCKER_FLAGS[@]}" -v "$MOUNT:/data" "$IMAGE" sh -c \
    'f="/data/$1/.join-audio-batch-writetest.$$"; touch "$f" && rm -f "$f"' sh "$SCAN" \
    || die "container cannot write to $MOUNT/$SCAN (check NFS export and ownership)"

# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------
RUN_DIR="$RUNS_DIR/$(date +%Y%m%dT%H%M%S)"
mkdir -p "$RUN_DIR/jobs" || die "cannot create $RUN_DIR"
{
    echo "started:  $(date --iso-8601=seconds)"
    echo "host:     $(hostname)"
    echo "user:     $(id -un)"
    echo "image:    $IMAGE ($(docker image inspect --format '{{.Id}}' "$IMAGE"))"
    echo "mount:    $MOUNT -> /data"
    echo "scan:     ${SCAN:-(all)}"
    echo "jobs:     $JOBS"
    echo "args:     ${TOOL_ARGS[*]}"
    echo "packages: $N_PACKAGES (+ $N_REJECTED stray part files)"
} >"$RUN_DIR/run.info"
echo "Run folder: $RUN_DIR" >&2

if [[ $N_REJECTED -gt 0 ]]; then
    for ((i = 0; i < ${#REJECTED[@]}; i += 2)); do
        record "$RUN_DIR/jobs/000000.jsonl" not_in_package 3 "/data/${REJECTED[i]}" "${REJECTED[i+1]}"
    done
fi
: >"$RUN_DIR/packages.list"
idx=0
for pkg in "${PACKAGES[@]}"; do
    idx=$((idx + 1))
    printf '%06d\0%s\0' "$idx" "$pkg" >>"$RUN_DIR/packages.list"
done

INTERRUPTED=0
trap 'INTERRUPTED=1' INT TERM
export IMAGE MOUNT RUN_DIR TOTAL
xargs -0 -n 2 -P "$JOBS" "$(realpath "$0")" __job "${TOOL_ARGS[@]}" -- \
    <"$RUN_DIR/packages.list" || true
trap - INT TERM

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
shopt -s nullglob
job_files=("$RUN_DIR"/jobs/*.jsonl)
cat /dev/null "${job_files[@]}" >"$RUN_DIR/results.jsonl"
grep -v -E "\"status\": \"($OK_STATUSES)\"" "$RUN_DIR/results.jsonl" \
    >"$RUN_DIR/failures.jsonl" || true
echo "finished: $(date --iso-8601=seconds)" >>"$RUN_DIR/run.info"

N_DONE=0
for f in "${job_files[@]}"; do [[ "$f" == */000000.jsonl ]] || N_DONE=$((N_DONE + 1)); done
N_FAILED=$(wc -l <"$RUN_DIR/failures.jsonl")
{
    echo
    echo "==== Summary ($N_DONE of $TOTAL packages recorded) ===="
    statuses "$RUN_DIR/results.jsonl" | sort | uniq -c | sort -rn
    if [[ $INTERRUPTED -eq 1 ]]; then
        echo "INTERRUPTED: re-run the same command to finish (joined sequences are skipped)."
    fi
    echo "Results:  $RUN_DIR/results.jsonl"
    if [[ $N_FAILED -gt 0 ]]; then echo "Failures: $RUN_DIR/failures.jsonl"; fi
} >&2

if [[ $N_FAILED -gt 0 || $INTERRUPTED -eq 1 || $N_DONE -lt $TOTAL ]]; then
    exit 1
fi
exit 0
