"""Load test for Job Hunter for many users.

    python scripts/multi_loadtest.py seed  --db <owner url> --users 100 --jobs 3000
    python scripts/multi_loadtest.py match --db <owner url>          (workers must be running)
    python scripts/multi_loadtest.py http  --urls http://localhost:8080 --users 100 --rounds 10

seed:  100 test users (loadtest-N@example.com, password "load test pw 1") and 3000 fake job ads.
match: queues one scoring task per user and times how long the workers need for all of them.
http:  every user signs in and opens their pages at the same time; prints speed, errors and which API copy
       answered (shows the load balancer spreading the work).
"""
import argparse
import asyncio
import collections
import random
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TITLES = ["Data Engineer", "Junior Data Engineer", "Analytics Engineer", "Data Analyst", "BI Developer",
          "Python Developer", "Machine Learning Engineer", "Backend Engineer", "Nurse", "Sales Manager",
          "Accountant", "Werkstudent Data", "Cloud Engineer", "DevOps Engineer", "Chef"]
SKILLS = ["Python", "SQL", "dbt", "Airflow", "Spark", "AWS", "Azure", "Power BI", "Tableau", "Kafka", "Docker"]
PROFILE = """personal:
  first_name: Test{n}
  last_name: User
skills:
{skills}
"""
CONFIG = """search:
  from_profile: false
  title_keywords: [{titles}]
  min_score: 0
  anywhere_in_germany: true
"""


def seed(db: str, n_users: int, n_jobs: int) -> None:
    from jobhunter.models import Job
    from jobhunter.multiuser import schema
    from jobhunter.multiuser.collect import save_postings
    from jobhunter.multiuser.security import hash_password, new_id
    engine = schema.make_engine(db)
    schema.migrate(engine)
    rnd = random.Random(7)
    pw = hash_password("load test pw 1")
    with engine.begin() as conn:
        conn.execute(schema.users.delete().where(schema.users.c.email.like("loadtest-%")))
        for i in range(n_users):
            uid = new_id()
            conn.execute(schema.users.insert().values(
                id=uid, email=f"loadtest-{i}@example.com", password_hash=pw, email_verified=True, role="user",
                session_version=1, region="germany", matched_upto=0, daily_tailor_limit=0, disabled=False,
                created_at=time.time()))
            skills = "\n".join(f"  - {s}" for s in rnd.sample(SKILLS, 5))
            titles = ", ".join(t.lower() for t in rnd.sample(TITLES[:8], 3))
            conn.execute(schema.profiles.insert().values(user_id=uid, profile_yaml=PROFILE.format(n=i, skills=skills),
                                                         config_yaml=CONFIG.format(titles=titles)))
    jobs = []
    for j in range(n_jobs):
        words = rnd.sample(SKILLS, 4)
        desc = (f"We are looking for a colleague who works with {', '.join(words)}. "
                f"You have 1-2 years of experience. English is our working language. " * 4)
        jobs.append(Job(source="loadtest", external_id=str(j), company=f"Company {j % 400}",
                        title=rnd.choice(TITLES), url=f"https://example.com/jobs/{j}", location="Berlin",
                        description=desc))
    t = time.time()
    new = save_postings(engine, jobs, "germany")
    print(f"seeded {n_users} users, {new} job ads in {time.time() - t:.1f}s")


def match(db: str) -> None:
    from sqlalchemy import func, select
    from jobhunter.multiuser import queue, schema
    engine = schema.make_engine(db)
    with engine.connect() as conn:
        ids = [r[0] for r in conn.execute(select(schema.users.c.id).where(schema.users.c.email.like("loadtest-%")))]
    start = time.time()
    with engine.begin() as conn:
        for uid in ids:
            queue.enqueue(conn, "match", {}, uid, dedupe_key=f"match:{uid}:load:{int(start)}")
    while True:
        with engine.connect() as conn:
            left = conn.execute(select(func.count()).select_from(schema.tasks).where(
                schema.tasks.c.status.in_(["queued", "running"]), schema.tasks.c.kind == "match")).scalar()
            workers = conn.execute(select(func.count(func.distinct(schema.tasks.c.locked_by)))
                                   .where(schema.tasks.c.status == "running")).scalar()
        if not left:
            break
        print(f"  {left} tasks left, {workers} workers busy")
        time.sleep(2)
    took = time.time() - start
    with engine.connect() as conn:
        n = conn.execute(select(func.count()).select_from(schema.matches)).scalar()
        done = conn.execute(select(schema.tasks.c.locked_by, func.count()).where(schema.tasks.c.status == "done")
                            .group_by(schema.tasks.c.locked_by)).all()
    print(f"scored jobs for {len(ids)} users in {took:.1f}s ({took / max(1, len(ids)):.2f}s per user); {n} matches")
    print("tasks per worker:", dict(done) if done else "(worker names cleared)")


def cleanup(db: str) -> None:
    from jobhunter.multiuser import schema
    engine = schema.make_engine(db)
    with engine.begin() as conn:
        n = conn.execute(schema.users.delete().where(schema.users.c.email.like("loadtest-%"))).rowcount
        m = conn.execute(schema.postings.delete().where(schema.postings.c.source == "loadtest")).rowcount
    print(f"removed {n} test users and {m} test job ads")


def session_cookies(db: str) -> list[str]:
    """Signed session cookies for the test users (the API copies check them with the shared session key)."""
    from sqlalchemy import select
    from jobhunter.multiuser import schema
    from jobhunter.multiuser.security import make_session
    engine = schema.make_engine(db)
    with engine.connect() as conn:
        rows = conn.execute(select(schema.users.c.id, schema.users.c.session_version)
                            .where(schema.users.c.email.like("loadtest-%")).order_by(schema.users.c.email)).all()
    return [make_session(uid, v) for uid, v in rows]


async def rate_limit_check(url: str) -> None:
    import httpx
    codes = collections.Counter()
    async with httpx.AsyncClient(base_url=url, headers={"origin": url}, timeout=30) as c:
        for _ in range(25):
            r = await c.post("/login", data={"email": "nobody@example.com", "password": "wrong password"})
            codes[r.status_code] += 1
    print("25 wrong sign-ins from one address ->", dict(codes), "(429 = blocked by the rate limit)")


async def http(urls: list[str], n_users: int, rounds: int, cookies: list[str] | None = None) -> None:
    import httpx
    times: list[float] = []
    served = collections.Counter()
    errors = collections.Counter()

    async def one_user(i: int):
        base = urls[i % len(urls)]
        async with httpx.AsyncClient(base_url=base, headers={"origin": base}, timeout=30) as c:
            if cookies:
                c.cookies.set("jh", cookies[i % len(cookies)])
            else:
                r = await c.post("/login", data={"email": f"loadtest-{i}@example.com", "password": "load test pw 1"})
                if r.status_code not in (200, 303):
                    errors[f"login {r.status_code}"] += 1
                    return
            for _ in range(rounds):
                for path in ("/", "/account", "/?show=skipped"):
                    t = time.perf_counter()
                    r = await c.get(path)
                    times.append(time.perf_counter() - t)
                    served[r.headers.get("x-served-by", "?")] += 1
                    if r.status_code != 200:
                        errors[f"{path} {r.status_code}"] += 1

    start = time.time()
    await asyncio.gather(*(one_user(i) for i in range(n_users)))
    took = time.time() - start
    times.sort()
    print(f"{n_users} users at once, {len(times)} page loads in {took:.1f}s = {len(times) / took:.0f} pages/s")
    if times:
        print(f"page time: median {statistics.median(times) * 1000:.0f} ms, 95% under "
              f"{times[int(len(times) * .95)] * 1000:.0f} ms, slowest {times[-1] * 1000:.0f} ms")
    print("answered by:", dict(served))
    print("errors:", dict(errors) or "none")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["seed", "match", "http", "ratelimit", "cleanup"])
    ap.add_argument("--db")
    ap.add_argument("--users", type=int, default=100)
    ap.add_argument("--jobs", type=int, default=3000)
    ap.add_argument("--urls", default="http://localhost:8080")
    ap.add_argument("--rounds", type=int, default=10)
    a = ap.parse_args()
    import os
    a.db = a.db or os.environ.get("DATABASE_URL")          # inside the worker container: already set
    if a.step == "seed":
        seed(a.db, a.users, a.jobs)
    elif a.step == "match":
        match(a.db)
    elif a.step == "cleanup":
        cleanup(a.db)
    elif a.step == "ratelimit":
        asyncio.run(rate_limit_check(a.urls))
    else:
        asyncio.run(http(a.urls.split(","), a.users, a.rounds, session_cookies(a.db) if a.db else None))
