# GitHub setup

After this, the bot runs on GitHub on a timer, with your laptop off.

## 1. The repo

The bot lives at https://github.com/poojasree06/job-monitor-alerts

It is public, so anyone can see the filters, the company list and which jobs were handled.
Your Telegram token is not in it.

## 2. Upload changes

After changing files in this folder, commit and push them to the repo. `.env` must never be uploaded;
`.gitignore` already leaves it out.

## 3. Add the Telegram details

In your repo: **Settings → Secrets and variables → Actions → New repository secret**. Add two, copying
the values from the `.env` file in this folder (only the part after `=`):

| Name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | the bot token |
| `TELEGRAM_CHAT_ID` | the number |

## 4. Turn it on and test

1. Open the **Actions** tab and click the button to enable workflows
2. Choose **Job Monitor → Run workflow → Run workflow**
3. After a few minutes you get "Job monitor initialized" on Telegram

The first run only records the jobs already open. Alerts start with the next new job.
If the run fails with a permission error when saving, go to **Settings → Actions → General →
Workflow permissions** and choose **Read and write permissions**.

## 5. Make a key for the timer

1. Open https://github.com/settings/personal-access-tokens/new
2. Name: `job timer`. Expiration: up to a year. Put a reminder in your calendar for that date,
   because alerts stop when the key expires
3. Repository access: **Only select repositories** → `job-monitor-alerts`
4. Permissions → Repository permissions → **Actions: Read and write**. Add nothing else
5. Click **Generate token** and copy it straight into step 6. It is shown only once

## 6. Set up the timer

At https://cron-job.org create a free account, then **Create cronjob**:

| Field | Value |
|---|---|
| Title | `Job alerts` |
| URL | `https://api.github.com/repos/poojasree06/job-monitor-alerts/actions/workflows/job_monitor.yml/dispatches` |
| Schedule | Your choice, for example `0 5-23 * * *` (every hour, 5 AM to 11 PM). Not faster than every 15 minutes |
| Time zone | `Asia/Kolkata` |
| Notify me when execution fails | On |

In the **Advanced** tab:

| Field | Value |
|---|---|
| Request method | `POST` |
| Header `Authorization` | `Bearer ` followed by the key from step 5 |
| Header `Accept` | `application/vnd.github+json` |
| Header `Content-Type` | `application/json` |
| Request body | `{"ref":"main"}` |

Use the test run button. `204` means it worked, and a new run appears in your Actions tab.
`401` means the key is wrong, `403` that it lacks the Actions permission, and `404` that the address
is wrong or the key doesn't include this repo.

## Good to know

- **Pause alerts:** switch the cronjob off on cron-job.org, and on again to resume
- **Change how often it checks:** change the cronjob's schedule. No code change is needed
- **Change filters or companies:** edit `monitor.py` in your repo
- **A key or token leaks:** delete the key in GitHub settings, or send `/revoke` to @BotFather
- **GitHub's terms** say Actions is meant for software projects, so a personal alert bot is a grey area.
  If that becomes a problem, the same bot can run on a small server
