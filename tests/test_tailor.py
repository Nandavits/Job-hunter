

def test_profiles_with_missing_or_plain_bullets_never_crash():
    from jobhunter.aicheck import key_for
    from jobhunter.tailor import tailor
    profile = {"personal": {"name": "A"}, "skills": {"Data": ["SQL"]},
               "experience": [{"title": "Analyst", "company": "X"},                       # no bullets at all
                              {"title": "Intern", "company": "Y", "bullets": "Built a dashboard"},   # one string
                              {"title": "Tutor", "company": "Z", "bullets": ["Taught SQL", {"text": "Graded"}]}],
               "projects": [{"name": "P", "description": "A forecasting model"}]}
    job = {"title": "Data Analyst", "company": "C", "description": "SQL dashboards", "location": "Berlin"}
    assert key_for(job, profile)                                   # the AI fit check's profile text
    t = tailor(profile, job)                                       # the rule-based CV order
    assert t is not None
    assert profile["experience"][1]["bullets"] == [{"text": "Built a dashboard"}]
    assert profile["projects"][0]["bullets"] == [{"text": "A forecasting model"}]


def test_a_plain_list_of_skills_still_makes_a_cv(tmp_path):
    """Namratha-style profile: skills as a plain list, a group as a comma string. Used to crash with
    'list indices must be integers or slices, not str'."""
    from jobhunter.config import normalize_profile
    from jobhunter.tailor import tailor
    profile = normalize_profile({
        "personal": {"first_name": "A", "last_name": "B", "email": "a@b.c", "city": "Berlin"},
        "default_title": "Data Analyst", "default_summary": "Analyst.",
        "experience": [{"title": "Analyst", "company": "X", "dates": "2025", "bullets": ["Built SQL reports"]}],
        "skills": ["Python", "SQL", "Power BI"]})
    assert profile["skills"] == {"Skills": ["Python", "SQL", "Power BI"]}
    t = tailor(profile, {"title": "Data Analyst", "company": "Y", "description": "We need SQL and Python."}, api_key="")
    assert t is not None
    assert normalize_profile({"skills": {"Tools": "Excel, Tableau", "Lang": "Python"}})["skills"] == \
        {"Tools": ["Excel", "Tableau"], "Lang": ["Python"]}
