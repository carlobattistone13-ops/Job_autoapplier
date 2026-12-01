"""Lever public postings API (US and EU instances)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterator
from urllib.parse import urlparse

from ..http import Http
from ..models import Job
from ..text import html_to_text


def parse(url: str) -> dict | None:
    u = urlparse(url)
    host = u.netloc.lower()
    if not host.endswith("lever.co"):
        return None
    parts = [p for p in u.path.split("/") if p]
    if host.startswith("api"):
        if "postings" in parts:
            parts = parts[parts.index("postings") + 1:]
    if not parts:
        return None
    api = "https://api.eu.lever.co" if ".eu." in host else "https://api.lever.co"
    return {"company": parts[0], "api": api}


def crawl(http: Http, company: str, url: str, search_terms: list[str], **_) -> Iterator[Job]:
    p = parse(url)
    skip = 0
    while True:
        batch = http.get_json(f"{p['api']}/v0/postings/{p['company']}?mode=json&skip={skip}&limit=100")
        if not batch:
            break
        for j in batch:
            cats = j.get("categories") or {}
            parts = [j.get("descriptionPlain") or html_to_text(j.get("description", ""))]
            for lst in j.get("lists") or []:
                parts.append(f"\n{lst.get('text', '')}\n{html_to_text(lst.get('content', ''))}")
            parts.append(j.get("additionalPlain") or "")
            created = j.get("createdAt")
            posted = (datetime.fromtimestamp(created / 1000, tz=timezone.utc).date().isoformat()
                      if created else "")
            loc = cats.get("location") or ", ".join(cats.get("allLocations") or [])
            yield Job(
                source="lever", company=company, external_id=j["id"],
                title=(j.get("text") or "").strip(), url=j.get("hostedUrl", ""),
                location=loc or "", description="\n".join(x for x in parts if x).strip(),
                posted=posted,
                remote=(j.get("workplaceType") == "remote") if j.get("workplaceType") else None,
                extra={"team": cats.get("team"), "commitment": cats.get("commitment"),
                       "apply_url": j.get("applyUrl")},
            )
        if len(batch) < 100:
            break
        skip += 100
