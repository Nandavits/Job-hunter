import zipfile
from types import SimpleNamespace

from jobhunter.documents import make_documents
from jobhunter.tailor import doc_language, tailor

DE_AD = ("Wir suchen einen Data Engineer (m/w/d) für unser Team in Berlin. Sie entwickeln und betreiben "
         "Datenpipelines mit SQL, Python und Airflow und arbeiten eng mit den Fachbereichen zusammen. "
         "Sie haben Erfahrung mit dbt und PostgreSQL, arbeiten selbstständig und sind ein Teamplayer. "
         "Wir bieten Ihnen ein modernes Arbeitsumfeld, flexible Arbeitszeiten und die Möglichkeit, sich "
         "weiterzuentwickeln. Bitte senden Sie uns Ihre Bewerbung mit Lebenslauf und Anschreiben.")
EN_AD = ("We are looking for a Data Engineer to join our team in Berlin. You will build and run data "
         "pipelines with SQL, Python and Airflow and work closely with the business teams. You have "
         "experience with dbt and PostgreSQL, you work independently and you are a team player. We offer "
         "a modern workplace, flexible hours and room to grow. Please send us your CV and cover letter.")


def test_document_language_follows_the_ad():
    assert doc_language({"title": "Data Engineer", "description": DE_AD}) == "de"
    assert doc_language({"title": "Data Engineer", "description": EN_AD}) == "en"
    assert doc_language({"title": "Datenanalyst (m/w/d)", "description": ""}) == "de"
    assert doc_language({"title": "Data Engineer", "description": DE_AD},
                        {"tailoring": {"document_language": "en"}}) == "en"


def _client(payload):
    block = SimpleNamespace(type="tool_use", id="t1", input=payload)
    return SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(content=[block])))


def _docx_text(path):
    with zipfile.ZipFile(path) as z:
        return z.read("word/document.xml").decode("utf-8")


def _german_client(payload, drop=None):
    """Fake AI: answers the tailoring call with payload, and the translation call with 'DE ' + every text
    (except id `drop`, whose numbers it loses)."""
    import json as _json
    from jobhunter.tailor import TRANSLATE_PROMPT
    calls = []

    def create(**kw):
        calls.append(kw)
        if kw.get("system") == TRANSLATE_PROMPT:
            texts = _json.loads(kw["messages"][0]["content"])
            rows = [{"id": k, "german": ("Ohne Zahlen" if k == drop else f"DE {v}")} for k, v in texts.items()]
            block = SimpleNamespace(type="tool_use", id="t2", input={"translations": rows})
        else:
            block = SimpleNamespace(type="tool_use", id="t1", input=payload)
        return SimpleNamespace(content=[block])
    return SimpleNamespace(messages=SimpleNamespace(create=create)), calls


PAYLOAD = {
    "title": "Data Engineer", "summary": "Data Engineer mit Erfahrung in SQL, dbt und Airflow.",
    "bullet_order": {}, "skills_order": [], "fit_notes": [], "gaps": [],
    "cover_letter": ["mit großem Interesse bewerbe ich mich.", "In meiner Arbeit nutze ich SQL.",
                     "Ich arbeite gründlich.", "Ich lebe in Berlin und freue mich auf ein Gespräch."],
}


def test_german_ad_gives_a_completely_german_cv_and_letter(profile, tmp_path, monkeypatch):
    import jobhunter.tailor as tl
    monkeypatch.setattr(tl, "TRANSLATION_CACHE", tmp_path / "cache.json")
    exp0 = profile["experience"][0]["bullets"]
    numbered = next(i for i, b in enumerate(exp0) if any(c.isdigit() for c in b["text"]))
    client, calls = _german_client(PAYLOAD, drop=f"bullet.0.{numbered}")
    job = {"company": "Acme GmbH", "title": "Data Engineer (m/w/d)", "location": "Berlin", "description": DE_AD}
    t = tailor(profile, job, client=client, language="de")
    assert t.language == "de"
    english = tl.cv_texts(profile)
    assert f"bullet.0.{numbered}" not in t.texts               # a number got lost: the English original is kept
    assert len(t.texts) == len(english) - 1                     # everything else is German
    docs = make_documents(profile, t, job, tmp_path, make_pdf=False)
    assert "Lebenslauf_" in docs["cv_docx"] and "Anschreiben_" in docs["letter_docx"]
    cv, letter = _docx_text(docs["cv_docx"]), _docx_text(docs["letter_docx"])
    assert "Germany" not in cv
    for word in ("BERUFSERFAHRUNG", "AUSBILDUNG", "KENNTNISSE"):
        assert word in cv, word
    from xml.sax.saxutils import escape
    for key, text in english.items():                           # job titles, bullets, projects, skills, degrees ...
        from jobhunter.documents import MAX_BULLETS
        shown = not key.startswith("bullet.") or int(key.split(".")[2]) < int(profile.get("max_bullets", MAX_BULLETS))
        if key != f"bullet.0.{numbered}" and shown:
            assert escape(f"DE {text}") in cv, key
    assert escape(exp0[numbered]["text"][:30]) in cv
    for word in ("Bewerbung als Data Engineer", "Sehr geehrte Damen und Herren,", "Mit freundlichen Grüßen",
                 "mit großem Interesse"):
        assert word in letter, word
    # the next German job: only the text that failed is sent again, the rest is remembered
    import json as _json
    calls.clear()
    tailor(profile, job, client=client, language="de")
    sent = [_json.loads(c["messages"][0]["content"]) for c in calls if c.get("system") == tl.TRANSLATE_PROMPT]
    assert sent == [{f"bullet.0.{numbered}": exp0[numbered]["text"]}]


def test_english_ad_stays_english(profile, tmp_path):
    job = {"company": "Acme GmbH", "title": "Data Engineer", "location": "Berlin", "description": EN_AD}
    t = tailor(profile, job, language=doc_language(job))
    docs = make_documents(profile, t, job, tmp_path, make_pdf=False)
    assert "/CV_" in docs["cv_docx"].replace("\\", "/") and "Cover_Letter_" in docs["letter_docx"]
    assert "PROFESSIONAL EXPERIENCE" in _docx_text(docs["cv_docx"])
    assert "Kind regards" in _docx_text(docs["letter_docx"])


def test_german_letter_without_ai_key(profile, tmp_path):
    job = {"company": "Acme GmbH", "title": "Data Engineer (m/w/d)", "location": "Berlin", "description": DE_AD}
    t = tailor(profile, job, language="de")
    assert t.language == "de" and t.letter_paragraphs[0].startswith("mit großem Interesse")
    letter = _docx_text(make_documents(profile, t, job, tmp_path, make_pdf=False)["letter_docx"])
    assert "Sehr geehrte Damen und Herren" in letter and "Acme GmbH" in letter


def test_german_job_also_gets_english_cv_and_letter(settings, tmp_path, monkeypatch):
    from pathlib import Path
    from jobhunter import pipeline
    from jobhunter.models import Job
    from jobhunter.storage import Store
    monkeypatch.setattr(pipeline, "OUTPUT_DIR", tmp_path / "out")
    settings.config.setdefault("tailoring", {})["make_pdf"] = False
    store = Store(f"sqlite:///{tmp_path / 'j.db'}")
    store.save([Job("test", "1", "Acme GmbH", "Data Engineer (m/w/d)", "https://x", location="Berlin",
                    description=DE_AD)])
    job = store.list()[0]
    docs = pipeline.prepare_job(settings, store, job)
    names = sorted(p.name for p in Path(docs["folder"]).iterdir())
    assert any(n.startswith("Lebenslauf_") for n in names) and any(n.startswith("Anschreiben_") for n in names)
    assert any(n.startswith("CV_") for n in names) and any(n.startswith("Cover_Letter_") for n in names)
    assert "Lebenslauf_" in store.get(job["uid"])["cv_path"]          # the German one is used to apply
    assert "PROFESSIONAL EXPERIENCE" in _docx_text(docs["cv_docx_en"])


def test_english_copy_is_found_next_to_the_german_file(tmp_path):
    from jobhunter.dashboard import english_copy
    (tmp_path / "Lebenslauf_Nanda_Acme.pdf").write_text("x")
    (tmp_path / "CV_Nanda_Acme.pdf").write_text("x")
    assert english_copy(tmp_path / "Lebenslauf_Nanda_Acme.pdf") == tmp_path / "CV_Nanda_Acme.pdf"
    assert english_copy(tmp_path / "Anschreiben_Nanda_Acme.pdf") is None
