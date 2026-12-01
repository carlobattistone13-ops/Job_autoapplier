"""Static HTML report of scored jobs, best first."""
from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path

from .db import DB

CSS = """
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1b;--mute:#6b6b66;--line:#e5e4df;--good:#1a7f4b;--mid:#b7791f;--bad:#b42318}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--card:#1f1f1d;--ink:#ecebe6;--mute:#9b9a94;--line:#33322f}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--ink)}
header{padding:28px 32px 8px}h1{margin:0;font-size:22px}header p{color:var(--mute);margin:4px 0 0}
.bar{display:flex;gap:10px;flex-wrap:wrap;padding:12px 32px;position:sticky;top:0;background:var(--bg);border-bottom:1px solid var(--line);z-index:2}
input,select{font:inherit;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink)}
input{flex:1;min-width:220px}main{padding:16px 32px 60px;display:grid;gap:12px}
.job{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;display:grid;grid-template-columns:64px 1fr;gap:16px}
.score{font-size:24px;font-weight:700;text-align:center;border-radius:10px;padding:8px 0;height:fit-content}
.s-hi{color:var(--good);background:color-mix(in srgb,var(--good) 12%,transparent)}
.s-mid{color:var(--mid);background:color-mix(in srgb,var(--mid) 12%,transparent)}
.s-lo{color:var(--bad);background:color-mix(in srgb,var(--bad) 12%,transparent)}
.title{font-weight:650;font-size:16px;color:var(--ink);text-decoration:none}.title:hover{text-decoration:underline}
.meta{color:var(--mute);font-size:13px;margin:2px 0 8px}.sum{margin:0 0 8px}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:16px;font-size:13.5px}
.cols h4{margin:0 0 4px;font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--mute)}
.cols ul{margin:0;padding-left:18px}.links{margin-top:10px;display:flex;gap:14px;font-size:13.5px}
.links a{color:var(--ink)}.new{font-size:11px;font-weight:700;color:#fff;background:var(--good);border-radius:99px;padding:1px 8px;margin-right:6px;vertical-align:2px}
.pill{font-size:12px;border:1px solid var(--line);border-radius:99px;padding:1px 8px;margin-left:6px;color:var(--mute)}
@media(max-width:700px){.cols{grid-template-columns:1fr}.job{grid-template-columns:1fr}}
"""

JS = """
const q=document.getElementById('q'),m=document.getElementById('min'),st=document.getElementById('st'),sn=document.getElementById('sn');
function f(){const t=q.value.toLowerCase(),mn=+m.value,s=st.value,v=sn.value;
document.querySelectorAll('.job').forEach(e=>{const ok=e.dataset.text.includes(t)&&+e.dataset.score>=mn&&(!s||e.dataset.status===s)&&(!v||e.dataset.seen===v);e.style.display=ok?'':'none'})}
[q,m,st,sn].forEach(x=>x.addEventListener('input',f));f();
"""


def _esc(s) -> str:
    return html.escape(str(s or ""))


def build(db: DB, out_path: str | Path, min_score: int = 0) -> Path:
    rows = db.rows("score IS NOT NULL AND active=1 AND score >= ?", (min_score,))
    rows = sorted(rows, key=lambda r: (bool(r["seen_at"]), -r["score"]))  # not seen yet first
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cards = []
    for r in rows:
        a = json.loads(r["analysis"] or "{}")
        cm = (json.loads(r["extra"] or "{}").get("company") or {})
        fit = f'<span class="pill">fit {_esc(cm["fit"])}</span>' if cm.get("fit") else ""
        sc = r["score"]
        cls = "s-hi" if sc >= 75 else "s-mid" if sc >= 60 else "s-lo"
        li = lambda xs: "".join(f"<li>{_esc(x)}</li>" for x in xs or []) or "<li>—</li>"
        letter = ""
        if r["letter_path"]:
            rel = Path(r["letter_path"]).resolve().as_uri()
            letter = f'<a href="{rel}">Cover letter</a>'
        text = f"{r['company']} {r['title']} {r['location']}".lower()
        cards.append(f"""
<article class="job" data-score="{sc}" data-status="{_esc(r['status'])}" data-seen="{'seen' if r['seen_at'] else 'new'}" data-text="{_esc(text)}">
  <div class="score {cls}">{sc}</div>
  <div>
    {'' if r['seen_at'] else '<span class="new">NEW</span>'}<a class="title" href="{_esc(r['url'])}" target="_blank" rel="noopener">{_esc(r['title'])}</a>
    <span class="pill">{_esc(r['recommendation'])}</span><span class="pill">{_esc(r['status'])}</span>{fit}
    <div class="meta">{_esc(r['company'])} · {_esc(r['location'])} · {_esc(r['posted'])} · {_esc(r['source'])}</div>
    <p class="sum">{_esc(a.get('summary'))}</p>
    <div class="cols"><div><h4>Strengths</h4><ul>{li(a.get('strengths'))}</ul></div>
    <div><h4>Gaps</h4><ul>{li((a.get('dealbreakers') or []) + (a.get('gaps') or []))}</ul></div></div>
    <div class="links"><a href="{_esc(r['url'])}" target="_blank" rel="noopener">Open posting</a>{letter}
    <span class="pill">id {_esc(r['uid'])}</span></div>
  </div>
</article>""")
    statuses = sorted({r["status"] for r in rows})
    opts = "".join(f'<option value="{_esc(s)}">{_esc(s)}</option>' for s in statuses)
    doc = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Job matches</title>
<style>{CSS}</style></head><body>
<header><h1>Job matches</h1><p>{len(rows)} scored jobs · {sum(not r["seen_at"] for r in rows)} not seen yet · generated {datetime.now():%d %b %Y %H:%M}</p></header>
<div class="bar"><input id="q" placeholder="Filter by company, title, location">
<select id="min"><option value="0">Any score</option><option value="60">60+</option>
<option value="75" selected>75+</option><option value="90">90+</option></select>
<select id="st"><option value="">Any status</option>{opts}</select>
<select id="sn"><option value="">Seen and not seen</option><option value="new">Not seen yet</option><option value="seen">Already seen</option></select></div>
<main>{''.join(cards) or '<p>No scored jobs yet. Run <code>python -m autoapplier run</code>.</p>'}</main>
<script>{JS}</script></body></html>"""
    out_path.write_text(doc, encoding="utf-8")
    return out_path
