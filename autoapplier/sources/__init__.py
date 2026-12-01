"""ATS detection and dispatch."""
from __future__ import annotations

import logging
from typing import Iterator
from urllib.parse import urlparse

from ..http import Http
from ..models import Job
from . import (amazon, ashby, generic, greenhouse, lever, personio, phenom, recruitee,
               smartrecruiters, workable, workday)

log = logging.getLogger(__name__)

ADAPTERS = {
    "workday": workday,
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "smartrecruiters": smartrecruiters,
    "personio": personio,
    "recruitee": recruitee,
    "workable": workable,
    "amazon": amazon,
    "phenom": phenom,
    "generic": generic,
}
DETECT_ORDER = ["workday", "greenhouse", "lever", "ashby", "smartrecruiters", "personio",
                "recruitee", "workable", "amazon", "phenom"]

# company fields copied onto every job (shown in the report, given to the scorer)
META_FIELDS = ("fit", "sector", "italy_presence", "city", "why", "targets", "hq")


def detect(url: str) -> str:
    for name in DETECT_ORDER:
        if ADAPTERS[name].parse(url):
            return name
    return "generic"


def crawl_company(http: Http, company: dict, search_terms: list[str]) -> Iterator[Job]:
    """company: {name, url, [type], [search], [link_selector], [max_jobs], [fit, sector, ...]}"""
    url = company["url"]
    kind = company.get("type") or detect(url)
    terms = company.get("search", search_terms)
    kw = {"max_jobs": company.get("max_jobs", 2000)}
    if kind == "generic":
        # A custom careers page often runs on a known platform or embeds one: use it if so.
        html = None
        try:
            html = generic.render(url)
            embedded = generic.find_embedded_ats(html, url)
            if embedded and detect(embedded) != "generic":
                kind, url = detect(embedded), embedded
                log.info("%s: found embedded %s board at %s", company["name"], kind, url)
            elif "phApp.ddo" in html:
                m = phenom.PATH.match(urlparse(url).path)
                if m:
                    u = urlparse(url)
                    url = f"{u.scheme}://{u.netloc}/{m.group('country')}/{m.group('lang')}/search-results"
                    kind = "phenom"
        except Exception as e:
            log.debug("embed check failed for %s: %s", url, e)
        if kind == "generic":
            kw["link_selector"] = company.get("link_selector")
            kw["html"] = html
    log.info("Crawling %s (%s)", company["name"], kind)
    meta = {k: company[k] for k in META_FIELDS if company.get(k)}
    for job in ADAPTERS[kind].crawl(http, company["name"], url, terms, **kw):
        if meta:
            job.extra["company"] = meta
        yield job


def enrich(http: Http, job: Job) -> Job:
    mod = ADAPTERS.get(job.source)
    if mod and hasattr(mod, "enrich") and not job.description:
        return mod.enrich(http, job)
    return job
