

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
