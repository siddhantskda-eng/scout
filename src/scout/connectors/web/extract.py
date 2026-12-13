"""Deterministic extraction from fetched HTML: text, links, site pages, size evidence."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import tldextract
from rapidfuzz import fuzz
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from scout.entities import normalize_company_name

# Offline public-suffix list (bundled snapshot): no network call on first use.
_tld = tldextract.TLDExtract(suffix_list_urls=())

NOT_COMPANY_SITES = {
    # job boards and their vendors' own sites ("Powered by Greenhouse" footers)
    "greenhouse.io", "greenhouse.com", "lever.co", "ashbyhq.com", "ashby.com",
    "workable.com", "smartrecruiters.com", "recruitee.com", "teamtailor.com",
    "linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com",
    "tiktok.com", "medium.com", "github.com", "glassdoor.com", "crunchbase.com",
    "wikipedia.org", "google.com", "apple.com", "bit.ly", "lnkd.in", "t.co", "goo.gl",
    "tinyurl.com", "linktr.ee", "notion.site", "notion.so", "gov.sg", "mas.gov.sg",
}

PAGE_KINDS: dict[str, tuple[str, ...]] = {
    "about": ("about", "who-we-are", "our-story", "company"),
    "team": ("team", "leadership", "people", "founders", "management"),
    "careers": ("careers", "career", "jobs", "join-us", "joinus", "work-with-us", "hiring"),
    "press": ("press", "newsroom", "news", "media"),
}

ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com")


# --- Domains --------------------------------------------------------------


def registrable_domain(url_or_host: str) -> str | None:
    """'https://www.acme.sg/en' -> 'acme.sg'; 'jobs.acme.com.sg' -> 'acme.com.sg'."""
    host = urlsplit(url_or_host).netloc or url_or_host
    host = host.split("@")[-1].split(":")[0].lower().strip(".")
    ext = _tld(host)
    if not ext.domain or not ext.suffix:
        return None
    return f"{ext.domain}.{ext.suffix}"


def is_company_site(url: str) -> bool:
    if not url.startswith(("http://", "https://")):
        return False
    dom = registrable_domain(url)
    if dom is None:
        return False
    host = urlsplit(url).netloc.lower()
    return not any(host == d or host.endswith("." + d) or dom == d for d in NOT_COMPANY_SITES)


def name_matches_domain(company: str, domain: str) -> bool:
    """'Coins.ph' ~ 'coins.ph', 'Pave Bank' ~ 'pavebank.com', 'OKX' ~ 'okx.com'."""
    name = normalize_company_name(company)
    ext = _tld(domain)
    label = re.sub(r"[^a-z0-9]", "", ext.domain.lower())
    whole = re.sub(r"[^a-z0-9]", "", f"{ext.domain}{ext.suffix}".lower())
    if not name or not label:
        return False
    if name in (label, whole) or label in name or name in whole:
        return True
    return max(fuzz.ratio(name, label), fuzz.ratio(name, whole)) >= 85


# --- HTML -----------------------------------------------------------------


@dataclass(frozen=True)
class Link:
    url: str
    text: str


def parse(html: str) -> HTMLParser:
    return HTMLParser(html)


def html_to_text(html: str) -> str:
    tree = HTMLParser(html)
    tree.strip_tags(["script", "style", "noscript", "svg", "template", "iframe"])
    root = tree.body or tree.root
    if root is None:
        return ""
    text = root.text(separator="\n", strip=True)
    return re.sub(r"\n{2,}", "\n", text)


def title(html: str) -> str:
    tree = HTMLParser(html)
    parts = []
    node = tree.css_first("title")
    if node:
        parts.append(node.text(strip=True))
    for sel in ('meta[property="og:site_name"]', 'meta[property="og:title"]'):
        m = tree.css_first(sel)
        if m and m.attributes.get("content"):
            parts.append(m.attributes["content"] or "")
    return " | ".join(p for p in parts if p)


def site_name(html: str) -> str | None:
    """The brand a site uses: og:site_name, else the shortest part of the <title>
    ('Syfe | Invest smarter' -> 'Syfe'). None if nothing short enough."""
    tree = HTMLParser(html)
    m = tree.css_first('meta[property="og:site_name"]')
    if m and (v := (m.attributes.get("content") or "").strip()) and len(v) <= 40:
        return v
    node = tree.css_first("title")
    raw = node.text(strip=True) if node else ""
    parts = [p.strip() for p in re.split(r"\s[|\-–—:·]\s", raw) if p.strip()]
    short = min(parts, key=len) if parts else ""
    return short if 2 <= len(short) <= 40 else None


def links(html: str, base_url: str) -> list[Link]:
    tree = HTMLParser(html)
    out: dict[str, Link] = {}
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urljoin(base_url, href).split("#")[0]
        if url not in out:
            out[url] = Link(url=url, text=a.text(strip=True)[:120])
    return list(out.values())


def site_pages(page_links: list[Link], domain: str) -> dict[str, str]:
    """Pick one same-site link per kind (about, team, press) and the careers link.

    Careers links may point off-site to an ATS; other kinds must stay on the domain.
    """
    found: dict[str, str] = {}
    for kind, words in PAGE_KINDS.items():
        best: tuple[int, str] | None = None
        for link in page_links:
            dom = registrable_domain(link.url)
            on_site = dom == domain
            on_ats = any(h in urlsplit(link.url).netloc for h in ATS_HOSTS)
            if not on_site and not (kind == "careers" and on_ats):
                continue
            path = urlsplit(link.url).path.lower().rstrip("/")
            last = path.rsplit("/", 1)[-1]
            text = link.text.lower()
            score = 0
            if last in words:
                score = 3
            elif any(w in path for w in words):
                score = 2
            elif any(re.search(rf"\b{re.escape(w)}\b", text) for w in words):
                score = 1
            if kind == "careers" and on_ats:
                score = max(score, 2)
            if score and (best is None or score > best[0] or
                          (score == best[0] and len(link.url) < len(best[1]))):
                best = (score, link.url)
        if best:
            found[kind] = best[1]
    return found


def external_links(html: str, base_url: str) -> list[str]:
    return [lk.url for lk in links(html, base_url) if is_company_site(lk.url)]


# --- Size evidence --------------------------------------------------------

_NUM = r"(\d{1,3}(?:,\d{3})+|\d+)"
_QUAL = r"(?:over |more than |nearly |almost |about |around |some |approximately )?"
_HEADCOUNT_PATTERNS = [
    re.compile(rf"\bteam of {_QUAL}{_NUM}\s*\+?\s*(?:people|employees|staff|members|talented)?",
               re.I),
    re.compile(rf"\b{_QUAL}{_NUM}\s*\+?\s*(?:full[- ]time )?(?:employees|staff members|"
               r"team members|teammates|staff)\b", re.I),
    re.compile(rf"\b{_NUM}\s*\+?[- ]strong team\b", re.I),
    re.compile(rf"\b{_NUM}\s*\+?\s*(?:people|nationalities)? ?(?:across|in) (?:our|\d+) "
               r"offices\b", re.I),
]


@dataclass(frozen=True)
class Headcount:
    count: int
    quote: str


def stated_headcount(text: str) -> Headcount | None:
    """A headcount the site states about itself, e.g. 'a team of 45 people'."""
    flat = re.sub(r"\s+", " ", text)
    for pat in _HEADCOUNT_PATTERNS:
        for m in pat.finditer(flat):
            n = int(m.group(1).replace(",", ""))
            if 2 <= n <= 200_000:
                start, end = max(0, m.start() - 60), min(len(flat), m.end() + 40)
                return Headcount(n, flat[start:end].strip())
    return None


_NAME_RE = re.compile(r"^[A-Z][a-zA-Z'’.\-]+(?: [A-Z][a-zA-Z'’.\-]+){1,3}$")
_NOT_NAME_WORDS = {
    "about", "team", "our", "the", "us", "contact", "careers", "join", "read", "more",
    "meet", "leadership", "board", "advisors", "investors", "company", "news", "press",
    "privacy", "policy", "terms", "learn", "get", "started", "product", "products",
    "solutions", "home", "blog", "with", "and", "for", "of", "in", "at", "we", "your",
    "management", "people", "founders", "values", "mission", "vision", "story", "office",
    "singapore", "dubai", "london", "abu", "dhabi", "global", "partners", "customers",
}


def count_team_members(html: str) -> int:
    """Distinct person-like names in headings or name-classed elements of a team page."""
    tree = HTMLParser(html)
    tree.strip_tags(["script", "style", "noscript", "nav", "footer", "header"])
    names: set[str] = set()
    nodes = tree.css("h2, h3, h4, h5, h6, [class*='name'], [class*='Name']")
    for node in nodes:
        text = re.sub(r"\s+", " ", node.text(strip=True))
        if not (4 <= len(text) <= 40) or not _NAME_RE.match(text):
            continue
        words = {w.lower().strip(".") for w in text.split()}
        if words & _NOT_NAME_WORDS:
            continue
        names.add(text)
    return len(names)


# --- Compliance flags -----------------------------------------------------


def freezone(text: str) -> str | None:
    if re.search(r"\bDIFC\b|Dubai International Financial Cent(?:re|er)", text):
        return "DIFC"
    if re.search(r"\bADGM\b|Abu Dhabi Global Market", text):
        return "ADGM"
    return None
