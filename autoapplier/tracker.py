"""Application tracker: a spreadsheet the user fills in between runs.

Every command first reads the tracker (sync_in) so the user's edits (status, application
date, notes, rows added by hand) reach the database, and commands that change jobs write
it again afterwards (export). The database stays the source of truth; the file is the
user's view of it, so nothing is lost if the file is deleted, closed or locked.
"""
from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
from datetime import date, datetime
from pathlib import Path

from .db import DB, now
from .models import Job

log = logging.getLogger(__name__)

KEYS = ["status", "seen", "applied_on", "notes", "score", "company", "title", "location", "link",
        "letter", "found", "online", "assessment", "id"]
STATUS_ORDER = ["new", "shortlisted", "applied", "interview", "offer", "rejected", "skipped"]
TEXT = {
    "en": {
        "file": "applications",
        "sheet": "Applications", "help_sheet": "How to use",
        "columns": ["Status", "Seen", "Applied on", "Notes", "Score", "Company", "Role", "Location", "Link",
                    "Letter", "Found on", "Still online", "Assessment", "ID"],
        "statuses": ["New", "To apply", "Applied", "Interview", "Offer", "Rejected", "Not interested"],
        "yes": "Yes", "no": "No", "open": "Open posting",
        "bad_title": "Invalid status", "bad_msg": "Pick a status from the list.",
        "help": [
            "How to use this file",
            "",
            "1. Fill in only the yellow columns: Status, Seen, Applied on and Notes.",
            "   Seen = Yes: you have already looked at this job. Jobs not seen yet come first and are marked NEW in the report.",
            "2. When you send an application, set Status = Applied (an empty date becomes today).",
            "3. Statuses: {statuses}.",
            "4. For a job you don't want, use 'Not interested': it gets no letter and moves to the bottom.",
            "5. Applications made outside the program: add a row at the bottom with Status, Company and Role (empty ID).",
            "6. Save and close this file before running the program: it reads it first and rewrites it at the end.",
            "7. Sort and filter freely: rows are matched by the ID column (don't edit it).",
            "8. Deleted rows come back on the next run: to hide one, use 'Not interested'.",
        ],
    },
    "it": {
        "file": "candidature",
        "sheet": "Candidature", "help_sheet": "Leggimi",
        "columns": ["Stato", "Vista", "Data candidatura", "Note", "Punteggio", "Azienda", "Ruolo", "Luogo", "Link",
                    "Lettera", "Trovata il", "Ancora online", "Valutazione", "ID"],
        "statuses": ["Nuova", "Da candidarsi", "Candidato", "Colloquio", "Offerta ricevuta", "Rifiutato",
                     "Non interessa"],
        "yes": "Sì", "no": "No", "open": "Apri annuncio",
        "bad_title": "Stato non valido", "bad_msg": "Scegli uno stato dall'elenco.",
        "help": [
            "Come usare questo file",
            "",
            "1. Compila solo le colonne gialle: Stato, Vista, Data candidatura e Note.",
            "   Vista = Sì: l'offerta l'hai già guardata. Quelle non ancora viste vanno in cima e nel report hanno l'etichetta NUOVA.",
            "2. Quando invii una candidatura, metti Stato = Candidato (la data, se vuota, diventa quella di oggi).",
            "3. Gli stati: {statuses}.",
            "4. Per un'offerta che non ti interessa usa 'Non interessa': non riceverà lettere e finirà in fondo.",
            "5. Candidature fatte fuori dal programma: aggiungi una riga in fondo con Stato, Azienda e Ruolo (ID vuoto).",
            "6. Salva e chiudi il file prima di lanciare il programma: lo rilegge all'inizio e lo riscrive alla fine.",
            "7. Puoi ordinare e filtrare liberamente: il programma ritrova le righe tramite la colonna ID (non modificarla).",
            "8. Righe cancellate qui tornano al giro dopo: per nasconderle usa 'Non interessa'.",
        ],
    },
}
# reading accepts both languages, whatever the file was written in
HEADER = {h.lower(): k for t in TEXT.values() for h, k in zip(t["columns"], KEYS)}
STATUS = {l.lower(): s for t in TEXT.values() for l, s in zip(t["statuses"], STATUS_ORDER)}
STATUS.update({s: s for s in STATUS_ORDER})                     # internal names also accepted
STATUS.update({"candidata": "applied", "candidatura inviata": "applied", "sent": "applied",
               "scartata": "skipped", "skip": "skipped", "no": "skipped", "": "new"})
SEEN_WORDS = {"yes", "y", "sì", "si", "x", "✓", "✔", "true", "1", "seen", "vista", "visto", "ok"}
DONE = ("applied", "interview", "offer", "rejected", "skipped")   # no letters / not "to do"
_SEEN: dict[str, float] = {}  # file -> mtime when this process last read or wrote it
SORT = {"interview": 0, "offer": 1, "shortlisted": 2, "new": 3, "applied": 4, "rejected": 5, "skipped": 6}


def lang(cfg: dict) -> str:
    l = str((cfg.get("tracker") or {}).get("language") or "en").lower()[:2]
    return l if l in TEXT else "en"


def label(status: str, cfg: dict | None = None) -> str:
    t = TEXT[lang(cfg or {})]
    return dict(zip(STATUS_ORDER, t["statuses"])).get(status, status)


def path_for(cfg: dict) -> Path:
    t = cfg.get("tracker") or {}
    fmt = (t.get("format") or "xlsx").lower()
    name = t.get("file") or f"{TEXT[lang(cfg)]['file']}.{fmt}"
    p = Path(name).with_suffix("." + fmt)
    return p if p.is_absolute() else Path(cfg["data_dir"]) / p


def enabled(cfg: dict) -> bool:
    return (cfg.get("tracker") or {}).get("enabled", True)


# ------------------------------------------------------------------ reading
def _parse_date(v) -> str | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _read_rows(path: Path) -> list[dict]:
    if path.suffix.lower() == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True, read_only=False)
        names = [t["sheet"] for t in TEXT.values()]
        ws = next((wb[n] for n in names if n in wb.sheetnames), wb.worksheets[0])
        header = [HEADER.get(str(c.value or "").strip().lower(), "") for c in ws[1]]
        out = []
        for row in ws.iter_rows(min_row=2):
            rec = {}
            for h, cell in zip(header, row):
                if not h:
                    continue
                v = cell.value
                if h == "link" and cell.hyperlink is not None and cell.hyperlink.target:
                    v = cell.hyperlink.target
                rec[h] = v
            if any(v not in (None, "") for v in rec.values()):
                out.append(rec)
        return out
    text = path.read_text(encoding="utf-8-sig")
    try:
        dialect = csv.Sniffer().sniff(text.splitlines()[0], delimiters=";,\t")
    except Exception:
        dialect = csv.excel
        dialect.delimiter = ";"
    rows = csv.reader(text.splitlines(), dialect=dialect)
    header = [HEADER.get((h or "").strip().lower(), "") for h in next(rows, [])]
    return [{h: v for h, v in zip(header, r) if h} for r in rows if any((v or "").strip() for v in r)]


def sync_in(db: DB, cfg: dict, quiet: bool = False) -> dict:
    """Bring the user's edits from the tracker file into the database."""
    path = path_for(cfg)
    stats = {"updated": 0, "added": 0, "unknown_status": []}
    if not enabled(cfg) or not path.exists():
        return stats
    try:
        mtime = path.stat().st_mtime
        rows = _read_rows(path)
        _SEEN[str(path)] = mtime
    except PermissionError:
        print(f"  Tracker {path.name} is locked; close it in Excel to save its changes.")
        return stats
    except Exception as e:
        print(f"  Could not read {path.name} ({e}); your edits there were not loaded.")
        return stats
    today = date.today().isoformat()
    for r in rows:
        text = str(r.get("status") or "").strip()
        status = STATUS.get(text.lower())
        if status is None:
            stats["unknown_status"].append(text)
            continue
        applied_on = _parse_date(r.get("applied_on"))
        notes = str(r.get("notes") or "").strip() or None
        uid = str(r.get("id") or "").strip()
        seen = str(r.get("seen") or "").strip().lower() in SEEN_WORDS
        if uid:
            cur = db.c.execute("SELECT status, applied_on, notes, seen_at FROM jobs WHERE uid=?",
                               (uid,)).fetchone()
            if cur is None:
                continue  # job from another database: ignore
            if status == "applied" and not applied_on and not cur["applied_on"]:
                applied_on = today  # marked as applied without a date: today
            if status in DONE and not applied_on:
                applied_on = cur["applied_on"]  # keep the date already recorded
            if (cur["status"], cur["applied_on"], cur["notes"]) != (status, applied_on, notes):
                extra = {"status_changed": now()} if cur["status"] != status else {}
                db.set(uid, status=status, applied_on=applied_on, notes=notes, **extra)
                if cur["status"] != status:
                    from . import memory
                    memory.setup(db)
                    memory.on_status(db, uid, status)
                stats["updated"] += 1
            if seen != bool(cur["seen_at"]):
                db.set(uid, seen_at=now() if seen else None)
                stats["updated"] += 1
            continue
        # a row added by hand: an application made outside the tool
        company = str(r.get("company") or "").strip()
        title = str(r.get("title") or "").strip()
        if not (company and title):
            continue
        key = hashlib.sha1(f"{company.lower()}|{title.lower()}".encode()).hexdigest()[:12]
        job = Job(source="manual", company=company, external_id=key, title=title,
                  url=str(r.get("link") or "").strip(), location=str(r.get("location") or "").strip())
        if db.upsert(job):
            stats["added"] += 1
        if status == "applied" and not applied_on:
            applied_on = today
        db.set(job.uid, status=status, applied_on=applied_on, notes=notes, status_changed=now(),
               seen_at=now())
    db.commit()
    if not quiet and (stats["updated"] or stats["added"]):
        print(f"  Tracker: {stats['updated']} changes and {stats['added']} hand-added rows loaded from {path.name}")
    if stats["unknown_status"]:
        bad = sorted(set(stats["unknown_status"]))
        print(f"  Tracker: unknown status {bad} ignored. Use: " + ", ".join(TEXT[lang(cfg)]["statuses"]))
    return stats


# ------------------------------------------------------------------ writing
def _rows(db: DB) -> list:
    rows = db.rows("status <> 'new' OR score IS NOT NULL OR prefilter = 'pass' OR source = 'manual'",
                   order="score DESC")
    return sorted(rows, key=lambda r: (SORT.get(r["status"], 9), bool(r["seen_at"]), -(r["score"] or -1),
                                       r["company"] or "", r["title"] or ""))


def _record(r, data_dir: Path, t: dict) -> list:
    a = json.loads(r["analysis"] or "{}")
    letter = ""
    if r["letter_path"]:
        try:
            letter = os.path.relpath(r["letter_path"], data_dir)
        except ValueError:
            letter = r["letter_path"]
    applied = r["applied_on"]
    return [
        dict(zip(STATUS_ORDER, t["statuses"])).get(r["status"], r["status"]),
        t["yes"] if r["seen_at"] else "",
        datetime.fromisoformat(applied).date() if applied else None,
        r["notes"] or "",
        r["score"],
        r["company"],
        r["title"],
        (r["location"] or "").split(";")[0],
        r["url"] or "",
        letter,
        (r["first_seen"] or "")[:10],
        t["yes"] if r["active"] else t["no"],
        a.get("summary", ""),
        r["uid"],
    ]


def export(db: DB, cfg: dict) -> Path | None:
    if not enabled(cfg):
        return None
    path = path_for(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    # if the user saved the file while this command ran, take those edits first
    if path.exists() and _SEEN.get(str(path)) != path.stat().st_mtime:
        sync_in(db, cfg, quiet=True)
    data_dir = Path(cfg["data_dir"])
    t = TEXT[lang(cfg)]
    records = [_record(r, data_dir, t) for r in _rows(db)]
    tmp = path.with_name(path.stem + ".tmp" + path.suffix)
    if path.suffix.lower() == ".xlsx":
        _write_xlsx(tmp, records, t)
    else:
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(t["columns"])
            for rec in records:
                rec = list(rec)
                rec[2] = rec[2].strftime("%d/%m/%Y") if rec[2] else ""
                w.writerow(["" if v is None else v for v in rec])
    try:
        os.replace(tmp, path)
        _SEEN[str(path)] = path.stat().st_mtime
    except PermissionError:
        tmp.unlink(missing_ok=True)
        print(f"  {path.name} is open in Excel, so it was not updated. Close it and run "
              "`python -m autoapplier tracker` (nothing is lost: everything is in the database).")
        return None
    return path


def _write_xlsx(path: Path, records: list, t: dict):
    import openpyxl
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = t["sheet"]
    ws.append(t["columns"])
    for rec in records:
        ws.append(rec)
    n = len(records) + 1
    last = max(n + 300, 500)  # room for rows added by hand

    head = PatternFill("solid", fgColor="DCE7F7")
    fill_me = PatternFill("solid", fgColor="FFF8DC")  # the columns the user fills in
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = head
    for col in ("A", "B", "C", "D"):
        ws[f"{col}1"].fill = PatternFill("solid", fgColor="FBE7A1")
    widths = {"A": 18, "B": 8, "C": 16, "D": 34, "E": 10, "F": 24, "G": 46, "H": 24, "I": 15, "J": 30,
              "K": 12, "L": 13, "M": 60, "N": 14}
    for k, v in widths.items():
        ws.column_dimensions[k].width = v
    for row in ws.iter_rows(min_row=2, max_row=n):
        for c in row:
            c.alignment = Alignment(vertical="top", wrap_text=c.column_letter in ("D", "G", "M"))
        for c in row[:4]:
            c.fill = fill_me
        row[1].alignment = Alignment(vertical="top", horizontal="center")
        row[2].number_format = "DD/MM/YYYY"
        link = row[8]
        if link.value:
            link.hyperlink = link.value
            link.value = t["open"]
            link.style = "Hyperlink"
        letter = row[9]
        if letter.value:
            letter.hyperlink = letter.value.replace("\\", "/")
            letter.style = "Hyperlink"

    st = t["statuses"]
    dv = DataValidation(type="list", formula1='"' + ",".join(st) + '"',
                        allow_blank=True, showErrorMessage=True,
                        errorTitle=t["bad_title"], error=t["bad_msg"])
    ws.add_data_validation(dv)
    dv.add(f"A2:A{last}")
    seen_dv = DataValidation(type="list", formula1=f'"{t["yes"]}"', allow_blank=True)
    ws.add_data_validation(seen_dv)
    seen_dv.add(f"B2:B{last}")
    # shortlisted, applied, interview, offer, rejected, not interested
    colors = dict(zip(st[1:], ["FFF3C4", "C8E6C9", "B3E5FC", "A5D6A7", "EEEEEE", "EEEEEE"]))
    for name, hexcol in colors.items():
        ws.conditional_formatting.add(f"A2:N{last}", FormulaRule(
            formula=[f'$A2="{name}"'], fill=PatternFill("solid", fgColor=hexcol)))
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = f"A1:N{n}"

    info = wb.create_sheet(t["help_sheet"])
    lines = [l.format(statuses=", ".join(st)) for l in t["help"]]
    for i, line in enumerate(lines, 1):
        info.cell(i, 1, line)
    info["A1"].font = Font(bold=True, size=13)
    info.column_dimensions["A"].width = 120
    wb.save(path)
