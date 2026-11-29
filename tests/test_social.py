from jobhunter import social


def test_job_links_are_picked_from_posts():
    links = ["https://www.linkedin.com/feed/", "https://lnkd.in/abc",
             "https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Fjobs.lever.co%2Facme%2F123",
             "https://job-boards.greenhouse.io/datacorp", "https://www.instagram.com/explore/tags/jobs/",
             "https://example.com/blog/post"]
    text = "Great list of sites: englishjobs.de and berlinstartupjobs.com/engineering, also www.recipes.com"
    found = social.job_links(links, text)
    assert "https://jobs.lever.co/acme/123" in found
    assert "https://job-boards.greenhouse.io/datacorp" in found
    assert any("berlinstartupjobs.com" in u for u in found) and any("englishjobs.de" in u for u in found)
    assert not any("linkedin" in u or "instagram" in u or "recipes" in u or "example.com" in u for u in found)


def test_finds_are_saved_without_people_and_boards_added(tmp_path, monkeypatch):
    monkeypatch.setattr(social, "DATA_DIR", tmp_path)
    import jobhunter.discovery as d
    monkeypatch.setattr(d, "learn", lambda items, *a, **k: sum(1 for i in items if "greenhouse" in i["url"]))
    added, new = social.save_finds(["https://job-boards.greenhouse.io/datacorp", "https://englishjobs.de/jobs/x"],
                                   "https://www.linkedin.com/search/results/content/?keywords=x")
    assert (added, new) == (1, 2)
    rows = social.finds()
    assert {r["site"] for r in rows} == {"job-boards.greenhouse.io", "englishjobs.de"}
    assert rows[0]["where"] == "LinkedIn"


def test_off_unless_switched_on(capsys):
    from types import SimpleNamespace
    from jobhunter.__main__ import cmd_social
    cmd_social(SimpleNamespace(login=False), SimpleNamespace(config={}))
    assert "off" in capsys.readouterr().out
