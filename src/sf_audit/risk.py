from __future__ import annotations

from sf_audit.models import DiffResult, RiskItem

CRITICAL_OBJECT_HINTS = ("job", "picklist", "translation")


def assess_risks(result: DiffResult) -> list[RiskItem]:
    risks: list[RiskItem] = []

    for object_diff in result.object_diffs:
        critical = _is_critical(object_diff.object_type)

        if object_diff.removed_count:
            severity = "HIGH" if critical else "MED"
            rationale = (
                "Record removals can break references in downstream HR workflows."
                if critical
                else "Record removals may affect historical mappings or lookups."
            )
            risks.append(
                RiskItem(
                    severity=severity,
                    object_type=object_diff.object_type,
                    signal="removed_records",
                    count=object_diff.removed_count,
                    rationale=rationale,
                )
            )

        if object_diff.changed_count:
            severity = "MED" if critical else "LOW"
            rationale = (
                "Value changes in this object type may alter business logic or labels."
                if critical
                else "Value changes should be reviewed for downstream assumptions."
            )
            risks.append(
                RiskItem(
                    severity=severity,
                    object_type=object_diff.object_type,
                    signal="changed_records",
                    count=object_diff.changed_count,
                    rationale=rationale,
                )
            )

        if object_diff.added_count:
            risks.append(
                RiskItem(
                    severity="LOW",
                    object_type=object_diff.object_type,
                    signal="added_records",
                    count=object_diff.added_count,
                    rationale="New records are usually safe but may need governance approval.",
                )
            )

    return sorted(
        risks,
        key=lambda risk: (_severity_rank(risk.severity), risk.object_type, risk.signal),
    )


def _is_critical(object_type: str) -> bool:
    lowered = object_type.lower()
    return any(hint in lowered for hint in CRITICAL_OBJECT_HINTS)


def _severity_rank(severity: str) -> int:
    mapping = {"HIGH": 0, "MED": 1, "LOW": 2}
    return mapping.get(severity, 3)
