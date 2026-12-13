"""Web search through the Brave Search API, with a local cache.

Needs BRAVE_API_KEY (https://brave.com/search/api/); without it only cached
answers are used and other queries are skipped. Answers are cached in
.cache/brave for CACHE_DAYS days so reruns don't spend the monthly quota, and
requests are paced to the free plan's 1 query per second.
"""

import hashlib
import json
import os
import sys
import time
from datetime import datetime, timedelta

import requests

from paths import root

BRAVE_SEARCH = "https://api.search.brave.com/res/v1/web/search"
CACHE_DAYS = 30
QUERY_GAP = 1.1
cache_dir = root / ".cache" / "brave"
_last_query = [0.0]
_skipped = []


def skipped():
    """Queries not searched for want of BRAVE_API_KEY."""
    return list(_skipped)


def search(query, count=10):
    """Results of a web search, as dicts with url, title and description."""
    cache = cache_dir / (hashlib.sha1(f"{count}:{query}".encode()).hexdigest() + ".json")
    fresh = datetime.now() - timedelta(days=CACHE_DAYS)
    if cache.exists() and datetime.fromtimestamp(cache.stat().st_mtime) > fresh:
        return json.loads(cache.read_text(encoding="utf8"))
    key = os.environ.get("BRAVE_API_KEY")
    if not key:
        _skipped.append(query)
        return []

    for attempt in range(3):
        time.sleep(max(0, _last_query[0] + QUERY_GAP - time.time()))
        _last_query[0] = time.time()
        resp = requests.get(
            BRAVE_SEARCH,
            params={"q": query, "count": count},
            headers={"Accept": "application/json", "X-Subscription-Token": key},
            timeout=30,
        )
        if resp.status_code == 429:
            time.sleep(int(resp.headers.get("Retry-After", 5)))
            continue
        if resp.status_code in (401, 403):
            sys.exit(f"Brave refused the key (HTTP {resp.status_code})")
        resp.raise_for_status()
        break
    else:
        raise RuntimeError(f"Brave kept answering 429 for {query!r}")

    results = [
        {
            "url": r["url"],
            "title": r.get("title", ""),
            "description": r.get("description", ""),
        }
        for r in resp.json().get("web", {}).get("results", [])
    ]
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(results, ensure_ascii=False), encoding="utf8")
    return results
