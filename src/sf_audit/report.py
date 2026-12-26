from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from sf_audit.models import DiffResult, ObjectDiff, RiskItem


def _md_escape(value: str) -> str:
    """Escape characters that break Markdown tables or inline code."""
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("`", "'")


def render_markdown_report(result: DiffResult, risks: list[RiskItem]) -> str:
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines: list[str] = [
        "# SuccessFactors Audit Report",
        "",
        f"Generated: {generated_at}",
        "",
        "## Summary",
        "",
        f"- Object types compared: {result.total_objects}",
        f"- Added records: {result.total_added}",
        f"- Removed records: {result.total_removed}",
        f"- Changed records: {result.total_changed}",
        "",
        "## Risks",
        "",
    ]

    if risks:
        lines.append("| Severity | Object Type | Signal | Count | Rationale |")
        lines.append("|---|---|---|---:|---|")
        for risk in risks:
            lines.append(
                f"| {_md_escape(risk.severity)} | {_md_escape(risk.object_type)} | {_md_escape(risk.signal)} | {risk.count} | {_md_escape(risk.rationale)} |"
            )
    else:
        lines.append("No risks identified.")

    lines.extend(["", "## Detailed Diffs", ""])
    for object_diff in result.object_diffs:
        lines.extend(_render_object_section(object_diff))

    return "\n".join(lines).rstrip() + "\n"


def write_report(path: str | Path, content: str) -> None:
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    import os

    tmp_path = out_path.with_suffix(".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, out_path)


def render_json_report(result: DiffResult, risks: list[RiskItem]) -> str:
    """Serialize DiffResult and risks as JSON for the visual reporter."""
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    payload = {
        "generated_at": generated_at,
        "summary": {
            "total_objects": result.total_objects,
            "total_added": result.total_added,
            "total_removed": result.total_removed,
            "total_changed": result.total_changed,
        },
        "risks": [
            {
                "severity": r.severity,
                "object_type": r.object_type,
                "signal": r.signal,
                "count": r.count,
                "rationale": r.rationale,
            }
            for r in risks
        ],
        "object_diffs": [_serialize_object_diff(d) for d in result.object_diffs],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _serialize_object_diff(d: ObjectDiff) -> dict:
    return {
        "object_type": d.object_type,
        "added_count": d.added_count,
        "removed_count": d.removed_count,
        "changed_count": d.changed_count,
        "unchanged_count": d.unchanged_count,
        "added": dict(d.added),
        "removed": dict(d.removed),
        "changed": [
            {
                "key": c.key,
                "field_changes": {f: list(v) for f, v in c.field_changes.items()},
            }
            for c in d.changed
        ],
    }


def _render_object_section(object_diff: ObjectDiff) -> list[str]:
    lines = [
        f"### {object_diff.object_type}",
        "",
        f"- Added: {object_diff.added_count}",
        f"- Removed: {object_diff.removed_count}",
        f"- Changed: {object_diff.changed_count}",
        f"- Unchanged: {object_diff.unchanged_count}",
        "",
    ]

    if object_diff.added:
        lines.append("Added keys:")
        for key in list(object_diff.added.keys())[:10]:
            lines.append(f"- `{_md_escape(key)}`")
        lines.append("")

    if object_diff.removed:
        lines.append("Removed keys:")
        for key in list(object_diff.removed.keys())[:10]:
            lines.append(f"- `{_md_escape(key)}`")
        lines.append("")

    if object_diff.changed:
        lines.append("Changed records:")
        for change in object_diff.changed[:10]:
            field_bits = [
                f"{_md_escape(field)}: `{_md_escape(old)}` -> `{_md_escape(new)}`"
                for field, (old, new) in sorted(change.field_changes.items())[:5]
            ]
            lines.append(f"- `{_md_escape(change.key)}`: " + "; ".join(field_bits))
        lines.append("")

    return lines
