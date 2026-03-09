"""
article_fetcher.py — Fetches and cleans article body text from RSS headline links.
Hard 10-second timeout per article. Returns None on any failure so caller can
fall back to title-only / unconfirmed flag.
"""

import re
import sys

# Guard stdout for PyInstaller exe
def _safe_print(*args, **kwargs):
    try:
        if sys.stdout is not None:
            print(*args, **kwargs)
    except Exception:
        pass

try:
    import requests
    from bs4 import BeautifulSoup
    _DEPS_OK = True
except ImportError:
    _DEPS_OK = False

TIMEOUT = 10  # seconds — fetches run in parallel so this is per-article not total

# Tags that contain article body text worth reading
ARTICLE_TAGS = ["article", "main", "section"]

# CSS classes/ids commonly used for article body across news sites
BODY_SELECTORS = [
    "article-body", "article__body", "article-content", "article__content",
    "story-body", "story__body", "story-content", "story__content",
    "post-body", "post__body", "post-content", "post__content",
    "entry-content", "entry__content", "body-text", "body__text",
    "content-body", "content__body", "main-content", "main__content",
    "news-body", "news__body", "text-body", "text__body",
    "articleBody", "ArticleBody", "article_body",
    "RichTextArticleBody", "rich-text", "rich_text",
    "paywall", "content-lock",  # detect paywalls
]

# Sites known to be paywalled — skip fetching entirely
PAYWALLED_DOMAINS = [
    "wsj.com", "bloomberg.com", "ft.com", "barrons.com",
    "economist.com", "nytimes.com", "washingtonpost.com",
    "theatlantic.com", "businessinsider.com",
]

# Sites known to block scrapers
BLOCKED_DOMAINS = [
    "reuters.com",  # Reuters has anti-scrape JS rendering
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# Boilerplate phrases to strip from extracted text
BOILERPLATE = [
    "subscribe to", "sign up for", "newsletter", "cookie policy",
    "privacy policy", "terms of service", "all rights reserved",
    "advertisement", "sponsored content", "follow us on",
    "click here", "read more", "related articles", "you may also like",
    "share this article", "print this article", "comments section",
    "javascript is required", "enable javascript", "loading",
]


def _is_paywalled(url):
    return any(d in url for d in PAYWALLED_DOMAINS)


def _is_blocked(url):
    return any(d in url for d in BLOCKED_DOMAINS)


def _clean_text(text):
    """Strip boilerplate, collapse whitespace, return clean body text."""
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or len(line) < 20:
            continue
        lower = line.lower()
        if any(bp in lower for bp in BOILERPLATE):
            continue
        lines.append(line)
    return " ".join(lines)


def _extract_body(soup):
    """
    Try multiple strategies to find article body text.
    Returns clean text string or None.
    """
    # Strategy 1: look for known body class/id selectors
    for sel in BODY_SELECTORS:
        el = soup.find(class_=re.compile(sel, re.I))
        if el:
            text = _clean_text(el.get_text(separator=" "))
            if len(text) > 200:
                return text
        el = soup.find(id=re.compile(sel, re.I))
        if el:
            text = _clean_text(el.get_text(separator=" "))
            if len(text) > 200:
                return text

    # Strategy 2: look for <article> tag
    article = soup.find("article")
    if article:
        # Remove nav, header, footer, aside from article
        for tag in article.find_all(["nav","header","footer","aside","script","style"]):
            tag.decompose()
        text = _clean_text(article.get_text(separator=" "))
        if len(text) > 200:
            return text

    # Strategy 3: find the div with the most paragraph text
    best_div  = None
    best_len  = 0
    for div in soup.find_all("div"):
        paras = div.find_all("p")
        if len(paras) >= 3:
            combined = " ".join(p.get_text() for p in paras)
            if len(combined) > best_len:
                best_len = len(combined)
                best_div = div
    if best_div and best_len > 200:
        for _tag in best_div.find_all(["script","style","nav","aside"]):
            _tag.decompose()
        return _clean_text(best_div.get_text(separator=" "))

    # Strategy 4: fallback — all <p> tags on the page
    paras = soup.find_all("p")
    text  = _clean_text(" ".join(p.get_text() for p in paras))
    if len(text) > 200:
        return text

    return None


def fetch_article_text(url):
    """
    Fetch and return clean article body text from a URL.
    Returns (text, source) where source is 'article' or 'title_fallback'.
    Returns (None, 'failed') on any error, timeout, paywall, or block.
    """
    if not _DEPS_OK:
        return None, "failed"

    if not url or not url.startswith("http"):
        return None, "failed"

    if _is_paywalled(url):
        _safe_print(f"[article_fetcher] Paywalled: {url}")
        return None, "paywalled"

    if _is_blocked(url):
        _safe_print(f"[article_fetcher] Blocked domain: {url}")
        return None, "blocked"

    try:
        resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT,
                            allow_redirects=True)
        if resp.status_code != 200:
            _safe_print(f"[article_fetcher] HTTP {resp.status_code}: {url}")
            return None, "failed"

        soup = BeautifulSoup(resp.text, "html.parser")

        # Remove noise tags
        for tag in soup.find_all(["script","style","nav","header",
                                   "footer","aside","iframe","noscript"]):
            tag.decompose()

        text = _extract_body(soup)
        if text and len(text) > 150:
            _safe_print(f"[article_fetcher] OK ({len(text)} chars): {url[:60]}")
            return text[:8000], "article"  # cap at 8000 chars — enough context
        else:
            _safe_print(f"[article_fetcher] No body extracted: {url[:60]}")
            return None, "failed"

    except requests.exceptions.Timeout:
        _safe_print(f"[article_fetcher] Timeout (>{TIMEOUT}s): {url[:60]}")
        return None, "timeout"
    except Exception as ex:
        _safe_print(f"[article_fetcher] Error: {ex} — {url[:60]}")
        return None, "failed"
