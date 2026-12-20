#!/usr/bin/env python3
"""Entry-level full-time analyst job tracker.

Pulls new-grad / entry-level postings from SimplifyJobs, SpeedyApply and Jobright (their
public GitHub lists), keeps full-time entry-level analyst roles (data, business, operations)
in the US or remote that need no experience, pay at least the hourly minimum in config.yaml,
and are open to someone who has already graduated, and writes:

  data/matches.csv   every matching posting still listed, newest first
  data/seen.json     first-seen date of every posting ever matched (run history)
  REPORT.md          readable report: new today, to review, applied, dropped, source health
  new_jobs.md        only today's new matches (the workflow turns it into an issue)

Run:  python scraper.py              (normal run)
      python scraper.py --dry-run    (prints results, writes nothing)
      python scraper.py --board-only (just sync the board ticks)
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import requests
import yaml

from board import Board, apply_ticks, job_id, load_status, render, save_status
from verify import check_postings

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
HEADERS = {"User-Agent": "entry-level-job-tracker (personal use)"}
TODAY = dt.date.today()

SIMPLIFY_CATEGORIES = {"Software": "Software", "Software Engineering": "Software", "AI/ML/Data": "Data & AI",
                       "Data Science, AI & Machine Learning": "Data & AI", "Quant": "Quant & Finance",
                       "Product": "Product & Design", "Hardware": "Hardware & Engineering"}


@dataclass
class Job:
    company: str
    title: str
    location: str
    url: str
    source: str
    posted: str = ""         # ISO date, or "" if unknown
    salary: str = ""         # pay as the source lists it (SpeedyApply)
    degrees: str = ""        # accepted degrees (SimplifyJobs)
    category: str = ""
    pay: str = ""
    experience: str = ""
    note: str = ""
    sources: set = field(default_factory=set)

    @property
    def key(self) -> str:
        norm = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
        return f"{norm(self.company)}|{norm(self.title)}"


# ---------------------------------------------------------------- fetching

def fetch(url: str) -> requests.Response:
    r = requests.get(url, headers=HEADERS, timeout=60)
    r.raise_for_status()
    return r


def clean(cell: str) -> str:
    """Strip HTML tags, markdown links/bold and emoji-ish badges from a table cell."""
    cell = re.sub(r"<br\s*/?>", ", ", cell)
    cell = re.sub(r"<[^>]+>", "", cell)
    cell = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", cell)
    cell = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)
    cell = cell.replace("**", "").replace("↳", "")
    return html.unescape(re.sub(r"\s+", " ", cell)).strip()


def first_link(cell: str) -> str:
    m = re.search(r'href="([^"]+)"', cell) or re.search(r"\]\((https?://[^)\s]+)\)", cell)
    return html.unescape(m.group(1)) if m else ""


def parse_markdown_tables(text: str):
    """Yield (header -> raw cell) dicts for every markdown table row in text."""
    header = None
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if header is None:
            header = [clean(c).lower() for c in cells]
            continue
        if all(re.fullmatch(r":?-+:?", c.replace(" ", "")) for c in cells if c):
            continue
        if len(cells) == len(header):
            yield dict(zip(header, cells))


def posted_date(s: str, today: dt.date = TODAY) -> str:
    """ISO date from '3d' / '2w' / '1mo' (age) or 'Dec 18' (no year: the latest such date not in the future)."""
    s = (s or "").strip().lower()
    m = re.fullmatch(r"(\d+)\s*(d|w|mo|m|h)\w*", s)
    if m:
        n, u = int(m.group(1)), m.group(2)
        days = {"h": 0, "d": n, "w": 7 * n, "mo": 30 * n, "m": 30 * n}[u]
        return (today - dt.timedelta(days=days)).isoformat()
    m = re.fullmatch(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:,?\s+(\d{4}))?", s)
    if m:
        months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
        if m.group(1) in months:
            mon, day = months.index(m.group(1)) + 1, int(m.group(2))
            year = int(m.group(3)) if m.group(3) else today.year
            try:
                d = dt.date(year, mon, day)
            except ValueError:
                return ""
            if not m.group(3) and d > today:
                d = dt.date(year - 1, mon, day)
            return d.isoformat()
    m = re.fullmatch(r"\d{4}-\d{2}-\d{2}", s)
    return s if m else ""


def from_simplify(url: str) -> list[Job]:
    jobs = []
    for x in fetch(url).json():
        if not x.get("active") or not x.get("is_visible", True):
            continue
        posted = x.get("date_posted")
        jobs.append(Job(
            company=x.get("company_name", ""),
            title=x.get("title", ""),
            location="; ".join(x.get("locations") or []),
            url=x.get("url", ""),
            source="SimplifyJobs",
            posted=dt.date.fromtimestamp(posted).isoformat() if posted else "",
            degrees=", ".join(x.get("degrees") or []),
            category=SIMPLIFY_CATEGORIES.get(x.get("category", ""), ""),
        ))
    return jobs


def from_markdown(url: str, source: str) -> list[Job]:
    jobs, last_company = [], ""
    for row in parse_markdown_tables(fetch(url).text):
        title_cell = row.get("position") or row.get("job title") or row.get("role")
        if title_cell is None:
            continue
        company = clean(row.get("company", "")) or last_company
        last_company = company
        link_cell = row.get("posting") or row.get("application") or title_cell
        jobs.append(Job(
            company=company,
            title=clean(title_cell),
            location=clean(row.get("location", "")),
            url=first_link(link_cell) or first_link(title_cell),
            source=source,
            posted=posted_date(clean(row.get("date posted") or row.get("age") or "")),
            salary=clean(row.get("salary", "")),
        ))
    return jobs


# ---------------------------------------------------------------- filtering

def norm_url(url: str) -> str:
    """A posting's link without query string, trailing slash or /apply, so two sources'
    links to the same job compare equal."""
    u = re.sub(r"[?#].*$", "", (url or "").strip().lower()).rstrip("/")
    u = re.sub(r"/(apply|application|applynow)$", "", u)
    return re.sub(r"^https?://(www\.)?", "", u)


class Filter:
    def __init__(self, cfg):
        c = lambda pats: re.compile("|".join(f"(?:{p})" for p in pats), re.I) if pats else None
        self.exclude = c(cfg.get("exclude_patterns", []))
        self.manager_ok = re.compile(cfg["manager_ok"], re.I) if cfg.get("manager_ok") else None
        self.location = c(cfg.get("location_patterns", []))
        self.location_exclude = c(cfg.get("location_exclude_patterns", []))
        self.role = c(cfg.get("role_patterns", []))
        self.role_exclude = c(cfg.get("role_exclude_patterns", []))
        self.categories = [(name, re.compile(p, re.I)) for name, p in (cfg.get("categories") or {}).items()]
        self.only = set(cfg.get("only_categories") or [])
        self.max_age = cfg.get("max_age_days")

    def category(self, job: Job) -> str:
        for name, rx in self.categories:
            if rx.search(job.title):
                return name
        return job.category or "Other"

    def location_ok(self, location: str) -> bool:
        if not self.location or not location.strip():
            return True
        for part in re.split(r";|\s/\s|\bor\b", location):
            if self.location.search(part) and not (self.location_exclude and self.location_exclude.search(part)):
                return True
        return False

    @staticmethod
    def phd_only(degrees: str) -> bool:
        ds = {d.strip().lower() for d in degrees.split(",") if d.strip()}
        return bool(ds) and ds <= {"phd"}

    def classify(self, job: Job, today: dt.date = TODAY) -> str | None:
        """The posting's category, or None if it should be dropped."""
        t = job.title
        if not t or (self.exclude and self.exclude.search(t)):
            return None
        if self.role and not self.role.search(t):
            return None
        if self.role_exclude and self.role_exclude.search(t):
            return None
        if re.search(r"\bmanager\b", t, re.I) and not (self.manager_ok and self.manager_ok.search(t)):
            return None
        if self.phd_only(job.degrees):
            return None
        if not self.location_ok(job.location):
            return None
        if self.max_age and job.posted:
            if (today - dt.date.fromisoformat(job.posted)).days > self.max_age:
                return None
        cat = self.category(job)
        if self.only and cat not in self.only:
            return None
        return cat


# ---------------------------------------------------------------- outputs

FIELDS = ["id", "first_seen", "posted", "category", "company", "title", "location", "pay", "experience",
          "note", "sources", "url", "status"]


def md_escape(s: str) -> str:
    return (s or "").replace("|", "/")


def md_table(rows: list[dict]) -> str:
    if not rows:
        return "_None._\n"
    out = ["| First seen | Category | Company | Role | Location | Pay | Experience | Note | Source |",
           "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        role = f"[{md_escape(r['title'])}]({r['url']})" if r["url"] else md_escape(r["title"])
        loc = md_escape(r["location"][:50] + ("…" if len(r["location"]) > 50 else ""))
        out.append(f"| {r['first_seen']} | {r['category']} | {md_escape(r['company'])} | {role} | {loc} | "
                   f"{md_escape(r['pay'])} | {md_escape(r['experience'])} | {md_escape(r['note'])} | {r['sources']} |")
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print results, write nothing")
    ap.add_argument("--no-verify", action="store_true", help="skip opening the postings")
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--board-only", action="store_true",
                    help="no scraping: read your board ticks and refresh the board and REPORT.md from the last run")
    args = ap.parse_args()
    cfg = yaml.safe_load(open(args.config))

    if args.board_only:
        snap_path = DATA / "last_run.json"
        if not snap_path.exists():
            print("No previous run yet; run a full scrape first.")
            return 0
        publish(json.loads(snap_path.read_text()), None, cfg)
        print("Board updated.")
        return 0

    flt = Filter(cfg)
    src = cfg["sources"]
    tasks = []  # (source name, url, loader)
    if src.get("simplify", {}).get("enabled"):
        tasks += [("SimplifyJobs", u, from_simplify) for u in src["simplify"]["urls"]]
    if src.get("speedyapply", {}).get("enabled"):
        tasks += [("SpeedyApply", u, lambda u: from_markdown(u, "SpeedyApply")) for u in src["speedyapply"]["urls"]]
    if src.get("jobright", {}).get("enabled"):
        tasks += [("Jobright", u, lambda u: from_markdown(u, "Jobright")) for u in src["jobright"]["urls"]]

    health, merged, by_url = [], {}, {}

    def add(j: Job) -> bool:
        cat = flt.classify(j)
        if not cat:
            return False
        j.category = cat
        prev = merged.get(j.key) or by_url.get(norm_url(j.url))
        if prev:
            prev.sources.add(j.source)
            prev.salary = prev.salary or j.salary
            prev.posted = max(prev.posted, j.posted)
            if "jobright.ai" in prev.url and "jobright.ai" not in j.url:
                prev.url = j.url   # prefer the employer's own link
        else:
            j.sources = {j.source}
            merged[j.key] = j
            if norm_url(j.url):
                by_url[norm_url(j.url)] = j
        return True

    for name, url, loader in tasks:
        try:
            jobs = loader(url)
            kept = sum(add(j) for j in jobs)
            status = "OK" if jobs else "WARNING: 0 postings parsed (format may have changed)"
            health.append((name, url, len(jobs), kept, status))
        except Exception as e:  # keep going if one source is down
            health.append((name, url, 0, 0, f"ERROR: {type(e).__name__}: {str(e)[:120]}"))

    # Second check: open each posting (newest first) and read pay, experience and job type.
    vcfg = dict(cfg.get("verify", {}))
    for k in ("min_hourly", "judge_pay_by", "require_pay", "max_years_required", "not_full_time_pattern", "graduated"):
        if k in cfg:
            vcfg[k] = cfg[k]
    dropped = []
    if vcfg.get("enabled", True) and not args.no_verify:
        cache_path = DATA / "postings.json"
        cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
        jobs = sorted(merged.values(), key=lambda j: j.posted or "", reverse=True)
        for job, v in check_postings(jobs, cache, vcfg):
            job.pay, job.experience, job.note = v.pay, v.experience, v.note
            if not v.keep:
                dropped.append(job)
                del merged[job.key]
        # forget cached pages of postings that are no longer listed
        listed = {j.url for j in merged.values()} | {j.url for j in dropped}
        cache = {u: c for u, c in cache.items() if u in listed}
        if not args.dry_run:
            DATA.mkdir(exist_ok=True)
            cache_path.write_text(json.dumps(cache, indent=1, sort_keys=True))

    seen_path = DATA / "seen.json"
    seen = json.loads(seen_path.read_text()) if seen_path.exists() else {}
    first_run = not seen

    rows, new_rows, waiting = [], [], 0
    for key, j in merged.items():
        if j.note.startswith("Not read yet"):
            waiting += 1    # shown once it has been read, and counted as new then
            continue
        is_new = key not in seen
        first = seen.get(key, {}).get("first_seen", TODAY.isoformat())
        seen[key] = {"first_seen": first, "last_seen": TODAY.isoformat(), "company": j.company, "title": j.title, "url": j.url}
        row = {"id": job_id(key), "first_seen": first, "posted": j.posted, "category": j.category,
               "company": j.company, "title": j.title, "location": j.location, "pay": j.pay,
               "experience": j.experience, "note": j.note, "sources": ", ".join(sorted(j.sources)), "url": j.url}
        rows.append(row)
        if is_new:
            new_rows.append(row)

    order = lambda r: (r["first_seen"], r["posted"], r["company"].lower())
    rows.sort(key=order, reverse=True)
    new_rows.sort(key=order, reverse=True)
    dropped_md = "_None._\n" if not dropped else "| Company | Role | Why |\n|---|---|---|\n" + "\n".join(
        f"| {md_escape(j.company)} | [{md_escape(j.title)}]({j.url}) | {md_escape(j.note)} |"
        for j in sorted(dropped, key=lambda j: j.company.lower())[:500]) + "\n"
    health_md = "| Source | URL | Postings read | Matched | Status |\n|---|---|---|---|---|\n" + "\n".join(
        f"| {n} | {u.split('githubusercontent.com/')[-1]} | {t} | {k} | {s} |" for n, u, t, k, s in health)

    if args.dry_run:
        for r in rows:
            print(f"{r['category'][:16]:<16} {r['company'][:22]:<22} {r['title'][:55]:<55} {r['pay'][:24]:<24} {r['experience'][:12]:<12} {r['note'][:50]}")
        print(f"\n{waiting} waiting to be read on a later run.")
        print(f"{len(rows)} matches. Dropped after reading the posting: {len(dropped)}")
        for j in dropped[:60]:
            print(f"   {j.company[:22]:<22} {j.title[:55]:<55} {j.note[:90]}")
        print()
        print(health_md)
        return 0

    DATA.mkdir(exist_ok=True)
    seen_path.write_text(json.dumps(seen, indent=1, sort_keys=True))
    snapshot = {"last_run": f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M UTC}", "rows": rows,
                "dropped_md": dropped_md, "health_md": health_md, "waiting": waiting}
    (DATA / "last_run.json").write_text(json.dumps(snapshot, indent=1))
    publish(snapshot, new_rows, cfg, first_run)
    print(f"{len(rows)} matches, {len(new_rows)} new, {len(dropped)} dropped after reading, {waiting} waiting")
    for h in health:
        print(" ", h[0], h[2], "read,", h[3], "matched,", h[4])
    return 0


def publish(snapshot: dict, new_rows: list[dict] | None, cfg: dict, first_run: bool = False) -> None:
    """Sync your board ticks, then write REPORT.md, matches.csv, the board issue and new_jobs.md.
    new_rows=None means a board-only update (no new-postings issue)."""
    rows = snapshot["rows"]
    status_path = DATA / "status.json"
    status = load_status(status_path)
    board = Board()
    info = {r["id"]: r for r in rows}
    try:
        apply_ticks(status, board.read(), TODAY.isoformat(), info)
    except Exception as e:
        print("Board not read:", e)

    st = lambda r: status.get(r["id"], {})
    for r in rows:
        r["status"] = f"Applied {st(r)['applied']}" if st(r).get("applied") else ""
    review = [r for r in rows if not st(r).get("applied") and not st(r).get("hidden")]
    applied_rows = [r for r in rows if st(r).get("applied")]
    n_hidden = sum(1 for v in status.values() if v.get("hidden") and not v.get("applied"))

    DATA.mkdir(exist_ok=True)
    with open(DATA / "matches.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(r for r in rows if not st(r).get("hidden"))

    repo = os.environ.get("GITHUB_REPOSITORY")
    report_url = f"https://github.com/{repo}/blob/main/REPORT.md" if repo else "REPORT.md"
    cats = list((cfg.get("categories") or {}).keys())
    try:
        # read again just before writing, so ticks made during a long run aren't lost
        apply_ticks(status, board.read(), TODAY.isoformat(), info)
        board.write(render(rows, status, snapshot["last_run"], report_url, cats))
    except Exception as e:
        print("Board not updated:", e)
    save_status(status_path, status)
    board_link = f"[Job board](https://github.com/{repo}/issues/{board.number})" if board.number else "Job board (GitHub issue)"

    new_rows = [r for r in (new_rows or []) if not st(r).get("hidden")] if new_rows is not None else None
    new_heading = ("First run: everything counts as new." if first_run else
                   "Board-only update (no new scrape)." if new_rows is None else f"{len(new_rows)} new since the last run.")
    min_h = cfg.get("min_hourly", 30)
    yrs = cfg.get("max_years_required", 0)
    where = "anywhere" if not cfg.get("location_patterns") else "US or remote, per config.yaml"
    (ROOT / "REPORT.md").write_text(
        f"# Entry-level analyst job tracker\n\n"
        f"Last scrape: {snapshot['last_run']} · {len(review)} to review · {len(applied_rows)} applied · "
        f"{n_hidden} not interested · [CSV](data/matches.csv)"
        + (f" · {snapshot.get('waiting', 0)} more waiting to be checked (they appear after a later run)" if snapshot.get("waiting") else "")
        + "\n\n"
        f"**Mark postings on the {board_link}**: tick Applied or Not interested; this report follows.\n\n"
        f"**What's kept:** full-time, entry-level analyst roles ({where}) posted in the last {cfg.get('max_age_days', 30)} days. "
        f"Every posting is opened and dropped if it pays under ${min_h:g}/hr (${min_h * 2080:,.0f}/yr), "
        f"requires {'any' if not yrs else f'more than {yrs} year(s) of'} experience, says it's part-time, contract or temporary"
        + (f", or only takes graduating classes that exclude a {cfg['graduated']} graduate (e.g. \"Class of 2027\")" if cfg.get("graduated") else "")
        + ". "
        f"Senior, mid-level, manager, internship and PhD titles are left out.\n\n"
        f"**Pay** = what the posting shows (\"Not listed\" = it doesn't say). **Experience** = the fewest years it requires "
        f"(\"None stated\" = no requirement found). \"Couldn't read posting\" or \"?\" means the site didn't answer, so check it yourself.\n\n"
        f"## New today\n\n{new_heading}\n\n{md_table(new_rows or [])}\n"
        f"## To review\n\n{md_table(review)}\n"
        f"## Applied\n\n{md_table(applied_rows)}\n"
        f"## Dropped after reading the posting\n\nListed so you can spot mistakes.\n\n{snapshot['dropped_md']}\n"
        f"## Source health\n\n{snapshot['health_md']}\n"
    )
    if new_rows is not None:
        body = "" if not new_rows or first_run else (
            f"{len(new_rows)} new posting(s) on {TODAY}. Mark them on the {board_link}.\n\n{md_table(new_rows[:150])}")
        (ROOT / "new_jobs.md").write_text(body)


if __name__ == "__main__":
    sys.exit(main())
