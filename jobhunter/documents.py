"""Render the tailored CV and cover letter as .docx (and PDF via LibreOffice, if installed).

The layout matches the hand-made CV: Times New Roman, bold section headings with a rule
underneath, bold role titles, italic blue-grey dates, compact bullets, one A4 page.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from .tailor import Tailoring

FONT = "Times New Roman"
DATE_COLOR = RGBColor(0x44, 0x54, 0x6A)


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")[:40] or "job"


class _Writer:
    def __init__(self, body_pt: float, margins_cm: tuple[float, float, float, float]):
        self.doc = Document()
        self.body_pt = body_pt
        section = self.doc.sections[0]
        section.page_width, section.page_height = Cm(21.0), Cm(29.7)
        section.top_margin, section.bottom_margin, section.left_margin, section.right_margin = map(Cm, margins_cm)
        style = self.doc.styles["Normal"]
        style.font.name = FONT
        style.font.size = Pt(body_pt)
        style.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
        fmt = style.paragraph_format
        fmt.space_before = fmt.space_after = Pt(0)
        self._plain_bullets()
        fmt.line_spacing = 1.0
        self.target = self.doc                    # where paragraphs go (the document, or a table cell)

    def para(self, runs, *, before=0.0, after=0.0, align=None, keep_next=False):
        p = self.target.add_paragraph()
        p.paragraph_format.space_before = Pt(before)
        p.paragraph_format.space_after = Pt(after)
        p.paragraph_format.keep_with_next = keep_next
        if align:
            p.alignment = align
        for run in runs:
            text, opts = (run, {}) if isinstance(run, str) else run
            r = p.add_run(text)
            r.font.name = FONT
            r.font.size = Pt(opts.get("size", self.body_pt))
            r.bold = opts.get("bold", False)
            r.italic = opts.get("italic", False)
            if opts.get("color"):
                r.font.color.rgb = opts["color"]
        return p

    def rule_below(self, p, space_pt: int = 1):
        ppr = p._p.get_or_add_pPr()
        bdr = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        for k, v in {"w:val": "single", "w:sz": "6", "w:space": str(space_pt), "w:color": "000000"}.items():
            bottom.set(qn(k), v)
        bdr.append(bottom)
        ppr.append(bdr)

    def heading(self, text: str):
        p = self.para([(text, {"bold": True, "size": self.body_pt + 1.5})], before=5, after=2, keep_next=True)
        self.rule_below(p)

    def _plain_bullets(self) -> None:
        """Word's default bullet is a Symbol-font character that becomes a private-use glyph in the PDF.
        Applicant tracking systems read that as junk, so use a normal "•" in the body font instead."""
        numbering = self.doc.part.numbering_part.element
        for lvl_text in numbering.iter(qn("w:lvlText")):
            if lvl_text.get(qn("w:val")) in ("\uf0b7", "\uf0a7", "o", "\uf0d8"):
                lvl_text.set(qn("w:val"), "•")
        for fonts in numbering.iter(qn("w:rFonts")):
            for attr in ("w:ascii", "w:hAnsi", "w:cs"):
                if fonts.get(qn(attr)) in ("Symbol", "Wingdings", "Courier New"):
                    fonts.set(qn(attr), FONT)

    def bullet(self, text: str, bold: tuple | list = ()):
        """A bullet point; the words in `bold` (skills the ad asks for) are bold, at most 3 per bullet."""
        p = self.doc.add_paragraph(style="List Bullet")
        fmt = p.paragraph_format
        fmt.space_before, fmt.space_after = Pt(0), Pt(0.5)
        fmt.left_indent, fmt.first_line_indent = Cm(0.63), Cm(-0.39)
        for part, strong in bold_parts(text, bold):
            r = p.add_run(part)
            r.font.name, r.font.size = FONT, Pt(self.body_pt)
            r.bold = strong


def bold_parts(text: str, terms, most: int = 3) -> list[tuple[str, bool]]:
    """Split text into (piece, bold) runs: the first `most` different ad skills found are bold."""
    terms = sorted({t for t in terms if t and len(t) > 1}, key=len, reverse=True)
    if not terms:
        return [(text, False)]
    pattern = re.compile(r"(?<![\w-])(" + "|".join(re.escape(t) for t in terms) + r")(?![\w-])", re.I)
    out, pos, seen = [], 0, set()
    for m in pattern.finditer(text):
        key = m.group(1).lower()
        if key in seen or len(seen) >= most:
            continue
        seen.add(key)
        out += [(text[pos:m.start()], False), (m.group(1), True)]
        pos = m.end()
    out.append((text[pos:], False))
    return [(piece, strong) for piece, strong in out if piece]


MAX_BULLETS = 6                                  # per job on the CV (profile.yaml: max_bullets to change)
PHOTO_CM = 2.8                                   # width of the CV photo (German CVs: small, top right)
PHOTO_TYPES = {".jpg", ".jpeg", ".png"}


def photo_path(profile: dict) -> Path | None:
    """Your CV photo, if profile.yaml names one (photo: photo.jpg, a file in the config folder)."""
    from .config import CONFIG_DIR
    raw = (profile.get("personal") or {}).get("photo") or profile.get("photo")
    if not raw:
        return None
    path = Path(str(raw))
    for candidate in (path, CONFIG_DIR / path, CONFIG_DIR / path.name):
        if candidate.is_file() and candidate.suffix.lower() in PHOTO_TYPES:
            return candidate
    return None


def as_text(item) -> str:
    """A profile list entry as one line of text: 'English (Fluent)' from {language: English, level: Fluent},
    'Python' from {name: Python}; plain text stays as it is."""
    if isinstance(item, dict):
        name = next((str(item[k]) for k in ("language", "name", "skill", "title", "label") if item.get(k)), "")
        rest = [str(v) for k, v in item.items() if v not in (None, "") and str(v) != name]
        return f"{name} ({', '.join(rest)})" if name and rest else name or ", ".join(rest)
    return "" if item is None else str(item)


def photo_settings(profile: dict) -> tuple[float, float]:
    """(width in cm, zoom) of the CV photo. profile.yaml, under personal:
         cv_photo: {width_cm: 2.5, zoom: 0.78}
    width_cm 2.0-3.5 (default 2.8); zoom 0.6-1.0 (1 = the whole photo; 0.78 = closer on head and shoulders)."""
    me = (profile.get("personal") or {}) if isinstance(profile, dict) else {}
    cfg = me.get("cv_photo") or profile.get("cv_photo") or {}
    try:
        width = min(3.5, max(1.8, float(cfg.get("width_cm", PHOTO_CM))))
        zoom = min(1.0, max(0.6, float(cfg.get("zoom", 1.0))))
    except (TypeError, ValueError, AttributeError):
        width, zoom = PHOTO_CM, 1.0
    return width, zoom


def photo_too_small(photo: Path) -> bool:
    """Under ~300 pixels wide the photo looks blurry in print (it is shown 2.8 cm wide)."""
    try:
        from PIL import Image
        with Image.open(photo) as im:
            return im.size[0] < 300
    except Exception:
        return False


def _sharp_photo(photo: Path, zoom: float = 1.0) -> Path:
    """Crop to the usual CV shape (3.5 x 4.5), scale to print quality (600 dpi) and save it sharp.
    zoom < 1 keeps the middle-top part (head and shoulders) first. Without Pillow the photo is used as it is."""
    try:
        from PIL import Image, ImageFilter, ImageOps
    except ImportError:
        return photo
    out = photo.with_name(f".cv-{photo.stem}{'' if zoom >= 1 else f'-z{round(zoom * 100)}'}.jpg")
    if out.exists() and out.stat().st_mtime >= photo.stat().st_mtime:
        return out
    try:
        with Image.open(photo) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            if zoom < 1:                                         # closer: the face, not the jacket
                w, h = im.size
                cw, ch = round(w * zoom), round(h * zoom)
                left, top = round((w - cw) * 0.5), round((h - ch) * 0.3)
                im = im.crop((left, top, left + cw, top + ch))
            target = (660, 850)                                  # 2.8 cm x 3.6 cm at 600 dpi
            im = ImageOps.fit(im, target, Image.LANCZOS, centering=(0.5, 0.35)) \
                if im.size[0] >= target[0] else ImageOps.fit(im, (im.size[0], round(im.size[0] * 45 / 35)),
                                                             Image.LANCZOS, centering=(0.5, 0.35))
            im = im.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))
            im.save(out, "JPEG", quality=95, subsampling=0, dpi=(600, 600))
        return out
    except Exception:
        return photo


HEADINGS = {
    "en": {"summary": "PROFESSIONAL SUMMARY", "experience": "PROFESSIONAL EXPERIENCE", "skills": "TECHNICAL SKILLS",
           "projects": "PROJECTS", "education": "EDUCATION", "languages": "LANGUAGES",
           "certifications": "CERTIFICATIONS", "cv": "CV", "achievements": "ACHIEVEMENTS"},
    "de": {"summary": "PROFIL", "experience": "BERUFSERFAHRUNG", "skills": "KENNTNISSE", "projects": "PROJEKTE",
           "education": "AUSBILDUNG", "languages": "SPRACHEN", "certifications": "ZERTIFIKATE", "cv": "Lebenslauf",
           "achievements": "ERFOLGE"},
}
GERMAN_MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
                 "November", "Dezember"]
_DE_SHORT = {"jan": "Jan.", "feb": "Feb.", "mar": "März", "apr": "Apr.", "may": "Mai", "jun": "Juni", "jul": "Juli",
             "aug": "Aug.", "sep": "Sept.", "sept": "Sept.", "oct": "Okt.", "nov": "Nov.", "dec": "Dez."}


GERMAN_COUNTRIES = {"Germany": "Deutschland", "India": "Indien", "Austria": "Österreich", "Switzerland": "Schweiz",
                    "Netherlands": "Niederlande", "United Kingdom": "Vereinigtes Königreich", "France": "Frankreich",
                    "Spain": "Spanien", "Italy": "Italien", "Poland": "Polen", "United States": "USA", "USA": "USA",
                    "Ireland": "Irland", "Belgium": "Belgien", "Denmark": "Dänemark", "Sweden": "Schweden"}


def german_places(text: str) -> str:
    """Country names in German (Heidelberg, Germany -> Heidelberg, Deutschland)."""
    for en, de in GERMAN_COUNTRIES.items():
        text = re.sub(rf"\b{re.escape(en)}\b", de, text or "")
    return text


def german_dates(text: str) -> str:
    """'Apr 2024 – Dec 2026 (expected)' -> 'Apr. 2024 – Dez. 2026 (voraussichtlich)'."""
    out = re.sub(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)[a-z]*\.?(?=\s*\d{4})",
                 lambda m: _DE_SHORT[m.group(1).lower()], text or "")
    out = re.sub(r"\b(present|current|today|now)\b", "heute", out, flags=re.I)
    return re.sub(r"\(expected\)", "(voraussichtlich)", out, flags=re.I)


GERMAN_LANGUAGE_WORDS = {"english": "Englisch", "german": "Deutsch", "hindi": "Hindi", "telugu": "Telugu",
                         "tamil": "Tamil", "malayalam": "Malayalam", "kannada": "Kannada", "french": "Französisch",
                         "spanish": "Spanisch", "fluent": "fließend", "native": "Muttersprache",
                         "mother tongue": "Muttersprache", "professional": "verhandlungssicher",
                         "basic": "Grundkenntnisse", "intermediate": "gute Kenntnisse", "currently learning": "lerne ich weiter",
                         "still learning": "lerne ich weiter", "learning": "lerne ich weiter"}


def german_language_line(entry: str) -> str:
    out = entry
    for en, de in GERMAN_LANGUAGE_WORDS.items():
        out = re.sub(rf"\b{re.escape(en)}\b", de, out, flags=re.I)
    return out


def chosen_bullets(order: list[int], most: int) -> list[int]:
    """The points of a job that go on the CV, best for the ad first. The first point of the profile says what the job was
    ("built the analytics platform for 23 practices"): when there is no room for all, it stays."""
    picked = list(order)[:most]
    if 0 in order and 0 not in picked and picked:
        picked[-1] = 0
    return picked


def build_cv(profile: dict, t: Tailoring, path: Path, body_pt: float = 9.5) -> Path:
    w = _Writer(body_pt, (0.88, 0.67, 1.41, 1.41))
    me = profile["personal"]
    name = f"{me['first_name']} {me['last_name']}"
    photo = photo_path(profile)
    photo_cm, zoom = photo_settings(profile)
    cell = None
    if photo:                                   # name and contact on the left, photo on the right
        table = w.doc.add_table(rows=1, cols=2)
        table.autofit = False
        widths = (Cm(21.0 - 2 * 1.41 - photo_cm - 0.3), Cm(photo_cm + 0.3))
        for col, width in zip(table.columns, widths):
            col.width = width
            for c in col.cells:
                c.width = width
        cell, pic_cell = table.rows[0].cells
        w.target = cell
    w.para([(name, {"bold": True, "size": 14})])
    w.para([(t.title, {"size": 10.5})], before=2, after=1)
    place = german_places if getattr(t, "language", "en") == "de" else (lambda x: x)
    contact = [me.get("city") and place(f"{me['city']}, {me.get('country', '')}".strip(", ")), me.get("phone"),
               me.get("email"), me.get("linkedin", "").replace("https://", ""),
               me.get("github", "").replace("https://", "")]
    if cell is not None:                        # beside the photo: two contact lines, ending level with the photo
        w.para([" | ".join(c for c in contact[:3] if c)])
        if any(contact[3:]):
            w.para([" | ".join(c for c in contact[3:] if c)])
    else:
        w.para([" | ".join(c for c in contact if c)])
    if cell is not None:
        from docx.enum.table import WD_ALIGN_VERTICAL
        cell.vertical_alignment = WD_ALIGN_VERTICAL.BOTTOM   # no empty gap between the contact lines and the summary
        pic_cell.vertical_alignment = WD_ALIGN_VERTICAL.BOTTOM
        cell._tc.remove(cell.paragraphs[0]._p)          # the empty paragraph every new cell starts with
        pic = pic_cell.paragraphs[0]
        pic.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        pic.add_run().add_picture(str(_sharp_photo(photo, zoom)), width=Cm(photo_cm))

    lang = getattr(t, "language", "en") if getattr(t, "language", "en") in HEADINGS else "en"
    h, de = HEADINGS[lang], lang == "de"
    texts = getattr(t, "texts", None) or {}
    # old saved form {"bullets": {...}, "projects": {...}, "skill_groups": {...}} -> flat ids
    for group, prefix in (("bullets", "bullet."), ("projects", "project."), ("skill_groups", "skill_group.")):
        if isinstance(texts.get(group), dict):
            texts = {**{prefix + k: v for k, v in texts[group].items()}, **{k: v for k, v in texts.items() if k != group}}
    rewrites = getattr(t, "rewrites", None) or {}              # English: your bullets in the ad's wording
    tr = (lambda key, english: texts.get(key) or english) if de else (lambda key, english: rewrites.get(key) or english)
    # ad skills in bold inside bullets: off unless profile.yaml says  bold_skills: true
    asked = list(getattr(t, "skill_priority", None) or []) if profile.get("bold_skills") else []
    def when(dates):                       # never "(expected)" on the CV, just the dates
        from .style import drop_expected
        dates = drop_expected(str(dates or "")).strip()
        return german_dates(dates) if de else dates

    def summary():
        if getattr(summary, "done", False):
            return
        w.heading(h["summary"])
        w.para([t.summary], align=WD_ALIGN_PARAGRAPH.JUSTIFY)

    if cell is not None:              # the photo sits top right beside name and contact; the summary starts below it
        w.target = w.doc

    def experience():
        if not profile.get("experience"):
            return
        w.heading(h["experience"])
        for i, exp in enumerate(profile.get("experience", [])):
            w.para([(tr(f"title.{i}", exp["title"]), {"bold": True}), f"  |  {exp['company']}, {place(exp['location'])}"],
                   before=4, keep_next=True)
            w.para([(when(exp["dates"]), {"italic": True, "color": DATE_COLOR})], after=1, keep_next=True)
            # at most MAX_BULLETS per job: the ones that fit this ad best (recruiters skim, 10 bullets get skipped)
            for k in chosen_bullets(list(t.bullet_order.get(i, range(len(exp["bullets"])))), int(profile.get("max_bullets", MAX_BULLETS))):
                w.bullet(tr(f"bullet.{i}.{k}", exp["bullets"][k]["text"]), bold=asked)

    def skills_section():
        w.heading(h["skills"])
        skills = profile.get("skills", {})
        for cat in t.skills_order or list(skills):
            items = sorted([as_text(x) for x in (skills[cat] if isinstance(skills[cat], list) else [skills[cat]])],
                           key=lambda x: x not in t.skill_priority)   # asked-for skills first
            label = tr(f"skill_group.{cat}", cat)
            w.para([(f"{label}: ", {"bold": True}), ", ".join(items)], after=0.5)
        similar = [x for x in (getattr(t, "similar", None) or []) if x]
        if similar:                     # the ad's tool next to yours: found by ATS filters, never claimed as yours
            label = "Vergleichbare Erfahrung" if de else "Comparable experience"
            shown = "; ".join(x.replace("comparable to", "vergleichbar mit") if de else x for x in similar)
            w.para([(f"{label}: ", {"bold": True}), shown], after=0.5)

    def projects():
        if not profile.get("projects"):
            return
        w.heading(h["projects"])
        for proj in profile["projects"]:
            if not isinstance(proj, dict) or not proj.get("name"):
                continue
            name, stack, bullet = proj["name"], as_text(proj.get("stack") or ""), proj.get("bullet") or ""
            more = proj.get("more") or []
            # a project without tools shows only its name; one without any text is just the name line
            w.para([(f"{name} | {stack}" if stack else str(name), {"bold": True})], before=1,
                   keep_next=bool(bullet or more))
            if bullet:
                w.bullet(tr(f"project.{name}", bullet), bold=asked)
            for k, extra in enumerate(more):                     # students: a second line per project
                w.bullet(tr(f"project_more.{name}.{k}", str(extra)))

    def education():
        w.heading(h["education"])
        for i, edu in enumerate(profile.get("education", [])):
            w.para([(tr(f"degree.{i}", edu["degree"]), {"bold": True})])
            line = f"{edu['school']}  ·  {when(edu['dates'])}"
            if edu.get("grade"):                         # CGPA 8.6/10, 12th: 92%, ...
                line += f"  ·  {tr(f'grade.{i}', str(edu['grade']))}"
            w.para([line], after=1)
            if edu.get("details"):                       # relevant coursework
                w.para([tr(f"edu_details.{i}", str(edu["details"]))], after=1)

    def closing():
        if profile.get("achievements"):
            w.heading(h.get("achievements", "ACHIEVEMENTS"))
            for i, item in enumerate(profile["achievements"]):
                w.bullet(tr(f"achievement.{i}", str(item)))
        if profile.get("languages"):
            w.heading(h["languages"])
            w.para(["  ·  ".join(german_language_line(as_text(l)) if de else as_text(l) for l in profile["languages"])])
        if profile.get("certifications"):
            w.heading(h["certifications"])
            w.para(["  ·  ".join(tr(f"certification.{i}", str(c)) for i, c in enumerate(profile["certifications"]))])

    # students (no job yet, or `student: true`): education and projects first, like Indian internship CVs
    if profile.get("student") or not profile.get("experience"):
        for section in (summary, education, skills_section, projects, experience, closing):
            section()
    else:
        for section in (summary, experience, skills_section, projects, education, closing):
            section()

    path.parent.mkdir(parents=True, exist_ok=True)
    w.doc.core_properties.author = name
    w.doc.core_properties.title = f"{name} – {h['cv']}"
    w.doc.save(path)
    return path


def build_letter(profile: dict, t: Tailoring, job: dict, path: Path) -> Path:
    w = _Writer(11, (1.41, 1.41, 1.94, 1.94))
    me = profile["personal"]
    name = f"{me['first_name']} {me['last_name']}"
    w.para([(name, {"bold": True, "size": 14})])
    w.para([(t.title, {"size": 10.5})], before=2, after=1)
    place = german_places if getattr(t, "language", "en") == "de" else (lambda x: x)
    contact = [place(f"{me.get('city', '')}, {me.get('country', '')}".strip(", ")), me.get("phone"), me.get("email"),
               me.get("linkedin", "").replace("https://", "")]
    p = w.para([(" | ".join(c for c in contact if c), {"size": 9.5})])
    w.rule_below(p, space_pt=4)

    de = getattr(t, "language", "en") == "de"
    company, team = (job.get("company") or "").strip(), "Personalabteilung" if de else "Hiring Team"
    w.para([(f"{company} – {team}" if company else team, {"bold": True})], before=18)
    if job.get("location"):
        w.para([job["location"].split(",")[0]])
    today = date.today()
    when = (f"{today.day}. {GERMAN_MONTHS[today.month - 1]} {today.year}" if de
            else f"{today.day} {today.strftime('%B %Y')}")
    w.para([f"{me.get('city', 'Berlin')}, {when}"], align=WD_ALIGN_PARAGRAPH.RIGHT, before=6, after=12)
    subject = f"Bewerbung als {job.get('title', '')}" if de else f"Application – {job.get('title', '')}"
    w.para([(subject, {"bold": True})], after=12)
    w.para(["Sehr geehrte Damen und Herren," if de else f"Dear {company} Hiring Team," if company else "Dear Hiring Team,"], after=8)
    for n, text in enumerate(t.letter_paragraphs):
        if de and n == 0 and text[:1].isupper() and not re.match(r"^(Ich|Ihre?|Sie|Mit|Als|Seit|Durch|Bei)\b", text):
            text = text[:1].lower() + text[1:]          # follows "Sehr geehrte Damen und Herren,"
        p = w.para([text], after=8, align=WD_ALIGN_PARAGRAPH.JUSTIFY)
        p.paragraph_format.line_spacing = 1.15
    w.para(["Mit freundlichen Grüßen" if de else "Kind regards,"], before=4, after=0)
    w.para([name])

    path.parent.mkdir(parents=True, exist_ok=True)
    w.doc.core_properties.author = name
    w.doc.save(path)
    return path


# --------------------------------------------------------------------------- PDF
def soffice_path() -> str | None:
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    # On Windows the LibreOffice installer does not add itself to PATH.
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        exe = Path(base) / "LibreOffice" / "program" / "soffice.exe"
        if exe.exists():
            return str(exe)
    return None


# PDF export that keeps the CV photo sharp: no JPEG re-compression, no lowering of the resolution.
PDF_FILTER = ('pdf:writer_pdf_Export:{"UseLosslessCompression":{"type":"boolean","value":"true"},'
              '"ReduceImageResolution":{"type":"boolean","value":"false"}}')


def _run(cmd: list[str], cwd=None, timeout: int = 180) -> bool:
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=timeout, cwd=cwd)
        return True
    except (subprocess.SubprocessError, OSError):
        return False


def _pdf_in_docker(docx_path: Path) -> None:
    """The dashboard runs on Windows without LibreOffice: let the Job Hunter container (which has it) convert.
    Same converter and fonts as the automatic runs, so the CV still fits on one page."""
    from .config import OUTPUT_DIR, ROOT
    try:
        rel = docx_path.resolve().relative_to(OUTPUT_DIR.resolve()).as_posix()
    except ValueError:
        return
    inside = f"/app/output/{rel}"
    _run(["docker", "compose", "exec", "-T", "jobhunter", "soffice", "--headless", "--convert-to", PDF_FILTER,
          "--outdir", inside.rsplit("/", 1)[0], inside], cwd=str(ROOT))


def _pdf_with_word(docx_path: Path) -> None:
    """Last resort on Windows: Microsoft Word, if installed."""
    src, dst = str(docx_path.resolve()), str(docx_path.resolve().with_suffix(".pdf"))
    script = ("$w = New-Object -ComObject Word.Application; $w.Visible = $false; "
              f"$d = $w.Documents.Open('{src}', $false, $true); $d.SaveAs([ref]'{dst}', [ref]17); "
              "$d.Close($false); $w.Quit()")
    _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])


def to_pdf(docx_path: Path) -> Path | None:
    pdf = docx_path.with_suffix(".pdf")
    exe = soffice_path()
    if exe:
        _run([exe, "--headless", "--convert-to", PDF_FILTER, "--outdir", str(docx_path.parent), str(docx_path)],
             timeout=120)
    elif os.name == "nt":
        _pdf_in_docker(docx_path)
        if not pdf.exists() and "'" not in str(docx_path):
            _pdf_with_word(docx_path)
    return pdf if pdf.exists() else None


def pdf_pages(pdf: Path) -> int:
    return len(re.findall(rb"/Type\s*/Page[^s]", pdf.read_bytes()))


def make_documents(profile: dict, t: Tailoring, job: dict, out_root: Path, make_pdf: bool = True) -> dict:
    from .config import normalize_profile
    normalize_profile(profile)
    """Create CV + letter in output/<date>_<company>_<title>/. Shrinks the CV font until it fits one page."""
    from .region import for_job
    profile = for_job(profile, job)                    # e.g. your Indian phone number for jobs in India
    me = profile["personal"]
    who = _slug(f"{me['first_name'].split()[0]}_{me['last_name']}")
    folder = out_root / f"{date.today().isoformat()}_{_slug(job.get('company', ''))}_{_slug(job.get('title', ''))}"
    company = _slug(job.get("company", "Company"))
    de = getattr(t, "language", "en") == "de"
    cv = folder / f"{'Lebenslauf' if de else 'CV'}_{who}_{company}.docx"
    letter = folder / f"{'Anschreiben' if de else 'Cover_Letter'}_{who}_{company}.docx"

    result = {"folder": str(folder), "cv_docx": str(cv), "letter_docx": str(letter)}
    build_letter(profile, t, job, letter)
    # still two pages with the smallest letters: leave out the bullets that matter least for this job (they are ordered by
    # relevance), at most two; when even that is not enough, everything stays, on two
    # pages in normal letters (German texts are longer; two pages are usual in Germany)
    most = int(profile.get("max_bullets", MAX_BULLETS))
    tries = [(9.5, most), (9.25, most), (9.0, most), (8.75, most)]
    tries += [(8.75, n) for n in (most - 1, most - 2) if n >= 3] + [(9.5, most)]
    for size, bullets in tries:
        build_cv({**profile, "max_bullets": bullets}, t, cv, body_pt=size)
        if not make_pdf:
            break
        pdf = to_pdf(cv)
        if pdf is None:
            break
        result["cv_pdf"] = str(pdf)
        if pdf_pages(pdf) <= 1:
            break
    if make_pdf:
        pdf = to_pdf(letter)
        if pdf:
            result["letter_pdf"] = str(pdf)

    notes = folder / "NOTES.md"
    notes.write_text(
        f"# {job.get('title')} – {job.get('company')}\n\n"
        f"- Apply: {job.get('apply_url') or job.get('url')}\n"
        f"- Tailoring engine: {t.engine}\n"
        f"- CV title used: {t.title}\n\n"
        "## Why it fits\n" + "".join(f"- {n}\n" for n in t.fit_notes) +
        "\n## Gaps to be ready for in the interview\n" + ("".join(f"- {g}\n" for g in t.gaps) or "- none found\n") +
        "\n## Before you submit\n- Read the CV and letter once.\n- Check every form answer.\n"
        "- You click Submit yourself.\n", encoding="utf-8")
    result["notes"] = str(notes)
    return result
