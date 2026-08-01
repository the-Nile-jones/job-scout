#!/usr/bin/env python3
"""scout.py — pull job postings from company ATS boards + remote boards, normalise, filter.

MERGED BUILD v0.2.0 (2026-08-01). Spine = the clean-room build; four capabilities ported from
the third-party job-scout MCP after a 5x5x on each. Merge rationale: ../DESIGN.md

THE FIVE THINGS THIS FILE REFUSES TO DO, each learned from a measured failure:

  1. REPORT A FAILURE AS AN EMPTY RESULT. Every company ends in exactly one explicit state:
     OK / EMPTY / NOT_FOUND / ERROR / DISABLED. Measured: `brex` -> HTTP 404 (wrong token),
     `plaid` -> HTTP 200 + empty list (nothing open). Those are different facts.
     ⛔ The build this merged FROM did `Promise.allSettled(...).flatMap(r => fulfilled ? v : [])`
     at BOTH the source and the company level — every 404, timeout and network error silently
     became "that company has no jobs", recorded nowhere.

  2. PRESENT A GUESS AS A FIELD. `remote` is tri-state: True / False / None(unknown).
     Ashby gives a real `isRemote`; Lever gives `workplaceType`; Greenhouse gives NEITHER, only
     free-text location, so its value is a labelled string-guess. ⛔ The source build dropped
     100% of Greenhouse from every remote-only search because it never set the field — which
     renders identically to "no remote roles there".

  3. TRUST A DATE IT DIDN'T EARN. Greenhouse `updated_at` is an EDIT timestamp, not a posting
     date; a two-year-old req touched yesterday sorts as new. Prefer `first_published` and carry
     `date_basis` so the filter can refuse to guess.

  4. HIDE TRUNCATION. Greenhouse returns `meta.total`; not comparing it to len(jobs) makes
     truncation undetectable.

  5. SHIP A CHECK THAT CANNOT FAIL. Controls run on EVERY invocation (`--self-test` for controls
     only): a permanent known-bad registry row, a seniority fixture, and an HN recency assert.
     If a control stops failing that is exit 2 — the instrument is broken and every "no jobs" in
     the run is unproven.

Sources verified at primary docs + live probe, 2026-08-01:
  Greenhouse  GET boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true   (no auth)
  Lever       GET api.lever.co/v0/postings/{site}?mode=json                      (no auth)
  Ashby       GET api.ashbyhq.com/posting-api/job-board/{n}?includeCompensation=true (no auth)
  RemoteOK    GET remoteok.com/api                          (no auth; attribution REQUIRED)
  HN Algolia  GET hn.algolia.com/api/v1/search_by_date                           (no auth)

Stdlib only. Read-only: GETs plus its own cache/output files.
"""

from __future__ import annotations

import argparse
import concurrent.futures as futures
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Set $CONTACT to your email or profile URL — it is a courtesy to the keyless public endpoints
# this queries. The default stays neutral: a placeholder must never be SENT as if it were real.
CONTACT = os.environ.get("CONTACT", "").strip()
UA = ("job-scout/0.2.0 (+https://github.com/the-Nile-jones/job-scout"
      + (f"; {CONTACT}" if CONTACT else "") + ")")
TIMEOUT = 25

HERE = Path(__file__).resolve().parent
DEFAULT_REGISTRY = HERE.parent / "references" / "companies.json"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "job-scout"

# Default title filter — AI/ML first, with the cloud/platform/infra adjacency deliberately
# included: there is heavy overlap between AI and cloud/platform roles, and an AI-only default
# hides the adjacency.
# ⚠️ `\bai\b` is word-bounded on purpose: a bare `ai` matches "maintain", "chairman", "trained".
# The cloud half is NOT decoration — a live run showed cloud-shaped roles passing the title gate
# and then dying at the remote-unknown gate, so an AI-only default hid them for the wrong reason.
DEFAULT_TITLE_RE = (r"engineer|ml\b|\bai\b|machine learning|\bllm\b|data|"
                    r"cloud|platform|infrastructure|devops|\bsre\b|site reliability|"
                    r"solutions architect")

REMOTE_HINT = re.compile(r"\b(remote|distributed|work from home|wfh|anywhere)\b", re.I)
NOT_REMOTE_HINT = re.compile(r"\b(hybrid|on-?site|in-?office|in person)\b", re.I)

# ---------------------------------------------------------------- seniority --
# Ladder PORTED from the third-party MCP, then INVERTED. Its own description read "Ideal for
# scouting senior/leadership roles" and offered only minSeniority — a FLOOR. A junior search
# needs a CEILING. Porting it unchanged filters out exactly the jobs you want.
# The `entry` rung is new: their ladder had no bottom, because it was never pointed this way.
RANK = {"unknown": 0, "entry": 1, "mid": 2, "senior": 3,
        "lead": 4, "manager": 5, "director": 6, "vp": 7, "exec": 8}

SENIORITY_PATTERNS = [
    ("exec",     [r"\bC[TEFOI]O\b", r"\bchief\b", r"\bpresident\b"]),
    ("vp",       [r"\bVP\b", r"\bvice president\b", r"\bhead of\b"]),
    ("director", [r"\bdirector\b"]),
    ("manager",  [r"\bmanager\b", r"\bmgr\b"]),
    ("lead",     [r"\blead\b", r"\bprincipal\b", r"\bstaff\b", r"\barchitect\b"]),
    ("senior",   [r"\bsenior\b", r"\bsr\.?\b", r"\bIII\b"]),
    ("mid",      [r"\bmid\b", r"\bII\b", r"\bintermediate\b"]),
    ("entry",    [r"\bintern(ship)?\b", r"\bjunior\b", r"\bjr\.?\b", r"\bentry[- ]level\b",
                  r"\bassociate\b", r"\bnew ?grad(uate)?\b", r"\bapprentice\b",
                  r"\bearly career\b", r"\bI\b"]),
]
_COMPILED = [(lvl, [re.compile(p, re.I) for p in pats]) for lvl, pats in SENIORITY_PATTERNS]


# Years-of-experience, scanned in the BODY. Requires "experience" within ~40 chars so we don't
# match "10 years of company history". Capped at 25 to reject phone numbers and dates.
_YOE = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|to|–)?\s*\d{0,2}\s*years?[^.\n]{0,40}?experience", re.I)


def _yoe_rung(body: str, want_evidence: bool = False):
    """⭐ ADDED in the final polish pass, from an E1 challenge that produced hard evidence:
    the title-only ladder LEAKED. 'IT Systems Engineer, Client Platform Engineer' carries no
    seniority word, so it inferred `unknown`, survived `--max-seniority entry`, and its body
    demands **8+ years**. Titles under-declare seniority; bodies state it.
    ⚠️ The first probe of this said 0% — because it searched the 240-char SNIPPET while the
    requirement sits ~7,500 chars deep. Scan the body BEFORE truncating (B5)."""
    if not body:
        return ("unknown", "") if want_evidence else "unknown"
    ms = [m for m in _YOE.finditer(body) if int(m.group(1)) <= 25]
    if not ms:
        return ("unknown", "") if want_evidence else "unknown"
    top = max(ms, key=lambda m: int(m.group(1)))
    y = int(top.group(1))
    ev = " ".join(top.group(0).split())[:70]
    rung = "lead" if y >= 8 else "senior" if y >= 5 else "mid" if y >= 3 else "entry"
    return (rung, ev) if want_evidence else rung


def infer_seniority(title: str, body: str = "", with_evidence: bool = False):
    """Highest rung implied by the title OR by a years-of-experience demand in the body.
    'unknown' when neither says anything — and unknown is KEPT by the filters, never silently
    dropped (same principle as tri-state remote)."""
    best = "unknown"
    for lvl, pats in _COMPILED:
        if any(p.search(title) for p in pats) and RANK[lvl] > RANK[best]:
            best = lvl
    b, ev = _yoe_rung(body, want_evidence=True)
    if RANK[b] > RANK[best]:
        return (b, f"body: {ev}") if with_evidence else b
    src = "title" if best != "unknown" else "none"
    return (best, src) if with_evidence else best


# CONTROL — runs on every invocation. If the ladder silently degrades, this fails loudly.
SENIORITY_FIXTURE = [
    ("Senior Software Engineer", "senior"), ("Staff ML Engineer", "lead"),
    ("Junior Data Analyst", "entry"), ("Software Engineer I", "entry"),
    ("Software Engineer II", "mid"), ("Director of Engineering", "director"),
    ("VP, Platform", "vp"), ("Chief Technology Officer", "exec"),
    ("Machine Learning Engineer", "unknown"), ("New Grad Software Engineer", "entry"),
    ("Engineering Manager", "manager"), ("Principal Architect", "lead"),
]

# CONTROL for the body-YoE path — guards the leak found by the E1 challenge.
YOE_FIXTURE = [
    ("Software Engineer", "You have 8+ years of experience building systems.", "lead"),
    ("Software Engineer", "Requires 5 years of professional experience.", "senior"),
    ("Software Engineer", "3+ years experience preferred.", "mid"),
    ("Software Engineer", "0-2 years of experience; new grads welcome.", "entry"),
    ("Software Engineer", "Founded 30 years ago. No requirement stated.", "unknown"),
    ("Senior Engineer", "1 year of experience required.", "senior"),   # title still wins
]


def run_self_tests(verbose: bool = True) -> list:
    fails = []
    for title, want in SENIORITY_FIXTURE:
        got = infer_seniority(title)
        if got != want:
            fails.append(f"seniority(title): {title!r} -> {got!r}, expected {want!r}")
    for title, body, want in YOE_FIXTURE:
        got = infer_seniority(title, body)
        if got != want:
            fails.append(f"seniority(body): {body[:34]!r} -> {got!r}, expected {want!r}")
    if verbose:
        n = len(SENIORITY_FIXTURE) + len(YOE_FIXTURE)
        print(f"  self-test: seniority fixtures {n - len(fails)}/{n} passed "
              f"(title ladder + body years-of-experience)")
    return fails


# -------------------------------------------------------------------- cache --
class Cache:
    """On disk, because the source build's in-memory cache was worthless for a short-lived CLI
    (the process dies every run). ⚠️ ONLY successful 200s are cached — a cached NOT_FOUND
    re-served as fresh truth is exactly the lie this file exists to prevent."""

    def __init__(self, ttl_seconds, enabled=True):
        self.ttl, self.enabled = ttl_seconds, enabled
        self.hits = self.misses = 0
        self.oldest_age = 0.0
        if enabled:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def _path(self, url):
        return CACHE_DIR / (hashlib.sha256(url.encode()).hexdigest()[:32] + ".json")

    def get(self, url):
        if not self.enabled:
            return None
        p = self._path(url)
        if not p.exists():
            return None
        age = time.time() - p.stat().st_mtime
        if age > self.ttl:
            return None
        try:
            body = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None
        self.hits += 1
        self.oldest_age = max(self.oldest_age, age)
        return body

    def put(self, url, body):
        if not self.enabled:
            return
        try:
            self._path(url).write_text(json.dumps(body), encoding="utf-8")
        except Exception:
            pass

    def report(self):
        if not self.enabled:
            return "cache: disabled"
        return (f"cache: {self.hits} hit / {self.misses} fetched"
                + (f", oldest {self.oldest_age / 3600:.1f}h" if self.hits else ""))


# ------------------------------------------------------------------ results --
class Result:
    __slots__ = ("company", "ats", "token", "state", "jobs", "detail", "http")

    def __init__(self, company, ats, token):
        self.company, self.ats, self.token = company, ats, token
        self.state = "ERROR"          # OK | EMPTY | NOT_FOUND | ERROR | DISABLED
        self.jobs, self.detail, self.http = [], "", None


def _get(url, cache):
    cached = cache.get(url)
    if cached is not None:
        return 200, cached
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        body = json.loads(r.read().decode("utf-8", "replace"))
        status = r.status
    cache.misses += 1
    cache.put(url, body)                       # only reached on a 2xx
    return status, body


def _fetch(url, res, cache):
    try:
        status, data = _get(url, cache)
        res.http = status
        return data
    except urllib.error.HTTPError as e:
        res.http = e.code
        if e.code == 404:
            res.state = "NOT_FOUND"
            res.detail = f"HTTP 404 — board token '{res.token}' not on {res.ats}"
        else:
            res.state, res.detail = "ERROR", f"HTTP {e.code}"
        return None
    except Exception as e:
        res.state, res.detail = "ERROR", f"{type(e).__name__}: {e}"
        return None


def _norm(company, ats, title, url, location, remote, posted, comp, dept,
          snippet=None, basis="", body=""):
    # ⭐ Evidence is stored, not just the verdict. Found the hard way: a probe of these tags
    # searched the 240-char snippet while the requirement sat ~7,500 chars into the body, and
    # reported a confident 0%. A tag you cannot audit without refetching is a tag you cannot
    # check at all.
    sen, sev = infer_seniority(title, body, with_evidence=True)
    return {"company": company, "ats": ats, "title": title, "url": url,
            "location": location or "", "remote": remote, "posted": posted,
            "compensation": comp, "department": dept or "", "snippet": snippet,
            "date_basis": basis, "seniority": sen, "seniority_evidence": sev}


def _guess_remote(loc):
    if not loc:
        return None
    if NOT_REMOTE_HINT.search(loc):
        return False
    return True if REMOTE_HINT.search(loc) else None


def to_snippet(html, max_len=240):
    """PORTED from the source build — HTML to short plain text."""
    if not html:
        return None
    t = re.sub(r"<[^>]+>", " ", html)
    t = re.sub(r"&(lt|gt|amp|quot|#39|nbsp);", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        return None
    return t[:max_len] + "…" if len(t) > max_len else t


# ------------------------------------------------------------------ sources --
def fetch_greenhouse(res, cache):
    data = _fetch(f"https://boards-api.greenhouse.io/v1/boards/{res.token}/jobs?content=true",
                  res, cache)
    if data is None:
        return
    jobs = data.get("jobs", [])
    total = (data.get("meta") or {}).get("total")
    if total is not None and total != len(jobs):
        res.detail = (f"⚠ TRUNCATED: meta.total={total} but {len(jobs)} returned — "
                      f"results INCOMPLETE for this company")
    for j in jobs:
        loc = (j.get("location") or {}).get("name", "")
        posted, basis = j.get("first_published"), "first_published"
        if not posted:
            posted, basis = j.get("updated_at"), "updated_at(NOT a post date)"
        res.jobs.append(_norm(
            res.company, "greenhouse", j.get("title", ""), j.get("absolute_url", ""),
            loc, _guess_remote(loc), posted, None,
            ", ".join(d.get("name", "") for d in (j.get("departments") or [])),
            to_snippet(j.get("content")), basis, j.get("content") or ""))
    res.state = "OK" if jobs else "EMPTY"


def fetch_lever(res, cache):
    data = _fetch(f"https://api.lever.co/v0/postings/{res.token}?mode=json", res, cache)
    if data is None:
        return
    if not isinstance(data, list):
        res.state, res.detail = "ERROR", "unexpected payload (not a list)"
        return
    for j in data:
        cats = j.get("categories") or {}
        wt = (j.get("workplaceType") or "").lower()
        remote = (True if wt == "remote"
                  else False if wt in ("hybrid", "on-site", "onsite") else None)
        posted = j.get("createdAt")
        if isinstance(posted, (int, float)):
            posted = datetime.fromtimestamp(posted / 1000, timezone.utc).isoformat()
        res.jobs.append(_norm(
            res.company, "lever", j.get("text", ""), j.get("hostedUrl", ""),
            cats.get("location", ""), remote, posted, j.get("salaryRange"),
            cats.get("department", ""), to_snippet(j.get("descriptionPlain")), "createdAt",
            j.get("descriptionPlain") or ""))
    res.state = "OK" if data else "EMPTY"


def fetch_ashby(res, cache):
    data = _fetch(f"https://api.ashbyhq.com/posting-api/job-board/{res.token}"
                  f"?includeCompensation=true", res, cache)
    if data is None:
        return
    jobs = [j for j in data.get("jobs", []) if j.get("isListed", True)]
    for j in jobs:
        res.jobs.append(_norm(
            res.company, "ashby", j.get("title", ""), j.get("jobUrl", ""),
            j.get("location", ""), j.get("isRemote"), j.get("publishedAt"),
            (j.get("compensation") or {}).get("compensationTierSummary"),
            j.get("department", ""), to_snippet(j.get("descriptionPlain")), "publishedAt",
            j.get("descriptionPlain") or ""))
    res.state = "OK" if jobs else "EMPTY"


def fetch_remoteok(res, cache):
    """PORTED source. 100% remote by definition, keyless.
    ⚠️ Attribution to remoteok.com is REQUIRED by their terms — printed in the output."""
    data = _fetch("https://remoteok.com/api", res, cache)
    if data is None:
        return
    items = [i for i in (data or []) if isinstance(i, dict) and i.get("position")]
    for i in items:
        sal = None
        if i.get("salary_min"):
            sal = f"{i.get('salary_min')}–{i.get('salary_max')}"
        res.jobs.append(_norm(
            i.get("company") or "Unknown", "remoteok", i.get("position", ""),
            i.get("url") or i.get("apply_url", ""), (i.get("location") or "Remote").strip(),
            True, i.get("date"), sal, ", ".join(i.get("tags") or [])[:60],
            to_snippet(i.get("description")), "date", i.get("description") or ""))
    res.state = "OK" if items else "EMPTY"


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever,
            "ashby": fetch_ashby, "remoteok": fetch_remoteok}


# ----------------------------------------------------------------------- HN --
def _hiring_thread_ids(cache, months_back, want=6):
    """Resolve the canonical monthly threads.
    ⚠️ TWO fixes over the source build, which used relevance-ordered `search` with
    hitsPerPage=3 and LIVE-RETURNED A 2020 THREAD as current jobs:
      - `search_by_date`, not `search`
      - hitsPerPage 50, because the real thread came back SEVENTH when only 6 were fetched
    The `author_whoishiring` tag IS ported from them — a better anchor than a title match —
    and is combined with, not substituted for, the anchored regex."""
    q = urllib.parse.urlencode({"tags": "story,author_whoishiring",
                                "query": "Who is hiring", "hitsPerPage": 50})
    try:
        _, data = _get(f"https://hn.algolia.com/api/v1/search_by_date?{q}", cache)
    except Exception as e:
        return [], f"thread resolution failed: {type(e).__name__}"
    canonical = re.compile(r"^ask hn:\s*who is hiring\?", re.I)
    hits = [h for h in data.get("hits", []) if canonical.match((h.get("title") or "").strip())]
    if not hits:
        return [], "no canonical 'Ask HN: Who is hiring?' story matched"
    # CONTROL: the newest resolved thread must be recent. This is precisely the bug that broke
    # the source build — it read a six-year-old thread as current openings.
    newest = max(h.get("created_at", "") for h in hits)
    try:
        age_days = (datetime.now(timezone.utc)
                    - datetime.fromisoformat(newest.replace("Z", "+00:00"))).days
    except Exception:
        return [], f"unparseable thread date {newest!r}"
    if age_days > 31 * (months_back + 1):
        return [], (f"STALE: newest resolved thread is {age_days}d old — refusing to present it "
                    f"as current (this is the failure mode of the build this replaced)")
    return [str(h["objectID"]) for h in hits[:want]], ""


def hn_hiring(cache, query, months_back=3, limit=60):
    ids, err = _hiring_thread_ids(cache, months_back)
    if err:
        return {"state": "ERROR", "detail": err, "hits": [], "nbHits": None}
    since = int((datetime.now(timezone.utc) - timedelta(days=31 * months_back)).timestamp())
    q = urllib.parse.urlencode({
        "query": query, "tags": f"comment,({','.join('story_' + i for i in ids)})",
        "numericFilters": f"created_at_i>{since}", "hitsPerPage": min(limit, 100)})
    try:
        _, data = _get(f"https://hn.algolia.com/api/v1/search?{q}", cache)
    except Exception as e:
        return {"state": "ERROR", "detail": f"{type(e).__name__}: {e}", "hits": [], "nbHits": None}
    hits = []
    for h in data.get("hits", []):
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h.get("comment_text") or "")).strip()
        hits.append({"id": h.get("objectID"), "author": h.get("author"),
                     "created_at": h.get("created_at"), "thread": h.get("story_title"),
                     "url": f"https://news.ycombinator.com/item?id={h.get('objectID')}",
                     "text": txt[:1200], "seniority": infer_seniority(txt[:200])})
    return {"state": "OK" if hits else "EMPTY", "detail": "", "hits": hits,
            "nbHits": data.get("nbHits")}


# --------------------------------------------------------------------- main --
def load_registry(path):
    if not path.exists():
        sys.exit(f"registry not found: {path}")
    reg = json.loads(path.read_text(encoding="utf-8"))
    bad = [c for c in reg if c.get("ats") not in FETCHERS]
    if bad:
        sys.exit(f"registry has unknown ats: {[(c.get('company'), c.get('ats')) for c in bad]}")
    return reg


def main():
    p = argparse.ArgumentParser(description="Pull jobs from ATS + remote boards. Read-only.")
    p.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    p.add_argument("--title", default=DEFAULT_TITLE_RE,
                   help="case-insensitive regex on job title (default: AI/ML + cloud/platform)")
    p.add_argument("--all-titles", action="store_true",
                   help="disable the default title filter entirely")
    p.add_argument("--max-seniority", default="", choices=[""] + list(RANK),
                   help="CEILING — keep roles at or below this rung (unknown always kept)")
    p.add_argument("--min-seniority", default="", choices=[""] + list(RANK))
    p.add_argument("--remote-only", action="store_true")
    p.add_argument("--include-unknown-remote", action="store_true")
    p.add_argument("--since-days", type=int, default=0)
    p.add_argument("--only", default="")
    p.add_argument("--hn", default="", help="also search HN Who-Is-Hiring comments")
    p.add_argument("--hn-months", type=int, default=3)
    p.add_argument("--cache-ttl", type=int, default=21600, help="seconds (default 6h)")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--json-out", type=Path)
    p.add_argument("--self-test", action="store_true", help="run controls only, then exit")
    a = p.parse_args()

    print("job-scout v0.2.0")
    fails = run_self_tests()
    if fails:
        for f in fails:
            print(f"  ⛔ CONTROL FAILED — {f}")
        print("  Instrument broken; every result below would be unproven. Refusing to run.")
        return 2
    if a.self_test:
        print("  all controls passed")
        return 0

    cache = Cache(a.cache_ttl, enabled=not a.no_cache)
    reg = load_registry(a.registry)
    if a.only:
        want = {s.strip().lower() for s in a.only.split(",")}
        known = {c["company"].lower() for c in reg}
        unknown = sorted(want - known)
        if unknown:
            sys.exit(f"--only names {unknown}, not in registry ({sorted(known)}). "
                     f"Refusing a scan that would silently cover nothing.")
        reg = [c for c in reg if c["company"].lower() in want]
    if not reg:
        sys.exit("registry resolved to 0 companies — refusing to report an empty scan as a result.")

    results = []
    with futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
        fut = {}
        for c in reg:
            r = Result(c["company"], c["ats"], c["token"])
            results.append(r)
            fut[ex.submit(FETCHERS[c["ats"]], r, cache)] = r
        for f in futures.as_completed(fut):
            exc = f.exception()
            if exc:                                   # a dying thread must NOT vanish
                fut[f].state = "ERROR"
                fut[f].detail = f"worker crashed: {type(exc).__name__}: {exc}"

    all_jobs = [j for r in results for j in r.jobs]
    title_re = None if a.all_titles else (re.compile(a.title, re.I) if a.title else None)
    cutoff = datetime.now(timezone.utc) - timedelta(days=a.since_days) if a.since_days else None
    maxr = RANK[a.max_seniority] if a.max_seniority else None
    minr = RANK[a.min_seniority] if a.min_seniority else None

    dropped = {"title": 0, "remote_false": 0, "remote_unknown": 0, "stale": 0,
               "too_senior": 0, "too_junior": 0}
    kept = []
    for j in all_jobs:
        if title_re and not title_re.search(j["title"]):
            dropped["title"] += 1
            continue
        if a.remote_only:
            if j["remote"] is False:
                dropped["remote_false"] += 1
                continue
            if j["remote"] is None and not a.include_unknown_remote:
                dropped["remote_unknown"] += 1
                continue
        rank = RANK[j["seniority"]]
        if maxr is not None and rank > maxr:          # unknown(0) always survives a ceiling
            dropped["too_senior"] += 1
            continue
        if minr is not None and rank != 0 and rank < minr:
            dropped["too_junior"] += 1
            continue
        if cutoff and j["posted"]:
            try:
                ts = datetime.fromisoformat(str(j["posted"]).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                if ts < cutoff:
                    dropped["stale"] += 1
                    continue
            except Exception:
                pass                                  # unparseable: keep, don't guess
        kept.append(j)

    by_state = {}
    for r in results:
        by_state.setdefault(r.state, []).append(r)

    print(f"\nCOMPANIES: {len(results)} scanned   ({cache.report()})")
    for st in ("OK", "EMPTY", "NOT_FOUND", "ERROR", "DISABLED"):
        rs = by_state.get(st, [])
        if not rs:
            continue
        print(f"  {st:9s} {len(rs):3d}  " + ", ".join(
            f"{r.company}({len(r.jobs)})" if st == "OK" else r.company for r in rs[:12]))
        for r in rs:
            if r.detail:
                print(f"      ! {r.company}: {r.detail}")

    controls = {c["company"] for c in reg
                if str(c.get("note", "")).upper().startswith("KNOWN-BAD")}
    broken = [r.company for r in results
              if r.company in controls and r.state not in ("NOT_FOUND", "ERROR")]
    holes = [r for r in results
             if r.state in ("NOT_FOUND", "ERROR") and r.company not in controls]
    if holes:
        print(f"  ⚠ {len(holes)} company(s) NOT successfully checked — their absence below is "
              f"NOT evidence they have no openings.")

    print(f"\nJOBS: {len(all_jobs)} fetched -> {len(kept)} after filters")
    print(f"  dropped: {dropped}")
    unk_r = sum(1 for j in kept if j["remote"] is None)
    unk_s = sum(1 for j in kept if j["seniority"] == "unknown")
    if unk_r:
        print(f"  ⚠ {unk_r} kept job(s) UNKNOWN remote (Greenhouse exposes no such field)")
    if unk_s:
        print(f"  ⚠ {unk_s} kept job(s) UNKNOWN seniority — kept deliberately, not verified")

    print()
    for j in sorted(kept, key=lambda x: (x["company"], x["title"]))[:200]:
        rem = {True: "REMOTE", False: "onsite", None: "remote?"}[j["remote"]]
        comp = f" | {j['compensation']}" if j.get("compensation") else ""
        print(f"  [{rem:7s}][{j['seniority']:8s}] {j['company']:<16} {j['title'][:58]}")
        print(f"            {j['location'][:56]}{comp}")
        print(f"            {j['url']}")

    payload = {"generated_at": datetime.now(timezone.utc).isoformat(),
               "companies": [{"company": r.company, "ats": r.ats, "token": r.token,
                              "state": r.state, "http": r.http, "detail": r.detail,
                              "n_jobs": len(r.jobs)} for r in results],
               "dropped": dropped, "jobs": kept}

    if a.hn:
        hn = hn_hiring(cache, a.hn, a.hn_months)
        payload["hn"] = hn
        print(f"\nHN Who-Is-Hiring — '{a.hn}' (last {a.hn_months} mo): state={hn['state']} "
              f"hits={len(hn['hits'])} of {hn['nbHits']}")
        if hn["detail"]:
            print(f"  ! {hn['detail']}")
        print("  ⚠ COMMENTS, not structured postings — leads to read, not rows to trust.")
        for h in hn["hits"][:15]:
            print(f"   - [{h['seniority']:8s}] {h['created_at'][:10]} {h['thread'] or ''}")
            print(f"     {h['text'][:160]}")
            print(f"     {h['url']}")

    if any(r.ats == "remoteok" and r.state == "OK" for r in results):
        print("\n  Job data from RemoteOK — https://remoteok.com "
              "(attribution required by their terms)")

    if a.json_out:
        a.json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"\nwrote {a.json_out}")

    if broken:
        print(f"\n  ⛔ CONTROL NO LONGER FAILING: {broken} — the NOT_FOUND path is not being "
              f"exercised. Treat every 'no jobs' in this run as unproven.")
        return 2
    if holes:
        print(f"\n  ⚠ {len(holes)} unexpected scan hole(s): {[r.company for r in holes]}")
        return 1
    if controls:
        print(f"\n  ✓ control(s) {sorted(controls)} failed as expected — NOT_FOUND path verified.")
    else:
        # 5x5x R5: deleting the known-bad row silently removed the NOT_FOUND self-test and the
        # run still looked perfectly healthy. A control whose ABSENCE is invisible is not a
        # control — so say so, every time, rather than quietly degrading to unverified.
        print("\n  ⚠ NO KNOWN-BAD CONTROL in the registry — the NOT_FOUND path was not exercised "
              "this run. Add a row with note starting 'KNOWN-BAD' (see references/companies.json).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
