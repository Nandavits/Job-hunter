from jobhunter.salary import for_job, salary_for, stated_pay, well_paying

P = {"answers": {"salary_expectation": "45,000 EUR per year", "salary_expectation_high": "55,000 EUR per year",
                 "salary_expectation_india": "15 - 18 LPA"}}


def job(company="Small GmbH", desc="We need SQL.", location="Berlin"):
    return {"company": company, "description": desc, "location": location}


def test_usual_answer_when_pay_is_unknown():
    assert salary_for(job(), P)[0] == "45,000 EUR per year"


def test_higher_answer_when_the_ad_or_the_company_pays_more():
    assert salary_for(job(desc="Salary: 55.000 - 65.000 € per year"), P)[0] == "55,000 EUR per year"
    assert salary_for(job(desc="Gehalt: 42.000 € brutto im Jahr"), P)[0] == "45,000 EUR per year"
    assert salary_for(job(company="SumUp"), P)[0] == "55,000 EUR per year"
    assert salary_for(job(company="Zalando SE"), P)[0] == "55,000 EUR per year"
    assert not well_paying("Wisewords GmbH") and not well_paying("Consulting Kingdom")


def test_india_keeps_its_own_answer_and_monthly_figures_are_ignored():
    assert salary_for(job(location="Bangalore, Karnataka"), P)[0] == "15 - 18 LPA"
    assert stated_pay("Salary 4.000 € per month") is None
    assert stated_pay("Compensation: €60k - €70k annual") == 65000


def test_forms_get_this_jobs_salary_never_an_old_saved_one(monkeypatch):
    from jobhunter import formfill_ai
    monkeypatch.setattr(formfill_ai, "load", lambda: {"x": {"question": "Salary expectation?", "answer": "55-60k"}})
    assert formfill_ai.remembered("What is your salary expectation?") == ""
    assert for_job(P, job(company="SumUp"))["answers"]["salary_expectation"] == "55,000 EUR per year"


def test_no_salary_is_made_up_for_a_profile_without_one():
    assert salary_for(job(company="SumUp"), {"answers": {}})[0] == ""
