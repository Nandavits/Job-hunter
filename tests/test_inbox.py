"""Replies to applications. The example texts are shortened versions of real emails (Nov 2026)."""
from email.message import EmailMessage

import time
import pytest

from jobhunter import inbox
from jobhunter.inbox import apply_reply, check_replies, classify, company_keys, match_job
from jobhunter.models import Job
from jobhunter.storage import Store

MOSS = ("Thank you for your interest in the Applied AI Engineer position. After careful consideration, we've "
        "determined that there isn't a fit at this time, and we will not be moving forward with your application.")
ABLEFY_NO = ("Thank you again for applying for the position of Data Analyst - Mid Level (F/M/X) at ablefy. "
             "We therefore regret to inform you that, on this occasion, we will not proceed with your application.")
ABLEFY_OK = ("Thank you for applying to ablefy. We're confirming that we have received your application for the "
             "opportunity of Data Analyst - Mid Level (F/M/X) and you're on our radar.")
JOIN = "Vervollständigen Sie Ihre Bewerbung an AgentixLake GmbH"
INVITE = ("Hi Nanda, thanks for applying to Statista! We would like to invite you to a first interview. "
          "Unfortunately our team is out on Friday, so please book a slot via calendly.com/statista-talent.")
DE_NO = "Sehr geehrter Herr Mummadireddy, leider müssen wir Ihnen mitteilen, dass wir Ihre Bewerbung nicht berücksichtigen können."
AMAZON = "Vielen Dank für Ihr Interesse an der Stelle. Wenn du noch an der Bewerbung arbeitest: Keine Sorge."


def test_classify_real_replies():
    assert classify(MOSS) == "rejected"
    assert classify(ABLEFY_NO) == "rejected"            # also says 'thank you for applying': rejection wins
    assert classify(ABLEFY_OK) == "received"
    assert classify(JOIN) == "incomplete"
    assert classify(INVITE) == "interview"              # 'unfortunately' inside an invitation is not a rejection
    assert classify(DE_NO) == "rejected"
    assert classify(AMAZON) == ""
    tendent = ("YOU'RE INVITED TO COMPLETE AN EVALUATION. Hi Nanda Kishore, You've been invited to complete an "
               "evaluation as part of the hiring process for the Manufacturing Data Analyst role at Almetra.")
    assert classify(tendent) == "interview"
    assert classify("Your evaluation for Manufacturing Data Analyst at Almetra\nStart evaluation") == "interview"
    flink = ("After careful consideration of your application, we regret to inform you that we will not proceed "
             "with your application for the Data Engineer (m/f/d) position with Flink.")
    assert classify(flink) == "rejected"
    assert classify("Nanda, 5 roles close to your application this week") == ""


def test_company_keys():
    assert company_keys("Almetra (formerly Deltia)") == ["almetra formerly", "almetra", "deltia"] or \
        {"almetra", "deltia"} <= set(company_keys("Almetra (formerly Deltia)"))
    assert "trade republic" in company_keys("Trade Republic")
    assert company_keys("Moss") == ["moss"]


JOBS = [{"uid": "1", "company": "Moss", "title": "Applied AI Engineer", "status": "applied"},
        {"uid": "2", "company": "Ablefy", "title": "Data Analyst - Mid Level (F/M/X)", "status": "applied"},
        {"uid": "3", "company": "AgentixLake GmbH", "title": "Working Student Data Engineer", "status": "applied"},
        {"uid": "4", "company": "Almetra (formerly Deltia)", "title": "Manufacturing Data Analyst", "status": "applied"},
        {"uid": "5", "company": "Statista", "title": "Analytics Engineer (m/f/d)", "status": "applied"}]


def test_match_by_sender_subject_or_ats_text():
    assert match_job("Moss Talent Acquisition Team careers@getmoss.com", "Moss - Application Update", MOSS, JOBS)["uid"] == "1"
    assert match_job("Esra no-reply@ablefy.breezy-mail.com", "Re: Ablefy opportunity", ABLEFY_NO, JOBS)["uid"] == "2"
    assert match_job("noreply@join.com", JOIN, JOIN, JOBS)["uid"] == "3"
    assert match_job("no-reply@ashbyhq.com", "Thanks for applying!", "Thanks for applying to Almetra!", JOBS)["uid"] == "4"
    # a newsletter that names no company you applied to, and one naming two companies: no match
    assert match_job("contact@talentglade.com", "5 roles close to your application", "Data roles", JOBS) is None
    assert match_job("news@x.com", "Moss and Statista are hiring", "", JOBS) is None


@pytest.fixture
def store(tmp_path):
    s = Store(f"sqlite:///{tmp_path / 'jobs.db'}")
    for company, title in (("Moss", "Applied AI Engineer"), ("Statista", "Analytics Engineer (m/f/d)"),
                           ("Ablefy", "Data Analyst")):
        job = Job(source="t", external_id=company, company=company, title=title, url=f"https://x/{company}")
        s.save([job])
        s.update(job.uid, status="applied", applied_at="2026-11-10")      # before the emails of these tests
    return s


def _by(store, company):
    return next(j for j in store.list(limit=100) if j["company"] == company)


def test_status_only_moves_forward(store):
    moss = _by(store, "Moss")
    assert apply_reply(store, moss, "received", "Thanks for applying", "2026-11-17") == "note"
    assert _by(store, "Moss")["status"] == "applied"
    assert apply_reply(store, _by(store, "Moss"), "rejected", "Moss - Application Update", "2026-11-23") == "rejected"
    moss = _by(store, "Moss")
    assert moss["status"] == "rejected" and "rejection" in moss["notes"] and "application received" in moss["notes"]
    assert apply_reply(store, moss, "interview", "old invite", "2026-11-20") == "note"     # never backwards
    assert _by(store, "Moss")["status"] == "rejected"
    assert apply_reply(store, _by(store, "Moss"), "interview", "old invite", "2026-11-20") == ""  # same note twice: nothing


class FakeIMAP:
    """Just enough of imaplib.IMAP4_SSL for check_replies."""
    def __init__(self, messages):
        self.messages = messages

    def __call__(self, host):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, *a):
        pass

    def select(self, folder, readonly=False):
        assert readonly is True                    # never changes the mailbox
        return "OK", [b"1"]

    def search(self, *a):
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.messages)))]

    def fetch(self, nums, what):
        if b"," in nums or b"HEADER" in what.encode():
            out = []
            for n in nums.split(b","):
                raw = self.messages[int(n) - 1].as_bytes()
                out += [(n + b" (BODY[HEADER] {1}", raw), b")"]
            return "OK", out
        return "OK", [(nums + b" (BODY[] {1}", self.messages[int(nums) - 1].as_bytes()), b")"]


def _mail(sender, subject, body, n):
    m = EmailMessage()
    m["From"], m["Subject"], m["Message-ID"] = sender, subject, f"<m{n}@x>"
    m["Date"] = "Mon, 23 Nov 2026 08:08:26 +0000"
    m.set_content(body)
    return m


def test_check_replies_end_to_end(store, tmp_path, monkeypatch):
    mails = [_mail("Moss Talent <careers@getmoss.com>", "Moss - Application Update", MOSS, 1),
             _mail("Statista Talent <jobs@statista.com>", "Your application at Statista", INVITE, 2),
             _mail("jobalerts-noreply@linkedin.com", "Ablefy is hiring", "unfortunately ablefy application", 3),
             _mail("contact@talentglade.com", "5 roles close to your application", "Data roles", 4)]
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", FakeIMAP(mails))
    seen = tmp_path / "seen.json"
    changes = check_replies(store, "me@gmail.com", "pw", {"days_back": 14}, seen,
                            skip_senders=["jobalerts-noreply@linkedin.com"])
    assert _by(store, "Moss")["status"] == "rejected"
    assert _by(store, "Statista")["status"] == "interview"
    assert _by(store, "Ablefy")["status"] == "applied"           # job-alert email is ignored
    assert len(changes) == 2
    assert check_replies(store, "me@gmail.com", "pw", {}, seen) == []   # already read: nothing twice


def test_receipt_that_explains_rejections_is_not_a_rejection():
    from jobhunter.inbox import classify
    sandvik = ("Thank you for submitting your application for Data Analyst. Hello! Thank you for applying for a "
               "position with us, this is a confirmation that we received your application. We have a limited "
               "ability to give personal feedback to those who unfortunately don't proceed to the next step of "
               "the process. If that's the case, you'll receive your feedback by e-mail.")
    assert classify(sandvik) == "received"
    assert classify("Unfortunately we have decided not to continue with your application.") == "rejected"
    alva = ("Thank you for interest in Sandvik - please conduct an assessment to complete your application. "
            "Sandvik has invited you to take part in an online assessment as part of a recruitment process")
    assert classify(alva) == "interview"


def test_invitation_after_a_misread_rejection_wins(tmp_path):
    from jobhunter.inbox import apply_reply
    from jobhunter.models import Job
    from jobhunter.storage import Store
    store = Store(f"sqlite:///{tmp_path / 'j.db'}")
    job = Job(source="email", external_id="s", company="Sandvik", title="Data Analyst", url="https://x/s")
    store.save([job])
    store.update(job.uid, status="rejected", notes="[2026-11-24] rejection: Thank you for submitting")
    row = store.get(job.uid)
    assert apply_reply(store, row, "interview", "please conduct an assessment", "2026-11-25") == "interview"
    old = Job(source="email", external_id="o", company="Acme", title="Data Analyst", url="https://x/o")
    store.save([old])
    store.update(old.uid, status="rejected", notes="[2026-11-20] rejection: we regret")
    assert apply_reply(store, store.get(old.uid), "interview", "invite", "2026-11-10") == "note"


def test_talent_pool_and_data_protection_mail_is_not_an_interview():
    from jobhunter.inbox import classify
    constaff = ("Constaff GmbH - Data protection in the application process. First of all, we would like to thank "
                "you for your application and your interest in our company. May we also reach out to you in the "
                "future with suitable project inquiries? If so, we would gladly invite you to become part of our "
                "pool of experts by consenting to the inclusion of your personal data through the feedback portal.")
    assert classify(constaff) == "received"
    assert classify("We would like to invite you to an interview next week.") == "interview"


def test_receipts_with_conditions_and_next_steps():
    from jobhunter.inbox import classify
    geno = ("vielen Dank für Ihre Bewerbung auf die Position: Data Analyst (m/w/d). Wir haben Ihre Unterlagen erhalten "
            "und werden diese sorgfältig prüfen. Sollte Ihr Profil unseren Anforderungen entsprechen, werden wir im "
            "nächsten Schritt auf Sie zukommen. Sollten wir uns innerhalb der nächsten 4 Wochen nicht bei Ihnen gemeldet "
            "haben, gehen Sie bitte davon aus, dass Ihr Profil im Bewerbungsprozess nicht weiter berücksichtigt werden konnte.")
    assert classify(geno) == "received"
    goldbeck = ("vielen Dank für Ihre Bewerbung auf die Stelle Data Engineer. Wir freuen uns sehr über Ihr Interesse. "
                "Im nächsten Schritt werden wir Ihre Unterlagen prüfen und uns bezüglich des weiteren Vorgehens bei Ihnen melden.")
    assert classify(goldbeck) == "received"
    assert classify("Leider müssen wir Ihnen mitteilen, dass wir Sie nicht weiter berücksichtigen können.") == "rejected"
    assert classify("Gerne möchten wir Sie zu einem Vorstellungsgespräch einladen.") == "interview"


def test_receipts_that_describe_the_process_are_not_invitations():
    from jobhunter.inbox import classify
    receipt = ("danke für deine Bewerbung als GTM Engineer (m/w/d)! Wir schauen uns jede Bewerbung persönlich an. "
               "Unser Prozess vorab im Überblick:\n1. Kurzes Kennenlernen (20 Min.)\n2. Personal Fit\n"
               "3. Case Study vor Ort in Berlin\nWenn es passt, laden wir dich zum nächsten Schritt ein.")
    assert classify(receipt) == "received"
    assert classify("wir haben uns entschieden, den Prozess für die Rolle nicht mit dir fortzusetzen.") == "rejected"
    assert classify("Vielen Dank für Ihre Bewerbung. Wenn Ihr Profil passt, möchten wir Sie zu einem Gespräch "
                    "einladen.") == "received"
    assert classify("The next step in the Veeva hiring process is a Rembrandt Personality Assessment.") == "interview"
    assert classify("Hallo, wir möchten dich gerne zu einem Kennenlernen einladen. Bitte wähle einen Termin.") == "interview"
    assert classify("Thank you for your application. We would like to invite you to an interview.") == "interview"


# ---- 19 Dec 2026: four jobs showed "interview" without any invitation
FLACONI = """Nanda Kishore Reddy x flaconi
Dear Nanda Kishore Reddy,

Thank you again for your application and your continued interest in flaconi!

We know you are eager to hear back from us, but we wanted to proactively let you know about a slight slowdown in our recruitment process due to the holiday season.

Our teams will be stepping away for their winter break and will be back in the office, ready to resume hiring activities, starting on 4.1.27.

We will do our best to provide you with an update or feedback during January, once our teams have returned and aligned on the next steps.

We truly appreciate your patience and understanding during this time. In the meantime, we invite you to follow us on LinkedIn ( https://www.linkedin.com/company/flaconi-gmbh/ ) or TikTok ( https://www.tiktok.com/@flaconi ) for a better taste of life at flaconi!

The Talent Acquisition Team wishes you a wonderful holiday season and a Happy New Year!
"""


def test_an_invitation_to_follow_on_social_media_is_not_an_interview():
    assert classify(FLACONI) != "interview"
    assert classify("Wir laden dich ein, uns auf LinkedIn zu folgen. Folge uns auch auf Instagram!") != "interview"
    assert classify("We invite you to visit our careers page and to subscribe to our job alerts.") != "interview"
    # real invitations still count, also when the sentence names LinkedIn
    assert classify("We saw your application via LinkedIn and would like to invite you to an interview.") == "interview"
    assert classify("We would like to invite you to an interview next week. Please pick a time.") == "interview"
    assert classify("Hello Nanda, The next step in the Veeva hiring process is a Rembrandt Personality Assessment. "
                    "Please complete your assessment.") == "interview"


def test_a_role_name_stored_as_the_company_never_matches_an_email():
    """LinkedIn alert jobs are stored as 'Data Engineer (Franklin Fitch)': Ericsson's 'AI & Data Engineer' reminder
    and another firm's 'Application as Data Scientist' made the Franklin Fitch and Hays jobs 'interview'."""
    assert company_keys("Data Engineer (Franklin Fitch)") == ["franklin fitch", "franklin"]
    assert company_keys("Data Scientist (Hays)") == ["hays"]
    assert company_keys("Junior Data Analyst (m/w/d) (ACME Robotics)") == ["acme robotics"]
    assert company_keys("Almetra (formerly Deltia)") == ["almetra", "deltia"]          # unchanged
    assert company_keys("Trade Republic") == ["trade republic", "trade"]               # unchanged
    jobs = [{"uid": "ff", "company": "Data Engineer (Franklin Fitch)", "title": "Franklin Fitch is hiring ...",
             "status": "applied", "applied_at": "2026-12-18"},
            {"uid": "hays", "company": "Data Scientist (Hays)", "title": "Hays is hiring ...",
             "status": "applied", "applied_at": "2026-12-13"}]
    assert match_job("Ericsson <no-reply@ericsson.com>",
                     "Reminder Assessment Invitation for AI & Data Engineer | Early Career Program, 795184",
                     "Please complete your assessment.", jobs) is None
    assert match_job("Careers <careers@example.com>", "Thank you for your Application as Data Scientist - 306140",
                     "We received it.", jobs) is None
    assert match_job("Marius Born <marius.born@franklinfitch.com>", "Your application", "Hello", jobs)["uid"] == "ff"
    assert match_job("Hays <noreply_application@hays.de>", "Hays - Vielen Dank für Ihre Bewerbung", "", jobs)["uid"] == "hays"


def test_an_assessment_is_noted_as_an_assessment_not_as_an_interview_invitation(store):
    moss = _by(store, "Moss")
    assert apply_reply(store, moss, "interview", "Action Required: Complete Your Rembrandt Assessment",
                       "2026-12-13") == "interview"
    notes = _by(store, "Moss")["notes"]
    assert "ASSESSMENT to do: Action Required" in notes and "INTERVIEW invitation" not in notes
    apply_reply(store, _by(store, "Moss"), "interview", "Einladung zum Vorstellungsgespräch", "2026-12-14")
    assert "INTERVIEW invitation: Einladung zum Vorstellungsgespräch" in _by(store, "Moss")["notes"]


# ---- 24 Dec 2026: two more jobs showed "interview" without an invitation (third time: the rule itself was too loose)
GSK = ("Dear Alex, Thank you for your interest in a career with GSK and the GSK Group of Companies. We appreciate "
       "the opportunity to learn more about you through your application submission and supporting documentation. "
       "Your resume will be reviewed by our recruitment team and if you are selected for an interview or further "
       "information is needed, a recruiter will contact you.\n\nTo view or track the status of your application "
       "click the link below to create an account or sign into your existing account.\n\nWe invite you to continue "
       "your job search with us and recommend you apply for other positions which may be of interest to you.")
PAGE_TIPS = ("Hinterlassen Sie einen guten ersten Eindruck und sichern Sie sich ein Vorstellungsgespräch\n"
             "Diese E-Mail wird nicht korrekt angezeigt? Klicken Sie hier, um sie in Ihrem Browser zu öffnen\n"
             "Tipps, um auf Ihren Lebenslauf aufmerksam zu machen\nHallo Alex, Ihr Lebenslauf ist der erste Eindruck "
             "eines potenziellen Arbeitgebers von Ihnen und er entscheidet darüber, ob Sie die erste Auswahlrunde für "
             "ein Vorstellungsgespräch überstehen. Nutzen Sie unseren kostenlosen Leitfaden.\n"
             "Verbessern Sie Ihren Lebenslauf\nSie sind unter folgender Adresse eingetragen: a@b.de\nAbmelden")


def test_a_receipt_that_invites_you_to_keep_searching_is_a_receipt():
    assert classify("CV/Resume Received, Engineer I-A, Data Scientist Engineer\n" + GSK) == "received"
    assert classify("We invite you to explore other open roles and to apply again in the future.") != "interview"
    assert classify("You are invited to create a profile in our candidate portal.") != "interview"
    # a real invitation still counts, with the same verb
    assert classify("We invite you to a 30-minute video call with the hiring manager.") == "interview"
    assert classify("You are invited to complete an online assessment for the Data Analyst role.") == "interview"


def test_a_marketing_email_about_interviews_is_not_an_invitation():
    assert inbox.is_bulk({}, PAGE_TIPS) is True                                   # 'Abmelden', 'im Browser öffnen'
    assert inbox.is_bulk({"List-Unsubscribe": "<mailto:x@y.z>"}, "Hello") is True
    assert inbox.is_bulk({}, GSK) is False
    assert classify("Hebt sich Ihr Lebenslauf von der Masse ab?\n" + PAGE_TIPS, bulk=True) != "interview"
    # a real invitation sent with a mass-mail tool (it has an unsubscribe link) still counts: it asks you to book
    real = "Wir möchten Sie gerne zu einem Gespräch einladen. Bitte wählen Sie einen Termin.\nAbmelden"
    assert classify(real, bulk=True) == "interview"
    # ... and a rejection in a mass mail is still a rejection
    assert classify(DE_NO + "\nAbmelden", bulk=True) == "rejected"


def test_marketing_mail_from_a_recruiter_does_not_set_interview(store, tmp_path, monkeypatch):
    promo = _mail("Statista <news@mail.statista.com>", "Hebt sich Ihr Lebenslauf von der Masse ab?", PAGE_TIPS, 7)
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", FakeIMAP([promo]))
    check_replies(store, "me@gmail.com", "pw", {"days_back": 14}, tmp_path / "seen.json")
    assert _by(store, "Statista")["status"] == "applied"


# ---- 24 Dec 2026, evening: found by checking the server after the fix above was installed
HILTI = ("Your application to Hilti – what’s next\nHi Alex,\nThanks for applying to the Global Trainee Program role "
         "here at Hilti. We’ve received your application and here’s what you can expect next:\n"
         "* Our team does their best to personally review each application.\n"
         "* After reviewing your application, we’ll reach out to let you know the outcome and, if applicable, the "
         "next steps — typically within 2 to 3 weeks.\n"
         "* From application to decision, the full recruitment process normally takes between 3 to 6 weeks.")
ZEPPELIN = ("Guten Tag Alex,\n\nvielen Dank für die Zusendung Ihrer Bewerbung. Nach sorgfältiger Prüfung aller "
            "Bewerbungen müssen wir Ihnen leider mitteilen, dass wir Sie diesmal nicht zur nächsten Phase unseres "
            "Auswahlverfahrens einladen können.\n\nIhr Zeppelin Recruiting Team\n\nZeppelin Energy Solutions GmbH\n"
            "Geschäftsführer: Michael Hierholzer (Vorsitzender), Verena Wolfinger")


def test_typically_is_not_a_call():
    assert classify(HILTI) == "received"                       # 'next steps — typiCALLy' was read as 'next step: call'
    assert classify("We received your application. The next step is a short call with our recruiter.") == "interview"
    assert classify("Our chatbot can schedule a chatbot demo for you. Thanks for applying.") != "interview"


def test_a_first_name_in_the_signature_is_not_a_company():
    """A rejection from Zeppelin (signed 'Geschäftsführer: Michael ...') was booked on the job at Michael Page."""
    page = {"company": "Michael Page", "title": "Data Scientist (m/w/d)", "status": "applied", "uid": "p"}
    subject = "Ihre Bewerbung für die Position Data & Analytics Engineer Energy Solutions (m/w/d)"
    assert match_job("zeppelin@myworkday.com zeppelin@myworkday.com", subject, ZEPPELIN, [page]) is None
    zeppelin = {"company": "Zeppelin Group", "title": "Data & Analytics Engineer Energy Solutions (m/w/d)",
                "status": "rejected", "uid": "z"}
    assert match_job("zeppelin@myworkday.com zeppelin@myworkday.com", subject, ZEPPELIN, [page, zeppelin])["uid"] == "z"
    # the full company name in the text of an application-system email still finds the job
    body = "Thank you for applying to Michael Page. We have received your application."
    assert match_job("no-reply@myworkday.com", "Your application", body, [page])["uid"] == "p"


def test_an_email_about_a_job_that_is_already_rejected_is_not_booked_on_another_job(store, tmp_path, monkeypatch):
    moss = _by(store, "Moss")
    store.update(moss["uid"], status="rejected", notes="[2026-11-23] rejection: Moss - Application Update")
    mail = _mail("Moss Talent <no-reply@greenhouse.io>", "Moss - Application Update",
                 MOSS + "\nWe found you through Statista, by the way.", 9)
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", FakeIMAP([mail]))
    check_replies(store, "me@gmail.com", "pw", {"days_back": 14}, tmp_path / "seen.json")
    assert _by(store, "Statista")["status"] == "applied"
    assert _by(store, "Moss")["status"] == "rejected"


# ---- 24 Dec 2026: six wrong 'interview' jobs in a week. An unclear email no longer changes the status.
def test_only_a_clear_invitation_is_certain():
    for text in (INVITE, "Gerne möchten wir Sie zu einem Vorstellungsgespräch einladen.",
                 "Please book a slot via calendly.com/acme.", "We would like to invite you to an interview next week.",
                 "We invite you to a 30-minute video call with the hiring manager.",
                 "Hallo, wir möchten dich gerne zu einem Kennenlernen einladen. Bitte wähle einen Termin.",
                 "You are invited to complete an online assessment for the Data Analyst role.",
                 "The next step in the Veeva hiring process is a Rembrandt Personality Assessment. Please complete your assessment."):
        assert classify(text) == "interview" and inbox.is_clear_invite(text), text
    for text in ("The next steps may include a phone interview or a case study.",
                 "Our process: first interview, technical interview, offer.",
                 "We are happy to invite you to our careers webinar about the first interview."):
        assert not inbox.is_clear_invite(text), text


def test_an_unclear_email_leaves_the_status_and_asks_you_to_look(store, tmp_path, monkeypatch):
    unclear = _mail("Statista <jobs@statista.com>", "Your application at Statista",
                    "Our process: first interview, technical interview, offer. More soon.", 21)
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", FakeIMAP([unclear]))
    changes = check_replies(store, "me@gmail.com", "pw", {"days_back": 14}, tmp_path / "seen.json")
    row = _by(store, "Statista")
    assert row["status"] == "applied" and "possible invitation, please check the email" in row["notes"]
    assert len(changes) == 1


def test_a_clear_invitation_still_sets_interview(store, tmp_path, monkeypatch):
    mail = _mail("Statista <jobs@statista.com>", "Your application at Statista", INVITE, 22)
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", FakeIMAP([mail]))
    check_replies(store, "me@gmail.com", "pw", {"days_back": 14}, tmp_path / "seen.json")
    assert _by(store, "Statista")["status"] == "interview"


# ---- 24 Dec 2026: rejections that were never booked. Every "no-reply@..." sender counted as the company "Reply".
def _job(uid, company, title, applied="2026-12-10", status="applied"):
    return {"uid": uid, "company": company, "title": title, "applied_at": applied, "status": status, "notes": ""}


MINE = [_job("reply", "Reply Deutschland SE", "(Junior) Data Scientist (m/w/d) - Datenbanken", "2026-12-19"),
        _job("sumup", "SumUp", "Analytics Engineer - Global Fraud Prevention"),
        _job("fi1", "Finanz Informatik GmbH & Co. KG", "Data Analyst Karten & Payment (m/w/d)"),
        _job("fi2", "Finanz Informatik GmbH & Co. KG - Frankfurt am Main", "Data Analyst Karten & Payment (m/w/d)"),
        _job("adv1", "Advantest Europe GmbH", "Global Data Analyst (m/f/d)"),
        _job("adv2", "Advantest Europe GmbH", "Data Analyst - Advanced Analytics & AI (m/f/d)"),
        _job("rhm", "Rheinmetall", "Data Analyst (m/w/d)"),
        _job("orange", "ORANGE Engineering GmbH & Co. KG", "Business Intelligence Analyst (m/w/d)"),
        _job("demant", "Engineering Graduate // Demant Graduate Programme",
             "Demant is hiring for a Engineering Graduate // Demant Graduate Programme role. This is based on your alert"),
        _job("e2m", "Data & Performance Analyst (gn)",
             "Energy2market GmbH (e2m) is hiring for a Data & Performance Analyst (gn) role. This is based on your alert"),
        _job("riverty", "Bertelsmann group (Riverty, Arvato) SmartRecruiters", "Trainee - Central IT (m/f/d)"),
        _job("hcb", "Hamburger Containerboard – Prinzhorn Group", "Datenanalyst (m/w/d)"),
        _job("netto", "Netto Marken-Discount", "(Junior) Analyst Data & Customer Insights (m/w/d)"),
        _job("aldi", "ALDI Nord Group", "Business Analyst (m/w/d)"),
        _job("porter", "Porter", "Data Analyst"), _job("rsm", "RSM", "SMI Data Analyst 1"),
        _job("heringer", "Heringer", "Data Consultant Trainee")]

REAL = [   # (sender, subject, body, job, kind)
    ("SumUp <no-reply@sumup.com>", "Your application for Analytics Engineer - Global Fraud Prevention at SumUp",
     "Thank you for your interest in the role at SumUp. After careful consideration, we’ve decided to proceed with "
     "candidates who meet our needs more closely at this time.", "sumup", "rejected"),
    ("karriere@f-i.de", 'Ihre Bewerbung auf unsere Stellenanzeige "836/B - Data Analyst Karten & Payment (m/w/d)"',
     "nochmals herzlichen Dank für Ihre Bewerbung und das Interesse an einer Tätigkeit in der Finanz Informatik.\n\nNach "
     "Prüfung Ihrer Unterlagen müssen wir Ihnen mitteilen, dass wir Sie bei der Besetzung der ausgeschriebenen Position "
     "nicht mit in die engere Wahl einbeziehen konnten.", "fi1", "rejected"),
    ("Advantest Career Opportunities <jobs@adp.com>", "Your application at Advantest",
     "Thank you for your interest in the position Data Analyst – Advanced Analytics & AI (m/f/d) - 9410 and our company. "
     "After careful review, we are sorry to inform you that we cannot consider your application further.", "adv2", "rejected"),
    ("Jasmin F. <jasmin.external@cc.recruitmail.com>", "Ihre Bewerbung auf die Stelle Data Analyst (m/w/d)",
     "vielen Dank für Ihre Bewerbung bei Rheinmetall. Nach eingehender Prüfung müssen wir Ihnen leider mitteilen, dass wir "
     "diese im weiteren Auswahlprozess nicht berücksichtigen können.", "rhm", "rejected"),
    ("Annika H. <annika@mail.orange-engineering.de>", "Ihre Bewerbung bei der ORANGE Engineering GmbH & Co. KG",
     "Leider müssen wir Ihnen mitteilen, dass wir Sie für die ausgeschriebene Stelle nicht berücksichtigen.", "orange", "rejected"),
    ("Postfach Jobs <jobs@e2m.energy>", "Deine Bewerbung auf die Position Data & Performance Analyst (gn)",
     "Nach einer ersten Sichtung müssen wir Dir leider mitteilen, dass wir deine Bewerbung nicht berücksichtigen können.",
     "e2m", "rejected"),
    ("Riverty Hiring Team <notifications@smartrecruiters.com>", "Your application - Trainee - Central IT (m/f/d)",
     "Thank you for applying for the role! After thoughtful consideration of all applications, we’ve decided not to move "
     "forward with yours. Riverty", "riverty", "rejected"),
    ("Your Recruiting Team <noreply@prinzhorn-holding.com>", "Prinzhorn Group - Vielen Dank für Ihr Interesse",
     "herzlichen Dank für Ihre Bewerbung als Spezialist für Datenanalyse. Ihnen heute absagen zu müssen, ist nicht leicht: "
     "wir werden Ihre Bewerbung im weiteren Auswahlprozess nicht berücksichtigen.", "hcb", "rejected"),
    ("Netto Marken-Discount Stiftung & Co. KG <no-reply-netto@concludis.de>",
     "(Junior) Analyst Data & Customer Insights (m/w/d) - Ihre Bewerbung",
     "vielen Dank fuer Ihre Bewerbungsunterlagen. Nach einer Vorauswahl muessen wir Ihnen zu unserem\nBedauern mitteilen, dass "
     "wir Ihre Bewerbung im nun\nfolgenden Verfahren nicht weiter beruecksichtigen\nkoennen.", "netto", "rejected"),
    ("noreply@aldi-nord.de", "Feedback: Deine Bewerbung für die Position Business Analyst (m/w/d)",
     "nochmals vielen Dank für deine Bewerbung bei ALDI Nord. Nach sorgfältiger Prüfung müssen wir dir leider mitteilen, dass "
     "wir zurzeit keine Möglichkeit sehen, dich in der ausgeschriebenen Stelle einzusetzen.", "aldi", "rejected"),
    ("rsm@myworkday.com", "Thank you from RSM", "Thank you for your interest in the SMI Data Analyst 1 position with RSM. "
     "We have decided to pursue other candidates for this position. Please do not reply to this message.", "rsm", "rejected"),
    ("Jobs <jobs@heringer-consulting.de>", "AW: Application for Data Consultant Trainee (m/w/d) — Berlin",
     "Leider müssen wir dir mitteilen, dass wir deine Bewerbung nicht weiter berücksichtigen können.", "heringer", "rejected"),
    ("Wall GmbH (via softgarden) <notifications@app.softgarden.io>", "Wall GmbH | Deine Bewerbung als Data Engineer",
     "vielen Dank für Deine Bewerbung. Leider müssen wir Dir mitteilen, dass Deine Bewerbung nicht in die engere Auswahl "
     "gekommen ist.", None, "rejected"),
]


@pytest.mark.parametrize("sender,subject,body,uid,kind", REAL, ids=[r[0][:24] for r in REAL])
def test_real_rejections_reach_their_job(sender, subject, body, uid, kind):
    assert classify(f"{subject}\n{body}") == kind
    hit = match_job(sender, subject, body, MINE)
    assert (hit or {}).get("uid") == uid


def test_no_reply_senders_are_not_the_company_reply():
    for sender in ("noreply_application@hays.de", "do_not_reply@successfactors.eu", "No Reply <no-reply@welo.com>"):
        assert match_job(sender, "Your application", "Thank you for your application.", MINE) is None
    assert match_job("Reply <careers@reply.com>", "Your application", "Thank you.", MINE)["uid"] == "reply"


def test_a_name_inside_another_word_is_not_the_company():
    assert match_job("Support <support@acme.com>", "Our reporter visits you", "Application news for supporters", MINE) is None


def test_an_email_from_before_the_application_is_not_about_it():
    old = match_job("Reply <careers@reply.com>", "Your application", "Thank you.", MINE, day="2026-12-13")
    assert old is None
    assert match_job("SumUp <x@sumup.com>", "Your application", "Thank you.", MINE, day="2026-12-22")["uid"] == "sumup"


def test_a_rejection_closes_every_copy_of_the_same_application(tmp_path, monkeypatch):
    s = Store(f"sqlite:///{tmp_path / 'x.db'}")
    for i, company in enumerate(("Finanz Informatik GmbH & Co. KG", "Finanz Informatik GmbH & Co. KG - Frankfurt am Main")):
        j = Job("x", str(i), company, "Data Analyst Karten & Payment (m/w/d)", f"https://f-i.de/{i}")
        s.save([j])
        s.update(j.uid, status="applied", applied_at="2026-11-20")
    other = Job("x", "9", "Finanz Informatik GmbH & Co. KG", "Java Entwickler", "https://f-i.de/9")
    s.save([other])
    s.update(other.uid, status="applied", applied_at="2026-11-20")
    mail = _mail("karriere@f-i.de", REAL[1][1], REAL[1][2], 31)
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", FakeIMAP([mail]))
    check_replies(s, "me@gmail.com", "pw", {"days_back": 14}, tmp_path / "seen.json")
    status = {r["title"]: [] for r in s.list(limit=10)}
    for r in s.list(limit=10):
        status[r["title"]].append(r["status"])
    assert status == {"Data Analyst Karten & Payment (m/w/d)": ["rejected", "rejected"], "Java Entwickler": ["applied"]}


def test_good_news_is_not_read_as_a_rejection():
    for t in ("Leider müssen wir Ihnen mitteilen, dass sich der Prozess um eine Woche verzögert. Ihre Bewerbung ist weiter im Rennen.",
              "Thank you for applying. We received your application and will proceed with candidates who fit within 2 weeks.",
              "Vielen Dank für Ihre Bewerbung. Wir prüfen Ihre Unterlagen. Falls wir Sie nicht berücksichtigen können, melden wir uns."):
        assert classify(t) != "rejected", t


def test_two_roles_at_one_company_and_short_names():
    jobs = [_job("sap", "PwC", "Trainee SAP Data Analytics & AI - Public S...", "2026-12-13"), _job("dtds", "PwC", "Associate DTDS"),
            _job("kws", "KWS SAAT SE & Co. KGaA", "Data Analyst (m/w/d)"),
            _job("charite", "Charité - Berlin-Mitte", "BI Analyst (d/w/m)"), _job("bbg", "Berlin Brands Group", "Data Analyst")]
    body = "Many thanks for applying to Associate – Deal Advisory – Deals Tech & Data Solutions (DTDS). We regret to inform you"
    assert match_job("pwc@myworkday.com", "PwC job application: Progress update", body, jobs)["uid"] == "dtds"
    assert match_job("KWS Recruiting <do_not_reply@successfactors.eu>", "Your application to KWS",
                     "Data Analyst (m/f/d) position at KWS. We regret", jobs)["uid"] == "kws"
    assert match_job("LinkedIn <x@y.com>", "Analyst in Berlin-Mitte", "Jobs in Berlin", jobs) is None
    assert match_job("Berlin Brands Group <hr@bbg.com>", "Your application", "Thanks", jobs)["uid"] == "bbg"


def test_a_senders_first_name_is_not_a_company():
    jobs = [_job("mp", "Michael Page", "Data Scientist (m/w/d)")]
    assert match_job("Michael from Techjobs <app@techjobs.example>", "40 new Data jobs", "Data Scientist", jobs) is None
    assert match_job("Michael Page <x@michaelpage.de>", "Ihre Bewerbung", "Danke", jobs)["uid"] == "mp"


# ---- invitations and receipts of an independent review (24 Dec 2026)
REVIEW_INVITES = ['We would like to invite you to an interview for the Data Analyst position.',
 "We'd love to schedule a call with you next week. When are you available?",
 'Are you available for a 30-minute call on Tuesday at 10:00?',
 "I'd like to set up a first interview with you. Please let me know your availability.",
 'Could you please share your availability for a short introductory call?',
 'We were impressed by your profile and would like to get to know you in a video call.',
 'Please find a time that works for you here: https://meetings.hubspot.com/anna',
 'Please use the link below to schedule your interview.',
 'Please select a suitable time slot for your interview via the link below.',
 'You have been selected for the next round. Please book a slot here.',
 'We would like to move forward with your application and invite you to a technical interview.',
 'We are happy to invite you for a first conversation with our hiring manager.',
 'Your interview is confirmed for Monday, 12 January at 14:00 via Microsoft Teams.',
 'Thank you for your application. We would like to invite you to a video interview on 12 January.',
 'Please complete the HackerRank test within 5 days.',
 'Please complete the online assessment by Friday.',
 'Next steps: a phone screen with our recruiter. What times suit you?',
 'We would like to speak with you about the role. Do you have time on Thursday?',
 'Gerne möchten wir Sie zu einem persönlichen Gespräch einladen.',
 'Wir möchten Sie gerne zu einem Vorstellungsgespräch einladen.',
 'Gerne würden wir dich in einem ersten Gespräch kennenlernen.',
 'Wir würden Sie gerne persönlich kennenlernen. Wann hätten Sie Zeit?',
 'Wir laden Sie herzlich zu einem Vorstellungsgespräch am 12.01.2027 ein.',
 'Wir laden dich zu einem ersten Kennenlernen per Teams ein.',
 'Hiermit laden wir Sie zum Bewerbungsgespräch ein.',
 'Hast du nächste Woche Zeit für ein kurzes Telefonat?',
 'Bitte teilen Sie uns mit, welcher Termin Ihnen passt: Montag 10 Uhr oder Dienstag 14 Uhr.',
 'Bitte buchen Sie einen Termin über folgenden Link.',
 'Über diesen Link kannst du dir direkt einen Termin aussuchen.',
 'Einladung zum Vorstellungsgespräch',
 'Einladung zum Erstgespräch',
 'Einladung zum Telefoninterview als Data Analyst',
 'Einladung zu einem digitalen Kennenlerngespräch',
 'Ihre Bewerbung hat uns überzeugt. Gerne möchten wir mit Ihnen ein Telefoninterview führen.',
 'Vielen Dank für Ihre Bewerbung. Wir möchten Sie gerne näher kennenlernen und schlagen ein Teams-Gespräch am 8. '
 'Januar vor.',
 'Vielen Dank für Ihre Bewerbung. Gerne laden wir Sie zu einem Gespräch ein.',
 'Vielen Dank für Ihre Bewerbung. Wann passt Ihnen ein kurzes Telefonat?',
 'Thank you for applying. I would like to have a quick chat with you. When would suit you?',
 "Thank you for your application. We'd like to schedule an interview with you. Which day works?",
 'If you are interested, we would like to invite you to an interview next week.',
 'Wenn Sie möchten, laden wir Sie gerne zu einem Vorstellungsgespräch ein.',
 'Falls der Termin nicht passt, melden Sie sich. Wir laden Sie zum Vorstellungsgespräch am Montag ein.',
 'We would like to invite you to an interview. Unfortunately our office is closed, therefore we can not offer you '
 'parking.',
 'Termineinladung: Interview mit Contoso GmbH',
 'Wir freuen uns, Sie zu einem Interview einzuladen.',
 'Wir haben uns für Sie entschieden, das Gespräch findet nicht vor Ort, sondern online statt. Einladung zum '
 'Interview.',
 'Wir haben uns entschieden, dich kennenzulernen, falls du nicht schon ein anderes Angebot hast. Einladung zum '
 'Gespräch.']
REVIEW_RECEIPTS = ['Thank you for your application. We will review it. In the next step we may invite you to an interview.',
 'Thank you for applying! Our process: 1. Application 2. We invite you to a phone call 3. You take a test',
 'Thank you for your application. Shortlisted candidates will be invited to an interview.',
 'Danke für deine Bewerbung. Bei Fragen kannst du gerne einen Termin vereinbaren.',
 'Vielen Dank für Ihre Bewerbung. Bei positiver Prüfung möchten wir Sie gerne zu einem Gespräch einladen.',
 'Thanks for applying. Once reviewed, you will be invited to complete the assessment.',
 'Thank you for applying. We take the evaluation of your documents seriously. We start the evaluation now.',
 'We take the time to start the evaluation of your application. Thank you for your application.']


@pytest.mark.parametrize("text", REVIEW_INVITES)
def test_real_invitations_are_found(text):
    """At least a message to look at the email; what may change the status is tested below."""
    assert classify(text) == "interview"


@pytest.mark.parametrize("text", [
    "Wir laden Sie herzlich zu einem Vorstellungsgespräch am 12.01.2027 ein.", "Einladung zum Telefoninterview als Data Analyst",
    "Vielen Dank für Ihre Bewerbung. Gerne laden wir Sie zu einem Gespräch ein.", "Hiermit laden wir Sie zum Bewerbungsgespräch ein.",
    "We would like to invite you to an interview for the Data Analyst position.", "Please complete the online assessment by Friday.",
    "Your interview is confirmed for Monday, 12 January at 14:00 via Microsoft Teams.",
    "You have been selected for the next round. Please book a slot here.", "Einladung zum Erstgespräch",
    "Unfortunately our team is out on Friday, so please book a slot via calendly.com/acme."])
def test_unmistakable_invitations_set_the_status(text):
    assert classify(text) == "interview" and inbox.is_clear_invite(text)


@pytest.mark.parametrize("text", [
    "Leider passt Ihr Profil nicht. Wir würden Sie gerne für andere Stellen kennenlernen.",
    "Vielen Dank für Ihre Bewerbung. Wir prüfen Ihre Unterlagen und laden Sie bei Interesse zu einem Gespräch ein.",
    "Thank you for applying. We would like to have some more documents from you.",
    "Haben Sie kurz Zeit für unsere Umfrage zum Bewerbungsprozess?",
    "Unfortunately we will not invite you to an interview for this position.",
    "Thanks for applying. If your profile fits, we will invite you to an interview.",
    "Passt dein Profil, laden wir dich zu einem Interview ein. Danach folgt ein Kennenlernen im Team.",
    "Tipps für Ihr Vorstellungsgespräch: So überzeugen Sie im Interview.",
    "We are looking forward to reviewing your application. Our recruiters have a call every week about new applicants."])
def test_these_never_set_the_status(text):
    assert not inbox.is_clear_invite(text)


@pytest.mark.parametrize("text", ["Passt Ihnen Dienstag um 14 Uhr für ein Gespräch?", "Can we talk on Wednesday at 3 pm?",
                                  "We have scheduled your interview for 7 January", "Bitte nennen Sie uns zwei Terminvorschläge"])
@pytest.mark.parametrize("lead", ["", "Vielen Dank für Ihre Bewerbung. "])
def test_other_ways_to_ask_at_least_send_a_message(text, lead):
    assert classify(lead + text) == "interview"


# ---- wrong bookings found by the second review: (sender, subject, body, jobs, expected uid)
def _j(company, title="Data Analyst", applied="2026-12-01", status="applied", uid=None, location=""):
    return {**_job(uid or f"{company}/{title}", company, title, applied, status), "location": location}


BOOKINGS = [
    ("Acme <hr@acme.de>", "Your application: DB Administrator", "", [_j("DB")], None),
    ("Acme <hr@acme.de>", "Absage: SAP Consultant", "", [_j("SAP", "Data Engineer")], None),
    ("Otto Meier <otto.meier@acme.de>", "Ihre Bewerbung", "", [_j("Otto")], None),
    ("Lisa Porter <lisa.porter@acme.com>", "Your application", "", [_j("Porter")], None),
    ("Acme <x@acme.io>", "Next steps for your application", "", [_j("Next")], None),
    ("Acme Recruiting Team <x@acme.io>", "Your application", "", [_j("Team")], None),
    ("Acme <hr@acme.de>", "Your application - see career page", "", [_j("Page")], None),
    ("Schmidt <michael@acme.de>", "Ihre Bewerbung", "", [_j("Michael Page")], None),
    ("HR <x@db.com>", "Ihre Bewerbung bei der Deutsche Bank", "", [_j("Deutsche Bahn")], None),
    ("Berliner Volksbank <x@bv.de>", "Ihre Bewerbung", "", [_j("Berliner Sparkasse")], None),
    ("Anna <anna@hays.de>", "Absage: Controller (m/w/d)", "", [_j("Hays", "Data Engineer")], None),
    ("x <hr@metropolis.de>", "Your application", "", [_j("Metro")], None),
    ("HR <hr@acme.de>", "Absage: Senior Data Analyst", "", [_j("Acme"), _j("Acme", "Senior Data Analyst")], "Acme/Senior Data Analyst"),
    ("x <no-reply@bosch.com>", "Ihre Bewerbung als Data Analyst", "", [_j("Robert Bosch GmbH")], "Robert Bosch GmbH/Data Analyst"),
    ("Mueller <hr@mueller.de>", "Ihre Bewerbung", "", [_j("Müller")], "Müller/Data Analyst"),
    ("Acme <acme@m.personio.de>", "Ihre Bewerbung bei Acme", "", [_j("Personio"), _j("Acme")], "Acme/Data Analyst"),
    ("EY Careers <careers@ey.com>", "Your application", "", [_j("EY")], "EY/Data Analyst"),
    ("HR <hr@acme.de>", "Absage: Data Analyst", "Standort Berlin",
     [_j("Acme", applied="2026-12-10", uid="Ham", location="Hamburg"), _j("Acme", uid="Ber", location="Berlin, Germany")], "Ber"),
]


@pytest.mark.parametrize("sender,subject,body,jobs,uid", BOOKINGS, ids=[f"{b[0][:18]}-{b[1][:20]}" for b in BOOKINGS])
def test_an_email_is_booked_on_the_right_job_or_on_none(sender, subject, body, jobs, uid):
    assert (match_job(sender, subject, body, jobs, day="2026-12-20") or {}).get("uid") == uid


def test_one_no_only_closes_copies_of_the_same_application():
    from jobhunter.inbox import same_application as same
    a = _j("Acme", uid="a", location="Berlin")
    assert [x["uid"] for x in same(a, [a, _j("Acme - Berlin", uid="b"), _j("Acme", uid="c", location="Hamburg"),
                                       _j("Acme", uid="d", status="interview"), _j("Acme Partners", uid="e")])] == ["b"]
    assert same(_j("Hays", uid="x"), [_j("Hays", uid="y")]) == []                # another client of the recruiter


@pytest.mark.parametrize("text", REVIEW_RECEIPTS)
def test_receipts_that_describe_the_process_are_not_invitations(text):
    assert not inbox.is_clear_invite(text)


@pytest.mark.parametrize("text", [
    "We've looked through your background, and while we enjoyed learning about you, we won’t be moving to the next stage of the process.",
    "Unfortunately we won't be able to progress your application.", "We have decided not to progress your application further.",
    "You have not been selected for this role.", "Your profile was not shortlisted.", "We won't be taking your application further.",
    "We are unable to move forward with your application.", "The role has been filled.",
    "Ihre Bewerbung passt leider nicht zu unserem Profil. Vielen Dank für Ihre Bewerbung."])
def test_more_ways_to_say_no(text):
    assert classify("Your application\n" + text) == "rejected"


@pytest.mark.parametrize("text", [
    "Thank you for applying. If you have not been selected, we will let you know.",
    "Thank you for your application. Only shortlisted candidates will be contacted.",
    "Vielen Dank für Ihre Bewerbung. Leider können wir Ihnen noch keinen genauen Termin nennen."])
def test_receipts_with_no_in_them_are_not_rejections(text):
    assert classify("Your application\n" + text) == "received"


def test_a_reference_number_in_front_is_not_part_of_the_title():
    a, b = _j("Finanz Informatik GmbH & Co. KG", "836/B - Data Analyst Karten & Payment (m/w/d)", uid="a"), \
        _j("Finanz Informatik GmbH & Co. KG", "Data Analyst Karten & Payment (m/w/d)", uid="b")
    from jobhunter.inbox import same_application
    assert [x["uid"] for x in same_application(a, [a, b])] == ["b"]


def _booked(text):
    """What check_replies does with an email: the status it sets, or 'maybe' (only a message)."""
    kind = classify(text)
    return "maybe" if kind == "interview" and not inbox.is_clear_invite(text) else kind


@pytest.mark.parametrize("text", [
    "We would like to invite you to an interview. Another candidate who joined last year will be there too.",
    "Your interview is confirmed for 9 January at 10:00. Please note that parking is no longer available on site.",
    "Please complete the coding challenge by Sunday. We look at other candidates who take it too.",
    "Einladung zum Vorstellungsgespräch: Fahrtkosten können Ihnen leider nicht erstattet werden.",
    "Wir laden Sie zum Vorstellungsgespräch ein. Fahrtkosten können wir nicht übernehmen. Eine Absage bitte bis 24 Stunden vorher.",
    "Einladung zum Interview. Wir werden Ihnen keine Reisekosten erstatten.",
    "We'd like to invite you to an interview. We cannot offer you travel costs.",
    "Nach Prüfung Ihrer Unterlagen laden wir Sie zu einem Gespräch am 8. Januar ein.",
    "After a careful review we would like to invite you to an interview.",
])
def test_a_real_invitation_is_never_a_rejection(text):
    assert _booked(text) == "interview"


@pytest.mark.parametrize("text", [
    "Thank you for your application. Only selected candidates will be contacted; not selected applicants will be informed by email.",
    "Eingangsbestätigung: Wir haben Ihre Bewerbung erhalten. Sie erhalten in jedem Fall eine Zusage oder Absage von uns.",
    "Vielen Dank für Ihre Bewerbung. Wir können Ihnen leider nicht sagen, wie lange die Prüfung dauert.",
    "Vielen Dank für Ihr Interesse. Wir werden Ihnen keine Unterlagen per Post zurücksenden. Ihre Bewerbung ist eingegangen.",
    "We have received your application. We are reviewing it along with other candidates who applied.",
    "Vielen Dank für Ihre Bewerbung. Der Bewerbungsprozess: Zuerst prüfen wir Ihre Unterlagen, dann laden wir Sie zu einem Gespräch ein.",
    "Thank you for your application. After the CV screening, we invite you to a video interview and then to a case study.",
    "Vielen Dank für Ihre Bewerbung. Wir möchten Sie um etwas Geduld bitten, bis wir Sie zum Gespräch einladen.",
])
def test_a_receipt_stays_a_receipt(text):
    assert _booked(text) == "received"


@pytest.mark.parametrize("text", [
    "Your interview is scheduled to be cancelled, as the role was closed.",
    "Ihr Vorstellungsgespräch am Montag muss abgesagt werden. Die Einladung zum Interview entfällt.",
])
def test_a_cancelled_interview_is_not_an_interview(text):
    assert _booked(text) != "interview"


@pytest.mark.parametrize("text", [
    "Vielen Dank für Ihre Bewerbung. Leider können wir Ihnen die Stelle nicht anbieten.",
    "Vielen Dank für Ihre Bewerbung. Leider müssen wir Ihnen eine Absage erteilen.",
    "Vielen Dank für Ihre Bewerbung. Wir können Ihnen leider keine positive Rückmeldung geben.",
    "Thank you for applying. Unfortunately we cannot offer you a position at this time.",
    "Thank you for your application. The position is no longer available.",
    "Thank you for applying. We have decided on other candidates whose experience is closer.",
    "Subject: Einladung zum Interview\nThank you for the interview. We regret to inform you that we chose another person.",
    "Thank you for the interview. After careful consideration we have chosen someone else for the role.",
    "Leider hat es diesmal nicht gereicht. Danke für das nette Kennenlernen am Montag.",
    "We regret to inform you that after carefully reviewing your application we have decided to move forward with candidates whose backgrounds more closely align.",
    "After reviewing all applications we have decided to proceed with candidates who applied earlier. We will not be moving forward with yours.",
])
def test_a_real_no_is_still_a_no(text):
    assert _booked(text) == "rejected"


@pytest.mark.parametrize("text", [
    "Data Engineer Berlin Interview Tips Next Step Karriere Python SQL Remote Vollzeit Jetzt bewerben " * 60,
    "interview next step " * 300, "entschieden sie möchten " * 200, "wir laden sie " * 300, "a" * 4000,
])
def test_long_text_without_full_stops_is_read_quickly(text):
    start = time.process_time()
    classify(text[:4000])
    inbox.is_clear_invite(text[:4000])
    assert time.process_time() - start < 3


BUERGERAMT = ("Terminerinnerung\nGuten Tag, hiermit erinnern wir Sie an Ihren Termin: Montag, 14. Dezember um 09:12 Uhr, Bürgeramt, "
              "12307 Berlin. Absage-Code: x1. Änderungs-/Absage-Link: https://service.berlin.de/termin/ Sollten Sie den Termin nicht "
              "wahrnehmen können, sagen Sie ihn bitte ab.")


def test_an_appointment_at_the_town_hall_is_not_a_rejection_from_a_company_in_that_town():
    """24 Dec 2026: the reminder of buergeramt@ba-ts.berlin.de made 'DIN - Berlin' rejected."""
    jobs = [{"uid": 1, "company": "DIN - Berlin", "title": "Data Analyst (m/w/d)", "status": "applied", "applied_at": "2026-12-08", "location": "Berlin"}]
    assert classify(BUERGERAMT) == ""
    assert match_job("Bürgeramt <amt@ba-ts.berlin.de>", "Terminerinnerung", BUERGERAMT, jobs, "2026-12-12") is None
    assert match_job("DIN Karriere <karriere@din.de>", "Ihre Bewerbung", "Leider", jobs, "2026-12-12")["uid"] == 1
    other = [{**jobs[0], "company": "Stadtwerke Potsdam - Frankfurt am Main"}]
    assert match_job("Amt <amt@stadt.frankfurt.de>", "Termin", "Hallo", other, "2026-12-12") is None


def test_not_enough_for_the_next_round_is_a_no():
    assert classify("Vielen Dank für deine Bewerbung. Leider hat es dieses Mal nicht für die nächste Runde gereicht.") == "rejected"


def test_an_employer_that_answers_from_its_job_alert_address_is_read(store, tmp_path, monkeypatch):
    """24 Dec 2026: PwC sends its rejections from recruiting@jobalerts-de.pwc.com; they were taken for a job board."""
    no = "Vielen Dank für deine Bewerbung. Wir bedauern, dass wir dir die Position Data Analyst nicht anbieten können. Bitte verstehe unsere Absage nicht als Abwertung."
    mails = [_mail("Dein Karriere Team <recruiting@jobalerts-de.ablefy.com>", "Deine Bewerbung bei Ablefy", no, 31),
             _mail("Moss jobs <jobalerts-noreply@linkedin.com>", "Your application at Moss", no, 32),
             _mail("Job board <info@jobalert.example.com>", "Your application at Statista", no, 33)]
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", FakeIMAP(mails))
    check_replies(store, "me@gmail.com", "pw", {"days_back": 14}, tmp_path / "seen.json")
    assert [_by(store, c)["status"] for c in ("Ablefy", "Moss", "Statista")] == ["rejected", "applied", "applied"]
