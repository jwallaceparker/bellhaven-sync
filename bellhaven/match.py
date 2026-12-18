"""Match website locations to CRM accounts and turn the differences into proposals.

A proposal is a plain dict:
    kind      what sort of change (rename, reparent, chow, create, duplicate, ...)
    title     one line for the reviewer
    evidence  list of reasons, in plain words
    ops       the API writes it would make, in order. Nothing runs until approved.
              {"op": "patch", "account_id": ..., "fields": {...}}
              {"op": "create", "fields": {...}}   later ops can use "$new" for its id
    before    {account_id: {field: current value}} for the fields it would change

Matching, strongest signal first:
  1. Same street address (normalized: "Lane" == "Ln", "West" == "W") in the same state.
     City and zip are not required to agree, so a wrong zip is caught as a fix.
  2. If the CRM street is a PO Box or blank, the same name in the same city and state.
  A name that agrees but a physical address that disagrees is treated as a
  different facility (e.g. Carlisle PA vs New Carlisle OH). Those show up as
  "near misses" in the evidence so a reviewer can overrule.
"""
import re
from datetime import date

from . import config, crm

ABBREV = {
    "street": "st", "avenue": "ave", "road": "rd", "drive": "dr", "lane": "ln",
    "boulevard": "blvd", "court": "ct", "place": "pl", "pk": "pike", "parkway": "pkwy",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northwest": "nw", "northeast": "ne", "southwest": "sw", "southeast": "se",
}
# Words that say nothing about which facility it is.
NAME_NOISE = {"bellhaven", "of", "at", "the", "and", "&", "-"}

TODAY = date.today().isoformat()


# ---------- normalizing ----------

def norm_street(s):
    words = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower()).split()
    return " ".join(ABBREV.get(w, w) for w in words)


def is_po_box(s):
    return not s or norm_street(s).startswith("po box")


def name_core(s):
    words = re.sub(r"[^a-z0-9& -]", " ", (s or "").lower()).split()
    return {w for w in words if w not in NAME_NOISE}


def name_similarity(a, b):
    a, b = name_core(a), name_core(b)
    return len(a & b) / len(a | b) if a | b else 0.0


def note(text):
    return f"{config.NOTE_TAG} {TODAY}: {text}"


def append_note(account, text):
    """The new note line only. apply.py adds it below whatever note the account
    has at the moment of approval, so two approved changes never overwrite each other."""
    return note(text)


# ---------- helpers on CRM data ----------

UNDONE_CREATE = "Created in error and undone from the review app"


def is_undone_create(a):
    """An account this tool created and a reviewer then undid. The API has no delete,
    so it stays in the CRM as Inactive with this note; matching ignores it."""
    return a.get("created_by_candidate") and a["status"] == "Inactive" and UNDONE_CREATE in (a.get("note") or "")


def money(a):
    return f"revenue ${a['lifetime_revenue']:,}, AR ${a['outstanding_ar']:,}"


def has_billing_lock(a):
    """The SOP: revenue history AND outstanding AR means the old account must be preserved."""
    return a["lifetime_revenue"] > 0 and a["outstanding_ar"] > 0


def describe(a):
    return (f"{a['name']} [{a['account_id']}] under {a['parent_name'] or 'no parent'}, "
            f"{a['billing_street']}, {a['billing_city']}, {a['billing_state']} {a['billing_zip']}, "
            f"{a['status']}, {money(a)}")


def site_fields(loc, parent_id):
    """CRM fields for a website location, used when creating an account."""
    return {
        "name": loc["name"],
        "parent_id": parent_id,
        "billing_street": loc["street"],
        "billing_city": loc["city"],
        "billing_state": loc["state"],
        "billing_zip": loc["zip"],
        "care_type": loc["care_types"][0] if loc["care_types"] else "",
        "phone": loc["phone"],
        "status": "Active",
    }


# ---------- the matcher ----------

class Matcher:
    def __init__(self, locations, accounts):
        self.locations = locations
        self.accounts = accounts
        self.by_id = {a["account_id"]: a for a in accounts}
        parent_ids = {a["parent_id"] for a in accounts if a["parent_id"]}
        self.parent_ids = parent_ids
        self.bellhaven = next(a for a in accounts if a["name"] == config.BELLHAVEN_PARENT_NAME)
        self._contacts = {}
        self.proposals = []
        self.in_sync = []

    def facilities(self):
        """Accounts that represent a live facility record: not parent companies,
        not already retired as a duplicate, not already handed off by a CHOW."""
        return [a for a in self.accounts
                if a["account_id"] not in self.parent_ids
                and not a["name"].endswith("(Parent Account)")
                and not a["duplicate_of_account"]
                and not a["chow_current_account"]
                and not is_undone_create(a)]

    def contacts(self, account_id):
        if account_id not in self._contacts:
            self._contacts[account_id] = crm.count_contacts(account_id)
        return self._contacts[account_id]

    def candidates(self, loc):
        street = norm_street(loc["street"])
        hits = [a for a in self.facilities()
                if a["billing_state"] == loc["state"] and norm_street(a["billing_street"]) == street]
        if hits:
            return hits, "same street address"
        hits = [a for a in self.facilities()
                if is_po_box(a["billing_street"])
                and a["billing_city"].lower() == loc["city"].lower()
                and a["billing_state"] == loc["state"]
                and name_similarity(a["name"], loc["name"]) >= 0.6]
        return hits, "same name and city (CRM has no street address)"

    def near_misses(self, loc, exclude):
        out = []
        for a in self.facilities():
            if a["account_id"] in exclude:
                continue
            if name_similarity(a["name"], loc["name"]) >= 0.5 or (
                    a["billing_city"].lower() == loc["city"].lower() and a["billing_state"] == loc["state"]):
                out.append(a)
        return out

    def pick_survivor(self, group, loc):
        """Which copy of a duplicated facility to keep. In order:
        billing history (never retire an account billing depends on),
        already under Bellhaven, Active, most contacts, address written exactly
        as on the website, then lowest id so the choice is stable across runs."""
        bh = self.bellhaven["account_id"]
        tiers = [
            (lambda a: a["lifetime_revenue"] > 0, "it has billing history"),
            (lambda a: a["parent_id"] == bh, "it is already under Bellhaven"),
            (lambda a: a["status"] == "Active", "it is the active one"),
            (lambda a: self.contacts(a["account_id"]), "it has the most contacts"),  # only looked up if still tied
            (lambda a: a["billing_street"] == loc["street"], "its address is written exactly as on the website"),
        ]
        tied, reason = list(group), ""
        for tier, why in tiers:
            if len(tied) == 1:
                break
            best = max(tier(a) for a in tied)
            narrowed = [a for a in tied if tier(a) == best]
            if len(narrowed) < len(tied):
                reason = why
            tied = narrowed
        if len(tied) > 1:
            reason = "they tie on everything else, so the lowest account ID is kept to stay stable between runs"
        return sorted(tied, key=lambda a: a["account_id"])[0], reason

    def add(self, kind, title, evidence, ops, location=None, summary=""):
        before = {}
        for op in ops:
            if op["op"] == "patch" and op["account_id"] in self.by_id:
                acct = self.by_id[op["account_id"]]
                before[op["account_id"]] = {k: acct.get(k) for k in op["fields"]}
        # Names for any account ids the reviewer will see, so "0015QA..." reads as "Bellhaven Senior Living".
        labels = {}
        for op in ops:
            for v in [op.get("account_id"), *op["fields"].values(), *before.get(op.get("account_id"), {}).values()]:
                if isinstance(v, str) and v in self.by_id:
                    labels[v] = self.by_id[v]["name"]
        self.proposals.append({
            "kind": kind, "title": title, "summary": summary, "evidence": evidence, "ops": ops,
            "before": before, "location": location, "labels": labels,
        })

    # ----- per location -----

    def handle_location(self, loc):
        bh = self.bellhaven["account_id"]
        site = (f"Website: {loc['name']}, {loc['street']}, {loc['city']}, {loc['state']} {loc['zip']}, "
                f"offers {', '.join(loc['offerings'])} ({loc['url']})")
        group, how = self.candidates(loc)

        if not group:
            misses = self.near_misses(loc, set())
            ev = [site, "No CRM account at this address."]
            ev += [f"Near miss, not matched (different address): {describe(a)}" for a in misses]
            look_alike = next((a for a in misses if name_similarity(a["name"], loc["name"]) >= 0.5), None)
            summary = f"No CRM account at this address, so it's created under Bellhaven."
            if look_alike:
                summary = (f"The CRM's \"{look_alike['name']}\" is in {look_alike['billing_city']}, "
                           f"{look_alike['billing_state']} under {look_alike['parent_name'] or 'no parent'}. That's a "
                           f"different place, so Bellhaven's in {loc['city']}, {loc['state']} is created.")
            self.add("create", f"Create {loc['name']} under Bellhaven", ev,
                     [{"op": "create", "fields": {**site_fields(loc, bh),
                       "note": note(f"Created from Bellhaven website listing {loc['url']}.")}}], loc["slug"],
                     summary=summary)
            return set()

        survivor, why_kept = self.pick_survivor(group, loc)
        matched = {a["account_id"] for a in group}
        base_ev = [site, f"Matched by {how}: {describe(survivor)}"]

        # Duplicates: every other account at this facility points at the survivor.
        for a in group:
            if a is survivor:
                continue
            ev = [site, f"Same facility ({how}).", f"Keeping: {describe(survivor)}",
                  f"Retiring: {describe(a)}"]
            looked_up = [x for x in group if x["account_id"] in self._contacts]
            if looked_up:
                ev.append("Tied on billing, parent and status; contact counts: " + ", ".join(
                    f"{x['name']} has {self._contacts[x['account_id']]}" for x in looked_up))
            if a["lifetime_revenue"] > 0:
                ev.append("This copy has billing history, so it is flagged for a human instead of retired.")
                self.add("needs_review", f"Possible duplicate with billing history: {a['name']}", ev,
                         [{"op": "patch", "account_id": a["account_id"], "fields": {
                             "status": "Needs Review",
                             "note": append_note(a, f"Possible duplicate of {survivor['account_id']} "
                                                    f"({survivor['name']}); has billing history, check before retiring.")}}],
                         loc["slug"],
                         summary=f"Looks like a duplicate of {survivor['name']}, but it has billing history, "
                                 f"so it's flagged for a person to check instead of retired.")
            else:
                self.add("duplicate", f"Mark duplicate: {a['name']} -> {survivor['name']}", ev,
                         [{"op": "patch", "account_id": a["account_id"], "fields": {
                             "duplicate_of_account": survivor["account_id"],
                             "status": "Inactive",
                             "note": append_note(a, f"Duplicate of {survivor['account_id']} ({survivor['name']}), "
                                                    f"same address on the Bellhaven website.")}}],
                         loc["slug"],
                         summary=f"{len(group)} accounts at one address. It keeps {survivor['name']} under "
                                 f"{survivor['parent_name'] or 'no parent'} because {why_kept}, and retires this one "
                                 f"under {a['parent_name'] or 'no parent'}.")

        changed = False

        # Wrong parent: the SOP decides between re-parenting and a CHOW.
        if survivor["parent_id"] != bh:
            changed = True
            ev = base_ev + [f"Parent is {survivor['parent_name'] or 'none'}, website lists it as Bellhaven.",
                            f"Billing check: {money(survivor)}."]
            if has_billing_lock(survivor):
                ev.append("SOP: revenue history AND outstanding AR, so the old account stays exactly as it is. "
                          "A new account is created under Bellhaven and the old one points to it.")
                self.add("chow", f"Change of ownership: {loc['name']} (new account under Bellhaven)", ev, [
                    {"op": "create", "fields": {**site_fields(loc, bh), "note": note(
                        f"Created for change of ownership from {survivor['account_id']} "
                        f"({survivor['parent_name']}). Website: {loc['url']}")}},
                    {"op": "patch", "account_id": survivor["account_id"],
                     "fields": {"chow_current_account": "$new"}},
                ], loc["slug"],
                    summary=f"It's under {survivor['parent_name']} and has revenue and money owed, so the billing "
                            f"rule applies: the old account stays untouched, a new one is created under Bellhaven, "
                            f"and the old one points to it.")
                return matched  # the old account is left alone: no renames or address fixes on it
            ev.append("SOP: not both revenue and AR, so re-parent the existing account directly.")
            self.add("reparent", f"Move {survivor['name']} to Bellhaven", ev,
                     [{"op": "patch", "account_id": survivor["account_id"], "fields": {
                         "parent_id": bh,
                         "note": append_note(survivor, f"Re-parented from {survivor['parent_name'] or 'no parent'} "
                                                       f"to Bellhaven; listed on {loc['url']}.")}}], loc["slug"],
                     summary=f"It's under {survivor['parent_name'] or 'no parent'}, but Bellhaven's website lists it. "
                             + ("It has revenue but nothing owed" if survivor["lifetime_revenue"] > 0
                                else "It has no billing history" if survivor["outstanding_ar"] == 0
                                else "It has money owed but no revenue history")
                             + ", so the billing rule says just move it to Bellhaven.")

        # Name.
        if survivor["name"] != loc["name"]:
            changed = True
            self.add("rename", f"Rename {survivor['name']} -> {loc['name']}",
                     base_ev + ["The website is the source of truth for the current name."],
                     [{"op": "patch", "account_id": survivor["account_id"], "fields": {
                         "name": loc["name"],
                         "note": append_note(survivor, f"Renamed from '{survivor['name']}' to match the website.")}}],
                     loc["slug"],
                     summary=f"Same address. The website calls it \"{loc['name']}\", so the CRM name is updated to match.")

        # Address. Formatting-only differences ("Lane" vs "Ln") are left alone.
        addr = {}
        if norm_street(survivor["billing_street"]) != norm_street(loc["street"]):
            addr["billing_street"] = loc["street"]
        if survivor["billing_city"].lower() != loc["city"].lower():
            addr["billing_city"] = loc["city"]
        if survivor["billing_zip"] != loc["zip"]:
            addr["billing_zip"] = loc["zip"]
        if addr:
            changed = True
            old = f"{survivor['billing_street']}, {survivor['billing_city']} {survivor['billing_zip']}"
            self.add("address", f"Fix address for {loc['name']}",
                     base_ev + ["Fields that differ: " + ", ".join(addr)],
                     [{"op": "patch", "account_id": survivor["account_id"], "fields": {
                         **addr, "note": append_note(survivor, f"Address updated from website; was '{old}'.")}}],
                     loc["slug"],
                     summary=("The CRM has a PO Box. The website's street address replaces it, and the PO Box is "
                              "kept in the note." if is_po_box(survivor["billing_street"]) else
                              "Same facility, but the CRM's " + " and ".join(f.replace("billing_", "") for f in addr)
                              + " differs from the website, so it's updated. The old value is kept in the note."))

        # Care type: CRM holds one value; flag it only if it is not among the website's offerings.
        if loc["care_types"] and survivor["care_type"] not in loc["care_types"]:
            changed = True
            self.add("care_type", f"Care type for {loc['name']}: {survivor['care_type'] or 'blank'} -> {loc['care_types'][0]}",
                     base_ev, [{"op": "patch", "account_id": survivor["account_id"], "fields": {
                         "care_type": loc["care_types"][0],
                         "note": append_note(survivor, f"Care type updated from website offerings: "
                                                       f"{', '.join(loc['offerings'])}.")}}], loc["slug"],
                     summary=f"The website offers {', '.join(loc['offerings'])}, not {survivor['care_type'] or 'what the CRM says'}, so the care type is updated.")

        # Status: on the website means operating.
        if survivor["status"] != "Active":
            changed = True
            self.add("status", f"Reactivate {survivor['name']}", base_ev + ["Listed on the website, so it is operating."],
                     [{"op": "patch", "account_id": survivor["account_id"], "fields": {
                         "status": "Active", "note": append_note(survivor, "Reactivated: listed on the Bellhaven website.")}}],
                     loc["slug"], summary="It's marked inactive, but it's listed on the website, so it's reactivated.")

        if not changed and len(group) == 1:
            self.in_sync.append({"location": loc["slug"], "name": loc["name"], "account_id": survivor["account_id"]})
        return matched

    # ----- Bellhaven accounts with no website listing -----

    def handle_orphan(self, a):
        street = norm_street(a["billing_street"])
        others = [o for o in self.facilities()
                  if o["account_id"] != a["account_id"]
                  and o["parent_id"] != self.bellhaven["account_id"]
                  and o["billing_state"] == a["billing_state"]
                  and street and norm_street(o["billing_street"]) == street]
        ev = [f"Under Bellhaven in the CRM: {describe(a)}", "Not listed anywhere on the Bellhaven website."]

        if others:
            new_owner = others[0]
            ev.append(f"Another operator's account is at the same address: {describe(new_owner)}")
            ev.append(f"Billing check: {money(a)}.")
            if has_billing_lock(a):
                ev.append("SOP: revenue history AND outstanding AR, so this account stays exactly as it is and "
                          "points to the new owner's existing account. No new account is needed.")
                self.add("chow", f"Change of ownership: {a['name']} -> {new_owner['name']}", ev,
                         [{"op": "patch", "account_id": a["account_id"],
                           "fields": {"chow_current_account": new_owner["account_id"]}}],
                         summary=f"Gone from Bellhaven's website, and {new_owner['parent_name']} has an account at the "
                                 f"same address, so it was sold. It has revenue and money owed, so the billing rule "
                                 f"applies: it stays untouched and points to {new_owner['name']}.")
            else:
                ev.append("SOP: not both revenue and AR, and the new owner already has an account here, "
                          "so this copy is retired as a duplicate of it.")
                self.add("duplicate", f"Mark duplicate: {a['name']} -> {new_owner['name']}", ev,
                         [{"op": "patch", "account_id": a["account_id"], "fields": {
                             "duplicate_of_account": new_owner["account_id"], "status": "Inactive",
                             "note": append_note(a, f"No longer on the Bellhaven website; facility now held by "
                                                    f"{new_owner['parent_name']} as {new_owner['account_id']}.")}}],
                         summary=f"Gone from Bellhaven's website, and {new_owner['parent_name']} has an account at the "
                                 f"same address, so it was sold. No billing lock, so it's retired as a duplicate of "
                                 f"{new_owner['name']}.")
            return

        if a["status"] == "Needs Review":
            return
        ev.append("No other evidence it closed or sold, so a human checks rather than the tool retiring it.")
        self.add("not_on_website", f"Flag for review: {a['name']} (not on website)", ev,
                 [{"op": "patch", "account_id": a["account_id"], "fields": {
                     "status": "Needs Review",
                     "note": append_note(a, "No longer listed on the Bellhaven website. Confirm whether it "
                                            "closed, sold, or was renamed.")}}],
                 summary="Gone from Bellhaven's website with no sign it sold, so it's flagged for a person to "
                         "check rather than retired.")

    def run(self):
        matched = set()
        for loc in self.locations:
            matched |= self.handle_location(loc)
        bh = self.bellhaven["account_id"]
        for a in self.facilities():
            if a["parent_id"] == bh and a["account_id"] not in matched:
                self.handle_orphan(a)
        return self.proposals
