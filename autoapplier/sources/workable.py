"""Workable job boards (apply.workable.com/{company}), common with European start-ups."""
from __future__ import annotations

from typing import Iterator
from urllib.parse import urlparse

from ..http import Http
from ..models import Job


def parse(url: str) -> dict | None:
    u = urlparse(url)
    host = u.netloc.lower()
    parts = [p for p in u.path.split("/") if p]
    if host == "apply.workable.com" and parts and parts[0] != "api":
        return {"slug": parts[0]}
    if host.endswith(".workable.com") and host.split(".")[0] not in ("apply", "jobs", "www"):
        return {"slug": host.split(".")[0]}  # legacy {company}.workable.com
    return None


def crawl(http: Http, company: str, url: str, search_terms: list[str], **_) -> Iterator[Job]:
    slug = parse(url)["slug"]
    data = http.get_json(f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
    for j in data.get("jobs", []):
        loc = ", ".join(x for x in [j.get("city"), j.get("state"), j.get("country")] if x)
        code = j.get("shortcode") or j.get("id")
        yield Job(
            source="workable", company=company, external_id=str(code),
            title=(j.get("title") or "").strip(),
            url=j.get("url") or f"https://apply.workable.com/{slug}/j/{code}/",
            location=loc, posted=j.get("published_on", "") or "",
            remote=j.get("telecommuting"),
            extra={"slug": slug, "employment_type": j.get("employment_type"),
                   "department": j.get("department")},
        )


def enrich(http: Http, job: Job) -> Job:
    # Workable serves each posting as Markdown at /jobs/view/{code}.md
    slug = job.extra.get("slug")
    if slug:
        try:
            job.description = http.get_text(
                f"https://apply.workable.com/{slug}/jobs/view/{job.external_id}.md")[:20000]
            return job
        except Exception:
            pass
    from . import generic
    return generic.enrich(http, job)
