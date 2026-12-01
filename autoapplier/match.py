"""Two-stage matching: cheap rule prefilter, then Claude scores survivors against the CV."""
from __future__ import annotations

import json
import re

from .llm import LLM, cached, parse_json
from .models import Job


def _has_any(text: str, words: list[str]) -> str | None:
    for w in words or []:
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(w)}(?![A-Za-z0-9])", text, re.I):
            return w
    return None


def relevance(job: Job, prefs: dict) -> float:
    """Cheap pre-ranking so the model's budget goes to the most promising jobs first."""
    kws = prefs.get("priority_keywords") or []
    title_hits = sum(1 for k in kws if _has_any(job.title, [k]))
    desc_hits = sum(1 for k in kws if _has_any(job.description[:4000], [k])) if job.description else 0
    fit = str((job.extra.get("company") or {}).get("fit", "")).upper()
    near = 1.0 if _has_any(job.location, prefs.get("preferred_locations") or []) else 0.0
    return 3 * title_hits + desc_hits + {"A": 3, "B": 1.5}.get(fit, 0) + near


def _other_country(location: str) -> bool:
    """'Remote - Germany' names a country; 'Remote' or 'Remote, EMEA' does not."""
    from .presets import COUNTRIES
    return bool(_has_any(location, [w for ws in COUNTRIES.values() for w in ws if len(w) > 3]))


def _location_from_text(text: str, prefs: dict) -> bool:
    return bool(_has_any(text[:6000], (prefs.get("locations") or []) + ["remote"]))


def prefilter_title(job: Job, prefs: dict, final: bool = False) -> str:
    """Title + location rules. Before the description is fetched (final=False) an unknown
    location passes; after it (final=True) the description must name an accepted location."""
    if not job.title:
        return "no title"
    if prefs.get("title_include") and not _has_any(job.title, prefs["title_include"]):
        return "title lacks include keywords"
    hit = _has_any(job.title, prefs.get("title_exclude"))
    if hit:
        return f"title excluded: {hit}"
    hit = _has_any(job.title, prefs.get("field_exclude"))
    if hit and not _has_any(job.title, prefs.get("field_rescue")):
        return f"field excluded: {hit}"
    locs = prefs.get("locations") or []
    vague = re.fullmatch(r"\s*\d+\s+locations?\s*", job.location or "", re.I)  # Workday multi-site
    if final and locs and (not job.location or vague) and not prefs.get("allow_unknown_location"):
        if not (job.description and _location_from_text(job.description, prefs)):
            return "location unknown"
    if locs and job.location and not vague:
        remote_ok = prefs.get("allow_remote", True) and (
            job.remote or re.search(r"\bremote\b", job.location, re.I))
        if remote_ok and re.search(r"\bremote\b", job.location, re.I) and \
                not _has_any(job.location, locs) and _other_country(job.location):
            return f"remote, but only in: {job.location[:60]}"
        if not remote_ok and not _has_any(job.location, locs):
            return f"location: {job.location[:60]}"
    return "pass"


def prefilter_description(job: Job, prefs: dict) -> str:
    hit = _has_any(job.description, prefs.get("description_exclude"))
    return f"description excluded: {hit}" if hit else "pass"


SCORER_SYSTEM = """You are a sharp, honest technical recruiter screening job postings for one candidate.
Judge fit strictly from evidence in the CV. Do not inflate scores: a score of 80+ means the candidate
meets nearly all hard requirements and would plausibly get an interview. Penalise seniority mismatches,
missing must-have skills, required languages/licences/clearances/visas the CV does not show, and
locations the candidate has not said they accept. If the candidate is a student seeking
internships, roles that need a completed degree or years of experience are a poor fit, and
internship/thesis/trainee roles must also fit their study dates and availability.

Scoring guide:
 90-100 excellent fit, apply immediately
 75-89  strong fit, apply
 60-74  partial fit, worth applying if interested
 40-59  weak fit, notable gaps
 0-39   poor fit or dealbreaker

Reply with ONLY a JSON object:
{"score": <int 0-100>,
 "recommendation": "apply" | "maybe" | "skip",
 "summary": "<one sentence on why>",
 "strengths": ["<CV evidence matching requirements>", ...],
 "gaps": ["<requirement the CV doesn't show>", ...],
 "seniority": "below" | "match" | "above",
 "dealbreakers": ["<hard blockers, if any>"]}"""


class Scorer:
    def __init__(self, llm: LLM, cv_text: str, prefs: dict, context: str = ""):
        self.llm = llm
        keys = ("level", "target_roles", "countries", "preferred_locations", "allow_remote", "seniority",
                "notes", "salary_min", "work_authorization", "availability", "languages")
        if not prefs.get("countries"):
            keys += ("locations",)
        clean = {k: ([x for x in v if not str(x).startswith("TODO")] if isinstance(v, list) else v)
                 for k, v in prefs.items() if k in keys}
        pref_text = json.dumps({k: v for k, v in clean.items() if v not in (None, "", [])},
                               indent=1, ensure_ascii=False)
        self.system = [
            {"type": "text", "text": SCORER_SYSTEM},
            cached(f"<candidate_cv>\n{cv_text}\n</candidate_cv>\n{context}\n"
                   f"<candidate_preferences>\n{pref_text}\n</candidate_preferences>"),
        ]

    def score(self, job: Job) -> dict:
        desc = job.description[:12000] or "(no description available; judge from title only)"
        meta = job.extra.get("company") or {}
        ctx = ""
        if meta:
            ctx = ("\n<candidate_notes_on_company>\n" + "\n".join(
                f"{k}: {v}" for k, v in meta.items()) + "\n</candidate_notes_on_company>")
        user = (f"<job>\nCompany: {job.company}\nTitle: {job.title}\nLocation: {job.location}\n"
                f"Remote: {job.remote}\n\n{desc}\n</job>{ctx}")
        out = parse_json(self.llm.complete(self.system, user, max_tokens=800))
        out["score"] = max(0, min(100, int(out.get("score", 0))))
        return out
