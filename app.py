"""Review app. Each proposed change is a card with its evidence and Approve / Reject.
Approve writes that one change to the CRM. Reject records the "no". Nothing else writes.

    .venv/bin/python app.py        then open http://127.0.0.1:5050
"""
import threading

from flask import Flask, flash, jsonify, redirect, render_template, request, url_for

import pipeline
from bellhaven import apply, config, crm, store

app = Flask(__name__)
app.secret_key = "local-review-app"

# Order the queue the way a reviewer thinks: ownership first, then cleanup, then cosmetics.
KIND_ORDER = ["chow", "reparent", "duplicate", "needs_review", "not_on_website", "create",
              "address", "rename", "care_type", "status"]
KIND_LABEL = {
    "chow": "Change of ownership (billing rule)", "reparent": "Move to Bellhaven",
    "duplicate": "Duplicate", "needs_review": "Needs a human", "not_on_website": "Not on website",
    "create": "New account", "address": "Address fix", "rename": "Rename",
    "care_type": "Care type", "status": "Reactivate",
}


def crm_link(account_id):
    return f"{config.BASE}/crm/{config.TOKEN}/accounts/{account_id}"


def back_to_queue():
    """Return to the group the reviewer was looking at (the hidden 'kind' field), or the full queue."""
    kind = request.form.get("kind") or request.args.get("kind")
    return redirect(url_for("queue", kind=kind) if kind else url_for("queue"))


@app.context_processor
def helpers():
    return {"crm_link": crm_link, "KIND_LABEL": KIND_LABEL}


@app.route("/")
def queue():
    pending = store.by_status("pending")
    pending.sort(key=lambda p: (KIND_ORDER.index(p["kind"]) if p["kind"] in KIND_ORDER else 99, p["title"]))
    groups = {}
    for p in pending:
        groups.setdefault(p["kind"], []).append(p)
    kind = request.args.get("kind") or None
    shown = [(k, rows) for k, rows in groups.items() if not kind or k == kind]
    failed = store.by_status("failed")
    decided = len(store.decided()) - len(failed)
    stats = {"decided": decided, "total": decided + len(pending) + len(failed)}
    return render_template("queue.html", pending=pending, groups=list(groups.items()), shown=shown,
                           kind=kind, stats=stats, run=store.last_run(), failed=failed)


@app.route("/history")
def history():
    return render_template("history.html", decided=store.decided(), stale=store.by_status("stale"))


@app.post("/p/<key>/approve")
def approve(key):
    p = store.get(key)
    if not p or p["status"] not in ("pending", "failed"):
        flash("That proposal is no longer pending.", "warn")
        return back_to_queue()
    try:
        log = apply.apply(p["payload"])
    except (apply.Stale, crm.CRMError) as e:
        store.decide(key, "failed", {"error": str(e)})
        flash(f"Not written: {e}", "error")
        return back_to_queue()
    store.decide(key, "approved", log)
    ids = ", ".join(entry["account_id"] for entry in log)
    flash(f"Approved and written to the CRM: {p['title']} ({ids})", "ok")
    return back_to_queue()


@app.post("/p/<key>/reject")
def reject(key):
    p = store.get(key)
    if p and p["status"] in ("pending", "failed"):
        store.decide(key, "rejected")
        flash(f"Rejected: {p['title']}. It will not be proposed again.", "ok")
    return back_to_queue()


@app.post("/p/<key>/reopen")
def reopen(key):
    """Undo a rejection: the card goes back in the queue."""
    p = store.get(key)
    if p and p["status"] == "rejected":
        store.decide(key, "pending")
        flash(f"Reopened: {p['title']}. It is back in the queue.", "ok")
    return redirect(url_for("history"))


@app.post("/p/<key>/undo")
def undo(key):
    """Reverse an approved change in the CRM and put the card back in the queue."""
    p = store.get(key)
    if not p or p["status"] != "approved":
        return redirect(url_for("history"))
    try:
        log = store.get_result(key)
        apply.undo(p["payload"], log)
    except (apply.Stale, crm.CRMError) as e:
        flash(f"Not undone: {e}", "error")
        return redirect(url_for("history"))
    store.decide(key, "pending")
    flash(f"Undone in the CRM: {p['title']}. It is back in the queue.", "ok")
    return redirect(url_for("history"))


# The pipeline takes ~25s (35 pages, read politely), so the button runs it in the
# background and the page polls /run/status to draw a progress bar.
RUN = {"running": False, "done": 0, "total": 0, "label": "", "message": None, "category": "ok"}
RUN_LOCK = threading.Lock()


def _run_in_background():
    def progress(done, total, label):
        RUN.update(done=done, total=total, label=label)
    try:
        r = pipeline.run(progress)
        RUN.update(category="ok", message=run_message(r))
    except Exception as e:
        RUN.update(category="error", message=f"Pipeline failed: {e}")
    finally:
        RUN["running"] = False


def run_message(r):
    """Say what the run found in the reviewer's terms. A change that was approved and applied
    is simply correct now, so the run no longer proposes it; that is not a 'skip'."""
    parts = [f"{r['in_sync']} already correct in the CRM",
             f"{r['new'] + r['still_pending']} waiting for review ({r['new']} new)"]
    if r["already_decided"]:
        parts.append(f"{r['already_decided']} you rejected found again and left out")
    if r["stale"]:
        parts.append(f"{r['stale']} no longer needed, removed from the queue")
    return "Pipeline ran: " + "; ".join(parts) + "."


@app.before_request
def deliver_run_result():
    if not RUN["running"] and RUN["message"] and request.endpoint in ("queue", "history"):
        flash(RUN["message"], RUN["category"])
        RUN["message"] = None


@app.post("/run")
def run_pipeline():
    with RUN_LOCK:
        if not RUN["running"]:
            RUN.update(running=True, done=0, total=0, label="Starting", message=None)
            threading.Thread(target=_run_in_background, daemon=True).start()
    return redirect(request.referrer or url_for("queue"))


@app.get("/run/status")
def run_status():
    return jsonify({k: RUN[k] for k in ("running", "done", "total", "label")})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5050, debug=True)
