import csv
from monitor import *  # reuses your fetchers and filters; needs the Telegram env vars set

sources = (
    [(fetch_greenhouse, (s, n)) for s, n in GREENHOUSE.items()]
    + [(fetch_lever, (s, n)) for s, n in LEVER.items()]
    + [(fetch_ashby, (s, n)) for s, n in ASHBY.items()]
    + [(fetch_smartrecruiters, (s, n)) for s, n in SMARTRECRUITERS.items()]
    + [(fetch_workday, cfg) for cfg in WORKDAY]
)

rows = []
for fn, args in sources:
    try:
        rows += [j for j in fn(*args) if not title_skip_reason(j)]
    except Exception as e:
        print("failed:", args[0], e)

rows.sort(key=lambda j: (j["company"], j["title"]))
with open("matching_jobs.csv", "w", newline="", encoding="utf-8-sig") as f:
    w = csv.DictWriter(f, fieldnames=["company", "title", "location", "url"], extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
print(f"Saved {len(rows)} jobs to matching_jobs.csv")