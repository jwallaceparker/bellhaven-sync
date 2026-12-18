"""The daily run: scrape the website, read the CRM, match, and queue proposals.

Writes nothing to the CRM. Proposals wait in bellhaven.db for a reviewer.
Safe to run any number of times: decided proposals are never re-queued.

    python pipeline.py
"""
import sys

from bellhaven import crm, scrape, store
from bellhaven.match import Matcher


def run(on_progress=None):
    report = on_progress or (lambda *a: None)
    locations = scrape.scrape(report)
    n = len(locations)
    report(n, n, "Reading the CRM")
    accounts = crm.list_accounts()
    report(n, n, "Matching locations to accounts")
    m = Matcher(locations, accounts)
    proposals = m.run()
    report(n, n, "Saving proposals")
    counts = store.sync(proposals, m.in_sync)
    return {"locations": len(locations), "accounts": len(accounts),
            "proposals": len(proposals), "in_sync": len(m.in_sync), **counts}


if __name__ == "__main__":
    try:
        r = run()
    except Exception as e:  # a daily job should fail loudly, not half-run
        print(f"Pipeline failed: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"{r['locations']} website locations, {r['accounts']} CRM accounts")
    print(f"{r['in_sync']} in sync, {r['proposals']} proposals this run: "
          f"{r['new']} new, {r['still_pending']} still pending, "
          f"{r['already_decided']} rejected earlier and left out, {r['stale']} no longer needed")
