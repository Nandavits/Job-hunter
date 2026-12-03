from jobhunter.config import Settings
from jobhunter.models import Job
from jobhunter.storage import Store


def test_terminal_and_dashboard_use_the_same_list(monkeypatch, tmp_path):
    from jobhunter import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(config, "docker_db_running", lambda timeout=0.5: False)
    s = Settings(config={}, profile={})
    assert s.database_url == f"sqlite:///{tmp_path / 'jobs.db'}"                # Docker off: the file
    monkeypatch.setattr(config, "docker_db_running", lambda timeout=0.5: True)
    assert s.database_url == config.DOCKER_DB                                      # Docker on: Docker's list
    monkeypatch.setenv("DATABASE_URL", config.DOCKER_DB)
    monkeypatch.setattr(config, "docker_db_running", lambda timeout=0.5: False)
    assert s.database_url.startswith("sqlite")                                     # set, but Docker is off
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/jobhunter")
    assert s.database_url.endswith("@db:5432/jobhunter")                           # inside Docker: as given


def test_jobs_the_terminal_saved_show_up_on_the_dashboard(tmp_path, monkeypatch):
    from jobhunter import config, dashboard
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    file_list = Store(f"sqlite:///{tmp_path / 'jobs.db'}")
    job = Job("arbeitnow", "1", "Acme", "Data Analyst", "https://x/1")
    file_list.save([job])
    file_list.update(job.uid, status="prepared")
    docker_list = Store(f"sqlite:///{tmp_path / 'docker.db'}")       # stands in for Docker's database
    settings = type("S", (), {"database_url": "postgresql+psycopg://x@127.0.0.1:5433/jobhunter"})()
    assert dashboard.import_terminal_jobs(docker_list, settings) == 1
    assert docker_list.get(job.uid)["status"] == "prepared"
    assert dashboard.import_terminal_jobs(docker_list, settings) == 0               # only once
