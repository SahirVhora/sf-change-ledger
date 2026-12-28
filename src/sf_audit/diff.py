from __future__ import annotations

from typing import Dict

from sf_audit.models import DiffResult, ExportObject, ObjectDiff, Record, RecordChange


def compare_exports(
    left_objects: Dict[str, ExportObject],
    right_objects: Dict[str, ExportObject],
) -> DiffResult:
    all_types = sorted(set(left_objects) | set(right_objects))
    object_diffs: list[ObjectDiff] = []

    for object_type in all_types:
        left = left_objects.get(object_type)
        right = right_objects.get(object_type)

        left_records = left.records if left else {}
        right_records = right.records if right else {}

        object_diffs.append(_compare_object(object_type, left_records, right_records))

    return DiffResult(object_diffs=object_diffs)


def _compare_object(
    object_type: str,
    left_records: Dict[str, Record],
    right_records: Dict[str, Record],
) -> ObjectDiff:
    left_keys = set(left_records)
    right_keys = set(right_records)

    added_keys = sorted(right_keys - left_keys)
    removed_keys = sorted(left_keys - right_keys)
    common_keys = sorted(left_keys & right_keys)

    diff = ObjectDiff(
        object_type=object_type,
        added={key: right_records[key] for key in added_keys},
        removed={key: left_records[key] for key in removed_keys},
    )

    for key in common_keys:
        changes = _field_changes(left_records[key], right_records[key])
        if changes:
            diff.changed.append(RecordChange(key=key, field_changes=changes))
        else:
            diff.unchanged_count += 1

    return diff


def _field_changes(left: Record, right: Record) -> Dict[str, tuple[str, str]]:
    fields = sorted(set(left) | set(right))
    changes: Dict[str, tuple[str, str]] = {}

    for field in fields:
        old = left.get(field, "")
        new = right.get(field, "")
        if old != new:
            changes[field] = (old, new)

    return changes
