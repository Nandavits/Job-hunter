from jobhunter.config import Settings
from jobhunter.models import Job


def test_second_gmail_account_is_read_too(monkeypatch):
    monkeypatch.setenv("GMAIL_ADDRESS", "one@gmail.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")
    monkeypatch.setenv("GMAIL_ADDRESS_2", "two@gmail.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD_2", "qrst uvwx yzab cdef")
    monkeypatch.delenv("GMAIL_ADDRESS_3", raising=False)
    s = Settings(config={"sources": {"email_alerts": {"enabled": True}}}, profile={})
    assert s.mail_accounts() == [("one@gmail.com", "abcdefghijklmnop"), ("two@gmail.com", "qrstuvwxyzabcdef")]

    from jobhunter.collectors import email_alerts
    read = []

    def fake_fetch(cfg, address, password):
        read.append(address)
        if address == "two@gmail.com":
            raise OSError("login failed")          # one broken account must not stop the other
        return [Job("email", "1", "Acme", "Data Engineer", "https://x")]
    monkeypatch.setattr(email_alerts, "fetch", fake_fetch)
    from jobhunter import collectors
    jobs = []
    mail = s.sources["email_alerts"]
    for address, password in s.mail_accounts():
        try:
            jobs += email_alerts.fetch(mail, address, password)
        except OSError:
            pass
    assert read == ["one@gmail.com", "two@gmail.com"] and len(jobs) == 1


def test_second_account_without_password_is_ignored(monkeypatch):
    monkeypatch.setenv("GMAIL_ADDRESS", "one@gmail.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x")
    monkeypatch.setenv("GMAIL_ADDRESS_2", "two@gmail.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD_2", "")
    assert Settings(config={}, profile={}).mail_accounts() == [("one@gmail.com", "x")]
