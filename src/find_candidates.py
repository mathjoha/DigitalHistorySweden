"""Find candidate digital history projects in Swecris for review.

Swecris (https://www.vr.se/english/swecris.html) is the national database of
research grants (Vetenskapsrådet, RJ, Formas, Vinnova, ...). Its text search
matches literal substrings only, so this fetches every project in the
history-related subjects and filters them locally with DH_TERMS, plus a few
DH phrase searches across all subjects.

Candidates go to candidates.yaml at the repo root. Set `decision` to keep,
reject, maybe (needs a closer look) or duplicate (already listed: set
`listed_as` to the listed project's name, and the candidate's grant is added to
that project's `grants`); `notes` is free text. Reruns refresh the Swecris
fields but keep decision, url, notes and listed_as, so the file records what
has been reviewed. Projects whose grant is already listed are skipped. To help spot duplicates each candidate may carry
`possible_duplicate` (a listed project with a similar title), `same_pi`
(other candidates with the same principal investigator) and `pi_listed`
(listed projects led by the same PI: a follow-up, or the same project under
another title). Listed projects are matched to Swecris by title, which only
works where the titles agree.

`organisation` and `town` are where the grant was awarded; projects move with
their PI, so the project page (and its parser) decides the town that is used.
Run from src/:

    uv run python find_candidates.py [--since YEAR]   find new candidates
    uv run python find_candidates.py --queue          add kept URLs to url.txt
    uv run python find_candidates.py --funders        refresh funders.yaml

Grants are written FUNDER:reference, e.g. VR:2023-01365 for the Swecris
project 2023-01365_VR; funders.yaml lists the funder codes. --funders adds and
updates the funders indexed by Swecris and leaves hand-added funders and
fields (url, grant_url) alone.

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
from functools import cache

import requests
import yaml

from paths import projects, root, url_file

sys.path.insert(0, str(root))
from proj_sort import write_projects  # noqa: E402

SWECRIS_SEARCH = "https://swecris-api.vr.se/v1/scp/search"
SWECRIS_TOKEN = os.environ.get("SWECRIS_TOKEN", "VRSwecrisAPI2026-1")
candidates_file = root / "candidates.yaml"
funders_file = root / "funders.yaml"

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
    "Högskolan i Halmstad": "Halmstad",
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
    # Companies and institutes: where they are registered
    "Deep Vision AB": "Helsingborg",  # Ödåkra
    "Planetary Stewardship International AB": "Stockholm",
    "RISE Research Institutes of Sweden": "Borås",
    "SAAB Aktiebolag": "Linköping",
    "Svenska institutet i Rom": "Stockholm",  # in Rome, which is off the map
}
REQUEST_GAP = 1
# Words too common in project titles to suggest a duplicate
STOPWORDS = set(
    "a an and as at by for from in into of on the to with history historical"
    " digital project sweden swedish 1800 1900 och i av en ett för till med om"
    " på som det den de historia svensk svenska sverige".split()
)
# Fields a rerun leaves alone
REVIEW_FIELDS = ("url", "website", "decision", "notes", "listed_as")


def swecris_search(max_pages=None, **params):
    """Every result of a Swecris search, page by page (up to max_pages)."""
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
        if page * params["size"] >= data["total"] or page == max_pages:
            return
        page += 1
        time.sleep(REQUEST_GAP)


def normalise(title):
    return re.sub(r"\W+", " ", title or "").strip().casefold()


def title_words(title):
    return {
        w for w in re.findall(r"\w+", (title or "").casefold())
        if w not in STOPWORDS and len(w) > 2
    }


def similar_titles(a, b):
    """At least two distinctive shared words, covering most of the shorter title."""
    a, b = title_words(a), title_words(b)
    shared = a & b
    return len(shared) >= 2 and len(shared) >= 0.6 * min(len(a), len(b))


@cache
def load_funders():
    if not funders_file.exists():
        return ()
    with open(funders_file, "r", encoding="utf8") as f:
        return tuple(yaml.safe_load(f) or ())


def grant_id(project_id):
    """FUNDER:reference for a Swecris project id such as 2023-01365_VR."""
    reference, suffix = project_id.rsplit("_", 1)
    code = next((f["id"] for f in load_funders() if f.get("swecris") == suffix), None)
    if code is None:
        sys.exit(f"Unknown Swecris funder {suffix!r}: run with --funders")
    return f"{code}:{reference}"


def refresh_funders():
    """Add or update the funders indexed by Swecris in funders.yaml."""
    resp = requests.get(
        "https://swecris-api.vr.se/v1/funders",
        headers={"Authorization": f"Bearer {SWECRIS_TOKEN}"},
        timeout=300,
    )
    resp.raise_for_status()
    funders = {f.get("org_nr") or f["id"]: dict(f) for f in load_funders()}
    seen = set()
    for row in resp.json():
        org_nr = row["fundingOrganisationId"]
        if org_nr in seen:
            continue
        seen.add(org_nr)
        suffix = row["projectId"].rsplit("_", 1)[1]
        funder = funders.setdefault(
            org_nr, {"id": suffix, "url": "", "grant_url": ""}
        )
        funder.update(
            name=row["fundingOrganisationNameEn"].strip(),
            name_sv=row["fundingOrganisationNameSv"].strip(),
            org_nr=org_nr,
            swecris=suffix,
        )
    keys = ("id", "name", "name_sv", "url", "org_nr", "swecris", "grant_url")
    funders = sorted(
        ({k: f.get(k, "") for k in keys} for f in funders.values()),
        key=lambda f: f["id"].casefold(),
    )
    with open(funders_file, "w", encoding="utf8") as f:
        yaml.safe_dump(funders, f, allow_unicode=True, sort_keys=False)
    print(f"{len(funders)} funders in {funders_file.name}")


def record_duplicates(candidates, listed):
    """Add the grants of candidates marked duplicate to their listed project."""
    by_name = {p["name"].strip(): p for p in listed}
    changed = False
    for c in candidates:
        if c["decision"] != "duplicate":
            continue
        project = by_name.get((c.get("listed_as") or "").strip())
        if project is None:
            print(f"Duplicate {c['id']} has no listed_as matching a project name")
            continue
        grants = project.setdefault("grants", [])
        if c["grant"] not in grants:
            grants.append(c["grant"])
            changed = True
    if changed:
        write_projects(listed)


def principal_investigator(project):
    people = project.get("peopleList") or []
    names = [p["fullName"] for p in people if p.get("roleEn") == "Principal Investigator"]
    return ", ".join(names)


def snippet(text, length=300):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= length else text[:length].rsplit(" ", 1)[0] + " …"


def to_candidate(project, matched):
    title = project.get("projectTitleEn") or project.get("projectTitleSv")
    organisation = project.get("coordinatingOrganisationNameSv") or ""
    return {
        "source": "swecris",
        "id": project["projectId"],
        "grant": grant_id(project["projectId"]),
        "title": title.strip(),
        "title_sv": (project.get("projectTitleSv") or "").strip(),
        "start": int(project["projectStartDate"][:4]),
        "end": int(project["projectEndDate"][:4]),
        "pi": principal_investigator(project),
        "organisation": organisation,
        "town": TOWNS.get(organisation, ""),
        "funder": project.get("fundingOrganisationNameEn") or "",
        "matched": sorted(matched, key=str.casefold),
        "abstract": snippet(
            project.get("projectAbstractEn") or project.get("projectAbstractSv")
        ),
        "url": "",
        "decision": "",
        "notes": "",
        "listed_as": "",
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


def listed_pis(listed, since):
    """PI -> names of listed projects, for those found in Swecris by title."""
    pis = {}
    for project in listed:
        if project["end"] < since:
            continue
        name = normalise(project["name"])
        for hit in swecris_search(
            max_pages=1, searchText=project["name"].strip(), size=20
        ):
            titles = normalise(hit.get("projectTitleEn")) + " | "
            titles += normalise(hit.get("projectTitleSv"))
            if name in titles and (pi := principal_investigator(hit)):
                pis.setdefault(pi, set()).add(project["name"].strip())
        time.sleep(REQUEST_GAP / 2)
    return pis


def load_candidates():
    if not candidates_file.exists():
        return []
    with open(candidates_file, "r", encoding="utf8") as f:
        return yaml.safe_load(f) or []


def write_candidates(candidates):
    # Undecided first, then maybe, then decided; strongest matches first
    order = {"": 0, "maybe": 1}
    candidates.sort(
        key=lambda c: (
            order.get(c["decision"], 2),
            -len(c["matched"]),
            -c["start"],
            c["title"],
        )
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
    if "--funders" in sys.argv:
        refresh_funders()
        sys.exit()
    if "--queue" in sys.argv:
        queue()
        sys.exit()

    since = int(sys.argv[sys.argv.index("--since") + 1]) if "--since" in sys.argv else 2024

    with open(projects, "r", encoding="utf8") as f:
        listed = yaml.safe_load(f)
    listed_titles = {normalise(p["name"]) for p in listed}
    listed_grants = {g for p in listed for g in p.get("grants", [])}

    candidates = {c["id"]: c for c in load_candidates()}
    found = find(since)

    new = 0
    for pid, fresh in found.items():
        if pid in candidates:
            old = candidates[pid]
            fresh.update({k: old.get(k, "") for k in REVIEW_FIELDS})
        elif fresh["grant"] in listed_grants:
            continue  # Already listed with this grant
        elif {normalise(fresh["title"]), normalise(fresh["title_sv"])} & listed_titles:
            continue  # Already listed under the same title
        else:
            new += 1
        candidates[pid] = fresh
    candidates = list(candidates.values())

    pis = listed_pis(listed, since - 2)
    print(f"PIs of listed projects found in Swecris: {len(pis)}", flush=True)

    for c in candidates:
        for key in ("possible_duplicate", "same_pi", "pi_listed"):
            c.pop(key, None)
        duplicates = [
            p["name"]
            for p in listed
            if similar_titles(c["title"], p["name"])
            or similar_titles(c["title_sv"], p["name"])
        ]
        if duplicates:
            c["possible_duplicate"] = duplicates
        same_pi = [
            o["id"] for o in candidates if o is not c and c.get("pi") and o.get("pi") == c["pi"]
        ]
        if same_pi:
            c["same_pi"] = same_pi
        if c.get("pi") in pis:
            c["pi_listed"] = sorted(pis[c["pi"]])
    write_candidates(candidates)
    record_duplicates(candidates, listed)

    with open(root / "towns.json", "r", encoding="utf8") as f:
        towns = {t["name"] for t in json.load(f)}
    no_town = sorted({c["organisation"] for c in candidates if c["town"] not in towns})

    print(f"\n{new} new candidates added to {candidates_file.name}")
    print(f"{sum('possible_duplicate' in c for c in candidates)} possible duplicates")
    print(f"{sum('same_pi' in c for c in candidates)} share a PI with another candidate")
    print(f"{sum('pi_listed' in c for c in candidates)} have a PI with a listed project")
    if no_town:
        print("Organisations without a known town (add to TOWNS / towns.json):")
        for org in no_town:
            print(f"  {org}")
