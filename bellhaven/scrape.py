"""Scrape every Bellhaven community from the website.

Finds community links on the homepage and on every page of the directory
(following the pager), so a community linked only from the homepage is not missed.
"""
import html
import re
import time
import urllib.request

from . import config

# Website label -> CRM care_type value.
CARE_MAP = {
    "Short-Term Rehabilitation & Nursing": "Skilled Nursing",
    "Assisted Living": "Assisted Living",
    "Memory Support": "Memory Care",
    "Independent Living": "Independent Living",
}


def _get(path):
    with urllib.request.urlopen(config.BASE + path, timeout=30) as resp:
        return resp.read().decode()


def _community_slugs():
    slugs, seen_pages = [], set()
    pages = ["/", "/communities"]
    while pages:
        page = pages.pop(0)
        if page in seen_pages:
            continue
        seen_pages.add(page)
        text = _get(page)
        time.sleep(config.SCRAPE_PAUSE)
        for slug in re.findall(r'href="/communities/([^"?#]+)"', text):
            if slug not in slugs:
                slugs.append(slug)
        for nxt in re.findall(r'href="(/communities\?page=\d+)"', text):
            if nxt not in seen_pages:
                pages.append(nxt)
    return slugs


def _parse_detail(slug, text):
    body = text.split('<div class="wrap">', 1)[1].split("<footer>", 1)[0]
    name = html.unescape(re.search(r"<h1>(.*?)</h1>", body, re.S).group(1).strip())
    fields = {k.strip(): v for k, v in re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", body, re.S)}

    street, citystatezip = [html.unescape(p.strip()) for p in fields["Address"].split("<br>")]
    m = re.match(r"(.+),\s*([A-Z]{2})\s+(\d{5})", citystatezip)
    city, state, zipcode = m.group(1).strip(), m.group(2), m.group(3)

    offerings = [html.unescape(b) for b in re.findall(r'<span class="badge">(.*?)</span>', fields.get("Care Offerings", ""))]
    return {
        "slug": slug,
        "url": f"{config.BASE}/communities/{slug}",
        "name": name,
        "street": street,
        "city": city,
        "state": state,
        "zip": zipcode,
        "offerings": offerings,
        "care_types": [CARE_MAP.get(o, o) for o in offerings],
        "phone": re.sub(r"<[^>]+>", "", fields.get("Phone", "")).strip(),
    }


def scrape(on_progress=None):
    """on_progress(done, total, label) is called as pages are read, if given."""
    report = on_progress or (lambda *a: None)
    report(0, 0, "Finding communities on the website")
    slugs = _community_slugs()
    locations = []
    for i, slug in enumerate(slugs, 1):
        loc = _parse_detail(slug, _get(f"/communities/{slug}"))
        locations.append(loc)
        report(i, len(slugs), f"Reading website {i} / {len(slugs)} · {loc['name']}")
        time.sleep(config.SCRAPE_PAUSE)
    return locations
