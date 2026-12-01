"""Personio job boards ({company}.jobs.personio.de / .com), common with European companies."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Iterator
from urllib.parse import urlparse

from ..http import Http
from ..models import Job
from ..text import html_to_text


def parse(url: str) -> dict | None:
    host = urlparse(url).netloc.lower()
    for dom in (".jobs.personio.de", ".jobs.personio.com"):
        if host.endswith(dom):
            return {"slug": host[: -len(dom)], "host": host}
    return None


def crawl(http: Http, company: str, url: str, search_terms: list[str], **_) -> Iterator[Job]:
    p = parse(url)
    root = ET.fromstring(http.get_text(f"https://{p['host']}/xml?language=en").encode())
    for pos in root.iter("position"):
        g = lambda tag: (pos.findtext(tag) or "").strip()
        parts = []
        for jd in pos.iter("jobDescription"):
            parts.append(f"{(jd.findtext('name') or '').strip()}\n{html_to_text(jd.findtext('value') or '')}")
        offices = [g("office")] + [(o.text or "").strip() for o in pos.iter("additionalOffice")]
        yield Job(
            source="personio", company=company, external_id=g("id"), title=g("name"),
            url=f"https://{p['host']}/job/{g('id')}",
            location="; ".join(o for o in offices if o),
            description="\n\n".join(parts).strip(), posted=g("createdAt")[:10],
            extra={"employment_type": g("employmentType"), "seniority": g("seniority"),
                   "department": g("department")},
        )
