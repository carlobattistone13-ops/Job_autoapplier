"""Recruitee job boards ({company}.recruitee.com)."""
from __future__ import annotations

from typing import Iterator
from urllib.parse import urlparse

from ..http import Http
from ..models import Job
from ..text import html_to_text


def parse(url: str) -> dict | None:
    host = urlparse(url).netloc.lower()
    if host.endswith(".recruitee.com") and not host.startswith("api."):
        return {"slug": host.split(".")[0]}
    return None


def crawl(http: Http, company: str, url: str, search_terms: list[str], **_) -> Iterator[Job]:
    slug = parse(url)["slug"]
    data = http.get_json(f"https://{slug}.recruitee.com/api/offers/")
    for o in data.get("offers", []):
        if o.get("status") not in (None, "published"):
            continue
        loc = o.get("location") or ", ".join(x for x in [o.get("city"), o.get("country")] if x)
        yield Job(
            source="recruitee", company=company, external_id=str(o["id"]),
            title=(o.get("title") or "").strip(), url=o.get("careers_url", ""),
            location=loc, posted=(o.get("published_at") or "")[:10], remote=o.get("remote"),
            description=html_to_text((o.get("description") or "") + "\n" + (o.get("requirements") or "")),
            extra={"department": o.get("department"), "employment_type": o.get("employment_type_code")},
        )
