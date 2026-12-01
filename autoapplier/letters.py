from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .llm import LLM, cached
from .models import Job
from .text import slug

LETTER_SYSTEM = """You write cover letters for one candidate. Rules:
- Use ONLY facts present in the CV, the transcript and the candidate facts. Never invent employers,
  numbers, skills, grades, degrees or dates. If the job needs something the candidate lacks (e.g. R or SAS),
  you may say the candidate is motivated to learn it, but never claim it.
- If past letters by the candidate are given below, match their voice, structure and formality:
  how they open, describe their projects and close. Reuse their way of describing projects, but tailor
  every paragraph to THIS job; never copy company-specific sentences from them.
- If a transcript is given, cite specific courses and grades that match the job's requirements.
- Connect 2-3 of the candidate's most relevant, concrete achievements to the job's actual requirements.
- Show specific interest in this company/role using details from the posting, not generic praise.
- If there is a gap, don't draw attention to it; don't apologise.
- {length}. Plain, confident, human tone; no clichés ("I am writing to express", "passionate",
  "fast-paced", "leverage", "synergy"), no em-dash flourishes.
- {language}
- Output format, nothing else:
  line 1: the subject line, e.g. "Application for the Internship in <exact role title>"
  then a blank line, the salutation ("Dear Hiring Team," unless the posting names a person),
  the paragraphs, and the sign-off "Kind regards," followed by the candidate's name on the next line.
"""


class LetterWriter:
    def __init__(self, llm: LLM, cv_text: str, profile: dict, cfg: dict, out_dir: str,
                 context: str = "", examples: str = ""):
        self.llm = llm
        self.profile = profile
        self.out = Path(out_dir)
        self.out.mkdir(parents=True, exist_ok=True)
        sysmsg = LETTER_SYSTEM.format(
            length=cfg.get("length", "250-350 words, 3-4 short paragraphs"),
            language=cfg.get("language") or "Write in the language the job posting is written in.")
        if cfg.get("extra_instructions"):
            sysmsg += f"- {cfg['extra_instructions']}\n"
        self.system = [{"type": "text", "text": sysmsg},
                       cached(f"<candidate_cv>\n{cv_text}\n</candidate_cv>\n"
                              f"<candidate_name>{profile.get('name', '')}</candidate_name>\n"
                              f"{context}{examples}")]
        self.latex = cfg.get("latex", True)

    def write(self, job: Job, analysis: dict) -> Path:
        user = (f"<job>\nCompany: {job.company}\nTitle: {job.title}\nLocation: {job.location}\n\n"
                f"{job.description[:12000]}\n</job>\n\n"
                f"<fit_analysis>\n{json.dumps(analysis, indent=1)}\n</fit_analysis>\n\n"
                "Write the cover letter.")
        body = self.llm.complete(self.system, user, max_tokens=1200).strip()
        p = self.profile
        header = "\n".join(x for x in [p.get("name"), p.get("email"), p.get("phone"),
                                        p.get("location"), date.today().strftime("%d %B %Y")] if x)
        path = self.out / f"{slug(job.company, 30)}__{slug(job.title, 50)}__{slug(job.external_id, 16)}.md"
        path.write_text(f"{header}\n\n{body}\n", encoding="utf-8")
        if self.latex:
            path.with_suffix(".tex").write_text(to_latex(body, job, p), encoding="utf-8")
        return path


def tex_escape(s: str) -> str:
    rep = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
           "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return "".join(rep.get(c, c) for c in s)


TEMPLATE = r"""\documentclass[11pt,a4paper]{article}
\usepackage[utf8]{inputenc}
\usepackage[T1]{fontenc}
\usepackage{lmodern}
\usepackage[margin=2.3cm]{geometry}
\usepackage{parskip}
\usepackage[hidelinks]{hyperref}
\pagestyle{empty}
\setlength{\parindent}{0pt}
\setlength{\parskip}{8pt}

\begin{document}

{\Large\textbf{@NAME@}}\\[3pt]
@CONTACT@

\vspace{0.4cm}
\today

Hiring Team\\
@RECIPIENT@

\vspace{0.2cm}
@SUBJECT@
@BODY@
\end{document}
"""


def to_latex(body: str, job: Job, p: dict) -> str:
    """Same layout as the candidate's own Overleaf letters: open in Overleaf, compile, send."""
    lines = [l.rstrip() for l in body.strip().splitlines()]
    subject = ""
    if lines and lines[0].lower().startswith(("application", "subject")):
        subject = lines.pop(0)
        if subject.lower().startswith("subject:"):
            subject = subject[8:].strip()
    paras, cur = [], []
    for l in lines:
        if l.strip():
            cur.append(l.strip())
        elif cur:
            paras.append(cur)
            cur = []
    if cur:
        paras.append(cur)
    blocks = []
    for para in paras:
        # a sign-off block ("Kind regards," / name) keeps its line break
        if len(para) > 1 and para[0].endswith(","):
            blocks.append(r"\\[4pt]".join(tex_escape(x) for x in para))
        else:
            blocks.append(tex_escape(" ".join(para)))
    if len(blocks) >= 2 and blocks[-2].endswith(",") and len(blocks[-1]) < 60:  # "Kind regards," + name
        blocks[-2:] = [blocks[-2] + r"\\[4pt]" + "\n" + blocks[-1]]
    contact = []
    if p.get("email"):
        contact.append(r"\href{mailto:" + p["email"] + "}{" + tex_escape(p["email"]) + "}")
    if p.get("phone"):
        contact.append(tex_escape(p["phone"]))
    recipient = tex_escape(job.company)
    if job.location:
        recipient += "\\\\\n" + tex_escape(job.location.split(";")[0].strip())
    out = TEMPLATE
    for key, val in {
        "@NAME@": tex_escape(p.get("name", "")),
        "@CONTACT@": " \\hfill ".join(contact),
        "@RECIPIENT@": recipient,
        "@SUBJECT@": (r"\textbf{" + tex_escape(subject) + "}\n") if subject else "",
        "@BODY@": "\n".join(b + "\n" for b in blocks),
    }.items():
        out = out.replace(key, val)
    return out
