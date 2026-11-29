# Job Hunter

Job Hunter is my personal job-search pipeline for data roles in Germany. Every 30 minutes it collects new
postings, drops the ones I can't get, scores the rest against my skills, writes a tailored CV and cover
letter, and opens the application form already filled in. I read everything and click Submit myself.

Built with Python, PostgreSQL, Docker, GitHub Actions, the Claude API and Playwright.

## How it works

```mermaid
flowchart LR
    S[1. Collect<br/>job boards, company pages,<br/>job-alert emails] --> F[2. Filter<br/>title, location,<br/>German level, years]
    F --> SC[3. Score 0-100<br/>my skills vs. the ad]
    SC --> DB[(4. Store<br/>PostgreSQL + Excel)]
    DB --> T[5. Tailor<br/>CV + cover letter]
    T --> A[6. Fill the form<br/>on the company site]
    A --> ME((7. I review<br/>and click Submit))
```

1. **Collect.** Reads public job feeds and the job-alert emails that LinkedIn, StepStone and XING send me.
2. **Filter.** Drops jobs with the wrong title, outside Germany, needing B2/C1 German or 4+ years.
   Every dropped job keeps its reason, so the filters can be checked.
3. **Score.** Gives each remaining job a match score from 0 to 100 (see below).
4. **Store.** Saves jobs in a database and in `data/applications.xlsx`. Reposts and the same job on two
   sites are recognised, so I never apply twice.
5. **Tailor.** For the best new matches it writes a one-page CV and a cover letter, using only facts
   from my profile.
6. **Fill the form.** `apply.bat` opens the company's application form with my details, CV, letter and
   standard answers filled in.
7. **Submit.** Always by me. The tool never clicks Submit.

## What it never does

- It never submits an application.
- It never logs in to LinkedIn, StepStone, XING or Indeed, and never clicks anything there. It only reads
  their alert emails and public job pages, a few per run.
- It never adds a skill or experience I don't have. Missing tools are named honestly in the letter.

## Job sources

Every website Job Hunter reads. The first group works by itself; for the second group you set up a job
alert on the site (with the Gmail address Job Hunter reads) and Job Hunter reads the alert emails.
The job titles it searches for come from **your** CV data (`profile.yaml`), see "Getting started".

### Read automatically (nothing to set up)

| Website | What it gives | How it is read |
|---|---|---|
| [Bundesagentur für Arbeit – Jobsuche](https://www.arbeitsagentur.de/jobsuche/) | Jobs from all of Germany (also what "Make it in Germany" shows) | Public job-search API, with your job titles |
| [Arbeitnow](https://www.arbeitnow.com) | English-speaking jobs in Germany | Public API |
| [English Jobs Germany](https://englishjobs.de) | English-speaking jobs in Germany from many job sites, searched with your job titles (newest first). Only the short summary is read; open the full ad from the dashboard | Public search pages |
| [Data Berlin](https://databerlin.net) | About 1,000 Berlin data and AI jobs, with the employer's apply link | Public web pages |
| [Amazon jobs](https://www.amazon.jobs) | Amazon and AWS jobs in Germany | Amazon's public job search |
| Company careers pages on Greenhouse, Lever, Ashby, Personio, SmartRecruiters, Workday, SAP SuccessFactors, Recruitee, Teamtailor | The companies in `config.yaml`, plus every company Job Hunter finds by itself (below) | Public job-board feeds |
| Big employers' own careers sites | 13 checked by hand (BMW Group, ZF, Schaeffler, Deutsche Bank, Airbus, Bosch, Continental, Delivery Hero, SIXT, AUTO1, Burda, Vattenfall, ServiceNow) plus about 170 more large employers (Mercedes-Benz, Siemens, SAP, Allianz, Telekom, BASF, Lidl, ...) whose careers sites Job Hunter tests by itself and uses once they answer (`data/big-companies.json`). Searched with your job titles, Germany only. List in `jobhunter/bigcompanies.py`; switch off with `sources: big_companies: false` | Public career-site feeds |
| Every company hiring IT/data people in Germany | Once a day the job agency is searched for all IT and data ads; the careers page of each employer is looked up and then checked on every run (recruitment agencies are skipped) | Public job-board feeds |

### Read from your job alert emails (set up an alert on each site)

| Website | Good for | Alert is called |
|---|---|---|
| [LinkedIn](https://www.linkedin.com/jobs/) | Everything | Job alert (set it in LinkedIn yourself) |
| [StepStone](https://www.stepstone.de) | Large German job board | Jobagent |
| [Indeed](https://de.indeed.com) | Large job board | Job-E-Mail |
| [XING](https://www.xing.com/jobs) | German professional network | Job search notifications (turn on email) |
| [Glassdoor](https://www.glassdoor.de) | Jobs with company reviews | Job alert |
| [Jobware](https://www.jobware.de) | Specialists and graduates | Jobagent |
| [Interamt](https://www.interamt.de) | Public sector | Suchagent (register first) |
| [GOODJOBS](https://goodjobs.eu) | Impact and sustainability jobs | Job alert |
| [GermanTechJobs](https://germantechjobs.de) | English-speaking IT jobs with salaries | Job alert |
| [Absolventa](https://www.absolventa.de) | Graduates and juniors | Suchanfrage with email |
| [jobvector](https://www.jobvector.de) | STEM, IT and science | Jobmail |
| [kimeta](https://www.kimeta.de) | Job search engine | Job-Alarm |
| [yourfirm](https://www.yourfirm.de) | Mittelstand companies | Job-Alarm |
| [Empfehlungsbund](https://www.empfehlungsbund.de) | Recommended employers and their portals | E-Mail-Jobabo |
| [Karriere im Familienunternehmen](https://www.karriere-familienunternehmen.de) | Family businesses | Job alert |
| [Berlin Startup Jobs](https://berlinstartupjobs.com/newsletter) | English start-up jobs in Berlin | Newsletter (IT / Tech / Software) |
| [get in IT](https://www.get-in-it.de) | IT jobs for graduates and juniors | Job-Roboter (fill in your profile) |
| [Welcome to the Jungle](https://www.welcometothejungle.com) | Start-ups and scale-ups (formerly Otta) | Alerts (currently paused by the site) |
| [joblift](https://joblift.de) | Job search engine | Job-Alarm |

Emails from all of these are read for everyone: you only create the alerts, there is nothing to add to
the settings. Many sites send a "confirm your email" message first; click it or no alerts arrive.
A site that is not in this list can be added under `email_alerts: senders:` in `config.yaml`.

For good matches from LinkedIn or StepStone, Job Hunter also looks for the same job on the company's own
careers site, so you apply there instead of on the job board.

## How a job is scored

| Part | Points | What it checks |
|---|---|---|
| Tools | 60 | How many of the tools in the ad I have. "Airflow, Dagster or similar" counts as a match if I have one. Nice-to-haves count half. |
| Title | 15 | The title is one of my target roles |
| Experience | 10 | The years asked for fit my level |
| Language | 15 | English is the working language |

Rough guide: 85+ apply first, 70-84 good, 55-69 worth a look. Jobs below `min_score` (55) are hidden.
A `?` means the ad text could not be read yet, so the job is not scored.

## Getting started (Windows)

You need Docker Desktop and Python 3.11+.

1. Get the code:
   ```bash
   git clone https://github.com/Nandavits/Job-hunter.git
   cd Job-hunter
   ```
2. Copy the three example files and fill them in:
   - `config/profile.example.yaml` → `config/profile.yaml`: your CV data and form answers
   - `config/config.example.yaml` → `config/config.yaml`: locations, companies, job sites. The job titles,
     search words and skills come from **your own** `profile.yaml` (`from_profile: true`), so you get jobs
     for your skills; add `target_titles: [...]` to profile.yaml to name the jobs you want.
   - `.env.example` → `.env`: your Claude API key and Gmail app password (both optional)
3. Double-click **`start-jobhunter.bat`**. It starts the database and the scheduler, checks every job
   source and runs the first search. From then on it runs every 30 minutes while the computer is on.
4. In Docker Desktop, turn on *Settings → General → Start Docker Desktop when you sign in*.

Without an API key everything still works. Letters then come from a simple template.

## CV photo (optional)

Many German employers expect a photo on the CV. Put a passport-style photo (JPG or PNG, portrait) in the
`config` folder and add one line to `profile.yaml` under `personal:`

```yaml
personal:
  photo: photo.jpg
```

Every CV then shows the photo small at the top right; it still fits on one page. Remove the line to
leave the photo out (for example for companies in the UK or US, where photos are not expected).
The photo stays on your computer: it is never uploaded to GitHub.

## Applying to a job

Fastest: in `apply.bat` type **T**. Your top 10 jobs (score 75+) open one after another. For each, press
Enter to open the filled-in form, or **s** to skip a job you don't want (it won't come back).

One job at a time:

1. Close Excel.
2. Double-click **`apply.bat`**. It shows your jobs, best first, and tests the Claude key.
3. Type a job's ID and press Enter.
   - Jobs marked `[company site found]`: just press Enter at the link question.
   - Other job-board jobs: open the job, click Apply, and paste the company's link.
4. A browser opens with the form filled in. Check it, tick the consent box and click **Submit**.
5. In the black window, type **y**. The job moves to "applied" in Excel.
6. Optional (`tailoring.linkedin_outreach: true`): the window then shows a LinkedIn people-search link and a
   short note and message for the hiring team. You send it yourself.

Applied jobs disappear from the list. Sites that block automated browsers (SmartRecruiters one-click,
Workday, job boards) open in your normal browser, with your answers and file paths shown to copy.

Fields the tool could not answer are listed under "Needs your answer". Personal questions it has no
answer for get "Prefer not to say".

## The dashboard

Double-click **dashboard** once (or `python -m jobhunter dashboard`): it opens http://127.0.0.1:8095 in your browser. From then on it keeps itself running in the background (no window): a Windows scheduled task checks every 5 minutes and starts it again if it stopped (after sign-in, a restart, or once Docker Desktop is up). The **Job Hunter** icon on your desktop opens it instantly, and a browser bookmark to http://127.0.0.1:8095 works whenever your laptop is on. `dashboard-autostart-off` stops the automatic start.

- **Jobs**: every open job with its score, country, posting date and *why this score* (a missing must-have is shown in red). Filter by status, country, minimum score or company.
- **A job's page**: the ad, buttons to prepare your CV + cover letter, to open the ad, and **Apply**, which opens the application in a new window and fills it in. You check it and click Submit yourself.
- **Filling a form by hand** (Workday, Lever, EA and other sites that block automatic filling): the job's page lists your answers with a **Copy** button each, plus the cover letter text, and **Put CV + letter in the _UPLOAD folder** copies that job's files to `job-hunter/_UPLOAD` with short names and opens it. Apply does the same. Pick `_UPLOAD` once in the site's upload window; after that the picker opens there by itself.
- **Applications**: everything you applied to, how long ago, and replies read from your inbox. Change a status in one click.
- **Charts**: applications per week, reply and interview rate, open jobs per country and jobs per source.

It runs only on your computer (nobody else on the network can open it), and other websites cannot press its buttons.

## The Excel tracker

`data/applications.xlsx` is rewritten after every run, with three sheets: **Applications**, **Open jobs**
and **All jobs** (with the reason each job was skipped). You can change a Status or Notes cell, for
example to mark a job you applied to on LinkedIn, and the next run reads it back.

## Interview preparation

When a company invites me to an interview, I change the job's status to **interview** (in Excel, with
`mark <id> interview`, or with **P** in `apply.bat`). Job Hunter then writes
`Interview_Prep_<Company>.docx` next to the CV and letter for that job:

- a 60-second introduction for this role
- what the employer clearly cares about, taken from the ad
- 8 to 14 likely questions (technical, behavioural, practical) with answers built only from my profile
- honest answers for tools the ad asks for that I have not used
- questions to ask them, and topics to revise before the interview

With a Claude API key the pack is written by Claude; without one, a rule-based pack is built from the
ad and the profile. It never invents experience.

## Running in the cloud (laptop off)

A private copy of the settings can run on GitHub Actions every hour from about 06:00 to 22:00. It collects
and scores jobs, prepares documents and emails a short list of new matches. Applying still happens on the
laptop. Keys are stored as GitHub secrets, never in files.

## Writing style

Cover letters and form answers use short, plain sentences and concrete facts. About 50 typical AI phrases
("excited", "leverage", "perfect fit" and similar) are banned. If one slips in, the letter is rewritten once.
See `jobhunter/style.py`.

## Commands

```bash
python -m jobhunter run                 # one full search
python -m jobhunter list                # open jobs, best first
python -m jobhunter show <id>           # full ad and why it matched
python -m jobhunter fill <id>           # open the pre-filled form (apply.bat does this)
python -m jobhunter queue               # top 10 jobs one after another (apply.bat: T)
python -m jobhunter mark <id> interview --note "Call on Tuesday"   # also writes the interview prep pack
python -m jobhunter prep <id>           # interview preparation pack (apply.bat: P)
python -m jobhunter add --url <link> --company Acme --title "Data Engineer" --description-file ad.txt
python -m jobhunter discover <careers-page-url> --name Acme   # find a company's job board
python -m jobhunter check-sources       # test every job source
python -m jobhunter outreach <id>        # LinkedIn note + message for a job
python -m jobhunter check-key --letters # test the Claude key with one sample letter
python -m jobhunter check-settings      # find typing mistakes in profile.yaml / config.yaml (check-settings.bat: drag a file onto it)
python -m jobhunter stats
```

## Project structure

```
jobhunter/
  collectors/     one file per source: ats.py (Greenhouse, Lever, Ashby, Personio, SmartRecruiters,
                  Workday, SuccessFactors), amazon.py, arbeitsagentur.py, arbeitnow.py, databerlin.py, email_alerts.py
  filters.py      title, location, German level, years, match score
  dedupe.py       same job across reposts and job boards
  career.py       finds the company's own application page for job-board matches
  storage.py      database and status tracking
  excel.py        applications.xlsx, read and written
  tailor.py       CV and letter tailoring with Claude, template fallback
  style.py        writing rules and banned phrases
  outreach.py     LinkedIn note and message drafts (never sent automatically)
  documents.py    one-page CV and letter as .docx and PDF
  autofill.py     fills application forms, never submits
  notify.py       email digest
  pipeline.py     runs the steps in order
  __main__.py     command line
config/           example settings (your real ones are git-ignored)
tests/            144 tests with recorded API answers and sample forms
start-jobhunter.bat, apply.bat   one-click start and apply on Windows
```

## Updates

Changes in `jobhunter/`, `config/` and `.env` are used from the next run. Only changes to
`requirements.txt`, the `Dockerfile` or `docker-compose.yml` need `start-jobhunter.bat` again.

## Tests

```bash
pytest -q
```

They cover every source's parsing, the German-level check, scoring, duplicate detection, the form filler
(including that it never submits), the writing-style check and a full run on recorded data.

## Privacy

`config/profile.yaml`, `config/config.yaml`, `.env`, `data/` and `output/` are git-ignored. Personal data,
keys, the job database and generated documents stay on your computer.

## License

MIT. You can use and change it for your own job search.

## Jako – personal assistant with a team

Jako is a voice and Telegram assistant that runs next to Job Hunter. It uses Claude. Jako is the boss and gives
tasks to a team; each member has its own tools and its own voice:

| Member | Does |
|---|---|
| Iron Man | the laptop: open apps, websites and files, find and read files, screenshots ("what's on my screen?"), volume, battery |
| Black Widow | Gmail and Google Calendar (read-only) |
| Hawkeye | Job Hunter: top jobs, details, mark a job applied / interview / rejected |
| Captain America | reminders, to-do list, planning the day |
| Thor | web search, news, facts, and the weather |

Say **"Hello Jako, wake up"** (or send `/team` on Telegram) and every member reports what they see right now.

Safety:
- Iron Man works through a small helper on Windows (`jako/hands.py`) that only listens on this computer and needs
  a secret key. It stays inside your user folder and keeps out of password and key folders.
- Anything that changes the laptop (run a command, write, move or delete a file, close an app, start a program)
  waits for your "yes". That check is in code: an email, web page or file can't approve it, and the AI can't either.
  Anything else you say cancels it. Deleting moves files to the Recycle Bin.
- Email and calendar are read-only. Jako never sends email and never applies to jobs.

Start it: double-click `start-jako.bat`, open http://localhost:8765 in Chrome, click the circle, allow the
microphone and say "Hello Jako, wake up". Laptop control needs Python on Windows (python.org); the script sets
up the rest.

Phone: create a bot with @BotFather in Telegram, put `TELEGRAM_BOT_TOKEN` in `.env`, restart, send the bot a message
and put the chat id it gives you in `TELEGRAM_CHAT_ID`. The bot only answers that chat. The phone works while the
laptop and Docker are running.

Calendar (optional): Google Calendar → Settings → your calendar → "Secret address in iCal format" →
`GOOGLE_CALENDAR_ICS_URL` in `.env`.

## Humanizer

Every cover letter is rewritten once more before it is saved, so it reads like you wrote it: plain words, mixed
sentence lengths, no typical AI phrases ("passionate", "leverage", "furthermore", em dashes ...). It keeps every
fact and adds none: a rewrite that brings in a new name or number is thrown away. Put a few paragraphs you wrote
yourself into `profile.yaml` as `writing_sample:` and letters copy your voice. The dashboard's **Humanizer** page
does the same for any text you paste (form answers, emails, LinkedIn messages). Without an AI key a rule-based
version is used. Switch it off with `tailoring: humanize: false`. Read each letter and change a sentence or two
yourself before sending: no tool can promise that text will never be recognised as AI-assisted.

## Job-site scout

A scheduled agent searches the web every 6 hours for job sites in Germany that Job Hunter does not read yet
(job boards, company careers sites, graduate programmes, and job sites people recommend in public posts that
search engines show). Sites running on a job system Job Hunter can read (Greenhouse, Lever, Ashby, Personio,
SmartRecruiters, Workday, SuccessFactors, Teamtailor, Recruitee) are added to `sources/boards.json`; Job Hunter
downloads that list once a day, tests each site and reads the ones that answer. Other sites are suggested to you.
The scout never logs in anywhere and never reads Instagram or LinkedIn directly.

## Social reader (optional, your own risk)

`social-setup.bat` switches on a reader that looks through LinkedIn and Instagram posts for job sites every
3 hours, in Job Hunter's own Chrome profile where you sign in yourself once. It only reads: no likes, posts,
messages, connections or follows, a few pages per run with long pauses, and it stops at any login wall or
security check. Careers pages it finds on job systems Job Hunter reads are searched from the next run; other
job sites are listed on the dashboard's Charts page. No names or profiles of people are stored.
LinkedIn and Instagram do not allow automated reading and may restrict or ban an account that does it.
Stop it with `schtasks /delete /tn "Job Hunter social" /f` or `social: enabled: false`.

## Problem emails and the n8n monitor

Job Hunter emails you (GMAIL_ADDRESS / GMAIL_APP_PASSWORD in `.env`) when a job search run fails or gets stuck,
when the AI key runs out of credit or is not accepted, and when the social reader stops at a login or security
check. The same problem is emailed at most once every 12 hours.

Optional: `n8n-setup.bat` starts n8n in Docker (http://localhost:5678, this computer only) with the workflow
**Job Hunter monitor**: every 30 minutes it reads Job Hunter's status files (read-only) step by step (job search
finished? new matching jobs? stuck? AI key working? new job sites seen in posts?) and sends you one email when
there is news. You add your Gmail SMTP login in n8n yourself (a password manager can fill it in).

Logins: Job Hunter never types passwords. Sign in yourself once in Job Hunter's Chrome window; a password manager
such as Bitwarden or 1Password (install its extension in that window) can fill logins for you.

## Security and your data

- Everything that serves a page (dashboard 8095, database 5433, Jako 8765, n8n 5678) only answers on this
  laptop (127.0.0.1); other computers on the same Wi-Fi cannot reach it.
- `firewall-lock.bat` (right-click, Run as administrator) turns the Windows Firewall on for all networks and also
  blocks those ports, and Docker's remote ports, from other computers: a second lock in case a setting changes.
- `security-check.bat` shows (and changes nothing): firewall on/off, which Job Hunter ports are open to whom, disk
  encryption, and that `.env`, `profile.yaml` and `data/` are kept out of GitHub.
- `backup.bat` saves your jobs database and your settings/CV data into `backups/` (not uploaded); copy that folder
  to a USB stick or an encrypted cloud folder.
- Keys and passwords live only in `.env` on your laptop and in your password manager; Job Hunter never types a
  password, and n8n workflows cannot read n8n's own secrets. n8n sends no usage data.

