"""Workday (myworkdayjobs.com) via its public CXS JSON endpoints.

Career URL forms handled:
  https://{tenant}.wd5.myworkdayjobs.com/{site}
  https://{tenant}.wd5.myworkdayjobs.com/en-US/{site}
  https://wd3.myworkdaysite.com/recruiting/{tenant}/{site}
"""
from __future__ import annotations

import logging
import re
from typing import Iterator
from urllib.parse import urlparse

from ..http import Http
from ..models import Job
from ..text import html_to_text

log = logging.getLogger(__name__)
PAGE = 20  # Workday caps page size at 20

LOCALE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")


def parse(url: str) -> dict | None:
    u = urlparse(url)
    host = u.netloc.lower()
    parts = [p for p in u.path.split("/") if p]
    if host.endswith("myworkdayjobs.com"):
        tenant = host.split(".")[0]
        parts = [p for p in parts if not LOCALE.match(p)]
        if not parts:
            return None
        site = parts[0]
        base = f"{u.scheme or 'https'}://{u.netloc}"
        return {"tenant": tenant, "site": site, "base": base,
                "api": f"{base}/wday/cxs/{tenant}/{site}",
                "public": f"{base}/{site}"}
    if host.endswith("myworkdaysite.com") and len(parts) >= 3 and parts[0] == "recruiting":
        tenant, site = parts[1], parts[2]
        base = f"{u.scheme or 'https'}://{u.netloc}"
        return {"tenant": tenant, "site": site, "base": base,
                "api": f"{base}/wday/cxs/{tenant}/{site}",
                "public": f"{base}/recruiting/{tenant}/{site}"}
    return None


SITE_GUESSES = ["External", "Careers", "{T}Careers", "{U}Careers", "{T}_Careers", "{U}_Careers",
                "{T}", "{U}", "{t}", "External_Careers", "ExternalCareerSite", "{T}ExternalCareerSite",
                "{U}ExternalCareerSite", "careers", "jobs"]


def _works(http: Http, p: dict) -> bool:
    try:
        d = http.post_json(f"{p['api']}/jobs", {"appliedFacets": {}, "limit": 1, "offset": 0,
                                                "searchText": ""},
                           headers={"Accept": "application/json"})
        return "jobPostings" in d
    except Exception:
        return False


def discover(http: Http, url: str) -> dict | None:
    """The tenant host is usually right even when the site name isn't: find the real site."""
    p = parse(url)
    if p and _works(http, p):
        return p
    u = urlparse(url)
    base = f"{u.scheme or 'https'}://{u.netloc}"
    tenant = u.netloc.split(".")[0]
    try:  # the bare host often redirects to the default site
        r = http.request("GET", base + "/", allow_redirects=True)
        q = parse(r.url)
        if q and q["site"] and _works(http, q):
            return q
    except Exception:
        pass
    for s in SITE_GUESSES:
        q = parse(f"{base}/{s.format(T=tenant.capitalize(), U=tenant.upper(), t=tenant)}")
        if q and _works(http, q):
            return q
    return None


def crawl(http: Http, company: str, url: str, search_terms: list[str],
          max_jobs: int = 2000) -> Iterator[Job]:
    p = discover(http, url)
    if not p:
        raise ValueError(f"No working Workday board at {url}")
    if p["public"] not in url:
        log.warning("%s: Workday board is %s (not %s); update the URL", company, p["public"], url)
    seen: set[str] = set()
    for term in (search_terms or [""]):
        offset, total = 0, None
        while True:
            data = http.post_json(f"{p['api']}/jobs", {
                "appliedFacets": {}, "limit": PAGE, "offset": offset, "searchText": term,
            }, headers={"Accept": "application/json"})
            if total is None:  # Workday only reports total reliably on page 1
                total = data.get("total") or 0
            posts = data.get("jobPostings") or []
            for jp in posts:
                path = jp.get("externalPath") or ""
                if not path or path in seen:
                    continue
                seen.add(path)
                ext_id = (jp.get("bulletFields") or [path.rsplit("_", 1)[-1]])[0]
                yield Job(
                    source="workday", company=company, external_id=str(ext_id),
                    title=jp.get("title", "").strip(),
                    url=f"{p['public']}{path}",
                    location=jp.get("locationsText", "") or "",
                    posted=jp.get("postedOn", "") or "",
                    extra={"api_path": f"{p['api']}{path}"},
                )
                if len(seen) >= max_jobs:
                    return
            offset += PAGE
            if not posts or offset >= total:
                break
        log.info("workday %s term=%r: %d jobs so far", company, term, len(seen))


def enrich(http: Http, job: Job) -> Job:
    data = http.get_json(job.extra["api_path"], headers={"Accept": "application/json"})
    info = data.get("jobPostingInfo") or {}
    job.description = html_to_text(info.get("jobDescription", ""))
    job.location = info.get("location") or job.location
    extra_locs = info.get("additionalLocations") or []
    if extra_locs:
        job.location = "; ".join([job.location, *extra_locs])
    if info.get("externalUrl"):
        job.url = info["externalUrl"]
    job.extra["time_type"] = info.get("timeType", "")
    job.extra["start_date"] = info.get("startDate", "")
    if info.get("remoteType"):
        job.extra["remote_type"] = info["remoteType"]
        job.remote = "remote" in info["remoteType"].lower()
    return job
