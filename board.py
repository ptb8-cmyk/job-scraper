"""The Job board: one GitHub issue with a checklist you tick on github.com or the
GitHub app.

Each posting gets two checkboxes:
  [ ] Applied          -> moves to the Applied section, with the date you ticked it
  [ ] Not interested   -> hidden from the board and REPORT.md
Untick either box to undo. Your choices are saved in data/status.json, so they survive
the posting closing and every later run.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import quote

import requests

LABEL = "tracker-board"
MAX_ON_BOARD = 150   # a GitHub issue holds about 65,000 characters
TITLE = "📋 Job board"
CHECK = re.compile(r"^\s*[-*] \[( |x|X)\] [^\n]*?<!-- (applied|hide):([0-9a-f]{8}) -->", re.M)



def job_id(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:8]


def load_status(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def save_status(path: Path, status: dict) -> None:
    path.write_text(json.dumps(status, indent=1, sort_keys=True))


def apply_ticks(status: dict, body: str, today: str, info: dict) -> int:
    """Copy the checkbox states in the board's text into `status`. Returns how many changed.
    `info` maps id -> row, so a marked posting keeps its company/title/link after it closes."""
    changed = 0
    for m in CHECK.finditer(body or ""):
        checked, kind, pid = m.group(1).lower() == "x", m.group(2), m.group(3)
        field = "applied" if kind == "applied" else "hidden"
        st = status.setdefault(pid, {})
        if checked and not st.get(field):
            st[field] = today
            changed += 1
        elif not checked and st.get(field):
            st.pop(field)
            changed += 1
        if pid in info:
            r = info[pid]
            st.update(company=r["company"], title=r["title"], url=r["url"], pay=r.get("pay", ""))
        if not (st.get("applied") or st.get("hidden")):
            status.pop(pid, None)
    return changed


def linkedin_search(company: str) -> str:
    """LinkedIn company search for this name; you open it and click Follow yourself."""
    return "https://www.linkedin.com/search/results/companies/?keywords=" + quote(company or "")


def _md(s: str) -> str:
    return (s or "").replace("[", "(").replace("]", ")").replace("<", "‹").replace(">", "›").replace("\n", " ")


def _item(company, title, url, extra, boxes):
    head = f"- **{_md(company)}** — " + (f"[{_md(title)}]({url})" if url else _md(title))
    if extra:
        head += " · " + extra
    return "\n".join([head] + [f"  - [{'x' if on else ' '}] {label} <!-- {kind}:{pid} -->"
                               for label, kind, pid, on in boxes])


def render(rows: list[dict], status: dict, last_run: str, report_url: str = "REPORT.md",
           category_order: list[str] | None = None) -> str:
    open_ids = {r["id"] for r in rows}
    review = [r for r in rows if not status.get(r["id"], {}).get("applied") and not status.get(r["id"], {}).get("hidden")]
    out = [
        f"Tick **Applied** or **Not interested** under a posting; the board updates itself within a minute or so. "
        f"Untick to undo. Last scrape: {last_run}. Full details: [{report_url.rsplit('/', 1)[-1]}]({report_url}).",
        "",
        f"## To review ({len(review)})",
    ]
    unchecked = "Couldn't check (open it to see pay and experience)"
    group_of = lambda r: unchecked if r.get("experience") == "?" else r["category"]
    review.sort(key=lambda r: group_of(r) == unchecked)   # checked postings first, so the cap cuts unchecked ones
    if len(review) > MAX_ON_BOARD:
        out += ["", f"_Showing {MAX_ON_BOARD} (checked ones first, newest first); the rest are in the report._"]
        review = review[:MAX_ON_BOARD]
    order = list(category_order or []) + ["Other"]
    order += sorted({group_of(r) for r in review} - set(order) - {unchecked}) + [unchecked]
    for cat in order:
        group = [r for r in review if group_of(r) == cat]
        if not group:
            continue
        out += ["", f"### {cat} ({len(group)})", ""]
        for r in group:
            loc = _md(r["location"][:40] + ("…" if len(r["location"]) > 40 else ""))
            extra = " · ".join(x for x in (r.get("pay", ""), r.get("experience", ""), loc) if x)
            out.append(_item(r["company"], r["title"], r["url"], extra,
                             [("Applied", "applied", r["id"], False), ("Not interested", "hide", r["id"], False)]))
    if not review:
        out += ["", "_Nothing new to review._"]

    applied = sorted(((pid, st) for pid, st in status.items() if st.get("applied")),
                     key=lambda x: x[1]["applied"], reverse=True)
    out += ["", f"## Applied ({len(applied)})", ""]
    for pid, st in applied:
        note = f"applied {st['applied']}" + ("" if pid in open_ids else " · posting no longer listed")
        note += f" · [Follow on LinkedIn]({linkedin_search(st.get('company', ''))})"
        out.append(_item(st.get("company", "?"), st.get("title", "?"), st.get("url", ""), note,
                         [("Applied", "applied", pid, True)]))
    if not applied:
        out.append("_None yet._")

    hidden = [(pid, st) for pid, st in status.items() if st.get("hidden") and not st.get("applied")]
    if hidden:
        out += ["", f"<details><summary>Not interested ({len(hidden)}) — untick to bring one back</summary>", ""]
        for pid, st in sorted(hidden, key=lambda x: x[1].get("company", "").lower()):
            out.append(_item(st.get("company", "?"), st.get("title", "?"), st.get("url", ""), "",
                             [("Not interested", "hide", pid, True)]))
        out += ["", "</details>"]
    body = "\n".join(out) + "\n"
    return body[:65000]


class Board:
    """The board issue, through GitHub's API. Does nothing without GITHUB_TOKEN (e.g. on a laptop)."""

    def __init__(self):
        self.token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        self.repo = os.environ.get("GITHUB_REPOSITORY")
        self.enabled = bool(self.token and self.repo)
        self.number = None

    def _req(self, method, path, **kw):
        r = requests.request(method, f"https://api.github.com/repos/{self.repo}{path}", timeout=30,
                             headers={"Authorization": f"Bearer {self.token}",
                                      "Accept": "application/vnd.github+json"}, **kw)
        r.raise_for_status()
        return r.json()

    def read(self) -> str:
        if not self.enabled:
            return ""
        issues = self._req("GET", f"/issues?labels={LABEL}&state=open&per_page=5")
        if not issues:
            return ""
        self.number = issues[0]["number"]
        return issues[0].get("body") or ""

    def write(self, body: str) -> None:
        if not self.enabled:
            return
        if self.number:
            self._req("PATCH", f"/issues/{self.number}", json={"body": body})
        else:
            self.number = self._req("POST", "/issues", json={"title": TITLE, "body": body, "labels": [LABEL]})["number"]
