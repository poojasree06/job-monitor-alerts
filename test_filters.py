"""Offline checks of the filter rules. Run: python -m unittest test_filters"""
import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest import mock

import monitor
from monitor import check_job, group_pending, keka_years, title_skip_reason, years_required

JAVA_DESC = "You will build services in Java and Spring Boot. "


def job(title, desc="", location="Bengaluru, India"):
    return {"id": "gh:test:1", "company": "Test", "title": title, "location": location, "desc": desc}


def decide(title, desc=JAVA_DESC, location="Bengaluru, India"):
    """('ok', experience label) or ('skip', reason), as the monitor would decide."""
    j = job(title, desc, location)
    reason = title_skip_reason(j)
    return ("skip", reason) if reason else check_job(j)


def setUpModule():
    """Most tests check the skill rules, so they run with ALL_SOFTWARE_JOBS off."""
    p = mock.patch.object(monitor, "ALL_SOFTWARE_JOBS", False)
    p.start()
    unittest.addModuleCleanup(p.stop)


class AllSoftwareJobs(unittest.TestCase):
    """ALL_SOFTWARE_JOBS on: any software title counts, whatever skills it asks for."""
    OTHER = "You know Go and Kafka. 1-3 years of experience."

    def setUp(self):
        p = mock.patch.object(monitor, "ALL_SOFTWARE_JOBS", True)
        p.start()
        self.addCleanup(p.stop)

    def test_accepted_without_my_skills(self):
        for t in ["Software Engineer", "SDE II", "Python Developer", "Data Engineer", "Machine Learning Engineer",
                  "DevOps Engineer", "Site Reliability Engineer", "Software Engineer, iOS", "Android Mobile App Developer_EPT",
                  ".NET Developer", ".Net Angular Developer", "C++ Developer", "Security Engineer 2", "Data Scientist, Evaluations", "Cloud Engineer (Azure)",
                  "Forward Deployed Engineer", "SW_TypeScript_NodeJS_Developer_ECT", "Database Reliability Engineer",
                  "AI Product Engineer", "Low Latency Developer", "Backend Engineer", "Frontend Engineer", "Software Engineer, Backend Core Services",
                  "ServiceNow Developer - Hardware Asset Management", "Member of Technical Staff"]:
            self.assertEqual(decide(t, self.OTHER), ("ok", "1-3 years"), t)

    def test_still_skipped(self):
        for t in ["Senior Software Engineer", "Staff Android Engineer", "Staff SRE", "Software Engineering Intern", "Engineering Manager", "QA Engineer",
                  "Software Development Engineer in Test", "Technical Support Engineer", "Cloud Support Engineer",
                  "Solutions Engineer", "Customer Success Engineer", "Hardware Engineer III", "Mechanical Engineer",
                  "Business Developer", "Product Manager, Platform", "Data Analyst", "Learning & Development Partner - Data Engineering",
                  "ECT2_TestAutomation_Engineer", "Calibration Engineer - ADAS Application", "Accountant"]:
            self.assertEqual(decide(t, self.OTHER)[0], "skip", t)
        self.assertEqual(decide("Python Developer", "5+ years of experience."), ("skip", "asks for 5+ years"))
        self.assertEqual(decide("Python Developer", self.OTHER, "Austin, US"), ("skip", "not in India"))

    def test_unclear_engineer_title_needs_a_skill(self):
        self.assertEqual(decide("Network Engineer", self.OTHER)[0], "skip")
        self.assertEqual(decide("Integration Engineer", "Java and REST. 1-3 years of experience.")[0], "ok")

    def test_alert_says_whether_my_skills_are_named(self):
        for desc, want in ((self.OTHER, "software job, your skills not mentioned"), ("Java", "Java in description")):
            j = job("Backend Engineer", desc)
            check_job(j)
            self.assertEqual(j["match"], want)


class Titles(unittest.TestCase):
    def test_accepted(self):
        for t in ["Java Developer", "Junior Java Developer", "Java/Python Developer", "Software Engineer II",
                  "Backend Engineer", "Back End Developer", "SDE-2", "Full Stack Engineer",
                  "Member of Technical Staff", "Spring Boot Developer", "Entry Level Software Engineer", "Software Dev Engineer II",
                  "Platform Engineer 2", "Software Engr II", "IT:Tech Engineer - Development",
                      "Developer", "Engineer 2", "Associate Engineer - Platform", "Analyst", "Programmer Analyst II", "Member, Tech (Trading)", "AWS Dev_Java_2 to 3yrs_RA"]:
            self.assertEqual(decide(t)[0], "ok", t)

    def test_skipped(self):
        for t in ["Senior Java Developer", "Sr. Java Developer", "Lead Java Engineer", "Staff Software Engineer",
                  "Java Architect", "Java Intern", "Graduate Software Engineer", "Python Developer",
                  "Data Engineer", "Machine Learning Engineer", "Software Engineer, iOS",
                  "Software Engineer in Test", "Java SDET", "API Software Engineer - AVP", "Dev_Java_6 to 9yrs", "Software Engineer, Test", "Software Engineer (College Grad)", "Sales Manager"]:
            self.assertEqual(decide(t)[0], "skip", t)

    def test_location(self):
        self.assertEqual(decide("Java Developer", location="Austin, US"), ("skip", "not in India"))
        self.assertEqual(decide("Java Developer", location="Indianapolis"), ("skip", "not in India"))
        self.assertEqual(decide("Java Developer", location="Kochi")[0], "ok")


class Java(unittest.TestCase):
    def test_general_title_needs_java_in_description(self):
        self.assertEqual(decide("Software Engineer", "We use Go and Python."),
                         ("skip", "no Java or web skills in description"))
        self.assertEqual(decide("Software Engineer", "Strong JavaScript skills.")[0], "ok")
        self.assertEqual(decide("Software Engineer", "Experience in Java, Python or Go.")[0], "ok")


class Frontend(unittest.TestCase):
    REACT = "Build web pages in React. 1-3 years of experience."

    def test_accepted(self):
        for t in ["Frontend Developer", "Front-End Engineer II", "Front End Developer", "Software Engineer, Frontend",
                  "UI Developer", "UI/UX Developer", "Web Developer", "JavaScript Developer", "SDE_Frontend_2"]:
            self.assertEqual(decide(t, self.REACT), ("ok", "1-3 years"), t)
        for t in ["React Developer", "ReactJS Developer", "React.js Engineer", "Next.js Developer",
                  "Full Stack Developer (React/Node)"]:
            self.assertEqual(decide(t, "1-3 years of experience.")[0], "ok", t)

    def test_skipped(self):
        for t in ["Senior Frontend Engineer", "Lead React Developer", "Frontend Intern", "React Native Developer",
                  "Angular Frontend Developer", "UI/UX Designer", "Frontend Engineer - Mobile"]:
            self.assertEqual(decide(t, self.REACT)[0], "skip", t)
        self.assertEqual(decide("Frontend Developer", self.REACT.replace("1-3", "5+"))[0], "skip")

    def test_description_must_name_a_web_skill(self):
        for desc in ("Reactjs", "React.js", "NextJS", "Next.js", "HTML, CSS, React", "HTML5", "CSS", "TypeScript", "Javascript"):
            self.assertEqual(decide("Frontend Developer", desc)[0], "ok", desc)
        for desc in ("Angular and Java", "You react quickly", "React to incidents", "React Native", "next steps"):
            self.assertEqual(decide("Frontend Developer", desc), ("skip", "no Java or web skills in description"), desc)

    def test_general_titles_count_too(self):
        for t in ("Software Engineer", "SDE-2", "Full Stack Engineer"):
            for skill in ("React", "Next.js", "HTML", "CSS", "TypeScript", "JavaScript"):
                self.assertEqual(decide(t, f"You know {skill}.")[0], "ok", (t, skill))
        self.assertEqual(decide("Python Developer", self.REACT)[0], "skip")
        self.assertEqual(decide("Java Frontend Developer")[0], "ok")

    def test_alert_names_the_skill(self):
        for title, desc, want in [("Software Engineer", "Java and React", "Java in description"),
                                  ("Software Engineer", "HTML, CSS, React", "React in description"),
                                  ("TypeScript Developer", "", "TypeScript in title")]:
            j = job(title, desc)
            check_job(j)
            self.assertEqual(j["match"], want)


class Years(unittest.TestCase):
    def check(self, text, expected):
        self.assertEqual(decide("Java Developer", JAVA_DESC + text), expected, text)

    def test_years(self):
        self.check("0-2 years of experience.", ("ok", "0-2 years"))
        self.check("1-3 years of experience.", ("ok", "1-3 years"))
        self.check("2+ years of experience.", ("ok", "2+ years"))
        self.check("3-5 years of experience.", ("ok", "3-5 years (stretch)"))
        self.check("3+ years of experience.", ("ok", "3+ years (stretch)"))
        self.check("0+ years of experience.", ("ok", "0+ years"))
        self.check("4+ years of experience.", ("skip", "asks for 4+ years"))
        self.check("Minimum five years of experience.", ("skip", "asks for 5+ years"))
        self.check("", ("ok", "not specified"))
        self.check("Candidate persona: 3-4 years in SaaS integrations.", ("ok", "3-4 years (stretch)"))
        self.check("We have been innovating for 40 years to create solutions.", ("ok", "not specified"))

    def test_years_in_title_win(self):
        for title, expected in [
            ("Software Engineer - Backend (5-7) YOE, Core", ("skip", "asks for 5-7 years")),
            ("Software Engineer (Data Platform, 3-5 years)", ("ok", "3-5 years (stretch)")),
            ("Java Developer (1 - 2 years of experience)", ("ok", "1-2 years")),
            ("Java Developer (06 months - 24 months experience)", ("ok", "0-2 years")),
            ("Java Developer (8+ yrs)", ("skip", "asks for 8+ years")),
            ("Software Engineer (004)", ("ok", "3+ years (stretch)")),
        ]:
            self.assertEqual(decide(title, JAVA_DESC + "3+ years of experience."), expected, title)


class Alerts(unittest.TestCase):
    def test_grouping(self):
        a, b, c = job("SWE", "one", "Pune"), job("SWE", "one", "Chennai"), job("SWE", "two", "Pune")
        groups = group_pending([a, b, c])
        self.assertEqual([g["locations"] for g in groups], [["Pune", "Chennai"], ["Pune"]])


class DEShaw(unittest.TestCase):
    def test_senior_member_is_judged_by_years(self):
        for title in ("Senior Member, Tech (Trading)", "Member/Senior Member, Tech"):
            shaw = {**job(title), "id": "des:1"}
            self.assertIsNone(title_skip_reason(shaw), title)
            self.assertEqual(title_skip_reason(job(title)), "senior title", title)
        self.assertEqual(title_skip_reason({**job("Lead, Tech"), "id": "des:1"}), "senior title")


class PlainTitles(unittest.TestCase):
    def test_other_kinds_of_analyst_and_engineer_are_skipped(self):
        for title in ("Business Analyst", "Financial Analyst", "Mechanical Engineer II", "Support Engineer",
                      "Data Analyst", "Business Developer"):
            self.assertIsNotNone(title_skip_reason(job(title)), title)

    def test_plain_title_still_needs_java(self):
        self.assertEqual(check_job(job("Analyst", "Excel and reporting, 1-3 years"))[0], "skip")
        self.assertEqual(check_job(job("Analyst", "Java and SQL, 1-3 years"))[0], "ok")


class Keka(unittest.TestCase):
    def test_typed_in_years(self):
        for text, want in (("2-4", (2, 4)), ("3+ yrs", (3, 3)), ("2 to 3 years", (2, 3)), ("", None), (None, None)):
            self.assertEqual(years_required(keka_years(text)), want, text)


class WorkdayQueue(unittest.TestCase):
    def run_queue(self, servers, busy):
        def fetch(name, host):
            if host.split(".")[1] in busy:
                raise monitor.RateLimited(name)
            return []
        queue = [{"label": f"wd2/{n}", "fn": fetch, "args": (n, f"{n}.{sv}.myworkdayjobs.com")}
                 for n, sv in enumerate(servers)]
        done = monitor.run_workday_batch(queue, float("inf"))
        return [r[0]["args"][0] for r in done]

    def test_busy_server_does_not_block_the_others(self):
        self.assertEqual(self.run_queue(["wd1", "wd5", "wd1", "wd5", "wd3"], {"wd1"}), [0, 1, 3, 4])

    def test_stops_when_several_servers_are_busy(self):
        self.assertEqual(self.run_queue(["wd1", "wd3", "wd5", "wd12"], {"wd1", "wd3", "wd5"}), [0, 1, 2])

    def test_reads_a_limited_number_per_run(self):
        self.assertEqual(len(self.run_queue(["wd1"] * 50, set())), monitor.WORKDAY_PER_RUN)


class WebPageInsteadOfJobs(unittest.TestCase):
    def test_error_says_what_the_page_said(self):
        reply = mock.Mock(text="<style>x{}</style><h1>Unplanned Outage</h1>", json=mock.Mock(side_effect=ValueError))
        with self.assertRaisesRegex(ValueError, "Unplanned Outage"):
            monitor.read_json(reply)


class WorkdayFilter(unittest.TestCase):
    ARGS = ("X", "x.wd1.myworkdayjobs.com", "x", "site")
    REPLY = {"facets": [{"facetParameter": "locationCountry", "values": [{"id": "in", "descriptor": "India"}]}],
             "jobPostings": [{"title": "SDE", "externalPath": "/1", "postedOn": "Posted Today"}], "total": 1}

    def setUp(self):
        p = mock.patch.dict(monitor.workday_filters, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def fetch(self, reply=None, error=None):
        with mock.patch.object(monitor, "workday_post", side_effect=error,
                               return_value=reply or self.REPLY) as post:
            try:
                jobs = monitor.fetch_workday(*self.ARGS)
            except ValueError:
                jobs = None
        return post, jobs

    def test_filter_is_looked_up_once(self):
        self.assertEqual(self.fetch()[0].call_count, 2)
        post, jobs = self.fetch()
        self.assertEqual((post.call_count, len(jobs)), (1, 1))
        self.assertEqual(post.call_args.args[2]["appliedFacets"], {"locationCountry": ["in"]})

    def test_old_filter_is_looked_up_again(self):
        self.fetch()
        for f in monitor.workday_filters.values():
            f["day"] = "2020-01-01"
        self.assertEqual(self.fetch()[0].call_count, 2)

    def test_filter_is_forgotten_when_the_site_rejects_it(self):
        self.fetch()
        self.assertIsNone(self.fetch(error=ValueError)[1])
        self.assertEqual(monitor.workday_filters, {})


class Locations(unittest.TestCase):
    def test_anywhere_in_india(self):
        for loc in ("Remote - India", "Chennai", "Navi Mumbai", "Greater Noida", "Gurgaon", "Jaipur", "Cochin",
                    "Vizag", "Mysuru", "Thane", "Maharashtra", "Tamil Nadu"):
            self.assertTrue(monitor.LOCATION_REGEX.search(loc), loc)

    def test_other_countries(self):
        for loc in ("Remote", "Remote - US", "Indianapolis, Indiana", "Lahore, Punjab", "Surat Thani", "Salem, Oregon"):
            self.assertFalse(monitor.LOCATION_REGEX.search(loc), loc)


class CatchUp(unittest.TestCase):
    """Whole runs of main() with one made-up company, and no network."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = os.path.join(folder.name, "seen.json")
        self.sent = []
        for name, value in {"STATE_FILE": self.state, "TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "1",
                            "send_telegram": self.sent.append}.items():
            p = mock.patch.object(monitor, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(monitor.time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    def posting(self, n, days):
        day = "" if days is None else (date.today() - timedelta(days=days)).isoformat()
        return {**job(f"Java Developer {n}", JAVA_DESC + str(n)), "id": f"gh:test:{n}", "date": day, "url": "u"}

    def write_state(self, ids, baselined=("gh/test",)):
        with open(self.state, "w") as f:
            json.dump({"seen": {f"gh:test:{i}": date.today().isoformat() for i in ids},
                       "baselined": list(baselined), "initialized": True}, f)

    def run_main(self, jobs):
        self.sent.clear()
        src = {"fn": lambda: [dict(j) for j in jobs], "args": (), "label": "gh/test", "prefix": "gh:test:"}
        with mock.patch.object(monitor, "build_sources", lambda: [src]):
            monitor.main()
        return [m.split("\n")[1].split()[-1] for m in self.sent if "\n" in m]

    def test_recent_open_jobs_sent_once_newest_first(self):
        jobs = [self.posting(1, 2), self.posting(2, 0), self.posting(3, 3), self.posting(4, None)]
        self.write_state([], baselined=())
        self.assertEqual(self.run_main(jobs), ["2", "1"])
        self.assertEqual(self.run_main(jobs), [])
        self.assertEqual(self.run_main(jobs + [self.posting(5, 0)]), ["5"])

    def test_company_read_for_the_first_time(self):
        self.write_state([], baselined=())
        self.assertEqual(self.run_main([self.posting(1, 1), self.posting(2, 9), self.posting(3, None)]), ["1"])

    def test_brand_new_setup(self):
        jobs = [self.posting(1, 1), self.posting(2, 9)]
        self.assertEqual(self.run_main(jobs), [])
        self.assertEqual(self.run_main(jobs), ["1"])

    def test_backlog_continues_and_new_jobs_go_first(self):
        jobs = [self.posting(i, 1) for i in range(30)]
        self.write_state([], baselined=())
        self.assertEqual(len(self.run_main(jobs)), monitor.MAX_ALERTS_PER_RUN)
        again = self.run_main(jobs + [self.posting(99, 0)])
        self.assertEqual((again[0], len(again)), ("99", 6))

    def test_workday_company_that_keeps_failing_goes_to_the_back(self):
        src = {"fn": mock.Mock(side_effect=ValueError), "label": "wd2/X", "prefix": "wd:x:",
               "args": ("X", "x.wd1.myworkdayjobs.com", "x", "site")}
        self.write_state([1])
        for run in range(1, monitor.FAIL_ALERT_AFTER + 1):
            with mock.patch.object(monitor, "build_sources", lambda: [src]), self.assertRaises(SystemExit):
                monitor.main()
            with open(self.state) as f:
                self.assertEqual("wd2/X" in json.load(f)["last_fetched"], run >= monitor.FAIL_ALERT_AFTER)

    def test_handled_jobs_are_never_sent_again(self):
        self.write_state([1])
        self.assertEqual(self.run_main([self.posting(1, 0), self.posting(2, 0)]), ["2"])

    def test_old_job_that_only_now_appears_is_not_sent(self):
        self.write_state([1])
        old = {**self.posting(2, 0), "date": "July 6, 2026"}
        limit = monitor.MAX_AGE_DAYS
        jobs = [self.posting(1, 0), old, self.posting(3, limit + 1), self.posting(4, limit), self.posting(5, None)]
        with mock.patch.object(monitor, "date", mock.Mock(today=lambda: date(2026, 12, 26))):
            jobs[2]["date"], jobs[3]["date"] = "2026-12-18", "2026-12-19"
            self.assertEqual(sorted(self.run_main(jobs)), ["4", "5"])
            self.assertEqual(self.run_main(jobs), [])

    def test_date_shown_only_on_the_job_page(self):
        def read_page(j):
            j["date"] = "2026-07-06" if j["id"].endswith("2") else date.today().isoformat()
            return JAVA_DESC + j["id"]
        jobs = [{k: v for k, v in self.posting(n, None).items() if k != "desc"} for n in (2, 3)]
        self.write_state([1])
        with mock.patch.object(monitor, "fetch_description", read_page):
            self.assertEqual(self.run_main(jobs), ["3"])
            self.assertEqual(self.run_main(jobs), [])

    def test_city_added_later(self):
        jobs = [{**self.posting(1, 3), "location": "Springfield"}]
        for baselined in ((), ("gh/test",)):  # first read, and a job remembered by an older version
            self.write_state([1] if baselined else [], baselined)
            self.assertEqual(self.run_main(jobs), [])
            with mock.patch.object(monitor, "LOCATION_REGEX", monitor.re.compile("springfield", monitor.re.I)):
                self.assertEqual(self.run_main(jobs), ["1"])
                self.assertEqual(self.run_main(jobs), [])

    def test_edited_greenhouse_job_is_not_new(self):
        reply = mock.Mock(json=lambda: {"jobs": [{"id": 1, "title": "Java Developer", "updated_at": "2026-12-24"}]})
        with mock.patch.object(monitor.session, "get", lambda *a, **k: reply):
            self.assertEqual(monitor.fetch_greenhouse("x", "X")[0]["date"], "")

    def test_date_formats(self):
        for text, age in [("2026-12-23", 2), ("2026-12-23T10:00:00+00:00", 2), ("December 24, 2026", 1),
                          ("Dec 24, 2026", 1), ("24 Dec 2026", 1), ("Posted Today", 0), ("Posted Yesterday", 1),
                          ("Posted 30+ Days Ago", 30), ("2026-12-26", 0), ("", None), ("soon", None)]:
            self.assertEqual(monitor.job_age({"date": text}, date(2026, 12, 25)), age, text)


if __name__ == "__main__":
    unittest.main()
