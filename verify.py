"""Second check: open each matching posting and read its pay, experience and job type.

Rules (settings in config.yaml):
  * dropped if the pay it shows is below min_hourly (yearly pay / 2,080 hours);
  * dropped if it requires more years of experience than max_years_required
    ("preferred" / "a plus" sentences don't count);
  * dropped if it says it is part-time, a contract or temporary;
  * dropped if it only takes graduating classes that exclude your graduation date
    ("Class of 2027", "graduating between Dec 2026 and Aug 2027", "graduated within 6 months");
  * dropped if the posting has been taken down (HTTP 404/410);
  * kept, with a note, when the page couldn't be read (some career sites only work in a
    browser), so you can check it yourself.
"""
from __future__ import annotations

import datetime as dt
import html
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (entry-level-job-tracker; personal use)"}
HOURS_PER_YEAR = 2080


@dataclass
class Verdict:
    keep: bool
    note: str = ""        # why it was dropped, or what couldn't be checked
    pay: str = ""         # e.g. "$85k–110k/yr (~$41–53/hr)"
    experience: str = ""  # e.g. "0-2 yrs" / "None stated"


# ------------------------------------------------------------ reading postings

def _strip_html(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|li|div|h\d|tr)>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"[ \t\r\f\v]+", " ", html.unescape(html.unescape(s)))


def _api_url(url: str) -> tuple[str, str] | None:
    """Map a careers-page URL to the job board's public JSON endpoint, if there is one."""
    u = urlparse(url)
    host, parts = u.netloc.lower(), [p for p in u.path.split("/") if p]
    if "myworkdayjobs.com" in host and "job" in parts:
        tenant = host.split(".")[0]
        i = parts.index("job")
        site = parts[i - 1]
        return f"https://{u.netloc}/wday/cxs/{tenant}/{site}/{'/'.join(parts[i:])}", "workday"
    if "greenhouse.io" in host and "jobs" in parts:
        i = parts.index("jobs")
        board = parts[i - 1] if i > 0 else parse_qs(u.query).get("for", [""])[0]
        if board and i + 1 < len(parts):
            return f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{parts[i + 1]}", "greenhouse"
    if host == "jobs.lever.co" and len(parts) >= 2:
        return f"https://api.lever.co/v0/postings/{parts[0]}/{parts[1]}", "lever"
    if host == "jobs.smartrecruiters.com" and len(parts) >= 2:
        jid = parts[1].split("-")[0]
        return f"https://api.smartrecruiters.com/v1/companies/{parts[0]}/postings/{jid}", "smartrecruiters"
    if host == "jobs.ashbyhq.com" and len(parts) >= 2:
        return f"https://api.ashbyhq.com/posting-api/job-board/{parts[0]}?includeCompensation=true#{parts[1]}", "ashby"
    if "icims.com" in host and "in_iframe" not in u.query:
        return url + ("&" if u.query else "?") + "in_iframe=1", "html"
    return None


def posting_text(url: str, timeout: int = 25) -> str:
    """Best-effort plain text of a job posting ('' if it can't be read)."""
    if not url or "jobright.ai" in url:  # Jobright's own pages aren't read; their terms don't allow it
        return ""
    target, kind = _api_url(url) or (url, "html")
    target, _, frag = target.partition("#")
    r = requests.get(target, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    if kind == "workday":
        info = r.json().get("jobPostingInfo", {})
        return _strip_html(info.get("title", "") + "\n" + info.get("jobDescription", "") + "\n"
                           + info.get("timeType", "") + "\n" + str(info.get("payRange") or ""))
    if kind == "greenhouse":
        d = r.json()
        return _strip_html(d.get("title", "") + "\n" + d.get("content", ""))
    if kind == "lever":
        d = r.json()
        lists = " ".join(l.get("text", "") + " " + l.get("content", "") for l in d.get("lists", []))
        pay = d.get("salaryRange") or {}
        pay_text = ""
        if pay.get("min") and pay.get("currency") == "USD":
            per = {"per-hour-wage": "per hour", "per-year-salary": "per year"}.get(pay.get("interval"), "")
            pay_text = f"Salary range: ${pay['min']} - ${pay.get('max', pay['min'])} {per}"
        return _strip_html(d.get("text", "") + "\n" + d.get("description", "") + "\n" + lists + "\n"
                           + d.get("additional", "") + "\n" + pay_text + "\n" + str(d.get("categories", {}).get("commitment", "")))
    if kind == "ashby":
        for jb in r.json().get("jobs", []):
            if jb.get("id") == frag or frag in (jb.get("jobUrl") or ""):
                comp = (jb.get("compensation") or {}).get("compensationTierSummary") or ""
                return _strip_html(jb.get("title", "") + "\n" + (jb.get("descriptionHtml") or jb.get("descriptionPlain") or "")
                                   + "\nCompensation: " + comp + "\nEmployment type: " + (jb.get("employmentType") or ""))
        return ""
    if kind == "smartrecruiters":
        d = r.json()
        secs = d.get("jobAd", {}).get("sections", {})
        etype = (d.get("typeOfEmployment") or {}).get("label", "")
        return _strip_html(" ".join(s.get("text", "") for s in secs.values() if isinstance(s, dict)) + "\nEmployment type: " + etype)
    return _strip_html(r.text)


# ------------------------------------------------------------ pay

AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
MONEY = re.compile(
    rf"(?<![\w.])(?:USD\s?|US\s?)?\$\s?(?P<a>{AMOUNT})\s?(?P<ak>[kK]\b)?(?:\s*(?:/|per|an|a)\s*(?:hr|hour|yr|year)\b)?"
    rf"(?:\s*(?:USD)?\s*(?:-|–|—|to|and)\s*(?:USD\s?|US\s?)?\$?\s?(?P<b>{AMOUNT})\s?(?P<bk>[kK]\b)?)?")
NOT_PAY = re.compile(r"401\s?\(?k|bonus|sign[\s-]?on|relocation|stipend|tuition|reimburs|million|billion|\bbn\b|"
                     r"revenue|funding|raised|valuation|assets under|\baum\b|budget|referral|"
                     r"per (month|week)\b(?=.*(allowance|credit))|allowance|credit|fee\b|deposit|gift card", re.I)
HOURLY_WORDS = re.compile(r"\b(an?|per|/)\s*(hour|hr)\b|hourly|/\s*h\b|\bph\b", re.I)
YEARLY_WORDS = re.compile(r"\b(an?|per|/)\s*(year|yr|annum)\b|annual|yearly|salary|/\s*y\b", re.I)
MONTHLY_WORDS = re.compile(r"\b(an?|per|/)\s*(month|mo)\b|monthly", re.I)


def _num(s: str, k: bool) -> float:
    v = float(s.replace(",", ""))
    return v * 1000 if k else v


def pay_ranges(text: str) -> list[tuple[float, float]]:
    """Every pay range in the text, as hourly (low, high). Only US dollar amounts."""
    out = []
    for sent in re.split(r"(?<=[.!?])\s+|\n+|•", text or ""):
        if "$" not in sent:
            continue
        for m in MONEY.finditer(sent):
            around = sent[max(0, m.start() - 50): m.start()] + " " + sent[m.end(): m.end() + 25]
            if NOT_PAY.search(around):
                continue
            a = _num(m.group("a"), bool(m.group("ak") or (m.group("bk") and not m.group("ak") and m.group("b"))))
            b = _num(m.group("b"), bool(m.group("bk"))) if m.group("b") else a
            if m.group("ak") and m.group("b") and not m.group("bk"):
                b = _num(m.group("b"), True)   # "$80k-100" means $80k-$100k
            lo, hi = min(a, b), max(a, b)
            after = m.group(0)[len(m.group("a")):] + sent[m.end(): m.end() + 40]
            unit_text = after + " " + sent[max(0, m.start() - 40): m.start()]
            if HOURLY_WORDS.search(after) or (not YEARLY_WORDS.search(unit_text) and HOURLY_WORDS.search(unit_text)):
                per = 1
            elif MONTHLY_WORDS.search(after):
                per = 12 / HOURS_PER_YEAR
            elif YEARLY_WORDS.search(unit_text) or lo >= 15000:
                per = 1 / HOURS_PER_YEAR
            elif 10 <= hi <= 300:
                per = 1   # a bare "$25-$32" in a pay sentence is hourly
            else:
                continue
            lo_h, hi_h = lo * per, hi * per
            if 5 <= lo_h <= 1000 and hi_h <= 1500:
                out.append((round(lo_h, 2), round(hi_h, 2)))
    return out


def fmt_pay(lo: float, hi: float) -> str:
    """'$85k–110k/yr (~$41–53/hr)' for salaries, '$32–38/hr' for hourly pay."""
    if hi >= 60 or lo * HOURS_PER_YEAR >= 60000 and hi > 40:
        y = lambda h: f"{h * HOURS_PER_YEAR / 1000:.0f}k"
        yr = f"${y(lo)}" + (f"–{y(hi)}" if hi != lo else "")
        return f"{yr}/yr (~${lo:.0f}" + (f"–{hi:.0f}" if round(hi) != round(lo) else "") + "/hr)"
    return f"${lo:.0f}" + (f"–{hi:.0f}" if round(hi) != round(lo) else "") + "/hr"


def judge_pay(ranges: list[tuple[float, float]], min_hourly: float, by: str = "top") -> tuple[bool, str]:
    """(keep, pay label). With several ranges (e.g. by city), the highest is used."""
    if not ranges:
        return True, ""
    lo = max(r[0] for r in ranges)
    hi = max(r[1] for r in ranges)
    label = fmt_pay(lo, hi)
    value = lo if by == "bottom" else hi
    return value >= min_hourly, label


# ------------------------------------------------------------ experience

WORDNUM = {"zero": 0, "no": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
           "eight": 8, "nine": 9, "ten": 10}
N = r"(\d{1,2}|zero|one|two|three|four|five|six|seven|eight|nine|ten)"
YEARS = re.compile(
    rf"(?:(?:minimum|min\.?|at least|over|more than)\s+(?:of\s+)?)?(?P<a>{N})\s*(?:\(\d+\)\s*)?\+?\s*"
    rf"(?:(?:-|–|—|to|or)\s*(?P<b>{N})\s*\+?\s*)?(?:plus\s+)?years?['’]?\s*(?:of\s+)?(?P<rest>[^.;\n]{{0,80}})", re.I)
EXPERIENCE_WORD = re.compile(r"experience|work(ing)? (in|with|as)|professional|industry|relevant|hands[\s-]on|background", re.I)
SOFT = re.compile(r"prefer|a plus|is a plus|bonus|nice[\s-]to[\s-]have|ideal(ly)?|desired|desirable|advantage|helpful|"
                  r"not required|isn'?t required|optional|beneficial|good to have", re.I)
NOT_EXPERIENCE = re.compile(r"years? (old|of age)|age of|within (the )?(last|past)|graduat|\bago\b|in business|founded|"
                            r"history|anniversary|warranty|years? (in a row|running)|serving|for over|for more than \d+ years,? (we|our|the)|"
                            r"commit(ment)? to (stay|remain)|tenure|contract (term|length)|program lasts|rotation", re.I)
REQUIRED = re.compile(r"\b(must|require[sd]?|requirement|need(ed|s)?|minimum|at least|qualifications?)\b", re.I)
SCHOOL = re.compile(r"college|school|universit|degree|stud(y|ies)|coursework|education|eligib|age\b|old\b|citizen|resid", re.I)
NO_EXPERIENCE = re.compile(r"no (prior |previous |professional |work )?experience (is )?(required|needed|necessary)|"
                           r"entry[\s-]level|new grad(uate)?s? (are )?welcome|recent graduates?", re.I)


def _n(s: str) -> int:
    return int(s) if s.isdigit() else WORDNUM[s.lower()]


def experience_required(text: str) -> tuple[int | None, str]:
    """(fewest years the posting requires, the sentence), or (None, '') if none is required."""
    best = None
    for sent in re.split(r"(?<=[.!?])\s+|\n+|•|·", text or ""):
        if not re.search(r"\byears?\b", sent, re.I) or SOFT.search(sent) or NOT_EXPERIENCE.search(sent):
            continue
        for m in YEARS.finditer(sent):
            rest = m.group("rest") or ""
            if not EXPERIENCE_WORD.search(rest) and not EXPERIENCE_WORD.search(sent[max(0, m.start() - 40): m.start()]):
                # "Must have 2 years of SQL": a required skill, unless it's schooling
                if not (REQUIRED.search(sent) and re.match(r"\s*(of\s+)?[A-Za-z]", rest) and not SCHOOL.search(rest)):
                    continue
            a = _n(m.group("a"))
            if m.group("b"):
                a = min(a, _n(m.group("b")))
            if a > 15:
                continue
            if best is None or a < best[0]:
                best = (a, sent.strip()[:140])
    return best if best else (None, "")


# ------------------------------------------------------------ graduation date

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
GRAD_SENT = re.compile(r"graduat|class of|conferr|degree (completion|date)|complet(e|ed|ing|ion of) (your|a|their) (bachelor|degree)", re.I)
MONTH_YEAR = re.compile(r"\b(?:(?P<mon>jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sep(t(ember)?)?|oct(ober)?|nov(ember)?|dec(ember)?)\.?\s*,?\s*|(?P<nm>\d{1,2})/)?(?P<y>20[2-3]\d)\b", re.I)
FUTURE = re.compile(r"graduating|expect(ed|ing)|anticipat|will (graduate|be graduating|complete|receive|earn)|upcoming|class of|candidates? for|pursuing|currently enrolled|final year|senior year", re.I)
PAST_OK = re.compile(r"(have|has|already|recent(ly)?|who) (graduated|completed|earned)|recent (college |university )?graduates?|graduated (in|from)? ?(or|and)|or (have |has )?(recently )?graduated", re.I)
WITHIN = re.compile(rf"graduat\w*\s+(?:with)?in\s+(?:the\s+)?(?:last|past|previous)?\s*(?P<n>\d{{1,2}}|one|two|three|four|five|six|twelve|eighteen)\s*(?:\(\d+\)\s*)?(?P<u>months?|years?)", re.I)
WORDNUM.update({"twelve": 12, "eighteen": 18})


def _grad(value) -> tuple[int, int] | None:
    m = re.match(r"(\d{4})-(\d{1,2})", str(value or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def grad_problem(text: str, graduated, today: dt.date | None = None) -> str | None:
    """Why the posting excludes someone who graduated on `graduated` ('YYYY-MM'), or None."""
    g = _grad(graduated)
    if not g:
        return None
    today = today or dt.date.today()
    gy, gm = g
    for sent in re.split(r"(?<=[.!?])\s+|\n+|•|·", text or ""):
        if not GRAD_SENT.search(sent) or len(sent) > 400:
            continue
        w = WITHIN.search(sent)
        if w:
            n = _n(w.group("n")) * (12 if w.group("u").lower().startswith("year") else 1)
            since = (today.year - gy) * 12 + today.month - gm
            if since > n:
                return f"Only for graduates of the last {w.group('n')} {w.group('u')}: “{sent.strip()[:100]}”"
            continue
        dates = []
        for m in MONTH_YEAR.finditer(sent):
            y = int(m.group("y"))
            mon = MONTHS.index(m.group("mon")[:3].lower()) + 1 if m.group("mon") else int(m.group("nm")) if m.group("nm") else None
            if mon is not None and not 1 <= mon <= 12:
                continue
            dates.append((y, mon))
        if not dates or PAST_OK.search(sent):
            continue
        # a window: "between Dec 2026 and Aug 2027", "from May 2026 to June 2027"
        if len(dates) >= 2 and re.search(r"between|from|\bto\b|through|-|–", sent, re.I):
            (y1, m1), (y2, m2) = dates[0], dates[1]
            lo, hi = (y1, m1 or 1), (y2, m2 or 12)
            if lo > hi:
                lo, hi = hi, lo
            if not lo <= (gy, gm) <= hi:
                return f"Graduation window excludes {gy}-{gm:02d}: “{sent.strip()[:100]}”"
            continue
        # "Class of 2027", "graduating in December 2026 or 2027": future classes only.
        # A deadline ("by June 2027", "before the start date") is met by someone who has graduated.
        if FUTURE.search(sent) and not re.search(r"\bby\b|before|no later than|prior to|on or before", sent, re.I):
            def later(d):
                y, mon = d
                return y > gy or (y == gy and mon is not None and mon > gm + 1)
            if all(later(d) for d in dates):
                return f"For students graduating later: “{sent.strip()[:100]}”"
    return None


# ------------------------------------------------------------ the verdict

def judge(text: str, min_hourly: float, max_years: int, by: str = "top", require_pay: bool = False,
          not_full_time: re.Pattern | None = None, source_pay: list | None = None, graduated=None) -> Verdict:
    if len(text or "") < 400:
        keep, pay = judge_pay(source_pay or [], min_hourly, by)
        if not keep:
            return Verdict(False, f"Pays {pay}, under ${min_hourly:g}/hr", pay=pay)
        if require_pay and not pay:
            return Verdict(False, "Pay not listed", experience="?")
        return Verdict(True, "Couldn't read posting (check pay and experience yourself)", pay=pay or "?", experience="?")
    if not_full_time and (m := not_full_time.search(text)):
        return Verdict(False, f"Not full time: “{m.group(0)[:80]}”")
    if graduated and (why := grad_problem(text, graduated)):
        return Verdict(False, why)
    keep, pay = judge_pay(pay_ranges(text) or (source_pay or []), min_hourly, by)
    if not keep:
        return Verdict(False, f"Pays {pay}, under ${min_hourly:g}/hr", pay=pay)
    if require_pay and not pay:
        return Verdict(False, "Pay not listed")
    years, sent = experience_required(text)
    if years is not None and years > max_years:
        return Verdict(False, f"Requires {years}+ yrs experience: “{sent[:100]}”", pay=pay, experience=f"{years}+ yrs")
    if years is not None:
        exp = f"{years}+ yrs OK" if years else "0 yrs OK"
    else:
        exp = "Entry level" if NO_EXPERIENCE.search(text) else "None stated"
    return Verdict(True, "", pay=pay or "Not listed", experience=exp)


# ------------------------------------------------------------ reading many postings

WORKDAY_PAUSE = 5   # seconds between Workday requests; Workday answers HTTP 429 when asked too fast
_lock = threading.Lock()
_workday_lock = threading.Lock()
_counts = {"reads": 0, "workday": 0}


class Queued(Exception):
    """This run's reading budget is used up; the posting is read on a later run."""


def read_posting(url: str, max_reads: int, max_workday: int) -> str:
    """posting_text with a per-run budget; Workday one at a time, paced, one retry on HTTP 429."""
    with _lock:
        if _counts["reads"] >= max_reads:
            raise Queued()
        _counts["reads"] += 1
    if "myworkdayjobs.com" not in url:
        return posting_text(url)
    with _workday_lock:
        if _counts["workday"] >= max_workday:
            raise Queued()
        _counts["workday"] += 1
        for attempt in range(2):
            time.sleep(WORKDAY_PAUSE)
            try:
                return posting_text(url)
            except requests.HTTPError as e:
                if e.response.status_code != 429 or attempt:
                    raise
                wait = e.response.headers.get("Retry-After", "")
                time.sleep(min(int(wait), 30) if wait.isdigit() else 10)
    return ""


def check_postings(jobs, cache: dict, settings: dict, workers: int = 6):
    """Judge every job from its posting text. `cache` maps url -> {"checked", "text"}; a posting
    is fetched at most once per recheck_days, and a failed fetch falls back to the last text."""
    from concurrent.futures import ThreadPoolExecutor

    today = dt.date.today()
    s = settings
    rx = re.compile(s["not_full_time_pattern"], re.I) if s.get("not_full_time_pattern") else None
    args = dict(min_hourly=s.get("min_hourly", 30), max_years=s.get("max_years_required", 0),
                by=s.get("judge_pay_by", "top"), require_pay=s.get("require_pay", False), not_full_time=rx,
                graduated=s.get("graduated"))
    _counts.update(reads=0, workday=0)

    def one(job):
        src_pay = pay_ranges(job.salary) if getattr(job, "salary", "") else []
        c = cache.get(job.url) or {}
        text = c.get("text", "")
        if text and (today - dt.date.fromisoformat(c["checked"])).days < s.get("recheck_days", 7):
            return job, judge(text, source_pay=src_pay, **args), None
        if "jobright.ai" in (job.url or ""):
            v = judge("", source_pay=src_pay, **args)
            v.note = "Jobright link: open it to check pay and experience" if v.keep else v.note
            return job, v, None
        try:
            new = read_posting(job.url, s.get("max_reads", 400), s.get("max_workday_reads", 40))
            if len(new) >= 400:
                return job, judge(new, source_pay=src_pay, **args), new
            fail = "Couldn't read posting"
        except Queued:
            fail = "Not read yet (queued for the next run)"
        except requests.HTTPError as e:
            if e.response.status_code in (404, 410):
                return job, Verdict(False, f"Posting removed (HTTP {e.response.status_code})"), None
            fail = f"Couldn't read posting (HTTP {e.response.status_code})"
        except Exception as e:
            fail = f"Couldn't read posting ({type(e).__name__})"
        if text:
            v = judge(text, source_pay=src_pay, **args)
            v.note = (v.note + " " if v.note else "") + f"(from {c['checked']} read)"
            return job, v, None
        v = judge("", source_pay=src_pay, **args)
        if v.keep:
            v.note = fail
        return job, v, None

    with ThreadPoolExecutor(workers) as ex:
        results = list(ex.map(one, jobs))
    for job, v, new_text in results:
        if new_text and job.url:
            cache[job.url] = {"checked": today.isoformat(), "text": new_text[:30000]}
    return [(job, v) for job, v, _ in results]
