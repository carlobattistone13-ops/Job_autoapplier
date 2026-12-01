import json
from pathlib import Path

import pytest
import yaml

from autoapplier import sources
from autoapplier.match import prefilter_title
from autoapplier.models import Job
from autoapplier.resolve import probe, slugs
from autoapplier.sources import amazon, personio, phenom, recruitee
from tests.test_pipeline import FakeHttp

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("url,kind", [
    ("https://careers.roche.com/global/en/search-results?keywords=intern", "phenom"),
    ("https://jobs.gsk.com/gb/en/search-results?keywords=internship", "phenom"),
    ("https://www.amazon.jobs/en/search?base_query=intern&country=ITA", "amazon"),
    ("https://acme.jobs.personio.de", "personio"),
    ("https://acme.recruitee.com", "recruitee"),
    ("https://careers.chiesi.com/search/?q=intern", "generic"),
])
def test_detect_new(url, kind):
    assert sources.detect(url) == kind


def test_phenom_widgets_and_html_fallback():
    p = phenom.parse("https://careers.roche.com/global/en/search-results?keywords=intern")
    assert p["prefix"] == "https://careers.roche.com/global/en" and p["keywords"] == "intern"

    def post(url, payload):
        assert url == "https://careers.roche.com/widgets" and payload["keywords"] == "intern"
        start = payload["from"]
        jobs = [{"jobId": f"R{i}", "title": f"Data Science Intern {i}", "city": "Monza",
                 "country": "Italy", "location": "Monza, Lombardy, Italy",
                 "descriptionTeaser": "teaser"} for i in range(start, min(start + 50, 60))]
        return {"refineSearch": {"totalHits": 60, "data": {"jobs": jobs}}}
    http = FakeHttp({"POST": post})
    jobs = list(phenom.crawl(http, "Roche", "https://careers.roche.com/global/en/search-results?keywords=intern", []))
    assert len(jobs) == 60 and jobs[0].url == "https://careers.roche.com/global/en/job/R0"

    # widgets refused -> page through the HTML's phApp.ddo
    ddo = {"eagerLoadRefineSearch": {"totalHits": 1, "data": {"jobs": [
        {"jobId": "X1", "title": "Stage R&D", "location": "Rome, Italy"}]}}}
    page = f'<script>phApp.ddo = {json.dumps(ddo)}; phApp.x = 1;</script>'

    def bad(url, payload):
        raise RuntimeError("404")
    http = FakeHttp({"POST": bad, "search-results": page})
    jobs = list(phenom.crawl(http, "GSK", "https://jobs.gsk.com/gb/en/search-results", ["stage"]))
    assert [j.title for j in jobs] == ["Stage R&D"]

    detail = '<script>phApp.ddo = {"jobDetail":{"data":{"job":{"description":"<p>Use Python {and} PyTorch</p>"}}}};</script>'
    j = phenom.enrich(FakeHttp({"/job/X1": detail}), jobs[0])
    assert "PyTorch" in j.description


def test_amazon():
    def route(url):
        assert "base_query=intern" in url and "country=ITA" in url
        return {"hits": 1, "jobs": [{"id_icims": "123", "title": "Applied Scientist Intern",
                                     "job_path": "/en/jobs/123/x", "normalized_location": "Milan, ITA",
                                     "description": "ML", "basic_qualifications": "Python"}]}
    jobs = list(amazon.crawl(FakeHttp({"search.json": route}), "Amazon",
                             "https://www.amazon.jobs/en/search?base_query=intern&country=ITA", ["x"]))
    assert jobs[0].url == "https://www.amazon.jobs/en/jobs/123/x" and "Python" in jobs[0].description


def test_personio_recruitee():
    xml = """<?xml version="1.0"?><workzag-jobs><position><id>9</id><office>Milan</office>
      <name>AI Intern</name><createdAt>2026-11-01T10:00:00+00:00</createdAt>
      <jobDescriptions><jobDescription><name>Tasks</name><value><![CDATA[<p>NLP</p>]]></value></jobDescription></jobDescriptions>
      </position></workzag-jobs>"""
    j = list(personio.crawl(FakeHttp({"personio.de/xml": xml}), "Acme", "https://acme.jobs.personio.de", []))[0]
    assert j.title == "AI Intern" and "NLP" in j.description and j.posted == "2026-11-01"
    rc = {"offers": [{"id": 5, "title": "Tirocinio Data", "careers_url": "https://acme.recruitee.com/o/x",
                      "city": "Roma", "country": "Italy", "description": "<p>Dati</p>", "status": "published"}]}
    j = list(recruitee.crawl(FakeHttp({"api/offers": rc}), "Acme", "https://acme.recruitee.com", []))[0]
    assert j.location == "Roma, Italy"


def test_slugs_and_probe():
    assert slugs("Johnson & Johnson MedTech")[0] == "johnsonandjohnsonmedtech"
    assert "icometrix" in slugs("icometrix")
    assert "kaiko" in slugs("Kaiko.ai")

    class Probe(FakeHttp):
        def get_json(self, url, **kw):
            if url == "https://boards-api.greenhouse.io/v1/boards/icometrix":
                return {"name": "icometrix"}
            if url == "https://boards-api.greenhouse.io/v1/boards/icometrix/jobs":
                return {"jobs": [1, 2, 3]}
            raise RuntimeError("404")
        def get_text(self, url, **kw):
            raise RuntimeError("404")
    hit = probe(Probe({}), "icometrix")
    assert hit == {"url": "https://boards.greenhouse.io/icometrix", "via": "greenhouse", "jobs": 3,
                   "confidence": "high", "board_name": "icometrix"}


CARLO = ROOT / "profiles" / "carlo" / "config.yaml"
needs_carlo = pytest.mark.skipif(not CARLO.exists(), reason="personal profile not in the repository")


@needs_carlo
def test_carlo_config_filters():
    cfg = yaml.safe_load(CARLO.read_text())
    prefs = cfg["preferences"]
    mk = lambda t, l: Job("x", "c", "1", t, "u", location=l)
    ok = [("Data Science Intern", "Monza, Lombardy, Italy"),
          ("Stage - R&D Signal Processing", "Pomezia, Italy"),
          ("Tirocinio Curriculare AI", "Roma"),
          ("Applied Scientist Intern", "Milan, ITA"),
          ("Werkstudent Machine Learning", "Erlangen, Germany"),
          ("Software for AI in Robotic-Assisted Surgery Intern", "2 Locations"),
          ("Thesis internship - computer vision", "Eindhoven, Netherlands"),
          ("Estágio em Data Science", "Lisboa, Portugal")]
    bad = [("Senior Data Scientist", "Milan, Italy"),
           ("Data Scientist", "Milan, Italy"),
           ("Intern, Product Management", "Boston, MA, United States"),
           ("Marketing Manager Intern Program Lead", "Rome"),
           ("PhD Internship - Imaging", "Munich, Germany")]
    for t, l in ok:
        assert prefilter_title(mk(t, l), prefs) == "pass", (t, l)
    for t, l in bad:
        assert prefilter_title(mk(t, l), prefs) != "pass", (t, l)


def test_companies_file_loads_and_filters(tmp_path):
    from autoapplier import cli
    (tmp_path / "config.yaml").write_text(
        f"companies_file: {ROOT / 'companies' / 'healthcare_pharma_tech_europe.yaml'}\n")
    cfg = cli.load_config(str(tmp_path / "config.yaml"))
    assert len(cfg["companies"]) == 532
    assert sum(1 for c in cfg["companies"] if c.get("url")) == 69

    class A:
        fit = "A"
        company = None
    a = cli.select_companies(cfg, A())
    assert len(a) == 128 and all(c["fit"] == "A" for c in a)


def test_workday_discovers_site_name():
    from autoapplier.sources import workday

    def post(url, payload):
        if "/wday/cxs/bms/BMSCareers/" not in url:
            raise RuntimeError("422")
        return {"total": 1, "jobPostings": [{"title": "Stage Data", "externalPath": "/job/Rome/Stage_R1",
                                              "locationsText": "Rome, Italy", "bulletFields": ["R1"]}]}

    class H(FakeHttp):
        def request(self, method, url, **kw):
            raise RuntimeError("no redirect")
    jobs = list(workday.crawl(H({"POST": post}), "BMS", "https://bms.wd5.myworkdayjobs.com/BMS", [""]))
    assert jobs[0].url == "https://bms.wd5.myworkdayjobs.com/BMSCareers/job/Rome/Stage_R1"


def test_alt_urls_fallback(tmp_path, monkeypatch):
    from autoapplier import cli
    (tmp_path / "companies.yaml").write_text(yaml.safe_dump([
        {"name": "Acme", "url": "https://bad.example/careers", "alt_urls": ["https://boards.greenhouse.io/acme"]}]))
    (tmp_path / "config.yaml").write_text("companies_file: companies.yaml\ncrawl: {delay_seconds: 0}\n")

    def crawl_company(http, c, terms):
        if "bad.example" in c["url"]:
            raise RuntimeError("boom")
        yield Job("greenhouse", c["name"], "1", "AI Intern", "https://x/1", location="Milan")
    monkeypatch.setattr(sources, "crawl_company", crawl_company)
    cli.main(["-c", str(tmp_path / "config.yaml"), "crawl"])
    assert len(cli.get_db(cli.load_config(str(tmp_path / "config.yaml"))).rows()) == 1


def test_workable():
    from autoapplier.sources import workable
    assert sources.detect("https://apply.workable.com/helical/") == "workable"
    assert workable.parse("https://apply.workable.com/api/v1/widget/accounts/x") is None
    http = FakeHttp({"widget/accounts/cellply": {"name": "CellPly", "jobs": [
        {"title": "Data Science Intern", "shortcode": "AB12", "city": "Bologna", "country": "Italy",
         "url": "https://apply.workable.com/j/AB12"}]},
        "/cellply/jobs/view/AB12.md": "# Data Science Intern\n\nPython, imaging"})
    j = list(workable.crawl(http, "CellPly", "https://apply.workable.com/cellply/", []))[0]
    assert j.location == "Bologna, Italy"
    assert "imaging" in workable.enrich(http, j).description


def test_resolve_from_website():
    from autoapplier.resolve import from_website
    home = '<a href="/it/lavora-con-noi">Lavora con noi</a><a href="/privacy">Privacy</a>'
    careers = '<p>Posizioni aperte</p><a href="https://apply.workable.com/cellply/">Vedi offerte</a>'
    hit = from_website(FakeHttp({"lavora-con-noi": careers, "cellply.com": home}), "https://www.cellply.com")
    assert hit["url"] == "https://apply.workable.com/cellply/" and hit["via"] == "workable"
    # no ATS: keep the careers page itself
    hit = from_website(FakeHttp({"lavora-con-noi": "<p>Invia il CV</p>", "acme.it": home}), "https://acme.it")
    assert hit == {"url": "https://acme.it/it/lavora-con-noi", "via": "careers page", "jobs": "?",
                   "confidence": "check"}


def test_llm_endpoints(monkeypatch):
    from autoapplier.llm import API, LLM, endpoint
    for k in ("ANTHROPIC_FOUNDRY_BASE_URL", "ANTHROPIC_BASE_URL", "ANTHROPIC_FOUNDRY_RESOURCE"):
        monkeypatch.delenv(k, raising=False)
    assert endpoint() == API
    assert endpoint(foundry_resource="carlo") == "https://carlo.services.ai.azure.com/anthropic/v1/messages"
    assert endpoint("https://carlo.services.ai.azure.com/anthropic/") == \
        "https://carlo.services.ai.azure.com/anthropic/v1/messages"
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_API_KEY", "az")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    llm = LLM("my-haiku-deployment", foundry_resource="carlo")
    assert llm.key == "az" and "azure.com" in llm.url


def test_huggingface_provider(monkeypatch):
    from autoapplier import cli, llm as llm_mod
    monkeypatch.setenv("HF_TOKEN", "hf_x")
    m = cli.make_llm({"llm": {"provider": "huggingface", "score_model": "Qwen/Qwen3-8B"}}, "score")
    assert m.url == "https://router.huggingface.co/v1/chat/completions" and m.model == "Qwen/Qwen3-8B"
    sent = {}

    class R:
        status_code = 200
        headers = {}
        def json(self):
            return {"choices": [{"message": {"content": '<think>hmm {"x":1}</think>{"score": 77}'}}],
                    "usage": {"prompt_tokens": 9, "completion_tokens": 3}}

    def post(url, headers, json, timeout):
        sent.update(url=url, auth=headers["authorization"], msgs=json["messages"])
        return R()
    monkeypatch.setattr(llm_mod.requests, "post", post)
    out = m.complete([{"type": "text", "text": "SYS"}, llm_mod.cached("CV")], "JOB")
    assert llm_mod.parse_json(out) == {"score": 77}
    assert sent["auth"] == "Bearer hf_x" and sent["msgs"][0] == {"role": "system", "content": "SYS\n\nCV"}
    o = cli.make_llm({"llm": {"provider": "ollama", "score_model": "qwen3:8b"}}, "score")
    assert o.url == "http://localhost:11434/v1/chat/completions"


def test_hf_reasoning_budget(monkeypatch):
    from autoapplier import llm as llm_mod
    monkeypatch.setenv("HF_TOKEN", "hf_x")
    sent = {}

    class R:
        status_code = 200
        headers = {}
        def json(self): return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(llm_mod.requests, "post", lambda url, headers, json, timeout: (sent.update(json), R())[1])
    llm_mod.OpenAICompatLLM("openai/gpt-oss-120b:cheapest").complete([{"text": "s"}], "u", max_tokens=800)
    assert sent["max_tokens"] == 4000 and sent["reasoning_effort"] == "low"
    sent.clear()
    llm_mod.OpenAICompatLLM("Qwen/Qwen3-8B").complete([{"text": "s"}], "u", max_tokens=800)
    assert "reasoning_effort" not in sent and sent["max_tokens"] == 4000


@needs_carlo
def test_letters_use_context_examples_and_latex(tmp_path, monkeypatch):
    from autoapplier import cli
    from autoapplier.letters import LetterWriter
    cfg = cli.load_config(str(CARLO))
    ctx, ex = cli.candidate_context(cfg), cli.example_letters(cfg)
    assert ctx.count("<candidate_context") >= 2
    assert ex.count("<candidate_past_letter") >= 1

    seen = {}

    class FakeLLM:
        def complete(self, system, user, max_tokens=None):
            seen["system"] = "".join(b["text"] for b in system)
            return ("Application for the Internship in Data Science & AI\n\nDear Hiring Team,\n\n"
                    "I am applying with 100% motivation.\n\nKind regards,\nCarlo Battistone")
    w = LetterWriter(FakeLLM(), "CV TEXT", cfg["profile"], cfg["letters"], tmp_path, context=ctx, examples=ex)
    path = w.write(Job("greenhouse", "Roche", "R1", "Data Science Intern", "u", location="Basel, Switzerland"), {})
    assert cfg["letters"]["language"] in seen["system"] and "past letters" in seen["system"]
    assert ctx.strip()[:200] in seen["system"] and ex.strip()[:200] in seen["system"]
    tex = path.with_suffix(".tex").read_text()
    assert r"\textbf{Application for the Internship in Data Science \& AI}" in tex
    assert r"100\% motivation" in tex and r"Kind regards,\\[4pt]" in tex and "Basel, Switzerland" in tex
