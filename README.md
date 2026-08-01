# job-scout

Pull real job postings straight from company ATS boards — **Greenhouse, Lever, Ashby** — plus
**RemoteOK** and the Hacker News *"Ask HN: Who is hiring?"* threads.

Keyless. Read-only. No scraping, no credentials, no accounts. Python 3 stdlib only.

```bash
python3 scripts/scout.py --max-seniority entry --remote-only
```

## What makes it different

Most job scanners quietly merge failures into their results. This one refuses to.

**Every company ends in exactly one explicit state:**

| State | Means |
|---|---|
| `OK` | fetched, has postings |
| `EMPTY` | fetched fine, genuinely nothing open |
| `NOT_FOUND` | HTTP 404 — wrong board token, or not on that ATS |
| `ERROR` | network / timeout / bad payload — **we do not know what they have** |

`EMPTY` and `NOT_FOUND` are different facts. Measured while building this: one company returns
`200` with an empty list (nothing open), another returns `404` (wrong token). A scanner that
reports both as "no jobs" silently drops companies from coverage forever, and its output looks
identical either way. This one prints `⚠ N company(s) NOT successfully checked` and **exits 1**.

## Three fields that are honest about not knowing

- **`remote` is tri-state** — `True` / `False` / `None`(unknown). Ashby exposes a real `isRemote`;
  Lever exposes `workplaceType`; **Greenhouse exposes neither**, so its value is a labelled guess
  derived from free text. Unknown is never silently treated as `False`.
- **`seniority` is inferred and carries its evidence** — from the title *and* from
  years-of-experience demands in the job body, with `seniority_evidence` recording which
  (`body: 2+ years of software engineering experience`, `title`, or `none`). Titles under-declare
  seniority; bodies state it.
- **`date_basis`** records which timestamp a date came from. Greenhouse `updated_at` is an *edit*
  time, not a posting date — a two-year-old req touched yesterday would otherwise sort as newest.

## Honest limits

⛔ **The ATS APIs are per-company, not searchable.** They answer *"what is open at company X"*,
never *"who is hiring an engineer"*. **The company registry is the tool**; coverage is exactly as
good as `references/companies.json`, and nothing here discovers new companies. A run that finds
nothing may mean the market is quiet or the list is short — it cannot tell you which.

**Salary visibility is a property of the ATS, not the job.** Measured: Ashby 18/19 postings listed
compensation; Greenhouse, Lever and RemoteOK listed 0 of 24. Absence of a posted salary is not
evidence of a low salary.

## Controls

Run on every invocation (`--self-test` for controls alone), because a check never shown capable of
failing cannot distinguish "clean" from "broken":

- a **deliberately wrong board token** in the registry that must always 404 — if it ever reports
  `OK`, the state machine has broken → **exit 2**, and every "no jobs" that run is unproven
- **18 seniority fixtures**, including the cases that would silently break it
- an **HN recency assert** — resolved threads must be recent

Exit codes: `0` clean · `1` scan holes · `2` a control stopped failing.

## Adding a company

Board token comes from the careers URL — `boards.greenhouse.io/<token>`, `jobs.lever.co/<token>`,
`jobs.ashbyhq.com/<token>`:

```json
{"company": "Acme", "ats": "greenhouse", "token": "acme", "note": "added YYYY-MM-DD"}
```

Verify with `--only Acme`. A wrong token produces `NOT_FOUND`, not silence.

## Attribution

Job data from RemoteOK requires attribution to <https://remoteok.com> — the run prints it.
Set `$CONTACT` to your email or profile URL; it goes in the User-Agent as a courtesy to the
public endpoints this queries.

## Design

`DESIGN.md` records why it is shaped this way, including a comparison against a third-party MCP
that solves the same problem — what was ported from it, and what was deliberately rejected.

MIT.
