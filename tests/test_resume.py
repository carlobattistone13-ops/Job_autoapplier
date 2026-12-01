"""Credit running out mid-run: progress is kept, `resume` continues, `llm.fallback` takes over."""
import json as _json

import pytest

from autoapplier import cli
from autoapplier import llm as llm_mod

CONFIG = """
profile: {{name: Jane Doe, email: jane@example.com, cv_path: cv.md}}
preferences: {{locations: [London], min_score: 70}}
crawl: {{delay_seconds: 0}}
llm: {llm}
companies:
  - {{name: Monzo, url: "https://boards.greenhouse.io/monzo"}}
"""
JOBS = {"jobs": [{"id": i, "title": f"Data Analyst {i}", "absolute_url": f"https://x/{i}",
                  "location": {"name": "London"}, "content": "SQL, Python"} for i in range(1, 6)]}
SCORE = ('{"score": 80, "recommendation": "apply", "summary": "ok", "strengths": [], "gaps": [],'
         ' "seniority": "match", "dealbreakers": []}')


class R:
    headers = {}

    def __init__(self, status, text="", body=None):
        self.status_code, self.text, self._b = status, text, body

    def json(self):
        return self._b


def anthropic_ok(text):
    return R(200, body={"content": [{"type": "text", "text": text}], "usage": {}})


def hf_ok(text):
    return R(200, body={"choices": [{"message": {"content": text}}], "usage": {}})


NO_CREDIT_ANTHROPIC = R(400, '{"type":"error","error":{"type":"invalid_request_error","message":'
                             '"Your credit balance is too low to access the Anthropic API."}}')
NO_CREDIT_HF = R(402, '{"error":"You have exceeded your monthly included credits for Inference Providers."}')


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_DB", {})
    monkeypatch.setattr("autoapplier.http.Http.get_json", lambda self, url, **kw: JOBS)
    (tmp_path / "cv.md").write_text("Jane Doe. BSc Statistics, UCL 2025. Data internship: SQL dashboards, Python, pandas, Tableau. " * 3)

    def make(llm="{api_key: test}"):
        p = tmp_path / "config.yaml"
        p.write_text(CONFIG.format(llm=llm))
        return str(p)
    return make


def test_out_of_credit_is_detected_for_each_provider():
    assert llm_mod.out_of_credit(402, "")
    assert llm_mod.out_of_credit(400, NO_CREDIT_ANTHROPIC.text)
    assert llm_mod.out_of_credit(429, '{"error":{"code":"insufficient_quota"}}')
    assert not llm_mod.out_of_credit(429, "rate limit, slow down")
    assert not llm_mod.out_of_credit(400, "max_tokens too large")


def test_credit_runs_out_then_resume_continues(setup, monkeypatch, capsys):
    cfg = setup()
    answers = [anthropic_ok(SCORE), anthropic_ok(SCORE), NO_CREDIT_ANTHROPIC]
    calls = []

    def post(url, headers, json, timeout):
        calls.append(json)
        return answers.pop(0) if answers else NO_CREDIT_ANTHROPIC
    monkeypatch.setattr(llm_mod.requests, "post", post)
    cli.main(["-c", cfg, "run"])
    out = capsys.readouterr().out
    assert "Out of credit: 2 scored this run, 3 still waiting" in out
    assert "python -m autoapplier resume" in out and "Letters skipped" in out
    assert len(calls) == 3  # stopped at the first refusal: no letters attempted, no further jobs
    db = cli.get_db(cli.load_config(cfg))
    assert sum(r["score"] is not None for r in db.rows()) == 2   # kept

    # credit is back: resume scores the other 3 and writes letters, without crawling
    monkeypatch.setattr(cli, "_DB", {})
    monkeypatch.setattr("autoapplier.http.Http.get_json",
                        lambda self, url, **kw: pytest.fail("resume must not crawl"))

    def post2(url, headers, json, timeout):
        system = json["system"][0]["text"]
        return anthropic_ok(SCORE if "recruiter" in system else "Dear Team,\n\nHello.\n\nBest,\nJane Doe")
    monkeypatch.setattr(llm_mod.requests, "post", post2)
    cli.main(["-c", cfg, "resume"])
    out = capsys.readouterr().out
    assert "Resuming: 3 jobs wait for a score." in out and "Scored 3 jobs" in out
    db = cli.get_db(cli.load_config(cfg))
    assert all(r["score"] == 80 for r in db.rows()) and all(r["letter_path"] for r in db.rows())


def test_fallback_takes_over_when_credit_runs_out(setup, monkeypatch, capsys):
    monkeypatch.setenv("HF_TOKEN", "hf_test")
    cfg = setup('{provider: huggingface, score_model: "openai/gpt-oss-120b", api_key: hf_x, '
                'fallback: {provider: anthropic, api_key: test, score_model: claude-haiku-5-5}}')
    seen = []

    def post(url, headers, json, timeout):
        seen.append(url)
        if "huggingface" in url:
            return NO_CREDIT_HF if len([u for u in seen if "huggingface" in u]) > 1 else hf_ok(SCORE)
        return anthropic_ok(SCORE)
    monkeypatch.setattr(llm_mod.requests, "post", post)
    cli.main(["-c", cfg, "run", "--no-letters"])
    out = capsys.readouterr().out
    assert "out of credit. Continuing with the fallback, anthropic / claude-haiku-5-5" in out
    db = cli.get_db(cli.load_config(cfg))
    assert all(r["score"] == 80 for r in db.rows())          # nothing lost at the switch
    assert sum("anthropic" in u for u in seen) == 4 and "Out of credit" not in out


def test_no_key_keeps_crawl_and_filters_and_says_how_to_resume(setup, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cfg = setup("{provider: anthropic}")
    monkeypatch.setattr(llm_mod.requests, "post", lambda *a, **k: pytest.fail("no model call without a key"))
    cli.main(["-c", cfg, "run"])
    out = capsys.readouterr().out
    assert "ANTHROPIC_API_KEY is not set" in out and "5 jobs wait to be scored" in out
    cli.main(["-c", cfg, "stats"])
    assert "Waiting to score: 5" in capsys.readouterr().out
