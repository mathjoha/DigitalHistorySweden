"""Compare project URLs and tell real moves from cosmetic redirects."""

from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

# Query parameters added by bot protection (F5 "TSPD" tokens on su.se)
NOISE_PARAM_PREFIXES = ("TSPD_",)


def clean_url(url):
    """Drop bot-protection query parameters, leaving the rest of the URL as is."""
    parts = urlsplit(url)
    params = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(k, v) for k, v in params if not k.startswith(NOISE_PARAM_PREFIXES)]
    if len(kept) == len(params):
        return url
    return urlunsplit(parts._replace(query=urlencode(kept)))


def host(url):
    return urlsplit(url).hostname.removeprefix("www.")


def page_key(url):
    """What identifies a page: host and path, ignoring scheme, www., trailing
    slash, percent-encoding and bot-protection parameters."""
    parts = urlsplit(clean_url(url))
    path = unquote(parts.path).rstrip("/")
    return host(url), path, unquote(parts.query)


def same_page(a, b):
    return page_key(a) == page_key(b)


def moved_to(url, final_url):
    """The new address if url redirected to a different page, else None.

    A site's front page redirecting within the same site (e.g. to a welcome
    page) is not a move: the front page is the stable address.
    """
    if same_page(url, final_url):
        return None
    if urlsplit(url).path in ("", "/") and host(url) == host(final_url):
        return None
    return clean_url(final_url)
