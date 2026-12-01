"""Greenhouse public job board API."""
from __future__ import annotations

from typing import Iterator
from urllib.parse import urlparse, parse_qs

from ..http import Http
from ..models import Job
from ..text import html_to_text


def parse(url: str) -> dict | None:
    u = urlparse(url)
    host = u.netloc.lower()
    if "greenhouse.io" not in host:
        return None
    qs = parse_qs(u.query)
    if "for" in qs:  # boards.greenhouse.io/embed/job_board?for=acme
        return {"token": qs["for"][0]}
    parts = [p for p in u.path.split("/") if p and p != "embed"]
    if host.startswith("boards-api"):
        # boards-api.greenhouse.io/v1/boards/{token}/...
        if "boards" in parts:
            return {"token": parts[parts.index("boards") + 1]}
        return None
    return {"token": parts[0]} if parts else None


def crawl_html(http: Http, company: str, token: str) -> Iterator[Job]:
    """Some boards (e.g. DeepMind) disable the JSON API: read the public board pages instead.
    Details come later from each job page (generic.enrich reads its schema.org data)."""
    import re
    from . import generic
    seen = set()
    for page in range(1, 30):
        html = http.get_text(f"https://job-boards.greenhouse.io/{token}?page={page}")
        links = generic.extract_links(html, f"https://job-boards.greenhouse.io/{token}",
                                      selector=f'a[href*="/{token}/jobs/"]')
        new = [(h, t) for h, t in links if h not in seen]
        if not new:
            break
        for href, text in new:
            seen.add(href)
            m = re.search(r"/jobs/(\d+)", href)
            yield Job(source="generic", company=company,
                      external_id=m.group(1) if m else href[-12:],
                      title=re.sub(r"\s*New$", "", text.split("  ")[0]).strip()[:150], url=href)


def crawl(http: Http, company: str, url: str, search_terms: list[str], **_) -> Iterator[Job]:
    token = parse(url)["token"]
    try:
        data = http.get_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true")
    except Exception as e:
        if "404" not in str(e):
            raise
        yield from crawl_html(http, company, token)
        return
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        offices = ", ".join(o.get("name", "") for o in j.get("offices") or [] if o.get("name"))
        yield Job(
            source="greenhouse", company=company, external_id=str(j["id"]),
            title=j.get("title", "").strip(), url=j.get("absolute_url", ""),
            location=loc or offices, description=html_to_text(j.get("content", "")),
            posted=j.get("updated_at", "") or "",
            remote=("remote" in loc.lower()) if loc else None,
            extra={"departments": [d.get("name") for d in j.get("departments") or []]},
        )
