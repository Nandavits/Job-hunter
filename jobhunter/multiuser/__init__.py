"""Job Hunter for many users (about 100 clients), built the way a company would run it.

    users ──► nginx (load balancer, HTTPS, rate limits) ──► api ×2..4 (stateless FastAPI)
                                                              │
                         PostgreSQL (users, jobs, matches, queue) ◄──┤──► file storage (CVs, letters)
                                                              │
                                     workers ×3..10 ◄── task queue (collect once → match per user → tailor)

Parts:
  schema.py    tables, versioned migrations, row-level security (a user can only ever see their own rows)
  security.py  password hashing (scrypt), signed tokens and sessions, encrypted API keys
  queue.py     the task queue in PostgreSQL (FOR UPDATE SKIP LOCKED), retries with back-off
  files.py     file storage: a local folder on the laptop, Google Cloud Storage in the cloud
  collect.py   collect jobs ONCE for everybody, then score them for each user
  tailoring.py CV + cover letter with the user's own AI key, within a daily budget
  worker.py    the background workers and the 30-minute schedule
  auth.py      Google sign-in (OpenID Connect) and email sign-up with verification
  api.py       the web app (stateless: any number of copies behind the load balancer)

Start:  python -m jobhunter multi migrate | api | worker | make-admin <email> | import-legacy <email>
"""
