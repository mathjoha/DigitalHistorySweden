import re
import subprocess
import sys
from random import shuffle
from time import sleep

import requests
import yaml
from tqdm import tqdm

from get_gu import gu_parse
from get_lu import lu_parse
from get_mau import mau_parse
from get_oru import oru_parse
from get_su import su_parse
from get_umu import umu_parse
from get_uu import uu_parse
from find_candidates import load_candidates
from paths import projects, root, url_file
from project_to_yaml import write_project
from url_tools import host

sys.path.insert(0, str(root))
from proj_sort import write_projects  # noqa: E402


def load_urls():
    with open(projects, "r", encoding="utf8") as f:
        proj_txt = f.read()
    used_urls = set(re.findall(r"https://\S+\n", proj_txt))

    with open(url_file, "r", encoding="utf8") as f:
        lines = list(
            set(
                filter(lambda line: line != "" and line not in used_urls, f.readlines())
            )
        )

    shuffle(lines)

    with tqdm(total=len(lines)) as bar:
        while len(lines) > 0:
            line = lines.pop()
            yield line.strip()

            with open(url_file, "w", encoding="utf8") as f:
                f.writelines(sorted(lines))
            bar.update(1)
            # Sort and format as the pre-commit hook would, then commit
            with open(projects, "r", encoding="utf8") as f:
                write_projects(yaml.safe_load(f))
            subprocess.run(["git", "add", projects, url_file], check=True)
            subprocess.run(["git", "commit", "-m", f"Add {line.strip()}"], check=True)


# Anonymous Save Page Now allows 3 captures per minute (SPN2 API docs, 2026-07),
# so wait at least 20 s between saves, retries included.
SAVE_GAP = 25
WAYBACK_HEADERS = {
    "User-Agent": "digital-history.se project archiver (+https://www.digital-history.se)"
}


def retry_after(response, default=300):
    """Seconds to back off after a 429, from Retry-After if it is given."""
    try:
        return int(response.headers.get("Retry-After", default))
    except ValueError:
        return default


def archive(url, attempts=3):
    """Save url to the Wayback Machine and return the snapshot URL."""
    for _ in range(attempts):
        saved_response = requests.get(
            "https://web.archive.org/save/" + url, headers=WAYBACK_HEADERS, timeout=120
        )
        if saved_response.status_code == 429:
            sleep(retry_after(saved_response))
            continue
        saved_url = saved_response.url
        if saved_url.startswith("https://web.archive.org/web/"):
            # Accept redirects within the same site (trailing slash, welcome page)
            target = saved_url.split("/", 5)[5]
            if host(target) != host(url):
                raise RuntimeError(f"Snapshot is of another site: {saved_url}")
            return saved_url
        sleep(SAVE_GAP)
    # 520: the Wayback Machine could not fetch the page from its site
    raise RuntimeError(f"Save Page Now answered HTTP {saved_response.status_code}")


def kept_candidate(url):
    return next(
        (c for c in load_candidates() if c["url"] == url and c["decision"] == "keep"),
        None,
    )


def from_candidate(url):
    """Project data for a site without a parser, from its kept candidate."""
    candidate = kept_candidate(url)
    if candidate is None or not candidate["town"]:
        raise ValueError(f"No parser, and no kept candidate with a town, for {url}")
    return {
        "name": candidate["title"],
        "year": candidate["start"],
        "end": candidate["end"],
        "town": candidate["town"],
        "url": url,
    }


if __name__ == "__main__":
    assert b"On branch main" not in subprocess.check_output(["git", "status"])
    for i, url in enumerate(load_urls()):
        if i > 0:
            sleep(SAVE_GAP)

        if "portal.research.lu.se" in url:
            project_data = lu_parse(url)
        elif url.startswith("https://www.umu.se/en/research/projects/"):
            project_data = umu_parse(url)
        elif url.startswith("https://www.uu.se/en/research/research-projects/project"):
            project_data = uu_parse(url)
        elif url.startswith("https://www.gu.se/en/research"):
            project_data = gu_parse(url)
        elif url.startswith(
            "https://www.oru.se/english/research/research-projects/rp/?rdb="
        ):
            project_data = oru_parse(url)
        elif url.startswith("https://mau.se/en/research/projects/"):
            project_data = mau_parse(url)
        elif url.startswith("https://www.su.se/forskning/"):
            project_data = su_parse(url)
        else:
            project_data = from_candidate(url)

        # Website and grant found while reviewing the candidate
        if candidate := kept_candidate(url):
            if candidate.get("website"):
                project_data["website"] = candidate["website"]
            project_data["grants"] = [candidate["grant"]]

        write_project(project_data)
        archive(url)
