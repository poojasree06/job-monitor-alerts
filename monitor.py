import base64
import html
import json
import os
import re
import sys
import time
from urllib.parse import quote
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from datetime import date, datetime, timedelta, timezone

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:  # optional: lets you keep the two Telegram values in a local .env file
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # e.g. GitHub Actions, where only `requests` is installed
    pass

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip().strip("\"'")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip().strip("\"'")
STATE_FILE = "seen_jobs.json"
DRY_RUN_FILE = "dry_run_results.json"  # every decision of the last --dry-run
MAX_ALERTS_PER_RUN = 25      # leftovers are sent on the next run (avoids Telegram rate limits)
MAX_RETRIES = 3              # give up on a job whose description keeps failing to load
FAIL_ALERT_AFTER = 3         # Telegram alert when a source fails this many runs in a row
PRUNE_AFTER_DAYS = 45        # forget job IDs not seen in any successful fetch for this long
WORKDAY_MAX_JOBS = 100       # max postings read per Workday company (20 per page, newest first)
MAX_AGE_DAYS = 7             # jobs posted longer ago than this are never alerted, even if they only now
                             # showed up. Jobs without a date are still alerted.
EIGHTFOLD_MAX_JOBS = 400      # max India postings read per Eightfold company
ORACLE_MAX_JOBS = 100        # max postings read per Oracle company (newest first)
RUN_BUDGET_SECONDS = 420     # after this, no new job-description downloads (rest wait for next run)
WORKDAY_BUDGET_SECONDS = 240 # max time spent listing Workday companies per run
WORKDAY_PER_RUN = 20         # Workday companies fetched per run (oldest first, round-robin). Workday
                             # rate-limits GitHub's shared IPs, so we spread the load across runs.
WORKDAY_MAX_BUSY = 3         # stop reading Workday for this run after this many busy servers
WORKDAY_FILTER_DAYS = 7      # remember each Workday site's India filter this long, which halves the requests
WORKDAY_DELAY = 2.5          # seconds between Workday requests
SMARTRECRUITERS_MINUTES = 10 # skip SmartRecruiters if read this recently (so every normal run reads it)
BACKFILL_EXISTING = False    # True: alert for matching roles that ALREADY exist when a company is
                             # first seen. False: silently record them, alert only on new postings.
CATCH_UP_DAYS = 2            # the first time a company is read, also alert for matching open jobs
                             # posted at most this many days ago (0 = off). Jobs without a date don't count.
MAX_DESC_FETCHES_PER_RUN = 150  # cap on description downloads per run; the rest wait for the next run

# ---------- WHICH ROLES ----------
ALL_SOFTWARE_JOBS = True   # True: every software job counts, whatever skills it asks for.
                           # False: only jobs that name Java or a web skill.

# ---------- EXPERIENCE FILTER ----------
MIN_YEARS = 1          # skip jobs whose MAXIMUM stated experience is below this ("0-2 years" still passes)
MAX_YEARS = 3          # skip jobs whose MINIMUM stated experience is above this (99 = no limit)
STRETCH_YEARS = 3      # jobs asking for at least this many years are marked "stretch"
ALLOW_UNKNOWN = True   # True: still alert when the posting doesn't state years of experience

# ---------- HTTP session with retries ----------
session = requests.Session()
session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; PersonalJobMonitor/1.0)"})
_retry = Retry(total=3, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504],
               allowed_methods=frozenset(["GET", "POST"]))
session.mount("https://", HTTPAdapter(max_retries=_retry))

# Workday gets its own session: 429s are handled by hand (wait, then give up for this run)
# instead of burning through automatic retries.
wd_session = requests.Session()
wd_session.headers.update(session.headers)
wd_session.mount("https://", HTTPAdapter(max_retries=Retry(
    total=2, backoff_factor=2, status_forcelist=[500, 502, 503, 504],
    allowed_methods=frozenset(["GET", "POST"]))))


class RateLimited(Exception):
    """The site answered 429 repeatedly. Not a real failure: try again next run."""

# ---------- FILTERS (regex, word-boundary aware) ----------
# Java itself. "JavaScript" does not match, and "Spring" only counts with Boot/MVC/etc.
JAVA_REGEX = re.compile(
    r"\bjava\b(?!\s*script)|\bspring[\s-]?(?:boot|framework|mvc|cloud|data|security)\b|\bj2ee\b", re.I)
# General titles that count only if the description names Java or a web skill
GENERAL_ROLE_REGEX = re.compile(
    r"(?:software|sw)\s+(?:engineer|developer|dev(?:elopment)?\s+engineer)|\bsde\b|\bswe\b|"
    r"applications?\s+(?:development\s+)?(?:engineer|developer)|"
    r"\btech\s+engineer\b|back[\s-]?end|full[\s-]?stack|platform\s+engineer|member,\s*tech\b(?!\s*ops)|member\s+of\s+technical\s+staff|"
    r"\b(?:programmer|software|technology|systems?|applications?)\s+(?:programmer\s+)?analyst\b|"
    # just "Engineer", "Developer 2" or "Analyst - ...", with nothing before it to say which kind
    r"^\s*(?:(?:associate|junior|jr\.?)\s+)?(?:engineer|developer|analyst)\s*(?:$|[-–—,(|/:]|[1-3]\b|i{1,3}\b)", re.I)
# Frontend titles: alerted when the title or description names a web skill (below)
FRONTEND_TITLE = re.compile(
    r"front[\s-]?end|\breact(?:\.?\s?js)?\b(?!\s*native)|\bnext\.?js\b|"
    r"\b(?:javascript|typescript|html5?|css3?)\b|"
    r"\b(?:ui|ui\s*/\s*ux|web)\s+(?:software\s+)?(?:engineer|developer)\b", re.I)
# Not React Native, and not the everyday word: "react quickly", "React to incidents"
REACT_REGEX = re.compile(
    r"\b(?:(?i:react\.?\s?js|next\.?\s?js)|(?:React|REACT)(?!\s*(?i:native|to|quickly)\b))\b")
WEB_REGEX = re.compile(r"\b(?:java\s?script|typescript|html5?|css3?)\b", re.I)
OTHER_FRAMEWORK = re.compile(r"\b(?:angular|vue)(?:\.?js)?\b", re.I)
# Used when ALL_SOFTWARE_JOBS is on. A title is a software job when it names a role and a software area.
# Other engineer titles ("Calibration Engineer") still need Java or a web skill in the description.
ROLE_WORD = re.compile(r"\b(?:engineer(?:ing)?|developer|dev|programmer|scientist)\b", re.I)
SOFTWARE_AREA = re.compile(
    r"\b(?:software|sw|back[\s-]?end|front[\s-]?end|full[\s-]?stack|web|ui|apps?|applications?|platform|api|"
    r"cloud|infrastructure|data|database|databricks|big\s+data|etl|ai|ml|genai|llm|machine\s+learning|deep\s+learning|"
    r"nlp|computer\s+vision|applied|forward[\s-]deployed|security|cyber\s?security|appsec|devsecops|reliability|"
    r"mobile|android|ios|flutter|react|next\.?js|node\.?\s?js|angular|vue|java\s?script|typescript|python|django|"
    r"golang|go|ruby|rails|php|rust|scala|kotlin|swift|c\+\+|c#|\.net|dotnet|sql|salesforce|servicenow|blockchain|"
    r"linux|kernel|compiler|distributed\s+systems|low\s+latency|product)(?!\w)|(?<!\w)\.net\b", re.I)
SOFTWARE_TITLE = re.compile(
    r"\b(?:sde|swe|sre|devops|mlops|dataops|devsecops)\b|site\s+reliability|full[\s-]?stack|back[\s-]?end|front[\s-]?end|"
    r"member\s+of\s+technical\s+staff|member,\s*tech\b(?!\s*ops)|\bprogrammer\b", re.I)
# So clearly software that NOT_SOFTWARE words later in the title don't matter ("Software Engineer, Core Services")
SURE_TITLE = re.compile(
    r"\b(?:software|sw|back[\s-]?end|front[\s-]?end|full[\s-]?stack|servicenow|salesforce)\s+"
    r"(?:development\s+|dev\s+)?(?:engineer|developer)\b|\bsde\b|\bswe\b", re.I)
NOT_SOFTWARE = re.compile(
    r"\b(?:support|sales|pre[\s-]?sales|solutions?|customer|field|services?|hardware|mechanical|electrical|electronics?|"
    r"civil|manufacturing|industrial|chemical|process|calibration|plc|ecad|vlsi|asic|rtl|silicon|analog|layout|"
    r"facilities|maintenance|procurement|business\s+developer|learning\s+(?:&|and)\s+development|"
    r"demand|marketing|designer|test(?:ing|ers?)?|testautomation|validation|verification|product\s+manage\w*)\b", re.I)
# Other specialisms: skipped unless the title also names Java
OTHER_STACK_REGEX = re.compile(
    r"\b(?:python|django|golang|ruby|php|\.net|ai|ml|genai|llm|machine\s+learning|"
    r"data\s+(?:analyst|engineer|scientist)|databricks|sre|site\s+reliability|devops|"
    r"android|ios|mobile|react\s*native|embedded|firmware)\b", re.I)
EXCLUDE_REGEX = re.compile(
    r"\b(sales|account\s+executive|marketing|recruit\w*|counsel|legal|payroll|"
    r"customer\s+success|solutions?\s+(architect|consultant)|"
    r"qa|sdet|quality\s+assurance|quality\s+engineer|in\s+test|engineer,?\s+test|test\s+engineer|tester)\b",
    re.I,
)
# Internships and fresher programmes ("Junior" and "Entry level" are allowed)
JUNIOR_TITLE = re.compile(
    r"\b(intern|internship|trainee|graduate|fresher|apprentice|new\s+grad|college\s+grad|campus)\b", re.I)
# Titles that signal roles needing much more experience
TOO_SENIOR_TITLE = re.compile(
    r"\b(senior|principal|distinguished|director|vice\s+president|a?vp|head\s+of|fellow|"
    r"lead|manager|architect|sr)\b|"
    r"(?<!technical )\bstaff\b(?!\s+augment)", re.I)  # but not "Member of Technical Staff"

# NOTE: "remote" is intentionally NOT here: it matches "Remote - US", "Remote - Germany", etc.
# Roles like "Remote - India" are still caught by "india".
LOCATION_REGEX = re.compile(
    r"\b(india|bengaluru|bangalore|hyderabad|pune?|gurugram|gurgaon|chennai|noida|mumbai|delhi|"
    r"kolkata|ahmedabad|kochi|coimbatore|thiruvananthapuram|trivandrum|"  # "pun" is Avalara's code for Pune
    r"cochin|jaipur|indore|chandigarh|mohali|panchkula|nagpur|thane|powai|faridabad|vadodara|gandhinagar|"
    r"visakhapatnam|vizag|vijayawada|tirupati|secunderabad|mysore|mysuru|mangalore|mangaluru|madurai|"
    r"bhubaneswar|lucknow|goa|"
    # names also used in other countries (Punjab, Salem, Surat, Madras, NCR) are left out on purpose
    r"maharashtra|karnataka|tamil\s+nadu|telangana|haryana|uttar\s+pradesh|andhra\s+pradesh|kerala|gujarat|"
    r"rajasthan|west\s+bengal|odisha|madhya\s+pradesh)\b",
    re.I,
)
MULTI_LOCATION = re.compile(r"^\d+\s+locations?$", re.I)  # Workday shows "3 Locations"

# ---------- COMPANY CONFIGS (slug -> display name) ----------
GREENHOUSE = {
    "digitalocean98": "DigitalOcean", "dropbox": "Dropbox",
    "stripe": "Stripe",
    "anthropic": "Anthropic",
    "databricks": "Databricks",
    "mongodb": "MongoDB",
    "twilio": "Twilio",
    "razorpaysoftwareprivatelimited": "Razorpay",
    "groww": "Groww",
    "okta": "Okta",
    "rubrik": "Rubrik",
    "gitlab": "GitLab",
    "elastic": "Elastic",
    "airbnb": "Airbnb",
    "coinbase": "Coinbase",
    "datadog": "Datadog",
    "observeai": "Observe.AI",
    "figma": "Figma",
    "scaleai": "Scale AI",
    "coupang": "Coupang",
    "ethoslife": "Ethos",
    "zscaler": "Zscaler",
    "samsara": "Samsara",
    "newrelic": "New Relic",
    "legion": "Legion",
    "cleoindia": "Cleo",
    "superapp": "SuperApp",
    "affinidi": "Affinidi",
    "agoda": "Agoda",
    "appen": "Appen",
    "aqr": "AQR",
    "arcesiumllc": "Arcesium",
    "bloomreach": "Bloomreach",
    "celigo": "Celigo",
    "commvault": "Commvault",
    "druva": "Druva",
    "flexport": "Flexport",
    "godaddy": "GoDaddy",
    "hackerrank": "HackerRank",
    "harnessinc": "Harness",
    "inmobi": "InMobi",
    "logicmonitor": "LogicMonitor",
    "nasdaq": "NASDAQ",
    "pubmatic": "PubMatic",
    "rockstargames": "Rockstar Games",
    "roku": "Roku",
    "sigmoid": "Sigmoid",
    "sumologic": "Sumo Logic",
    "sureify": "Sureify",
    "towerresearchcapital": "Tower Research",
    "truecaller": "Truecaller",
    "worldquant": "WorldQuant",
    "yugabyte": "Yugabyte",
    "block": "Block (Square)",
    "doordashusa": "DoorDash",
    "groupon": "Groupon",
    "urbancompass": "Compass",
}
LEVER = {
    "cred": "CRED",
    "meesho": "Meesho",
    "zeta": "Zeta",
    "hevodata": "Hevo Data",
    "paytm": "Paytm",
    "fampay": "FamPay",
    "bazaarvoice": "Bazaarvoice",
    "levelai": "Level AI",
    "mindtickle": "MindTickle",
    "turvo": "Turvo",
}
ASHBY = {
    "tekion": "Tekion",
    "openai": "OpenAI",
    "sarvam": "Sarvam AI",
    "snowflake": "Snowflake",
    "notion": "Notion",
    "composio": "Composio",
    "aiprise": "AiPrise",
    "elevenlabs": "ElevenLabs",
    "Kognitos": "Kognitos",
    "harvey": "Harvey",
    "supa": "Supa",
    "overview": "Overview",
    "atlan": "Atlan",
    "bidgely-inc": "Bidgely",
    "level-ai": "Level AI",
    "lgads": "LG Ads",
    "ocrolus": "Ocrolus",
    "protegrity": "Protegrity",
    "thoughtworks": "Thoughtworks",
}
SMARTRECRUITERS = {
    "SWIGGY": "Swiggy",
    "Freshworks": "Freshworks",
    "grab": "Grab",
    "PHONEPELIMITED": "PhonePe",
    "BoschGroup": "Bosch",
    "aristanetworks": "Arista Networks",
    "continental": "Continental",
    "eurofins": "Eurofins",
    "WesternDigital": "Western Digital",
    "Nagarro1": "Nagarro",
    "Experian": "Experian",
}
# (Display Name, host, tenant, site_name)
WORKDAY = [
    ("NVIDIA", "nvidia.wd5.myworkdayjobs.com", "nvidia", "NVIDIAExternalCareerSite"),
    ("Workday", "workday.wd5.myworkdayjobs.com", "workday", "Workday"),
    ("Walmart", "walmart.wd504.myworkdayjobs.com", "walmart", "WalmartExternal"),
    ("Intel", "intel.wd1.myworkdayjobs.com", "intel", "External"),
    ("Adobe", "adobe.wd5.myworkdayjobs.com", "adobe", "external_experienced"),
    ("Target", "target.wd5.myworkdayjobs.com", "target", "targetcareers"),
    ("Cisco", "cisco.wd5.myworkdayjobs.com", "cisco", "Cisco_Careers"),
    ("JioStar", "jiostar.wd102.myworkdayjobs.com", "jiostar", "JioStar"),
    ("Sabre", "sabre.wd1.myworkdayjobs.com", "sabre", "SabreJobs"),
    ("BlackLine", "blackline.wd108.myworkdayjobs.com", "blackline", "blacklinecareers"),
    ("Vertex", "vertexinc.wd1.myworkdayjobs.com", "vertexinc", "VertexInc"),
    ("Visa", "visa.wd5.myworkdayjobs.com", "visa", "Visa"),
    ("Broadcom", "broadcom.wd1.myworkdayjobs.com", "broadcom", "External_Career"),
    ("Autodesk", "autodesk.wd1.myworkdayjobs.com", "autodesk", "Ext"),
    ("Red Hat", "redhat.wd5.myworkdayjobs.com", "redhat", "Jobs"),
    ("Fidelity", "wd1.myworkdaysite.com", "fmr", "FidelityCareers"),
    ("Ciena", "ciena.wd5.myworkdayjobs.com", "ciena", "Careers"),
    ("BrowserStack", "browserstack.wd3.myworkdayjobs.com", "browserstack", "External"),
    ("Cadence", "cadence.wd1.myworkdayjobs.com", "cadence", "External_Careers"),
    ("Capital One", "capitalone.wd12.myworkdayjobs.com", "capitalone", "Capital_One"),
    ("Citi", "citi.wd5.myworkdayjobs.com", "citi", "2"),
    ("Cloudera", "cloudera.wd5.myworkdayjobs.com", "cloudera", "External_Career"),
    ("CrowdStrike", "crowdstrike.wd5.myworkdayjobs.com", "crowdstrike", "crowdstrikecareers"),
    ("DBS", "dbs.wd3.myworkdayjobs.com", "dbs", "DBS_Careers"),
    ("Equinix", "equinix.wd1.myworkdayjobs.com", "equinix", "External"),
    ("Expedia", "expedia.wd108.myworkdayjobs.com", "expedia", "search"),
    ("F5", "ffive.wd5.myworkdayjobs.com", "ffive", "f5jobs"),
    ("HPE / Juniper", "hpe.wd5.myworkdayjobs.com", "hpe", "Jobsathpe"),
    ("KLA", "kla.wd1.myworkdayjobs.com", "kla", "Search"),
    ("Micron", "micron.wd1.myworkdayjobs.com", "micron", "External"),
    ("Palo Alto Networks", "paloaltonetworks.wd5.myworkdayjobs.com", "paloaltonetworks", "panwexternalcareers"),
    ("Postman", "postman.wd108.myworkdayjobs.com", "postman", "careers"),
    ("Samsung", "sec.wd3.myworkdayjobs.com", "sec", "Samsung_Careers"),
    ("Sprinklr", "sprinklr.wd1.myworkdayjobs.com", "sprinklr", "careers"),
    ("Analog Devices", "analogdevices.wd1.myworkdayjobs.com", "analogdevices", "External"),
    ("Applied Materials", "amat.wd1.myworkdayjobs.com", "amat", "External"),
    ("BlackRock", "blackrock.wd1.myworkdayjobs.com", "blackrock", "BlackRock_Professional"),
    ("Disney", "disney.wd5.myworkdayjobs.com", "disney", "disneycareer"),
    ("HP", "hp.wd5.myworkdayjobs.com", "hp", "ExternalCareerSite"),
    ("athenahealth", "athenahealth.wd1.myworkdayjobs.com", "athenahealth", "External"),
    ("Gartner", "gartner.wd5.myworkdayjobs.com", "gartner", "EXT"),
    ("Maersk", "maersk.wd3.myworkdayjobs.com", "maersk", "Maersk_Careers"),
    ("Rakuten", "rakuten.wd1.myworkdayjobs.com", "rakuten", "RakutenInc"),
    ("Shell", "shell.wd3.myworkdayjobs.com", "shell", "ShellCareers"),
    ("Thomson Reuters", "thomsonreuters.wd5.myworkdayjobs.com", "thomsonreuters", "External_Career_Site"),
    ("Verizon", "verizon.wd12.myworkdayjobs.com", "verizon", "verizon-careers"),
    ("Warner Bros Discovery", "warnerbros.wd5.myworkdayjobs.com", "warnerbros", "global"),
    ("Zendesk", "zendesk.wd1.myworkdayjobs.com", "zendesk", "zendesk"),
    ("NatWest", "rbs.wd3.myworkdayjobs.com", "rbs", "RBS"),
    ("Cohesity", "cohesity.wd5.myworkdayjobs.com", "cohesity", "Cohesity_Careers"),
    ("Zoom", "zoom.wd5.myworkdayjobs.com", "zoom", "Zoom"),
    ("Sony", "sonyglobal.wd1.myworkdayjobs.com", "sonyglobal", "SonyGlobalCareers"),
    ("Motorola Solutions", "motorolasolutions.wd5.myworkdayjobs.com", "motorolasolutions", "Careers"),
    ("Equifax", "equifax.wd5.myworkdayjobs.com", "equifax", "External"),
    ("Snap", "snapchat.wd1.myworkdayjobs.com", "snapchat", "snap"),
    ("Amgen", "amgen.wd1.myworkdayjobs.com", "amgen", "Careers"),
    ("Bank of America", "ghr.wd1.myworkdayjobs.com", "ghr", "lateral-apac"),
    ("Synchrony", "synchronyfinancial.wd5.myworkdayjobs.com", "synchronyfinancial", "careers"),
    ("SUSE", "suse.wd3.myworkdayjobs.com", "suse", "Jobsatsuse"),
    ("Avalara", "avalara.wd1.myworkdayjobs.com", "avalara", "avalara_careers"),
]


EIGHTFOLD = [  # name, host, domain, uses the new API
    ("HSBC", "portal.careers.hsbc.com", "hsbc.com", False),
    ("Amdocs", "jobs.amdocs.com", "amdocs.com", True),
    ("Morgan Stanley", "morganstanley.eightfold.ai", "morganstanley.com", True),
    ("PayPal", "paypal.eightfold.ai", "paypal.com", True),
]
PHENOM = [  # name, site, how the site writes India
    ("Mastercard", "https://careers.mastercard.com", "India"),
    ("eBay", "https://jobs.ebayinc.com", "India"),
    ("OpenText", "https://careers.opentext.com", "IND"),
]
JOB_FEEDS = [  # name, prefix, file with every job worldwide, minutes between checks (the files are big)
    ("ADP", "adp", "https://jobs.adp.com/en/jobs/xml/?rss=true", 55),
    ("ServiceNow", "snow", "https://careers.servicenow.com/jobs/xml/?rss=true", 25),
    ("Uber", "uber", "https://jobs.uber.com/en/jobs/xml/?rss=true", 25),
]

KEKA = [  # name in the address, company, account number (inside the careers page: /ats/documents/<number>/)
    ("jupiter", "Jupiter", "b5279857-cf81-4dde-a215-fc48957ee2b5"),
    ("lambdatest", "LambdaTest", "ba76ae62-6aee-446a-a292-a7c27c5304cc"),
    ("loop", "Loop Health", "3c648902-7075-4758-8ad3-c077e36641f4"),
    ("zuddl", "Zuddl", "deb3aadf-d15f-4d65-a118-28e05ab0fb5e"),
    ("cars24", "Cars24", "97b60e0e-c2f6-4215-89a8-84d29118b028"),
]

KULA = {"acko": "Acko", "cashfree": "Cashfree"}

RIPPLEHIRE = [  # name, careers page, what to search for (*:* = everything; Axis has 9,000+ jobs)
    ("hdfcbank", "HDFC Bank", "https://hdfcbank.ripplehire.com/candidate/careers", ("*:*",)),
    ("axisbank", "Axis Bank", "https://www.axis.bank.in/careers", ("java", "software", "developer")),
    ("freecharge", "Freecharge", "https://careers.freecharge.in/", ("*:*",)),
]

# (Display Name, host, site): companies on Oracle Recruiting Cloud
ORACLE = [
    ("BNY Mellon", "eofe.fa.us2.oraclecloud.com", "BNY-Careers"),
    ("Honeywell", "ibqbjb.fa.ocs.oraclecloud.com", "Honeywell"),
    ("American Express", "egug.fa.us2.oraclecloud.com", "CX_1"),
    ("Oracle", "eeho.fa.us2.oraclecloud.com", "CX_45001"),
    ("Goldman Sachs", "hdpc.fa.us2.oraclecloud.com", "LateralHiring"),
    ("JP Morgan", "jpmc.fa.oraclecloud.com", "CX_1001"),
    ("Texas Instruments", "edbz.fa.us2.oraclecloud.com", "CX"),
    ("Akamai", "fa-extu-saasfaprod1.fa.ocs.oraclecloud.com", "CX_1"),
    ("NI", "hdjq.fa.us2.oraclecloud.com", "CX_1"),
    ("DP World", "ehpv.fa.em2.oraclecloud.com", "CX_1"),
    ("EXL", "fa-ewjt-saasfaprod1.fa.ocs.oraclecloud.com", "CX_2"),
    ("Kotak Mahindra Bank", "hcbt.fa.em2.oraclecloud.com", "CX"),
    ("Emerson", "hdjq.fa.us2.oraclecloud.com", "CX_1"),
    ("Icertis", "iaaviz.fa.ocs.oraclecloud.com", "Jobs-at-Icertis"),
    ("Zensar", "fa-etvl-saasfaprod1.fa.ocs.oraclecloud.com", "CX_1"),
]


# ---------- SAFETY ----------
def redact(text: str) -> str:
    """Never let the bot token reach the logs."""
    return str(text).replace(TELEGRAM_BOT_TOKEN, "***") if TELEGRAM_BOT_TOKEN else str(text)


# ---------- TEXT HELPERS ----------
def to_text(raw: str) -> str:
    s = html.unescape(raw or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
              "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_WORD_RE = re.compile(r"\b(" + "|".join(_NUM_WORDS) + r")\b(?=[\s-]*(?:\+|plus)?[\s-]*(?:years?|yrs?)\b)", re.I)
_EXP_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|—|to)\s*(\d{1,2}))?\s*\+?\s*(?:years?|yrs?)\b",
    re.I)
_OPTIONAL_RE = re.compile(
    r"prefer|nice[\s-]to[\s-]have|bonus|a\s+plus|desirable|good\s+to\s+have|added\s+advantage", re.I)


def _is_optional(text: str, m) -> bool:
    """True if this 'N years' mention is marked as preferred / nice-to-have."""
    before = re.split(r"[.;•|]", text[max(0, m.start() - 40): m.start()])[-1]
    after = re.split(r"[.;,•|]", text[m.end(): m.end() + 30])[0]
    return bool(_OPTIONAL_RE.search(before) or _OPTIONAL_RE.search(after))


_TITLE_YEARS_RE = re.compile(
    r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*\)?\s*(?:years?|yrs?|yoe)\b|\(\s*(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*\)|"
    r"(\d{1,2})\s*\+\s*(?:years?|yrs?|yoe)\b", re.I)
_TITLE_MONTHS_RE = re.compile(
    r"(\d{1,2})\s*(?:months?)?\s*(?:-|–|to)\s*(\d{1,2})\s*months?\b", re.I)


def years_in_title(title: str):
    """(low, high) from titles like "Software Engineer (3-5 years)", or None. More reliable than
    the description, which is often copied from another posting."""
    m = _TITLE_MONTHS_RE.search(title)
    if m:
        return int(m.group(1)) // 12, -(-int(m.group(2)) // 12)
    m = _TITLE_YEARS_RE.search(title)
    if not m:
        return None
    nums = [int(g) for g in m.groups() if g]
    return (nums[0], nums[-1]) if nums[0] <= nums[-1] <= 25 else None


def years_required(text: str):
    """(low, high) of the first REQUIRED 'N years' mention near the word 'experience', or None.
    'Preferred' / 'nice to have' mentions are ignored."""
    if not text:
        return None
    text = _WORD_RE.sub(lambda m: str(_NUM_WORDS[m.group(1).lower()]), text)
    for m in _EXP_RE.finditer(text):
        window = text[max(0, m.start() - 100): m.end() + 100].lower()
        # "3-4 years in SaaS" counts without the word "experience"; a single number needs it
        is_range_in = m.group(2) and re.match(r"\s+(?:in|of|as)\b", text[m.end():])
        if "experience" not in window and "exp." not in window and not is_range_in:
            continue
        lo = int(m.group(1))
        hi = int(m.group(2)) if m.group(2) else lo
        if not (0 <= lo <= 15) or hi < lo:  # ignore "25 years of experience" in company blurbs
            continue
        if _is_optional(text, m):
            continue
        return lo, hi
    return None


# ---------- FILTER LOGIC ----------
def title_skip_reason(job: dict):
    """Why the title/location rules drop this job, or None if it passes."""
    title, loc = job["title"].replace("_", " "), job["location"]
    if job["id"].startswith("des:"):  # D. E. Shaw's "Senior Member" can mean 1-5 years: let the years decide
        title = re.sub(r"\bsenior\s+member\b", "Member", title, flags=re.I)
    title = re.sub(r"\bengr\b", "Engineer", title, flags=re.I)  # Honeywell: "Software Engr II"
    # Workday sometimes lists "3 Locations" or nothing: check_job reads the real ones later
    hidden_loc = job["id"].startswith("wd:") and (loc == "Unknown" or MULTI_LOCATION.match(loc.strip()))
    if not LOCATION_REGEX.search(loc) and not hidden_loc:
        return "not in India"
    if EXCLUDE_REGEX.search(title):
        return "other profession or QA"
    if JUNIOR_TITLE.search(title):
        return "internship/fresher title"
    if TOO_SENIOR_TITLE.search(title):
        return "senior title"
    if JAVA_REGEX.search(title) or is_software_title(title):
        return None
    if ALL_SOFTWARE_JOBS and ROLE_WORD.search(title) and not NOT_SOFTWARE.search(title):
        return None  # unclear engineer title: check_job looks for a skill in the description
    if OTHER_STACK_REGEX.search(title):
        return "other specialism"
    if not GENERAL_ROLE_REGEX.search(title) and not FRONTEND_TITLE.search(title):
        return "not a software role"
    return None


def is_software_title(title: str) -> bool:
    """A title that is clearly a software job, when ALL_SOFTWARE_JOBS is on."""
    if not ALL_SOFTWARE_JOBS:
        return False
    if SURE_TITLE.search(title):
        return True
    if NOT_SOFTWARE.search(title):
        return False
    return bool(SOFTWARE_TITLE.search(title) or (ROLE_WORD.search(title) and SOFTWARE_AREA.search(title)))


def java_match(title: str, desc: str):
    """What made this a Java job (shown in the alert), or None to skip it.

    This is the rule to tune. Right now ONE mention of Java anywhere in the description is
    enough, so "Java, Python or Go" counts. Stricter: require two mentions, or drop jobs where
    Java only appears in a list of alternatives. Stricter means fewer wrong alerts but more
    missed jobs.
    """
    m = JAVA_REGEX.search(title)
    if m:
        return f"{m.group(0)} in title"
    m = JAVA_REGEX.search(desc or "")
    if m:
        return f"{m.group(0)} in description"
    return None


def is_frontend(title: str) -> bool:
    """A frontend title that doesn't also name Java (those follow the Java rule)."""
    return bool(FRONTEND_TITLE.search(title)) and not JAVA_REGEX.search(title)


def web_match(title: str, desc: str):
    """The web skill that makes this job a match, or None. React and Next.js are named first,
    then JavaScript, TypeScript, HTML or CSS."""
    m = REACT_REGEX.search(title)
    if m:
        return f"{m.group(0)} in title"
    if OTHER_FRAMEWORK.search(title):  # an Angular job that only mentions these in passing
        return None
    for text, place in ((title, "title"), (desc or "", "description")):
        m = REACT_REGEX.search(text) or WEB_REGEX.search(text)
        if m:
            return f"{m.group(0)} in {place}"
    return None


def fetch_description(job: dict) -> str:
    m = job.get("meta")
    if not m:
        return ""
    time.sleep(1.5 if m[0] == "wd" else 0.5)
    if m[0] == "gh":
        r = session.get(f"https://boards-api.greenhouse.io/v1/boards/{m[1]}/jobs/{m[2]}", timeout=20)
        r.raise_for_status()
        return to_text(r.json().get("content"))
    if m[0] == "sr":
        r = session.get(f"https://api.smartrecruiters.com/v1/companies/{m[1]}/postings/{m[2]}", timeout=20)
        r.raise_for_status()
        sections = (r.json().get("jobAd") or {}).get("sections") or {}
        return to_text(" ".join((s or {}).get("text", "") for s in sections.values()))
    if m[0] == "oc":
        r = session.get(f"https://{m[1]}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
                        f"?expand=all&onlyData=true&finder=ById;Id=%22{m[3]}%22,siteNumber={m[2]}", timeout=30)
        r.raise_for_status()
        d = (r.json().get("items") or [{}])[0]
        return to_text(" ".join(d.get(k) or "" for k in (
            "ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr")))
    if m[0] == "wd":
        r = wd_session.get(f"https://{m[1]}/wday/cxs/{m[2]}/{m[3]}{m[4]}", timeout=25)
        r.raise_for_status()
        info = r.json().get("jobPostingInfo") or {}
        locs = [l for l in [info.get("location"), *(info.get("additionalLocations") or [])] if l]
        indian = [l for l in locs if LOCATION_REGEX.search(l)]
        if (info.get("country") or {}).get("descriptor") == "India":
            indian = indian or locs or ["India"]
        job["in_india"] = bool(indian)
        if indian:
            job["location"] = ", ".join(indian)
        return to_text(info.get("jobDescription"))
    if m[0] == "ef":
        _, host, domain, jid, new_api = m
        r = session.get(f"https://{host}/api/pcsx/position_details", timeout=25,
                        params={"position_id": jid, "domain": domain, "hl": "en"}) if new_api else \
            session.get(f"https://{host}/api/apply/v2/jobs/{jid}", timeout=25, params={"domain": domain})
        r.raise_for_status()
        return to_text(r.json()["data"]["jobDescription"] if new_api else r.json()["job_description"])
    if m[0] == "ku":
        r = session.get(f"https://careers.kula.ai/{m[1]}/{m[2]}", timeout=25)
        r.raise_for_status()
        posting = re.search(r'ld\+json[^>]*>(.*?)</script>', r.text, re.S).group(1)
        return to_text(json.loads(posting)["description"])
    if m[0] == "rh":
        r = session.get(m[1] + "candidatejobdetail", timeout=25, headers={"Accept": "application/json"},
                        params={"token": m[2], "jobSeq": m[3], "source": "CAREERSITE", "lang": "en"})
        r.raise_for_status()
        text = re.sub(r"<style.*?</style>", " ", r.json()["jobVO"]["jobDesc"] or "", flags=re.S)
        return f"{m[4]} experience. {to_text(text)}"
    if m[0] == "apple":
        r = session.get(f"https://jobs.apple.com/en-in/details/{m[1]}/{m[2]}", timeout=25)
        r.raise_for_status()
        raw = re.search(r'__staticRouterHydrationData = JSON\.parse\((".*?")\);', r.text).group(1)
        d = json.loads(json.loads(raw))["loaderData"]["jobDetails"]["jobsData"]
        return to_text(" ".join(str(d.get(k) or "") for k in (
            "jobSummary", "description", "responsibilities", "minimumQualifications", "preferredQualifications")))
    if m[0] == "im":
        r = session.get(f"https://jobs.klimb.io/indiamart/{m[1]}?source=careers", timeout=25)
        r.raise_for_status()
        return f"{m[2]} experience. {page_text(r.text)}"
    if m[0] == "ph":
        r = session.get(m[1], timeout=25)
        r.raise_for_status()
        data = r.text.partition("phApp.ddo = ")[2]
        return to_text(json.JSONDecoder().raw_decode(data)[0]["jobDetail"]["data"]["job"]["description"])
    if m[0] == "ld":  # a job page that carries its details in a standard JobPosting block
        r = session.get(m[1], timeout=25)
        r.raise_for_status()
        for block in re.findall(r'ld\+json[^>]*>(.*?)</script>', r.text, re.S):
            posting = json.loads(block, strict=False)
            if isinstance(posting, dict) and posting.get("@type") == "JobPosting":
                job["date"] = job["date"] or (posting.get("datePosted") or "")[:10]
                return to_text(posting.get("description"))
        raise ValueError("no job details on the page")
    if m[0] == "db":
        r = session.get(f"https://api-deutschebank.beesite.de/jobhtml/{m[1]}.json", timeout=25)
        r.raise_for_status()
        return to_text(r.json()["html"])
    if m[0] == "sf":
        return to_text(salesforce_descriptions().get(m[1]))
    if m[0] == "page":  # a plain web page: keep the part between two known phrases
        r = session.get(m[1], timeout=25)
        r.raise_for_status()
        return page_text(r.text).partition(m[2])[2].partition(m[3])[0]
    return ""


def page_text(page: str) -> str:
    return to_text(re.sub(r"<(script|style)\b.*?</\1>", " ", re.sub(r"<!--.*?-->", " ", page, flags=re.S),
                          flags=re.S | re.I))


def check_job(job: dict):
    """Reads the description and applies the Java and experience rules.
    Returns (status, label). status: 'ok' | 'skip' | 'retry' | 'defer'.
    The label is the experience text for 'ok' and the reason for 'skip'."""
    desc = job.get("desc")
    if desc is None:
        try:
            desc = job["desc"] = fetch_description(job)
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else None
            if code in (404, 410):  # posting was closed/removed, don't retry
                return "skip", "posting closed"
            if code == 429:  # rate-limited: not the job's fault, so don't count it as a retry
                return "defer", ""
            print(f"::warning::description fetch failed for {job['company']} - {job['title']}: HTTP {code}")
            return "retry", ""
        except requests.exceptions.RetryError:  # automatic retries ran out on 429/5xx
            return "defer", ""
        except Exception as e:
            print(f"::warning::description fetch failed for {job['company']} - {job['title']}: "
                  f"{type(e).__name__}")
            return "retry", ""  # leave unseen, try again next run (up to MAX_RETRIES)
    if job.get("in_india") is False:
        return "skip", "not in India"
    title = job["title"].replace("_", " ")  # some companies write "Dev_Java_2 to 4yrs"
    match = (None if is_frontend(title) else java_match(title, desc)) or web_match(title, desc)
    if match is None and is_software_title(title):
        match = "software job, your skills not mentioned"
    if match is None:
        return "skip", "no Java or web skills in description"
    job["match"] = match
    rng = years_in_title(title) or years_required(desc)
    if rng is None:
        return ("ok", "not specified") if ALLOW_UNKNOWN else ("skip", "years not specified")
    lo, hi = rng
    label = f"{lo}-{hi} years" if hi != lo else f"{lo}+ years"
    if lo > MAX_YEARS or (hi < MIN_YEARS and hi != lo):  # "0+ years" is open-ended, so it passes
        return "skip", f"asks for {label}"
    return "ok", label + (" (stretch)" if lo >= STRETCH_YEARS else "")


# ---------- FETCHERS ----------
def _date_from_ms(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OSError):
        return ""


def fetch_greenhouse(slug, name):
    r = session.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", timeout=20)
    r.raise_for_status()
    return [{
        "id": f"gh:{slug}:{j['id']}",
        "company": name,
        "title": j.get("title") or "",
        "location": (j.get("location") or {}).get("name") or "Unknown",
        "url": j.get("absolute_url") or "",
        "date": (j.get("first_published") or "")[:10],  # not updated_at: an edit doesn't make a job new
        "meta": ("gh", slug, j["id"]),
    } for j in r.json().get("jobs", [])]


def fetch_lever(slug, name):
    r = session.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=20)
    r.raise_for_status()
    out = []
    for j in r.json():
        cats = j.get("categories") or {}
        locs = cats.get("allLocations") or [cats.get("location")]
        parts = [j.get("descriptionPlain") or ""]
        for lst in j.get("lists") or []:
            parts.append(lst.get("text") or "")
            parts.append(to_text(lst.get("content")))
        parts.append(j.get("additionalPlain") or "")
        out.append({
            "id": f"lv:{slug}:{j['id']}",
            "company": name,
            "title": j.get("text") or "",
            "location": ", ".join(l for l in locs if l) or "Unknown",
            "url": j.get("hostedUrl") or "",
            "date": _date_from_ms(j.get("createdAt")),
            "desc": " ".join(parts),
        })
    return out


def fetch_ashby(slug, name):
    r = session.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=20)
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location")] + [s.get("location") for s in (j.get("secondaryLocations") or [])]
        out.append({
            "id": f"as:{slug}:{j['id']}",
            "company": name,
            "title": j.get("title") or "",
            "location": ", ".join(l for l in locs if l) or "Unknown",
            "url": j.get("jobUrl") or "",
            "date": (j.get("publishedAt") or "")[:10],
            "desc": j.get("descriptionPlain") or to_text(j.get("descriptionHtml")),
        })
    return out


def fetch_smartrecruiters(slug, name):
    out, offset = [], 0
    while offset < 500:
        r = session.get(
            f"https://api.smartrecruiters.com/v1/companies/{slug}/postings",
            params={"limit": 100, "offset": offset, "country": "in"}, timeout=20)
        r.raise_for_status()
        data = r.json()
        content = data.get("content", [])
        for j in content:
            loc = j.get("location") or {}
            country = "India" if loc.get("country") == "in" else loc.get("country")
            loc_str = ", ".join(p for p in [loc.get("city"), country] if p) or "Unknown"
            out.append({
                "id": f"sr:{slug}:{j['id']}",
                "company": name,
                "title": j.get("name") or "",
                "location": loc_str,
                "url": f"https://jobs.smartrecruiters.com/{slug}/{j['id']}",
                "date": (j.get("releasedDate") or "")[:10],
                "meta": ("sr", slug, j["id"]),
            })
        offset += 100
        if not content or offset >= data.get("totalFound", 0):
            break
    return out


def read_json(r):
    """The JSON in a reply. If the site sent a web page instead, the error says what the page said."""
    try:
        return r.json()
    except ValueError:
        raise ValueError(f"got a web page, not jobs: {page_text(r.text)[:80]!r}") from None


def workday_post(name, url, body):
    """One gentle Workday request: a pause first, and one bounded retry if it says 429."""
    for attempt in range(2):
        time.sleep(WORKDAY_DELAY)
        r = wd_session.post(url, json=body, timeout=25)
        if r.status_code != 429:
            r.raise_for_status()
            return read_json(r)
        if attempt == 0:
            try:
                wait = int(r.headers.get("Retry-After", ""))
            except ValueError:
                wait = 20
            time.sleep(min(wait, 30))
    raise RateLimited(f"{name}: Workday answered 429")


def workday_india_filter(facets):
    """The site's own filter for India: the country if it offers one, else all Indian offices.
    Returns {parameter: [ids]}, or {} if this site has no usable location filter."""
    country, offices = {}, {}

    def walk(items, param):
        for x in items or []:
            param_here = x.get("facetParameter") or param
            name = x.get("descriptor") or ""
            if x.get("id") and "location" in str(param_here).lower():
                if name == "India":
                    country.setdefault(param_here, []).append(x["id"])
                elif LOCATION_REGEX.search(name):
                    offices.setdefault(param_here, []).append(x["id"])
            walk(x.get("values"), param_here)

    walk(facets, None)
    for found in (country, offices):
        if found:
            param = max(found, key=lambda k: len(found[k]))
            return {param: found[param]}
    return {}


def posted_days(text: str):
    """Workday's "Posted Today" / "Posted 3 Days Ago" / "Posted 30+ Days Ago" as a number."""
    t = (text or "").lower()
    if "today" in t:
        return 0
    if "yesterday" in t:
        return 1
    m = re.search(r"(\d+)\+?\s+days?", t)
    return int(m.group(1)) if m else None


def job_age(job: dict, today: date):
    """Days since the job was posted, or None when the company shows no readable date."""
    text = " ".join((job.get("date") or "").split())
    days = posted_days(text)
    if days is not None:
        return days
    for value, fmt in ((text[:10], "%Y-%m-%d"), (text, "%B %d, %Y"), (text, "%b %d, %Y"),
                       (text, "%d %b %Y"), (text, "%d %B %Y")):
        try:
            return max((today - datetime.strptime(value, fmt).date()).days, 0)
        except ValueError:
            pass
    return None


workday_filters = {}  # "host/site" -> {"filter": ..., "day": ...}, kept between runs in STATE_FILE


def fetch_workday(name, host, tenant, site):
    """Newest India jobs first, stopping once a whole page is older than MAX_AGE_DAYS."""
    url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    body = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}
    known = workday_filters.get(f"{host}/{site}")
    oldest = (date.today() - timedelta(days=WORKDAY_FILTER_DAYS)).isoformat()
    remembered = bool(known) and known["day"] > oldest
    if remembered:
        body["appliedFacets"] = known["filter"]
    else:
        body["appliedFacets"] = workday_india_filter(workday_post(name, url, body).get("facets"))
        workday_filters[f"{host}/{site}"] = {"filter": body["appliedFacets"], "day": date.today().isoformat()}
    if not body["appliedFacets"]:
        body["searchText"] = "India"  # no location filter on this site: plain search instead
    out, total = [], None
    while body["offset"] < WORKDAY_MAX_JOBS:
        try:
            data = workday_post(name, url, body)
        except RateLimited:
            if out:  # keep what we already read
                break
            raise
        except Exception:
            if remembered:  # the site may have changed its filter: look it up again next time
                workday_filters.pop(f"{host}/{site}", None)
            raise
        postings = data.get("jobPostings", [])
        if total is None:  # Workday only reports "total" reliably on the first page
            total = data.get("total", 0)
        for j in postings:
            path = j.get("externalPath") or ""
            out.append({
                "id": f"wd:{tenant}:{path}",
                "company": name,
                "title": j.get("title") or "",
                "location": j.get("locationsText") or "Unknown",
                "url": f"https://{host}/{site}{path}",
                "date": j.get("postedOn") or "",
                "meta": ("wd", host, tenant, site, path),
            })
        body["offset"] += 20
        ages = [posted_days(j.get("postedOn")) for j in postings]
        all_old = all(a is not None and a > MAX_AGE_DAYS for a in ages)
        if not postings or body["offset"] >= total or (all_old and body["appliedFacets"]):
            break
    return out


def fetch_oracle(name, host, site):
    """Newest India jobs from a company on Oracle Recruiting Cloud."""
    base = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"

    def search(extra):
        r = session.get(f"{base}?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;"
                        f"siteNumber={site},facetsList=LOCATIONS,{extra},sortBy=POSTING_DATES_DESC", timeout=30)
        r.raise_for_status()
        return read_json(r)["items"][0]

    india = [x["Id"] for x in search("limit=1").get("locationsFacet") or [] if x.get("Name") == "India"]
    out = []
    while india and len(out) < ORACLE_MAX_JOBS:
        page = search(f"limit=25,offset={len(out)},selectedLocationsFacet={india[0]}")
        jobs = page.get("requisitionList") or []
        for j in jobs:
            locs = [j.get("PrimaryLocation")] + [x.get("Name") for x in j.get("secondaryLocations") or []]
            locs = [l for l in locs if l]
            out.append({
                "id": f"oc:{host}:{j['Id']}",
                "company": name,
                "title": j.get("Title") or "",
                "location": ", ".join([l for l in locs if LOCATION_REGEX.search(l)] or locs) or "Unknown",
                "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}",
                "date": j.get("PostedDate") or "",
                "meta": ("oc", host, site, j["Id"]),
            })
        if len(jobs) < 25 or len(out) >= page.get("TotalJobsCount", 0):
            break
    return out


def fetch_amazon():
    """Fetches India software/data/ML roles from Amazon's public search JSON API."""
    out, offset = [], 0
    while offset < 1000:
        r = session.get(
            "https://www.amazon.jobs/en/search.json",
            params={
                "country": "IND",
                "category[]": ["software-development", "data-science", "machine-learning-science"],
                "result_limit": 100,
                "offset": offset,
                "sort": "recent",
            },
            timeout=25,
        )
        r.raise_for_status()
        jobs = r.json().get("jobs", [])
        if not jobs:
            break
        for j in jobs:
            jid = j.get("id_icims") or j.get("id")
            desc = " ".join([
                to_text(j.get("basic_qualifications")),
                to_text(j.get("description")),
                to_text(j.get("preferred_qualifications")),
            ])
            loc = j.get("normalized_location") or j.get("location") or "India"
            out.append({
                "id": f"amz:{jid}",
                "company": "Amazon",
                "title": j.get("title") or "",
                "location": loc,
                "url": f"https://www.amazon.jobs{j.get('job_path', '')}",
                "date": " ".join((j.get("posted_date") or "").split()),
                "desc": desc,
            })
        offset += 100
        if len(jobs) < 100:
            break
    return out


def fetch_deshaw():
    """D. E. Shaw India's public openings, read from the data inside its careers page."""
    r = session.get("https://www.deshawindia.com/careers", timeout=30)
    r.raise_for_status()
    page = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
    jobs = json.loads(page.group(1))["props"]["pageProps"]["regularJobs"]
    if not jobs:  # their page marks a failed load with an empty list
        raise ValueError("careers page listed no jobs")
    out = []
    for j in jobs:
        d = j["data"].get("jobDescription") or {}
        out.append({
            "id": f"des:{j['id']}",
            "company": "D. E. Shaw",
            "title": j.get("displayName") or "",
            "location": ", ".join(o["name"] for o in j.get("office") or []) or "India",
            "url": f"https://www.deshawindia.com/careers/{j['data']['jobUrl']}",
            "date": "",  # the site doesn't show one
            "desc": " ".join(to_text(" ".join(d[k]) if isinstance(d.get(k), list) else d.get(k)) for k in (
                "websiteDescription", "responsibilities", "responsibilitiesHtml",
                "peopleWeAreLookingFor", "peopleWeAreLookingForHtml")),
        })
    return out


def fetch_cloudflare():
    """On Greenhouse, but the city is only in the "offices" list ("In-Office" is the location)."""
    r = session.get("https://boards-api.greenhouse.io/v1/boards/cloudflare/jobs?content=true", timeout=40)
    r.raise_for_status()
    return [{
        "id": f"gh:cloudflare:{j['id']}",
        "company": "Cloudflare",
        "title": j.get("title") or "",
        "location": ", ".join(o["name"] for o in j.get("offices") or [] if o.get("name")) or "Unknown",
        "url": j.get("absolute_url") or "",
        "date": (j.get("first_published") or "")[:10],
        "desc": to_text(j.get("content")),
    } for j in r.json()["jobs"]]


def fetch_eightfold(name, host, domain, new_api):
    """India jobs from a careers site run by Eightfold. Sites use either its old or its new API."""
    out, seen_ids = [], set()
    while len(out) < EIGHTFOLD_MAX_JOBS:
        if new_api:
            r = session.get(f"https://{host}/api/pcsx/search", timeout=25, params={
                "domain": domain, "query": "", "location": "India", "start": len(out), "sort_by": "timestamp"})
        else:
            r = session.get(f"https://{host}/api/apply/v2/jobs", timeout=25, params={
                "domain": domain, "location": "India", "start": len(out), "num": 10, "sort_by": "timestamp"})
        r.raise_for_status()
        data = r.json()["data"] if new_api else r.json()
        jobs = [j for j in data["positions"] if j["id"] not in seen_ids]
        for j in jobs:
            seen_ids.add(j["id"])
            out.append({
                "id": f"ef:{host}:{j['id']}",
                "company": name,
                "title": j.get("name") or "",
                "location": ", ".join(j.get("locations") or []) or "Unknown",
                "url": f"https://{host}/careers/job/{j['id']}",
                "date": _date_from_ms((j.get("postedTs") or j.get("t_create") or 0) * 1000),
                "meta": ("ef", host, domain, j["id"], new_api),
            })
        if not jobs or len(out) >= data.get("count", 0):
            break
    return out


def fetch_kula(slug, name):
    """The job list is inside the page as escaped JSON chunks."""
    r = session.get(f"https://careers.kula.ai/{slug}", timeout=30)
    r.raise_for_status()
    page = "".join(json.loads(f'"{x}"') for x in re.findall(
        r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', r.text))
    links = {n: path for path, n in re.findall(rf"/{slug}/((\d+)-[\w-]+)", r.text)}
    out, done = [], set()
    for m in re.finditer(r'\{"id":\d+,"account_id":', page):
        j, _ = json.JSONDecoder().raw_decode(page, m.start())
        if j["id"] in done or not j.get("title") or j.get("on_career_page") is False:
            continue
        done.add(j["id"])
        offices = (j.get("ats_job") or {}).get("offices") or []
        path = links.get(str(j["id"]), str(j["id"]))
        out.append({
            "id": f"ku:{slug}:{j['id']}",
            "company": name,
            "title": j["title"],
            "location": "; ".join(o.get("location") or o.get("name") or "" for o in offices) or "Unknown",
            "url": f"https://careers.kula.ai/{slug}/{path}",
            "date": (j.get("launch_at") or "")[:10],
            "meta": ("ku", slug, path),
        })
    if not out:
        raise ValueError("careers page listed no jobs")
    return out


def fetch_ripplehire(slug, name, page_url, searches):
    """Indian banks' job system. The careers page holds the public key its job list needs."""
    r = session.get(page_url, timeout=25)
    r.raise_for_status()
    key = re.search(r"token=(\w+)&(?:amp;)?source=CAREERSITE", f"{r.url} {r.text}").group(1)
    base, found = f"https://{slug}.ripplehire.com/candidate/", {}
    for text in searches:
        r = session.post(base + "candidatejobsearch", timeout=40, headers={"Accept": "application/json"},
                         data={"lang": "en", "careerSiteUrlParams": json.dumps({
                             "page": 0, "search": text, "token": key, "source": "CAREERSITE", "pagesize": 1000})})
        r.raise_for_status()
        found.update((j["jobSeq"], j) for j in r.json()["jobVoList"] or [])
    return [{
        "id": f"rh:{slug}:{seq}",
        "company": name,
        "title": j.get("jobTitle") or "",
        "location": f"{(j.get('locations') or '').strip()}, India".lstrip(", "),
        "url": f"{base}?token={key}&source=CAREERSITE#detail/job/{seq}",
        "date": "",  # not shown in the list
        "meta": ("rh", base, key, seq, j.get("jobReqExp") or ""),
    } for seq, j in found.items()]


def fetch_keka(slug, name, account):
    r = session.get(f"https://{slug}.keka.com/careers/api/embedjobs/default/active/{account}", timeout=25)
    r.raise_for_status()
    return [{
        "id": f"kk:{slug}:{j['id']}",
        "company": name,
        "title": to_text(j.get("title")),
        "location": ", ".join(", ".join(x for x in (l.get("city"), l.get("countryName")) if x)
                              for l in j.get("jobLocations") or []) or "India",
        "url": f"https://{slug}.keka.com/careers/jobdetails/{j['id']}",
        "date": (j.get("publishedOn") or "")[:10],
        "desc": f"{keka_years(j.get('experience'))} {to_text(j.get('description'))}",
    } for j in r.json()]


def keka_years(text):
    """Keka's experience box is free text: "2-4", "3+ yrs", "2 to 3 years"."""
    text = (text or "").strip()
    if re.fullmatch(r"[\d\s.+–-]+", text):
        text += " years"
    return f"{text} experience." if text else ""


def fetch_job_feed(name, prefix, url):
    """Some sites publish every job worldwide as one big file, so it's read less often (see JOB_FEEDS)."""
    r = session.get(url, timeout=60)
    r.raise_for_status()
    postings = re.findall(r"<job>(.*?)</job>", r.content.decode("utf-8"), re.S)
    if not postings:
        raise ValueError(f"{name}: no jobs in the file")
    out = []
    for x in postings:
        f = dict(re.findall(r"<(\w+)><!\[CDATA\[(.*?)\]\]></\1>", x, re.S))
        if f.get("country") in ("India", "Ind", "IN"):
            out.append({
                "id": f"{prefix}:{f['requisitionid']}",
                "company": name,
                "title": to_text(f.get("title")),
                "location": f"{f.get('city', '')}, India",
                "url": f["url"],
                "date": _date_from_rss(f.get("date")),
                "desc": to_text(f.get("description")),
            })
    return out


def fetch_phenom(name, site, india):
    """India jobs from a careers site run by Phenom."""
    out, start = [], 0
    while start < 500:
        r = session.post(f"{site}/widgets", timeout=30, json={
            "lang": "en_us", "deviceType": "desktop", "country": "us", "pageName": "search-results",
            "ddoKey": "refineSearch", "sortBy": "Most recent", "from": start, "size": 100, "jobs": True,
            "counts": True, "all_fields": ["country"], "clearAll": False, "jdsource": "facets",
            "isSliderEnable": False, "keywords": "", "global": True, "selected_fields": {"country": [india]}})
        r.raise_for_status()
        data = r.json()["refineSearch"]
        jobs = data["data"]["jobs"]
        for j in jobs:
            out.append({
                "id": f"ph:{name}:{j['jobId']}",
                "company": name,
                "title": j.get("title") or "",
                "location": f"{j.get('city') or ''}, India".lstrip(", "),
                "url": f"{site}/us/en/job/{j['jobId']}",
                "date": (j.get("postedDate") or "")[:10],
                "meta": ("ph", f"{site}/us/en/job/{j['jobId']}"),
            })
        start += len(jobs)
        if not jobs or start >= data["totalHits"]:
            break
    return out


def fetch_deutsche_bank():
    search = {"LanguageCode": "en",
              "SearchParameters": {"FirstItem": 1, "CountItem": 500,
                                   "Sort": [{"Criterion": "PublicationStartDate", "Direction": "DESC"}]},
              "SearchCriteria": [{"CriterionName": "PositionLocation.Country", "CriterionValue": "81"}]}  # India
    r = session.get("https://api-deutschebank.beesite.de/search/", params={"data": json.dumps(search)}, timeout=40)
    r.raise_for_status()
    out = []
    for item in r.json()["SearchResult"]["SearchResultItems"]:
        j = item["MatchedObjectDescriptor"]
        cities = [c["CityName"] for c in j["PositionLocation"] if c.get("CountryCode") == "IN" and c.get("CityName")]
        out.append({
            "id": f"db:{j['PositionID']}",
            "company": "Deutsche Bank",
            "title": to_text(j.get("PositionTitle")),
            "location": ", ".join(cities + ["India"]),
            "url": f"https://careers.db.com/professionals/search-roles/#/professional/job/{j['PositionID']}",
            "date": j.get("PublicationStartDate") or "",
            "meta": ("db", j["PositionID"]),
        })
    return out


def fetch_wells_fargo():
    out, page = [], 1
    while page <= 10:
        r = session.get("https://www.wellsfargojobs.com/en/jobs/", timeout=30,
                        params={"country": "India", "pagesize": 50, "page": page})
        r.raise_for_status()
        cards = r.text.split('<div class="card card-job')[1:]
        if page == 1 and not cards:
            raise ValueError("Wells Fargo: no jobs on the page")
        for c in cards:
            path, jid = re.search(r'href="(/en/jobs/(r-\d+)/[^"]*)"', c).groups()
            place = re.search(r'job-meta">.*?<li[^>]*>(.*?)</li>', c, re.S)
            out.append({
                "id": f"wf:{jid}",
                "company": "Wells Fargo",
                "title": to_text(re.search(r"<h2.*?</h2>", c, re.S).group()),
                "location": (to_text(place.group(1)) + ", " if place else "") + "India",
                "url": "https://www.wellsfargojobs.com" + path,
                "date": "",
                "meta": ("ld", "https://www.wellsfargojobs.com" + path),
            })
        if len(cards) < 50:
            break
        page += 1
    return out


def fetch_nike():
    out, page = {}, 1
    while page <= 30:
        r = session.get(f"https://careers.nike.com/jobs/page/{page}", timeout=30,
                        params={"filter[country][0]": "India"})
        r.raise_for_status()
        state = r.text.partition("window.__PRELOAD_STATE__ = ")[2]
        data = json.JSONDecoder().raw_decode(state)[0]["jobSearch"]
        for j in data["jobs"]:
            cities = [p.get("city") for p in j["locations"] if p.get("country") == "India" and p.get("city")]
            url = "https://careers.nike.com/" + j["originalURL"]
            out[j["requisitionID"]] = {
                "id": f"nike:{j['requisitionID']}",
                "company": "Nike",
                "title": j.get("title") or "",
                "location": ", ".join(cities + ["India"]),
                "url": url,
                "date": "",
                "meta": ("ld", url),
            }
        if not data["jobs"] or page * 10 >= data["totalJob"]:
            break
        page += 1
        time.sleep(0.3)
    return list(out.values())


SALESFORCE_FILES = "https://a.sfdcstatic.com/digital/xsf/careers/prod/"


def fetch_salesforce():
    """The job list comes without descriptions; those are in a second, bigger file (salesforce_descriptions)."""
    r = session.get(SALESFORCE_FILES + "jobs_1.json", timeout=40)
    r.raise_for_status()
    out = []
    for j in r.json()["Report_Entry"]:
        if "India" not in (j.get("Countries") or []):
            continue
        places = [j.get("Job_Requisition_Primary_Location") or "",
                  *(j.get("Job_Requisition_Additional_Locations") or "").split(";")]
        out.append({
            "id": f"sf:{j['Job_Requisition_Ref_ID']}",
            "company": "Salesforce",
            "title": j.get("Job_Posting_Title") or "",
            "location": ", ".join(p.strip() for p in places if p.strip().startswith("India")) or "India",
            "url": j["External_Job_Posting_Site"],
            "date": j.get("External_Job_Posting_Start_Date") or "",
            "meta": ("sf", j["Job_Requisition_Ref_ID"]),
        })
    return out


@lru_cache(maxsize=1)
def salesforce_descriptions():
    r = session.get(SALESFORCE_FILES + "jobs_2.json", timeout=60)
    r.raise_for_status()
    return {j["Job_Requisition_Ref_ID"]: j.get("Job_Description") for j in r.json()["Report_Entry"]}


def fetch_sharechat():
    r = session.post("https://sharechat.mynexthire.com/employer/careers/reqlist/get", timeout=30,
                     json={"source": "careers", "code": "", "filterByBuId": -1})
    r.raise_for_status()
    out = []
    for j in r.json()["reqDetailsBOList"]:
        page = {"pageType": "jd", "cvSource": "careers", "reqId": j["reqId"],
                "requester": {"id": "", "code": "", "name": ""}, "page": "careers", "bufilter": -1, "customFields": {}}
        link = base64.b64encode(json.dumps(page, separators=(",", ":")).encode()).decode()
        years = ""
        if j.get("expMin") is not None and j.get("expMax"):
            years = f"{j['expMin']:g}-{j['expMax']:g} years experience. "
        out.append({
            "id": f"share:{j['reqId']}",
            "company": "ShareChat",
            "title": j.get("reqTitle") or "",
            "location": f"{j.get('location') or ''}, India".lstrip(", "),
            "url": f"https://sharechat.mynexthire.com/employer/jobs?src=careers&p={quote(link)}",
            "date": "",
            "desc": years + to_text(j.get("jdDisplay")),
        })
    return out


def _date_from_rss(text):
    if re.match(r"\d{4}-\d\d-\d\d", text or ""):
        return text[:10]
    try:
        return parsedate_to_datetime(text).date().isoformat()
    except (TypeError, ValueError):
        return ""


def fetch_infor():
    r = session.get("https://careers.infor.com/jobs.rss", timeout=40)
    r.raise_for_status()
    out = []
    for x in re.findall(r"<item>(.*?)</item>", r.content.decode("utf-8"), re.S):
        f = dict(re.findall(r"<(title|link|pubDate|content:encoded)>(.*?)</\1>", x, re.S))
        text = to_text(f["content:encoded"])
        loc = re.search(r"Location:\s*</strong>(.*?)</p>", html.unescape(f["content:encoded"]), re.S)
        out.append({
            "id": f"inf:{f['link'].rstrip('/').rsplit('/', 1)[-1]}",
            "company": "Infor",
            "title": to_text(f["title"]),
            "location": to_text(loc.group(1)) if loc else "Unknown",
            "url": f["link"],
            "date": _date_from_rss(f.get("pubDate")),
            "desc": text,
        })
    return out


def fetch_epam():
    out = []
    while len(out) < 500:
        r = session.get("https://careers.epam.com/api/jobs/v2/search/careers-i18n", timeout=30, params={
            "from": len(out), "size": 50, "lang": "en", "facets": "country=4060741400035606931"})  # India
        r.raise_for_status()
        data = r.json()["data"]
        for j in data["jobs"]:
            category = j.get("category") or {}
            out.append({
                "id": f"epam:{j['uid']}",
                "company": "EPAM",
                "title": j.get("name") or "",
                "location": ", ".join(c["name"] for c in j.get("city") or [] if c.get("name")) + ", India",
                "url": "https://careers.epam.com" + j["seo"]["url"],
                "date": (j.get("created_at") or "")[:10],
                "desc": to_text(" ".join([j.get("description") or "", json.dumps(category, ensure_ascii=False),
                                          " ".join(j.get("skills") or [])])),
            })
        if not data["jobs"] or len(out) >= data["total"]:
            break
    return out


def fetch_apple():
    """Apple's newest India jobs that mention Java (its search covers the description)."""
    r = session.get("https://jobs.apple.com/en-in/search", timeout=30,
                    params={"location": "india-INDC", "search": "java", "sort": "newest"})
    r.raise_for_status()
    raw = re.search(r'__staticRouterHydrationData = JSON\.parse\((".*?")\);', r.text).group(1)
    jobs = json.loads(json.loads(raw))["loaderData"]["search"]["searchResults"]
    return [{
        "id": f"apple:{j['positionId']}",
        "company": "Apple",
        "title": j.get("postingTitle") or "",
        "location": ", ".join(l["name"] for l in j.get("locations") or []) + ", India",
        "url": f"https://jobs.apple.com/en-in/details/{j['positionId']}/{j['transformedPostingTitle']}",
        "date": j.get("postingDate") or "",
        "meta": ("apple", j["positionId"], j["transformedPostingTitle"]),
    } for j in jobs]


def fetch_cult():
    """Cure.fit / Cult.fit, all India."""
    out = []
    while len(out) < 400:
        r = session.post("https://public.zwayam.com/jobs/search", timeout=25, data={
            "domain": "careers.cult.fit", "companyId": "MTU0NzA=",
            "filterCri": json.dumps({"paginationStartNo": len(out), "selectedCall": "sort", "anyOfTheseWords": "",
                                     "sortCriteria": {"name": "modifiedDate", "isAscending": False}})})
        r.raise_for_status()
        data = r.json()["data"]
        for j in (x["_source"] for x in data["data"]):
            out.append({
                "id": f"cult:{j['id']}",
                "company": "Cure.fit",
                "title": j.get("jobTitle") or "",
                "location": f"{j.get('location') or ''}, India",
                "url": f"https://careers.cult.fit/cult/jobview/{j['jobUrl']}",
                "date": _date_from_ms(j.get("jobCreatedDate")),
                "desc": f"{j.get('yrsOfExperience') or ''} experience. " + to_text(" ".join(str(j.get(k) or "") for k in (
                    "shortDescription", "role", "longDescription", "skillSet"))),
            })
        if not data["data"] or not data.get("hasMoreData"):
            break
    return out


def fetch_indiamart():
    r = session.get("https://joblist.klimb.io/indiamart", timeout=25)
    r.raise_for_status()
    out = []
    for block in re.split(r'(?=<div\s+data-template-department=)', r.text)[1:]:
        jid = re.search(r"/indiamart/([0-9a-f]{24})", block)
        if not jid:  # the page's own blank template
            continue
        title = re.search(r'class="role-new role">(.*?)</div>', block, re.S)
        years = re.search(r"\d+\s*-\s*\d+ years", block)
        city = re.search(r'data-template-locaName="([^"]*)"', block)
        out.append({
            "id": f"im:{jid.group(1)}",
            "company": "IndiaMART",
            "title": to_text(title.group(1)),
            "location": f"{city.group(1) if city else ''}, India",
            "url": f"https://jobs.klimb.io/indiamart/{jid.group(1)}?source=careers",
            "date": "",
            "meta": ("im", jid.group(1), years.group(0) if years else ""),
        })
    if not out:
        raise ValueError("careers page listed no jobs")
    return out


def fetch_jio():
    """The newest 10 jobs in Jio's two technical categories."""
    base = "https://careers.jio.com/"
    r = session.get(base + "frmJobCategories.aspx", timeout=30)
    r.raise_for_status()
    links = [(to_text(label), href) for href, label in
             re.findall(r'href="(frmfuncwisejob[^"]+)">(.*?)</a>', r.text, re.S)]
    out = []
    for category in ("IT & Systems", "Engineering & Technology"):
        href = next(h for label, h in links if category in label)
        r = session.get(base + html.unescape(href).replace("+", "%2B"), timeout=30)
        r.raise_for_status()
        for href, title, jid, city, posted in re.findall(
                r'href="(frmjobdescription[^"]+)">([^<]*?)\(\s*(\d+)\s*\)</a>.*?_Label2_\d+">(.*?)</span>'
                r'.*?_Label1_\d+">(.*?)</span>', r.text, re.S):
            url = base + html.unescape(href).replace("+", "%2B")
            out.append({
                "id": f"jio:{jid}",
                "company": "Jio",
                "title": to_text(title),
                "location": f"{to_text(city)}, India",
                "url": url,
                "date": to_text(posted),
                "meta": ("page", url, "Job Responsibilities", "Please update your profile"),
            })
    if not out:
        raise ValueError("careers page listed no jobs")
    return out


# ---------- TELEGRAM ----------
def send_telegram(text: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    for _ in range(3):
        try:
            r = requests.post(url, json=payload, timeout=15)
        except requests.RequestException as e:
            # `from None` + no str(e): request errors can contain the URL (and the bot token)
            raise RuntimeError(f"Telegram request failed: {type(e).__name__}") from None
        if r.status_code == 429:
            try:
                wait = r.json().get("parameters", {}).get("retry_after", 5)
            except ValueError:
                wait = 5
            time.sleep(wait + 1)
            continue
        if not r.ok:
            raise RuntimeError(f"Telegram HTTP {r.status_code}: {redact(r.text[:200])}") from None
        return
    raise RuntimeError("Telegram rate-limited")


def format_job(job: dict) -> str:
    e = html.escape
    locs = job["locations"]
    loc_text = ", ".join(locs[:3]) + (f" +{len(locs) - 3} more" if len(locs) > 3 else "")
    lines = [f"<b>{e(job['company'])}</b>", e(job["title"]),
             f"Location: {e(loc_text)}",
             f"Experience: {e(job.get('exp', 'not specified'))}"]
    if job.get("match"):
        lines.append(f"Matched: {e(job['match'])}")
    if job.get("date"):
        lines.append(f"Date: {e(job['date'])}")
    lines.append(f"<a href=\"{html.escape(job['url'], quote=True)}\">Apply here</a>")
    return "\n".join(lines)


def group_pending(pending: list) -> list:
    """Same role listed once per city -> one alert with all locations. Jobs that share a title but
    have different descriptions are different jobs and stay separate."""
    groups = {}
    for j in pending:
        key = (j["company"], j["title"].strip().lower(), j.get("desc", "").strip())
        g = groups.setdefault(key, {**j, "ids": [], "locations": []})
        g["ids"].append(j["id"])
        if j["location"] not in g["locations"]:
            g["locations"].append(j["location"])
    return list(groups.values())


# ---------- STATE ----------
def load_state(today: date) -> dict:
    empty = {"seen": {}, "baselined": [], "fail_counts": {}, "retries": {},
             "last_fetched": {}, "workday_filters": {}, "initialized": False}
    if not os.path.exists(STATE_FILE):
        return empty
    with open(STATE_FILE, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):  # oldest format: plain list of IDs
        data = {"seen": data, "baselined": [], "initialized": True}
    if isinstance(data.get("seen"), list):  # previous format: list -> {id: last_seen_date}
        data["seen"] = {i: today.isoformat() for i in data["seen"]}
    data.setdefault("seen", {})
    data.setdefault("baselined", [])
    data.setdefault("fail_counts", {})
    data.setdefault("retries", {})
    data.setdefault("last_fetched", {})
    data.setdefault("workday_filters", {})
    data.setdefault("initialized", True)
    return data


def save_state(seen: dict, baselined: set, fail_counts: dict, retries: dict,
               last_fetched: dict) -> None:
    retries = {k: v for k, v in retries.items() if k not in seen}
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"seen": dict(sorted(seen.items())), "baselined": sorted(baselined),
                   "fail_counts": fail_counts, "retries": retries,
                   "last_fetched": last_fetched, "workday_filters": workday_filters, "initialized": True},
                  f, indent=1)
    os.replace(tmp, STATE_FILE)  # atomic: never leaves a half-written state file


# ---------- SOURCES ----------
def build_sources() -> list:
    s = []
    s += [{"fn": fetch_greenhouse, "args": (k, n), "label": f"gh/{k}", "prefix": f"gh:{k}:"}
          for k, n in GREENHOUSE.items()]
    s += [{"fn": fetch_lever, "args": (k, n), "label": f"lv/{k}", "prefix": f"lv:{k}:"}
          for k, n in LEVER.items()]
    s += [{"fn": fetch_ashby, "args": (k, n), "label": f"as/{k}", "prefix": f"as:{k}:"}
          for k, n in ASHBY.items()]
    s += [{"fn": fetch_smartrecruiters, "args": (k, n), "label": f"sr/{k}", "prefix": f"sr:{k}:"}
          for k, n in SMARTRECRUITERS.items()]
    s += [{"fn": fetch_workday, "args": cfg, "label": f"wd2/{cfg[0]}", "prefix": f"wd:{cfg[2]}:"}
          for cfg in WORKDAY]
    s += [{"fn": fetch_oracle, "args": cfg, "label": f"oc/{cfg[0]}", "prefix": f"oc:{cfg[1]}:"}
          for cfg in ORACLE]
    s += [
        {"fn": fetch_amazon, "args": (), "label": "custom/amazon", "prefix": "amz:"},
        {"fn": fetch_deshaw, "args": (), "label": "custom/deshaw", "prefix": "des:"},
        {"fn": fetch_cloudflare, "args": (), "label": "gh/cloudflare", "prefix": "gh:cloudflare:"},
        {"fn": fetch_deutsche_bank, "args": (), "label": "custom/deutschebank", "prefix": "db:"},
        {"fn": fetch_wells_fargo, "args": (), "label": "custom/wellsfargo", "prefix": "wf:"},
        {"fn": fetch_nike, "args": (), "label": "custom/nike", "prefix": "nike:"},
        {"fn": fetch_salesforce, "args": (), "label": "custom/salesforce", "prefix": "sf:"},
        {"fn": fetch_sharechat, "args": (), "label": "custom/sharechat", "prefix": "share:"},
        {"fn": fetch_infor, "args": (), "label": "custom/infor", "prefix": "inf:"},
        {"fn": fetch_epam, "args": (), "label": "custom/epam", "prefix": "epam:"},
        {"fn": fetch_apple, "args": (), "label": "custom/apple", "prefix": "apple:"},
        {"fn": fetch_cult, "args": (), "label": "custom/curefit", "prefix": "cult:"},
        {"fn": fetch_indiamart, "args": (), "label": "custom/indiamart", "prefix": "im:"},
        {"fn": fetch_jio, "args": (), "label": "custom/jio", "prefix": "jio:"},
    ]
    s += [{"fn": fetch_eightfold, "args": cfg, "label": f"ef/{cfg[0]}", "prefix": f"ef:{cfg[1]}:"}
          for cfg in EIGHTFOLD]
    s += [{"fn": fetch_phenom, "args": cfg, "label": f"ph/{cfg[0]}", "prefix": f"ph:{cfg[0]}:"}
          for cfg in PHENOM]
    s += [{"fn": fetch_job_feed, "args": (name, key, url), "label": f"custom/{key}", "prefix": f"{key}:",
           "every_minutes": minutes} for name, key, url, minutes in JOB_FEEDS]
    s += [{"fn": fetch_keka, "args": cfg, "label": f"kk/{cfg[0]}", "prefix": f"kk:{cfg[0]}:"}
          for cfg in KEKA]
    s += [{"fn": fetch_kula, "args": (k, n), "label": f"ku/{k}", "prefix": f"ku:{k}:"}
          for k, n in KULA.items()]
    s += [{"fn": fetch_ripplehire, "args": cfg, "label": f"rh/{cfg[0]}", "prefix": f"rh:{cfg[0]}:"}
          for cfg in RIPPLEHIRE]
    return s


def run_source(src: dict):
    try:
        return src, src["fn"](*src["args"]), None
    except Exception as e:
        return src, None, e


def run_workday_batch(queue: list, deadline: float) -> list:
    """Reads up to WORKDAY_PER_RUN companies, one after another. When a Workday server (wd1, wd5...)
    says "slow down", its other companies are left for the next run. After WORKDAY_MAX_BUSY
    busy servers we stop altogether."""
    results, busy, read = [], set(), 0
    for src in queue:
        if read >= WORKDAY_PER_RUN:
            break
        if time.monotonic() > deadline:
            print("::notice::Workday time budget used up, remaining companies wait for next run")
            break
        server = src["args"][1].split(".", 1)[1]  # "nvidia.wd5.myworkdayjobs.com" -> "wd5.my..."
        if server in busy:
            continue
        res = run_source(src)
        results.append(res)
        if isinstance(res[2], RateLimited):
            busy.add(server)
            if len(busy) >= WORKDAY_MAX_BUSY:
                print("::notice::Several Workday servers are busy, skipping the rest this run")
                break
        else:
            read += 1
    print(f"Workday: {read} companies read, busy servers: {sorted(busy) or 'none'}")
    return results


def dry_run_source(src):
    """Reads one company and decides on every job. Returns (jobs, error)."""
    src, jobs, err = run_source(src)
    for j in jobs or []:
        reason = title_skip_reason(j)
        j["status"], j["exp"] = ("skip", reason) if reason else check_job(j)
    return src, jobs, err


def dry_run():
    """Checks every company once and prints what would match among the newest open jobs.
    Sends nothing and does not touch seen_jobs.json. All decisions go to DRY_RUN_FILE."""
    sources = build_sources()
    workday = [s for s in sources if s["label"].startswith("wd2/")]
    others = [s for s in sources if not s["label"].startswith("wd2/")]
    with ThreadPoolExecutor(8) as ex, ThreadPoolExecutor(5) as wd_ex:
        futures = [ex.submit(dry_run_source, s) for s in others]
        futures += [wd_ex.submit(dry_run_source, s) for s in workday]
        results = [f.result() for f in futures]

    decisions, reasons, matched = [], {}, []
    for src, jobs, err in results:
        if err is not None:
            print(f"FAILED  {src['label']}: {type(err).__name__}: {str(err)[:160]}")
            continue
        for j in jobs:
            if j["status"] == "ok":
                matched.append(j)
            else:
                reason = j["exp"] or f"description not readable ({j['status']})"
                reasons[reason] = reasons.get(reason, 0) + 1
            decisions.append({"company": j["company"], "title": j["title"], "location": j["location"],
                              "status": j["status"], "reason": j["exp"], "match": j.get("match", ""),
                              "date": j["date"], "url": j["url"]})
        in_india = sum(j["exp"] != "not in India" for j in jobs)
        print(f"ok      {src['label']}: {len(jobs)} jobs read, {in_india} in India")

    alerts = group_pending(matched)
    print(f"\n===== {len(alerts)} matching jobs =====\n")
    for a in alerts:
        print(f"{a['company']} | {a['title']} | {', '.join(a['locations'][:3])} | {a['exp']} | "
              f"{a['match']} | {a['date']}\n    {a['url']}")
    print("\n===== skipped =====")
    for reason, n in sorted(reasons.items(), key=lambda x: -x[1]):
        print(f"{n:6}  {reason}")
    with open(DRY_RUN_FILE, "w", encoding="utf-8") as f:
        json.dump(decisions, f, indent=1, ensure_ascii=False)


def main():
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, or test with --dry-run")
    start = time.monotonic()
    today = date.today()
    today_s = today.isoformat()
    state = load_state(today)
    first_run = not state["initialized"]
    seen, baselined = state["seen"], set(state["baselined"])
    fail_counts, retries = state["fail_counts"], state["retries"]
    last_fetched = state["last_fetched"]
    workday_filters.clear()
    workday_filters.update(state["workday_filters"])

    sources = build_sources()
    # Workday is slow and rate-limited: one thread, a few companies per run (least recently
    # fetched first). Everything else is fetched in parallel.
    wd_all = [s for s in sources if s["label"].startswith("wd2/")]
    def read_recently(s):
        wait = SMARTRECRUITERS_MINUTES if s["label"].startswith("sr/") else s.get("every_minutes", 0)
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=wait)).isoformat()
        return wait and last_fetched.get(s["label"], "") > cutoff

    others = [s for s in sources if not s["label"].startswith("wd2/") and not read_recently(s)]
    wd_queue = sorted(wd_all, key=lambda s: last_fetched.get(s["label"], ""))
    with ThreadPoolExecutor(max_workers=7) as ex:
        wd_future = ex.submit(run_workday_batch, wd_queue, start + WORKDAY_BUDGET_SECONDS)
        results = list(ex.map(run_source, others))
        results += wd_future.result()

    pending, failed, candidates = [], [], []
    desc_fetches = 0
    ok_labels, rate_limited_hosts = set(), set()
    for src, jobs, err in results:
        label = src["label"]
        if isinstance(err, RateLimited):  # not a failure: goes to the back of the queue
            print(f"::notice::{label} rate-limited by Workday, will retry later")
            last_fetched[label] = datetime.now(timezone.utc).isoformat()
            continue
        if err is not None:
            failed.append(src)
            fail_counts[label] = fail_counts.get(label, 0) + 1
            if label.startswith("wd2/") and fail_counts[label] >= FAIL_ALERT_AFTER:
                # keeps failing: back of the queue, so it doesn't use up the others' turns
                last_fetched[label] = datetime.now(timezone.utc).isoformat()
            print(f"::warning::{label} failed ({fail_counts[label]} in a row): "
                  f"{type(err).__name__}: {redact(err)}")
            continue
        fail_counts[label] = 0
        ok_labels.add(label)
        if label.startswith(("wd2/", "sr/")) or src.get("every_minutes"):
            last_fetched[label] = datetime.now(timezone.utc).isoformat()

        # Jobs outside India are never remembered, so a city added to LOCATION_REGEX later still counts
        abroad = {j["id"] for j in jobs if title_skip_reason(j) == "not in India"}
        for j in jobs:
            if j["id"] in abroad:
                seen.pop(j["id"], None)
            elif j["id"] in seen:  # refresh "last seen" so active postings are never pruned
                seen[j["id"]] = today_s
        new = [j for j in jobs if j["id"] not in seen and j["id"] not in abroad]

        if label not in baselined and not BACKFILL_EXISTING:
            # first time we see this source: silently record all but the most recent jobs
            recent = []
            for j in new:
                age = job_age(j, today)
                if CATCH_UP_DAYS and age is not None and age <= CATCH_UP_DAYS:
                    recent.append(j)
                else:
                    seen[j["id"]] = today_s
            new = recent
        baselined.add(label)
        candidates += new

    if not first_run or BACKFILL_EXISTING:
        # newest first, so a backlog never holds up fresh jobs. No date: it only just appeared
        candidates.sort(key=lambda j: job_age(j, today) or 0)
        for j in candidates:
            if title_skip_reason(j):
                seen[j["id"]] = today_s
                continue
            if (job_age(j, today) or 0) > MAX_AGE_DAYS:
                seen[j["id"]] = today_s  # an old posting that only now moved into view
                continue
            # Enough alerts are already queued for this run: leave the rest unseen for next run
            if len(pending) >= MAX_ALERTS_PER_RUN:
                continue
            host = j["meta"][1] if j.get("meta") and j["meta"][0] == "wd" else None
            if host in rate_limited_hosts:  # Workday already said "slow down" this run
                continue
            if "desc" not in j:  # this job needs a description download
                if desc_fetches >= MAX_DESC_FETCHES_PER_RUN:
                    continue
                if time.monotonic() - start > RUN_BUDGET_SECONDS:
                    continue  # out of time: leave unseen, picked up next run
                desc_fetches += 1
            status, exp = check_job(j)
            if status == "ok" and (job_age(j, today) or 0) > MAX_AGE_DAYS:
                status = "skip"  # some sites show the date only on the job's own page
            if status == "skip":
                seen[j["id"]] = today_s
                retries.pop(j["id"], None)
            elif status == "ok":
                j["exp"] = exp
                pending.append(j)  # marked seen only after the alert is sent
            elif status == "defer":  # rate-limited: leave unseen, no retry penalty
                if host:
                    rate_limited_hosts.add(host)
            else:  # "retry": try again next run, but give up after MAX_RETRIES
                n = retries.get(j["id"], 0) + 1
                if n >= MAX_RETRIES:
                    seen[j["id"]] = today_s
                    retries.pop(j["id"], None)
                    print(f"::warning::giving up on {j['company']} - {j['title']} after {n} tries")
                else:
                    retries[j["id"]] = n

    # prune old IDs, but never from a source that failed this run
    failed_prefixes = tuple(s["prefix"] for s in sources if s["label"] not in ok_labels)
    cutoff = (today - timedelta(days=PRUNE_AFTER_DAYS)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= cutoff or k.startswith(failed_prefixes)}

    if first_run and not BACKFILL_EXISTING:
        save_state(seen, baselined, fail_counts, retries, last_fetched)
        send_telegram(f"Job monitor initialized. Tracking {len(seen)} existing roles "
                      f"across {len(sources) - len(failed)} companies.")
        return

    alerts = group_pending(pending)
    if first_run:
        try:
            send_telegram(f"Job monitor started on {len(sources) - len(failed)} companies. "
                          f"Sending matching roles that already exist, up to {MAX_ALERTS_PER_RUN} "
                          f"per run until all are delivered.")
        except Exception as e:
            print(f"::warning::Telegram send failed: {redact(e)}")
    sent = 0
    for job in alerts[:MAX_ALERTS_PER_RUN]:
        try:
            send_telegram(format_job(job))
        except Exception as e:
            print(f"::warning::Telegram send failed: {redact(e)}")
            break
        for jid in job["ids"]:
            seen[jid] = today_s
            retries.pop(jid, None)
        sent += 1
        time.sleep(1.1)

    # tell me when a source has been broken for several runs (slug changed, API moved, ...)
    for src in failed:
        n = fail_counts[src["label"]]
        if n == FAIL_ALERT_AFTER:
            try:
                send_telegram(f"Job monitor: source <b>{html.escape(src['label'])}</b> has failed "
                              f"{n} runs in a row. Check its slug/API.")
            except Exception as e:
                print(f"::warning::Telegram send failed: {redact(e)}")

    save_state(seen, baselined, fail_counts, retries, last_fetched)
    print(f"Done. Sent {sent} alerts, {len(alerts) - sent} queued, {len(failed)} sources failed.")
    if failed and len(failed) == len(sources):
        raise SystemExit("All sources failed")


if __name__ == "__main__":
    if "--dry-run" in sys.argv[1:]:
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)  # Windows consoles
        dry_run()
    else:
        main()
