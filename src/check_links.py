"""Check every project link in projects.yaml.

For each project this records:
    url_status: live | dead
    archive:    closest Wayback Machine snapshot of the project page
                (live pages without one are saved to the Wayback Machine)
    checked:    date of the check

and reports (without applying) changes in name/year/end for sites that
have a parser. Run from src/:  uv run python check_links.py

    --apply-years   also write changed start/end years to projects.yaml
"""

import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import requests
import yaml

from get_gu import gu_parse
from get_url import archive
from get_lu import lu_parse
from get_oru import oru_parse
from get_su import su_parse
from get_umu import umu_parse
from get_uu import uu_parse
from paths import projects, root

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


def is_live(url):
    try:
        resp = requests.get(url, headers=HEADERS, timeout=25)
    except requests.RequestException:
        return False
    return resp.status_code == 200 and not SOFT_404.search(resp.text[:20000])


def find_archive(url):
    for attempt in range(4):
        try:
            resp = requests.get(
                "https://archive.org/wayback/available",
                params={"url": url, "timestamp": ARCHIVE_TIMESTAMP},
                timeout=30,
            )
            if resp.status_code == 429:
                time.sleep(10 * (attempt + 1))
                continue
            snapshot = resp.json().get("archived_snapshots", {}).get("closest")
            if snapshot and snapshot.get("available"):
                return snapshot["url"].replace("http://", "https://", 1)
            return None
        except (requests.RequestException, ValueError):
            time.sleep(5)
    raise RuntimeError(f"Wayback lookup failed for {url}")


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
    project["url_status"] = "live" if is_live(project["url"]) else "dead"
    project["checked"] = date.today().isoformat()
    changes = find_changes(project) if project["url_status"] == "live" else {}
    return project, changes


if __name__ == "__main__":
    with open(projects, "r", encoding="utf8") as f:
        project_dicts = yaml.safe_load(f)

    with ThreadPoolExecutor(6) as executor:
        results = list(executor.map(check, project_dicts))

    # Sequential and paced to be gentle on archive.org
    for project in project_dicts:
        if not project.get("archive"):
            project["archive"] = find_archive(project["url"])
            time.sleep(1.5)
        if not project["archive"] and project["url_status"] == "live":
            try:
                project["archive"] = archive(project["url"])
                print(f"Archived {project['url']}")
            except Exception as e:
                print(f"Could not archive {project['url']}: {e}")
            time.sleep(10)

    if "--apply-years" in sys.argv:
        for project, changes in results:
            for key in ("year", "end"):
                if key in changes:
                    project[key] = changes[key][1]

    write_projects(project_dicts)

    dead = [p for p in project_dicts if p["url_status"] == "dead"]
    print(f"{len(project_dicts)} projects: {len(project_dicts) - len(dead)} live, {len(dead)} dead")

    for p in dead:
        print(f"  🪦 {p['name'][:60]}" + ("" if p.get("archive") else "  [NO ARCHIVE]"))

    no_archive = [p for p in project_dicts if not p.get("archive")]
    if no_archive:
        print(f"\n{len(no_archive)} projects without an archived copy:")
        for p in no_archive:
            print(f"  {p['url_status']:4} {p['url']}")

    changed = [(p, c) for p, c in results if c]
    if changed:
        applied = "years applied" if "--apply-years" in sys.argv else "not applied"
        print(f"\n{len(changed)} live pages differ from projects.yaml ({applied}):")
        for p, c in changed:
            print(f"  {p['name'][:60]}")
            for key, value in c.items():
                print(f"      {key}: {value}")
