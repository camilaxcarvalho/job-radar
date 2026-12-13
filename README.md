# Job radar

A personal job board that refreshes every hour. It pulls posts from employer job boards and public job APIs, keeps product management, UX research, public health and urban planning roles in the NYC area or remote at mid and senior level, tags them, and ranks them by fit.

The page lives on GitHub Pages. A GitHub Action runs every hour, writes `docs/jobs.json`, and the page picks it up. Nothing runs on your computer, and it costs nothing.

## Set it up (about 15 minutes)

1. Create a free GitHub account if you don't have one, then create a new repository (any name, for example `job-radar`). Public is simplest: GitHub Pages on a private repository needs a paid plan. The page is set to `noindex`, so search engines won't list it, but anyone with the link can see the job list. Your Saved, Applied and Hidden marks stay in your own browser only.
2. Upload everything in this folder to the repository, keeping the folder structure (`.github/workflows/update-jobs.yml`, `docs/`, `scripts/`, `config.json`). The `.github` folder is hidden on Mac; press Cmd+Shift+. in Finder to see it, or drag the whole folder into GitHub's upload page.
3. In the repository, open **Settings → Pages**. Under "Build and deployment", choose **Deploy from a branch**, branch `main`, folder `/docs`. Save. GitHub shows the page's address (for example `https://yourname.github.io/job-radar/`).
4. Open **Settings → Actions → General** and confirm "Workflow permissions" is set to **Read and write permissions**.
5. Open the **Actions** tab, choose **Update jobs**, then **Run workflow**. After a minute or two, open the page address. From then on it updates every hour at about :07.

## Turn on more sources (optional, free)

Without keys, the app uses employer boards (Greenhouse, Lever, Ashby) and NYC's open jobs data. Two free keys add a lot of coverage. Add each under **Settings → Secrets and variables → Actions → New repository secret**.

| Secret | Where to get it | Adds |
|---|---|---|
| `USAJOBS_API_KEY`, `USAJOBS_EMAIL` | developer.usajobs.gov (request an API key; use the same email) | Federal roles: HHS, CDC, HUD, DOT, digital service teams |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | developer.adzuna.com | A broad aggregator across many company sites |
| `NYC_APP_TOKEN` | data.cityofnewyork.us (optional) | Higher rate limits for NYC open data |

LinkedIn and Indeed don't offer open APIs and prohibit scraping, so the page links to saved searches on those sites instead. Edit the links in `config.json`.

## Check that sources work

At the bottom of the page, **Sources** lists each board with how many posts it fetched and matched. "HTTP 404" means the board name in `config.json` is wrong. Find the right one by opening the company's careers page and looking at the job links:

- `boards.greenhouse.io/NAME/...` or `job-boards.greenhouse.io/NAME/...` → Greenhouse, board `NAME`
- `jobs.lever.co/NAME/...` → Lever, site `NAME`
- `jobs.ashbyhq.com/NAME/...` → Ashby, org `NAME`

The starter company list is a best guess. Some names will need fixing on the first run, and you should add employers you care about (health systems, health tech, civic tech, foundations, planning firms).

## How matching works

Each post is kept only if:

- its title matches one of the four role families (patterns in `config.json → role_families`),
- it's in the NYC area (including Jersey City, Hoboken, Newark, Westchester, Stamford) or remote in the US,
- its seniority is Mid or Senior / Lead (interns, associates, principals, staff and directors are left out),
- it was posted in the last 30 days.

The match score (0 to 100%) adds up:

- role priority: Product management 40, UX research 32, Public health 24, Urban planning 16,
- 20 if the employer or description is in health, civic and gov tech, or the built environment,
- 6 for each degree or background match (MPH, City planning, Econ, Coaching), up to 18.

Tags on each post show role, seniority, sector, degree matches and source. "New" means first seen in the last 24 hours. All weights and keyword lists are in `config.json`; edit and commit, and the next hourly run uses them.

## Good to know

- GitHub's scheduler can run a few minutes late at busy times. If the page says updates may have stopped, check the Actions tab for a failed run.
- GitHub pauses scheduled workflows in repositories with no activity for 60 days. The hourly commits normally count as activity; if it ever pauses, re-enable it from the Actions tab.
- If every source fails in one run (for example a network outage), the previous list is kept. If one source fails, its recent posts are carried over for up to 48 hours.
- NYC open data doesn't include direct links, so City jobs show a Job ID to search for on cityjobs.nyc.gov.
- Run locally with `python scripts/fetch_jobs.py` (Python 3.10 or later, no installs), then open `docs/index.html` through a local server: `python -m http.server -d docs`.
