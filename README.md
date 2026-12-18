# Bellhaven sync

Keeps the CRM's picture of which facilities Bellhaven Senior Living owns in line with Bellhaven's own website.

It scrapes every community from the website, matches each one to a CRM account, and queues proposed changes in a local review app. A reviewer approves or rejects each one. **Only an approved proposal writes to the CRM.**

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env            # add your CRM token
.venv/bin/python pipeline.py    # scrape + match + queue proposals (writes nothing to the CRM)
.venv/bin/python app.py         # review app at http://127.0.0.1:5050
.venv/bin/python -m unittest -v # offline tests
```

## How it fits together

| File | Job |
|---|---|
| `bellhaven/scrape.py` | Finds community links on the homepage and every directory page (following the pager), then reads each detail page: name, street, city, state, zip, care offerings, phone. |
| `bellhaven/match.py` | Links each location to CRM accounts and turns every difference into a proposal with its evidence. Applies the billing SOP. |
| `bellhaven/store.py` | SQLite store of proposals and decisions. This is what makes re-runs safe. |
| `bellhaven/apply.py` | Carries out one approved proposal. Re-reads the account first and refuses if the CRM changed since the proposal was made. |
| `bellhaven/crm.py` | Thin API client. |
| `pipeline.py` | The daily job. |
| `app.py`, `templates/`, `static/` | The review app (Flask, server-rendered, no build step). |
| `deploy/crontab`, `.github/workflows/daily-sync.yml` | Schedule. |

## Matching

1. **Address first.** Same street in the same state, after normalizing ("Avenue" = "Ave", "Northwest" = "NW", "Pk" = "Pike"). City and zip are not required to agree, so a wrong zip surfaces as a fix rather than a miss.
2. **Name as a fallback, only when the CRM has no street** (a PO Box or blank): same name in the same city and state.
3. **A matching name with a different physical address is a different facility.** "Bellhaven of Carlisle" (PA) is not "Bellhaven of New Carlisle" (OH); the CRM's "Amberly Manor" in Colorado is not Bellhaven's in Hudson, OH. These show as *near misses* in the evidence so a reviewer can overrule.

Every location then lands in one of these:

| Outcome | What is proposed |
|---|---|
| Confident match, nothing differs | Nothing. Listed as "already correct". |
| Wrong parent, no billing lock | Re-parent to Bellhaven. |
| Wrong parent, revenue **and** outstanding AR | **CHOW (SOP):** leave the old account exactly as it is, create a new account under Bellhaven, set `chow_current_account` on the old one to the new id. |
| Outdated name, address or zip | Update to match the website. Formatting-only differences ("Lane" vs "Ln") are left alone. |
| Several accounts for one facility | Keep one, retire the rest: `duplicate_of_account` = survivor, status Inactive. |
| On the website, not in the CRM | Create it under Bellhaven. |
| Under Bellhaven in the CRM, not on the website | If another operator has an account at the same address, the facility was sold: apply the SOP (CHOW link to that account if billing is locked, otherwise retire as its duplicate). With no other evidence, set **Needs Review** with a note rather than retiring it. |

**Choosing which duplicate survives**, in order: has billing history (never retire an account billing depends on), already under Bellhaven, Active, most contacts, address written exactly as on the website, then lowest id so the choice is stable from run to run. A duplicate that itself has billing history is flagged Needs Review instead of retired.

**Notes.** Every write adds a dated `[bellhaven-sync]` line below the account's existing note, never replacing it. The one exception is the old account in a CHOW, which the SOP says to leave exactly as it is apart from the CHOW link.

## Safe re-runs

Each proposal has a key: a hash of its kind and the exact writes it would make (ignoring note text, which carries a date).

- Approved or rejected keys are **never proposed again**.
- Still-pending keys are refreshed with the latest evidence.
- A pending proposal the new run no longer produces (someone fixed it by hand) is marked **stale** and leaves the queue.
- Approved changes also change the CRM, so the next run sees them as correct.
- A rejection can be undone from History with **Reopen**, which puts the card back in the queue.
- An approval can be undone from History with **Undo**: the changed fields go back to their old values (only if nobody has changed them since), and a dated note records the undo. The API has no delete, so an account the approval created is marked Inactive instead. The card goes back in the queue.

Before writing, `apply.py` re-reads each account and checks the fields it will change still hold the values the proposal was based on. If not, nothing is written and the reviewer is asked to re-run.

## Schedule

`deploy/crontab` runs the pipeline at 06:00 Eastern on the machine that hosts the review app, so both share one decisions store. `.github/workflows/daily-sync.yml` is the hosted equivalent; there the store is carried between runs with the Actions cache, and in production it would be a shared database the review app also reads.
