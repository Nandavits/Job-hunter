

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
    out = _sharp_photo(tmp_path / "me.jpg", 0.78)
    with Image.open(out) as cut:
        w, h = cut.size                                                          # never enlarged: still ~550 dpi
        assert w >= 500 and abs(h / w - 45 / 35) < 0.01 and cut.getpixel((w // 2, 3))[0] < 100   # top cropped away
    t = Tailoring(title="Data Engineer", summary="s", bullet_order={}, skills_order=list(prof["skills"]),
                  letter_paragraphs=["a"])
    build_cv(prof, t, tmp_path / "cv.docx")
    shape = Document(tmp_path / "cv.docx").inline_shapes[0]
    assert abs(shape.width - Cm(2.5)) < Cm(0.02) and abs(shape.height / shape.width - 45 / 35) < 0.01


def test_cv_summary_sits_next_to_the_photo(tmp_path):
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
    assert "PROFESSIONAL SUMMARY" in left and "Builds reliable data pipelines." in left
    body = "\n".join(p.text for p in doc.paragraphs)
    assert "PROFESSIONAL SUMMARY" not in body and "PROFESSIONAL EXPERIENCE" in body      # once, and the rest follows
