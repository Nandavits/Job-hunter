from jobhunter.autofill import NOT_OPENER, OPEN_FORM


def test_buttons_that_open_the_form():
    for text in ["Apply", "Apply now", "Apply online", "Apply for this job", "Jetzt bewerben", "Bewerben",
                 "Online bewerben", "Jetzt bewerben »", "Zur Bewerbung", "Zum Bewerbungsformular",
                 "Bewerbung starten", "Application form", "Start application", "I'm interested"]:
        assert OPEN_FORM.search(text), text


def test_never_send_or_unrelated_buttons():
    for text in ["Submit application", "Bewerbung absenden", "Senden", "Jobs", "Mehr erfahren",
                 "Apply filters", "Bewerbungstipps", "Similar jobs to apply"]:
        assert not OPEN_FORM.search(text), text
    for text in ["Apply with LinkedIn", "Mit Indeed bewerben", "Login to apply", "Submit"]:
        assert NOT_OPENER.search(text), text
