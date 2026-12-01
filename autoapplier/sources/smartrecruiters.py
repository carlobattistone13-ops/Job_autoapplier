"""SmartRecruiters public postings API."""
from __future__ import annotations

from typing import Iterator
from urllib.parse import quote_plus, urlparse

from ..http import Http
from ..models import Job
from ..text import html_to_text


def parse(url: str) -> dict | None:
    u = urlparse(url)
    host = u.netloc.lower()
    if "smartrecruiters.com" not in host:
        return None
    parts = [p for p in u.path.split("/") if p]
    if "companies" in parts:  # api.smartrecruiters.com/v1/companies/{id}/postings
        parts = parts[parts.index("companies") + 1:]
    return {"company": parts[0]} if parts else None


def crawl(http: Http, company: str, url: str, search_terms: list[str],
          max_jobs: int = 2000, **_) -> Iterator[Job]:
    cid = parse(url)["company"]
    for term in (search_terms or [""]):
        offset = 0
        while offset < max_jobs:
            q = f"&q={quote_plus(term)}" if term else ""
            data = http.get_json(
                f"https://api.smartrecruiters.com/v1/companies/{cid}/postings?limit=100&offset={offset}{q}")
            items = data.get("content") or []
            for j in items:
                loc = j.get("location") or {}
                yield Job(
                    source="smartrecruiters", company=company, external_id=str(j["id"]),
                    title=(j.get("name") or "").strip(),
                    url=f"https://jobs.smartrecruiters.com/{cid}/{j['id']}",
                    location=", ".join(x for x in [loc.get("city"), loc.get("region"),
                                                    loc.get("country", "").upper()] if x),
                    posted=j.get("releasedDate", "") or "",
                    remote=loc.get("remote"),
                    extra={"detail": j.get("ref")},
                )
            offset += 100
            if len(items) < 100 or offset >= (data.get("totalFound") or 0):
                break


def enrich(http: Http, job: Job) -> Job:
    if not job.extra.get("detail"):
        return job
    d = http.get_json(job.extra["detail"])
    sections = ((d.get("jobAd") or {}).get("sections")) or {}
    parts = []
    for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
        s = sections.get(key) or {}
        if s.get("text"):
            parts.append(f"{s.get('title', '')}\n{html_to_text(s['text'])}")
    job.description = "\n\n".join(parts)
    if d.get("postingUrl"):
        job.url = d["postingUrl"]
    return job
