"""Tailored CV bullets lead with the result, and stay honest about leadership."""
from jobhunter.tailor import SYSTEM_PROMPT


def test_rewritten_bullets_start_with_the_result():
    rule = SYSTEM_PROMPT.split("- bullet_rewrites:")[1].split("- requirements:")[0]
    assert "RESULT FIRST" in rule


def test_leadership_is_never_invented():
    rule = SYSTEM_PROMPT.split("- bullet_rewrites:")[1].split("- requirements:")[0]
    assert "never say led, managed or mentored" in " ".join(rule.split())
