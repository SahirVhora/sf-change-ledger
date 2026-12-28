from sf_audit.diff import compare_exports
from sf_audit.io import load_export
from sf_audit.risk import assess_risks


def test_compare_exports_counts_expected_changes() -> None:
    left = load_export("tests/fixtures/audit_data/left")
    right = load_export("tests/fixtures/audit_data/right")

    result = compare_exports(left, right)

    assert result.total_objects == 3
    assert result.total_added == 2
    assert result.total_removed == 1
    assert result.total_changed == 2


def test_risk_marks_critical_removals_as_high() -> None:
    left = load_export("tests/fixtures/audit_data/left")
    right = load_export("tests/fixtures/audit_data/right")
    result = compare_exports(left, right)

    risks = assess_risks(result)

    assert any(r.severity == "HIGH" and r.object_type == "picklists" for r in risks)
