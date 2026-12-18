"""Carry out one approved proposal against the CRM. Only the review app calls this.

Safety checks before writing:
  - every account it will change is re-read, and the fields it will change must
    still hold the values the proposal was based on. If someone edited the CRM
    in between, nothing is written and the reviewer is told to re-run.
Notes are added below the account's current note, never replacing it.
"""
from . import crm
from .match import UNDONE_CREATE


class Stale(Exception):
    pass


def _created_id(resp):
    if isinstance(resp, dict):
        if "account_id" in resp:
            return resp["account_id"]
        for k in ("data", "account"):
            if isinstance(resp.get(k), dict) and "account_id" in resp[k]:
                return resp[k]["account_id"]
    raise crm.CRMError(f"Could not find the new account id in the API response: {resp}")


def check_still_current(proposal):
    for account_id, fields in proposal["before"].items():
        live = crm.get_account(account_id)
        for field, expected in fields.items():
            if field == "note":
                continue
            if live.get(field) != expected:
                raise Stale(f"{account_id} {field} is now {live.get(field)!r}, proposal expected {expected!r}. "
                            f"Re-run the pipeline.")


def apply(proposal):
    check_still_current(proposal)
    new_id = None
    log = []
    for op in proposal["ops"]:
        fields = {k: (new_id if v == "$new" else v) for k, v in op["fields"].items()}
        if op["op"] == "create":
            resp = crm.create_account(fields)
            new_id = _created_id(resp)
            log.append({"op": "create", "account_id": new_id, "fields": fields})
        elif op["op"] == "patch":
            if "note" in fields:
                current = (crm.get_account(op["account_id"]).get("note") or "").strip()
                fields["note"] = (current + "\n" if current else "") + fields["note"]
            crm.update_account(op["account_id"], fields)
            log.append({"op": "patch", "account_id": op["account_id"], "fields": fields})
    return log


def undo(proposal, log):
    """Reverse an approved proposal, using what it actually wrote (log) and the values it replaced.

    Patches: the changed fields go back to their old values, if nobody has changed them since.
    Creates: the API has no delete, so the new account is marked Inactive with a note.
    Notes are never rewritten; a dated line records the undo.
    """
    before = proposal["before"]
    for entry in log:  # check everything first, then write, so an undo never half-runs
        if entry["op"] == "patch":
            live = crm.get_account(entry["account_id"])
            for field, value in entry["fields"].items():
                if field != "note" and live.get(field) != value:
                    raise Stale(f"{entry['account_id']} {field} changed since approval "
                                f"(now {live.get(field)!r}), so it is not undone automatically.")
    undone = []
    for entry in reversed(log):
        acct = crm.get_account(entry["account_id"])
        current_note = (acct.get("note") or "").strip()
        line = note_line("Undid an approved change from the review app.")
        if entry["op"] == "create":
            fields = {"status": "Inactive", "note": (current_note + "\n" if current_note else "") +
                      note_line(UNDONE_CREATE + "; no delete in the API.")}
        else:
            fields = {f: before.get(entry["account_id"], {}).get(f, "") for f in entry["fields"] if f != "note"}
            if "note" in entry["fields"]:
                fields["note"] = (current_note + "\n" if current_note else "") + line
        crm.update_account(entry["account_id"], fields)
        undone.append({"account_id": entry["account_id"], "fields": fields})
    return undone


def note_line(text):
    from .match import note
    return note(text)
