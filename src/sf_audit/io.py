from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Dict, Iterable, List

from sf_audit.models import ExportObject, Record

SUPPORTED_EXTENSIONS = {".csv", ".json"}
KEY_CANDIDATES = (
    "externalcode",
    "external_code",
    "code",
    "id",
    "key",
    "jobcode",
    "job_code",
    "picklistvalue",
    "optionid",
    "locale",
)


def load_export(path: str | Path) -> Dict[str, ExportObject]:
    root = Path(path)
    if not root.exists():
        raise FileNotFoundError(f"Path not found: {root}")

    files = _collect_files(root)
    exports: Dict[str, ExportObject] = {}

    for file_path in files:
        object_type = file_path.stem.lower()
        rows = _read_records(file_path)
        keyed_records: Dict[str, Record] = {}
        for idx, row in enumerate(rows):
            normalized = _normalize_row(row)
            rec_key = _record_key(normalized, idx)
            if rec_key in keyed_records:
                import warnings

                warnings.warn(
                    f"Duplicate record key {rec_key!r} in {file_path.name!r} - later row overwrites earlier. Check export for duplicate records.",
                    stacklevel=2,
                )
            keyed_records[rec_key] = normalized

        exports[object_type] = ExportObject(
            object_type=object_type, records=keyed_records
        )

    return exports


def _collect_files(root: Path) -> List[Path]:
    if root.is_file():
        if root.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise ValueError(f"Unsupported file type: {root.suffix}")
        return [root]

    import os

    all_files = [
        Path(dirpath) / fname
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False)
        for fname in filenames
    ]
    paths = [
        p for p in all_files if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    ]
    return sorted(paths)


def _read_records(file_path: Path) -> Iterable[Record]:
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            return [dict(row) for row in reader]

    if suffix == ".json":
        with file_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)

        if isinstance(payload, list):
            return [_to_record(item) for item in payload]

        if isinstance(payload, dict):
            if "records" in payload and isinstance(payload["records"], list):
                return [_to_record(item) for item in payload["records"]]
            return [_to_record(payload)]

        raise ValueError(f"Unsupported JSON shape in {file_path}")

    raise ValueError(f"Unsupported file type: {file_path.suffix}")


def _to_record(value: object) -> Record:
    if not isinstance(value, dict):
        return {"value": _stringify(value)}
    return {str(k): _stringify(v) for k, v in value.items()}


def _normalize_row(row: Record) -> Record:
    normalized: Record = {}
    for key, value in row.items():
        clean_key = str(key).strip()
        normalized[clean_key] = _stringify(value)
    return normalized


def _stringify(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _record_key(row: Record, index: int) -> str:
    lower_map = {k.lower(): k for k in row}

    parts: List[str] = []
    for candidate in KEY_CANDIDATES:
        real_key = lower_map.get(candidate)
        if real_key:
            val = row.get(real_key, "")
            if val:
                parts.append(val)

    if parts:
        return "|".join(parts)

    if row:
        stable_fields = [f"{key}={row[key]}" for key in sorted(row.keys())]
        return "|".join(stable_fields)

    return f"row-{index}"
