from sf_audit.io import load_export


def test_load_export_reads_csv_and_json() -> None:
    exported = load_export("tests/fixtures/audit_data/left")

    assert "job_codes" in exported
    assert "picklists" in exported
    assert "translations" in exported

    job_records = exported["job_codes"].records
    assert "ENG1" in job_records
    assert job_records["ENG1"]["name"] == "Engineer I"
