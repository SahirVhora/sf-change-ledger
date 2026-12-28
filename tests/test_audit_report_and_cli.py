from pathlib import Path

from sf_audit.cli import main
from sf_audit.diff import compare_exports
from sf_audit.io import load_export
from sf_audit.report import render_markdown_report
from sf_audit.risk import assess_risks


def test_render_report_contains_required_sections() -> None:
    left = load_export("tests/fixtures/audit_data/left")
    right = load_export("tests/fixtures/audit_data/right")
    result = compare_exports(left, right)
    risks = assess_risks(result)

    report = render_markdown_report(result, risks)

    assert "## Summary" in report
    assert "## Detailed Diffs" in report
    assert "Severity" in report
    assert "### job_codes" in report


def test_cli_compare_writes_report(tmp_path: Path) -> None:
    out = tmp_path / "report.md"

    exit_code = main(
        [
            "compare",
            "--left",
            "tests/fixtures/audit_data/left",
            "--right",
            "tests/fixtures/audit_data/right",
            "--out",
            str(out),
        ]
    )

    assert exit_code == 0
    assert out.exists()
    content = out.read_text(encoding="utf-8")
    assert "# SuccessFactors Audit Report" in content
