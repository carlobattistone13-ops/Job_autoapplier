"""`init`: turn a CV into a ready-to-run profile folder.

profiles/<name>/
    config.yaml        preferences guessed from the CV (edit freely)
    <cv file>          a copy of the CV
    companies.yaml     the companies to crawl
    context/           optional extra material: about_me.md, transcript, past letters
    data/              database, tracker, letters, report (created on first run)

The model (if a key is set) reads the CV and proposes the preferences; without one, simple rules
extract contacts, skills, level and location, and the rest is left for the user to fill in.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import date
from pathlib import Path

from . import presets
from .text import slug

# ------------------------------------------------------------------ rules (no model)
SKILLS = [
    # software and data
    "Python", "R", "SQL", "Java", "JavaScript", "TypeScript", "C", "C++", "C#", "Go", "Rust", "Kotlin",
    "Swift", "MATLAB", "Julia", "Scala", "PHP", "Ruby", "Bash", "HTML", "CSS", "React", "Angular", "Vue",
    "Node.js", "Django", "Flask", "FastAPI", "Spring", ".NET", "Git", "Docker", "Kubernetes", "Linux",
    "AWS", "Azure", "GCP", "Terraform", "CI/CD", "REST", "GraphQL", "PostgreSQL", "MySQL", "MongoDB",
    "Spark", "Hadoop", "Kafka", "Airflow", "dbt", "Snowflake", "Databricks", "Tableau", "Power BI",
    "Excel", "VBA", "Looker", "pandas", "NumPy", "scikit-learn", "PyTorch", "TensorFlow", "Keras",
    "machine learning", "deep learning", "data science", "data analysis", "data analytics",
    "statistics", "NLP", "computer vision", "LLM", "generative AI", "reinforcement learning",
    "time series", "A/B testing", "ETL", "data engineering", "MLOps", "big data", "optimization",
    "signal processing", "image processing", "embedded", "FPGA", "Simulink", "LabVIEW", "ROS",
    "robotics", "control systems", "cybersecurity", "networking", "cloud", "microservices",
    # engineering and science
    "CAD", "SolidWorks", "AutoCAD", "CATIA", "ANSYS", "COMSOL", "finite element", "FEM", "CFD",
    "PLC", "electronics", "PCB", "mechanical design", "manufacturing", "lean", "six sigma",
    "quality assurance", "quality control", "ISO 13485", "GMP", "GLP", "regulatory affairs", "MDR",
    "FDA", "clinical trials", "biostatistics", "bioinformatics", "genomics", "cell culture", "PCR",
    "biomedical", "medical devices", "pharmacology", "chemistry", "HPLC", "microbiology",
    # business
    "project management", "product management", "Agile", "Scrum", "Jira", "stakeholder management",
    "business analysis", "consulting", "strategy", "market research", "financial modelling",
    "financial modeling", "valuation", "accounting", "audit", "IFRS", "budgeting", "forecasting",
    "supply chain", "procurement", "logistics", "operations", "sales", "business development",
    "account management", "CRM", "Salesforce", "SAP", "marketing", "digital marketing", "SEO", "SEM",
    "Google Analytics", "social media", "content", "copywriting", "branding", "communications",
    "public relations", "UX", "UI", "user research", "Figma", "Adobe", "Photoshop", "Illustrator",
    "InDesign", "graphic design", "video editing", "HR", "recruiting", "talent acquisition",
    "legal", "compliance", "GDPR", "contract", "customer success", "customer service",
    "teaching", "research", "writing", "translation", "public speaking", "negotiation",
]
SKILL_ONLY_CASE = {"R", "C", "Go", "UI", "UX", "HR", "SEO", "SEM", "lean", "content", "legal",
                   "contract", "writing", "research", "strategy", "operations", "cloud", "sales"}
# Job areas: (CV evidence, title words). Areas with no evidence in the CV become field_exclude.
FIELDS = {
    "software/data": (["Python", "Java", "JavaScript", "SQL", "C++", "Go", "machine learning", "data science",
                       "software", "programming", "PyTorch", "TensorFlow", "Kubernetes", "AWS", "MATLAB",
                       "data analysis", "deep learning", "computer vision", "NLP", "statistics"],
                      ["software", "developer", "engineer", "engineering", "data", "AI", "machine learning",
                       "backend", "frontend", "devops", "cloud", "scientist", "IT", "programmer"]),
    "marketing/communication": (["marketing", "digital marketing", "SEO", "social media", "branding",
                                 "communications", "copywriting", "content", "public relations"],
                                ["marketing", "brand", "social media", "communication", "communications",
                                 "content", "PR", "SEO", "advertising", "media"]),
    "finance/accounting": (["financial modelling", "financial modeling", "valuation", "accounting", "audit",
                            "IFRS", "budgeting", "forecasting", "Bloomberg"],
                           ["finance", "financial", "accounting", "accountant", "audit", "tax", "treasury",
                            "controlling", "investment banking", "private equity", "M&A", "analyst"]),
    "sales": (["sales", "business development", "account management", "CRM", "Salesforce"],
              ["sales", "account executive", "account manager", "business development", "commercial"]),
    "HR": (["HR", "recruiting", "talent acquisition"],
           ["HR", "human resources", "recruiter", "recruiting", "talent", "people partner", "payroll"]),
    "legal": (["legal", "contract", "GDPR"], ["legal", "lawyer", "counsel", "paralegal"]),
    "regulatory/quality": (["regulatory affairs", "GMP", "quality assurance", "quality control", "MDR",
                            "ISO 13485", "FDA", "pharmacovigilance"],
                           ["regulatory", "quality", "QA", "QC", "compliance", "pharmacovigilance"]),
    "supply chain/operations": (["supply chain", "procurement", "logistics", "operations"],
                                ["supply chain", "procurement", "purchasing", "logistics", "warehouse",
                                 "buyer", "sourcing"]),
    "design": (["UX", "UI", "Figma", "graphic design", "user research"],
               ["designer", "UX", "UI", "graphic design"]),
}


def field_rules(cv: str) -> tuple[list[str], list[str]]:
    """(field_exclude, field_rescue): title words of areas the CV shows nothing of / does show."""
    have, lack = [], []
    for evidence, words in FIELDS.values():
        hits = sum(_word(cv, e, case=e in SKILL_ONLY_CASE or len(e) <= 2) for e in evidence)
        (have if hits >= 2 else lack).append(words)
    if not have:
        return [], []  # nothing recognised: don't guess
    rescue = sorted({w for ws in have for w in ws}, key=str.lower)
    exclude = sorted({w for ws in lack for w in ws} - set(rescue), key=str.lower)
    return exclude, rescue


LANGUAGES = {
    "English": ["english", "inglese", "inglés", "anglais", "englisch", "inglês"],
    "Italian": ["italian", "italiano", "italien", "italienisch"],
    "Spanish": ["spanish", "spagnolo", "español", "espagnol", "spanisch", "espanhol"],
    "French": ["french", "francese", "francés", "français", "französisch", "francês"],
    "German": ["german", "tedesco", "alemán", "allemand", "deutsch", "alemão"],
    "Portuguese": ["portuguese", "portoghese", "portugués", "portugais", "portugiesisch", "português"],
    "Dutch": ["dutch", "olandese", "neerlandés", "néerlandais", "niederländisch", "nederlands"],
    "Polish": ["polish", "polacco", "polski"],
    "Chinese": ["chinese", "mandarin", "cinese"],
    "Arabic": ["arabic", "arabo"],
    "Russian": ["russian", "russo"],
    "Japanese": ["japanese", "giapponese"],
}
LEVEL_WORDS = r"(native|mother tongue|madrelingua|fluent|fluente|proficient|advanced|intermediate|basic|" \
              r"bilingual|nativo|nativa|[ABC][12]|IELTS|TOEFL|Cambridge|DELF|DELE|Goethe)"
STOP = {
    "en": ["the", "and", "with", "of", "for", "experience", "skills", "education", "university"],
    "it": ["il", "della", "con", "per", "esperienza", "competenze", "formazione", "università", "laurea"],
    "es": ["el", "los", "con", "para", "experiencia", "habilidades", "formación", "universidad"],
    "fr": ["le", "les", "avec", "pour", "expérience", "compétences", "formation", "université"],
    "de": ["der", "die", "und", "mit", "für", "erfahrung", "kenntnisse", "ausbildung", "universität"],
    "pt": ["o", "os", "com", "para", "experiência", "competências", "formação", "universidade"],
}
LANG_NAME = {"en": "English", "it": "Italian", "es": "Spanish", "fr": "French", "de": "German",
             "pt": "Portuguese"}
DEGREE = re.compile(r"\b(M\.?Sc|MSc|M\.?S\.|MEng|Master|Masters|Bachelor|B\.?Sc|BSc|B\.?A\.|BA|BEng|"
                    r"Laurea|Licenciatura|Grado|Diplom|Ph\.?D|Doctorate|Dottorato|University|Università|"
                    r"Universidad|Universität|Université|Universidade|Politecnico|Polytechnic|"
                    r"Institute of Technology|College|School of)\b", re.I)
PRESENT = r"(?:present|current|now|today|to date|till now|ongoing|expected|in corso|attuale|presente|oggi|actual|" \
          r"actualidad|heute|aujourd'hui|atual|attendu|previsto|prevista)"
MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|gen|mag|giu|lug|ago|set|ott|dic|" \
         r"ene|abr|dez|okt|mär|mai|janv|févr|avr|juil|déc)[a-zà-ü]*\.?"
STRONG_DEGREE = re.compile(r"master|msc|m\.sc|meng|laurea|bachelor|bsc|b\.sc|ph\.?d|degree|grado|"
                           r"licenciatura|diplom|doctorate|dottorato", re.I)
RANGE = re.compile(rf"(?:{MONTHS}\s*|\d{{1,2}}[/.])?((?:19|20)\d\d)\s*(?:-|–|—|to|a|al|bis|à|until)\s*"
                   rf"(?:{MONTHS}\s*|\d{{1,2}}[/.])?((?:19|20)\d\d|{PRESENT})", re.I)


def _word(text: str, w: str, case: bool = False) -> int:
    flags = 0 if case else re.I
    return len(re.findall(rf"(?<![A-Za-z0-9+#.]){re.escape(w)}(?![A-Za-z0-9+#])", text, flags))


def detect_language(text: str) -> str:
    words = re.findall(r"[a-zà-ÿ']+", text.lower())
    counts = {l: sum(words.count(w) for w in ws) for l, ws in STOP.items()}
    return max(counts, key=counts.get) if words else "en"


def _name(lines: list[str]) -> str:
    bad = re.compile(r"curriculum|resume|résumé|\bcv\b|vitae|profile|profilo|contact|@|\d|http|www", re.I)
    for l in lines[:8]:
        l = re.sub(r"\s+", " ", l).strip(" |•·-#*_")
        parts = l.split(" ")
        if 2 <= len(parts) <= 4 and not bad.search(l) and \
                all(re.fullmatch(r"[A-ZÀ-ÝÆØÅ][A-Za-zÀ-ÿ'’\-]+|[A-ZÀ-Ý]\.?", p) for p in parts):
            return " ".join(p if not p.isupper() or len(p) <= 2 else p.capitalize() for p in parts)
    return ""


def _location(lines: list[str], text: str) -> tuple[str, str]:
    """(display location, country) from the header lines, else the first country mentioned."""
    head = "\n".join(lines[:15])
    hits = []  # the earliest place named in the header is where the person lives
    for country, words in presets.COUNTRIES.items():
        for w in [country] + words:
            if len(w) <= 3:
                continue  # codes are too ambiguous in a CV
            m = re.search(rf"([A-ZÀ-Ý][\w'’ .-]{{1,30}},\s*)?(?<![\w]){re.escape(w)}(?![\w])", head)
            if m:
                hits.append((m.start() + len(m.group(1) or ""), m, w, country))
    if hits:
        _, m, w, country = min(hits, key=lambda h: h[0])
        city = (m.group(1) or "").strip(" ,")
        city = re.split(r"[|•·]", city)[-1].strip()
        if city and city.lower() not in (w.lower(), country.lower()) and len(city.split()) <= 3:
            return f"{city}, {country}", country
        return (country if w == country else f"{w}, {country}"), country
    for country in presets.COUNTRIES:
        if _word(text, country):
            return "", country
    return "", ""


def _level(lines: list[str]) -> tuple[str, int, str]:
    """(level, years of work experience, degree line) from the dates around degrees and jobs."""
    this_year = date.today().year
    studying, degree_line, edu_idx = False, "", set()
    for i, l in enumerate(lines):
        if DEGREE.search(l):
            window = " ".join(lines[max(0, i - 1):i + 3])
            edu_idx.update(range(max(0, i - 1), i + 3))
            if not degree_line and STRONG_DEGREE.search(l):
                degree_line = l.strip()
            for m in RANGE.finditer(window):
                end = m.group(2)
                if not end[:2].isdigit() or int(end) >= this_year + (date.today().month >= 9):
                    studying = True
                    if STRONG_DEGREE.search(l):
                        degree_line = l.strip()
            if re.search(rf"{PRESENT}", window, re.I) and re.search(r"expected|in corso|previst|attendu",
                                                                   window, re.I):
                studying = True
    years: set[int] = set()
    for i, l in enumerate(lines):
        if i in edu_idx:
            continue
        for m in RANGE.finditer(l):
            start = int(m.group(1))
            end = this_year if not m.group(2)[:2].isdigit() else int(m.group(2))
            if 1970 < start <= end <= this_year:
                years.update(range(start, end))
    exp = len(years)
    degree_line = re.sub(r"\s+", " ", re.sub(r"[*_#]", "", degree_line)).strip(" .,")[:140]
    if studying:
        return "internship", exp, degree_line
    return ("experienced" if exp >= 3 else "graduate"), exp, degree_line


def heuristics(cv: str) -> dict:
    lines = [l.strip() for l in cv.splitlines() if l.strip()]
    email = re.search(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", cv)
    phone = None
    for m in re.finditer(r"(\+?\d[\d ()./-]{7,}\d)", cv):
        digits = re.sub(r"\D", "", m.group(1))
        if 9 <= len(digits) <= 15 and not re.fullmatch(r"(19|20)\d\d\s*[-–]\s*(19|20)\d\d", m.group(1).strip()):
            phone = m.group(1).strip()
            break
    linkedin = re.search(r"(?:https?://)?(?:[a-z]{2,3}\.)?linkedin\.com/in/[\w%-]+/?", cv, re.I)
    location, country = _location(lines, cv)
    level, years, degree = _level(lines)
    found = []
    for s in SKILLS:
        n = _word(cv, s, case=s in SKILL_ONLY_CASE or len(s) <= 2)
        if n:
            found.append((n, s))
    found.sort(key=lambda x: -x[0])
    skills = [s for _, s in found][:30]
    langs = []
    for name, words in LANGUAGES.items():
        for w in words:
            if re.search(rf"\b{re.escape(w)}\b[^\n]{{0,40}}{LEVEL_WORDS}|{LEVEL_WORDS}[^\n]{{0,15}}\b{re.escape(w)}\b",
                         cv, re.I):
                langs.append(name)
                break
    field_exclude, field_rescue = field_rules(cv)
    cv_lang = detect_language(cv)
    if LANG_NAME[cv_lang] not in langs:
        langs.insert(0, LANG_NAME[cv_lang])
    seniority = {"internship": f"Student ({degree})" if degree else "Student seeking internships",
                 "graduate": f"Recent graduate ({degree})" if degree else "Early-career",
                 "experienced": f"About {years} years of experience"}[level]
    return {
        "name": _name(lines), "email": email.group(0) if email else "", "phone": phone or "",
        "linkedin": linkedin.group(0) if linkedin else "", "location": location,
        "level": level, "years_experience": years, "countries": [country] if country else [],
        "preferred_locations": [location.split(",")[0]] if location else [],
        "priority_keywords": skills, "languages": langs, "cv_language": cv_lang,
        "seniority": seniority, "target_roles": [], "field_exclude": field_exclude, "field_rescue": field_rescue,
        "availability": "", "work_authorization": "",
    }


# ------------------------------------------------------------------ model
PROFILE_SYSTEM = """You set up a job-search tool for the person whose CV you are given.
Read the CV and propose search settings. Use only what the CV says or clearly implies; never invent.
Unknown values: empty string or empty list. Reply with ONLY a JSON object:
{"name": "", "email": "", "phone": "", "location": "<City, Country of residence>", "linkedin": "",
 "level": "internship" | "graduate" | "experienced",
   (internship = currently a student; graduate = finished studies, under ~3 years of work;
    experienced = 3+ years of work)
 "years_experience": <int>,
 "countries": ["<countries where they would plausibly work: residence, study, citizenship; add 'Europe' if they are mobile within Europe>"],
 "preferred_locations": ["<the cities/regions they most likely prefer>"],
 "target_roles": ["<3-5 short descriptions of the roles this CV is a strong fit for>"],
 "priority_keywords": ["<15-30 skills, tools and domain words from the CV that should appear in good postings>"],
 "field_exclude": ["<10-25 single words for job areas clearly outside this person's profile (e.g. for an engineer: sales, HR, accounting, legal)>"],
 "field_rescue": ["<words that keep a title even if it has an excluded word, e.g. data, software, engineer>"],
 "seniority": "<one line: degree/university/year or years of experience>",
 "availability": "<if the CV says when they can start, else empty>",
 "work_authorization": "<only if stated or obvious from citizenship, else empty>",
 "languages": ["<Language (level)>"],
 "letter_language": "<the language cover letters should be written in, e.g. English>"}"""


def model_profile(llm, cv: str) -> dict:
    from .llm import parse_json
    out = parse_json(llm.complete([{"type": "text", "text": PROFILE_SYSTEM}],
                                  f"<cv>\n{cv[:20000]}\n</cv>", max_tokens=1500))
    return out if isinstance(out, dict) else {}


def merge(rules: dict, model: dict) -> dict:
    out = dict(rules)
    for k, v in (model or {}).items():
        if v in (None, "", [], {}):
            continue
        if k in ("email",) and rules.get(k):
            continue  # exact text from the CV beats the model's copy
        if k == "level":
            v = presets.normalise_level(v) or rules["level"]
        if k == "years_experience":
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
        if isinstance(rules.get(k), list) and not isinstance(v, list):
            v = [v]
        out[k] = v
    return out


# ------------------------------------------------------------------ writing the profile
def _y(v) -> str:
    """A YAML value on one line (JSON is valid YAML)."""
    return json.dumps(v, ensure_ascii=False)


def render_config(p: dict, cv_file: str) -> str:
    lvl = p["level"]
    letters_lang = p.get("letter_language") or LANG_NAME.get(p.get("cv_language", "en"), "English")
    if letters_lang.lower().startswith("english"):
        lang_rule = "Write in English, even when the job posting is in another language."
    else:
        lang_rule = (f"Write in {letters_lang} for postings in {letters_lang}; "
                     "otherwise write in English.")
    roles = p.get("target_roles") or []
    roles_yaml = "\n".join(f"    - {_y(r)}" for r in roles) or \
        '    - "TODO: describe the roles you want, e.g. Data analyst in healthcare"'
    return f"""# Profile created from {cv_file} on {date.today().isoformat()} by `autoapplier init`.
# Everything below is a guess from the CV: check it, especially preferences. Paths are relative to this file.

profile:
  name: {_y(p.get("name", ""))}
  email: {_y(p.get("email", ""))}
  phone: {_y(p.get("phone", ""))}
  location: {_y(p.get("location", ""))}
  linkedin: {_y(p.get("linkedin", ""))}
  cv_path: {_y(cv_file)}
  # Extra material for scoring and letters (.md, .txt, .pdf): facts not in the CV, transcript ...
  context_files:
    - "context/*.md"
    - "context/*.txt"
    - "context/*.pdf"

preferences:
  # internship | graduate | experienced: decides which job titles are kept (see autoapplier/presets.py).
  # To fine-tune, set title_include / title_exclude lists here; they replace the defaults.
  level: {_y(lvl)}
  # Countries to search ("Europe" = all European countries). Delete to accept any location.
  countries: {_y(p.get("countries") or [])}
  preferred_locations: {_y(p.get("preferred_locations") or [])}   # ranked first
  allow_remote: true
  allow_unknown_location: false
  # Job areas to drop, unless the title also contains a word from field_rescue.
  field_exclude: {_y(p.get("field_exclude") or [])}
  field_rescue: {_y(p.get("field_rescue") or [])}
  description_exclude: []
  # Postings mentioning these are scored first.
  priority_keywords: {_y(p.get("priority_keywords") or [])}

  # Given to the model with the CV when scoring
  target_roles:
{roles_yaml}
  seniority: {_y(p.get("seniority", ""))}
  availability: {_y(p.get("availability", ""))}
  work_authorization: {_y(p.get("work_authorization", ""))}
  languages: {_y(p.get("languages") or [])}
  notes: ""
  min_score: 70

crawl:
  delay_seconds: 0.5
  # Remember postings that were filtered out, scored below min_score or marked Not interested,
  # and skip them when they come back, even under a new id. `forget` clears the memory.
  remember_discarded: true
  # search_terms: words used by Workday/SmartRecruiters searches (default depends on level)

llm:
  provider: "anthropic"          # key in the ANTHROPIC_API_KEY environment variable
  score_model: "claude-haiku-5-5"
  letter_model: "claude-haiku-5-5"
  # Hugging Face instead (key in HF_TOKEN):
  #   provider: "huggingface"
  #   score_model: "openai/gpt-oss-120b:cheapest"
  #   letter_model: "openai/gpt-oss-120b:cheapest"
  concurrency: 1
  max_jobs_per_run: 80
  # Optional: a second provider that takes over automatically when the first runs out of credit.
  # fallback:
  #   provider: "huggingface"
  #   score_model: "openai/gpt-oss-120b:cheapest"
  #   letter_model: "openai/gpt-oss-120b:cheapest"

letters:
  length: "250-350 words, 3-4 short paragraphs"
  language: {_y(lang_rule)}
  extra_instructions: ""
  # Your own past cover letters (text or Markdown), used as a model for tone and structure
  example_letters:
    - "context/example_letters/*.md"
    - "context/example_letters/*.txt"
  latex: false                   # true: also write each letter as .tex for Overleaf

data_dir: "data"
companies_file: "companies.yaml"

tracker:
  language: "en"                 # en | it
  format: "xlsx"                 # or csv
"""


STARTER_COMPANIES = """# Companies to crawl. Only `name` is required: `python -m autoapplier resolve` looks for the
# careers page of every company without a url. Supported job boards: Workday, Greenhouse, Lever, Ashby,
# SmartRecruiters, Personio, Recruitee, Workable, Phenom, Amazon, and most plain careers pages.
#
# - name: Spotify
#   url: https://jobs.lever.co/spotify
# - name: Siemens Healthineers
#   website: https://www.siemens-healthineers.com      # helps resolve find the board
# - name: Some Company
#   fit: A          # optional: your own priority (A first); `--fit A` crawls only these
#
# You can also import a list: python -m autoapplier companies-import my_list.csv  (columns: name, url)
"""

TEMPLATE_MARK = "<!-- template: ignored until you delete this line -->"
ABOUT_ME = TEMPLATE_MARK + """
# About me (facts not in the CV)

Everything here is given to the model with the CV, for scoring and for cover letters.
Only write things that are true; the letters will use them.

- Availability:
- Where I'd like to work:
- Work authorisation / citizenship:
- Projects or results worth mentioning:
- Anything to avoid:
"""


def create_profile(cv_path: str, name: str | None = None, root: str = "profiles", llm=None,
                   companies: list[str] | None = None, force: bool = False) -> tuple[Path, dict]:
    from .cv import load_cv
    src = Path(cv_path).expanduser()
    cv = load_cv(str(src))
    info = heuristics(cv)
    used_model = False
    if llm is not None:
        try:
            info = merge(info, model_profile(llm, cv))
            used_model = True
        except Exception as e:  # no credit, bad key ...: the rules are still a usable start
            print(f"  The model could not read the CV ({str(e)[:160]}); using simple rules instead.")
    info["_model"] = used_model
    import unicodedata
    raw = unicodedata.normalize("NFKD", name or info.get("name") or src.stem).encode("ascii", "ignore").decode()
    pname = slug(raw, 40)
    folder = Path(root) / pname
    if (folder / "config.yaml").exists() and not force:
        raise FileExistsError(f"{folder} already exists; use --force to overwrite its config, "
                              f"or --name to make another profile.")
    (folder / "context" / "example_letters").mkdir(parents=True, exist_ok=True)
    (folder / "data").mkdir(exist_ok=True)
    dest = folder / src.name
    if src.resolve() != dest.resolve():
        shutil.copy2(src, dest)
    (folder / "config.yaml").write_text(render_config(info, src.name), encoding="utf-8")
    about = folder / "context" / "about_me.md"
    if not about.exists():
        about.write_text(ABOUT_ME, encoding="utf-8")
    comp = folder / "companies.yaml"
    if companies:
        import_companies([Path(c) for c in companies], comp)
    elif not comp.exists():
        comp.write_text(STARTER_COMPANIES, encoding="utf-8")
    return folder, info


def import_companies(files: list[Path], dest: Path) -> tuple[int, int]:
    """Append companies from yaml/csv/xlsx files to dest (yaml), skipping names already there."""
    import yaml
    from .cli import load_companies
    have = []
    header = ""
    if dest.exists():
        text = dest.read_text(encoding="utf-8")
        have = yaml.safe_load(text) or []
        header = "".join(l for l in text.splitlines(True) if l.startswith("#")) if not have else ""
    names = {c["name"].strip().lower() for c in have}
    added = 0
    for f in files:
        for c in load_companies(f):
            if c["name"].strip().lower() not in names:
                have.append(c)
                names.add(c["name"].strip().lower())
                added += 1
    dest.write_text(header + yaml.safe_dump(have, sort_keys=False, allow_unicode=True, width=120),
                    encoding="utf-8")
    return added, len(have)
