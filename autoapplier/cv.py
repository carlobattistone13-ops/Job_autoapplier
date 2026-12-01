from pathlib import Path


def load_cv(path: str) -> str:
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"CV not found: {p}")
    suf = p.suffix.lower()
    if suf == ".pdf":
        from pypdf import PdfReader
        text = "\n".join((pg.extract_text() or "") for pg in PdfReader(str(p)).pages)
    elif suf == ".docx":
        text = docx_text(p)
    else:
        text = p.read_text(encoding="utf-8", errors="ignore")
    text = text.strip()
    if len(text) < 200:
        raise ValueError(f"Extracted only {len(text)} chars from {p}; is it a scanned PDF? "
                         "Save a .txt or .md copy of your CV and point cv_path at that.")
    return text


def docx_text(p: Path) -> str:
    """Text of a .docx without extra packages (python-docx needs lxml, which some PCs block)."""
    import html
    import re
    import zipfile
    with zipfile.ZipFile(p) as z:
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
    xml = re.sub(r"<w:tab/>|<w:tab [^>]*/>", "\t", xml)
    xml = re.sub(r"<w:br[^>]*/>|</w:p>", "\n", xml)
    xml = re.sub(r"</w:tc>", " | ", xml)
    text = html.unescape(re.sub(r"<[^>]+>", "", xml))
    return re.sub(r"[ \t]*\|\s*\n", "\n", text)
