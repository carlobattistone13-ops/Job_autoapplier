"""Phenom People career sites (used by Roche, GSK, GE HealthCare, Siemens Healthineers,
Merck KGaA and many other large employers).

URL shape: https://careers.example.com/{country}/{lang}/search-results?keywords=intern
The page embeds its first page of results in `phApp.ddo`; further pages come from the
site's /widgets endpoint, with a fallback to paging the HTML (?from=N).
"""
from __future__ import annotations

import json
import logging
import re
from typing import Iterator
from urllib.parse import parse_qs, urlencode, urlparse

from ..http import Http
from ..models import Job

log = logging.getLogger(__name__)
PATH = re.compile(r"^/(?P<country>[a-z]{2,8})/(?P<lang>[a-z]{2})/(search-results|c/|job/|home)?", re.I)
SHORT = re.compile(r"^/(?P<lang>[a-z]{2})/search-results", re.I)  # e.g. careers.amgen.com/en/search-results


def parse(url: str) -> dict | None:
    u = urlparse(url)
    base = f"{u.scheme or 'https'}://{u.netloc}"
    m = PATH.match(u.path)
    if not m or "search-results" not in u.path:
        s = SHORT.match(u.path)
        if not s:
            return None
        lang = s.group("lang").lower()
        kw = parse_qs(u.query).get("keywords", [""])[0]
        return {"base": base, "country": "global", "lang": lang, "keywords": kw,
                "prefix": f"{base}/{lang}"}
    country, lang = m.group("country").lower(), m.group("lang").lower()
    kw = parse_qs(u.query).get("keywords", [""])[0]
    return {"base": base, "country": country, "lang": lang, "keywords": kw,
            "prefix": f"{base}/{country}/{lang}"}


def extract_ddo(html: str) -> dict:
    """Pull the phApp.ddo JSON object out of a Phenom page."""
    m = re.search(r"phApp\.ddo\s*=\s*", html)
    if not m:
        return {}
    start = m.end()
    depth, i, in_str, esc = 0, start, False, False
    while i < len(html):
        ch = html[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[start:i + 1])
                except json.JSONDecodeError:
                    return {}
        i += 1
    return {}


def _block(ddo: dict) -> dict:
    for key in ("eagerLoadRefineSearch", "refineSearch"):
        if isinstance(ddo.get(key), dict):
            return ddo[key]
    return {}


def _to_job(p: dict, company: str, j: dict) -> Job:
    loc = j.get("location") or ", ".join(x for x in [j.get("city"), j.get("country")] if x)
    multi = j.get("multi_location") or []
    if isinstance(multi, list) and len(multi) > 1:
        loc = "; ".join(multi)
    jid = str(j.get("jobId") or j.get("jobSeqNo") or j.get("reqId"))
    apply = j.get("applyUrl") or ""
    # The Phenom page without its title slug often shows "job not available"; the Workday
    # posting behind it (when there is one) is the reliable link.
    url = re.sub(r"/apply/?$", "", apply) if "myworkdayjobs.com" in apply else f"{p['prefix']}/job/{jid}"
    return Job(
        source="phenom", company=company, external_id=jid,
        title=(j.get("title") or "").strip(),
        url=url,
        location=loc or "", posted=(j.get("postedDate") or "")[:10],
        description="",  # teaser only; full text fetched in enrich()
        remote=bool(re.search(r"remote", f"{loc} {j.get('workplaceType', '')}", re.I)) or None,
        extra={"teaser": j.get("descriptionTeaser", ""), "apply_url": j.get("applyUrl"),
               "category": j.get("category"), "type": j.get("type")},
    )


def _widgets(http: Http, p: dict, term: str, offset: int, size: int = 50) -> dict:
    payload = {
        "lang": f"{p['lang']}_{p['country']}", "deviceType": "desktop", "country": p["country"],
        "pageName": "search-results", "ddoKey": "refineSearch", "sortBy": "Most recent",
        "subsearch": "", "from": offset, "jobs": True, "counts": True, "all_fields": [],
        "size": size, "clearAll": False, "jdsource": "facets", "isSliderEnable": False,
        "pageId": "page20", "siteType": "external", "keywords": term, "global": True,
        "selected_fields": {}, "locationData": {},
    }
    return http.post_json(f"{p['base']}/widgets", payload).get("refineSearch") or {}


def crawl(http: Http, company: str, url: str, search_terms: list[str],
          max_jobs: int = 2000, **_) -> Iterator[Job]:
    p = parse(url)
    terms = [p["keywords"]] if p["keywords"] else (search_terms or [""])
    seen: set[str] = set()
    for term in terms:
        offset, total, use_widgets = 0, None, True
        while len(seen) < max_jobs:
            block = {}
            if use_widgets:
                try:
                    block = _widgets(http, p, term, offset)
                except Exception as e:
                    log.debug("phenom widgets failed (%s), paging HTML", e)
                    use_widgets = False
            if not use_widgets:
                q = urlencode({"keywords": term, "from": offset, "s": 1})
                block = _block(extract_ddo(http.get_text(f"{p['prefix']}/search-results?{q}")))
            jobs = ((block.get("data") or {}).get("jobs")) or []
            if total is None:
                total = block.get("totalHits") or 0
            for j in jobs:
                job = _to_job(p, company, j)
                if job.external_id not in seen:
                    seen.add(job.external_id)
                    yield job
            offset += len(jobs)
            if not jobs or offset >= total:
                break


def enrich(http: Http, job: Job) -> Job:
    from . import generic, workday
    if "myworkdayjobs.com" in job.url:  # read the Workday posting's JSON directly
        w = workday.parse(job.url)
        if w:
            path = job.url.split("/job/", 1)[1]
            job.extra["api_path"] = f"{w['api']}/job/{path}"
            return workday.enrich(http, job)
    html = http.get_text(job.url)
    ddo = extract_ddo(html)
    jd = ((ddo.get("jobDetail") or {}).get("data") or {}).get("job") or {}
    if jd.get("description"):
        from ..text import html_to_text
        parts = [jd.get("description", ""), jd.get("qualifications", ""),
                 jd.get("responsibilities", "")]
        job.description = html_to_text("\n".join(x for x in parts if x))
        if jd.get("applyUrl"):
            job.extra["apply_url"] = jd["applyUrl"]
        return job
    jp = generic.parse_jsonld(html)
    if jp:
        from ..text import html_to_text
        job.description = html_to_text(jp.get("description", ""))
        return job
    job.description = job.extra.get("teaser", "")
    return job
