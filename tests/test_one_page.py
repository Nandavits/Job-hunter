"""A CV stays on one page: when the smallest font is not enough, the bullet that matters least for this job goes."""
from types import SimpleNamespace

from jobhunter import documents


def _make(monkeypatch, tmp_path, fits_at):
    tried = []

    def build_cv(profile, t, path, body_pt=9.5):
        tried.append((body_pt, int(profile.get("max_bullets", documents.MAX_BULLETS))))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        return path
    monkeypatch.setattr(documents, "build_cv", build_cv)
    monkeypatch.setattr(documents, "build_letter", lambda *a, **k: None)
    monkeypatch.setattr(documents, "to_pdf", lambda p: p)
    monkeypatch.setattr(documents, "pdf_pages", lambda p: 1 if tried[-1][0] <= fits_at[0] and tried[-1][1] <= fits_at[1] else 2)
    profile = {"personal": {"first_name": "A", "last_name": "B"}, "experience": [], "skills": {}}
    t = SimpleNamespace(language="en", engine="x", title="T", fit_notes=[], gaps=[])
    documents.make_documents(profile, t, {"title": "T", "company": "C"}, tmp_path)
    return tried


def test_font_first_then_the_least_relevant_bullet(monkeypatch, tmp_path):
    assert _make(monkeypatch, tmp_path, (9.0, 6))[-1] == (9.0, 6)          # smaller letters are enough: nothing left out
    assert _make(monkeypatch, tmp_path, (8.75, 5))[-1] == (8.75, 5)


def test_a_cv_that_never_fits_keeps_everything(monkeypatch, tmp_path):
    assert _make(monkeypatch, tmp_path, (1, 1))[-1] == (9.5, 6)      # two pages anyway: then in readable letters


def test_german_cv_says_the_language_is_being_learned():
    """29 Dec 2026: 'German (A2, currently learning)' became 'Deutsch (A2, currently in Ausbildung)'."""
    line = documents.german_language_line("German (A2, currently learning)")
    assert "Ausbildung" not in line and "currently" not in line and line == "Deutsch (A2, lerne ich weiter)"
    assert documents.german_language_line("English (Fluent)") == "Englisch (fließend)"
    assert documents.german_language_line("German (B1, learning)") == "Deutsch (B1, lerne ich weiter)"


def test_the_first_point_of_a_job_is_never_the_one_left_out():
    """The first bullet of the profile says what the job was; without it the numbers below hang in the air."""
    assert documents.chosen_bullets([3, 2, 4, 1, 0, 5], 4) == [3, 2, 4, 0]
    assert documents.chosen_bullets([0, 3, 2, 1], 3) == [0, 3, 2]
    assert documents.chosen_bullets([1, 0], 6) == [1, 0]
