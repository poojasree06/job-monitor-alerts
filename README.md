# Company Alerts 

Checks company job boards directly and sends new Java and frontend jobs to Telegram.

The companies it checks, and the ones it can't, are in [COMPANIES.md](COMPANIES.md).

## Which jobs you get

- **Any software job** in India, whatever skills it asks for: software, backend, frontend, full stack, mobile,
  Python, .NET, data, ML, cloud, DevOps and security engineers. The alert's "Matched" line says whether your
  skills are mentioned. Other engineer titles count only if the description names one of your skills.
  To go back to jobs with your skills only, set `ALL_SOFTWARE_JOBS = False`; the next two rules then decide
- **Role:** Java or Spring Boot in the title, or a general title (Software Engineer, Backend, SDE,
  Full Stack, Platform Engineer, Application Developer) whose description mentions Java,
  React, Next.js, JavaScript, TypeScript, HTML or CSS
- **Frontend:** React, Next.js, JavaScript, TypeScript, HTML or CSS in the title, or a frontend title
  (Frontend, UI or Web developer) whose description mentions one of them
- **Place:** India
- **Experience:** 1 to 3 years. Jobs asking for 3 or more are marked "stretch", and jobs that don't
  say are marked "not specified"
- **Skipped:** senior, lead, staff, manager and AVP titles; internships and fresher programmes;
  QA and testing, support, sales, solutions and hardware roles. With `ALL_SOFTWARE_JOBS = False`, also
  data, ML, mobile and DevOps roles

## Commands

| Command | What it does |
|---|---|
| `pip install -r requirements.txt` | Installs what the bot needs (once) |
| `python setup_telegram.py` | Connects your Telegram bot (once) |
| `python monitor.py --dry-run` | Prints matching open jobs. Sends nothing, takes about 5 minutes |
| `python monitor.py` | One real check: sends new matching jobs to Telegram |
| `python -m unittest test_filters` | Tests the filter rules |

The first real check of each company also sends matching jobs posted in the last 2 days
(`CATCH_UP_DAYS`), once. Older open jobs, and jobs without a date, are only recorded.
After that, a job that newly shows up is sent unless it was posted more than 7 days ago (`MAX_AGE_DAYS`).
`seen_jobs.json` remembers what was already handled; don't edit it.

## Changing things

Everything is near the top of `monitor.py`:

| Setting | Meaning |
|---|---|
| `MIN_YEARS`, `MAX_YEARS`, `STRETCH_YEARS` | Your experience range |
| `ALL_SOFTWARE_JOBS` | Every software job, or only jobs that name your skills |
| `java_match` | Decides whether a job counts as a Java job |
| `web_match`, `REACT_REGEX`, `WEB_REGEX`, `FRONTEND_TITLE` | Decide whether a job counts as a frontend job |
| `TOO_SENIOR_TITLE`, `JUNIOR_TITLE`, `OTHER_STACK_REGEX` | Titles to skip |
| `GREENHOUSE`, `LEVER`, `ASHBY`, `SMARTRECRUITERS`, `WORKDAY`, `ORACLE`, `EIGHTFOLD`, `PHENOM`, `JOB_FEEDS`, `KEKA`, `KULA`, `RIPPLEHIRE` | The companies |

To add a company, open its careers page and look at the address of a job:

| Address | Add |
|---|---|
| `job-boards.greenhouse.io/<name>` | `"<name>": "Display Name",` to `GREENHOUSE` |
| `jobs.lever.co/<name>` | the same, to `LEVER` |
| `jobs.ashbyhq.com/<name>` | the same, to `ASHBY` |
| `jobs.smartrecruiters.com/<name>` | the same, to `SMARTRECRUITERS` |
| `careers.kula.ai/<name>` | the same, to `KULA` |
| `<name>.keka.com/careers` | a line in `KEKA`; the account number is in the page's source, after `/ats/documents/` |
| `<tenant>.wd5.myworkdayjobs.com/<site>` | `("Display Name", "<tenant>.wd5.myworkdayjobs.com", "<tenant>", "<site>"),` to `WORKDAY` |
| `<host>.oraclecloud.com/.../sites/<site>` | `("Display Name", "<host>.oraclecloud.com", "<site>"),` to `ORACLE` |

## How often it checks

The bot runs on a timer you can change at any time (see GITHUB_SETUP.md). Jobs posted between runs are
picked up by the next one. Each run checks all companies except Workday ones, which are
read up to 20 per run in rotation, because Workday limits how often it can be read. If a Workday server
is busy, its companies wait for a later run and the others carry on.

To run it on GitHub with your laptop off, follow [GITHUB_SETUP.md](GITHUB_SETUP.md).
