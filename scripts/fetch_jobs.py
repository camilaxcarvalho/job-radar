#!/usr/bin/env python3
"""Fetch job posts from several sources, keep the relevant ones, tag and score
them, and write docs/jobs.json for the web page.

Standard library only, so the GitHub Action needs no installs.
Run locally:  python scripts/fetch_jobs.py
"""
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
OUT_PATH = os.path.join(ROOT, "docs", "jobs.json")
UA = "JobRadar/1.0 (personal job search)"
NOW = datetime.now(timezone.utc)


# ---------------------------------------------------------------- helpers

def http_json(url, headers=None, timeout=30):
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


_TAG = re.compile(r"<[^>]+>")


def strip_html(s):
    if not s:
        return ""
    s = html.unescape(str(s))  # Greenhouse sends escaped HTML
    s = _TAG.sub(" ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def parse_date(v):
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, tz=timezone.utc)
    s = str(v).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s[:10], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def to_float(v):
    try:
        f = float(str(v).replace(",", "").replace("$", ""))
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


_MONEY = r"\$\s?(\d{2,3}(?:,\d{3})+(?:\.\d{2})?|\d{2,3}(?:\.\d)?\s?[kK])"
_SAL_RANGE = re.compile(_MONEY + r"\s*(?:-|–|—|to)\s*\$?\s?(\d{2,3}(?:,\d{3})+(?:\.\d{2})?|\d{2,3}(?:\.\d)?\s?[kK])")


def _money(s):
    s = s.replace(",", "").replace(" ", "").lower()
    return float(s[:-1]) * 1000 if s.endswith("k") else float(s)


def salary_from_text(text):
    m = _SAL_RANGE.search(text or "")
    if not m:
        return None, None
    lo, hi = _money(m.group(1)), _money(m.group(2))
    if lo < 20000 or hi > 1_000_000 or hi < lo:  # skips hourly rates and noise
        return None, None
    return lo, hi


_SMALL = {"of", "and", "for", "the", "in", "on", "at", "to", "a", "an", "or"}


def nice_case(s):
    """Title-case ALL-CAPS text from NYC open data without capitalizing small words."""
    words = (s or "").lower().split()
    return " ".join(w if (i and w in _SMALL) else w[:1].upper() + w[1:] for i, w in enumerate(words))


def job(**kw):
    base = dict(id=None, title="", company="", location="", mode_hint=None, url=None,
                posted=None, description="", salary_min=None, salary_max=None,
                salary_estimated=False, source="", source_key="", grade=None, ref=None)
    base.update(kw)
    return base


# ---------------------------------------------------------------- sources

def fetch_greenhouse(entry):
    token, name = entry["board"], entry["name"]
    d = http_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true&pay_transparency=true")
    out = []
    for j in d.get("jobs", []):
        desc = strip_html(j.get("content"))
        lo = hi = None
        for p in j.get("pay_input_ranges") or []:
            lo = to_float(p.get("min_cents"))
            hi = to_float(p.get("max_cents"))
            lo, hi = (lo / 100 if lo else None), (hi / 100 if hi else None)
            break
        if not lo:
            lo, hi = salary_from_text(desc)
        out.append(job(
            id=f"gh-{token}-{j.get('id')}", title=j.get("title", ""), company=name,
            location=(j.get("location") or {}).get("name", ""), url=j.get("absolute_url"),
            posted=parse_date(j.get("first_published") or j.get("updated_at")),
            description=desc, salary_min=lo, salary_max=hi,
            source="Greenhouse", source_key=f"greenhouse:{token}"))
    return out


def fetch_lever(entry):
    site, name = entry["site"], entry["name"]
    d = http_json(f"https://api.lever.co/v0/postings/{site}?mode=json")
    out = []
    for j in d if isinstance(d, list) else []:
        cats = j.get("categories") or {}
        loc = cats.get("location") or ", ".join(cats.get("allLocations") or [])
        desc = " ".join([
            j.get("descriptionPlain") or "",
            " ".join(strip_html(l.get("content")) for l in j.get("lists") or []),
            j.get("additionalPlain") or ""])
        sr = j.get("salaryRange") or {}
        lo, hi = to_float(sr.get("min")), to_float(sr.get("max"))
        if sr.get("interval") and "year" not in str(sr.get("interval")):
            lo = hi = None
        if not lo:
            lo, hi = salary_from_text(desc)
        out.append(job(
            id=f"lv-{site}-{j.get('id')}", title=j.get("text", ""), company=name, location=loc,
            mode_hint=j.get("workplaceType"), url=j.get("hostedUrl"),
            posted=parse_date(j.get("createdAt")), description=desc,
            salary_min=lo, salary_max=hi, source="Lever", source_key=f"lever:{site}"))
    return out


def fetch_ashby(entry):
    org, name = entry["org"], entry["name"]
    d = http_json(f"https://api.ashbyhq.com/posting-api/job-board/{org}?includeCompensation=true")
    out = []
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        desc = j.get("descriptionPlain") or strip_html(j.get("descriptionHtml"))
        lo = hi = None
        comp = j.get("compensation") or {}
        for c in comp.get("summaryComponents") or []:
            if str(c.get("compensationType", "")).lower() == "salary":
                lo, hi = to_float(c.get("minValue")), to_float(c.get("maxValue"))
                break
        if not lo:
            lo, hi = salary_from_text(comp.get("compensationTierSummary") or desc)
        hint = j.get("workplaceType") or ("remote" if j.get("isRemote") else None)
        out.append(job(
            id=f"ab-{org}-{j.get('id') or j.get('jobUrl')}", title=j.get("title", ""), company=name,
            location="; ".join(l for l in locs if l), mode_hint=hint, url=j.get("jobUrl"),
            posted=parse_date(j.get("publishedAt")), description=desc,
            salary_min=lo, salary_max=hi, source="Ashby", source_key=f"ashby:{org}"))
    return out


def fetch_usajobs(cfg):
    key, email = os.environ.get("USAJOBS_API_KEY"), os.environ.get("USAJOBS_EMAIL")
    if not key or not email:
        raise RuntimeError("skipped: add USAJOBS_API_KEY and USAJOBS_EMAIL secrets to enable")
    headers = {"Host": "data.usajobs.gov", "User-Agent": email, "Authorization-Key": key}
    out = []
    for kw in cfg["search_keywords"]:
        for extra in ({"LocationName": "New York, New York", "Radius": "40"}, {"RemoteIndicator": "True"}):
            params = {"Keyword": kw, "ResultsPerPage": "100", "DatePosted": "14", **extra}
            d = http_json("https://data.usajobs.gov/api/search?" + urllib.parse.urlencode(params), headers)
            for it in ((d.get("SearchResult") or {}).get("SearchResultItems") or []):
                m = it.get("MatchedObjectDescriptor") or {}
                details = (m.get("UserArea") or {}).get("Details") or {}
                rem = (m.get("PositionRemuneration") or [{}])[0]
                lo, hi = to_float(rem.get("MinimumRange")), to_float(rem.get("MaximumRange"))
                if rem.get("RateIntervalCode") not in (None, "PA", "Per Year"):
                    lo = hi = None
                try:
                    grade = int(details.get("LowGrade"))
                except (TypeError, ValueError):
                    grade = None
                remote = details.get("RemoteIndicator")
                out.append(job(
                    id=f"usaj-{m.get('PositionID') or it.get('MatchedObjectId')}",
                    title=m.get("PositionTitle", ""),
                    company=m.get("OrganizationName") or m.get("DepartmentName") or "US federal government",
                    location=m.get("PositionLocationDisplay") or "; ".join(
                        l.get("LocationName", "") for l in m.get("PositionLocation") or []),
                    mode_hint="remote" if remote is True or str(remote).lower() == "true" else None,
                    url=m.get("PositionURI"), posted=parse_date(m.get("PublicationStartDate")),
                    description=f"{details.get('JobSummary', '')} {m.get('QualificationSummary', '')}",
                    salary_min=lo, salary_max=hi, grade=grade,
                    source="USAJobs", source_key="usajobs"))
    return out


def fetch_nyc(cfg):
    since = (NOW - timedelta(days=cfg["max_age_days"])).strftime("%Y-%m-%dT00:00:00")
    params = {"$where": f"posting_date > '{since}'", "$limit": "5000", "$order": "posting_date DESC"}
    headers = {}
    if os.environ.get("NYC_APP_TOKEN"):
        headers["X-App-Token"] = os.environ["NYC_APP_TOKEN"]
    d = http_json("https://data.cityofnewyork.us/resource/kpav-sd4t.json?" + urllib.parse.urlencode(params), headers)
    out = []
    for r in d:
        lo, hi = to_float(r.get("salary_range_from")), to_float(r.get("salary_range_to"))
        if str(r.get("salary_frequency", "")).lower() != "annual":
            lo = hi = None
        out.append(job(
            id=f"nyc-{r.get('job_id')}", title=nice_case(r.get("business_title")),
            company=nice_case(r.get("agency") or "NYC government"),
            location=f"New York, NY; {nice_case(r.get('work_location'))}",
            # The open data has no direct link; the page shows the Job ID to search for.
            url="https://cityjobs.nyc.gov/", ref=r.get("job_id"),
            posted=parse_date(r.get("posting_date")),
            description=" ".join(strip_html(r.get(k)) for k in ("job_description", "preferred_skills", "minimum_qual_requirements")),
            salary_min=lo, salary_max=hi, source="NYC Jobs", source_key="nyc"))
    return out


def fetch_adzuna(cfg):
    app_id, app_key = os.environ.get("ADZUNA_APP_ID"), os.environ.get("ADZUNA_APP_KEY")
    if not app_id or not app_key:
        raise RuntimeError("skipped: add ADZUNA_APP_ID and ADZUNA_APP_KEY secrets to enable")
    out = []
    for kw in cfg["search_keywords"]:
        for extra in ({"where": "New York, NY", "distance": "40"}, {"what_and": "remote"}):
            params = {"app_id": app_id, "app_key": app_key, "what": kw, "results_per_page": "50",
                      "max_days_old": "7", "sort_by": "date", "content-type": "application/json", **extra}
            d = http_json("https://api.adzuna.com/v1/api/jobs/us/search/1?" + urllib.parse.urlencode(params))
            for r in d.get("results", []):
                predicted = str(r.get("salary_is_predicted", "0")) == "1"
                out.append(job(
                    id=f"adz-{r.get('id')}", title=strip_html(r.get("title")),
                    company=(r.get("company") or {}).get("display_name", ""),
                    location=(r.get("location") or {}).get("display_name", ""),
                    mode_hint="remote" if "remote" in extra.get("what_and", "") else None,
                    url=r.get("redirect_url"), posted=parse_date(r.get("created")),
                    description=strip_html(r.get("description")),
                    salary_min=to_float(r.get("salary_min")), salary_max=to_float(r.get("salary_max")),
                    salary_estimated=predicted, source="Adzuna", source_key="adzuna"))
    return out


# ---------------------------------------------------------------- classify

_NON_US = re.compile(r"\b(uk|united kingdom|canada|emea|europe|india|latam|apac|australia|germany|"
                     r"ireland|london|toronto|vancouver|mexico|brazil|singapore|philippines|israel|poland)\b", re.I)
_US = re.compile(r"\b(us|usa|united states|u\.s\.|americas|north america)\b", re.I)
_NYC = re.compile(r"\bnyc\b|new york city|brooklyn|manhattan|queens|bronx|staten island|jersey city|"
                  r"hoboken|long island city|newark|white plains|stamford", re.I)
_NY_START = re.compile(r"(?<!, )new york\b", re.I)  # "New York, NY" yes; "Albany, New York" no


def in_nyc_area(loc):
    return bool(loc) and bool(_NYC.search(loc) or _NY_START.search(loc))


def work_mode(j):
    hint = str(j.get("mode_hint") or "").lower().replace("-", "").replace(" ", "")
    if hint in ("remote",):
        return "Remote"
    if hint in ("hybrid",):
        return "Hybrid"
    if hint in ("onsite", "inoffice"):
        return "Onsite"
    head = f"{j['title']} {j['location']}".lower()
    if "hybrid" in head:
        return "Hybrid"
    if re.search(r"\bremote\b|anywhere|work from home|telework", head):
        return "Remote"
    lead = j["description"][:1500].lower()
    if re.search(r"fully remote|100% remote|remote[- ]first", lead):
        return "Remote"
    if re.search(r"hybrid (schedule|work|role|model)|\d days? (a|per) week in (the )?office", lead):
        return "Hybrid"
    return "Onsite" if j["location"] else None


def location_ok(j, mode):
    if in_nyc_area(j["location"]):
        return True
    if mode == "Remote":
        loc = j["location"]
        return not (_NON_US.search(loc) and not _US.search(loc))
    return False


def seniority(title, grade=None):
    t = title.lower()
    if re.search(r"\b(intern|internship|fellow(ship)?|apprentice|co-op)\b", t):
        return "Intern"
    if re.search(r"\b(vp|vice president|chief|head of|director|svp|evp|commissioner)\b", t):
        return "Director+"
    if re.search(r"\b(principal|staff|distinguished|group product manager)\b", t):
        return "Principal/Staff"
    if re.search(r"\b(senior|sr\.?|lead|iii|iv)\b", t):
        return "Senior/Lead"
    if re.search(r"\b(associate|junior|jr\.?|entry|assistant|coordinator)\b|\bi$", t):
        return "Junior"
    if grade:
        if grade <= 11:
            return "Junior"
        if grade == 14:
            return "Senior/Lead"
        if grade >= 15:
            return "Principal/Staff"
    return "Mid"


def _any(patterns, text):
    return any(re.search(p, text, re.I) for p in patterns)


def _hits(patterns, text):
    return sum(len(re.findall(p, text, re.I)) for p in patterns)


def classify_roles(j, cfg):
    title, desc = j["title"], j["description"]
    found = []
    for fam in cfg["role_families"]:
        if _any(fam.get("exclude_title", []), title):
            continue
        ok = _any(fam.get("title", []), title)
        if not ok:
            for rule in fam.get("title_with_context", []):
                if re.search(rule["title"], title, re.I) and re.search(rule["context"], desc, re.I):
                    ok = True
                    break
        if ok:
            found.append(fam)
    return sorted(found, key=lambda f: -f["weight"])


def clean_description(desc, cfg):
    d = desc
    for p in cfg["benefit_phrases_to_ignore"]:
        d = re.sub(re.escape(p), " ", d, flags=re.I)
    return d


def tag_and_score(j, cfg):
    fams = classify_roles(j, cfg)
    if not fams:
        return None
    mode = work_mode(j)
    if not location_ok(j, mode):
        return None
    level = seniority(j["title"], j.get("grade"))
    if level not in cfg["include_seniority"]:
        return None

    desc = clean_description(j["description"], cfg)
    head = f"{j['title']} {j['company']}"
    sectors = []
    for s in cfg["sectors"]:
        if _any(s["title_or_company"], head) or _hits(s["description"], desc) >= s["min_description_hits"]:
            sectors.append(s["label"])
    if j["source_key"] in ("usajobs", "nyc"):
        if "Civic & gov tech" not in sectors:
            sectors.append("Civic & gov tech")

    degrees = []
    for d in cfg["degree_tags"]:
        if _any(d["patterns"], j["title"]) or _hits(d["patterns"], desc) >= d["min_hits"]:
            degrees.append(d["label"])

    primary = fams[0]
    score_raw = primary["weight"]
    if sectors:
        score_raw += cfg["sector_bonus"]
    score_raw += min(len(degrees) * cfg["degree_points"], cfg["degree_points_cap"])
    max_raw = max(f["weight"] for f in cfg["role_families"]) + cfg["sector_bonus"] + cfg["degree_points_cap"]
    score = round(100 * score_raw / max_raw)

    snippet = j["description"][: cfg["description_snippet_chars"]].strip()
    if len(j["description"]) > cfg["description_snippet_chars"]:
        snippet = snippet.rsplit(" ", 1)[0] + "…"

    url = j["url"] if j["url"] and str(j["url"]).startswith("https://") else None
    return {
        "id": j["id"], "title": j["title"].strip(), "company": j["company"].strip(),
        "location": j["location"].strip(), "mode": mode, "seniority": level,
        "role": primary["key"], "role_label": primary["label"],
        "other_roles": [f["label"] for f in fams[1:]],
        "sectors": sectors, "degree_tags": degrees,
        "salary_min": j["salary_min"], "salary_max": j["salary_max"],
        "salary_estimated": j["salary_estimated"],
        "posted": iso(j["posted"]), "url": url, "ref": j.get("ref"),
        "source": j["source"], "source_key": j["source_key"],
        "score": score, "snippet": snippet,
    }


def dedupe_key(r):
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
    return f"{norm(r['company'])}|{norm(r['title'])}"


SOURCE_PRIORITY = {"Greenhouse": 0, "Lever": 0, "Ashby": 0, "USAJobs": 1, "NYC Jobs": 1, "Adzuna": 2}


# ---------------------------------------------------------------- main

def main():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = json.load(f)

    previous = {}
    prev_jobs = []
    if os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, encoding="utf-8") as f:
                prev_doc = json.load(f)
            prev_jobs = prev_doc.get("jobs", [])
            previous = {j["id"]: j for j in prev_jobs}
        except (ValueError, KeyError):
            pass

    tasks = []
    for e in cfg.get("greenhouse", []):
        tasks.append((f"greenhouse:{e['board']}", f"{e['name']} (Greenhouse)", lambda e=e: fetch_greenhouse(e)))
    for e in cfg.get("lever", []):
        tasks.append((f"lever:{e['site']}", f"{e['name']} (Lever)", lambda e=e: fetch_lever(e)))
    for e in cfg.get("ashby", []):
        tasks.append((f"ashby:{e['org']}", f"{e['name']} (Ashby)", lambda e=e: fetch_ashby(e)))
    tasks.append(("usajobs", "USAJobs", lambda: fetch_usajobs(cfg)))
    if cfg.get("nyc_open_data", {}).get("enabled", True):
        tasks.append(("nyc", "NYC Jobs (open data)", lambda: fetch_nyc(cfg)))
    tasks.append(("adzuna", "Adzuna", lambda: fetch_adzuna(cfg)))

    def run(task):
        key, label, fn = task
        try:
            return key, label, fn(), None
        except urllib.error.HTTPError as e:
            return key, label, [], f"HTTP {e.code} (check the board name in config.json)" if e.code == 404 else f"HTTP {e.code}"
        except Exception as e:  # noqa: BLE001  one bad source must not stop the run
            return key, label, [], str(e)[:200]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(run, tasks))

    cutoff = NOW - timedelta(days=cfg["max_age_days"])
    kept, report, failed_keys, fetched_total = {}, [], set(), 0
    for key, label, raw, err in results:
        fetched_total += len(raw)
        n_kept = 0
        for j in raw:
            if j["posted"] and j["posted"] < cutoff:
                continue
            r = tag_and_score(j, cfg)
            if not r:
                continue
            k = dedupe_key(r)
            old = kept.get(k)
            if old is None or SOURCE_PRIORITY.get(r["source"], 9) < SOURCE_PRIORITY.get(old["source"], 9):
                kept[k] = r
            n_kept += 1
        if err and not err.startswith("skipped"):
            failed_keys.add(key)
        report.append({"key": key, "label": label, "ok": err is None,
                       "skipped": bool(err and err.startswith("skipped")),
                       "error": err, "fetched": len(raw), "matched": n_kept})
        print(f"{'OK ' if not err else 'ERR'} {label}: fetched {len(raw)}, matched {n_kept}" + (f"  [{err}]" if err else ""))

    if fetched_total == 0 and prev_jobs:
        print("Every source returned nothing; keeping the previous jobs.json unchanged.")
        return 0

    # Keep recent jobs from sources that failed this hour, so one outage doesn't empty the list.
    for r in kept.values():
        r["last_seen"] = iso(NOW)
    carry_cutoff = NOW - timedelta(hours=48)
    for pj in prev_jobs:
        if pj.get("source_key") in failed_keys:
            seen = parse_date(pj.get("last_seen"))
            if seen and seen >= carry_cutoff:
                kept.setdefault(dedupe_key(pj), pj)  # keeps its old last_seen

    jobs = []
    for r in kept.values():
        prev = previous.get(r["id"])
        r["first_seen"] = (prev or {}).get("first_seen") or r.get("first_seen") or iso(NOW)
        jobs.append(r)
    jobs.sort(key=lambda r: r.get("posted") or r["first_seen"], reverse=True)
    jobs.sort(key=lambda r: r["score"], reverse=True)

    doc = {
        "generated_at": iso(NOW),
        "role_families": [{"key": f["key"], "label": f["label"]} for f in cfg["role_families"]],
        "include_seniority": cfg["include_seniority"],
        "saved_search_links": cfg.get("saved_search_links", []),
        "sources": report,
        "jobs": jobs,
    }
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT_PATH)
    print(f"Wrote {len(jobs)} jobs to {OUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
