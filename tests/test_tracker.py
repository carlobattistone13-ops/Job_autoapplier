import sqlite3
from datetime import date
from pathlib import Path

import openpyxl
import pytest

from autoapplier import tracker
from autoapplier.db import DB
from autoapplier.models import Job


def make(tmp_path, fmt="xlsx"):
    cfg = {"data_dir": str(tmp_path), "tracker": {"format": fmt, "language": "it"}}
    db = DB(tmp_path / "jobs.db")
    for i, (co, t, sc) in enumerate([("GE", "Clinical Intern", 88), ("Amgen", "Data Intern", 74),
                                     ("Bayer", "Sales Intern", None)]):
        j = Job(source="greenhouse", company=co, external_id=str(i), title=t, url=f"https://x/{i}")
        db.upsert(j)
        db.set(j.uid, score=sc, prefilter="pass" if sc else "fail")
    db.commit()
    return cfg, db


def test_export_edit_sync_roundtrip(tmp_path):
    cfg, db = make(tmp_path)
    p = tracker.export(db, cfg)
    wb = openpyxl.load_workbook(p)
    ws = wb["Candidature"]
    head = [c.value for c in ws[1]]
    assert head[:4] == ["Stato", "Vista", "Data candidatura", "Note"]
    assert ws.max_row == 3  # unscored, failed job left out
    assert ws["I2"].hyperlink.target.startswith("https://x/")
    rows = {ws.cell(r, 6).value: r for r in range(2, ws.max_row + 1)}
    ws.cell(rows["GE"], 1, "Candidato")
    ws.cell(rows["GE"], 4, "referral by Marta")
    ws.cell(rows["GE"], 2, "Sì")
    ws.cell(rows["Amgen"], 1, "Non interessa")
    ws.append(["Colloquio", "", date(2026, 11, 2), "", None, "Medtronic", "R&D Intern", "Milan"])
    wb.save(p)

    db2 = DB(tmp_path / "jobs.db")
    st = tracker.sync_in(db2, cfg)
    assert st == {"updated": 3, "added": 1, "unknown_status": []}  # GE: status + seen
    ge = db2.rows("company='GE'")[0]
    assert ge["status"] == "applied" and ge["applied_on"] == date.today().isoformat()
    assert ge["notes"] == "referral by Marta" and ge["seen_at"]
    assert db2.rows("company='Amgen'")[0]["seen_at"] is None
    assert db2.rows("company='Amgen'")[0]["status"] == "skipped"
    m = db2.rows("source='manual'")[0]
    assert (m["status"], m["applied_on"], m["title"]) == ("interview", "2026-11-02", "R&D Intern")

    # rewriting keeps everything, and a second sync changes nothing
    tracker.export(db2, cfg)
    assert tracker.sync_in(db2, cfg) == {"updated": 0, "added": 0, "unknown_status": []}
    ws = openpyxl.load_workbook(tracker.path_for(cfg))["Candidature"]
    assert ws["A2"].value == "Colloquio"  # active applications first
    assert ws.max_row == 4


def test_old_database_is_migrated(tmp_path):
    c = sqlite3.connect(tmp_path / "jobs.db")
    c.execute("CREATE TABLE jobs (uid TEXT PRIMARY KEY, source TEXT, company TEXT, external_id TEXT, "
              "title TEXT, url TEXT, location TEXT, description TEXT, posted TEXT, remote INTEGER, "
              "extra TEXT, first_seen TEXT, last_seen TEXT, active INTEGER DEFAULT 1, prefilter TEXT, "
              "score INTEGER, analysis TEXT, letter_path TEXT, status TEXT DEFAULT 'new')")
    c.commit(); c.close()
    db = DB(tmp_path / "jobs.db")
    cols = {r[1] for r in db.c.execute("PRAGMA table_info(jobs)")}
    assert {"applied_on", "notes", "status_changed"} <= cols


def test_csv_and_unknown_status(tmp_path, capsys):
    cfg, db = make(tmp_path, "csv")
    p = tracker.export(db, cfg)
    assert p.suffix == ".csv"
    text = p.read_text(encoding="utf-8-sig").splitlines()
    assert text[0].startswith("Stato;Vista;Data candidatura;Note")
    text[1] = "Candidato;;15/11/2026;;" + text[1].split(";", 4)[4]
    text[2] = "boh;" + text[2].split(";", 1)[1]
    p.write_text("\n".join(text), encoding="utf-8-sig")
    st = tracker.sync_in(db, cfg)
    assert st["updated"] == 1 and st["unknown_status"] == ["boh"]
    assert db.rows("status='applied'")[0]["applied_on"] == "2026-11-15"
    assert "unknown status" in capsys.readouterr().out


def test_locked_file_keeps_data(tmp_path, monkeypatch, capsys):
    cfg, db = make(tmp_path)
    tracker.export(db, cfg)
    import os
    def locked(*a, **k):
        raise PermissionError("in use")
    monkeypatch.setattr(os, "replace", locked)
    assert tracker.export(db, cfg) is None
    assert "open in Excel" in capsys.readouterr().out
    assert not list(Path(tmp_path).glob("*.tmp.*"))


def test_letters_skip_done_statuses():
    src = Path(__file__).parents[1].joinpath("autoapplier/cli.py").read_text()
    assert "'interview','offer'" in src



def test_seen_flag_orders_and_cli(tmp_path, monkeypatch, capsys):
    from autoapplier import cli
    cfg, db = make(tmp_path)
    monkeypatch.setattr(cli, "_DB", {str(tmp_path / "jobs.db"): db})
    cfg.update(preferences={"min_score": 70}, llm={})
    cli.cmd_list(cfg, type("A", (), {"min_score": None, "new": True})())
    out = capsys.readouterr().out
    assert "* " in out and "GE" in out and "Amgen" in out
    cli.cmd_seen(cfg, type("A", (), {"uid": [], "min_score": 80})())  # only GE is 80+
    assert "Marked 1 job(s) as seen" in capsys.readouterr().out
    assert db.rows("company='GE'")[0]["seen_at"] and not db.rows("company='Amgen'")[0]["seen_at"]
    ws = openpyxl.load_workbook(tracker.path_for(cfg)).worksheets[0]
    order = [ws.cell(r, 6).value for r in range(2, ws.max_row + 1)]
    assert order == ["Amgen", "GE"]  # not seen first, even with a lower score
    assert ws.cell(3, 2).value == "Sì"
    from autoapplier import report
    html = report.build(db, tmp_path / "r.html").read_text()
    assert html.count('class="new"') == 1 and "1 not seen yet" in html
