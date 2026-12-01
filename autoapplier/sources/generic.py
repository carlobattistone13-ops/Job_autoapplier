"""Fallback for custom career sites.

1. Render the page in a headless browser (Playwright) so JS-built job lists load.
2. If the page embeds a known ATS (Greenhouse iframe, Workday link, ...), hand off to it.
3. Otherwise collect job-looking links (or links matching `link_selector` from config).
4. Detail pages: prefer schema.org JobPosting JSON-LD, else page text.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Iterator
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..http import Http
from ..models import Job
from ..text import html_to_text

log = logging.getLogger(__name__)
_warned = False

JOB_HINT = re.compile(
    r"/(jobs?|careers?|positions?|openings?|vacanc(y|ies)|opportunit(y|ies)|requisition|req)"
    r"[/_-]|job[_-]?id=|[?&]gh_jid=|/apply/", re.I)
NOT_JOB = re.compile(
    r"(login|sign[-_]?in|privacy|cookie|benefits|culture|life-at|students|faq|blog|news|"
    r"#|mailto:|tel:|linkedin\.com|twitter\.com|facebook\.com|instagram\.com)", re.I)
ATS_HOSTS = ("myworkdayjobs.com", "myworkdaysite.com", "greenhouse.io", "lever.co",
             "ashbyhq.com", "smartrecruiters.com", "workable.com", "jobs.personio.de",
             "jobs.personio.com", "recruitee.com")


def render(url: str, wait_ms: int = 2500, max_scrolls: int = 8) -> str:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:  # optional dependency
        raise RuntimeError("Playwright not installed (optional); using plain page fetch") from e
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(wait_ms)
        for _ in range(max_scrolls):  # trigger lazy loading / "load more"
            page.mouse.wheel(0, 4000)
            page.wait_for_timeout(600)
            btn = page.locator(
                "button:has-text('Load more'), button:has-text('Show more'), "
                "a:has-text('Load more'), button:has-text('More jobs')")
            if btn.count():
                try:
                    btn.first.click(timeout=2000)
                    page.wait_for_timeout(1500)
                except Exception:
                    pass
        html = page.content()
        # include iframes (Greenhouse/Lever embeds)
        for fr in page.frames[1:]:
            try:
                html += f"\n<!-- frame {fr.url} -->\n<a href=\"{fr.url}\"></a>"
            except Exception:
                pass
        browser.close()
    return html


def find_embedded_ats(html: str, base: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["a", "iframe", "script"]):
        href = tag.get("href") or tag.get("src") or ""
        href = urljoin(base, href)
        if any(h in urlparse(href).netloc for h in ATS_HOSTS):
            return href
    m = re.search(r"boards\.greenhouse\.io/embed/job_board/js\?for=([\w-]+)", html)
    if m:
        return f"https://boards.greenhouse.io/{m.group(1)}"
    return None


def extract_links(html: str, base: str, selector: str | None = None) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    anchors = soup.select(selector) if selector else soup.find_all("a", href=True)
    out, seen = [], set()
    base_host = urlparse(base).netloc
    for a in anchors:
        if a.name != "a":
            a = a.find("a", href=True) or a
        href = a.get("href")
        if not href:
            continue
        full = urljoin(base, href).split("#")[0]
        text = " ".join(a.get_text(" ").split())
        if full in seen or full.rstrip("/") == base.rstrip("/"):
            continue
        if not selector:
            if NOT_JOB.search(full) or not JOB_HINT.search(full):
                continue
            if urlparse(full).netloc not in (base_host, "") and \
                    not any(h in full for h in ATS_HOSTS):
                continue
            if len(text) < 4 or len(text) > 200:
                continue
        seen.add(full)
        out.append((full, text))
    return out


def crawl(http: Http, company: str, url: str, search_terms: list[str],
          link_selector: str | None = None, html: str | None = None, **_) -> Iterator[Job]:
    if html is None:
        try:
            html = render(url)
        except Exception as e:
            global _warned
            if not _warned:
                log.warning("Custom career pages are read without a browser (%s). Pages built with "
                            "JavaScript may show few or no jobs.", e)
                _warned = True
            html = http.get_text(url)
    links = extract_links(html, url, link_selector)
    if not links:
        log.warning("%s: no job links found on %s. Add `link_selector` in config.", company, url)
    for href, text in links:
        yield Job(
            source="generic", company=company,
            external_id=hashlib.sha1(href.encode()).hexdigest()[:12],
            title=text.split("  ")[0][:150], url=href,
            extra={"raw_link_text": text},
        )


def parse_jsonld(html: str) -> dict | None:
    soup = BeautifulSoup(html, "html.parser")
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "")
        except Exception:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data])
        for it in items:
            if isinstance(it, dict) and it.get("@type") in ("JobPosting", ["JobPosting"]):
                return it
    return None


def _loc_from_jsonld(jp: dict) -> str:
    locs = jp.get("jobLocation") or []
    if isinstance(locs, dict):
        locs = [locs]
    out = []
    for l in locs:
        a = (l or {}).get("address") or {}
        if isinstance(a, dict):
            out.append(", ".join(x for x in [a.get("addressLocality"), a.get("addressRegion"),
                                              a.get("addressCountry") if isinstance(a.get("addressCountry"), str) else None] if x))
    return "; ".join(o for o in out if o)


def enrich(http: Http, job: Job) -> Job:
    try:
        html = http.get_text(job.url)
    except Exception:
        html = render(job.url, max_scrolls=0)  # raises if Playwright isn't installed; caller logs it
    jp = parse_jsonld(html)
    if jp:
        job.title = jp.get("title") or job.title
        job.description = html_to_text(jp.get("description", ""))
        job.location = _loc_from_jsonld(jp) or job.location
        job.posted = jp.get("datePosted", "") or job.posted
        job.remote = jp.get("jobLocationType") == "TELECOMMUTE" or job.remote
    else:
        soup = BeautifulSoup(html, "html.parser")
        main = soup.find("main") or soup.find("article") or soup.body or soup
        text = html_to_text(str(main))
        if len(text) < 300 and "<script" in html:  # JS-rendered; try the browser if available
            try:
                text = html_to_text(render(job.url, max_scrolls=0))
            except Exception:
                pass
        job.description = text[:20000]
        if soup.title and not job.title:
            job.title = soup.title.get_text(strip=True)
    return job
