"""Ashby public job board API."""
from __future__ import annotations

from typing import Iterator
from urllib.parse import urlparse

from ..http import Http
from ..models import Job
from ..text import html_to_text


def parse(url: str) -> dict | None:
    u = urlparse(url)
    if "ashbyhq.com" not in u.netloc.lower():
        return None
    parts = [p for p in u.path.split("/") if p]
    if "job-board" in parts:  # api.ashbyhq.com/posting-api/job-board/{name}
        parts = parts[parts.index("job-board") + 1:]
    return {"board": parts[0]} if parts else None


def crawl(http: Http, company: str, url: str, search_terms: list[str], **_) -> Iterator[Job]:
    board = parse(url)["board"]
    data = http.get_json(
        f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true")
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [
            (s.get("location") or "") for s in j.get("secondaryLocations") or []]
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        yield Job(
            source="ashby", company=company, external_id=j["id"],
            title=(j.get("title") or "").strip(), url=j.get("jobUrl", ""),
            location="; ".join(l for l in locs if l),
            description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", "")),
            posted=j.get("publishedAt", "") or "",
            remote=j.get("isRemote"),
            extra={"employment_type": j.get("employmentType"), "department": j.get("department"),
                   "compensation": comp, "apply_url": j.get("applyUrl")},
        )
