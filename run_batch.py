#!/usr/bin/env python3
"""
Batch runner script that executes main.py for each instance in pending.txt
"""

import os
import json
import re
import subprocess
import sys
from pathlib import Path

from settings import settings
from utils.predictions import completed_instance_ids
from utils.dataset_loader import get_repo_name, load_instances, normalize_instance_id, resolve_repo_path


def _get_project_name_by_instance_id(id):
    return id.split("__")[0]


def extract_base_package(name: str) -> str:
    mapping = {
        "astropy": "astropy",
        "matplotlib": "matplotlib",
        "mwaskom": "seaborn",
        "pallets": "flask",
        "psf": "requests",
        "pydata": "xarray",
        "sphinx-doc": "sphinx",
        "scikit-learn": "scikit-learn",
        "pytest-dev": "pytest",
        "pylint-dev": "pylint",
        "django": "django",
        "sympy": "sympy"
    }
    return mapping.get(name)


def _normalize_test_case_id(line: str) -> str:
    value = line.strip()
    if not value:
        return ""

    if value.startswith("{"):
        return normalize_instance_id(json.loads(value))

    if "__" in value:
        return value

    match = re.match(r"^(?P<org>[^/]+)/(?P<repo>[^:]+):pr-(?P<number>\d+)$", value)
    if match:
        return f"{match.group('org')}__{match.group('repo')}-{match.group('number')}"

    return value


def load_test_case_ids(path: str | Path) -> list[str]:
    seen = set()
    ids = []
    with Path(path).expanduser().open("r", encoding="utf-8") as f:
        for line in f:
            instance_id = _normalize_test_case_id(line)
            if instance_id and instance_id not in seen:
                seen.add(instance_id)
                ids.append(instance_id)
    return ids


def main():
    dataset_path = os.environ.get("DATASET_PATH") or settings.DATASET_PATH
    test_cases_path = os.environ.get("TEST_CASES_PATH") or settings.TEST_CASES_PATH
    dataset_items = {}
    if dataset_path:
        loaded = load_instances(dataset_path)
        dataset_items = {normalize_instance_id(item): item for item in loaded}
        instances = list(dataset_items)
    else:
        pending_file = Path("pending.txt")
        if not pending_file.exists():
            print("Error: pending.txt not found")
            sys.exit(1)

        with open(pending_file, 'r') as f:
            instances = [line.strip() for line in f if line.strip()]

    if test_cases_path:
        filter_ids = load_test_case_ids(test_cases_path)
        available = set(instances)
        instances = [instance_id for instance_id in filter_ids if instance_id in available]
        missing = [instance_id for instance_id in filter_ids if instance_id not in available]
        print(f"Filtered by TEST_CASES_PATH={test_cases_path}: {len(instances)} matched")
        if missing:
            preview = ", ".join(missing[:10])
            suffix = f", ... and {len(missing) - 10} more" if len(missing) > 10 else ""
            print(f"Warning: {len(missing)} test case ids were not found in the dataset/pending list: {preview}{suffix}")

    single_requested = len(instances) == 1
    completed_by_output = {}
    pending = []
    for instance_id in instances:
        item = dataset_items.get(instance_id)
        output_path = os.environ.get("OUTPUT_JSONL") or settings.OUTPUT_JSONL
        if not output_path and item:
            round_name = os.environ.get("ROUND") or settings.ROUND
            output_path = Path(__file__).parent / "logs" / round_name / f"{get_repo_name(item)}_generated.jsonl"
        if output_path and not settings.RERUN_EXISTING:
            output_path = Path(output_path).expanduser().resolve()
            if output_path not in completed_by_output:
                completed_by_output[output_path] = completed_instance_ids(output_path)
            if instance_id in completed_by_output[output_path]:
                print(f"SKIP Already generated patch for {instance_id}: {output_path}")
                continue
        pending.append(instance_id)
    print(f"Resume: {len(instances) - len(pending)} completed; {len(pending)} remaining")
    instances = pending
    print(f"Found {len(instances)} instances to process")

    for i, instance_id in enumerate(instances, 1):
        item = dataset_items.get(instance_id)
        project_name = get_repo_name(item) if item else _get_project_name_by_instance_id(instance_id)
        base_package = project_name if item else extract_base_package(project_name)
        repo_path = resolve_repo_path(
            item,
            dataset_path or None,
            (os.environ.get("REPO_PATH") or settings.REPO_PATH) if single_requested else None,
            os.environ.get("TEST_BED") or settings.TEST_BED or None,
            base_package,
        ) if item else None

        print(f"\n[{i}/{len(instances)}] Processing: {instance_id}")
        print(f"Project: {project_name} -> Package: {base_package}")
        if repo_path:
            print(f"Repo path: {repo_path}")

        # Set environment variables
        env = os.environ.copy()
        if dataset_path:
            env['DATASET_PATH'] = str(dataset_path)
        env.setdefault('ROUND', settings.ROUND)
        env['INSTANCE_ID'] = instance_id
        env['PROJECT_NAME'] = base_package
        if repo_path:
            env['REPO_PATH'] = str(repo_path)
        if settings.OUTPUT_JSONL and not env.get('OUTPUT_JSONL'):
            env['OUTPUT_JSONL'] = settings.OUTPUT_JSONL
        if item and not env.get('OUTPUT_JSONL'):
            round_name = env.get('ROUND') or settings.ROUND
            env['OUTPUT_JSONL'] = str(Path("logs") / round_name / f"{project_name}_generated.jsonl")

        try:
            # Run main.py with the updated environment
            result = subprocess.run(
                [sys.executable, "main.py"],
                env=env,
                capture_output=False,
                text=True
            )

            if result.returncode == 0:
                print(f"OK Successfully completed {instance_id}")
            else:
                print(f"FAIL Failed {instance_id} (exit code: {result.returncode})")

        except KeyboardInterrupt:
            print(f"\n\nInterrupted while processing {instance_id}")
            sys.exit(1)
        except Exception as e:
            print(f"ERROR processing {instance_id}: {e}")

    print(f"\nBatch processing completed. Processed {len(instances)} instances.")


if __name__ == "__main__":
    main()
