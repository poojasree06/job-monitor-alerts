# Company Alerts 

Checks company job boards directly and sends new software jobs in India to Telegram.

The companies it checks, and the ones it can't, are in [COMPANIES.md](COMPANIES.md).

## Which jobs you get

A job is sent when all of these are true:

1. It's in India
2. The title is a software role: engineer, developer, SDE, DevOps, data scientist and so on, whatever skills it asks for
3. The title isn't senior, lead, staff or manager, an internship, or another kind of role (QA, support, sales, hardware, IT, network)
4. It asks for about 1 to 3 years, or doesn't say. Jobs asking for 3 or more are marked "stretch"
5. It was posted in the last 7 days, or shows no date

The alert's "My skills" line shows which of your skills the job mentions. It never decides anything.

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
| `SOFTWARE_TITLE` | Titles to send |
| `SKIP_TITLE` | Titles to skip |
| `MY_SKILLS` | Skills shown in the alert |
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
