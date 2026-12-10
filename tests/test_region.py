

def test_jobs_in_india_get_the_indian_phone_number():
    from jobhunter.autofill import local_answers
    from jobhunter.region import for_job
    profile = {"personal": {"phone": "+49 151 0000000", "phone_india": "+91 9000000000"}}
    assert for_job(profile, {"location": "Hyderabad, Telangana"})["personal"]["phone"] == "+91 9000000000"
    assert for_job(profile, {"location": "Berlin"})["personal"]["phone"] == "+49 151 0000000"
    assert for_job({"personal": {"phone": "+49 1"}}, {"location": "Pune"})["personal"]["phone"] == "+49 1"
    assert local_answers({"phone": "+49 151 0000000"}, {"location": "Bengaluru"}, profile)["phone"] == "+91 9000000000"
    assert local_answers({"phone": "+49 151 0000000"}, {"location": "Munich"}, profile)["phone"] == "+49 151 0000000"
