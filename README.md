# autoapplier

Give it your CV and a list of companies. It searches their careers sites, keeps the postings that fit
you, scores each one against your CV with a language model, drafts a cover letter for the best matches,
and keeps an Excel tracker of where you have applied.

```
your CV ─► init ─► profile (preferences guessed from the CV, editable)
companies ─► crawl ─► free filters (level, field, location) ─► model scores vs CV ─► cover letters ─► report + tracker
```

It does **not** submit applications: you read every letter and apply yourself. LinkedIn is not included
(its terms forbid automation).

## 1. Install (once)

Python 3.10+. In a terminal opened in this folder:

```bash
python -m venv .venv
# Windows
.venv\Scripts\python.exe -m pip install --no-deps -r requirements.txt
# macOS / Linux
.venv/bin/python -m pip install --no-deps -r requirements.txt
```

Then, on Windows, double-click `run_autoapplier.bat` for each run (see step 5).

Every package is pure Python, so this also works on locked-down Windows PCs that block unsigned DLLs
(Smart App Control / Device Guard). Below, `python` means `.venv\Scripts\python.exe` (Windows) or
`.venv/bin/python`; no need to "activate" the environment.

## 2. Create your profile from your CV

```bash
python -m autoapplier init --cv path/to/your_cv.pdf
```

The CV can be `.pdf`, `.docx`, `.txt` or `.md`. This creates `profiles/<your-name>/`:

```
profiles/your-name/
  config.yaml        preferences guessed from your CV: check them
  your_cv.pdf        a copy of the CV
  companies.yaml     the companies to search
  context/           about_me.md (facts not in the CV), transcript, past cover letters
  data/              database, tracker, letters, report (filled by the runs)
```

What `init` works out from the CV:

| Setting | Example | Effect |
|---|---|---|
| `level` | `internship` / `graduate` / `experienced` | which job titles are kept (interns don't see senior roles, and vice versa) |
| `countries`, `preferred_locations` | `["Spain"]`, `["Madrid"]` | jobs elsewhere are dropped; preferred places are scored first |
| `field_exclude` / `field_rescue` | sales, HR, legal ... / data, software ... | job areas unrelated to your CV are dropped for free |
| `priority_keywords` | your skills and tools | postings mentioning them are scored first |
| `target_roles`, `seniority`, `languages` | | given to the model when scoring |

With a model key set (step 3) `init` asks the model to read the CV, which also fills in target roles
and a better field filter; without one it uses simple rules. Either way, **open `config.yaml` and
correct anything wrong** (e.g. add `"Europe"` to `countries` if you would move). To redo it later:
`init --cv ... --force`.

Write anything worth knowing that is not in the CV in `context/about_me.md` (availability, projects,
work permit) and delete its first line. Put a transcript (`.md`, `.txt`, `.pdf`) in `context/` and your own
past cover letters in `context/example_letters/`: letters will follow their tone and structure.

Several people can use the same installation: each `init` makes a separate profile with its own data.
With more than one profile, choose with `-p`: `python -m autoapplier -p anna-kowalczyk run`.

Try it first with the invented CVs in `examples/cvs/`.

## 3. Model key

Scoring and letters need a language model. Without a key the program still searches and filters
(free), and tells you how many jobs wait to be scored.

**Claude (default).** Claude Haiku is cheap: a run of 80 jobs costs a few cents. Buy credits at
platform.claude.com, create an API key, then store it once:

```bash
setx ANTHROPIC_API_KEY "sk-ant-..."      # Windows (reopen the terminal afterwards)
export ANTHROPIC_API_KEY="sk-ant-..."    # macOS / Linux (add it to ~/.zshrc or ~/.bashrc)
```

**Hugging Face.** Create a token at huggingface.co → Settings → Access Tokens, with the permission
*Make calls to Inference Providers*, then:

```bash
setx HF_TOKEN "hf_..."                   # Windows
export HF_TOKEN="hf_..."                 # macOS / Linux
```

and in your `config.yaml`:

```yaml
llm:
  provider: "huggingface"
  score_model: "openai/gpt-oss-120b:cheapest"
  letter_model: "openai/gpt-oss-120b:cheapest"
```

Free Hugging Face accounts get only $0.10 of credit a month: enough for a short test (`--limit 10`),
not for regular use. PRO accounts get $2 a month and can pay for more.

**Others.** Ollama on your own computer (`provider: "ollama"`, no key, needs a strong PC), or Claude
on Azure (`foundry_resource` and `ANTHROPIC_FOUNDRY_API_KEY`).

### When the credit runs out

Nothing is lost. Every score and letter is saved as soon as it is made; the run stops at the first
"no credit" answer (Hugging Face, Claude and Azure each say it differently: all are recognised) and
prints how many jobs are still waiting. When you have credit again:

```bash
python -m autoapplier resume     # or double-click resume_autoapplier.bat
```

`resume` does not search again: it scores the jobs still waiting, writes their letters and rebuilds
the report. `python -m autoapplier stats` shows how many are waiting.

To keep going without stopping, add a second provider in `config.yaml`; it takes over automatically
the moment the first one runs out (and is also used if the first has no key):

```yaml
llm:
  provider: "huggingface"
  score_model: "openai/gpt-oss-120b:cheapest"
  letter_model: "openai/gpt-oss-120b:cheapest"
  fallback:
    provider: "anthropic"
    score_model: "claude-haiku-5-5"
    letter_model: "claude-haiku-5-5"
```

## 4. Add companies

Edit `profiles/<you>/companies.yaml`, or import a list (CSV or Excel with a `name` column, `url` optional):

```bash
python -m autoapplier companies-import my_companies.xlsx
python -m autoapplier resolve        # finds the careers page of companies without a url
python -m autoapplier missing        # those it could not find: add the link by hand
```

`companies/healthcare_pharma_tech_europe.yaml` is a ready list of 532 European healthcare, pharma,
medtech and tech companies (69 with careers links; its `fit` grades and notes reflect one biomedical-engineering student's priorities): `init --cv ... --companies companies/healthcare_pharma_tech_europe.yaml`.

Supported career sites: Workday, Greenhouse, Lever, Ashby, SmartRecruiters, Personio, Recruitee,
Workable, Phenom, Amazon Jobs, and plain careers pages (embedded job boards are detected automatically).
`python -m autoapplier detect <url>` shows which crawler a link will use.

## 5. Run

On Windows the easiest way is to double-click **`run_autoapplier.bat`** (search, score, letters,
report) or **`resume_autoapplier.bat`** (continue after the credit ran out). Each keeps what it printed
in `run_log.txt` / `resume_log.txt`. Edit the `set OPTIONS=` line inside to add options such as
`--fit A` or `--limit 20`, and `set PROFILE=` if you have several profiles.

From a terminal:

```bash
python -m autoapplier crawl          # free: fetch postings, no model used
python -m autoapplier match --limit 3
python -m autoapplier letters --min-score 0
python -m autoapplier report --open  # check the scores and letters make sense
python -m autoapplier run --open     # from then on: everything in one go
```

Re-running is incremental: only new postings are scored, postings that disappear are marked closed,
and the same posting in several cities is scored once. At most `llm.max_jobs_per_run` jobs are scored per
run, most relevant first.

| Command | What it does |
|---|---|
| `resume` | continue after the credit ran out: score what is waiting, letters, report |
| `forget` | clear the memory of discarded postings (`--filters`, `--scores`, `--mine` for one kind) |
| `list` / `list --new` | best matches in the terminal, with their ids (`--new`: only not seen yet) |
| `seen` | mark all current best matches as seen (or `seen <id> ...`, `mark unseen <id>`) |
| `applied` | the applications you have recorded |
| `tracker` | rewrite the tracker now (e.g. if it was open in Excel during a run) |
| `mark applied <id>` | same as the tracker, from the terminal (also `skipped`, `interview`, `rejected`) |
| `stats` | counts per stage and per company |
| `letters --redo` / `match --rescore` | rewrite letters / scores after changing settings or model |
| `profiles` | list profiles |

### Discarded postings are remembered

Each run lists every company's board (that is how new postings are found), but postings discarded
before are not opened, filtered or scored again, so they cost no time and no credit. A posting is
remembered when it is:

| Discarded because | Skipped again while |
|---|---|
| the free filters rejected it | the filters in `config.yaml` are unchanged (change them and those postings are checked again) |
| the model scored it below `min_score` | `min_score` is still above its score |
| you marked it *Not interested* or *Rejected* | always (set it back to *New* to undo) |

It is recognised by company and title (plus location for filtered ones), so a posting that the site
takes down and republishes under a new id, or with "(m/f/d)" added, is still skipped: the crawl says
how many (`12 new (3 of them discarded before)`). `stats` shows the memory's size; `forget` clears it,
and `crawl: remember_discarded: false` in `config.yaml` turns it off. The first run after updating
fills the memory from what earlier runs had already discarded.

## 6. Track your applications

`data/applications.xlsx` lists every job that passed the filters. Fill in the four yellow columns:
**Status** (New, To apply, Applied, Interview, Offer, Rejected, Not interested), **Seen**, **Applied on**
and **Notes**. Every command reads the file first and rewrites it at the end, so:

- **Seen = Yes** marks a job you have already looked at. Jobs not seen yet come first in the tracker
  and in `list`, and carry a green **NEW** tag in the report (which can also show only those). So after
  each run the new top matches stand out from the ones you already went through. From the terminal:
  `python -m autoapplier seen` marks all current top matches as seen at once;
- jobs marked *Applied*, *Interview*, *Offer*, *Rejected* or *Not interested* never get another letter;
- an application made elsewhere (e-mail, LinkedIn) can be added as a row with Status, Company and Role;
- sort and filter freely, but don't edit the ID column, and close the file before running a command.

Everything is also kept in `data/jobs.db`, so nothing is lost if the file is deleted or open.
`tracker: language: it` gives Italian columns; `tracker: format: csv` a CSV file.

## Output

```
data/report.html          ranked matches with strengths, gaps, links, filters
data/letters/*.md         cover letters; *.tex too with `letters: latex: true` (Overleaf)
data/applications.xlsx    your applications tracker
run_log.txt, resume_log.txt   what the last run printed (Windows launchers)
data/jobs.db              everything (SQLite)
```

Letters only use facts from your CV and context files, but **always read and edit a letter before
sending it**.

## Privacy

Your profile folder (CV, letters, tracker, database) stays on your computer: `profiles/` is ignored by
git, so it is never committed. The CV and job postings are sent to the model provider you configure.

## Development

```bash
python -m pip install pytest
python -m pytest -q
```

Optional: `requirements-optional.txt` (Playwright, for careers pages that need JavaScript; compiled, so it
may be blocked on locked-down PCs).

Be a good citizen: the crawler uses public job-board endpoints with a delay between requests. Keep
`crawl.delay_seconds` ≥ 0.5 and don't run it more than a few times a day.
