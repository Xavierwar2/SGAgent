"""Read completed tasks and atomically update Multi-SWE-bench predictions."""

import json
import os
import tempfile
from pathlib import Path


def _normalize_record(record: dict) -> tuple[tuple[str, str, int], dict]:
    if not isinstance(record, dict):
        raise ValueError("Prediction must be an object")
    org, repo, number = (record.get(name) for name in ("org", "repo", "number"))
    if not isinstance(org, str) or not org.strip() or not isinstance(repo, str) or not repo.strip():
        raise ValueError("Prediction requires org and repo")
    if isinstance(number, str) and number.isdigit():
        number = int(number)
    if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
        raise ValueError("Prediction number must be a positive integer")
    if not isinstance(record.get("fix_patch"), str):
        raise ValueError("Prediction requires a string fix_patch")
    normalized = dict(record, number=number)
    return (org, repo, number), normalized


def _read_predictions(path: Path) -> dict[tuple[str, str, int], dict]:
    records = {}
    if not path.exists():
        return records
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                key, record = _normalize_record(json.loads(line))
            except ValueError as exc:
                raise ValueError(f"Invalid prediction in {path}, line {line_number}: {exc}") from exc
            # A later empty record must not hide a previously saved patch.
            if record["fix_patch"].strip() or key not in records:
                records[key] = record
    return records


def completed_instance_ids(path: str | Path) -> set[str]:
    records = _read_predictions(Path(path).expanduser())
    return {
        f"{org}__{repo}-{number}"
        for (org, repo, number), record in records.items()
        if record["fix_patch"].strip()
    }


def upsert_prediction(path: str | Path, record: dict) -> None:
    key, record = _normalize_record(record)
    if not record["fix_patch"].strip():
        return
    path = Path(path).expanduser()
    records = _read_predictions(path)
    records[key] = record
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            for saved in records.values():
                stream.write(json.dumps(saved, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
