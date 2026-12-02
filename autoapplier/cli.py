from __future__ import annotations

import argparse
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import yaml

from . import memory, presets, report, sources, tracker
from .cv import load_cv
from .db import DB, now
from .http import Http
from .match import Scorer, prefilter_description, prefilter_title, relevance

log = logging.getLogger("autoapplier")


# ---------------------------------------------------------------- config
def load_config(path: str) -> dict:
    p = Path(path).expanduser().resolve()
    if not p.exists():
        sys.exit(f"Config not found: {p}\nCopy config.example.yaml to config.yaml and edit it.")
    cfg = yaml.safe_load(p.read_text()) or {}
    base = p.parent

    def rel(x):
        return str((base / Path(x).expanduser()).resolve()) if x else x

    cfg["_base"] = str(base)
    cfg.setdefault("profile", {})
    cfg["profile"]["cv_path"] = rel(cfg["profile"].get("cv_path"))
    cfg["data_dir"] = rel(cfg.get("data_dir", "data"))
    cfg.setdefault("preferences", {})
    cfg["companies"] = list(cfg.get("companies") or [])
    if cfg.get("companies_file"):
        cfg["companies_file"] = rel(cfg["companies_file"])
        cf = Path(cfg["companies_file"])
        if cf.exists():
            cfg["companies"] += load_companies(cf)
        else:
            print(f"Companies file not found: {cf}")
    cfg.setdefault("crawl", {})
    cfg.setdefault("llm", {})
    cfg.setdefault("letters", {})
    presets.apply(cfg)
    return cfg


def load_companies(path: Path) -> list[dict]:
    """companies.yaml, or a .csv / .xlsx with at least a 'name' column (url optional)."""
    suf = path.suffix.lower()
    if suf in (".yaml", ".yml"):
        return yaml.safe_load(path.read_text(encoding="utf-8")) or []
    if suf == ".csv":
        import csv
        text = path.read_text(encoding="utf-8-sig")
        delim = ";" if text.split("\n", 1)[0].count(";") > text.split("\n", 1)[0].count(",") else ","
        rows = list(csv.DictReader(text.splitlines(), delimiter=delim))
    elif suf == ".xlsx":
        import openpyxl
        ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
        it = ws.iter_rows(values_only=True)
        head = [str(h or "").strip() for h in next(it, [])]
        rows = [dict(zip(head, r)) for r in it]
    else:
        sys.exit(f"Unsupported companies file: {path} (use .yaml, .csv or .xlsx)")
    out = []
    for r in rows:
        r = {str(k).strip().lower(): (str(v).strip() if v is not None else "") for k, v in r.items() if k}
        name = r.get("name") or r.get("company") or r.get("azienda")
        if not name:
            continue
        c = {"name": name}
        url = r.get("url") or r.get("careers") or r.get("careers url") or r.get("link")
        if url:
            c["url"] = url
        for k in ("website", "fit", "sector", "why", "hq"):
            if r.get(k):
                c[k] = r[k]
        out.append(c)
    return out


def candidate_context(cfg) -> str:
    from .context import as_block, load_files
    return as_block(load_files(cfg["profile"].get("context_files"), cfg["_base"]), "candidate_context")


def example_letters(cfg) -> str:
    from .context import as_block, load_files
    return as_block(load_files(cfg["letters"].get("example_letters"), cfg["_base"]),
                    "candidate_past_letter")


def guarded(fn):
    """Wrap a model call so that after one fatal error (no credits, bad key) no other call starts."""
    import threading
    from .llm import FatalLLMError
    stop = threading.Event()

    def run(*a):
        if stop.is_set():
            raise FatalLLMError("skipped after a fatal error")
        try:
            return fn(*a)
        except FatalLLMError:
            stop.set()
            raise
    return run


_DB = {}


def get_db(cfg) -> DB:
    """One database per run; the user's tracker edits are loaded the first time it is opened."""
    key = str(Path(cfg["data_dir"]) / "jobs.db")
    if key not in _DB:
        _DB[key] = DB(key)
        memory.setup(_DB[key])
        tracker.sync_in(_DB[key], cfg)
        if memory.enabled(cfg):
            n = memory.backfill(_DB[key], cfg["preferences"])
            if n:
                print(f"Remembering {n} postings discarded by earlier runs: they won't be looked at again.")
    return _DB[key]


def save_tracker(cfg):
    path = tracker.export(get_db(cfg), cfg)
    if path and not _DB.get("_told"):
        print(f"Applications tracker: {path}")
        _DB["_told"] = True


def make_llm(cfg, which: str):
    """The configured model; with llm.fallback, a second provider takes over when the first runs out of credit."""
    from .llm import FallbackLLM
    fb = cfg["llm"].get("fallback")
    if not fb:
        return _make_one(cfg["llm"], which)
    spec = dict(fb)
    try:
        first = _make_one(cfg["llm"], which)
    except RuntimeError as e:  # no key for the main provider: go straight to the fallback
        print(f"Main model unavailable ({e}); using the fallback.")
        return _make_one(spec, which)
    label = f"{spec.get('provider', 'anthropic')} / {spec.get(f'{which}_model') or 'default model'}"
    return FallbackLLM(first, lambda: _make_one(spec, which), label)


def has_key(cfg) -> str | None:
    """None if the configured provider has a key (or needs none); otherwise what to set."""
    import os
    l = cfg["llm"]
    p = (l.get("provider") or "anthropic").lower()
    if l.get("api_key") or p == "ollama" or "localhost" in str(l.get("base_url") or ""):
        return None
    if p in ("huggingface", "hf"):
        return None if (os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_HUB_TOKEN")) else "HF_TOKEN"
    if p in ("openai", "openai-compatible"):
        return None if os.environ.get("HF_TOKEN") else "HF_TOKEN (or llm.api_key)"
    if l.get("foundry_resource") or os.environ.get("ANTHROPIC_FOUNDRY_RESOURCE"):
        return None if (os.environ.get("ANTHROPIC_FOUNDRY_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")) \
            else "ANTHROPIC_FOUNDRY_API_KEY"
    return None if os.environ.get("ANTHROPIC_API_KEY") else "ANTHROPIC_API_KEY"


def _make_one(l: dict, which: str):
    from .llm import LLM, OpenAICompatLLM
    provider = (l.get("provider") or "anthropic").lower()
    if provider in ("huggingface", "hf", "openai", "ollama", "openai-compatible"):
        model = l.get(f"{which}_model") or "openai/gpt-oss-120b"
        base = l.get("base_url") or ("http://localhost:11434/v1" if provider == "ollama" else None)
        return OpenAICompatLLM(model=model, api_key=l.get("api_key"), base_url=base)
    model = l.get(f"{which}_model") or "claude-haiku-5-5"
    return LLM(model=model, api_key=l.get("api_key"), base_url=l.get("base_url"),
               foundry_resource=l.get("foundry_resource"))


def select_companies(cfg, args) -> list[dict]:
    companies = cfg["companies"]
    if getattr(args, "company", None):
        companies = [c for c in companies if c["name"].lower() == args.company.lower()]
        if not companies:
            sys.exit(f"No company named {args.company!r} in config")
    if getattr(args, "fit", None):
        wanted = {f.strip().upper() for f in args.fit.split(",")}
        companies = [c for c in companies if str(c.get("fit", "")).upper() in wanted]
    return companies


# ---------------------------------------------------------------- commands
def cmd_resolve(cfg, args):
    from .resolve import from_website, probe
    if not cfg.get("companies_file"):
        sys.exit("resolve updates `companies_file`; set it in config.yaml.")
    path = Path(cfg["companies_file"])
    file_companies = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    todo = [c for c in file_companies
            if not c.get("url") and (args.retry or not c.get("resolve_failed"))]
    if args.fit:
        wanted = {f.strip().upper() for f in args.fit.split(",")}
        todo = [c for c in todo if str(c.get("fit", "")).upper() in wanted]
    if args.limit:
        todo = todo[:args.limit]
    print(f"Probing job boards for {len(todo)} companies ...")
    found = 0

    def work(c):
        http = Http(delay=0.5, retries=3, timeout=15)
        hit = from_website(http, c["website"]) if c.get("website") else None
        if not hit or hit["via"] == "careers page":
            guess = probe(http, c["name"], workday=args.workday)
            if guess and c.get("website"):
                # a board found only by name may belong to a namesake (e.g. "Wise"): suggest it
                c["suggested_url"] = guess["url"]
                c["suggested_note"] = (f"found by name on {guess['via']} ({guess['jobs']} jobs): "
                                       f"check it is the same company as {c['website']}, then "
                                       "copy it to url:")
                guess = None
            hit = guess or hit
        return c, hit

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for i, f in enumerate(as_completed([ex.submit(work, c) for c in todo]), 1):
            c, hit = f.result()
            if hit:
                found += 1
                c["url"] = hit["url"]
                c["resolved"] = f"{hit['via']}, {hit['jobs']} open jobs, confidence {hit['confidence']}" + (
                    f", board name '{hit['board_name']}'" if hit.get("board_name") else "")
                c.pop("resolve_failed", None)
                print(f"  ✓ {c['name']:<34} {hit['url']}  ({hit['jobs']} jobs, {hit['confidence']})")
            else:
                c["resolve_failed"] = True
            if i % 20 == 0:
                path.write_text(yaml.safe_dump(file_companies, sort_keys=False, allow_unicode=True),
                                encoding="utf-8")
                print(f"  ... {i}/{len(todo)} checked, {found} found")
    path.write_text(yaml.safe_dump(file_companies, sort_keys=False, allow_unicode=True),
                    encoding="utf-8")
    missing = [c for c in file_companies if not c.get("url")]
    print(f"Found {found} boards. {len(missing)} companies still need a careers URL "
          f"(see `python -m autoapplier missing`). Check entries marked 'confidence check'.")


def cmd_missing(cfg, args):
    rows = [c for c in select_companies(cfg, args) if not c.get("url")]
    for c in sorted(rows, key=lambda c: (str(c.get("fit", "Z")), c["name"])):
        print(f"{c.get('fit', ''):<2} {c['name']:<40} {c.get('sector', '')}")
    print(f"\n{len(rows)} companies without a careers URL. Find the company's job list, click one job, "
          "and paste the board URL as `url:` in the companies file.")


def cmd_crawl(cfg, args):
    db = get_db(cfg)
    http = Http(delay=cfg["crawl"].get("delay_seconds", 0.5))
    terms = cfg["crawl"].get("search_terms") or []
    companies = select_companies(cfg, args)
    if not companies:
        print(f"No companies to crawl. Add some to {cfg.get('companies_file') or 'companies.yaml'} "
              "or run companies-import FILE.")
        return
    no_url = [c for c in companies if not c.get("url")]
    companies = [c for c in companies if c.get("url")]
    if no_url:
        print(f"Skipping {len(no_url)} companies with no careers URL yet "
              f"(run `resolve`, or add `url:` to them).")
        for c in no_url:  # a removed/wrong link must not leave its old jobs in the report
            db.deactivate_missing(c["name"], set())
        db.commit()
    total_new = total_known = 0
    remember = memory.enabled(cfg)
    boards: dict[str, str] = {}
    for c in companies:
        key = c["url"].rstrip("/").lower()
        if key in boards:  # e.g. two J&J entries on the same board: crawl and score it once
            db.deactivate_missing(c["name"], set())
            db.commit()
            print(f"  {c['name']:<28} same job board as {boards[key]}: skipped")
            continue
        boards[key] = c["name"]
        # try the main URL, then any alt_urls, until one returns jobs
        candidates = [c["url"]] + list(c.get("alt_urls") or [])
        errors = []
        for i, u in enumerate(candidates):
            seen, new, known = set(), 0, 0
            try:
                for job in sources.crawl_company(http, {**c, "url": u}, terms):
                    seen.add(job.uid)
                    if db.upsert(job):
                        new += 1
                        why = remember and memory.lookup(db, job.company, job.title, job.location,
                                                         cfg["preferences"])
                        if why:  # republished under a new id: still discarded, never looked at again
                            db.set(job.uid, prefilter=memory.REMEMBERED + why)
                            known += 1
            except Exception as e:
                errors.append(f"{u}: {e}")
                log.debug("crawl failure", exc_info=True)
                db.commit()
                continue
            if not seen and i < len(candidates) - 1:
                errors.append(f"{u}: 0 jobs")
                continue
            closed = db.deactivate_missing(c["name"], seen)
            db.commit()
            via = "" if i == 0 else f"  (via {u})"
            skip = f"  ({known} of them discarded before)" if known else ""
            print(f"  {c['name']:<28} {len(seen):>5} jobs  {new:>4} new  {closed:>4} closed{via}{skip}")
            total_new += new - known
            total_known += known
            break
        else:
            print(f"  {c['name']:<28} FAILED: {' | '.join(errors)[:300]}")
    print(f"Crawl done: {total_new} new jobs." + (
        f" {total_known} more were postings discarded before, republished: skipped." if total_known else ""))


def cmd_match(cfg, args):
    db = get_db(cfg)
    prefs = cfg["preferences"]
    http = Http(delay=cfg["crawl"].get("delay_seconds", 0.5))
    remember = memory.enabled(cfg)
    if memory.filters_changed(db, prefs):
        n = db.c.execute("UPDATE jobs SET prefilter=NULL WHERE score IS NULL AND prefilter IS NOT NULL "
                         "AND prefilter<>'pass' AND (prefilter NOT LIKE ? OR prefilter LIKE ?)",
                         (memory.REMEMBERED + "%", memory.REMEMBERED + "filtered%")).rowcount
        if n:
            print(f"Filters changed in config.yaml: checking {n} previously filtered jobs again.")
    where = "active=1" + ("" if args.rescore else " AND score IS NULL AND (prefilter IS NULL OR prefilter='pass')")
    rows = db.rows(where, order="first_seen DESC")

    # stage 1: title/location rules (free)
    candidates = []
    for r in rows:
        job = db.to_job(r)
        verdict = prefilter_title(job, prefs)
        db.set(job.uid, prefilter=verdict)
        if verdict == "pass":
            candidates.append(job)
        elif remember:
            memory.remember(db, job.company, job.title, job.location, "filter", verdict, prefs)
    db.commit()
    print(f"Prefilter: {len(candidates)} of {len(rows)} jobs pass title/location rules.")

    # most promising first (keywords, company fit grade, preferred locations), then newest
    candidates.sort(key=lambda j: relevance(j, prefs), reverse=True)
    missing = has_key(cfg) if not (cfg["llm"].get("fallback")) else None
    if missing:
        print(f"No model key ({missing} is not set): {len(candidates)} jobs wait to be scored.\n"
              f"Set the key, then run `python -m autoapplier resume`.")
        cfg["_out_of_credit"] = True
        save_tracker(cfg)
        return
    limit = args.limit or cfg["llm"].get("max_jobs_per_run", 150)
    if len(candidates) > limit:
        print(f"Taking the {limit} most relevant (raise llm.max_jobs_per_run or pass --limit for more).")
        candidates = candidates[:limit]

    # stage 2: fetch full descriptions where needed, description rules
    ready = []
    for i, job in enumerate(candidates, 1):
        try:
            sources.enrich(http, job)
            db.save_job(job)
        except Exception as e:
            log.warning("Could not fetch details for %s: %s", job.url, e)
        verdict = prefilter_title(job, prefs, final=True)  # details reveal the real locations
        if verdict == "pass":
            verdict = prefilter_description(job, prefs)
        db.set(job.uid, prefilter=verdict)
        if verdict == "pass":
            ready.append(job)
        elif remember:
            memory.remember(db, job.company, job.title, job.location, "filter", verdict, prefs)
        if i % 25 == 0:
            db.commit()
            print(f"  fetched {i}/{len(candidates)} descriptions")
    db.commit()
    if not ready:
        print("Nothing to score.")
        return

    # identical postings (same company + title, e.g. one per city) are scored once
    groups: dict[tuple, list] = {}
    for j in ready:
        groups.setdefault((j.company.lower(), j.title.strip().lower()), []).append(j)
    unique = [g[0] for g in groups.values()]

    # stage 3: the model scores against the CV
    cv = load_cv(cfg["profile"]["cv_path"])
    llm = make_llm(cfg, "score")
    scorer = Scorer(llm, cv, prefs, context=candidate_context(cfg))
    print(f"Scoring {len(unique)} jobs with {llm.model} ..." +
          (f" ({len(ready) - len(unique)} duplicate postings share a score)" if len(ready) > len(unique) else ""))
    done = 0
    from .llm import FatalLLMError, OutOfCredit
    ex = ThreadPoolExecutor(max_workers=cfg["llm"].get("concurrency", 1))
    stopped = None
    try:
        score = guarded(scorer.score)
        futs = {ex.submit(score, j): j for j in unique}
        for f in as_completed(futs):
            j = futs[f]
            try:
                a = f.result()
            except FatalLLMError as e:
                print(f"\n{e}")
                stopped = e
                ex.shutdown(wait=False, cancel_futures=True)
                break
            except Exception as e:
                log.warning("Scoring failed for %s: %s", j.title, e)
                continue
            for dup in groups[(j.company.lower(), j.title.strip().lower())]:
                db.set(dup.uid, score=a["score"], recommendation=a.get("recommendation", ""),
                       analysis=json.dumps(a), scored_at=now())
            if remember and a["score"] < cfg["preferences"].get("min_score", 70):
                memory.remember(db, j.company, j.title, j.location, "score", a.get("summary", ""),
                                score=a["score"])
            db.commit()  # every score is kept, even if the run stops later
            done += 1
            if a["score"] >= cfg["preferences"].get("min_score", 70):
                print(f"  {a['score']:>3}  {j.company} — {j.title}")
    finally:
        ex.shutdown(wait=True, cancel_futures=True)
    db.commit()
    u = llm.usage
    print(f"Scored {done} jobs. Tokens: {u['input']} in, {u['output']} out, {u['cache_read']} cached.")
    if isinstance(stopped, OutOfCredit):
        left = waiting(db)
        print(f"\nOut of credit: {done} scored this run, {left} still waiting. Everything so far is saved.\n"
              f"When there is credit again (or after setting llm.fallback in config.yaml), run:\n"
              f"  python -m autoapplier resume\n"
              f"It continues where this run stopped, without crawling again.")
        cfg["_out_of_credit"] = True
    elif stopped:
        cfg["_out_of_credit"] = True  # bad key / model: letters would fail the same way
    save_tracker(cfg)


def waiting(db) -> int:
    """Jobs that passed the free filters and still need a score."""
    return db.c.execute("SELECT COUNT(*) FROM jobs WHERE active=1 AND score IS NULL AND "
                        "prefilter='pass'").fetchone()[0]


def cmd_letters(cfg, args):
    from .letters import LetterWriter
    db = get_db(cfg)
    min_score = args.min_score if args.min_score is not None else cfg["preferences"].get("min_score", 70)
    where = "active=1 AND score >= ? AND status NOT IN ('skipped','applied','rejected','interview','offer')"
    if not args.redo:
        where += " AND letter_path IS NULL"
    rows = db.rows(where, (min_score,))
    if not rows:
        print(f"No jobs scoring {min_score}+ need a letter.")
        return
    cv = load_cv(cfg["profile"]["cv_path"])
    llm = make_llm(cfg, "letter")
    w = LetterWriter(llm, cv, cfg["profile"], cfg["letters"], Path(cfg["data_dir"]) / "letters",
                     context=candidate_context(cfg), examples=example_letters(cfg))
    groups: dict[tuple, list] = {}
    for r in rows:  # same posting in several cities: one letter
        groups.setdefault((r["company"].lower(), r["title"].strip().lower()), []).append(r)
    print(f"Writing {len(groups)} cover letters with {llm.model} ...")
    from .llm import FatalLLMError, OutOfCredit
    ex = ThreadPoolExecutor(max_workers=cfg["llm"].get("concurrency", 1))
    try:
        write = guarded(w.write)
        futs = {ex.submit(write, db.to_job(g[0]), json.loads(g[0]["analysis"] or "{}")): g
                for g in groups.values()}
        for f in as_completed(futs):
            g = futs[f]
            r = g[0]
            try:
                path = f.result()
            except FatalLLMError as e:
                print(f"\n{e}")
                if isinstance(e, OutOfCredit):
                    print("Letters written so far are saved. When there is credit again: "
                          "python -m autoapplier resume")
                ex.shutdown(wait=False, cancel_futures=True)
                break
            except Exception as e:
                log.warning("Letter failed for %s: %s", r["title"], e)
                continue
            for d in g:
                db.set(d["uid"], letter_path=str(path),
                       status="shortlisted" if d["status"] == "new" else d["status"])
            db.commit()
            print(f"  {r['score']:>3}  {r['company']} — {r['title']}  ->  {path.name}")
    finally:
        ex.shutdown(wait=True, cancel_futures=True)
    db.commit()
    save_tracker(cfg)


def cmd_report(cfg, args):
    path = report.build(get_db(cfg), Path(cfg["data_dir"]) / "report.html",
                        min_score=args.min_score or 0)
    print(f"Report: {path}")
    save_tracker(cfg)
    n = unseen_best(cfg)
    if n:
        print(f"{n} top matches you haven't seen yet (marked NEW in the report). After looking at them: "
              "Seen = Yes in the tracker, or `python -m autoapplier seen`.")
    if args.open:
        open_in_browser(path)


def open_in_browser(path: Path):
    """Open a local page in the web browser. On Windows, .html files may be set to open in an editor
    (e.g. VS Code): use the browser registered for web links instead."""
    import webbrowser
    if sys.platform == "win32":
        try:
            import shlex
            import subprocess
            import winreg
            key = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                prog = winreg.QueryValueEx(k, "ProgId")[0]
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog + r"\shell\open\command") as k:
                cmd = winreg.QueryValueEx(k, "")[0]
            exe = shlex.split(cmd, posix=False)[0].strip('"')
            subprocess.Popen([exe, path.resolve().as_uri()], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
            return
        except Exception:
            pass
    webbrowser.open(path.resolve().as_uri())


def cmd_list(cfg, args):
    min_score = args.min_score if args.min_score is not None else cfg["preferences"].get("min_score", 70)
    where = "active=1 AND score >= ?" + (" AND seen_at IS NULL" if args.new else "")
    for r in get_db(cfg).rows(where, (min_score,)):
        new = "  " if r["seen_at"] else "* "
        print(f"{new}{r['score']:>3}  {r['status']:<11} {r['company'][:22]:<22} {r['title'][:60]:<60} {r['uid']}")
    print("(* = not seen yet; mark with `seen`, or Seen = Yes in the tracker)")


def unseen_best(cfg) -> int:
    min_score = cfg["preferences"].get("min_score", 70)
    return get_db(cfg).c.execute("SELECT COUNT(*) FROM jobs WHERE active=1 AND score >= ? AND seen_at IS NULL "
                                 "AND status IN ('new','shortlisted')", (min_score,)).fetchone()[0]


def cmd_seen(cfg, args):
    db = get_db(cfg)
    if args.uid:
        uids = args.uid
    else:
        min_score = args.min_score if args.min_score is not None else cfg["preferences"].get("min_score", 70)
        uids = [r["uid"] for r in db.rows("active=1 AND score >= ? AND seen_at IS NULL", (min_score,))]
    for uid in uids:
        db.set(uid, seen_at=now())
    db.commit()
    print(f"Marked {len(uids)} job(s) as seen. New matches from later runs will stand out.")
    save_tracker(cfg)


def cmd_mark(cfg, args):
    db = get_db(cfg)
    from datetime import date
    if args.status in ("seen", "unseen"):
        for uid in args.uid:
            db.set(uid, seen_at=now() if args.status == "seen" else None)
        db.commit()
        print(f"Marked {len(args.uid)} job(s) as {args.status}.")
        save_tracker(cfg)
        return
    for uid in args.uid:
        extra = {"applied_on": date.today().isoformat()} if args.status == "applied" else {}
        db.set(uid, status=args.status, status_changed=now(), **extra)
        memory.on_status(db, uid, args.status)
    db.commit()
    print(f"Marked {len(args.uid)} job(s) as {args.status}.")
    save_tracker(cfg)


def cmd_tracker(cfg, args):
    get_db(cfg)  # loads the edits
    save_tracker(cfg)


def cmd_applied(cfg, args):
    rows = get_db(cfg).rows("status IN ('applied','interview','offer','rejected')",
                            order="COALESCE(applied_on, status_changed) DESC")
    if not rows:
        print("No applications recorded yet. Mark them in the tracker (Status = Applied).")
    for r in rows:
        print(f"{r['applied_on'] or '':<11} {tracker.label(r['status'], cfg):<16} "
              f"{r['company'][:24]:<24} {r['title'][:60]}")


def cmd_stats(cfg, args):
    db = get_db(cfg)
    q = lambda sql: db.c.execute(sql).fetchone()[0]
    print(f"Active jobs:      {q('SELECT COUNT(*) FROM jobs WHERE active=1')}")
    passed = q("SELECT COUNT(*) FROM jobs WHERE active=1 AND prefilter='pass'")
    print(f"Passed prefilter: {passed}")
    print(f"Scored:           {q('SELECT COUNT(*) FROM jobs WHERE active=1 AND score IS NOT NULL')}")
    print(f"Waiting to score: {waiting(db)}  (python -m autoapplier resume)")
    print(f"Scored 75+:       {q('SELECT COUNT(*) FROM jobs WHERE active=1 AND score>=75')}")
    print(f"With letters:     {q('SELECT COUNT(*) FROM jobs WHERE letter_path IS NOT NULL')}")
    m = memory.counts(db)
    if m:
        print(f"Remembered as discarded: {sum(m.values())} postings "
              f"({m.get('filter', 0)} by the filters, {m.get('score', 0)} low score, "
              f"{m.get('user', 0)} marked by you); `forget` clears them")
    print("\nPer company:")
    for r in db.c.execute("SELECT company, COUNT(*) n, SUM(score>=75) good FROM jobs "
                          "WHERE active=1 GROUP BY company ORDER BY n DESC"):
        print(f"  {r['company']:<28} {r['n']:>5} jobs  {r['good'] or 0:>3} strong matches")


def cmd_forget(cfg, args):
    kinds = [k for k, on in (("filter", args.filters), ("score", args.scores), ("user", args.mine)) if on] \
        or ["filter", "score", "user"]
    n = memory.forget(get_db(cfg), kinds)
    print(f"Forgot {n} discarded postings ({', '.join(kinds)}). The next run looks at them again.")


def cmd_init(cfg, args):
    import os
    from . import onboard
    llm = None
    if not args.no_model:
        if os.environ.get("ANTHROPIC_API_KEY"):
            llm = make_llm({"llm": {"provider": "anthropic"}}, "score")
        elif os.environ.get("HF_TOKEN"):
            llm = make_llm({"llm": {"provider": "huggingface"}}, "score")
        else:
            print("No model key set (ANTHROPIC_API_KEY or HF_TOKEN): reading the CV with simple rules.\n"
                  "With a key, `init --force` fills in target roles and filters as well.")
    folder, info = onboard.create_profile(args.cv, name=args.name, root=str(PROFILES), llm=llm,
                                          companies=args.companies, force=args.force)
    print(f"\nProfile created: {folder}")
    print(f"  Name:      {info.get('name') or '(not found: edit config.yaml)'}")
    print(f"  E-mail:    {info.get('email') or '(not found)'}")
    print(f"  Location:  {info.get('location') or '(not found)'}")
    print(f"  Level:     {info['level']}  ({info.get('seniority', '')})")
    print(f"  Countries: {', '.join(info.get('countries') or []) or 'any'}")
    kw = info.get("priority_keywords") or []
    print(f"  Skills:    {', '.join(kw[:12])}{' ...' if len(kw) > 12 else ''}")
    if info.get("target_roles"):
        print(f"  Roles:     {'; '.join(info['target_roles'][:3])}")
    n = len(load_companies(folder / "companies.yaml"))
    others = len(list_profiles()) > 1
    pflag = f" -p {folder.name}" if others else ""
    print(f"\nNext:\n  1. Check {folder / 'config.yaml'} (preferences) and fill in {folder / 'context' / 'about_me.md'}")
    if n:
        print(f"  2. {n} companies ready in companies.yaml")
    else:
        print(f"  2. Add companies to {folder / 'companies.yaml'} (or: companies-import FILE)")
    print(f"  3. python -m autoapplier{pflag} run --open")


def cmd_companies_import(cfg, args):
    from . import onboard
    if not cfg.get("companies_file"):
        sys.exit("Set companies_file in config.yaml first.")
    added, total = onboard.import_companies([Path(f) for f in args.file], Path(cfg["companies_file"]))
    print(f"Added {added} companies ({total} in {Path(cfg['companies_file']).name}).")


def cmd_profiles(cfg, args):
    names = list_profiles()
    print("\n".join(names) if names else "No profiles yet: python -m autoapplier init --cv your_cv.pdf")


def cmd_detect(cfg, args):
    for u in args.url:
        kind = sources.detect(u)
        print(f"{kind:<16} {u}")


def cmd_run(cfg, args):
    cmd_crawl(cfg, args)
    cmd_resume(cfg, args)


def cmd_resume(cfg, args):
    """Score what is still waiting, write letters, report: a run without the crawl."""
    if args.fn is cmd_resume:
        print("Resuming: scoring the jobs still waiting (no new search).")
    cmd_match(cfg, args)
    if cfg.get("_out_of_credit"):
        print("Letters skipped: no model available. `resume` writes them once there is a key or credit.")
    elif not args.no_letters:
        cmd_letters(cfg, args)
    cmd_report(cfg, args)


# ---------------------------------------------------------------- entry
def main(argv=None):
    ap = argparse.ArgumentParser(prog="autoapplier",
                                 description="Crawl career sites, match jobs to your CV, draft cover letters.")
    ap.add_argument("-c", "--config", help="config file (default: the only profile, or ./config.yaml)")
    ap.add_argument("--log", help="also write everything printed to this file")
    ap.add_argument("-p", "--profile", help="name of a folder in profiles/, e.g. -p mario-rossi")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("resolve", help="find job boards for companies that have no URL yet")
    s.add_argument("--fit", help="only these fit grades, e.g. A or A,B")
    s.add_argument("--limit", type=int)
    s.add_argument("--workers", type=int, default=3)
    s.add_argument("--workday", action="store_true", help="also guess Workday boards (slow)")
    s.add_argument("--retry", action="store_true", help="retry companies that failed before")
    s.set_defaults(fn=cmd_resolve)

    s = sub.add_parser("missing", help="list companies that still need a careers URL")
    s.add_argument("--fit")
    s.set_defaults(fn=cmd_missing)

    s = sub.add_parser("crawl", help="fetch job listings from configured companies")
    s.add_argument("--company")
    s.add_argument("--fit", help="only these fit grades, e.g. A or A,B")
    s.set_defaults(fn=cmd_crawl)

    s = sub.add_parser("match", help="prefilter and score new jobs against your CV")
    s.add_argument("--rescore", action="store_true", help="re-score already scored jobs")
    s.add_argument("--limit", type=int)
    s.set_defaults(fn=cmd_match)

    s = sub.add_parser("letters", help="draft cover letters for strong matches")
    s.add_argument("--min-score", type=int)
    s.add_argument("--redo", action="store_true")
    s.set_defaults(fn=cmd_letters)

    s = sub.add_parser("report", help="build the HTML report")
    s.add_argument("--min-score", type=int)
    s.add_argument("--open", action="store_true")
    s.set_defaults(fn=cmd_report)

    s = sub.add_parser("run", help="crawl + match + letters + report")
    s.add_argument("--company")
    s.add_argument("--fit", help="only these fit grades, e.g. A or A,B")
    s.add_argument("--rescore", action="store_true")
    s.add_argument("--limit", type=int)
    s.add_argument("--min-score", type=int)
    s.add_argument("--no-letters", action="store_true")
    s.add_argument("--redo", action="store_true")
    s.add_argument("--open", action="store_true")
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("resume", help="continue after the credit ran out: score what is left, letters, report")
    s.add_argument("--limit", type=int)
    s.add_argument("--min-score", type=int)
    s.add_argument("--no-letters", action="store_true")
    s.add_argument("--open", action="store_true")
    s.set_defaults(fn=cmd_resume, rescore=False, redo=False)

    s = sub.add_parser("list", help="print matches in the terminal")
    s.add_argument("--min-score", type=int)
    s.add_argument("--new", action="store_true", help="only the ones not marked as seen")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("mark", help="set status (applied, skipped, interview, rejected ...) or seen / unseen")
    s.add_argument("status")
    s.add_argument("uid", nargs="+")
    s.set_defaults(fn=cmd_mark)

    s = sub.add_parser("seen", help="mark the current best matches as already seen (or given ids)")
    s.add_argument("uid", nargs="*", help="job ids; none = every match at or above min_score")
    s.add_argument("--min-score", type=int)
    s.set_defaults(fn=cmd_seen)

    s = sub.add_parser("tracker", help="rewrite data/candidature.xlsx (after editing it, or if it was open)")
    s.set_defaults(fn=cmd_tracker)
    sub.add_parser("applied", help="list the applications you have sent").set_defaults(fn=cmd_applied)

    sub.add_parser("stats", help="counts per stage and company").set_defaults(fn=cmd_stats)

    s = sub.add_parser("init", help="create a profile from your CV (start here)")
    s.add_argument("--cv", required=True, help="your CV: .pdf, .docx, .txt or .md")
    s.add_argument("--name", help="profile folder name (default: your name from the CV)")
    s.add_argument("--companies", nargs="*", help="company lists to import (.yaml, .csv, .xlsx)")
    s.add_argument("--no-model", action="store_true", help="don't use a model to read the CV")
    s.add_argument("--force", action="store_true", help="overwrite an existing profile's config")
    s.set_defaults(fn=cmd_init, no_config=True)

    s = sub.add_parser("companies-import", help="add companies from .yaml/.csv/.xlsx to this profile")
    s.add_argument("file", nargs="+")
    s.set_defaults(fn=cmd_companies_import)

    sub.add_parser("profiles", help="list profiles").set_defaults(fn=cmd_profiles, no_config=True)

    s = sub.add_parser("forget", help="clear the memory of discarded postings (all, or some kinds)")
    s.add_argument("--filters", action="store_true", help="only those dropped by the free filters")
    s.add_argument("--scores", action="store_true", help="only those scored below min_score")
    s.add_argument("--mine", action="store_true", help="only those you marked Not interested / Rejected")
    s.set_defaults(fn=cmd_forget)

    s = sub.add_parser("detect", help="show which crawler a careers URL will use")
    s.add_argument("url", nargs="+")
    s.set_defaults(fn=cmd_detect, no_config=True)

    args = ap.parse_args(argv)
    if args.log:
        sys.stdout = Tee(sys.stdout, open(args.log, "w", encoding="utf-8"))
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    cfg = {} if getattr(args, "no_config", False) else load_config(find_config(args))
    args.fn(cfg, args)


class Tee:
    """Print to the console and to a log file at once (flushed line by line)."""

    def __init__(self, console, file):
        self.console, self.file = console, file

    def write(self, s):
        try:
            self.console.write(s)
        except UnicodeEncodeError:  # old Windows consoles
            self.console.write(s.encode("ascii", "replace").decode())
        self.file.write(s)
        self.file.flush()
        return len(s)

    def flush(self):
        self.console.flush()
        self.file.flush()

    def __getattr__(self, name):
        return getattr(self.console, name)


PROFILES = Path("profiles")


def find_config(args) -> str:
    if args.config:
        return args.config
    if args.profile:
        p = PROFILES / args.profile / "config.yaml"
        if not p.exists():
            sys.exit(f"No profile {args.profile!r}. Profiles: {', '.join(list_profiles()) or 'none'}")
        return str(p)
    if Path("config.yaml").exists():
        return "config.yaml"
    names = list_profiles()
    if len(names) == 1:
        return str(PROFILES / names[0] / "config.yaml")
    if not names:
        sys.exit("No profile yet. Create one from your CV:\n"
                 "  python -m autoapplier init --cv path/to/your_cv.pdf")
    sys.exit("Several profiles: choose one with -p NAME, e.g.\n  python -m autoapplier -p "
             f"{names[0]} run\nProfiles: {', '.join(names)}")


def list_profiles() -> list[str]:
    return sorted(p.parent.name for p in PROFILES.glob("*/config.yaml"))


if __name__ == "__main__":
    main()
