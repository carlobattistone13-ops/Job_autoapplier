"""amazon.jobs (Amazon and AWS) via its search.json endpoint.

Keeps the filters in the URL you give, e.g.
https://www.amazon.jobs/en/search?base_query=intern&country=ITA
"""
from __future__ import annotations

from typing import Iterator
from urllib.parse import parse_qsl, urlencode, urlparse

from ..http import Http
from ..models import Job
from ..text import html_to_text

PAGE = 100


def parse(url: str) -> dict | None:
    u = urlparse(url)
    if not u.netloc.lower().endswith("amazon.jobs"):
        return None
    params = [(k, v) for k, v in parse_qsl(u.query) if k not in ("offset", "result_limit")]
    return {"params": params}


def crawl(http: Http, company: str, url: str, search_terms: list[str],
          max_jobs: int = 2000, **_) -> Iterator[Job]:
    p = parse(url)
    has_query = any(k == "base_query" and v for k, v in p["params"])
    terms = [None] if has_query else (search_terms or [""])
    seen: set[str] = set()
    for term in terms:
        params = list(p["params"])
        if term is not None:
            params = [(k, v) for k, v in params if k != "base_query"] + [("base_query", term)]
        offset = 0
        while len(seen) < max_jobs:
            q = urlencode(params + [("result_limit", PAGE), ("offset", offset), ("sort", "recent")])
            data = http.get_json(f"https://www.amazon.jobs/en/search.json?{q}")
            jobs = data.get("jobs") or []
            for j in jobs:
                jid = str(j.get("id_icims") or j.get("id"))
                if jid in seen:
                    continue
                seen.add(jid)
                desc = "\n\n".join(x for x in [
                    html_to_text(j.get("description", "")),
                    "Basic qualifications:\n" + html_to_text(j.get("basic_qualifications", "")),
                    "Preferred qualifications:\n" + html_to_text(j.get("preferred_qualifications", "")),
                ] if x.strip())
                yield Job(
                    source="amazon", company=company, external_id=jid,
                    title=(j.get("title") or "").strip(),
                    url=f"https://www.amazon.jobs{j.get('job_path', '')}",
                    location=j.get("normalized_location") or j.get("location") or "",
                    description=desc, posted=j.get("posted_date", "") or "",
                    extra={"team": j.get("team", {}).get("label") if isinstance(j.get("team"), dict) else j.get("team")},
                )
            offset += PAGE
            if len(jobs) < PAGE or offset >= (data.get("hits") or 0):
                break
