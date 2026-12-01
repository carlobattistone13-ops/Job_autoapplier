"""Extra candidate context (transcript, facts) and example letters, loaded from files in config."""
from __future__ import annotations

import glob
from pathlib import Path


def _read(p: Path) -> str:
    if p.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        return "\n".join((pg.extract_text() or "") for pg in PdfReader(str(p)).pages)
    return p.read_text(encoding="utf-8", errors="ignore")


def load_files(patterns: list[str] | None, base: str) -> list[tuple[str, str]]:
    """Return [(filename, text)] for every file matching the patterns (relative to base)."""
    out = []
    for pat in patterns or []:
        full = str(Path(base) / pat) if not Path(pat).is_absolute() else pat
        matches = sorted(glob.glob(full))
        if not matches and glob.has_magic(pat):
            continue  # an empty folder is fine (e.g. no example letters yet)
        for m in matches or [full]:
            p = Path(m)
            if not p.exists():
                raise FileNotFoundError(f"Context file not found: {p}")
            text = _read(p).strip()
            if text.startswith("<!-- template"):
                continue  # untouched template from `init`
            if text:
                out.append((p.name, text))
    return out


def as_block(files: list[tuple[str, str]], tag: str) -> str:
    return "".join(f"\n<{tag} file=\"{name}\">\n{text}\n</{tag}>\n" for name, text in files)
