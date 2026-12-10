# Job Hunter for many users (about 100 clients)

## How it works

```
browser ─► lb (nginx: load balancer, rate limits) ─► api ×2..4 ─► PostgreSQL ◄─ worker ×3..10 ─► AI (each user's own key)
                                                         └──────► file storage (CVs, letters)
```

| Part | What it does | Why |
|---|---|---|
| **nginx** (`deploy/nginx.conf`) | Spreads requests over the API copies; skips a copy that is down; 10 sign-in tries/minute per IP | One crashed copy is invisible; slows password guessing |
| **api** (`jobhunter/multiuser/api.py`) | Pages, sign-in, settings. Stateless | Add copies when busy: `--scale api=4` |
| **worker** (`worker.py`) | Searching, scoring, CVs and letters, from a queue | More users means more workers, not a rewrite |
| **PostgreSQL** (`schema.py`) | Users, jobs, matches, queue | Row-level security: the database itself shows each user only their own rows |
| **Queue** (`queue.py`) | Tasks in PostgreSQL with `FOR UPDATE SKIP LOCKED`, retries, takeover of dead workers | No extra Redis needed at 100 users |
| **Collect once** (`collect.py`) | One search every 30 min for everybody, then scoring per user | 1 round instead of 100: about 20 min instead of 30–60 hours |
| **Files** (`files.py`) | `data/multi/files` on the laptop, Google Cloud Storage in the cloud | No CV ever lives on an API server |
| **Login** (`auth.py`, `security.py`) | Google sign-in, or email + password with a confirmation email; scrypt; signed sessions; "sign out everywhere" | No home-made weak spots |
| **Keys** | Each user's own Claude/Gemini key, encrypted (Fernet), never shown again; daily CV limit | You pay nothing for their AI |
| **Privacy** | Download my data, delete my account (all rows and files) | GDPR |

## Start on the laptop

1. Start Docker Desktop.
2. Double-click `multiuser-start.bat`. The first start builds the image (a few minutes).
3. Open http://localhost:8080 → **Create an account** with a one-time invite: `python -m jobhunter multi invite you@example.com` prints the link. After that, admins create one invite per person on the Admin page (each code works once, for 7 days, optionally only for one email).
4. The confirmation link is in `data\multi\outbox.log` until a mailbox is set up (below).
5. Make yourself admin:  
   `docker compose -f docker-compose.multi.yml --env-file data\multi\multi.env exec worker python -m jobhunter multi make-admin you@example.com`

Your normal Job Hunter (`docker-compose.yml`, port 8095, Sahaya) is not touched: separate database, port and folder.

## Google sign-in (optional, 5 minutes)

1. https://console.cloud.google.com → APIs & Services → OAuth consent screen (External, test users: your testers).
2. Credentials → Create credentials → OAuth client ID → Web application.  
   Authorized redirect URI: `http://localhost:8080/auth/google/callback` (later your real domain).
3. Add to `.env`: `GOOGLE_CLIENT_ID=...` and `GOOGLE_CLIENT_SECRET=...`, then run `multiuser-start.bat` again.

## Confirmation emails (optional)

Add a Gmail app password of a service mailbox to `.env`: `MULTI_MAIL_FROM=...` and `MULTI_MAIL_PASSWORD=...`.

## Commands

```
python -m jobhunter multi migrate | api | worker | status | retry-failed
python -m jobhunter multi make-admin <email>
python -m jobhunter multi import-legacy <email>      # your current jobs and statuses into one account
python scripts/multi_loadtest.py seed|match|http     # load test (see the file)
```

## Measured (2-CPU test machine, PostgreSQL 16)

- 100 users × 3,000 new jobs scored by 3 workers: 50 s; each worker did a third of the tasks.
- 100 users using the site at once, 2 API copies: 1,500 pages in 10.6 s, median 0.42 s, no errors, 750/750 per copy.
- A normal 30-minute round has a few hundred new jobs, so scoring takes seconds.

## Later: the cloud (when you buy hosting)

Same code, nothing to rewrite: Cloud Run for `api` and `worker` (autoscaling), Cloud SQL PostgreSQL in
europe-west3 (Frankfurt) with daily backups, `MULTI_FILES=gs://<bucket>`, the master key and passwords in
Secret Manager, Google's HTTPS load balancer in front, and GitHub Actions deploying after the tests pass.
Rough hosting cost for 100 users: €60–150 a month (estimate; check Google's pricing calculator).
