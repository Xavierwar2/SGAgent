#!/usr/bin/env bash
# SGAgent Multi-SWE-bench launcher. Credentials come from the environment or .env.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SGAGENT_ROOT="${SGAGENT_ROOT:-$SCRIPT_DIR}"
MULTI_SWE_ROOT="${MULTI_SWE_ROOT:-/root/multi-swe-bench}"
dataset="${DATASET_PATH:-$MULTI_SWE_ROOT/data/js/iamkun__dayjs_dataset.jsonl}"
test_bed="${TEST_BED:-/root/MA2R/repo/iamkun/dayjs}"
default_repo_path="${REPO_PATH:-/root/MA2R/repo/iamkun/dayjs}"
repo_path=""
model="${OPENAI_MODEL:-gpt-6.1-sol}"
disable_kg="${DISABLE_KG:-false}"
instance=""
test_cases="/root/Ref/SGAgent/dataset/test_cases/test_cases_sgagent_failed_dayjs_20261207.jsonl"
round="${ROUND:-}"
output="${OUTPUT_JSONL:-/root/multi-swe-bench/data/js/patches/sgagent_dayjs_failed_gpt-6.1-sol_20261207_v1.jsonl}"
dry_run=false
rerun_existing="${RERUN_EXISTING:-false}"
python_bin="${PYTHON_BIN:-}"

usage() {
  cat <<'EOF'
Usage: bash run_multi_swe_bench.sh [options]

Defaults: all configured dataset instances, gpt-6.1-sol, knowledge graph enabled.
Existing output JSONL is resumed automatically by task ID.
Repositories must already exist; this script does not clone or clean them.

  --dataset PATH       Multi-SWE-bench JSONL dataset
  --test-bed DIR       Repository parent directory (Day.js: .../sveltejs)
  --repo-path DIR      Exact repository path, for --instance only
  --instance ID        Run one instance, e.g. sveltejs__sveltejs-2532
  --test-cases PATH    Filter batch using an instance list
  --model NAME        Model ID sent to the API
  --disable-kg         Use file search without the knowledge graph
  --enable-kg          Enable the knowledge graph (default)
  --round NAME        Log directory name (default includes timestamp)
  --output PATH       Prediction JSONL (existing nonempty predictions are skipped)
  --rerun-existing    Regenerate completed tasks and replace their predictions
  --python PATH       Use this Python instead of uv run
  --dry-run           Print configuration without running Python
  -h, --help          Show help

API: OPENAI_API_KEY and OPENAI_BASE_URL in the environment or SGAgent .env.
Environment defaults: DATASET_PATH, TEST_BED, REPO_PATH, OPENAI_MODEL,
DISABLE_KG, ROUND, OUTPUT_JSONL, PYTHON_BIN, SGAGENT_ROOT, MULTI_SWE_ROOT.
EOF
}

fail() { echo "Error: $*" >&2; exit 1; }
need_value() { [[ $# -ge 2 && -n "$2" ]] || fail "$1 requires a value"; }

while (($#)); do
  case "$1" in
    --dataset) need_value "$@"; dataset="$2"; shift 2 ;;
    --test-bed) need_value "$@"; test_bed="$2"; shift 2 ;;
    --repo-path) need_value "$@"; repo_path="$2"; shift 2 ;;
    --instance) need_value "$@"; instance="$2"; shift 2 ;;
    --test-cases) need_value "$@"; test_cases="$2"; shift 2 ;;
    --model) need_value "$@"; model="$2"; shift 2 ;;
    --round) need_value "$@"; round="$2"; shift 2 ;;
    --output) need_value "$@"; output="$2"; shift 2 ;;
    --python) need_value "$@"; python_bin="$2"; shift 2 ;;
    --disable-kg) disable_kg=true; shift ;;
    --enable-kg) disable_kg=false; shift ;;
    --rerun-existing) rerun_existing=true; shift ;;
    --dry-run) dry_run=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) fail "Unknown option: $1" ;;
  esac
done

# Only single-instance runs use the inherited/default exact repository path.
# Batch runs resolve each repository from DATASET_PATH and TEST_BED.
if [[ -n "$instance" && -z "$repo_path" ]]; then
  repo_path="$default_repo_path"
fi

[[ -z "$instance" || -z "$test_cases" ]] || fail 'Choose --instance or --test-cases'
[[ -z "$repo_path" || -n "$instance" ]] || fail '--repo-path requires --instance; use --test-bed for batches'
[[ "$disable_kg" == true || "$disable_kg" == false ]] || fail 'DISABLE_KG must be true or false'
[[ -f "$dataset" ]] || fail "Dataset not found: $dataset"
[[ -z "$test_cases" || -f "$test_cases" ]] || fail "Test case list not found: $test_cases"
[[ -f "$SGAGENT_ROOT/main.py" && -f "$SGAGENT_ROOT/run_batch.py" ]] || fail "Invalid SGAGENT_ROOT: $SGAGENT_ROOT"
if [[ -n "$repo_path" ]]; then
  [[ -d "$repo_path" ]] || fail "Repository not found: $repo_path"
else
  [[ -d "$test_bed" ]] || fail "Repository parent not found: $test_bed (clone the target repository first)"
fi

# Resolve user paths before changing directory; preserve spaces in arguments.
absolute_path() {
  if [[ "$1" == /* ]]; then printf '%s\n' "$1"; else printf '%s/%s\n' "$PWD" "$1"; fi
}
dataset="$(absolute_path "$dataset")"
test_bed="$(absolute_path "$test_bed")"
[[ -z "$repo_path" ]] || repo_path="$(absolute_path "$repo_path")"
[[ -z "$test_cases" ]] || test_cases="$(absolute_path "$test_cases")"
if [[ -z "$round" ]]; then
  dataset_name="$(basename -- "$dataset" .jsonl)"
  model_name="${model//\//_}"
  round="${dataset_name}_${model_name}_$(date +%Y%m%d_%H%M%S)_$$"
fi
[[ "$round" != */* && "$round" != . && "$round" != .. ]] || fail '--round must be a directory name, without slashes'
output="${output:-$MULTI_SWE_ROOT/data/js/patches/sgagent_${round}.jsonl}"
output="$(absolute_path "$output")"
[[ ! -e "$output" || -f "$output" ]] || fail "Output is not a regular file: $output"

export DATASET_PATH="$dataset" TEST_BED="$test_bed" REPO_PATH="$repo_path"
export OPENAI_MODEL="$model" DISABLE_KG="$disable_kg" ROUND="$round" OUTPUT_JSONL="$output"
export INSTANCE_ID="$instance" TEST_CASES_PATH="$test_cases" PROJECT_NAME=''
export RERUN_EXISTING="$rerun_existing"

entry=run_batch.py
[[ -z "$instance" ]] || entry=main.py
if [[ -n "$python_bin" ]]; then
  [[ "$python_bin" != */* ]] || python_bin="$(absolute_path "$python_bin")"
  command=("$python_bin" "$entry")
else
  command=(uv run "$entry")
fi

printf 'Model: %s\nDataset: %s\nRepository parent: %s\nRepository override: %s\nInstance: %s\nTest cases: %s\nDisable KG: %s\nRound: %s\nOutput: %s\n' \
  "$model" "$dataset" "$test_bed" "${repo_path:-(auto)}" "${instance:-(batch)}" "${test_cases:-(all)}" "$disable_kg" "$round" "$output"
printf 'Command:'; printf ' %q' "${command[@]}"; printf '\n'
if "$dry_run"; then exit 0; fi
command -v "${command[0]}" >/dev/null || fail "Runner not found: ${command[0]}; install uv or pass --python"
mkdir -p -- "$(dirname -- "$output")"
cd -- "$SGAGENT_ROOT"
exec "${command[@]}"