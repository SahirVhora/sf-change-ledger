#!/usr/bin/env python3
"""
Add French (France) job titles and compare against French (Canada).

Usage examples:
  python scripts/job_title_frfr_diff.py --input data/job_titles.xlsx
  python scripts/job_title_frfr_diff.py --input data/job_titles.csv --provider mymemory
  DEEPL_API_KEY=... python scripts/job_title_frfr_diff.py --input data/job_titles.xlsx --provider deepl
"""

from __future__ import annotations

import argparse
import csv
import difflib
import json
import os
import pathlib
import time
import urllib.parse
from typing import Dict, List, Tuple

import requests


def _safe_get(url: str, *, timeout: int = 20) -> bytes:
    """GET via requests with hard timeout. Translation APIs are public-ish but
    still need explicit timeout; we do not pipe them through sapsf_shared.SFClient
    because they are not SuccessFactors endpoints."""
    resp = requests.get(url, timeout=timeout)
    resp.raise_for_status()
    return resp.content


def _safe_post(url: str, *, data: bytes, headers: dict, timeout: int = 20) -> bytes:
    resp = requests.post(url, data=data, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.content


def normalize_text(value: str) -> str:
    return " ".join((value or "").strip().lower().split())


def token_diff(a: str, b: str) -> str:
    a_tokens = a.split()
    b_tokens = b.split()
    edits = [t for t in difflib.ndiff(a_tokens, b_tokens) if t[:1] in {"+", "-"}]
    return " ".join(edits)


def call_mymemory_translate(
    text: str, source_lang: str = "en", target_lang: str = "fr"
) -> str:
    query = urllib.parse.urlencode(
        {"q": text, "langpair": f"{source_lang}|{target_lang}"}
    )
    url = f"https://api.mymemory.translated.net/get?{query}"
    body = _safe_get(url, timeout=20)
    payload = json.loads(body.decode("utf-8"))
    return payload.get("responseData", {}).get("translatedText", "").strip()


def call_deepl_translate(text: str, api_key: str, target_lang: str = "FR") -> str:
    data = urllib.parse.urlencode(
        {
            "auth_key": api_key,
            "text": text,
            "source_lang": "EN",
            "target_lang": target_lang,
        }
    ).encode("utf-8")
    body = _safe_post(
        "https://api-free.deepl.com/v2/translate",
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=20,
    )
    payload = json.loads(body.decode("utf-8"))
    translations = payload.get("translations", [])
    if not translations:
        return ""
    return (translations[0].get("text") or "").strip()


def load_csv(path: pathlib.Path) -> Tuple[List[Dict[str, str]], List[str]]:
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError(f"No headers found in CSV: {path}")
        rows = [dict(r) for r in reader]
        return rows, list(reader.fieldnames)


def save_csv(
    path: pathlib.Path, rows: List[Dict[str, str]], headers: List[str]
) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def load_xlsx(path: pathlib.Path) -> Tuple[List[Dict[str, str]], List[str]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError(
            "XLSX input requires openpyxl. Install with: pip install openpyxl"
        ) from exc

    wb = load_workbook(path)
    ws = wb.active
    header_cells = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if not header_cells:
        raise ValueError(f"No headers found in XLSX: {path}")
    headers = [str(h).strip() if h is not None else "" for h in header_cells]
    rows: List[Dict[str, str]] = []
    for raw_row in ws.iter_rows(min_row=2, values_only=True):
        row = {}
        for idx, value in enumerate(raw_row):
            if idx >= len(headers):
                break
            row[headers[idx]] = "" if value is None else str(value)
        rows.append(row)
    return rows, headers


def save_xlsx(
    path: pathlib.Path, rows: List[Dict[str, str]], headers: List[str]
) -> None:
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise RuntimeError(
            "XLSX output requires openpyxl. Install with: pip install openpyxl"
        ) from exc

    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append([row.get(h, "") for h in headers])
    wb.save(path)


def load_input(path: pathlib.Path) -> Tuple[List[Dict[str, str]], List[str]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return load_csv(path)
    if suffix in {".xlsx", ".xlsm"}:
        return load_xlsx(path)
    raise ValueError("Unsupported input format. Use .csv, .xlsx, or .xlsm")


def save_output(
    path: pathlib.Path, rows: List[Dict[str, str]], headers: List[str]
) -> None:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        save_csv(path, rows, headers)
        return
    if suffix in {".xlsx", ".xlsm"}:
        save_xlsx(path, rows, headers)
        return
    raise ValueError("Unsupported output format. Use .csv or .xlsx")


def default_output_path(input_path: pathlib.Path) -> pathlib.Path:
    stem = input_path.stem + "_with_frfr"
    if input_path.suffix.lower() in {".xlsx", ".xlsm"}:
        return input_path.with_name(stem + ".xlsx")
    return input_path.with_name(stem + ".csv")


def compute_diff_fields(row: Dict[str, str], fr_ca_col: str) -> None:
    fr_ca = (row.get(fr_ca_col) or "").strip()
    fr_fr = (row.get("fr_fr_title") or "").strip()
    if not fr_ca:
        row["fr_ca_vs_fr_fr_status"] = "missing_fr_ca"
        row["fr_ca_vs_fr_fr_diff"] = ""
        return
    if not fr_fr:
        row["fr_ca_vs_fr_fr_status"] = "missing_fr_fr"
        row["fr_ca_vs_fr_fr_diff"] = ""
        return
    if normalize_text(fr_ca) == normalize_text(fr_fr):
        row["fr_ca_vs_fr_fr_status"] = "same"
        row["fr_ca_vs_fr_fr_diff"] = ""
    else:
        row["fr_ca_vs_fr_fr_status"] = "different"
        row["fr_ca_vs_fr_fr_diff"] = token_diff(fr_ca, fr_fr)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Add FR-FR titles and compare with FR-CA titles."
    )
    parser.add_argument("--input", required=True, help="Input file (.csv/.xlsx)")
    parser.add_argument(
        "--output", help="Output file (.csv/.xlsx). Defaults to <input>_with_frfr"
    )
    parser.add_argument(
        "--en-col",
        default="Job Profile Title",
        help="Column containing English job title (default: Job Profile Title)",
    )
    parser.add_argument(
        "--fr-ca-col",
        default="Translation",
        help="Column containing French Canadian title (default: Translation)",
    )
    parser.add_argument(
        "--provider",
        choices=["deepl", "mymemory", "none"],
        default="none",
        help="Translation provider for FR-FR generation",
    )
    parser.add_argument(
        "--sleep-seconds",
        type=float,
        default=0.05,
        help="Pause between API requests to avoid rate limits",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from existing output file if it exists (default: enabled)",
    )
    parser.add_argument(
        "--no-resume",
        action="store_true",
        help="Do not resume; always start from input file",
    )
    parser.add_argument(
        "--save-every",
        type=int,
        default=25,
        help="Checkpoint save frequency by new API translations (default: 25)",
    )
    args = parser.parse_args()

    input_path = pathlib.Path(args.input)
    if not input_path.exists():
        raise FileNotFoundError(f"Input file not found: {input_path}")
    output_path = (
        pathlib.Path(args.output) if args.output else default_output_path(input_path)
    )
    should_resume = not args.no_resume

    if should_resume and output_path.exists():
        rows, headers = load_input(output_path)
        print(f"Resuming from existing output: {output_path}")
    else:
        rows, headers = load_input(input_path)
    if args.en_col not in headers:
        raise ValueError(f"English title column not found: {args.en_col}")
    if args.fr_ca_col not in headers:
        raise ValueError(f"FR-CA column not found: {args.fr_ca_col}")

    deepl_api_key = os.getenv("DEEPL_API_KEY", "").strip()
    if args.provider == "deepl" and not deepl_api_key:
        raise ValueError("Provider 'deepl' selected but DEEPL_API_KEY is not set.")

    added_columns = ["fr_fr_title", "fr_ca_vs_fr_fr_status", "fr_ca_vs_fr_fr_diff"]
    for col in added_columns:
        if col not in headers:
            headers.append(col)

    cache: Dict[str, str] = {}
    for row in rows:
        en_title = (row.get(args.en_col) or "").strip()
        fr_fr = (row.get("fr_fr_title") or "").strip()
        if en_title and fr_fr:
            cache[en_title] = fr_fr
        compute_diff_fields(row, args.fr_ca_col)

    translated_count = 0
    try:
        for row in rows:
            en_title = (row.get(args.en_col) or "").strip()
            existing_fr_fr = (row.get("fr_fr_title") or "").strip()

            if existing_fr_fr or not en_title:
                compute_diff_fields(row, args.fr_ca_col)
                continue

            fr_fr = ""
            if en_title in cache:
                fr_fr = cache[en_title]
            elif args.provider == "deepl":
                fr_fr = call_deepl_translate(en_title, deepl_api_key, target_lang="FR")
                cache[en_title] = fr_fr
                translated_count += 1
                time.sleep(args.sleep_seconds)
            elif args.provider == "mymemory":
                fr_fr = call_mymemory_translate(
                    en_title, source_lang="en", target_lang="fr"
                )
                cache[en_title] = fr_fr
                translated_count += 1
                time.sleep(args.sleep_seconds)

            row["fr_fr_title"] = fr_fr
            compute_diff_fields(row, args.fr_ca_col)

            if (
                args.save_every > 0
                and translated_count > 0
                and translated_count % args.save_every == 0
            ):
                save_output(output_path, rows, headers)
                print(
                    f"Checkpoint saved after {translated_count} new translations: {output_path}"
                )
    except KeyboardInterrupt:
        save_output(output_path, rows, headers)
        print(f"Interrupted. Partial progress saved: {output_path}")
        raise SystemExit(130)

    save_output(output_path, rows, headers)
    print(f"Wrote: {output_path}")
    print(f"Rows processed: {len(rows)}")
    print(f"New translations this run: {translated_count}")
    print("Added columns: fr_fr_title, fr_ca_vs_fr_fr_status, fr_ca_vs_fr_fr_diff")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
