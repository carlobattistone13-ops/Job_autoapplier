"""Regression tests for problems seen in the first real run (Nov 2026)."""
import json

import pytest
import yaml

from autoapplier import cli, sources
from autoapplier.match import prefilter_title, relevance
from autoapplier.models import Job
from tests.test_pipeline import FakeHttp


def make_cfg(tmp_path, companies, extra=""):
    (tmp_path / "cv.md").write_text("Jane. MSc Biomedical Engineering. Python, PyTorch, "
                                    "signal processing, NLP thesis on multimodal BERT. " * 4)
    (tmp_path / "companies.yaml").write_text(yaml.safe_dump(companies))
    (tmp_path / "config.yaml").write_text(f"""
profile: {{name: Carlo, email: c@example.com, cv_path: cv.md}}
preferences: {{title_include: [intern], locations: [Italy, Germany], min_score: 70,
               priority_keywords: [data, AI, signal]}}
crawl: {{delay_seconds: 0}}
llm: {{provider: huggingface, score_model: m, letter_model: m, api_key: hf_x}}
companies_file: companies.yaml
{extra}""")
    return str(tmp_path / "config.yaml")


def test_402_stops_after_first_call_and_duplicates_scored_once(tmp_path, monkeypatch):
    from autoapplier import llm as llm_mod
    cfg_path = make_cfg(tmp_path, [{"name": "AWS", "url": "https://boards.greenhouse.io/aws"}])
    jobs = [Job("greenhouse", "AWS", str(i), "Associate Solutions Architect Intern", f"https://x/{i}",
                location="Milan, Italy", description="Python and data. Milan, Italy.") for i in range(5)]
    jobs.append(Job("greenhouse", "AWS", "9", "Data Science Intern", "https://x/9", location="Munich, Germany",
                    description="ML in Munich, Germany"))
    monkeypatch.setattr(sources, "crawl_company", lambda http, c, terms: iter(jobs))
    calls = []

    class R:
        def __init__(self, code, body): self.status_code, self._b, self.headers, self.text = code, body, {}, json.dumps(body)
        def json(self): return self._b

    def post_402(url, headers, json, timeout):
        calls.append(1)
        return R(402, {"error": "Purchase pre-paid credits"})
    monkeypatch.setattr(llm_mod.requests, "post", post_402)
    cli.main(["-c", cfg_path, "crawl"])
    cli.main(["-c", cfg_path, "match"])
    assert len(calls) == 1  # stopped at the first 402 instead of 80 failures

    calls.clear()

    def post_ok(url, headers, json, timeout):
        calls.append(json["messages"][1]["content"])
        return R(200, {"choices": [{"message": {"content": '{"score": 81, "recommendation": "apply"}'}}]})
    monkeypatch.setattr(llm_mod.requests, "post", post_ok)
    cli.main(["-c", cfg_path, "match"])
    assert len(calls) == 2  # 5 identical postings scored once + the other job
    db = cli.get_db(cli.load_config(cfg_path))
    assert all(r["score"] == 81 for r in db.rows("active=1"))


def test_same_board_crawled_once_and_urlless_company_deactivated(tmp_path, monkeypatch):
    cfg_path = make_cfg(tmp_path, [
        {"name": "J&J MedTech", "url": "https://jj.wd5.myworkdayjobs.com/JJ"},
        {"name": "J&J Innovative Medicine", "url": "https://jj.wd5.myworkdayjobs.com/JJ/"},
        {"name": "Wise", "url": "https://boards.greenhouse.io/wise"}])
    crawled = []

    def crawl_company(http, c, terms):
        crawled.append(c["name"])
        yield Job("workday", c["name"], "1", "Data Intern", "u", location="Milan, Italy")
    monkeypatch.setattr(sources, "crawl_company", crawl_company)
    cli.main(["-c", cfg_path, "crawl"])
    assert crawled == ["J&J MedTech", "Wise"]
    # the wrong Wise link is removed from the companies file: its old jobs must leave the report
    cf = tmp_path / "companies.yaml"
    cf.write_text(yaml.safe_dump([{"name": "J&J MedTech", "url": "https://jj.wd5.myworkdayjobs.com/JJ"},
                                  {"name": "Wise"}]))
    cli.main(["-c", cfg_path, "crawl"])
    db = cli.get_db(cli.load_config(cfg_path))
    assert db.rows("company='Wise'")[0]["active"] == 0


def test_unknown_location_needs_evidence_after_details():
    prefs = {"title_include": ["intern"], "locations": ["Italy", "Germany"]}
    j = Job("phenom", "Lilly", "1", "Grad Intern - Data", "u", location="")
    assert prefilter_title(j, prefs) == "pass"                 # before details: give it a chance
    j.description = "Based in Indianapolis, Indiana, United States."
    assert prefilter_title(j, prefs, final=True) == "location unknown"
    j.description = "This internship is based in Milan, Italy."
    assert prefilter_title(j, prefs, final=True) == "pass"
    j2 = Job("workday", "NVIDIA", "2", "Intern", "u", location="2 Locations", description="Santa Clara, CA")
    assert prefilter_title(j2, prefs, final=True) == "location unknown"


def test_relevance_ranks_technical_italian_fit_a_first():
    prefs = {"priority_keywords": ["data", "AI", "signal", "machine learning"]}
    a = Job("x", "c", "1", "Data Science & AI Intern", "u", location="Milan, Italy", extra={"company": {"fit": "A"}})
    b = Job("x", "c", "2", "Regulatory Affairs Intern", "u", location="Basel", extra={"company": {"fit": "C"}})
    assert relevance(a, prefs) > relevance(b, prefs)


def test_greenhouse_falls_back_to_board_page_when_api_is_off():
    from autoapplier.sources import greenhouse
    page1 = ('<a href="https://job-boards.greenhouse.io/deepmind/jobs/7645641">Research Engineer, Media Integrity New</a>'
             '<a href="https://job-boards.greenhouse.io/deepmind/jobs/6843731">Student Researcher 2027</a>')

    class H(FakeHttp):
        def get_json(self, url, **kw):
            raise RuntimeError("404 Client Error: Not Found")

        def get_text(self, url, **kw):
            return page1 if url.endswith("page=1") else page1  # page 2 repeats -> stop
    jobs = list(greenhouse.crawl(H({}), "Google DeepMind", "https://job-boards.greenhouse.io/deepmind", []))
    assert [j.external_id for j in jobs] == ["7645641", "6843731"]
    assert jobs[0].title == "Research Engineer, Media Integrity" and jobs[0].source == "generic"


def test_pages_without_charset_are_read_as_utf8(monkeypatch):
    from autoapplier.http import Http

    class R:
        status_code = 200
        headers = {"content-type": "text/html"}
        content = "Intern · Siena – Italy".encode("utf-8")
        text = content.decode("latin-1")  # what requests guesses without a charset
        def raise_for_status(self): pass
    h = Http(delay=0)
    monkeypatch.setattr(h.s, "request", lambda *a, **k: R())
    assert h.get_text("https://philogen.com/careers") == "Intern · Siena – Italy"


def test_resolve_ignores_empty_or_namesake_boards():
    from autoapplier.resolve import probe

    class P(FakeHttp):
        def get_json(self, url, **kw):
            if "workable.com/api/v1/widget/accounts/menarini" in url:
                return {"name": "menarini", "jobs": []}           # empty account: not evidence
            if "workable.com/api/v1/widget/accounts/cosmo" in url:
                return {"name": "Cosmo Ltd", "jobs": [{"title": "x"}]}
            raise RuntimeError("404")

        def get_text(self, url, **kw):
            raise RuntimeError("404")
    assert probe(P({}), "Menarini Group") is None
    assert probe(P({}), "Cosmo Pharmaceuticals") is None


def test_name_probe_only_suggests_when_company_has_a_website(tmp_path, monkeypatch):
    from autoapplier import resolve
    (tmp_path / "companies.yaml").write_text(yaml.safe_dump([{"name": "Wise", "website": "https://www.wiseneuro.com"}]))
    (tmp_path / "config.yaml").write_text("companies_file: companies.yaml\n")
    monkeypatch.setattr(resolve, "from_website", lambda http, w: None)
    monkeypatch.setattr(resolve, "probe", lambda http, n, workday=False:
                        {"url": "https://boards.greenhouse.io/wise", "via": "greenhouse", "jobs": 19, "confidence": "high"})
    cli.main(["-c", str(tmp_path / "config.yaml"), "resolve"])
    c = yaml.safe_load((tmp_path / "companies.yaml").read_text())[0]
    assert "url" not in c and c["suggested_url"] == "https://boards.greenhouse.io/wise"


def test_phenom_uses_workday_link_when_available():
    from autoapplier.sources import phenom
    p = phenom.parse("https://careers.gehealthcare.com/global/en/search-results")
    j = phenom._to_job(p, "GE HealthCare", {"jobId": "R4048532", "title": "Clinical Application Intern",
        "applyUrl": "https://gehc.wd5.myworkdayjobs.com/GEHC_ExternalSite/job/ITA01-Milan/Clinical-Application-Intern_R4048532-1/apply"})
    assert j.url == "https://gehc.wd5.myworkdayjobs.com/GEHC_ExternalSite/job/ITA01-Milan/Clinical-Application-Intern_R4048532-1"
    http = FakeHttp({"/wday/cxs/gehc/GEHC_ExternalSite/job/ITA01-Milan/": {"jobPostingInfo": {
        "jobDescription": "<p>Clinical workflows, Italian and English</p>", "location": "Milan"}}})
    assert "Clinical workflows" in phenom.enrich(http, j).description
    j2 = phenom._to_job(p, "Siemens", {"jobId": "P-1", "title": "x"})
    assert j2.url == "https://careers.gehealthcare.com/global/en/job/P-1"
