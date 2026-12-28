from __future__ import annotations

import argparse
import os
from pathlib import Path

from sf_audit.diff import compare_exports
from sf_audit.io import load_export
from sf_audit.pull import PRESETS, DEFAULT_ENTITIES, pull_entities
from sf_audit.report import render_json_report, render_markdown_report, write_report
from sf_audit.risk import assess_risks


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sf-audit", description="SuccessFactors export audit tool"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    compare_parser = subparsers.add_parser(
        "compare", help="Compare two exports and write a Markdown report"
    )
    compare_parser.add_argument(
        "--left", required=True, help="Path to left/baseline export"
    )
    compare_parser.add_argument(
        "--right", required=True, help="Path to right/new export"
    )
    compare_parser.add_argument(
        "--out", required=True, help="Output report path (.md or .json)"
    )
    compare_parser.add_argument(
        "--json", action="store_true", help="Output JSON for the visual reporter"
    )

    pull_parser = subparsers.add_parser(
        "pull", help="Pull entity data from SF OData API"
    )
    pull_parser.add_argument(
        "--url", required=True, help="SF OData base URL (e.g. https://api55.sapsf.eu/)"
    )

    # Auth options (mutually exclusive groups handled manually)
    auth_group = pull_parser.add_argument_group("Authentication")
    auth_group.add_argument("--username", help="SF username for basic auth")
    auth_group.add_argument("--client-id", help="OAuth2 client ID")
    auth_group.add_argument("--company-id", help="SF company ID (required for OAuth2)")
    auth_group.add_argument(
        "--token-url", help="OAuth2 token URL (auto-derived from --url if omitted)"
    )

    # Entity selection
    entity_group = pull_parser.add_argument_group("Entity selection")
    entity_group.add_argument(
        "--entities", help="Comma-separated list of entities to pull"
    )
    entity_group.add_argument(
        "--preset", choices=list(PRESETS.keys()), help="Use a preset entity list"
    )
    entity_group.add_argument(
        "--active-only", action="store_true", help="Only pull records active today"
    )
    entity_group.add_argument(
        "--expand", help="OData $expand for navigation properties (applies to Position)"
    )

    pull_parser.add_argument(
        "--out-dir", required=True, help="Output directory for snapshot files"
    )
    pull_parser.add_argument(
        "--quiet", action="store_true", help="Suppress verbose output"
    )

    return parser


def run_compare(left: str, right: str, out: str, json_output: bool = False) -> int:
    try:
        left_data = load_export(left)
        right_data = load_export(right)
        diff_result = compare_exports(left_data, right_data)
        risks = assess_risks(diff_result)

        if json_output:
            content = render_json_report(diff_result, risks)
        else:
            content = render_markdown_report(diff_result, risks)

        write_report(out, content)

        out_path = Path(out)
        fmt = "JSON" if json_output else "Markdown"
        print(f"Wrote {fmt} audit report: {out_path}")
        print(
            "Summary:",
            f"objects={diff_result.total_objects}",
            f"added={diff_result.total_added}",
            f"removed={diff_result.total_removed}",
            f"changed={diff_result.total_changed}",
        )
        return 0
    except FileNotFoundError as exc:
        import sys

        print(f"ERROR: File not found - {exc}", file=sys.stderr)
        raise SystemExit(1)
    except PermissionError as exc:
        import sys

        print(f"ERROR: Permission denied - {exc}", file=sys.stderr)
        raise SystemExit(1)
    except (ValueError, UnicodeDecodeError) as exc:
        import sys

        print(f"ERROR: Could not read export - {exc}", file=sys.stderr)
        raise SystemExit(1)
    except Exception as exc:
        import sys

        print(f"ERROR: Unexpected failure - {exc}", file=sys.stderr)
        raise SystemExit(1)


def run_pull(
    url: str,
    out_dir: str,
    username: str | None = None,
    password: str | None = None,
    client_id: str | None = None,
    client_secret: str | None = None,
    company_id: str | None = None,
    token_url: str | None = None,
    entities: str | None = None,
    preset: str | None = None,
    active_only: bool = False,
    expand: str | None = None,
    quiet: bool = False,
) -> int:
    # Resolve entity list
    if preset:
        entity_list = PRESETS[preset]
    elif entities:
        entity_list = [e.strip() for e in entities.split(",") if e.strip()]
    else:
        entity_list = DEFAULT_ENTITIES

    if not entity_list:
        import sys

        print(
            "ERROR: No entities specified. Use --entities, --preset, or provide defaults.",
            file=sys.stderr,
        )
        return 1

    verbose = not quiet
    result = pull_entities(
        base_url=url,
        entities=entity_list,
        out_dir=out_dir,
        username=username,
        password=password,
        client_id=client_id,
        client_secret=client_secret,
        company_id=company_id,
        token_url=token_url,
        active_only=active_only,
        expand=expand,
        verbose=verbose,
    )

    if not result["success"]:
        import sys

        print(f"ERROR: {result['error']}", file=sys.stderr)
        return 1

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "compare":
        return run_compare(
            left=args.left, right=args.right, out=args.out, json_output=args.json
        )

    if args.command == "pull":
        return run_pull(
            url=args.url,
            out_dir=args.out_dir,
            username=args.username,
            password=os.environ.get("SF_AUDIT_PASSWORD"),
            client_id=args.client_id,
            client_secret=os.environ.get("SF_AUDIT_CLIENT_SECRET"),
            company_id=args.company_id,
            token_url=args.token_url,
            entities=args.entities,
            preset=args.preset,
            active_only=args.active_only,
            expand=args.expand,
            quiet=args.quiet,
        )

    parser.error("Unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
