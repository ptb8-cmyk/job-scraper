# Entry-level analyst job tracker

Finds entry-level, full-time **data analyst and business analyst** jobs in the **US or remote**
that need **no experience** and pay **at least $30/hr** (about $62,400/yr), and keeps a checklist
of them on GitHub. It's set up for someone with a mechanical engineering degree, who graduated
in mid-2026, moving into analyst work. It runs by itself twice a day, at about **10 AM and 10 PM
New York time**.

## What it does

1. **Collects new-grad postings** from public GitHub lists:
   [SimplifyJobs New-Grad-Positions](https://github.com/SimplifyJobs/New-Grad-Positions),
   [SpeedyApply](https://github.com/speedyapply/2027-AI-College-Jobs) (US lists) and
   [Jobright](https://github.com/jobright-ai) (Data Analysis, Business Analyst, Consultant and Engineering new-grad lists).
2. **Keeps analyst titles from the last 30 days** that are in the US or remote. Analyst titles include data, business, business intelligence, operations, supply chain and financial analyst. It drops:
   - senior, lead and level II/III titles;
   - manager titles (except associate or trainee ones);
   - interns, students, part-time and contract roles;
   - engineering jobs;
   - analyst roles that need another background (security, lab, clinical, legal).
3. **Opens every posting** and drops it if:
   - the pay shown is **under $30/hr**;
   - it **requires any years of experience** (lines that only say "preferred" or "a plus" don't count);
   - it **only takes students who graduate later** ("Class of 2027", "graduating between Dec 2026 and Aug 2027") or only very recent grads ("graduated in the last 3 months");
   - it says it's **part-time, contract or temporary**;
   - it has been **taken down**.
4. **Reports the results:**
   - `REPORT.md`: new today, to review, applied, what was dropped and why, and whether each source worked.
   - `data/matches.csv`: the same list as a spreadsheet file.
   - **Job board**: a pinned GitHub issue with Applied and Not interested checkboxes. Postings are grouped as Engineering & ops analyst (where an engineering degree helps most), Data analyst, Business analyst, Finance analyst and Other analyst.
   - GitHub emails you an issue listing each run's new postings, if your notifications are on.

Postings it couldn't open (some career sites only work in a browser, and Jobright links aren't read)
are kept with a "?" and grouped last on the board, so you can check them yourself.

## Set it up (about 10 minutes, all on github.com)

1. **Create a repository.** Make a free GitHub account if you don't have one. Click **+** → **New repository**, name it (for example `job-tracker`), choose **Private**, and click **Create repository**.
2. **Upload the files.** On the new repository page, click **uploading an existing file**. Drag in everything from this folder:
   - Drag the files and the `data` folder.
   - The `.github` folder is hidden on Mac and Windows. On a Mac, press Cmd+Shift+. in Finder to show it. Or upload `scrape.yml` separately: go to **Add file** → **Create new file**, type `.github/workflows/scrape.yml` as the name, and paste the file's contents.
   - Click **Commit changes**.
3. **Let the workflow save results.** Go to **Settings** → **Actions** → **General** → **Workflow permissions**. Choose **Read and write permissions** and click **Save**.
4. **Run it once.** Go to the **Actions** tab. If asked, click the green button to enable workflows. Then choose **Scrape jobs** → **Run workflow** → **Run workflow**. The first run takes about 10–20 minutes.
5. **Open the board.** When the run finishes, open the **Issues** tab and find the pinned **📋 Job board**. From then on it runs on its own twice a day.

Each run opens a limited number of postings, so the sites aren't overloaded: 800 per run, and only 40 from Workday sites, which block fast readers. On the first days, the report shows a count of postings still waiting to be checked. They appear on the board once they've been read.

## Using it

- **Applied**: tick it under a posting on the Job board. It moves to the Applied section with today's date and stays there after the posting closes.
- **Not interested**: tick it to hide the posting.
- **Undo**: untick either box.

The board updates within a minute or so of a tick. Each Applied posting gets a "Follow on LinkedIn" link.

## Changing what it looks for

Edit `config.yaml` on GitHub: open it, click the pencil, then **Commit changes**. The next run uses the new settings.

| Want to… | Change |
|---|---|
| A different pay floor | `min_hourly: 30` |
| Allow 1 year of experience | `max_years_required: 1` |
| Drop ranges that might start under the floor ($25–35/hr) | `judge_pay_by: bottom` |
| Drop postings that don't list pay | `require_pay: true` |
| Your graduation month | `graduated: 2026-06` (empty switches the check off) |
| Only some kinds of analyst roles | `only_categories: [Data analyst, Business analyst]` |
| Anywhere in the world | `location_patterns: []` |
| More kinds of roles | add title patterns under `role_patterns` |
| Older postings too | `max_age_days: 60` |

Change the times in `.github/workflows/scrape.yml` (the `cron` lines are in UTC).

## Run it on a computer (optional)

```
pip install -r requirements.txt
python -m pytest -q             # tests
python scraper.py --dry-run     # print the matches, change nothing
```

## Limits

- Pay is read only when a posting shows it in US dollars. Many postings don't list pay; those are kept and marked "Not listed".
- Experience and graduation dates are read from the text, so an unusual phrasing can slip through. The "Dropped" section of the report lists every posting it dropped and why, so you can spot mistakes.
- The tracker reads public job lists and job boards' public pages. It doesn't sign in anywhere, and it doesn't apply to jobs for you.
