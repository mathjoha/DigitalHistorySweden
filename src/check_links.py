"""Check every project link in projects.yaml.

For each project this records:
    url_status: live | dead
    archive:    closest Wayback Machine snapshot of the project page
                (live pages without one are saved to the Wayback Machine)
    checked:    date of the check
and the same for the project's own website, if it has one, as
website_status and website_archive.

If a page has moved (redirects to a different page, not just a trailing
slash or similar), url is updated and the old one kept in previous_urls.
It also reports (without applying) changes in name/year/end for sites that
have a parser. Run from src/:  uv run python check_links.py

    --apply-years   also write changed start/end years to projects.yaml
    --rearchive     save a fresh snapshot of every live page and record it,
                    skipping pages whose recorded snapshot is from the last
                    RECENT_DAYS days

Saves are paced for anonymous Save Page Now limits (3 per minute).
"""

import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

import requests
import yaml

from get_gu import gu_parse
from get_url import SAVE_GAP, WAYBACK_HEADERS, archive, retry_after
from get_lu import lu_parse
from get_oru import oru_parse
from get_su import su_parse
from get_umu import umu_parse
from get_uu import uu_parse
from paths import projects, root
from url_tools import moved_to

sys.path.insert(0, str(root))
from proj_sort import write_projects  # noqa: E402

PARSERS = [
    ("portal.research.lu.se", lu_parse),
    ("umu.se/en/research/projects", umu_parse),
    ("uu.se/en/research/research-projects", uu_parse),
    ("gu.se/en/research", gu_parse),
    ("oru.se/english", oru_parse),
    ("su.se/forskning", su_parse),
]

# Some sites answer 200 with a "page not found" page
SOFT_404 = re.compile(
    r"<title>[^<]*(404|not be found|not found|hittades inte|finns inte)", re.I
)
HEADERS = {"User-Agent": "Mozilla/5.0 (link check; https://www.digital-history.se)"}
# Prefer snapshots from around the original archiving run
ARCHIVE_TIMESTAMP = "20241124"
# Wayback lookup limits are undocumented; reports range from 24 to 60 per minute
LOOKUP_GAP = 3
# --rearchive skips pages that already have a snapshot this recent
RECENT_DAYS = 30
# Checked links: (link field, status field, archive field)
LINKS = (
    ("url", "url_status", "archive"),
    ("website", "website_status", "website_archive"),
)


def fetch(url):
    """Whether url is live, and the address it ends up at after redirects."""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=25)
    except requests.RequestException:
        return False, url
    live = resp.status_code == 200 and not SOFT_404.search(resp.text[:20000])
    return live, resp.url


def find_archive(url, timestamp=ARCHIVE_TIMESTAMP):
    for attempt in range(4):
        try:
            resp = requests.get(
                "https://archive.org/wayback/available",
                params={"url": url, "timestamp": timestamp},
                headers=WAYBACK_HEADERS,
                timeout=30,
            )
            if resp.status_code == 429:
                time.sleep(retry_after(resp))
                continue
            snapshot = resp.json().get("archived_snapshots", {}).get("closest")
            if snapshot and snapshot.get("available"):
                return snapshot["url"].replace("http://", "https://", 1)
            return None
        except (requests.RequestException, ValueError):
            time.sleep(5)
    raise RuntimeError(f"Wayback lookup failed for {url}")


def is_recent(snapshot):
    """Whether a Wayback snapshot URL was captured in the last RECENT_DAYS days."""
    match = snapshot and re.search(r"/web/(\d{8})", snapshot)
    if not match:
        return False
    taken = datetime.strptime(match.group(1), "%Y%m%d").date()
    return (date.today() - taken).days <= RECENT_DAYS


def recent_archive(url):
    """The newest snapshot of url if it is at most RECENT_DAYS old, else None."""
    snapshot = find_archive(url, timestamp=date.today().strftime("%Y%m%d"))
    return snapshot if is_recent(snapshot) else None


def find_changes(project):
    parse = next((fn for key, fn in PARSERS if key in project["url"]), None)
    if parse is None:
        return {}
    try:
        current = parse(project["url"])
    except Exception as e:
        return {"parse_error": f"{type(e).__name__}: {e}"}
    current["name"] = current["name"].strip()
    return {
        key: (project[key], current[key])
        for key in ("name", "year", "end")
        if current[key] != project[key]
    }


def check(project):
    """Check each link of a project; returns the link fields that moved."""
    moved = []
    for field, status, _ in LINKS:
        if not project.get(field):
            continue
        live, final_url = fetch(project[field])
        project[status] = "live" if live else "dead"
        new_url = live and moved_to(project[field], final_url)
        if new_url:
            project["previous_urls"] = project.get("previous_urls", []) + [
                project[field]
            ]
            project[field] = new_url
            moved.append(field)
    project["checked"] = date.today().isoformat()
    changes = find_changes(project) if project["url_status"] == "live" else {}
    return project, changes, moved


def archive_link(project, field, status, archive_field, moved, rearchive):
    """Find or make a Wayback snapshot of one link; True if it saved one."""
    url = project[field]
    if not project.get(archive_field):
        project[archive_field] = find_archive(url)
        time.sleep(LOOKUP_GAP)
    if field in moved:
        # The new address may already have been archived
        recent = recent_archive(url)
        time.sleep(LOOKUP_GAP)
        if recent:
            project[archive_field] = recent
            return False
    if project[status] != "live" or (project[archive_field] and not rearchive):
        return False
    # The recorded snapshot's own timestamp says when we last archived it
    if rearchive and is_recent(project[archive_field]):
        return False
    try:
        project[archive_field] = archive(url)
        print(f"Archived {url}", flush=True)
    except Exception as e:
        # A dropped connection can still have produced a capture
        time.sleep(LOOKUP_GAP)
        recent = recent_archive(url)
        if recent:
            project[archive_field] = recent
            print(f"Archived {url} (found after: {e})", flush=True)
        else:
            print(f"Could not archive {url}: {e}", flush=True)
    time.sleep(SAVE_GAP)
    return True


if __name__ == "__main__":
    with open(projects, "r", encoding="utf8") as f:
        project_dicts = yaml.safe_load(f)

    with ThreadPoolExecutor(6) as executor:
        results = list(executor.map(check, project_dicts))

    rearchive = "--rearchive" in sys.argv

    # Sequential and paced to stay within archive.org's rate limits
    for project, _, moved in results:
        for field, status, archive_field in LINKS:
            if project.get(field) and archive_link(
                project, field, status, archive_field, moved, rearchive
            ):
                # Save progress in case the run is interrupted
                write_projects(project_dicts)

    if "--apply-years" in sys.argv:
        for project, changes, _ in results:
            for key in ("year", "end"):
                if key in changes:
                    project[key] = changes[key][1]

    write_projects(project_dicts)

    dead = [p for p in project_dicts if p["url_status"] == "dead"]
    print(f"{len(project_dicts)} projects: {len(project_dicts) - len(dead)} live, {len(dead)} dead")

    for p in dead:
        print(f"  🪦 {p['name'][:60]}" + ("" if p.get("archive") else "  [NO ARCHIVE]"))

    no_archive = [
        (p[status], p[field])
        for p in project_dicts
        for field, status, archive_field in LINKS
        if p.get(field) and not p.get(archive_field)
    ]
    if no_archive:
        print(f"\n{len(no_archive)} pages without an archived copy:")
        for status, url in no_archive:
            print(f"  {status:4} {url}")

    moved = [(p, field) for p, _, m in results for field in m]
    if moved:
        print(f"\n{len(moved)} project pages have moved (address updated):")
        for p, field in moved:
            print(f"  {p['name'][:60]} ({field}) -> {p[field]}")

    changed = [(p, c) for p, c, _ in results if c]
    if changed:
        applied = "years applied" if "--apply-years" in sys.argv else "not applied"
        print(f"\n{len(changed)} live pages differ from projects.yaml ({applied}):")
        for p, c in changed:
            print(f"  {p['name'][:60]}")
            for key, value in c.items():
                print(f"      {key}: {value}")
