"""Find a company's job board when you only know its name.

Tries likely board slugs on public ATS APIs (Greenhouse, Lever, Ashby, SmartRecruiters,
Personio, Recruitee, and optionally Workday). Startups and scale-ups are usually found;
big corporations with their own career sites usually are not; add those links by hand.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from difflib import SequenceMatcher

from .http import Http

log = logging.getLogger(__name__)

SUFFIXES = re.compile(
    r"\b(s\.?p\.?a\.?|s\.?r\.?l\.?|inc\.?|ltd\.?|llc|plc|gmbh|ag|se|sa|nv|bv|ab|as|oy|"
    r"group|holding|holdings|company|co\.?|corp\.?|corporation|technologies|technology|"
    r"labs?|ai|health|healthcare|medical|pharma|pharmaceuticals?|therapeutics|bio)\b", re.I)


def _ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def slugs(name: str) -> list[str]:
    base = _ascii(re.sub(r"\(.*?\)", "", name)).lower().replace("&", "and")
    words = re.findall(r"[a-z0-9]+", base)
    core = re.findall(r"[a-z0-9]+", SUFFIXES.sub(" ", base))
    cands = ["".join(words), "-".join(words), "".join(core), "-".join(core)]
    if words:
        cands.append(words[0])
    out = []
    for c in cands:
        if c and len(c) >= 3 and c not in out:
            out.append(c)
    return out[:4]


def similar(a: str, b: str) -> float:
    n = lambda s: re.sub(r"[^a-z0-9]", "", _ascii(s).lower())
    return SequenceMatcher(None, n(a), n(b)).ratio()


def _try(fn):
    try:
        return fn()
    except Exception:
        return None


def probe(http: Http, name: str, workday: bool = False) -> dict | None:
    """Return {"url", "via", "jobs", "confidence"} for the first board found, else None."""
    for s in slugs(name):
        d = _try(lambda: http.get_json(f"https://boards-api.greenhouse.io/v1/boards/{s}"))
        if d and d.get("name"):
            conf = "high" if similar(d["name"], name) > 0.6 else "check"
            jobs = _try(lambda: len(http.get_json(
                f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs").get("jobs", []))) or 0
            if jobs or conf == "high":
                return {"url": f"https://boards.greenhouse.io/{s}", "via": "greenhouse",
                        "jobs": jobs, "confidence": conf, "board_name": d["name"]}
        for api, host in (("https://api.lever.co", "jobs.lever.co"),
                          ("https://api.eu.lever.co", "jobs.eu.lever.co")):
            d = _try(lambda: http.get_json(f"{api}/v0/postings/{s}?mode=json&limit=200"))
            if isinstance(d, list) and d:
                return {"url": f"https://{host}/{s}", "via": "lever", "jobs": len(d),
                        "confidence": "check"}
        d = _try(lambda: http.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{s}"))
        if d and d.get("jobs"):
            return {"url": f"https://jobs.ashbyhq.com/{s}", "via": "ashby",
                    "jobs": len(d["jobs"]), "confidence": "check"}
        d = _try(lambda: http.get_json(
            f"https://api.smartrecruiters.com/v1/companies/{s}/postings?limit=1"))
        if d and d.get("totalFound"):
            cname = ((d.get("content") or [{}])[0].get("company") or {}).get("name", "")
            conf = "high" if cname and similar(cname, name) > 0.6 else "check"
            return {"url": f"https://careers.smartrecruiters.com/{s}", "via": "smartrecruiters",
                    "jobs": d["totalFound"], "confidence": conf, "board_name": cname}
        t = _try(lambda: http.get_text(f"https://{s}.jobs.personio.de/xml?language=en"))
        if t and "<workzag-jobs" in t and "<position>" in t:
            return {"url": f"https://{s}.jobs.personio.de", "via": "personio",
                    "jobs": t.count("<position>"), "confidence": "check"}
        d = _try(lambda: http.get_json(f"https://apply.workable.com/api/v1/widget/accounts/{s}"))
        if d and d.get("jobs") and d.get("name") and similar(d["name"], name) > 0.6:
            return {"url": f"https://apply.workable.com/{s}/", "via": "workable",
                    "jobs": len(d["jobs"]), "confidence": "high", "board_name": d["name"]}
        d = _try(lambda: http.get_json(f"https://{s}.recruitee.com/api/offers/"))
        if d and d.get("offers"):
            return {"url": f"https://{s}.recruitee.com", "via": "recruitee",
                    "jobs": len(d["offers"]), "confidence": "check"}
    if workday:
        return probe_workday(http, name)
    return None


WD_SITES = ["External", "Careers", "{C}Careers", "{C}_Careers", "{c}", "External_Careers",
            "ExternalCareerSite", "{C}ExternalCareerSite", "jobs", "careers"]


def probe_workday(http: Http, name: str) -> dict | None:
    for s in slugs(name)[:2]:
        s = s.replace("-", "")
        for wd in ("wd1", "wd3", "wd5", "wd103"):
            for site in WD_SITES:
                site = site.format(C=s.capitalize(), c=s)
                url = f"https://{s}.{wd}.myworkdayjobs.com/wday/cxs/{s}/{site}/jobs"
                d = _try(lambda: http.post_json(url, {"appliedFacets": {}, "limit": 1,
                                                      "offset": 0, "searchText": ""}))
                if d and "jobPostings" in d:
                    return {"url": f"https://{s}.{wd}.myworkdayjobs.com/{site}", "via": "workday",
                            "jobs": d.get("total", 0), "confidence": "check"}
    return None


CAREERS_TEXT = re.compile(
    r"\b(careers?|jobs?|join (us|the team|our team)|work with us|lavora con noi|"
    r"lavora con me|opportunit(à|a|ies)|posizioni aperte|carriere|we.re hiring|hiring)\b", re.I)
CAREERS_HREF = re.compile(r"/(careers?|jobs?|join-?us|work-with-us|lavora-con-noi|carriere|"
                          r"opportunit|posizioni)", re.I)


def from_website(http: Http, website: str) -> dict | None:
    """Homepage -> careers page -> embedded/linked ATS board. Returns a probe-style dict."""
    from urllib.parse import urljoin, urlparse
    from bs4 import BeautifulSoup
    from . import sources
    from .sources import generic

    html = _try(lambda: http.get_text(website))
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    # 1) the homepage itself may link straight to an ATS board
    ats = generic.find_embedded_ats(html, website)
    if ats and sources.detect(ats) != "generic":
        return {"url": ats, "via": sources.detect(ats), "jobs": "?", "confidence": "high",
                "board_name": "linked from homepage"}
    # 2) find the careers page
    best = None
    for a in soup.find_all("a", href=True):
        href = urljoin(website, a["href"]).split("#")[0]
        if urlparse(href).netloc not in (urlparse(website).netloc, "") and \
                sources.detect(href) == "generic":
            continue
        text = " ".join(a.get_text(" ").split())
        if CAREERS_TEXT.search(text) or CAREERS_HREF.search(urlparse(href).path):
            best = href
            break
    if not best:
        return None
    if sources.detect(best) != "generic":
        return {"url": best, "via": sources.detect(best), "jobs": "?", "confidence": "high"}
    page = _try(lambda: http.get_text(best)) or ""
    ats = generic.find_embedded_ats(page, best)
    if ats and sources.detect(ats) != "generic":
        return {"url": ats, "via": sources.detect(ats), "jobs": "?", "confidence": "high",
                "board_name": f"linked from {best}"}
    return {"url": best, "via": "careers page", "jobs": "?", "confidence": "check"}
