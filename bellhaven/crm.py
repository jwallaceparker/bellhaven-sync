"""Thin client for the CRM sandbox API. Standard library only."""
import json
import urllib.error
import urllib.parse
import urllib.request

from . import config


class CRMError(Exception):
    pass


def _request(method, path, body=None, params=None):
    if not config.TOKEN:
        raise CRMError("BH_TOKEN is not set. Copy .env.example to .env and add your token.")
    url = config.API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + config.TOKEN)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        raise CRMError(f"{method} {path} -> {e.code}: {e.read().decode()[:500]}") from None


def list_accounts():
    """Every account, all pages."""
    out, page = [], 1
    while True:
        r = _request("GET", "/accounts", params={"page": page, "page_size": 100})
        out += r["data"]
        if len(out) >= r["total"] or not r["data"]:
            return out
        page += 1


def get_account(account_id):
    return _request("GET", f"/accounts/{account_id}")


def count_contacts(account_id):
    r = _request("GET", "/contacts", params={"account_id": account_id, "page_size": 1})
    return r.get("total", len(r.get("data", [])))


def update_account(account_id, fields):
    return _request("PATCH", f"/accounts/{account_id}", body=fields)


def create_account(fields):
    return _request("POST", "/accounts", body=fields)
