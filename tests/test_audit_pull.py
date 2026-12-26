"""Tests for sf_audit.pull module."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from sf_audit.pull import (
    DEFAULT_ENTITIES,
    PRESETS,
    _build_auth_config,
    _flatten_record,
    _is_active_today,
    _parse_sf_date,
    _parse_total_count,
    pull_entities,
    write_snapshot,
)


@pytest.fixture(autouse=True)
def _sandbox_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))


# --- Date parsing ---


class TestParseSfDate:
    def test_sf_date_format(self):
        # /Date(milliseconds)/
        result = _parse_sf_date("/Date(1704067200000)/")
        assert result == date(2024, 1, 1)

    def test_iso_format(self):
        result = _parse_sf_date("2024-06-15")
        assert result == date(2024, 6, 15)

    def test_none_returns_none(self):
        assert _parse_sf_date(None) is None
        assert _parse_sf_date("") is None

    def test_invalid_returns_none(self):
        assert _parse_sf_date("not-a-date") is None


# --- Active record filtering ---


class TestIsActiveToday:
    def test_active_record(self):
        today = date(2026, 5, 18)
        record = {
            "status": "ACTIVE",
            "startDate": "/Date(1609459200000)/",  # 2021-01-01
            "endDate": "/Date(2524608000000)/",  # 2050-01-01
        }
        assert _is_active_today(record, today) is True

    def test_inactive_status(self):
        record = {"status": "INACTIVE"}
        assert _is_active_today(record, date.today()) is False

    def test_future_start_date(self):
        future = date.today().replace(year=date.today().year + 1)
        future_ts = int(
            datetime(
                future.year, future.month, future.day, tzinfo=timezone.utc
            ).timestamp()
            * 1000
        )
        record = {
            "status": "ACTIVE",
            "startDate": f"/Date({future_ts})/",
        }
        assert _is_active_today(record, date.today()) is False

    def test_past_end_date(self):
        past = date.today().replace(year=date.today().year - 1)
        past_ts = int(
            datetime(past.year, past.month, past.day, tzinfo=timezone.utc).timestamp()
            * 1000
        )
        record = {
            "status": "ACTIVE",
            "endDate": f"/Date({past_ts})/",
        }
        assert _is_active_today(record, date.today()) is False

    def test_no_dates_means_active(self):
        record = {"status": "ACTIVE", "name": "Test"}
        assert _is_active_today(record, date.today()) is True

    def test_no_status_means_active(self):
        today = date(2026, 5, 18)
        record = {
            "startDate": "/Date(1609459200000)/",
            "endDate": "/Date(2524608000000)/",
        }
        assert _is_active_today(record, today) is True


# --- Record flattening ---


class TestFlattenRecord:
    def test_simple_record(self):
        record = {"externalCode": "MGR1", "name": "Manager", "status": "ACTIVE"}
        flat = _flatten_record(record)
        assert flat["externalCode"] == "MGR1"
        assert flat["name"] == "Manager"
        assert flat["status"] == "ACTIVE"

    def test_skips_metadata_keys(self):
        record = {"externalCode": "X", "__metadata": {"uri": "foo"}, "__deferred": {}}
        flat = _flatten_record(record)
        assert "__metadata" not in flat
        assert "__deferred" not in flat
        assert flat["externalCode"] == "X"

    def test_flattens_inline_object(self):
        record = {
            "externalCode": "P1",
            "cust_legalEntity": {"externalCode": "LE1", "name": "Ingka"},
        }
        flat = _flatten_record(record)
        assert flat["cust_legalEntity_externalCode"] == "LE1"
        assert flat["cust_legalEntity_name"] == "Ingka"

    def test_skips_deferred_navigation(self):
        record = {
            "externalCode": "P1",
            "department": {"__deferred": {"uri": "https://.../Department('D1')"}},
        }
        flat = _flatten_record(record)
        assert "department" not in flat

    def test_serializes_lists(self):
        record = {"externalCode": "X", "tags": ["a", "b"]}
        flat = _flatten_record(record)
        assert flat["tags"] == '["a", "b"]'


# --- Total count parsing ---


class TestParseTotalCount:
    def test_valid_count(self):
        assert _parse_total_count({"__count": "42"}) == 42

    def test_missing_count(self):
        assert _parse_total_count({"results": []}) is None

    def test_invalid_count(self):
        assert _parse_total_count({"__count": "abc"}) is None


# --- Snapshot writing ---


class TestWriteSnapshot:
    def test_writes_json_and_csv(self, tmp_path: Path):
        records = [
            {"externalCode": "MGR1", "name": "Manager", "status": "ACTIVE"},
            {"externalCode": "ANL1", "name": "Analyst", "status": "ACTIVE"},
        ]
        stats = write_snapshot(records, "job_codes", tmp_path, verbose=False)
        assert stats["record_count"] == 2
        assert stats["entity"] == "job_codes"

        json_path = Path(stats["json_path"])
        csv_path = Path(stats["csv_path"])
        assert json_path.exists()
        assert csv_path.exists()

        # Verify JSON content
        with open(json_path) as f:
            data = json.load(f)
        assert len(data) == 2

        # Verify CSV content
        with open(csv_path, newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
        assert len(rows) == 2
        assert {r["externalCode"] for r in rows} == {"MGR1", "ANL1"}

    def test_empty_records(self, tmp_path: Path):
        stats = write_snapshot([], "empty_entity", tmp_path, verbose=False)
        assert stats["record_count"] == 0
        assert stats["csv_path"] is None
        assert Path(stats["json_path"]).exists()


# --- Auth building ---


class TestBuildAuth:
    def test_basic_auth(self):
        headers, auth_mode = _build_auth_config(
            base_url="https://api.sapsf.eu/",
            username="user@company",
            password="secret",  # pragma: allowlist secret
        )
        assert headers["Authorization"].startswith("Basic ")
        assert auth_mode == "basic"

    def test_missing_auth_raises(self):
        with pytest.raises(ValueError, match="Provide either"):
            _build_auth_config(base_url="https://api.sapsf.eu/")

    def test_oauth_missing_company_raises(self):
        with pytest.raises(ValueError, match="company_id is required"):
            _build_auth_config(
                base_url="https://api.sapsf.eu/",
                client_id="abc",
                client_secret="secret",  # pragma: allowlist secret
            )


# --- Pull entities (mocked) ---


class TestPullEntities:
    @patch("sf_audit.pull._request_json")
    def test_pull_single_entity(self, mock_request, tmp_path: Path):
        # Return data with __count matching results (no pagination needed)
        mock_request.return_value = {
            "d": {
                "__count": "2",
                "results": [
                    {"externalCode": "D1", "name": "Engineering"},
                    {"externalCode": "D2", "name": "Sales"},
                ],
            }
        }

        result = pull_entities(
            base_url="https://api.sapsf.eu/",
            entities=["Department"],
            out_dir=tmp_path,
            username="user@company",
            password="secret",  # pragma: allowlist secret
            verbose=False,
        )

        assert result["success"] is True
        assert result["total_records"] == 2
        assert len(result["entities"]) == 1
        assert result["entities"][0]["entity"] == "Department"
        assert result["entities"][0]["record_count"] == 2

        # Verify files written
        assert (tmp_path / "Department.json").exists()
        assert (tmp_path / "Department.csv").exists()

    @patch("sf_audit.pull._request_json")
    def test_pull_multiple_entities(self, mock_request, tmp_path: Path):
        def side_effect(*args, **kwargs):
            url = args[0] if args else kwargs.get("url", "")
            if "Department" in url:
                return {"d": {"__count": "1", "results": [{"externalCode": "D1"}]}}
            elif "Location" in url:
                return {"d": {"__count": "1", "results": [{"externalCode": "L1"}]}}
            return {"d": {"__count": "0", "results": []}}

        mock_request.side_effect = side_effect

        result = pull_entities(
            base_url="https://api.sapsf.eu/",
            entities=["Department", "Location"],
            out_dir=tmp_path,
            username="user@company",
            password="secret",  # pragma: allowlist secret
            verbose=False,
        )

        assert result["success"] is True
        assert result["total_records"] == 2

    @patch("sf_audit.pull._build_auth_config")
    def test_pull_auth_failure(self, mock_build_auth):
        mock_build_auth.side_effect = Exception("Authentication failed")

        result = pull_entities(
            base_url="https://api.sapsf.eu/",
            entities=["Department"],
            out_dir="/tmp/sf-audit-test-auth-fail",
            username="user@company",
            password="wrong",  # pragma: allowlist secret
            verbose=False,
        )

        assert result["success"] is False
        assert "Authentication failed" in result["error"]

    @patch("sf_audit.pull._request_json")
    def test_pull_partial_failure(self, mock_request, tmp_path: Path):
        def side_effect(*args, **kwargs):
            url = args[0] if args else kwargs.get("url", "")
            if "Department" in url:
                return {"d": {"__count": "1", "results": [{"externalCode": "D1"}]}}
            raise Exception("Entity not found")

        mock_request.side_effect = side_effect

        result = pull_entities(
            base_url="https://api.sapsf.eu/",
            entities=["Department", "NonExistent"],
            out_dir=tmp_path,
            username="user@company",
            password="secret",  # pragma: allowlist secret
            verbose=False,
        )

        assert result["success"] is True  # Overall success, partial failures tracked
        assert result["total_records"] == 1
        assert result["entities"][1]["error"] == "Entity not found"


# --- Presets ---


class TestPresets:
    def test_presets_exist(self):
        assert "hris" in PRESETS
        assert "positions" in PRESETS
        assert "foundation" in PRESETS

    def test_default_entities(self):
        assert len(DEFAULT_ENTITIES) > 0
        assert "EmpJob" in DEFAULT_ENTITIES


# --- CLI integration ---


class TestCliPull:
    def test_pull_help(self):
        from sf_audit.cli import main

        with pytest.raises(SystemExit) as exc:
            main(["pull", "--help"])
        assert exc.value.code == 0

    def test_pull_requires_url(self):
        from sf_audit.cli import main

        with pytest.raises(SystemExit) as exc:
            main(["pull", "--out-dir", "/tmp/test"])
        assert exc.value.code == 2

    def test_pull_requires_out_dir(self):
        from sf_audit.cli import main

        with pytest.raises(SystemExit) as exc:
            main(["pull", "--url", "https://api.sapsf.eu/"])
        assert exc.value.code == 2

    @patch.dict(
        "os.environ",
        {"SF_AUDIT_PASSWORD": "secret"},  # pragma: allowlist secret
    )
    @patch("sf_audit.cli.pull_entities")
    def test_pull_with_preset(self, mock_pull):
        mock_pull.return_value = {
            "success": True,
            "duration_seconds": 1.0,
            "entities": [],
            "total_records": 0,
        }
        from sf_audit.cli import main

        result = main(
            [
                "pull",
                "--url",
                "https://api.sapsf.eu/",
                "--preset",
                "hris",
                "--username",
                "user@company",
                "--out-dir",
                "/tmp/test-sf-audit",
                "--quiet",
            ]
        )
        assert result == 0
        # Verify preset entities were passed
        call_args = mock_pull.call_args
        assert call_args.kwargs["entities"] == PRESETS["hris"]
        assert call_args.kwargs["password"] == "secret"  # pragma: allowlist secret

    @patch.dict(
        "os.environ",
        {"SF_AUDIT_PASSWORD": "secret"},  # pragma: allowlist secret
    )
    @patch("sf_audit.cli.pull_entities")
    def test_pull_with_custom_entities(self, mock_pull):
        mock_pull.return_value = {
            "success": True,
            "duration_seconds": 1.0,
            "entities": [],
            "total_records": 0,
        }
        from sf_audit.cli import main

        result = main(
            [
                "pull",
                "--url",
                "https://api.sapsf.eu/",
                "--entities",
                "EmpJob,Department,Division",
                "--username",
                "user@company",
                "--out-dir",
                "/tmp/test-sf-audit",
                "--quiet",
            ]
        )
        assert result == 0
        call_args = mock_pull.call_args
        assert call_args.kwargs["entities"] == ["EmpJob", "Department", "Division"]
        assert call_args.kwargs["password"] == "secret"  # pragma: allowlist secret
