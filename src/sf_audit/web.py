"""Flask Blueprint for sf-audit (mounted at /audit inside SF Change Ledger)."""

from __future__ import annotations

import json
import os
import queue
import secrets
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from flask import (
    Blueprint,
    Flask,
    Response,
    abort,
    jsonify,
    render_template,
    request,
    send_from_directory,
    session,
)

from .cli import run_compare
from .pull import DEFAULT_ENTITIES, PRESETS, pull_entities

audit_bp = Blueprint(
    "sf_audit",
    __name__,
    url_prefix="/audit",
    template_folder="templates",
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_jobs: dict[str, dict] = {}
_job_queues: dict[str, queue.Queue] = {}
_jobs_lock = threading.Lock()


def _snapshot_dir() -> Path:
    return Path(
        os.environ.get("SF_AUDIT_SNAPSHOTS", str(PROJECT_ROOT / "data" / "snapshots"))
    )


def _report_dir() -> Path:
    return Path(os.environ.get("SF_AUDIT_REPORTS", str(PROJECT_ROOT / "reports")))


def _csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


@audit_bp.app_context_processor
def _inject_audit_csrf():
    return {"csrf_token": _csrf_token}


@audit_bp.before_request
def _check_csrf():
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        expected = session.get("csrf_token", "")
        submitted = request.form.get("csrf_token") or request.headers.get(
            "X-CSRF-Token", ""
        )
        if not expected or not secrets.compare_digest(submitted, expected):
            abort(403, "CSRF token missing or invalid")


@audit_bp.after_request
def _add_security_headers(response):
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@audit_bp.route("/")
def index():
    return render_template(
        "sf_audit/index.html",
        snapshots=_list_snapshots(),
        reports=_list_reports(),
        presets=list(PRESETS.keys()),
    )


@audit_bp.route("/api/snapshots")
def api_snapshots():
    return jsonify(_list_snapshots())


@audit_bp.route("/api/snapshots/<name>", methods=["DELETE"])
def delete_snapshot(name: str):
    if ".." in name or "/" in name or "\\" in name:
        abort(400)
    snap_dir = _snapshot_dir().resolve()
    snap_path = (snap_dir / name).resolve()
    if not str(snap_path).startswith(str(snap_dir)):
        abort(403)
    if not snap_path.exists():
        abort(404)
    shutil.rmtree(snap_path)
    return jsonify({"ok": True})


@audit_bp.route("/pull", methods=["POST"])
def trigger_pull():
    data = request.get_json() or request.form.to_dict()
    base_url = data.get("url", "").strip()
    if not base_url:
        return jsonify({"error": "URL is required"}), 400

    snap_dir = _snapshot_dir()
    snap_dir.mkdir(parents=True, exist_ok=True)
    out_dir_name = data.get(
        "out_dir", f"snapshot-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    )
    out_dir = snap_dir / out_dir_name

    preset = data.get("preset", "")
    entities_str = data.get("entities", "")
    if preset and preset in PRESETS:
        entity_list = PRESETS[preset]
    elif entities_str:
        entity_list = [e.strip() for e in entities_str.split(",") if e.strip()]
    else:
        entity_list = DEFAULT_ENTITIES

    active_only = data.get("active_only", False)
    if isinstance(active_only, str):
        active_only = active_only.lower() in ("true", "1", "yes")

    job_id = str(uuid.uuid4())
    with _jobs_lock:
        _jobs[job_id] = {
            "status": "pending",
            "job_id": job_id,
            "out_dir": out_dir_name,
            "entities": entity_list,
            "started_at": time.time(),
            "events": [],
        }
        _job_queues[job_id] = queue.Queue()

    def emit(step, status, message, pct=0):
        event = {
            "step": step,
            "status": status,
            "message": message,
            "percent_complete": pct,
            "timestamp": datetime.now().isoformat(),
        }
        with _jobs_lock:
            if job_id in _jobs:
                _jobs[job_id]["last_event"] = event
                _jobs[job_id]["events"].append(event)
        if job_id in _job_queues:
            _job_queues[job_id].put(event)

    def run_pull():
        try:
            result = pull_entities(
                base_url=base_url,
                entities=entity_list,
                out_dir=out_dir,
                username=data.get("username") or None,
                password=data.get("password") or None,
                client_id=data.get("client_id") or None,
                client_secret=data.get("client_secret") or None,
                company_id=data.get("company_id") or None,
                token_url=data.get("token_url") or None,
                active_only=active_only,
                expand=data.get("expand"),
                verbose=False,
            )
            with _jobs_lock:
                _jobs[job_id]["status"] = "done" if result.get("success") else "error"
                _jobs[job_id]["result"] = result
                _jobs[job_id]["finished_at"] = time.time()
                if not result.get("success"):
                    _jobs[job_id]["error"] = result.get("error")
                    emit("error", "error", result.get("error", "Unknown error"), 0)
                else:
                    emit(
                        "done",
                        "success",
                        f"Pulled {result['total_records']} records to {out_dir_name}",
                        100,
                    )
        except Exception as exc:
            with _jobs_lock:
                _jobs[job_id]["status"] = "error"
                _jobs[job_id]["error"] = str(exc)
                _jobs[job_id]["finished_at"] = time.time()
            emit("error", "error", str(exc), 0)
        finally:
            if job_id in _job_queues:
                _job_queues[job_id].put(None)

    threading.Thread(target=run_pull, daemon=True).start()
    return jsonify({"job_id": job_id, "out_dir": out_dir_name})


@audit_bp.route("/pull/stream/<job_id>")
def pull_stream(job_id: str):
    with _jobs_lock:
        exists = job_id in _job_queues
    if not exists:
        abort(404)

    def generate():
        with _jobs_lock:
            q = _job_queues[job_id]
        while True:
            event = q.get()
            if event is None:
                yield f"data: {json.dumps({'done': True})}\n\n"
                break
            yield f"data: {json.dumps(event)}\n\n"
        with _jobs_lock:
            _job_queues.pop(job_id, None)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@audit_bp.route("/pull/status/<job_id>")
def pull_status(job_id: str):
    with _jobs_lock:
        job = _jobs.get(job_id)
    if not job:
        abort(404)
    return jsonify(job)


@audit_bp.route("/compare", methods=["POST"])
def trigger_compare():
    data = request.get_json() or request.form.to_dict()
    left = data.get("left", "").strip()
    right = data.get("right", "").strip()
    out_name = data.get(
        "out_name", f"report-{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
    )
    if not left or not right:
        return jsonify({"error": "Both left and right directories are required"}), 400

    snap_dir = _snapshot_dir()
    rep_dir = _report_dir()
    rep_dir.mkdir(parents=True, exist_ok=True)
    left_path = str(snap_dir / left)
    right_path = str(snap_dir / right)
    out_path = str(rep_dir / out_name)

    if not Path(left_path).exists():
        return jsonify({"error": f"Left directory not found: {left}"}), 400
    if not Path(right_path).exists():
        return jsonify({"error": f"Right directory not found: {right}"}), 400

    rc = run_compare(
        left=left_path,
        right=right_path,
        out=out_path,
        json_output=out_name.endswith(".json"),
    )
    if rc == 0:
        return jsonify(
            {"ok": True, "report_name": out_name, "content": Path(out_path).read_text()}
        )
    return jsonify({"error": f"Compare failed with exit code {rc}"}), 500


@audit_bp.route("/reports")
def list_reports():
    return jsonify(_list_reports())


@audit_bp.route("/reports/<path:name>")
def view_report(name: str):
    rep_dir = _report_dir()
    safe_name = Path(name).name
    report_path = rep_dir / safe_name
    if not report_path.exists():
        abort(404)
    if safe_name.endswith((".html", ".json")):
        return send_from_directory(str(rep_dir), safe_name)
    return render_template(
        "sf_audit/report_view.html",
        name=safe_name,
        content=report_path.read_text(),
        snapshots=_list_snapshots(),
        reports=_list_reports(),
    )


@audit_bp.route("/reports/<name>", methods=["DELETE"])
def delete_report(name: str):
    safe_name = Path(name).name
    report_path = _report_dir() / safe_name
    if not report_path.exists():
        abort(404)
    report_path.unlink()
    return jsonify({"ok": True})


def _list_snapshots() -> list[dict]:
    snap_dir = _snapshot_dir()
    if not snap_dir.exists():
        return []
    snapshots = []
    for d in sorted(snap_dir.iterdir()):
        if d.is_dir():
            files = list(d.glob("*.json")) + list(d.glob("*.csv"))
            record_count = 0
            for f in d.glob("*.json"):
                try:
                    record_count += len(json.loads(f.read_text()))
                except Exception:
                    pass
            snapshots.append(
                {
                    "name": d.name,
                    "path": str(d),
                    "entity_count": len({f.stem for f in files}),
                    "record_count": record_count,
                    "file_count": len(files),
                    "created": datetime.fromtimestamp(d.stat().st_mtime).strftime(
                        "%Y-%m-%d %H:%M"
                    ),
                }
            )
    return snapshots


def _list_reports() -> list[dict]:
    rep_dir = _report_dir()
    if not rep_dir.exists():
        return []
    return [
        {
            "name": f.name,
            "path": str(f),
            "size": f.stat().st_size,
            "created": datetime.fromtimestamp(f.stat().st_mtime).strftime(
                "%Y-%m-%d %H:%M"
            ),
        }
        for f in sorted(rep_dir.iterdir())
        if f.is_file() and f.suffix in (".md", ".json", ".html")
    ]


def create_app() -> Flask:
    standalone = Flask(__name__)
    standalone.secret_key = os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(24)
    standalone.register_blueprint(audit_bp)
    return standalone
