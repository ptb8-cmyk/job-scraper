"""Offline tests for the filters and posting checks. Run:  python -m pytest -q"""
import datetime as dt
import re
from pathlib import Path

import yaml

import scraper as s
import verify as v
from board import apply_ticks, render

CFG = yaml.safe_load(open(Path(__file__).parent / "config.yaml"))
FLT = s.Filter(CFG)
TODAY = dt.date(2026, 12, 19)
NFT = re.compile(CFG["not_full_time_pattern"], re.I)
PAD = " Lorem ipsum about the team and the company. " * 12   # postings shorter than 400 chars count as unread


def job(title, location="New York, NY", posted="2026-12-15", **kw):
    return s.Job(company=kw.pop("company", "Acme"), title=title, location=location, url=kw.pop("url", "https://x.com/1"),
                 source="SimplifyJobs", posted=posted, **kw)


def keep(title, **kw):
    return FLT.classify(job(title, **kw), today=TODAY)


# ---------------------------------------------------------------- titles

def test_analyst_titles_kept():
    assert keep("Data Analyst I") == "Data analyst"
    assert keep("Business Intelligence Analyst") == "Data analyst"
    assert keep("Business Analyst - New Grad") == "Business analyst"
    assert keep("Supply Chain Analyst") == "Engineering & ops analyst"
    assert keep("Manufacturing Engineering Analyst") == "Engineering & ops analyst"
    assert keep("Junior Financial Analyst") == "Finance analyst"
    assert keep("Associate Analyst") == "Other analyst"
    assert keep("Internal Audit Analyst") is not None        # "internal" is not "intern"
    assert keep("Analytics Associate") == "Data analyst"
    assert keep("AI Engineer, Analyst - Data Analytics") == "Data analyst"   # "Analyst" is the level here


def test_dropped_titles():
    for t in ["Software Engineer", "Mechanical Engineer", "Line Cook", "Senior Data Analyst", "Sr. Business Analyst",
              "Lead Analyst", "Data Analyst II", "Analytics Manager", "Data Analyst Intern", "Part-Time Data Analyst",
              "Business Analyst (Contract)", "Cyber Security Analyst", "SOC Analyst", "Clinical Data Analyst",
              "Behavior Analyst", "Research Analyst - PhD", "Student Data Analyst", "Summer Analyst",
              "Engineer I, Structural Analysis", "Web Analytics Engineer I", "Scientist 1 - Asbestos Analyst",
              "Bioanalytical Development Scientist"]:
        assert keep(t) is None, t


def test_age_location_and_degree():
    assert keep("Data Analyst", posted="2026-10-01") is None          # older than 30 days
    assert keep("Data Analyst", posted="") is not None                # unknown date: kept
    assert keep("Data Analyst", location="Remote") is not None
    assert keep("Data Analyst", location="Remote in USA") is not None
    assert keep("Data Analyst", location="Austin, TX") is not None
    assert keep("Data Analyst", location="") is not None
    assert keep("Data Analyst", location="Toronto, ON; New York, NY") is not None   # one US location is enough
    assert keep("Data Analyst", location="Berlin, Germany") is None
    assert keep("Data Analyst", location="Remote - Canada") is None
    assert keep("Data Analyst", location="London, UK") is None
    assert keep("Data Analyst", degrees="PhD") is None
    assert keep("Data Analyst", degrees="Bachelor's, PhD") is not None


def test_only_categories():
    f = s.Filter({**CFG, "only_categories": ["Data analyst"]})
    assert f.classify(job("Data Analyst"), today=TODAY) == "Data analyst"
    assert f.classify(job("Supply Chain Analyst"), today=TODAY) is None


def test_anywhere_when_no_location_patterns():
    f = s.Filter({**CFG, "location_patterns": []})
    assert f.classify(job("Data Analyst", location="Berlin, Germany"), today=TODAY)


def test_posted_dates():
    assert s.posted_date("3d", TODAY) == "2026-12-16"
    assert s.posted_date("0d", TODAY) == "2026-12-19"
    assert s.posted_date("2w", TODAY) == "2026-12-05"
    assert s.posted_date("Dec 18", TODAY) == "2026-12-18"
    assert s.posted_date("Dec 25", TODAY) == "2025-12-25"   # no year and in the future: last year
    assert s.posted_date("whatever", TODAY) == ""


def test_markdown_sources():
    md = """| Company | Position | Location | Salary | Posting | Age |
|---|---|---|---|---|---|
| <a href="https://acme.com"><strong>Acme</strong></a> | Data Analyst | Austin, TX | $75k/yr | <a href="https://job-boards.greenhouse.io/acme/jobs/1"><img src="x" alt="Apply"/></a> | 2d |
"""
    import requests
    class R:
        text = md
        def raise_for_status(self): pass
    orig = requests.get
    requests.get = lambda *a, **k: R()
    try:
        jobs = s.from_markdown("u", "SpeedyApply")
    finally:
        requests.get = orig
    assert len(jobs) == 1
    j = jobs[0]
    assert (j.company, j.title, j.salary, j.url) == ("Acme", "Data Analyst", "$75k/yr", "https://job-boards.greenhouse.io/acme/jobs/1")


# ---------------------------------------------------------------- pay

def test_pay_parsing():
    assert v.pay_ranges("The base salary range is $85,000 - $110,000 per year.") == [(40.87, 52.88)]
    assert v.pay_ranges("Pay: $32.50 - $38.00 per hour") == [(32.5, 38.0)]
    assert v.pay_ranges("Compensation: $80k-$95k") == [(38.46, 45.67)]
    assert v.pay_ranges("$75k/yr") == [(36.06, 36.06)]
    assert v.pay_ranges("Hourly rate $25 to $28") == [(25.0, 28.0)]
    assert v.pay_ranges("We offer a $5,000 sign-on bonus and 401(k) match.") == []
    assert v.pay_ranges("We raised $120 million in funding.") == []
    assert v.pay_ranges("Salary: €60,000") == []          # only US dollars
    assert v.pay_ranges("$28.00/hr - $33.00/hr") == [(28.0, 33.0)]
    assert v.pay_ranges("Pay Range: $62,400.00 - $93,600.00 annually") == [(30.0, 45.0)]
    assert v.pay_ranges("USD $95,000.00 - USD $115,000.00") == [(45.67, 55.29)]
    assert v.pay_ranges("$90,000 - $120,000 + equity") == [(43.27, 57.69)]
    assert v.pay_ranges("$3,500 per month") == [(20.19, 20.19)]


def test_pay_rule():
    assert v.judge_pay([(40.87, 52.88)], 30) == (True, "$85k–110k/yr (~$41–53/hr)")
    assert v.judge_pay([(25.0, 28.0)], 30)[0] is False
    assert v.judge_pay([(25.0, 35.0)], 30, "top")[0] is True
    assert v.judge_pay([(25.0, 35.0)], 30, "bottom")[0] is False
    assert v.judge_pay([], 30) == (True, "")


# ---------------------------------------------------------------- experience

def test_experience():
    assert v.experience_required("Requirements: 3+ years of experience in data analysis.")[0] == 3
    assert v.experience_required("Minimum of two years of professional experience")[0] == 2
    assert v.experience_required("0-2 years of experience with SQL")[0] == 0
    assert v.experience_required("1-3 years of relevant experience")[0] == 1
    assert v.experience_required("2+ years of experience with Python is a plus.")[0] is None   # only preferred
    assert v.experience_required("Preferred: 5 years of industry experience")[0] is None
    assert v.experience_required("Must be at least 18 years of age.")[0] is None
    assert v.experience_required("Bachelor's degree, graduated within the last 2 years")[0] is None
    assert v.experience_required("For over 50 years, our company has served clients.")[0] is None
    assert v.experience_required("Must have 2 years of SQL")[0] == 2
    assert v.experience_required("Requires 4 years of college coursework")[0] is None
    assert v.experience_required("At least one (1) year of experience")[0] == 1


def test_judge():
    ok = "Data Analyst. Bachelor's degree. No prior experience required. Pay: $34 - $40 per hour." + PAD
    r = v.judge(ok, 30, 0, not_full_time=NFT)
    assert r.keep and r.pay == "$34–40/hr" and r.experience == "Entry level"
    low = "Analyst. Salary $45,000 - $52,000 per year." + PAD
    assert not v.judge(low, 30, 0).keep
    exp = "Analyst. Requirements: 2+ years of experience in analytics. Salary $90,000 per year." + PAD
    r = v.judge(exp, 30, 0)
    assert not r.keep and "2+ yrs" in r.note
    assert v.judge(exp, 30, 2).keep          # allowed when max_years_required is 2
    pt = "Analyst. Employment type: Part-time. Pay $40/hr." + PAD
    assert not v.judge(pt, 30, 0, not_full_time=NFT).keep
    no_pay = "Analyst with no requirements listed." + PAD
    assert v.judge(no_pay, 30, 0).pay == "Not listed"
    assert not v.judge(no_pay, 30, 0, require_pay=True).keep
    # unreadable page: the source's salary still counts
    assert not v.judge("", 30, 0, source_pay=[(20.0, 22.0)]).keep
    assert v.judge("", 30, 0).keep


def test_check_postings(monkeypatch):
    jobs = [s.Job("A", "Data Analyst", "NY", "https://jobs.lever.co/a/1", "SimplifyJobs"),
            s.Job("B", "Data Analyst", "NY", "https://jobs.lever.co/b/2", "SimplifyJobs"),
            s.Job("C", "Data Analyst", "NY", "https://jobright.ai/jobs/info/3", "Jobright"),
            s.Job("D", "Data Analyst", "NY", "https://jobs.lever.co/d/4", "SimplifyJobs")]
    import requests

    def fake(url, max_reads, max_wd):
        if "/a/" in url:
            return "Pay $40/hr. 0-1 years of experience." + PAD
        if "/b/" in url:
            return "Requires 3+ years of experience. Pay $50/hr." + PAD
        r = requests.Response(); r.status_code = 404
        raise requests.HTTPError(response=r)

    monkeypatch.setattr(v, "read_posting", fake)
    cache = {}
    res = {j.company: r for j, r in v.check_postings(jobs, cache, {**CFG, **CFG["verify"]})}
    assert res["A"].keep and res["A"].experience == "0 yrs OK"
    assert not res["B"].keep
    assert res["C"].keep and "Jobright" in res["C"].note
    assert not res["D"].keep and "removed" in res["D"].note
    assert set(cache) == {"https://jobs.lever.co/a/1", "https://jobs.lever.co/b/2"}


# ---------------------------------------------------------------- graduation date

def test_graduation_date():
    g = lambda t: v.grad_problem(t, "2026-06", TODAY)
    assert g("Candidates must be graduating between December 2026 and August 2027.")
    assert g("Open to the Class of 2027.")
    assert g("Expected graduation date of Spring 2027.")
    assert g("Must have graduated within the past 3 months.")
    assert g("Class of 2026 and 2027 graduates welcome.") is None
    assert g("Must have graduated within the last 12 months.") is None
    assert g("Recent graduates or those graduating in May 2027 are welcome.") is None
    assert g("Graduated between May 2025 and August 2026.") is None
    assert g("Must be graduating by June 2027") is None          # a deadline he already meets
    assert g("Bachelor's degree in engineering or a related field.") is None
    assert v.grad_problem("Open to the Class of 2027.", "", TODAY) is None   # switched off
    text = "Data Analyst. Open to the Class of 2027. Pay $40/hr." + PAD
    assert not v.judge(text, 30, 0, graduated="2026-06").keep
    assert v.judge(text, 30, 0).keep


# ---------------------------------------------------------------- board

def test_board_round_trip():
    rows = [{"id": "aaaa1111", "category": "Data analyst", "company": "Acme", "title": "Data Analyst", "url": "https://x",
             "location": "NY", "pay": "$40/hr", "experience": "None stated"}]
    body = render(rows, {}, "now", category_order=list(CFG["categories"]))
    assert "### Data analyst (1)" in body and "$40/hr" in body
    ticked = body.replace("- [ ] Applied <!-- applied:aaaa1111 -->", "- [x] Applied <!-- applied:aaaa1111 -->")
    status = {}
    assert apply_ticks(status, ticked, "2026-12-19", {r["id"]: r for r in rows}) == 1
    assert status["aaaa1111"]["applied"] == "2026-12-19"
    body2 = render(rows, status, "now")
    assert "## Applied (1)" in body2 and "## To review (0)" in body2


def test_board_cap():
    rows = [{"id": f"{i:08x}", "category": "Data analyst", "company": f"C{i}", "title": "Data Analyst", "url": "", "location": "",
             "pay": "", "experience": ""} for i in range(400)]
    body = render(rows, {}, "now")
    assert len(body) <= 65000 and "Showing 150" in body
    rows[0]["experience"] = "?"
    assert "Couldn't check" in render(rows[:3], {}, "now")
