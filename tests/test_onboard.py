"""`init` on the sample CVs: profile guessed from the CV, then a full run in the profile layout."""
import json
from pathlib import Path

import openpyxl
import pytest
import yaml

from autoapplier import cli, onboard, sources
from autoapplier.match import prefilter_title
from autoapplier.models import Job

CVS = Path(__file__).resolve().parents[1] / "examples" / "cvs"
EXPECT = {
    "Anna_Kowalczyk_CV.pdf": ("Anna Kowalczyk", "experienced", "Germany", "Berlin, Germany", "Go"),
    "CV_Giulia_Ferraro.docx": ("Giulia Ferraro", "graduate", "Italy", "Torino, Italy", "SEO"),
    "Diego_Martin_Ruiz_CV.md": ("Diego Martín Ruiz", "internship", "Spain", "Madrid, Spain", "valuation"),
    "Marta_Silva_CV.pdf": ("Marta Silva", "experienced", "Portugal", "Porto, Portugal", "GMP"),
}
POOL = {  # title, location -> which sample profiles should keep it
    ("Senior Backend Engineer (Go)", "Berlin, Germany"): {"anna"},
    ("Backend Engineer", "Remote - Germany"): {"anna"},
    ("Backend Engineer", "Austin, TX, United States"): set(),
    ("Junior Digital Marketing Specialist", "Torino, Italy"): {"giulia"},
    ("Tirocinio AI Engineer", "Roma, Italy"): set(),
    ("Summer Analyst - Investment Banking", "Madrid, Spain"): {"diego"},
    ("Financial Analyst", "Madrid, Spain"): set(),           # not an internship
    ("Regulatory Affairs Specialist", "Porto, Portugal"): {"marta"},
    ("Regulatory Affairs Intern", "Porto, Portugal"): set(),  # internship, she is experienced
}


@pytest.fixture
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_DB", {})
    for k in ("ANTHROPIC_API_KEY", "HF_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


@pytest.mark.parametrize("cv", sorted(EXPECT))
def test_rules_read_each_sample_cv(in_tmp, cv):
    name, level, country, location, skill = EXPECT[cv]
    folder, info = onboard.create_profile(str(CVS / cv), root="profiles")
    assert (info["name"], info["level"], info["countries"], info["location"]) == (name, level, [country], location)
    assert skill in info["priority_keywords"] and info["email"].endswith(("example.com", ".es", ".it", ".pt"))
    cfg = cli.load_config(str(folder / "config.yaml"))  # the written YAML loads and the presets apply
    assert cfg["preferences"]["level"] == level and cfg["preferences"]["title_exclude"]
    assert (folder / cv).exists() and (folder / "companies.yaml").exists()


def test_each_profile_keeps_only_its_jobs(in_tmp):
    for cv in EXPECT:
        onboard.create_profile(str(CVS / cv), root="profiles")
    for folder in Path("profiles").iterdir():
        who = folder.name.split("-")[0]
        prefs = cli.load_config(str(folder / "config.yaml"))["preferences"]
        for (title, loc), keepers in POOL.items():
            verdict = prefilter_title(Job("x", "c", "1", title, "u", location=loc), prefs)
            assert (verdict == "pass") == (who in keepers), (who, title, loc, verdict)


def test_model_answer_is_merged_and_rules_keep_the_exact_email(in_tmp):
    class FakeLLM:
        def complete(self, system, user, max_tokens=None):
            assert "ANNA KOWALCZYK" in user
            return json.dumps({"name": "Anna Kowalczyk", "email": "wrong@x.com", "level": "senior",
                               "countries": ["Germany", "Europe"], "target_roles": ["Senior backend engineer"],
                               "field_exclude": ["sales"], "letter_language": "English",
                               "years_experience": "7"})
    folder, info = onboard.create_profile(str(CVS / "Anna_Kowalczyk_CV.pdf"), root="profiles", llm=FakeLLM())
    assert info["email"] == "anna.kowalczyk.dev@example.com" and info["level"] == "experienced"
    assert info["years_experience"] == 7 and info["_model"]
    cfg = cli.load_config(str(folder / "config.yaml"))
    assert cfg["preferences"]["countries"] == ["Germany", "Europe"]
    assert "Paris" in cfg["preferences"]["locations"]  # Europe expanded
    assert cfg["preferences"]["target_roles"] == ["Senior backend engineer"]
    assert cfg["letters"]["language"].startswith("Write in English")


def test_model_failure_falls_back_to_rules(in_tmp):
    class Broken:
        def complete(self, *a, **k):
            raise RuntimeError("402 no credit")
    _, info = onboard.create_profile(str(CVS / "Marta_Silva_CV.pdf"), root="profiles", llm=Broken())
    assert info["name"] == "Marta Silva" and not info["_model"]


def test_existing_profile_is_not_overwritten(in_tmp):
    onboard.create_profile(str(CVS / "Marta_Silva_CV.pdf"), root="profiles")
    with pytest.raises(FileExistsError):
        onboard.create_profile(str(CVS / "Marta_Silva_CV.pdf"), root="profiles")


def test_cli_init_import_and_full_run_with_profiles(in_tmp, monkeypatch, capsys):
    from autoapplier import llm as llm_mod
    (in_tmp / "list.csv").write_text("name;url\nZalando;https://jobs.example/zalando\nN26;\n", encoding="utf-8")
    cli.main(["init", "--cv", str(CVS / "Anna_Kowalczyk_CV.pdf"), "--companies", "list.csv"])
    out = capsys.readouterr().out
    assert "profiles/anna-kowalczyk" in out and "2 companies ready" in out
    cli.main(["init", "--cv", str(CVS / "Marta_Silva_CV.pdf")])
    with pytest.raises(SystemExit) as e:  # two profiles: must choose
        cli.main(["stats"])
    assert "-p" in str(e.value)

    jobs = [Job("greenhouse", "Zalando", "1", "Backend Engineer (Go, Kafka)", "https://x/1",
                location="Berlin, Germany", description="Go, Kafka, Kubernetes. Berlin, Germany."),
            Job("greenhouse", "Zalando", "2", "Marketing Intern", "https://x/2", location="Berlin, Germany"),
            Job("greenhouse", "Zalando", "3", "Sales Manager", "https://x/3", location="Berlin, Germany")]
    monkeypatch.setattr(sources, "crawl_company", lambda http, c, terms: iter(jobs))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")

    class R:
        status_code, headers = 200, {}
        def __init__(self, text): self.t = text
        def json(self): return {"content": [{"type": "text", "text": self.t}],
                                "usage": {"input_tokens": 1, "output_tokens": 1}}
    seen = []

    def post(url, headers, json, timeout):
        system = "".join(b["text"] for b in json["system"])
        seen.append(system)
        if "recruiter" in system:
            return R('{"score": 86, "recommendation": "apply", "summary": "Go and Kafka match",'
                     ' "strengths": [], "gaps": [], "seniority": "match", "dealbreakers": []}')
        return R("Application for Backend Engineer\n\nDear Hiring Team,\n\nI built Go services.\n\n"
                 "Kind regards,\nAnna Kowalczyk")
    monkeypatch.setattr(llm_mod.requests, "post", post)
    cli.main(["-p", "anna-kowalczyk", "run"])
    out = capsys.readouterr().out
    assert "86  Zalando — Backend Engineer" in out
    assert "anna.kowalczyk.dev" in seen[0] and "Marta" not in seen[0]   # her CV, not anyone else's
    assert "<!-- template" not in seen[0]                                     # untouched about_me.md ignored
    data = Path("profiles/anna-kowalczyk/data")
    assert len(list((data / "letters").glob("*.md"))) == 1 and (data / "report.html").exists()
    ws = openpyxl.load_workbook(data / "applications.xlsx")["Applications"]
    assert [c.value for c in ws[1]][:4] == ["Status", "Seen", "Applied on", "Notes"]
    assert ws.max_row == 2 and ws["A2"].value == "To apply"   # only the backend job passed the filters
    assert not Path("profiles/marta-silva/data/jobs.db").exists()  # profiles don't share data
