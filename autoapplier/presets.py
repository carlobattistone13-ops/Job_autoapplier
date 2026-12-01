"""Defaults that depend on what kind of job the user wants (preferences.level).

A profile only needs `level`; any list set explicitly in config.yaml wins over these.
"""
from __future__ import annotations

INTERNSHIP_WORDS = [
    "intern", "interns", "internship", "internships", "trainee", "traineeship", "thesis",
    "working student", "student", "placement", "co-op", "apprentice", "apprenticeship",
    "summer analyst", "summer associate",
    # other European languages
    "stage", "stagista", "stagiaire", "tirocinio", "tirocinante", "tesi", "alternance", "alternant",
    "werkstudent", "praktikum", "praktikant", "praktikantin", "abschlussarbeit", "masterarbeit",
    "estágio", "estagio", "estagiário", "prácticas", "practicas", "becario", "beca", "stagiair",
    "afstudeer", "praktik", "praktyka", "staż",
]
GRADUATE_WORDS = ["graduate", "junior", "entry level", "entry-level", "associate", "trainee",
                  "early career", "new grad", "graduate programme", "graduate program", "jr"]
SENIOR_WORDS = ["senior", "sr", "lead", "principal", "staff", "head of", "director", "vp",
                "vice president", "chief"]

LEVELS = {
    # students: internship-type titles only, nothing senior
    "internship": {
        "title_include": INTERNSHIP_WORDS,
        "title_exclude": SENIOR_WORDS + ["manager", "phd", "postdoc", "post-doc", "high school", "mba"],
        "search_terms": ["intern", "internship", "trainee", "thesis", "working student"],
    },
    # recent graduates: anything not senior and not an internship
    "graduate": {
        "title_include": [],
        "title_exclude": SENIOR_WORDS + ["intern", "internship", "working student", "werkstudent",
                                         "praktikum", "thesis", "phd", "postdoc"],
        "search_terms": ["graduate", "junior", "entry level", "associate"],
    },
    # experienced: anything except internships and C-level
    "experienced": {
        "title_include": [],
        "title_exclude": ["intern", "internship", "working student", "werkstudent", "praktikum",
                          "thesis", "apprentice", "trainee", "graduate", "chief", "vp", "vice president"],
        "search_terms": [],
    },
}
LEVEL_ALIASES = {"intern": "internship", "student": "internship", "stage": "internship",
                 "junior": "graduate", "entry": "graduate", "entry-level": "graduate",
                 "senior": "experienced", "mid": "experienced", "professional": "experienced"}

# Country -> words that identify it (matching ignores case, so no codes that are also words: US, CAN, NOR)
COUNTRIES = {
    "Austria": ["Austria", "Österreich", "AUT", "Vienna", "Wien"],
    "Belgium": ["Belgium", "Belgique", "België", "BEL", "Brussels", "Bruxelles"],
    "Czechia": ["Czech", "Czechia", "CZE", "Prague", "Praha"],
    "Denmark": ["Denmark", "Danmark", "DNK", "Copenhagen", "København"],
    "Finland": ["Finland", "Suomi", "Helsinki"],
    "France": ["France", "FRA", "Paris", "Lyon"],
    "Germany": ["Germany", "Deutschland", "DEU", "Berlin", "Munich", "München", "Hamburg", "Frankfurt"],
    "Greece": ["Greece", "GRC", "Athens"],
    "Hungary": ["Hungary", "HUN", "Budapest"],
    "Ireland": ["Ireland", "IRL", "Dublin"],
    "Italy": ["Italy", "Italia", "ITA", "Milan", "Milano", "Rome", "Roma", "Turin", "Torino"],
    "Netherlands": ["Netherlands", "Nederland", "NLD", "Amsterdam", "Rotterdam", "Eindhoven"],
    "Norway": ["Norway", "Norge", "Oslo"],
    "Poland": ["Poland", "Polska", "POL", "Warsaw", "Warszawa", "Kraków", "Krakow"],
    "Portugal": ["Portugal", "PRT", "Lisbon", "Lisboa", "Porto"],
    "Romania": ["Romania", "ROU", "Bucharest"],
    "Spain": ["Spain", "España", "ESP", "Madrid", "Barcelona"],
    "Sweden": ["Sweden", "Sverige", "SWE", "Stockholm"],
    "Switzerland": ["Switzerland", "Schweiz", "Suisse", "CHE", "Zurich", "Zürich", "Geneva", "Basel"],
    "United Kingdom": ["United Kingdom", "UK", "GBR", "England", "Scotland", "London"],
    "United States": ["United States", "USA", "New York", "San Francisco", "Boston", "Seattle"],
    "Canada": ["Canada", "Toronto", "Montreal", "Vancouver"],
}
EUROPE = [c for c in COUNTRIES if c not in ("United States", "Canada")]


def normalise_level(level: str | None) -> str | None:
    if not level:
        return None
    l = str(level).strip().lower()
    return LEVEL_ALIASES.get(l, l if l in LEVELS else "experienced")


def location_words(countries: list[str]) -> list[str]:
    """['Italy', 'Europe'] -> every word that identifies those places in job locations."""
    out: list[str] = []
    for c in countries or []:
        if str(c).strip().lower() in ("europe", "eu", "emea"):
            out += ["Europe", "EMEA"]
            for e in EUROPE:
                out += COUNTRIES[e]
            continue
        out += COUNTRIES.get(c, [c])
    seen, res = set(), []
    for w in out:
        if w.lower() not in seen:
            seen.add(w.lower())
            res.append(w)
    return res


def apply(cfg: dict) -> dict:
    """Fill preferences/crawl defaults from preferences.level and preferences.countries."""
    prefs = cfg.setdefault("preferences", {})
    level = normalise_level(prefs.get("level"))
    crawl = cfg.setdefault("crawl", {})
    if level:  # no level: no title rules beyond what config.yaml lists
        prefs["level"] = level
        for key in ("title_include", "title_exclude"):
            if prefs.get(key) is None:
                prefs[key] = list(LEVELS[level][key])
        if crawl.get("search_terms") is None:
            crawl["search_terms"] = list(LEVELS[level]["search_terms"])
    if prefs.get("locations") is None and prefs.get("countries"):
        prefs["locations"] = location_words(prefs["countries"])
    if prefs.get("preferred_locations") and not isinstance(prefs["preferred_locations"], list):
        prefs["preferred_locations"] = [prefs["preferred_locations"]]
    return cfg
