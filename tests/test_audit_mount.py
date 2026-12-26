"""Smoke test verifying sf-audit Blueprint mounts inside SF Change Ledger."""

from __future__ import annotations

from web.app import create_app


def test_audit_blueprint_mounted() -> None:
    app = create_app()
    client = app.test_client()

    home = client.get("/")
    assert home.status_code == 200
    assert b"/audit/" in home.data

    audit = client.get("/audit/")
    assert audit.status_code == 200
    assert b'href="/"' in audit.data

    snaps = client.get("/audit/api/snapshots")
    assert snaps.status_code == 200
    assert isinstance(snaps.get_json(), list)

    # DELETE without CSRF must be blocked
    blocked = client.delete("/audit/api/snapshots/nonexistent")
    assert blocked.status_code == 403
