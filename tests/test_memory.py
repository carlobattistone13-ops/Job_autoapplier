"""Discarded postings are remembered and skipped when they come back, even under a new id."""
import pytest

from autoapplier import cli, memory, tracker
from autoapplier import llm as llm_mod

CONFIG = """
profile: {{name: Jane Doe, email: jane@example.com, cv_path: cv.md}}
preferences: {{locations: [London], title_exclude: [sales], min_score: {min_score}}}
crawl: {{delay_seconds: 0, remember_discarded: {remember}}}
llm: {{api_key: test}}
tracker: {{language: en}}
companies:
  - {{name: Monzo, url: "https://boards.greenhouse.io/monzo"}}
"""
BOARD = {"jobs": []}


def job(i, title):
    return {"id": i, "title": title, "absolute_url": f"https://x/{i}", "location": {"name": "London"},
            "content": "SQL, Python, dashboards"}


class R:
    status_code, headers, text = 200, {}, ""

    def __init__(self, t):
        self.t = t

    def json(self):
        return {"content": [{"type": "text", "text": self.t}], "usage": {}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr("autoapplier.http.Http.get_json", lambda self, url, **kw: BOARD)
    (tmp_path / "cv.md").write_text("Jane Doe, data analyst: SQL, Python, Tableau dashboards. " * 8)
    scores = {"Data Analyst": 85, "BI Analyst": 40, "Sales Executive": 30}
    calls = []

    def post(url, headers, json, timeout):
        user = json["messages"][0]["content"]
        user = user if isinstance(user, str) else str(user)
        if "recruiter" in json["system"][0]["text"]:
            t = next(t for t in scores if t in user)
            calls.append(t)
            return R(f'{{"score": {scores[t]}, "recommendation": "x", "summary": "s", "strengths": [],'
                     f' "gaps": [], "seniority": "match", "dealbreakers": []}}')
        return R("Dear Team,\n\nHi.\n\nBest,\nJane")
    monkeypatch.setattr(llm_mod.requests, "post", post)

    def run(*argv, min_score=70, remember="true"):
        (tmp_path / "config.yaml").write_text(CONFIG.format(min_score=min_score, remember=remember))
        monkeypatch.setattr(cli, "_DB", {})
        cli.main(["-c", str(tmp_path / "config.yaml"), *argv])
        return cli.get_db(cli.load_config(str(tmp_path / "config.yaml")))
    return run, calls, tmp_path


def board(*jobs):
    BOARD["jobs"] = [job(i, t) for i, t in jobs]


def test_filtered_and_low_scores_are_skipped_when_republished(env, capsys):
    run, calls, _ = env
    board((1, "Data Analyst"), (2, "BI Analyst"), (3, "Sales Executive"))
    db = run("run", "--no-letters")
    assert sorted(calls) == ["BI Analyst", "Data Analyst"]           # Sales: filtered, never scored
    assert memory.counts(db) == {"filter": 1, "score": 1}
    capsys.readouterr()

    # the site republishes all three under new ids, with "(m/f/d)" added
    board((11, "Data Analyst (m/f/d)"), (12, "BI Analyst (m/f/d)"), (13, "Sales Executive"))
    calls.clear()
    db = run("run", "--no-letters")
    out = capsys.readouterr().out
    assert "3 new" in out and "(2 of them discarded before)" in out
    assert calls == ["Data Analyst"]   # only the good one is looked at again (not remembered: it was 85)
    pre = {r["title"]: r["prefilter"] for r in db.rows("external_id IN ('12','13')")}
    assert pre["BI Analyst (m/f/d)"].startswith("remembered: scored 40 before")
    assert pre["Sales Executive"].startswith("remembered: filtered out before")


def test_lower_min_score_brings_low_scores_back(env, capsys):
    run, calls, _ = env
    board((1, "BI Analyst"))
    run("run", "--no-letters")
    board((2, "BI Analyst"))
    calls.clear()
    run("run", "--no-letters", min_score=30)    # 40 now passes min_score: worth seeing again
    assert calls == ["BI Analyst"]


def test_not_interested_in_tracker_is_remembered_and_can_be_undone(env, capsys):
    import openpyxl
    run, calls, tmp = env
    board((1, "Data Analyst"))
    db = run("run", "--no-letters")
    path = tmp / "data" / "applications.xlsx"
    wb = openpyxl.load_workbook(path)
    wb.worksheets[0]["A2"] = "Not interested"
    wb.save(path)
    db = run("stats")
    assert memory.counts(db).get("user") == 1
    assert "1 marked by you" in capsys.readouterr().out

    board((2, "Data Analyst"))
    calls.clear()
    db = run("run", "--no-letters")
    assert calls == [] and db.rows("external_id='2'")[0]["prefilter"].startswith("remembered: you marked it")

    run("mark", "new", db.rows("external_id='1'")[0]["uid"])   # changed your mind
    assert memory.counts(cli.get_db(cli.load_config(str(tmp / "config.yaml")))).get("user") is None


def test_changing_the_filters_checks_filtered_jobs_again(env, capsys, monkeypatch):
    run, calls, tmp = env
    board((1, "Sales Executive"))
    run("run", "--no-letters")
    assert calls == []
    cfg_text = CONFIG.replace("title_exclude: [sales]", "title_exclude: [intern]")
    (tmp / "config.yaml").write_text(cfg_text.format(min_score=70, remember="true"))
    monkeypatch.setattr(cli, "_DB", {})
    capsys.readouterr()
    cli.main(["-c", str(tmp / "config.yaml"), "run", "--no-letters"])
    out = capsys.readouterr().out
    assert "Filters changed in config.yaml: checking 1 previously filtered jobs again" in out
    assert calls == ["Sales Executive"]  # no longer excluded: looked at again


def test_forget_and_switch_off(env, capsys):
    run, calls, _ = env
    board((1, "BI Analyst"), (2, "Sales Executive"))
    run("run", "--no-letters")
    db = run("forget", "--scores")
    assert "Forgot 1" in capsys.readouterr().out and memory.counts(db) == {"filter": 1}
    board((3, "BI Analyst"), (4, "Sales Executive"))
    calls.clear()
    db = run("run", "--no-letters", remember="false")
    assert calls == ["BI Analyst"]
    assert not any((r["prefilter"] or "").startswith("remembered") for r in db.rows())
