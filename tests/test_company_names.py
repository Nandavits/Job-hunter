"""Finding a company's own careers page from the messy names in alert emails (29 Dec 2026: 21 Indeed jobs were left
for Muse although several companies have a public careers page)."""
import pytest

from jobhunter.discovery import slugs_for
from jobhunter.multiuser.autoapply import clean_title_company


@pytest.mark.parametrize("raw,clean", [
    ("STI GmbH - München", "STI GmbH"),
    ("Collaboration Betters The World GmbH - Frankfurt am Main", "Collaboration Betters The World GmbH"),
    ("A.B.S. Global Factoring AG - Wiesbaden (Easily apply)", "A.B.S. Global Factoring AG"),
    ("denkwerk GmbH - Berlin-Kreuzberg", "denkwerk GmbH"),
    ("Exaktera - Home Office", "Exaktera"),
    ("BarmeniaGothaer AG - Köln", "BarmeniaGothaer AG"),
    # not a town: stays
    ("MSA - The Safety Company", "MSA - The Safety Company"),
    ("Hamburger Containerboard - Prinzhorn Group", "Hamburger Containerboard - Prinzhorn Group"),
    ("think-cell Software", "think-cell Software"), ("HUK-COBURG", "HUK-COBURG"), ("", "")])
def test_the_town_behind_the_company_name_is_dropped(raw, clean):
    assert clean_title_company("Data Engineer", raw)[1] == clean


def test_the_brand_inside_a_long_legal_name_is_tried():
    slugs = slugs_for("Deutsche Gesellschaft für privatärztliche Abrechnung dgpar GmbH")
    assert "dgpar" in slugs and slugs.index("dgpar") >= 2          # from the 3rd on the page must name the company
    assert slugs_for("smartclip Europe GmbH") == ["smartclip"]
    assert "bank" not in slugs_for("Trade Republic Bank")
