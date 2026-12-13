"""Find university project pages and project websites, for review.

For listed projects (projects.yaml) and open candidates (candidates.yaml) this
looks for:
    a university project page: matched against university sitemaps, exactly
        by Swecris grant id (Uppsala) or by title (address slug), and checked
        against the page's heading;
    the project's own website: external links on the university page whose
        address or link text names the project.

Suggestions go to pages.yaml at the repo root. Set `accept` to url, website,
both or none; reruns keep it. --apply writes accepted suggestions to
projects.yaml (url, website) and candidates.yaml (url, website), keeping
replaced project addresses in previous_urls. Run from src/:

    uv run python find_pages.py            find suggestions
    uv run python find_pages.py --web      also search the web for websites
    uv run python find_pages.py --apply    apply accepted suggestions

University pages rarely link to a project's own website, so --web searches
for the title (Brave Search API, needs BRAVE_API_KEY; see web_search.py) for
projects that still have none, and keeps results whose page title or heading
matches the project, or whose address names it.

Sitemaps are cached in .cache/sitemaps for SITEMAP_DAYS days. Örebro project
addresses carry no title (?rdb=p123), so Örebro is not searched.
"""

import gzip
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import unquote, urljoin, urlsplit

import requests
import yaml
from bs4 import BeautifulSoup as bs

import web_search

from check_links import HEADERS
from find_candidates import (
    load_candidates,
    load_funders,
    title_words,
    write_candidates,
)
from paths import projects, root
from url_tools import host

sys.path.insert(0, str(root))
from proj_sort import write_projects  # noqa: E402

pages_file = root / "pages.yaml"
cache_dir = root / ".cache" / "sitemaps"
SITEMAP_DAYS = 7

# Sitemap, and the pattern of project page addresses in it
SITES = {
    "lu": (
        "https://portal.research.lu.se/sitemap.xml",
        r"^https://portal\.research\.lu\.se/en/projects/[^/]+/?$",
    ),
    "gu": (
        "https://www.gu.se/sitemap.xml",
        r"^https://www\.gu\.se/(en/research|forskning)/[^/?]+$",
    ),
    "su": (
        "https://www.su.se/rest-api/sitemap",
        r"/forskning/forskningskatalog/forskningsprojekt/[^/]+/[^/]+$",
    ),
    "uu": (
        "https://www.uu.se/sitemaps/index.xml",
        r"/en/research/research-projects/project\?query=",
    ),
    "umu": (
        "https://www.umu.se/sitemapindex.xml",
        r"^https://www\.umu\.se/en/research/projects/[^/]+/?$",
    ),
    "mau": (
        "https://mau.se/sitemap.xml",
        r"^https://mau\.se/en/research/projects/[^/]+/?$",
    ),
    "liu": ("https://liu.se/sitemap", r"^https://liu\.se/en/research/[^/]+$"),
}
# Hosts that are never a project's own website
NOT_WEBSITES = re.compile(
    r"(^|\.)(facebook|twitter|x|linkedin|instagram|youtube|youtu|bsky|mastodon|tiktok"
    r"|spotify|vimeo|flickr|threads"
    r"|google|doi|orcid|diva-portal|creativecommons|wikipedia|swecris"
    r"|cordis\.europa|europa|researchgate|academia|zenodo|github"
    r"|portal\.research\.lu|lu|gu|su|uu|umu|oru|mau|liu|lnu|kth|sh|hb)\.\w+$"
)
WEBSITE_TEXT = re.compile(
    r"website|webbplats|hemsida|webbsida|project site|projektets|projektsida", re.I
)


def slug_words(text):
    """Words of a title or address slug, without accents."""
    text = unicodedata.normalize("NFKD", unquote(text)).encode("ascii", "ignore")
    return [w for w in re.split(r"[^a-z0-9]+", text.decode().casefold()) if w]


def word_similarity(a, b):
    """Dice similarity of two word lists, as sets."""
    a, b = set(a), set(b)
    return 2 * len(a & b) / (len(a) + len(b)) if a and b else 0


def page_slug(url):
    parts = urlsplit(url)
    return parts.query if parts.query else parts.path.rstrip("/").rsplit("/", 1)[-1]


def sitemap_urls(sitemap, depth=0, attempts=3):
    for attempt in range(attempts):
        try:
            resp = requests.get(sitemap, headers=HEADERS, timeout=60)
            break
        except requests.RequestException as e:
            if attempt == attempts - 1:
                print(f"  could not read {sitemap}: {type(e).__name__}", flush=True)
                return []
            time.sleep(10)
    content = resp.content
    if sitemap.endswith(".gz"):
        content = gzip.decompress(content)
    text = content.decode("utf8", "replace")
    locs = [
        loc.replace("&amp;", "&")
        for loc in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", text)
    ]
    if "<sitemapindex" in text and depth < 3:
        return [url for loc in locs for url in sitemap_urls(loc, depth + 1)]
    return locs


def project_pages(key):
    """Project page addresses of a site, from its (cached) sitemap."""
    sitemap, pattern = SITES[key]
    cache = cache_dir / f"{key}.txt"
    fresh = datetime.now() - timedelta(days=SITEMAP_DAYS)
    if cache.exists() and datetime.fromtimestamp(cache.stat().st_mtime) > fresh:
        return cache.read_text(encoding="utf8").split()
    urls = sorted({u for u in sitemap_urls(sitemap) if re.search(pattern, u)})
    if urls:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text("\n".join(urls), encoding="utf8")
    print(f"  {key}: {len(urls)} project pages", flush=True)
    return urls


class PageIndex:
    """Project pages of all sites, searchable by title."""

    def __init__(self):
        print("Reading sitemaps", flush=True)
        with ThreadPoolExecutor(len(SITES)) as executor:
            pages = dict(zip(SITES, executor.map(project_pages, SITES)))
        self.by_query = {
            urlsplit(u).query.split("=", 1)[-1]: u
            for u in pages["uu"]
            if "query=" in u
        }
        self.slugs = {}
        self.words = {}
        for key, urls in pages.items():
            if key == "uu":
                continue
            for url in urls:
                slug = slug_words(page_slug(url))
                self.slugs[url] = slug
                for word in set(slug):
                    self.words.setdefault(word, []).append(url)

    def by_title(self, title, limit=3):
        """Best matching pages, as (score, url), best first."""
        wanted = slug_words(title)
        if not wanted:
            return []
        title_slug = "-".join(wanted)
        distinctive = {w for w in wanted if w in title_words(" ".join(wanted))}
        seen = {u for w in distinctive for u in self.words.get(w, ())}
        scored = []
        for url in seen:
            slug = self.slugs[url]
            joined = "-".join(slug)
            if joined == title_slug or (
                len(joined) >= 30 and title_slug.startswith(joined)
            ):
                score = 1.0  # Lund truncates long slugs
            else:
                # Two distinctive words in common, and close on all words
                if len(distinctive & set(slug)) < 2:
                    continue
                score = word_similarity(wanted, slug)
            if score >= 0.75:
                scored.append((score, url))
        return sorted(scored, reverse=True)[:limit]


def fetch_page(url):
    try:
        resp = requests.get(url, headers=HEADERS, timeout=30)
    except requests.RequestException:
        return None
    return bs(resp.text, features="html.parser") if resp.status_code == 200 else None


def heading(soup):
    h1 = soup.find("h1")
    return re.sub(r"\s+", " ", h1.get_text(" ")).strip() if h1 else ""


def same_title(page_title, titles):
    return any(
        word_similarity(slug_words(page_title), slug_words(t)) >= 0.8
        for t in titles
        if t
    )


def own_websites(soup, page_url, titles):
    """External links on a university page that look like the project's site."""
    words = {w for t in titles for w in title_words(t) if len(w) >= 4}
    acronyms = {
        w.casefold()
        for t in titles
        for w in re.findall(r"\b[A-Z][A-Za-z]*[A-Z][A-Za-z]*\b", t or "")
    }
    funders = {host(f["url"]) for f in load_funders() if f.get("url")}
    # Only the page's own content, not the site's header, menus and footer
    for tag in soup.find_all(["header", "footer", "nav"]):
        tag.decompose()
    content = soup.find("main") or soup
    found = []
    for a in content.find_all("a", href=True):
        url = urljoin(page_url, a["href"]).split("#")[0]
        if not url.startswith("http"):
            continue
        link_host = host(url)
        if (
            link_host == host(page_url)
            or link_host in funders
            or NOT_WEBSITES.search(link_host)
            or url in found
        ):
            continue
        text = a.get_text(" ").strip()
        named = set(slug_words(link_host)) & (words | acronyms)
        if named or WEBSITE_TEXT.search(text):
            found.append(url)
    return found


def university_page(index, titles, grant_ids):
    """(url, evidence) of the project's university page, or (None, None)."""
    for grant in grant_ids:
        if grant in index.by_query:
            return index.by_query[grant], "Uppsala page for the grant"
    matches = {}
    for title in titles:
        for score, url in index.by_title(title):
            matches[url] = max(score, matches.get(url, 0))
    for url in sorted(matches, key=matches.get, reverse=True):
        soup = fetch_page(url)
        if soup and same_title(heading(soup), titles):
            return url, "title in address and page heading"
        time.sleep(1)
    return None, None


def is_university_page(url):
    """On a university's main site or research portal, not a project subdomain
    such as periegesis.abm.uu.se."""
    return bool(
        re.match(
            r"https://((www\.)?(lu|gu|su|uu|umu|oru|mau|liu|lnu|hb|kth|sh|his|hh|kau"
            r"|miun|ltu|chalmers)\.se|portal\.research\.lu\.se)/",
            url,
        )
    )


def suggest(item, index):
    """Suggestions for one listed project or candidate.

    A university page is suggested as url when there is no url, the url is
    dead, or the url is the project's own site (which then becomes website).
    """
    titles = item["titles"]
    current_url = item.get("url") or ""
    dead = item.get("url_status") == "dead"
    # A dead url (e.g. the Heritage Board's grant database) is not the project's site
    own_site_as_url = bool(current_url) and not dead and not is_university_page(
        current_url
    )
    suggestion = {}

    found, evidence = university_page(index, titles, item["swecris_ids"])
    if found and found != current_url and (
        not current_url or dead or own_site_as_url
    ):
        suggestion.update(suggest_url=found, url_evidence=evidence)

    if item.get("website"):
        return suggestion
    if own_site_as_url and "suggest_url" in suggestion:
        suggestion.update(
            suggest_website=current_url,
            website_evidence="the listed url is the project's own site",
        )
        return suggestion
    page = suggestion.get("suggest_url") or (
        current_url if current_url and not own_site_as_url else None
    )
    soup = page and fetch_page(page)
    if soup:
        sites = own_websites(soup, page, titles)
        if sites:
            suggestion.update(
                suggest_website=sites[0], website_evidence=f"linked from {page}"
            )
            if len(sites) > 1:
                suggestion["other_links"] = sites[1:]
    return suggestion


def covers(page_title, title):
    """Most of the title's words appear in the page title."""
    wanted, have = set(slug_words(title)), set(slug_words(page_title))
    return len(wanted) >= 2 and len(wanted & have) >= 0.8 * len(wanted)


def is_candidate_site(url):
    link_host = host(url)
    funders = {host(f["url"]) for f in load_funders() if f.get("url")}
    return not (
        is_university_page(url) or link_host in funders or NOT_WEBSITES.search(link_host)
    )


def names_project(url, titles, words):
    """How a site's address names the project: (strong, weak) sets.

    Strong: three or more title words run together (centerforthehumanpast.se).
    Weak: one title word or acronym (swedpop.se), or two run together
    (ancientimages.se, but also deephistory.us); weak names need the page
    itself to match too.
    """
    tokens = set(slug_words(host(url)))
    strong, weak = set(), tokens & words
    for title in titles:
        ws = slug_words(title)
        for n in range(2, 7):
            for i in range(len(ws) - n + 1):
                joined = "".join(ws[i : i + n])
                if joined in tokens:
                    (strong if n >= 3 else weak).add(joined)
    return strong, weak


PROJECT_PATH = re.compile(r"project|projekt|research|forskning", re.I)


def web_pages(item):
    """Pages found by web search: (website, evidence) and (page, evidence).

    The website is the project's own site: its address names the project and
    its title or heading matches. The page is a project page at another
    institution: a project-like address and a title matching both ways, for
    titles of at least three distinctive words (short titles find books and
    films). Anything else (news, papers, events) is ignored.
    """
    titles = [t.strip() for t in item["titles"] if t and t.strip()]
    words = {w for t in titles for w in title_words(t) if len(w) >= 4}
    acronyms = {
        w.casefold()
        for t in titles
        for w in re.findall(r"\b[A-Z][A-Za-z]*[A-Z][A-Za-z]*\b", t)
    }
    website = page = (None, None)
    for title in dict.fromkeys(titles):
        for result in web_search.search(f'"{title}"'):
            url = result["url"]
            if not is_candidate_site(url):
                continue
            strong, weak = names_project(url, titles, words | acronyms)
            # A project's own site is at or near its root; deep pages are mentions
            if len([part for part in urlsplit(url).path.split("/") if part]) > 1:
                weak = set()
            named = strong | weak
            long_title = len(title_words(title)) >= 3
            if not named and not (long_title and PROJECT_PATH.search(urlsplit(url).path)):
                continue
            soup = fetch_page(url)
            if soup is None:
                continue
            page_titles = [
                t for t in (heading(soup), soup.title.get_text(" ") if soup.title else "")
                if t.strip()
            ]
            if named and website[0] is None and (strong or any(
                same_title(p, titles)
                or covers(p, title)
                or set(slug_words(p)) & acronyms
                for p in page_titles
            )):
                shown = page_titles[0][:60] if page_titles else ""
                website = (url, f"web search: address names the project ({', '.join(sorted(named))}), page {shown!r}")
            elif not named and page[0] is None and any(
                covers(p, title) and covers(title, p) for p in page_titles
            ):
                page = (url, f"web search: project page at {host(url)} ({page_titles[0][:60]!r})")
        if website[0] and page[0]:
            break
    return website, page


def swecris_id(grant):
    """Swecris project id for a FUNDER:reference grant, if Swecris has it."""
    code, _, reference = grant.partition(":")
    suffix = next((f["swecris"] for f in load_funders() if f["id"] == code), "")
    return f"{reference}_{suffix}" if suffix else None


def items(listed, candidates):
    """Listed projects and open candidates, in one shape."""
    for p in listed:
        yield {
            "key": p["name"].strip(),
            "kind": "listed",
            "titles": [p["name"]],
            "url": p["url"],
            "url_status": p.get("url_status"),
            "website": p.get("website"),
            "swecris_ids": [i for g in p.get("grants", []) if (i := swecris_id(g))],
        }
    for c in candidates:
        if c["decision"] in ("", "keep", "maybe"):
            yield {
                "key": c["id"],
                "kind": "candidate",
                "titles": [c["title"], c["title_sv"]],
                "url": c["url"],
                "website": c.get("website"),
                "swecris_ids": [c["id"]],
            }


def load_pages():
    if not pages_file.exists():
        return []
    with open(pages_file, "r", encoding="utf8") as f:
        return yaml.safe_load(f) or []


def write_pages(pages):
    pages.sort(key=lambda e: (bool(e.get("applied")), bool(e["accept"]), e["kind"], e["name"]))
    with open(pages_file, "w", encoding="utf8") as f:
        yaml.safe_dump(pages, f, allow_unicode=True, sort_keys=False, width=88)


def find(web=False):
    with open(projects, "r", encoding="utf8") as f:
        listed = yaml.safe_load(f)
    previous = {e["key"]: e for e in load_pages()}
    todo = [i for i in items(listed, load_candidates()) if not previous.get(i["key"], {}).get("applied")]

    index = PageIndex()
    print(f"Searching for pages of {len(todo)} projects and candidates", flush=True)
    with ThreadPoolExecutor(4) as executor:
        suggestions = list(executor.map(lambda i: suggest(i, index), todo))

    if web:
        # Sequential: the search API allows one query per second
        need = [
            (item, suggestion)
            for item, suggestion in zip(todo, suggestions)
            if not item.get("website")
            and "suggest_website" not in suggestion
            and not (item.get("url_status") != "dead" and item["url"]
                     and not is_university_page(item["url"]))
        ]
        print(f"Searching the web for websites of {len(need)} projects", flush=True)
        for item, suggestion in need:
            (site, site_evidence), (page, page_evidence) = web_pages(item)
            if site and site != item["url"]:
                suggestion.update(suggest_website=site, website_evidence=site_evidence)
            no_live_url = not item["url"] or item.get("url_status") == "dead"
            if page and no_live_url and "suggest_url" not in suggestion:
                suggestion.update(suggest_url=page, url_evidence=page_evidence)
        if web_search.skipped():
            print(
                f"{len(web_search.skipped())} queries not searched (not cached, and"
                " BRAVE_API_KEY is not set): rerun with the key to complete"
            )

    pages = [e for e in previous.values() if e.get("applied")]
    for item, suggestion in zip(todo, suggestions):
        old = previous.get(item["key"], {})
        # Keep earlier web search results when not searching the web this time
        for field, evidence in (("suggest_website", "website_evidence"), ("suggest_url", "url_evidence")):
            if (
                not web
                and field not in suggestion
                and old.get(evidence, "").startswith("web search")
            ):
                suggestion.update({field: old[field], evidence: old[evidence]})
        if not suggestion:
            continue
        same = all(old.get(k) == v for k, v in suggestion.items())
        pages.append(
            {
                "key": item["key"],
                "kind": item["kind"],
                "name": item["titles"][0].strip(),
                "url": item["url"],
                **suggestion,
                # A changed suggestion needs a new look
                "accept": old.get("accept", "") if same else "",
            }
        )
    write_pages(pages)

    open_pages = [e for e in pages if not e.get("applied")]
    print(f"\n{len(open_pages)} suggestions in {pages_file.name}:")
    print(f"  {sum('suggest_url' in e for e in open_pages)} university pages")
    print(f"  {sum('suggest_website' in e for e in open_pages)} project websites")


def apply():
    """Write accepted suggestions to projects.yaml and candidates.yaml."""
    with open(projects, "r", encoding="utf8") as f:
        listed = yaml.safe_load(f)
    by_name = {p["name"].strip(): p for p in listed}
    candidates = load_candidates()
    by_id = {c["id"]: c for c in candidates}
    pages = load_pages()

    applied = 0
    for e in pages:
        accept = e["accept"]
        if e.get("applied") or accept not in ("url", "website", "both"):
            continue
        target = (by_name if e["kind"] == "listed" else by_id).get(e["key"])
        if target is None:
            print(f"No longer found: {e['key']}")
            continue
        take_url = accept in ("url", "both") and "suggest_url" in e
        take_site = accept in ("website", "both") and "suggest_website" in e
        if take_url:
            old = target.get("url")
            if old and old != e.get("suggest_website") and e["kind"] == "listed":
                target["previous_urls"] = target.get("previous_urls", []) + [old]
            target["url"] = e["suggest_url"]
            for key in ("url_status", "archive"):
                target.pop(key, None)
        if take_site:
            target["website"] = e["suggest_website"]
            for key in ("website_status", "website_archive"):
                target.pop(key, None)
        if take_url or take_site:
            e["applied"] = datetime.now().date().isoformat()
            applied += 1

    write_projects(listed)
    write_candidates(candidates)
    write_pages(pages)
    print(f"Applied {applied} suggestions; run check_links.py to check and archive them")


if __name__ == "__main__":
    if "--apply" in sys.argv:
        apply()
    else:
        find(web="--web" in sys.argv)
