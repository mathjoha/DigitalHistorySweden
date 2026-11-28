"""Find candidate digital history projects in Swecris for review.

Swecris (https://www.vr.se/english/swecris.html) is the national database of
research grants (Vetenskapsrådet, RJ, Formas, Vinnova, ...). Its text search
matches literal substrings only, so this fetches every project in the
history-related subjects and filters them locally with DH_TERMS, plus a few
DH phrase searches across all subjects.

Candidates go to candidates.yaml at the repo root. Set `decision` to keep or
reject; reruns keep decisions, so the file records what has been reviewed.
Run from src/:

    uv run python find_candidates.py [--since YEAR]   find new candidates
    uv run python find_candidates.py --queue          add kept URLs to url.txt

Kept candidates need a `url` (the project page) before --queue picks them up.
Set SWECRIS_TOKEN if the public token below has been rotated (see
https://www.vr.se/english/swecris/swecris-api.html).

University portals were tried as a second source (2026-11) but their search
pages render with JavaScript or refuse scripts, so they are not searched here.
"""

import json
import os
import re
import sys
import time
from datetime import date

import requests
import yaml

from paths import projects, root, url_file

SWECRIS_SEARCH = "https://swecris-api.vr.se/v1/scp/search"
SWECRIS_TOKEN = os.environ.get("SWECRIS_TOKEN", "VRSwecrisAPI2026-1")
candidates_file = root / "candidates.yaml"

# SCB (SSIF) research subjects close to history
SUBJECTS = {
    "50203": "Economic History",
    "60101": "History",
    "60102": "Technology and Environmental History",
    "60103": "Archaeology",
    "60104": "History of Science and Ideas",
    "60105": "Classical Archaeology and Ancient History",
    "60304": "History of Religions",
    "60305": "History of Ideas",
    "60407": "Art History",
}
# Searched across all subjects; these are digital history by themselves
DH_PHRASES = [
    "digital history",
    "digital historia",
    "digital humanities",
    "digital humaniora",
    "digitala humaniora",
    "digital archaeology",
    "digital arkeologi",
]
# What makes a project in the subjects above a digital history candidate
DH_TERMS = re.compile(
    r"digit|text ?mining|textanalys|text analysis|maskininlärning|machine learning"
    r"|artificiell intelligens|artificial intelligence|(?-i:\bAI\b)|language models?"
    r"|språkmodell|språkteknolog|language technolog|computational|beräkningsbaserad"
    r"|(?-i:\bGIS\b)|geografiska informationssystem|geographic information"
    r"|(?-i:\bHTR\b)|handwritten text recognition|handskrift\w*igenkänning|(?-i:\bOCR\b)"
    r"|databas|database|dataset|datamängd|kvantitativ|quantitative"
    r"|nätverksanalys|network analysis|visuali[sz]|crowdsourc|\b3D\b"
    r"|virtual reality|virtuell|big data|stordata|korpus|corpus\b|corpora\b"
    r"|topic model|word embedding|linked (open )?data|webbarkiv|web archiv",
    re.I,
)
# Coordinating organisation (Swedish name) -> town in towns.json
TOWNS = {
    "Chalmers tekniska högskola": "Göteborg",
    "Göteborgs universitet": "Göteborg",
    "Högskolan i Borås": "Borås",
    "Högskolan i Skövde": "Skövde",
    "Karlstads universitet": "Karlstad",
    "KTH, Kungliga tekniska högskolan": "Stockholm",
    "Linköpings universitet": "Linköping",
    "Linnéuniversitetet": "Växjö",
    "Luleå tekniska universitet": "Luleå",
    "Lunds universitet": "Lund",
    "Malmö universitet": "Malmö",
    "Mittuniversitetet": "Sundsvall",
    "Stockholms universitet": "Stockholm",
    "Södertörns högskola": "Stockholm",
    "Umeå universitet": "Umeå",
    "Uppsala universitet": "Uppsala",
    "Riksarkivet": "Stockholm",
    "Stiftelsen Institutet för Framtidsstudier": "Stockholm",
    "Sveriges lantbruksuniversitet": "Uppsala",
    "Teologiska högskolan, Stockholm": "Stockholm",
    "Örebro Teologiska Högskola": "Örebro",
    "Örebro universitet": "Örebro",
}
REQUEST_GAP = 1


def swecris_search(**params):
    """Every result of a Swecris search, page by page."""
    params = {"size": 100, **params}
    page = 1
    while True:
        resp = requests.get(
            SWECRIS_SEARCH,
            params={**params, "page": page},
            headers={"Authorization": f"Bearer {SWECRIS_TOKEN}"},
            timeout=60,
        )
        if resp.status_code in (401, 403):
            sys.exit("Swecris refused the token: set SWECRIS_TOKEN (see docstring)")
        resp.raise_for_status()
        data = resp.json()
        yield from data["result"]
        if page * params["size"] >= data["total"]:
            return
        page += 1
        time.sleep(REQUEST_GAP)


def normalise(title):
    return re.sub(r"\W+", " ", title or "").strip().casefold()


def snippet(text, length=300):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= length else text[:length].rsplit(" ", 1)[0] + " …"


def to_candidate(project, matched):
    title = project.get("projectTitleEn") or project.get("projectTitleSv")
    organisation = project.get("coordinatingOrganisationNameSv") or ""
    return {
        "source": "swecris",
        "id": project["projectId"],
        "title": title.strip(),
        "title_sv": (project.get("projectTitleSv") or "").strip(),
        "start": int(project["projectStartDate"][:4]),
        "end": int(project["projectEndDate"][:4]),
        "organisation": organisation,
        "town": TOWNS.get(organisation, ""),
        "funder": project.get("fundingOrganisationNameEn") or "",
        "matched": sorted(matched, key=str.casefold),
        "abstract": snippet(
            project.get("projectAbstractEn") or project.get("projectAbstractSv")
        ),
        "url": "",
        "decision": "",
    }


def find(since):
    """New Swecris candidates starting in or after since, keyed by project id."""
    years = [str(y) for y in range(since, date.today().year + 2)]
    found = {}

    for scb, subject in SUBJECTS.items():
        for project in swecris_search(**{"scbIds[]": scb, "year[]": years}):
            text = " ".join(
                project.get(key) or ""
                for key in (
                    "projectTitleSv",
                    "projectTitleEn",
                    "projectAbstractSv",
                    "projectAbstractEn",
                )
            )
            matched = {m.group(0).lower() for m in DH_TERMS.finditer(text)}
            if matched:
                found.setdefault(project["projectId"], (project, set()))[1].update(
                    matched
                )
        print(f"{subject}: {len(found)} candidates so far", flush=True)
        time.sleep(REQUEST_GAP)

    for phrase in DH_PHRASES:
        for project in swecris_search(searchText=phrase, **{"year[]": years}):
            found.setdefault(project["projectId"], (project, set()))[1].add(phrase)
        time.sleep(REQUEST_GAP)
    print(f"With DH phrase searches: {len(found)} candidates", flush=True)

    return {pid: to_candidate(p, m) for pid, (p, m) in found.items()}


def load_candidates():
    if not candidates_file.exists():
        return []
    with open(candidates_file, "r", encoding="utf8") as f:
        return yaml.safe_load(f) or []


def write_candidates(candidates):
    # Undecided first, strongest matches first
    candidates.sort(
        key=lambda c: (bool(c["decision"]), -len(c["matched"]), -c["start"], c["title"])
    )
    with open(candidates_file, "w", encoding="utf8") as f:
        yaml.safe_dump(candidates, f, allow_unicode=True, sort_keys=False, width=88)


def queue():
    """Append the URLs of kept candidates to url.txt."""
    with open(projects, "r", encoding="utf8") as f:
        listed = f.read()
    with open(url_file, "r", encoding="utf8") as f:
        queued = {line.strip() for line in f}

    kept = [c for c in load_candidates() if c["decision"] == "keep"]
    new = [
        c["url"] for c in kept if c["url"] and c["url"] not in queued | {""}
        and c["url"] not in listed
    ]
    with open(url_file, "a", encoding="utf8") as f:
        f.writelines(url + "\n" for url in new)
    print(f"Queued {len(new)} URLs in url.txt")

    missing = [c for c in kept if not c["url"]]
    if missing:
        print(f"{len(missing)} kept candidates still need a url:")
        for c in missing:
            print(f"  {c['id']}  {c['title'][:70]}")


if __name__ == "__main__":
    if "--queue" in sys.argv:
        queue()
        sys.exit()

    since = int(sys.argv[sys.argv.index("--since") + 1]) if "--since" in sys.argv else 2024

    with open(projects, "r", encoding="utf8") as f:
        listed = {normalise(p["name"]) for p in yaml.safe_load(f)}

    candidates = load_candidates()
    known = {c["id"] for c in candidates}

    found = find(since)
    new = [
        c
        for pid, c in found.items()
        if pid not in known
        and normalise(c["title"]) not in listed
        and normalise(c["title_sv"]) not in listed
    ]
    write_candidates(candidates + new)

    with open(root / "towns.json", "r", encoding="utf8") as f:
        towns = {t["name"] for t in json.load(f)}
    no_town = sorted({c["organisation"] for c in new if c["town"] not in towns})

    print(f"\n{len(new)} new candidates added to {candidates_file.name}")
    if no_town:
        print("Organisations without a known town (add to TOWNS / towns.json):")
        for org in no_town:
            print(f"  {org}")
