"""Engine checks that need no network. Run: .venv/bin/python -m unittest discover tests"""
import os
import tempfile
import unittest

os.environ["JOBS_HOME"] = tempfile.mkdtemp(prefix="jobs-test-")

from engine import discover  # noqa: E402
from engine.core import db  # noqa: E402
from engine.core.text import apply_via, clean, core_title, iso_date, job_id, title_key  # noqa: E402
from engine.match import rank  # noqa: E402
from engine.profile.profile import evidence_from_cv  # noqa: E402


def job(**kw):
    return {"source": "test", "source_id": kw.get("url", "x"), "title": "AI Product Designer", "company": "Acme Inc.",
            "url": "https://remotive.com/jobs/1", "description": "<p>Design &amp;amp; ship</p>", **kw}


class Text(unittest.TestCase):
    def test_title_key_drops_brackets_and_location_tails(self):
        self.assertEqual(title_key("Senior Product Designer (Remote, EMEA) - Growth"), "senior product designer")
        self.assertEqual(title_key("⚙️ AI Designer | London"), "ai designer")

    def test_core_title_drops_seniority(self):
        self.assertEqual(core_title("Senior Product Designer II"), "product designer")
        self.assertEqual(core_title("Lead AI Creative Technologist (Contract)"), "ai creative technologist")

    def test_same_job_on_two_boards_gets_one_id(self):
        self.assertEqual(job_id("Acme Inc.", "AI Designer (Remote)"), job_id("ACME", "AI Designer"))
        self.assertNotEqual(job_id("Acme", "AI Designer"), job_id("Acme", "Motion Designer"))

    def test_company_page_outranks_aggregator_and_linkedin(self):
        gh = apply_via("https://boards.greenhouse.io/figma/jobs/1")
        self.assertEqual(gh[0], "greenhouse")
        self.assertLess(gh[1], apply_via("https://www.linkedin.com/jobs/view/1")[1])
        self.assertLess(apply_via("https://acme.com/careers/1")[1], apply_via("https://remotive.com/x")[1])

    def test_dates_from_every_api_shape(self):
        for value in (1794535053, "1794535053", 1772012537082, "2026-11-12T17:05:19+00:00", "2026-11-11T09:11:58",
                      "2026-11-12", "Thu, 12 Nov 2026 10:00:00 +0000"):
            self.assertTrue(iso_date(value).startswith("202"), value)
        self.assertIsNone(iso_date("None"))
        self.assertIsNone(iso_date(float("nan")))

    def test_clean_unescapes_twice(self):
        self.assertEqual(clean("&lt;p&gt;Design &amp;amp; ship&lt;/p&gt;"), "Design & ship")


class Gate(unittest.TestCase):
    def test_keeps_his_kind_of_title(self):
        for title in ("AI Product Designer", "Creative Technologist", "Design Engineer", "Motion Designer",
                      "GenAI Creative Lead", "AI Builder", "Founding Designer", "AI Video Producer"):
            self.assertTrue(discover.plausible(title), title)

    def test_drops_obvious_misses(self):
        for title in ("Senior Backend Engineer", "Account Executive", "AI Research Scientist",
                      "Machine Learning Engineer", "Payroll Analyst", "Interior Designer", "Instructional Designer"):
            self.assertFalse(discover.plausible(title), title)


class Store(unittest.TestCase):
    def test_merge_keeps_best_apply_link_and_longest_description(self):
        con = db.connect()
        self.addCleanup(con.close)
        self.assertEqual(discover.upsert(con, job()), "new")
        better = job(url="https://jobs.lever.co/acme/1", description="x" * 500, source="lever")
        self.assertEqual(discover.upsert(con, better), "seen")
        self.assertEqual(discover.upsert(con, job(url="https://www.linkedin.com/jobs/view/9", source="linkedin")), "seen")
        row = con.execute("SELECT * FROM jobs").fetchone()
        self.assertEqual((row["apply_via"], len(row["description"])), ("lever", 500))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM job_sources").fetchone()[0], 3)

    def test_old_and_incomplete_jobs_are_skipped(self):
        con = db.connect()
        self.addCleanup(con.close)
        self.assertEqual(discover.upsert(con, job(title="Old one", posted_at="2025-01-01")), "skipped")
        self.assertEqual(discover.upsert(con, job(company="")), "skipped")


class Location(unittest.TestCase):
    def where(self, location, remote=None, title="Designer", policy="penalise"):
        return rank.where({"title": title, "location": location, "remote": remote}, policy)

    def test_india_and_worldwide_remote_are_full_score(self):
        self.assertEqual(self.where("Bengaluru, Karnataka")[0], 1.0)
        self.assertEqual(self.where("Remote", 1)[0], 1.0)
        self.assertEqual(self.where("Anywhere in the world", 1)[0], 1.0)

    def test_region_locked_remote_and_onsite_abroad_are_penalised(self):
        mult, flag, _ = self.where("United States", 1)
        self.assertLess(mult, 1.0)
        self.assertIn("limited to", flag)
        self.assertEqual(self.where("London, UK", 0)[0], 0.5)
        self.assertTrue(self.where("London, UK", 0, policy="block")[2])


class LocationMatrix(unittest.TestCase):
    """Remote anywhere; hybrid and on-site only in configured NCR office_cities."""
    LOC = {"office_cities": ["Gurugram", "Gurgaon", "Delhi", "New Delhi", "Noida"], "onsite_abroad": "block"}

    def where(self, location, remote=None, title="Product Designer"):
        return rank.where({"title": title, "location": location, "remote": remote}, self.LOC)

    def test_remote_is_fine_anywhere(self):
        for place in ("Bengaluru, Karnataka, India (Remote)", "Remote", "Dubai, UAE (Remote)", "Worldwide"):
            self.assertIsNone(self.where(place, 1)[2], place)
        self.assertEqual(self.where("Bengaluru, India", 1)[0], 1.0)

    def test_office_roles_only_in_ncr(self):
        for place in ("Gurugram, Haryana, India", "Gurgaon (Hybrid)", "New Delhi, Delhi, India", "Noida, Uttar Pradesh"):
            self.assertEqual(self.where(place, 0)[0], 1.0, place)
        self.assertEqual(self.where("Gurugram, Haryana, India")[0], 1.0)

    def test_office_roles_elsewhere_are_skipped(self):
        for place in ("Bengaluru, Karnataka, India", "Bangalore (Hybrid)", "Pune, India", "New York, NY", "Dubai, UAE"):
            self.assertTrue(self.where(place, 0)[2], place)

    def test_hybrid_is_never_treated_as_remote(self):
        self.assertTrue(self.where("Hybrid Remote, Boca Raton, United States", 1)[2])
        self.assertTrue(self.where("Bengaluru", None, title="Designer (Hybrid)")[2])

    def test_country_only_or_blank_is_flagged_not_skipped(self):
        mult, flag, blocker = self.where("India", 0)
        self.assertIsNone(blocker)
        self.assertIn("city not stated", flag)
        self.assertIsNone(self.where("", None)[2])


class Profile(unittest.TestCase):
    def test_cv_bullets_carry_their_employer_and_contact_line_is_dropped(self):
        cv = ("# Name\nBengaluru · me@example.com · +91 9999999999 and more text to pass the length\n\n"
              "## Experience\n### ExampleCorp — Senior Product Designer | 2026\n"
              "- Built Workflow Studio, an internal tool that generates motion design with AI.\n")
        chunks = evidence_from_cv(cv)
        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0].startswith("ExampleCorp: Built Workflow Studio"))



# ---- Teach mode ----
from engine.apply import teach  # noqa: E402
from engine.apply.intents import intent_of  # noqa: E402


def field(label, value, kind="text", **kw):
    return {"kind": kind, "label": label, "value": value, "secret": False, **kw}


class Teach(unittest.TestCase):
    def recorder(self):
        con = db.connect()
        for table in ("teach_steps", "qa_memory", "teach_sessions"):
            con.execute(f"DELETE FROM {table}")
        sid = con.execute("INSERT INTO teach_sessions (started_at) VALUES ('x')").lastrowid
        con.commit()
        self.addCleanup(con.close)          # a failing test must not leave the database locked for the next one
        return con, teach.Recorder(con, sid, log=lambda *_: None)

    def step(self, rec, url, trigger, fields):
        rec.handle({"kind": "step", "url": url, "trigger": trigger, "fields": fields})

    def test_same_question_in_other_words_is_one_memory(self):
        self.assertEqual(teach.fingerprint("Phone number *"), teach.fingerprint("phone number (required)"))
        self.assertEqual(teach.fingerprint("Why do you want to work at Stripe?", ["stripe"]),
                         teach.fingerprint("Why do you want to work at Figma?", ["figma"]))

    def test_intents(self):
        for question, intent in (("Are you legally authorized to work in the UK?", "work_authorization"),
                                 ("Will you require visa sponsorship?", "sponsorship"),
                                 ("Notice period (days)", "notice_period"), ("Expected CTC", "expected_salary"),
                                 ("Resume/CV", "resume"), ("LinkedIn profile", "linkedin"),
                                 ("How many years of experience do you have with Figma?", "years_experience"),
                                 ("Favourite colour", None)):
            self.assertEqual(intent_of(question), intent, question)

    def test_application_step_is_saved_and_answers_remembered(self):
        con, rec = self.recorder()
        url = "https://boards.greenhouse.io/acme/jobs/1"
        self.step(rec, url, "Submit application", [field("First name", "Sam"), field("Email", "sam@example.com"),
                                                   field("Notice period (days)", "30"), field("Empty one", "")])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM teach_steps").fetchone()[0], 1)
        rows = {r["fingerprint"]: r for r in con.execute("SELECT * FROM qa_memory")}
        self.assertEqual(set(rows), {"first name", "email", "notice period days"})
        self.assertEqual((rows["notice period days"]["answer"], rows["notice period days"]["intent"]), ("30", "notice_period"))

    def test_secrets_never_reach_the_database(self):
        con, rec = self.recorder()
        self.step(rec, "https://jobs.lever.co/acme/1/apply", "Submit", [
            field("First name", "Sam"), field("Email", "sam@example.com"),
            field("Create a password", "hunter2", kind="password"), field("One-time code", "481516"),
            {"kind": "text", "label": "Card number", "value": None, "secret": True}])
        dump = " ".join(str(tuple(r)) for t in ("qa_memory", "teach_steps") for r in con.execute(f"SELECT * FROM {t}"))
        self.assertNotIn("hunter2", dump)
        self.assertNotIn("481516", dump)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM qa_memory").fetchone()[0], 2)

    def test_non_application_pages_are_ignored(self):
        con, rec = self.recorder()
        self.step(rec, "https://www.linkedin.com/messaging/thread/1", "Send", [field("Write a message", "hello there")])
        self.step(rec, "https://www.google.com/search", "Next", [field("Search", "flats in bangalore")])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM teach_steps").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM qa_memory").fetchone()[0], 0)

    def test_a_different_answer_later_is_flagged_as_varying(self):
        con, rec = self.recorder()
        self.step(rec, "https://jobs.lever.co/a/1/apply", "Submit", [field("Expected CTC", "30 LPA"), field("Email", "m@example.com")])
        self.step(rec, "https://jobs.lever.co/b/2/apply", "Submit", [field("Expected CTC", "35 LPA"), field("Email", "m@example.com")])
        row = con.execute("SELECT * FROM qa_memory WHERE fingerprint='expected ctc'").fetchone()
        self.assertEqual((row["answer"], row["varies"], row["times"]), ("35 LPA", 1, 2))
        self.assertEqual(con.execute("SELECT varies FROM qa_memory WHERE fingerprint='email'").fetchone()[0], 0)

    def test_typed_value_fills_in_when_the_snapshot_could_not_read_it(self):
        con, rec = self.recorder()
        url = "https://jobs.ashbyhq.com/acme/1/application"
        rec.handle({"kind": "field", "url": url, "field": field("Preferred pronouns", "he/him", kind="combobox")})
        self.step(rec, url, "Next", [field("Preferred pronouns", "", kind="combobox"), field("First name", "Sam")])
        self.assertEqual(con.execute("SELECT answer FROM qa_memory WHERE fingerprint='preferred pronouns'").fetchone()[0], "he/him")

if __name__ == "__main__":
    unittest.main()


def test_years_of_experience_box_asks_for_the_total(monkeypatch):
    from engine.apply import generic_form
    monkeypatch.setattr(generic_form.answer, "resolve", lambda con, p, cv, j, q, *a: (q, "rules"))
    ask = lambda label: generic_form.value_for(
        {"intent": "years_experience", "side": None}, {"label": label}, None, {"answers": {}}, "", {}, None)[0]
    for label in ("Years of Experience", "What is your total years of experience?", "Total years of work experience"):
        assert ask(label) == "total years of experience"
    assert "Figma" in ask("Years of experience in Figma")


def test_salary_guess_ignores_payroll_and_payments(monkeypatch):
    from engine.apply import answer
    monkeypatch.setattr(answer, "ask_model", lambda *a, **k: ("model", "ollama"))
    profile = {"answers": {"expected_ctc_inr": 1300000}}
    guess = lambda q: answer.assume(profile, "", {}, q, "text", None)
    assert guess("Name of you current payroll company") == "model"
    assert guess("What payments product have you shipped?") == "model"
    assert guess("Expected CTC") == 1300000
    assert guess("Expected pay") == 1300000


class LinkedInManualOnly(unittest.TestCase):
    def test_alert_card_parsing(self):
        from engine.discover.linkedin_alerts import parse
        one = parse({"id": "4123", "title": "AI Solutions Consultant",
                     "lines": ["AI Solutions Consultant", "Procol · New Delhi, Delhi, India (Hybrid)", "Actively recruiting", "View job"]})
        self.assertEqual((one["company"], one["location"]), ("Procol", "New Delhi, Delhi, India (Hybrid)"))
        self.assertEqual(one["url"], "https://www.linkedin.com/jobs/view/4123/")
        two = parse({"id": "9", "title": "AI Architect", "lines": ["Promoted", "AI Architect", "Acme", "Remote", "3 days ago"]})
        self.assertEqual((two["company"], two["location"], two["remote"]), ("Acme", "Remote", True))
        self.assertIsNone(parse({"id": "1", "title": "Lonely title", "lines": ["Lonely title"]}))
        three = parse({"id": "7", "title": "Product Designer\n\n\nOpvia · India (Remote)",
                       "lines": ["Product Designer", "Opvia · India (Remote)", "View job"]})
        self.assertEqual((three["title"], three["company"], three["location"]), ("Product Designer", "Opvia", "India (Remote)"))

    def test_autopilot_defaults_to_manual_only(self):
        from engine.apply.autopilot import manual_only
        self.assertTrue(manual_only({}))
        self.assertTrue(manual_only({"limits": {"linkedin_manual_only": True}}))
        self.assertFalse(manual_only({"limits": {"linkedin_manual_only": False}}))
        self.assertNotIn("linkedin", discover.sources())


class AdvisorAndIndeed(unittest.TestCase):
    def test_discover_plausible_keeps_advisor_and_consultant_titles(self):
        for title in ("AI Advisor", "AI Solution Consultant", "GenAI Consultant", "AI Architect", "AI Strategist"):
            self.assertTrue(discover.plausible(title), title)
        for title in ("Senior Backend Engineer", "Account Executive", "AI Research Scientist",
                      "Machine Learning Engineer", "Payroll Analyst", "Interior Designer", "Instructional Designer"):
            self.assertFalse(discover.plausible(title), title)

    def test_indeed_filters_and_wall_detection(self):
        from unittest.mock import patch
        from engine.apply import autopilot, indeed
        profile = {
            "search": {
                "title_must_have": ["ai advisor", "ai solution", "ai consultant", "ai product", "ai strategist"],
                "title_never": ["engineer", "sales", "intern"],
                "exclude_companies": ["ExampleCorp", "PreviousCo"],
                "off_track_words": ["content", "marketing"],
                "needs_ai_jd": ["solution consultant"],
                "ai_route": {"title_ai": ["ai"], "title_creative": ["design"], "ai_roles": ["advisor", "consultant"],
                             "unlocks": ["architect"], "jd_words": ["llm", "rag", "prompt"], "min_jd_hits": 2},
                "location": {"remote_ok": True, "office_cities": ["Gurugram", "Delhi", "Noida"], "onsite_abroad": "block"},
            }
        }
        self.assertEqual(indeed.detect_wall("https://secure.indeed.com/auth?continue=x", ""), "needs_login")
        self.assertEqual(indeed.detect_wall("https://in.indeed.com/jobs?q=ai", "Verify you are human Cloudflare"), "captcha")
        self.assertIsNone(indeed.detect_wall("https://in.indeed.com/jobs?q=ai", "AI Advisor jobs found " + "x" * 1000))

        with patch.object(autopilot.prof, "load", return_value=profile):
            # Excludes company
            self.assertIsNotNone(indeed.suitable(profile, {"title": "AI Advisor", "company": "ExampleCorp", "location": "Remote"}, "LLM RAG", "India Remote"))
            # Blocks non-NCR on-site
            self.assertIsNotNone(indeed.suitable(profile, {"title": "AI Advisor", "company": "Acme", "location": "Mumbai, India"}, "LLM RAG", "Delhi"))
            # Blocks US-only global remote
            self.assertIsNotNone(indeed.suitable(profile, {"title": "AI Advisor", "company": "Acme", "location": "Remote in United States"}, "Must be authorized to work in the United States. LLM RAG", "Global Remote"))
            # Allows Worldwide / India remote
            self.assertIsNone(indeed.suitable(profile, {"title": "AI Advisor", "company": "Acme", "location": "Remote"}, "Evaluate LLM and RAG use cases", "Global Remote"))
            # Allows NCR hybrid/onsite
            self.assertIsNone(indeed.suitable(profile, {"title": "AI Advisor", "company": "Acme", "location": "Gurugram, Haryana"}, "Evaluate LLM and RAG use cases", "Gurugram"))
