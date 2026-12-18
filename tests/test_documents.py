

def test_cv_photo_top_right_when_profile_names_one(tmp_path):
    import yaml
    from docx import Document
    from PIL import Image
    from jobhunter.config import ROOT
    from jobhunter.documents import build_cv, photo_path
    from jobhunter.tailor import Tailoring
    Image.new("RGB", (350, 450), (200, 200, 200)).save(tmp_path / "me.jpg")
    prof = yaml.safe_load((ROOT / "tests" / "fixtures" / "profile.yaml").read_text())
    t = Tailoring(title="Data Engineer", summary="s", bullet_order={}, skills_order=list(prof["skills"]),
                  letter_paragraphs=["a"])
    assert photo_path(prof) is None
    build_cv(prof, t, tmp_path / "plain.docx")
    assert not Document(tmp_path / "plain.docx").inline_shapes
    prof["personal"]["photo"] = str(tmp_path / "me.jpg")
    build_cv(prof, t, tmp_path / "photo.docx")
    doc = Document(tmp_path / "photo.docx")
    assert len(doc.inline_shapes) == 1
    assert doc.tables[0].rows[0].cells[0].paragraphs[0].text.startswith(prof["personal"]["first_name"])
    prof["personal"]["photo"] = str(tmp_path / "missing.jpg")
    assert photo_path(prof) is None


def test_cv_photo_is_made_sharp_and_print_sized(tmp_path):
    from PIL import Image
    from jobhunter.documents import _sharp_photo, photo_too_small
    big = tmp_path / "big.jpg"
    Image.new("RGB", (1200, 1600), (120, 130, 140)).save(big)
    out = _sharp_photo(big)
    with Image.open(out) as im:
        assert im.size == (660, 850)
    small = tmp_path / "small.jpg"
    Image.new("RGB", (200, 260)).save(small)
    assert photo_too_small(small) and not photo_too_small(big)


def test_cv_photo_can_be_smaller_and_closer(tmp_path):
    import yaml
    from docx import Document
    from docx.shared import Cm
    from PIL import Image
    from jobhunter.config import ROOT
    from jobhunter.documents import _sharp_photo, build_cv, photo_settings
    from jobhunter.tailor import Tailoring
    im = Image.new("RGB", (700, 900), (40, 60, 50))
    im.paste((250, 0, 0), (0, 0, 700, 60))                    # a red strip at the very top (ceiling)
    im.save(tmp_path / "me.jpg")
    prof = yaml.safe_load((ROOT / "tests" / "fixtures" / "profile.yaml").read_text())
    prof["personal"].update(photo=str(tmp_path / "me.jpg"), cv_photo={"width_cm": 2.5, "zoom": 0.78})
    assert photo_settings(prof) == (2.5, 0.78)
    assert photo_settings({"personal": {"cv_photo": {"width_cm": 9, "zoom": 0.1}}}) == (3.5, 0.6)   # kept sensible
    assert photo_settings({"personal": {"cv_photo": {"width_cm": 1}}})[0] == 1.8
    out = _sharp_photo(tmp_path / "me.jpg", 0.78)
    with Image.open(out) as cut:
        w, h = cut.size                                                          # never enlarged: still ~550 dpi
        assert w >= 500 and abs(h / w - 45 / 35) < 0.01 and cut.getpixel((w // 2, 3))[0] < 100   # top cropped away
    t = Tailoring(title="Data Engineer", summary="s", bullet_order={}, skills_order=list(prof["skills"]),
                  letter_paragraphs=["a"])
    build_cv(prof, t, tmp_path / "cv.docx")
    shape = Document(tmp_path / "cv.docx").inline_shapes[0]
    assert abs(shape.width - Cm(2.5)) < Cm(0.02) and abs(shape.height / shape.width - 45 / 35) < 0.01


def test_cv_summary_starts_below_the_photo(tmp_path):
    import yaml
    from docx import Document
    from PIL import Image
    from jobhunter.config import ROOT
    from jobhunter.documents import build_cv
    from jobhunter.tailor import Tailoring
    Image.new("RGB", (700, 900), (90, 90, 90)).save(tmp_path / "me.jpg")
    prof = yaml.safe_load((ROOT / "tests" / "fixtures" / "profile.yaml").read_text())
    prof["personal"]["photo"] = str(tmp_path / "me.jpg")
    t = Tailoring(title="Data Engineer", summary="Builds reliable data pipelines.", bullet_order={},
                  skills_order=list(prof["skills"]), letter_paragraphs=["a"])
    build_cv(prof, t, tmp_path / "cv.docx")
    doc = Document(tmp_path / "cv.docx")
    left = doc.tables[0].rows[0].cells[0].text
    assert "PROFESSIONAL SUMMARY" not in left                                    # the summary starts below the photo
    body = "\n".join(p.text for p in doc.paragraphs)
    assert body.count("PROFESSIONAL SUMMARY") == 1 and "Builds reliable data pipelines." in body


def test_cv_accepts_languages_and_skills_written_with_fields(tmp_path):
    import yaml
    from docx import Document
    from jobhunter.config import ROOT
    from jobhunter.documents import as_text, build_cv
    from jobhunter.tailor import Tailoring
    assert as_text({"language": "English", "level": "Fluent"}) == "English (Fluent)" and as_text("German (A2)") == "German (A2)"
    prof = yaml.safe_load((ROOT / "tests" / "fixtures" / "profile.yaml").read_text())
    prof["languages"] = [{"language": "English", "level": "Fluent"}, "Hindi (Native)"]
    cat = list(prof["skills"])[0]
    prof["skills"][cat] = [{"name": "SQL"}, "Python"]
    t = Tailoring(title="Data Engineer", summary="s", bullet_order={}, skills_order=list(prof["skills"]),
                  letter_paragraphs=["a"])
    build_cv(prof, t, tmp_path / "cv.docx")
    text = "\n".join(p.text for p in Document(tmp_path / "cv.docx").paragraphs)
    assert "English (Fluent)" in text and "SQL" in text


def test_ai_answers_with_objects_become_plain_text():
    from jobhunter.tailor import Tailoring
    t = Tailoring(title={"text": "Data Engineer"}, summary="s", bullet_order={}, skills_order=[{"name": "Languages"}],
                  letter_paragraphs=[{"text": "Dear team,"}, "I am applying.", {"paragraph": "Best"}])
    assert t.letter_paragraphs == ["Dear team,", "I am applying.", "Best"] and t.title == "Data Engineer"
    assert "\n\n".join(t.letter_paragraphs) and t.skills_order == ["Languages"]


def test_no_expected_on_the_cv(tmp_path):
    import yaml
    from docx import Document
    from jobhunter.config import ROOT
    from jobhunter.documents import build_cv
    from jobhunter.style import tidy
    from jobhunter.tailor import Tailoring
    assert "expected" not in tidy("M.Sc. Data Science, expected December 2026.").lower()
    prof = yaml.safe_load((ROOT / "tests" / "fixtures" / "profile.yaml").read_text())
    prof["education"][0]["dates"] = "Apr 2024 – Dec 2026 (expected)"
    t = Tailoring(title="Data Engineer", summary="s", bullet_order={}, skills_order=list(prof["skills"]),
                  letter_paragraphs=["a"])
    build_cv(prof, t, tmp_path / "cv.docx")
    text = "\n".join(p.text for p in Document(tmp_path / "cv.docx").paragraphs)
    assert "Dec 2026" in text and "expected" not in text.lower()


def test_cv_is_made_when_a_project_has_no_stack_or_is_written_differently(tmp_path):
    """A user wrote projects without 'stack' (or with 'description' / 'bullets'): every CV failed with KeyError 'stack'."""
    import yaml
    from docx import Document
    from jobhunter.config import ROOT
    from jobhunter.documents import build_cv
    from jobhunter.multiuser.collect import plain_lists
    from jobhunter.tailor import Tailoring
    prof = yaml.safe_load((ROOT / "tests" / "fixtures" / "profile.yaml").read_text())
    prof["projects"] = [
        {"name": "Sales dashboard", "bullet": "Built a dashboard for weekly sales."},                 # no stack
        {"title": "Churn model", "tools": ["Python", "scikit-learn"], "description": "Predicted churn."},
        {"name": "Thesis", "stack": "R", "bullets": ["Analysed survey data.", "Presented the results."]},
        "Portfolio website",                                                                           # just a name
        {"stack": "Excel"},                                                                            # nothing to show
    ]
    prof = plain_lists(prof)
    t = Tailoring(title="Data Analyst", summary="s", bullet_order={}, skills_order=list(prof["skills"]),
                  letter_paragraphs=["a"])
    build_cv(prof, t, tmp_path / "cv.docx")
    text = "\n".join(p.text for p in Document(tmp_path / "cv.docx").paragraphs)
    assert "Sales dashboard" in text and "Sales dashboard |" not in text          # no empty " | " without tools
    assert "Churn model | Python, scikit-learn" in text and "Predicted churn." in text
    assert "Thesis | R" in text and "Analysed survey data." in text and "Presented the results." in text
    assert "Portfolio website" in text
