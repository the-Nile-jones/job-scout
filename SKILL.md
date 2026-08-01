---
name: job-scout
description: >-
  Pull real job postings straight from company ATS boards (Greenhouse/Lever/Ashby), RemoteOK, and
  the Hacker News "Who is hiring?" threads — keyless, read-only, no scraping. Defaults are tuned
  for an AI/ML + cloud-infrastructure search at the junior end. Filters by title
  regex, remote status, posting age, and SENIORITY CEILING (--max-seniority, inferred from the
  title AND from years-of-experience demands in the job body). Every company ends in an explicit
  state — OK / EMPTY / NOT_FOUND / ERROR — so a failed lookup can never render as "no jobs".
  Triggers — "find me jobs", "check job boards", "any new AI engineer postings", "what's open at
  <company>", "scout jobs", "who is hiring", "/job-scout". SKIP for resume writing, interview prep,
  salary negotiation, or applying to anything — this only FINDS postings. ⛔ Cannot search the whole
  market: the ATS APIs are per-company, so coverage is exactly as good as the company registry.
---

# job-scout — find postings, and never lie about coverage

**One command:**

```bash
python3 ~/.claude/skills/job-scout/scripts/scout.py --max-seniority entry --remote-only
```

Title filtering defaults to AI/ML + cloud/platform/infra. `--all-titles` turns it off.

## ⛔ Read this before trusting any output

**The ATS APIs are per-company, not searchable.** Greenhouse/Lever/Ashby answer *"what is open at
company X"* — never *"who is hiring an AI engineer"*. There is no global query.

⇒ **The company registry (`references/companies.json`) IS the tool.** Coverage is exactly as good
as that list, and nothing here discovers new companies. A run that finds nothing may mean the
market is quiet or may mean the list is short — **the tool cannot tell you which, and does not
pretend to.** HN Who-Is-Hiring is the only cross-company search available.

## The states, and why they exist

Every company lands in exactly one:

| State | Means |
|---|---|
| `OK` | fetched, has postings |
| `EMPTY` | fetched fine, genuinely nothing open |
| `NOT_FOUND` | HTTP 404 — wrong board token, or the company isn't on that ATS |
| `ERROR` | network/timeout/bad payload — **we do not know what they have** |

⭐ **`EMPTY` and `NOT_FOUND` are different facts and must never render the same.** Measured:
`plaid` → 200 with an empty list (nothing open); `brex` → 404 (wrong token). A scanner that
reports both as "no jobs" silently drops companies from coverage forever.

The run prints `⚠ N company(s) NOT successfully checked — their absence is NOT evidence they have
no openings`, and **exits 1** when that happens. A scan with holes is not a clean scan.

## Three fields that are honest about not knowing

- **`remote` is tri-state.** Ashby exposes a real `isRemote`; Lever exposes `workplaceType`;
  **Greenhouse exposes neither** — only free text, so its value is a *labelled guess*. Unknown is
  never silently treated as False. `--remote-only` drops unknowns but **counts them**;
  `--include-unknown-remote` keeps them.
- **`seniority` is inferred, and says so.** From the title ladder *and* from years-of-experience
  demands in the job body. `unknown` survives a `--max-seniority` ceiling deliberately — an
  unlabelled role is not an excluded one. Each job carries `seniority_evidence` so the tag is
  auditable without refetching.
- **`date_basis`** records *which* timestamp a date came from. Greenhouse `updated_at` is an EDIT
  time, not a posting date — a two-year-old req touched yesterday would otherwise sort as new.

## Salary

Only Ashby reliably exposes compensation. **Salary visibility is a property of the company's ATS,
not of the job** — measured 2026-08-01: Ashby 18/19 listed, Greenhouse + Lever + RemoteOK 0/24.
⇒ **Absence of a posted salary is not evidence of a low salary.**

## Common runs

```bash
# the default search
scout.py --max-seniority entry --remote-only

# include roles whose remote status is unknown (mostly Greenhouse)
scout.py --max-seniority entry --remote-only --include-unknown-remote

# one company, fresh
scout.py --only Anthropic --no-cache

# cross-company: HN Who-Is-Hiring comments (leads, not structured postings)
scout.py --hn "AI engineer" --hn-months 3

# machine-readable
scout.py --json-out ~/jobs.json
```

## Adding a company

Find the board token in the careers-page URL — `boards.greenhouse.io/<token>`,
`jobs.lever.co/<token>`, `jobs.ashbyhq.com/<token>` — then append to
`references/companies.json`:

```json
{"company": "Acme", "ats": "greenhouse", "token": "acme", "note": "added YYYY-MM-DD"}
```

Verify immediately with `--only Acme`. **A wrong token produces `NOT_FOUND`, not silence** — which
is the whole point.

## Controls (this is the part that makes a PASS mean something)

Run on **every** invocation; `--self-test` runs them alone.

- **`Brex` is a deliberately wrong token** and must always 404. If it ever reports OK/EMPTY the
  state machine has broken → **exit 2**, and every "no jobs" in that run is unproven.
- **18 seniority fixtures** — title ladder + body years-of-experience, including the two that
  would silently break it (*"Founded 30 years ago"* must stay `unknown`; a title-declared Senior
  must beat a body saying "1 year").
- **HN recency assert** — resolved threads must be recent. The build this replaced used
  relevance-ordered search and live-returned a **2020** thread as current openings.

Exit codes: `0` clean · `1` scan holes · `2` **a control stopped failing** (instrument broken).

## Provenance

Clean-room build (2026-08-01) from primary API docs + live probes, then merged with the best of a
third-party MCP after a 5x5x on each. Full merge rationale in `DESIGN.md`; endpoints and findings
in the script docstring. Job data from RemoteOK requires attribution to https://remoteok.com — the
run prints it.
