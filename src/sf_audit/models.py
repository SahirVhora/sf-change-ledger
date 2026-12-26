from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List


Record = Dict[str, str]


@dataclass(slots=True)
class ExportObject:
    object_type: str
    records: Dict[str, Record]


@dataclass(slots=True)
class RecordChange:
    key: str
    field_changes: Dict[str, tuple[str, str]]


@dataclass(slots=True)
class ObjectDiff:
    object_type: str
    added: Dict[str, Record] = field(default_factory=dict)
    removed: Dict[str, Record] = field(default_factory=dict)
    changed: List[RecordChange] = field(default_factory=list)
    unchanged_count: int = 0

    @property
    def added_count(self) -> int:
        return len(self.added)

    @property
    def removed_count(self) -> int:
        return len(self.removed)

    @property
    def changed_count(self) -> int:
        return len(self.changed)


@dataclass(slots=True)
class DiffResult:
    object_diffs: List[ObjectDiff]

    @property
    def total_added(self) -> int:
        return sum(diff.added_count for diff in self.object_diffs)

    @property
    def total_removed(self) -> int:
        return sum(diff.removed_count for diff in self.object_diffs)

    @property
    def total_changed(self) -> int:
        return sum(diff.changed_count for diff in self.object_diffs)

    @property
    def total_objects(self) -> int:
        return len(self.object_diffs)


@dataclass(slots=True)
class RiskItem:
    severity: str
    object_type: str
    signal: str
    count: int
    rationale: str
