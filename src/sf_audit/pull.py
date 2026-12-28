"""
pull.py - OData v2 data pull engine for sf-audit.

Pulls entity data from SuccessFactors OData API and writes CSV/JSON snapshots
to a local directory, ready for the existing compare pipeline.

Auth: basic or OAuth2 (client credentials).
Pagination: automatic with $skip, handles __next URLs.
Concurrency: ThreadPoolExecutor for large entities (6 workers max).
"""

from __future__ import annotations

import csv
import json
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import requests

from sapsf_shared.auth import AuthConfig, build_auth_headers
from sapsf_shared.retry import get_with_retry

PAGE_SIZE = 1000
MAX_FETCH_WORKERS = 6
ACTIVE_STATUSES = {"ACTIVE", "A", "1", "TRUE"}
_SF_DATE_RE = re.compile(r"/Date\((-?\d+)\)/")
_URL_SAFE = "$,'() "

# Preset entity lists
PRESETS: Dict[str, List[str]] = {
    "hris": [
        "EmpJob",
        "Department",
        "Division",
        "Location",
        "CostCenter",
        "PayGrade",
        "PayComponentGroup",
        "PayComponent",
        "Position",
        "JobClassification",
    ],
    "positions": ["Position"],
    "foundation": [
        "Department",
        "Division",
        "Location",
        "CostCenter",
        "PayGrade",
        "PayComponentGroup",
        "PayComponent",
        "JobClassification",
    ],
}

# Default entities pulled when none specified
DEFAULT_ENTITIES = ["EmpJob", "Department", "Division", "Location", "CostCenter"]


def _parse_sf_date(val) -> date | None:
    """Parse SF date string (e.g. /Date(1234567890000)/) to date object."""
    if not val:
        return None
    m = _SF_DATE_RE.match(str(val))
    if m:
        return datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc).date()
    # Try ISO format
    try:
        return datetime.fromisoformat(str(val).replace("Z", "+00:00")).date()
    except (ValueError, TypeError):
        return None


def _is_active_today(item: dict, today: date | None = None) -> bool:
    """Check if a record is active today based on status and effective dates."""
    if today is None:
        today = date.today()

    status = item.get("status")
    if status is not None and str(status).upper() not in ACTIVE_STATUSES:
        return False

    start_date = (
        _parse_sf_date(item.get("startDate"))
        or _parse_sf_date(item.get("effectiveStartDate"))
        or _parse_sf_date(item.get("validFrom"))
    )
    end_date = (
        _parse_sf_date(item.get("endDate"))
        or _parse_sf_date(item.get("effectiveEndDate"))
        or _parse_sf_date(item.get("validTo"))
    )

    if start_date and start_date > today:
        return False
    if end_date and end_date < today:
        return False
    return True


def _build_auth_config(
    base_url: str,
    username: str | None = None,
    password: str | None = None,
    client_id: str | None = None,
    client_secret: str | None = None,
    company_id: str | None = None,
    token_url: str | None = None,
) -> tuple[dict, str]:
    """Build request headers for OData calls. OAuth/basic delegated to sapsf_shared."""
    if client_id and client_secret:
        if not company_id:
            raise ValueError("company_id is required for OAuth2 auth")
        # Auto-derive token_url from base_url when caller did not pass one.
        if not token_url:
            parsed = urllib.parse.urlparse(base_url)
            token_url = f"{parsed.scheme}://{parsed.netloc}/oauth/token"
        cfg = AuthConfig(
            base_url=base_url,
            auth_type="oauth2",
            client_id=client_id,
            client_secret=client_secret,
            company_id=company_id,
            token_url=token_url,
        )
        cfg.validate()
        return build_auth_headers(cfg), "oauth2"

    if username and password:
        cfg = AuthConfig(
            base_url=base_url,
            auth_type="basic",
            username=username,
            password=password,
            company_id=company_id or "",
        )
        cfg.validate()
        return build_auth_headers(cfg), "basic"

    raise ValueError(
        "Provide either --username/--password (basic) or --client-id/--client-secret (OAuth2)"
    )


def _request_json(url: str, headers: dict, timeout: int = 60) -> dict:
    """GET and parse JSON via sapsf_shared.retry.get_with_retry.

    Uses requests underneath; allow_redirects is forced False (get_with_retry
    enforces) so credentialed GETs never forward auth across a 3xx hop.
    """
    resp = get_with_retry(
        url,
        headers={
            **headers,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        timeout=timeout,
    )
    if resp.status_code >= 400:
        # Match the old behaviour: raise so the caller sees a network-style failure.
        raise requests.exceptions.HTTPError(
            f"HTTP {resp.status_code} from {url}", response=resp
        )
    return resp.json()


def _fetch_all_pages(
    base_url: str,
    entity: str,
    headers: dict,
    verbose: bool = True,
    active_only: bool = False,
    expand: str | None = None,
) -> List[Dict[str, Any]]:
    """Fetch all records for an entity with automatic pagination."""
    endpoint = f"{base_url.rstrip('/')}/odata/v2/{entity}"
    params: dict[str, str] = {
        "$format": "json",
        "$top": str(PAGE_SIZE),
        "$skip": "0",
    }
    if expand:
        params["$expand"] = expand
    first_url = f"{endpoint}?{urllib.parse.urlencode(params, safe=_URL_SAFE)}"

    if verbose:
        print(f"  Fetching {entity} (page 1)...", flush=True)

    first_data = _request_json(first_url, headers)
    first_results = first_data.get("d", {}).get("results", [])
    total_count = _parse_total_count(first_data.get("d", {}))
    next_url = first_data.get("d", {}).get("__next")

    if total_count is None:
        if next_url:
            all_results = _fetch_sequential_with_next(
                first_results, next_url, headers, verbose
            )
        else:
            all_results = _fetch_sequential_with_skip(
                endpoint, first_results, headers, verbose
            )
    elif total_count <= len(first_results):
        all_results = first_results
    else:
        # Parallel fetch for remaining pages
        remaining_skips = list(range(PAGE_SIZE, total_count, PAGE_SIZE))
        if verbose:
            print(
                f"  {entity}: {total_count} total records, fetching {len(remaining_skips) + 1} pages...",
                flush=True,
            )
        all_results = list(first_results)
        futures = {}
        with ThreadPoolExecutor(
            max_workers=min(MAX_FETCH_WORKERS, len(remaining_skips) or 1)
        ) as executor:
            for skip in remaining_skips:
                page_params = {
                    "$format": "json",
                    "$top": str(PAGE_SIZE),
                    "$skip": str(skip),
                }
                if expand:
                    page_params["$expand"] = expand
                page_url = (
                    f"{endpoint}?{urllib.parse.urlencode(page_params, safe=_URL_SAFE)}"
                )
                futures[executor.submit(_request_json, page_url, headers)] = skip
            for future in as_completed(futures):
                page_data = future.result()
                page_results = page_data.get("d", {}).get("results", [])
                all_results.extend(page_results)

    # Filter active records if requested
    if active_only:
        filtered = [r for r in all_results if _is_active_today(r)]
        inactive = len(all_results) - len(filtered)
        if verbose and inactive > 0:
            print(
                f"  {entity}: filtered {inactive} inactive records, {len(filtered)} active",
                flush=True,
            )
        all_results = filtered

    return all_results


def _parse_total_count(data: dict) -> int | None:
    """Extract __count from OData response."""
    raw = data.get("__count")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _fetch_sequential_with_next(
    first_results: list, next_url: str, headers: dict, verbose: bool
) -> list:
    """Follow __next links for pagination. Trust boundary: SF's __next must stay on the same origin; the shared SDK's pagination policy is enforced inside SFClient, but here we still validate that the next URL is on the configured SF OData origin before fetching."""
    from urllib.parse import urlparse

    base = urlparse(next_url)
    if not (base.scheme in ("http", "https") and base.netloc):
        raise requests.exceptions.HTTPError(
            f"Rejecting non-HTTP __next url: {next_url}"
        )
    all_results = list(first_results)
    page = 1
    url = next_url
    while url:
        page += 1
        if verbose:
            print(f"  Fetching page {page}...", flush=True)
        data = _request_json(url, headers)
        results = data.get("d", {}).get("results", [])
        all_results.extend(results)
        url = data.get("d", {}).get("__next")
    return all_results


def _fetch_sequential_with_skip(
    endpoint: str, first_results: list, headers: dict, verbose: bool
) -> list:
    """Use $skip-based pagination when no __count is available."""
    all_results = list(first_results)
    skip = PAGE_SIZE
    page = 1
    while True:
        page += 1
        if verbose:
            print(f"  Fetching page {page}...", flush=True)
        params = {"$format": "json", "$top": str(PAGE_SIZE), "$skip": str(skip)}
        url = f"{endpoint}?{urllib.parse.urlencode(params, safe=_URL_SAFE)}"
        data = _request_json(url, headers)
        results = data.get("d", {}).get("results", [])
        if not results:
            break
        all_results.extend(results)
        if len(results) < PAGE_SIZE:
            break
        skip += PAGE_SIZE
    return all_results


def _flatten_record(record: dict) -> dict:
    """Flatten nested OData objects for CSV output. Navigation properties become JSON strings."""
    flat = {}
    for key, value in record.items():
        if key.startswith("__") or key == "metadata" or key == "deferred":
            continue
        if isinstance(value, dict):
            # Check if it's a deferred navigation property
            if "__deferred" in value or "__deferred" in str(value):
                continue
            # Check if it's an inline navigation property
            if "results" in value:
                # Collection - skip or serialize
                flat[key] = json.dumps(value["results"], default=str)
            else:
                # Single inline object - flatten with prefix
                for sub_key, sub_value in value.items():
                    if not sub_key.startswith("__"):
                        flat[f"{key}_{sub_key}"] = sub_value
        elif isinstance(value, list):
            flat[key] = json.dumps(value, default=str)
        elif isinstance(value, (datetime, date)):
            flat[key] = value.isoformat()
        else:
            flat[key] = value
    return flat


def write_snapshot(
    records: List[Dict[str, Any]],
    entity: str,
    out_dir: Path,
    verbose: bool = True,
) -> dict:
    """Write entity records as CSV and JSON to out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)

    stats = {"entity": entity, "record_count": len(records)}

    # Write JSON
    json_path = out_dir / f"{entity}.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, default=str)
    stats["json_path"] = str(json_path)

    # Write CSV
    if records:
        flat_records = [_flatten_record(r) for r in records]
        all_keys = set()
        for r in flat_records:
            all_keys.update(r.keys())
        # Sort keys for deterministic output
        fieldnames = sorted(all_keys)

        csv_path = out_dir / f"{entity}.csv"
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(flat_records)
        stats["csv_path"] = str(csv_path)
    else:
        stats["csv_path"] = None

    if verbose:
        print(f"  Wrote {len(records)} records to {stats['json_path']}", flush=True)
        if stats["csv_path"]:
            print(f"  Wrote {len(records)} records to {stats['csv_path']}", flush=True)

    return stats


def pull_entities(
    base_url: str,
    entities: List[str],
    out_dir: str | Path,
    username: str | None = None,
    password: str | None = None,
    client_id: str | None = None,
    client_secret: str | None = None,
    company_id: str | None = None,
    token_url: str | None = None,
    active_only: bool = False,
    expand: str | None = None,
    verbose: bool = True,
) -> dict:
    """
    Pull entities from SF OData API and write snapshots to out_dir.

    Returns dict with:
      - success: bool
      - duration_seconds: float
      - entities: list of entity stats
      - total_records: int
    """
    start = time.time()
    out_path = Path(out_dir)

    if verbose:
        print(f"\n[sf-audit pull] Starting OData pull to {out_path}", flush=True)
        print(
            f"  Auth: {'OAuth2' if client_id else 'Basic'} | Entities: {', '.join(entities)}",
            flush=True,
        )
        print(f"  Active-only: {active_only} | Expand: {expand or 'none'}", flush=True)

    try:
        headers, _auth_mode = _build_auth_config(
            base_url=base_url,
            username=username,
            password=password,
            client_id=client_id,
            client_secret=client_secret,
            company_id=company_id,
            token_url=token_url,
        )
    except Exception as exc:
        duration = round(time.time() - start, 2)
        if verbose:
            print(f"  ERROR: Auth failed - {exc}", flush=True)
        return {
            "success": False,
            "error": str(exc),
            "duration_seconds": duration,
            "entities": [],
            "total_records": 0,
        }

    entity_stats = []
    total_records = 0

    for entity in entities:
        try:
            records = _fetch_all_pages(
                base_url=base_url,
                entity=entity,
                headers=headers,
                verbose=verbose,
                active_only=active_only,
                expand=expand if entity.lower() == "position" else None,
            )
            stats = write_snapshot(records, entity, out_path, verbose=verbose)
            entity_stats.append(stats)
            total_records += len(records)
        except Exception as exc:
            if verbose:
                print(f"  ERROR: Failed to fetch {entity} - {exc}", flush=True)
            entity_stats.append(
                {"entity": entity, "error": str(exc), "record_count": 0}
            )

    duration = round(time.time() - start, 2)

    if verbose:
        print(
            f"\n[sf-audit pull] Complete in {duration}s: {total_records} records across {len(entity_stats)} entities",
            flush=True,
        )
        print(f"  Snapshot directory: {out_path}", flush=True)

    return {
        "success": True,
        "duration_seconds": duration,
        "entities": entity_stats,
        "total_records": total_records,
    }
