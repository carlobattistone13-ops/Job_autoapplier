"""Offline tests: adapters against recorded-shape API payloads, prefilter, DB, CLI end-to-end
with the Anthropic API stubbed."""
import json
from pathlib import Path

import pytest

from autoapplier import sources
from autoapplier.match import prefilter_title, prefilter_description
from autoapplier.models import Job
from autoapplier.sources import generic, workday, greenhouse, lever, ashby, smartrecruiters


class FakeHttp:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def _find(self, url):
        self.calls.append(url)
        for k, v in self.routes.items():
            if k in url:
                return v(url) if callable(v) else v
        raise AssertionError(f"unexpected url {url}")

    def get_json(self, url, **kw): return self._find(url)
    def get_text(self, url, **kw): return self._find(url)

    def post_json(self, url, payload, **kw):
        self.calls.append((url, payload))
        return self.routes["POST"](url, payload)


@pytest.mark.parametrize("url,kind", [
    ("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite", "workday"),
    ("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/details/x", "workday"),
    ("https://wd3.myworkdaysite.com/recruiting/acme/External", "workday"),
    ("https://boards.greenhouse.io/monzo", "greenhouse"),
    ("https://job-boards.eu.greenhouse.io/acme/jobs/123", "greenhouse"),
    ("https://boards.greenhouse.io/embed/job_board?for=acme", "greenhouse"),
    ("https://jobs.lever.co/wise", "lever"),
    ("https://jobs.eu.lever.co/acme", "lever"),
    ("https://jobs.ashbyhq.com/openai", "ashby"),
    ("https://careers.smartrecruiters.com/Visa", "smartrecruiters"),
    ("https://example.com/careers", "generic"),
])
def test_detect(url, kind):
    assert sources.detect(url) == kind


def test_parse_details():
    p = workday.parse("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite")
    assert p["api"] == "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite"
    assert greenhouse.parse("https://boards.greenhouse.io/embed/job_board?for=acme")["token"] == "acme"
    assert lever.parse("https://jobs.eu.lever.co/acme")["api"] == "https://api.eu.lever.co"


def test_workday_paginates_and_enriches():
    def post(url, payload):
        assert url.endswith("/wday/cxs/acme/Ext/jobs")
        off = payload["offset"]
        n = 45
        posts = [{"title": f"Analyst {i}", "externalPath": f"/job/London/Analyst-{i}_R{i}",
                  "locationsText": "London", "postedOn": "Posted Today", "bulletFields": [f"R{i}"]}
                 for i in range(off, min(off + 20, n))]
        return {"total": n if off == 0 else 0, "jobPostings": posts}  # Workday quirk: total=0 later
    http = FakeHttp({"POST": post, "/job/London/Analyst-3_R3": {"jobPostingInfo": {
        "jobDescription": "<p>Do <b>SQL</b></p><ul><li>Python</li></ul>", "location": "London",
        "remoteType": "Hybrid", "externalUrl": "https://acme.wd1.myworkdayjobs.com/Ext/job/x"}}})
    jobs = list(workday.crawl(http, "Acme", "https://acme.wd1.myworkdayjobs.com/Ext", [""]))
    assert len(jobs) == 45 and jobs[3].external_id == "R3"
    j = workday.enrich(http, jobs[3])
    assert "SQL" in j.description and "• Python" in j.description and j.remote is False


def test_greenhouse_lever_ashby_smartrecruiters():
    http = FakeHttp({
        "boards-api.greenhouse.io/v1/boards/monzo/jobs": {"jobs": [{
            "id": 1, "title": "Data Analyst", "absolute_url": "https://x/1",
            "location": {"name": "London"}, "content": "&lt;p&gt;Hello &amp;amp; SQL&lt;/p&gt;"}]},
        "api.lever.co/v0/postings/wise": [{
            "id": "abc", "text": "Engineer", "hostedUrl": "https://jobs.lever.co/wise/abc",
            "categories": {"location": "London"}, "descriptionPlain": "Build things",
            "lists": [{"text": "Requirements", "content": "<li>Go</li>"}], "createdAt": 1700000000000}],
        "api.ashbyhq.com/posting-api/job-board/openai": {"jobs": [{
            "id": "z", "title": "Researcher", "jobUrl": "https://a/z", "location": "Remote",
            "isRemote": True, "descriptionPlain": "Research"}]},
        "api.smartrecruiters.com/v1/companies/Visa/postings?": {"totalFound": 1, "content": [{
            "id": "77", "name": "Analyst", "location": {"city": "London", "country": "gb"},
            "ref": "https://api.smartrecruiters.com/v1/companies/Visa/postings/77"}]},
        "api.smartrecruiters.com/v1/companies/Visa/postings/77": {"jobAd": {"sections": {
            "jobDescription": {"title": "Role", "text": "<p>Analyse</p>"}}}},
    })
    gh = list(greenhouse.crawl(http, "Monzo", "https://boards.greenhouse.io/monzo", []))
    assert gh[0].description == "Hello & SQL"
    lv = list(lever.crawl(http, "Wise", "https://jobs.lever.co/wise", []))
    assert "Requirements" in lv[0].description and "Go" in lv[0].description
    ab = list(ashby.crawl(http, "OpenAI", "https://jobs.ashbyhq.com/openai", []))
    assert ab[0].remote is True
    sr = list(smartrecruiters.crawl(http, "Visa", "https://careers.smartrecruiters.com/Visa", []))
    assert sr[0].location == "London, GB"
    assert "Analyse" in smartrecruiters.enrich(http, sr[0]).description


def test_generic_links_embed_and_jsonld():
    html = """<html><body>
      <a href="/careers/jobs/123-data-analyst">Data Analyst London</a>
      <a href="/careers/benefits">Our benefits</a>
      <a href="/privacy">Privacy</a>
      <a href="https://www.linkedin.com/company/x/jobs/">LinkedIn</a>
      <a href="/careers/jobs/456-backend-engineer">Backend Engineer</a></body></html>"""
    links = generic.extract_links(html, "https://ex.com/careers")
    assert [t for _, t in links] == ["Data Analyst London", "Backend Engineer"]
    emb = '<iframe src="https://job-boards.greenhouse.io/embed/job_board?for=acme"></iframe>'
    assert sources.detect(generic.find_embedded_ats(emb, "https://ex.com")) == "greenhouse"
    detail = """<script type="application/ld+json">{"@context":"https://schema.org","@type":"JobPosting",
      "title":"Data Analyst","description":"<p>Use SQL</p>","datePosted":"2026-11-01",
      "jobLocation":{"@type":"Place","address":{"addressLocality":"London","addressCountry":"GB"}}}</script>"""
    j = Job("generic", "Ex", "1", "x", "https://ex.com/careers/jobs/123")
    generic.enrich(FakeHttp({"ex.com": detail}), j)
    assert j.title == "Data Analyst" and j.location == "London, GB" and "SQL" in j.description


def test_prefilter():
    prefs = {"title_exclude": ["senior", "sr"], "locations": ["London", "UK"],
             "allow_remote": True, "description_exclude": ["security clearance"]}
    mk = lambda t, l, r=None, d="": Job("x", "c", "1", t, "u", location=l, remote=r, description=d)
    assert prefilter_title(mk("Data Analyst", "London, UK"), prefs) == "pass"
    assert prefilter_title(mk("Senior Data Analyst", "London"), prefs).startswith("title excluded")
    assert prefilter_title(mk("Sr. Engineer", "London"), prefs).startswith("title excluded")
    assert prefilter_title(mk("Analyst", "Paris, France"), prefs).startswith("location")
    assert prefilter_title(mk("Analyst", "Remote - EMEA"), prefs) == "pass"
    assert prefilter_title(mk("Analyst", "Berlin", r=True), prefs) == "pass"
    # "UK" must not match inside "Ukraine"
    assert prefilter_title(mk("Analyst", "Kyiv, Ukraine"), prefs).startswith("location")
    assert prefilter_title(mk("Seniority Analyst", "London"), prefs) == "pass"
    assert prefilter_description(mk("A", "L", d="Requires Security Clearance"), prefs) != "pass"


def test_cli_end_to_end(tmp_path, monkeypatch):
    """crawl -> match -> letters -> report with HTTP and Anthropic stubbed."""
    from autoapplier import cli, llm as llm_mod

    cv = tmp_path / "cv.md"
    cv.write_text("Jane Doe. BSc Computer Science, UCL 2025. Data internship at Acme: built SQL "
                  "dashboards in Python and Tableau, cut reporting time 40%. " * 3)
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"""
profile: {{name: Jane Doe, email: jane@example.com, cv_path: cv.md}}
preferences: {{title_exclude: [senior], locations: [London], min_score: 70}}
crawl: {{delay_seconds: 0}}
llm: {{api_key: test}}
companies:
  - {{name: Monzo, url: "https://boards.greenhouse.io/monzo"}}
""")
    payload = {"jobs": [
        {"id": 1, "title": "Data Analyst", "absolute_url": "https://x/1",
         "location": {"name": "London"}, "content": "&lt;p&gt;SQL, Python&lt;/p&gt;"},
        {"id": 2, "title": "Senior Data Analyst", "absolute_url": "https://x/2",
         "location": {"name": "London"}, "content": "x"},
        {"id": 3, "title": "Analyst", "absolute_url": "https://x/3",
         "location": {"name": "New York"}, "content": "x"}]}
    monkeypatch.setattr("autoapplier.http.Http.get_json", lambda self, url, **kw: payload)

    calls = []

    class R:
        status_code = 200
        headers = {}
        def __init__(self, text): self._t = text
        def json(self): return {"content": [{"type": "text", "text": self._t}],
                                "usage": {"input_tokens": 10, "output_tokens": 5}}

    def fake_post(url, headers, json, timeout):
        calls.append(json)
        sysblock = json["system"][0]["text"]
        if "recruiter" in sysblock:
            assert json["system"][1]["cache_control"] == {"type": "ephemeral"}
            return R('```json\n{"score": 82, "recommendation": "apply", "summary": "Good SQL fit",'
                     '"strengths": ["SQL dashboards"], "gaps": [], "seniority": "match", "dealbreakers": []}\n```')
        return R("Dear Hiring Team,\n\nI built SQL dashboards...\n\nBest regards,\nJane Doe")
    monkeypatch.setattr(llm_mod.requests, "post", fake_post)

    cli.main(["-c", str(cfg), "run"])
    db = cli.get_db(cli.load_config(str(cfg)))
    rows = {r["external_id"]: r for r in db.rows(order="external_id")}
    assert rows["1"]["score"] == 82 and rows["1"]["status"] == "shortlisted"
    assert rows["2"]["prefilter"].startswith("title excluded") and rows["2"]["score"] is None
    assert rows["3"]["prefilter"].startswith("location")
    assert len(calls) == 2  # one score, one letter
    letter = Path(rows["1"]["letter_path"]).read_text()
    assert letter.startswith("Jane Doe\njane@example.com") and "Dear Hiring Team" in letter
    html = (tmp_path / "data" / "report.html").read_text()
    assert "Data Analyst" in html and "Good SQL fit" in html

    # second run: nothing new to score, job 3 disappears -> closed
    payload["jobs"] = payload["jobs"][:2]
    cli.main(["-c", str(cfg), "run"])
    assert len(calls) == 2
    assert db.rows("external_id='3'")[0]["active"] == 0

    cli.main(["-c", str(cfg), "mark", "applied", rows["1"]["uid"]])
    assert cli.get_db(cli.load_config(str(cfg))).rows("external_id='1'")[0]["status"] == "applied"
