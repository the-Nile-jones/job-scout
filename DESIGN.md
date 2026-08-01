# job-scout — merge design (step 4). FOR SIGN-OFF. No code until approved.

Written 2026-08-01 after a 5x5x on both builds. Design-before-code: the shape is agreed before
the code exists.

## 1. What we are building

**One thing: a skill + a Python script.** Not an MCP server.

| Option | Verdict |
|---|---|
| **Python script + `SKILL.md`** ✅ | A skill, not a server. Stdlib-only, no build step, directly testable, no always-on schema cost. |
| TypeScript MCP server | Adds tool-schema weight to a session for a personal job search, needs a node build, and **33 MCPs are already registered**. Poor trade. |

⇒ **Keep my Python build as the spine. Port the good parts of theirs into it. Discard theirs.**
Not a coin flip: theirs' defects (E1 silent-swallow, E2 remote-drop) are *architectural*; its
strengths are *portable functions*. Porting 4 functions beats retrofitting honesty into a design
that discards it by default.

## 2. ⭐ The finding that changes the requirements

Their tool's own description: *"Ideal for scouting **senior/leadership** roles."* Its filter is
`minSeniority` — it screens **out** everything below a floor.

**A junior search needs the exact opposite end of the ladder.** Porting `minSeniority`
unchanged gives you a tool that filters away precisely the jobs you are looking for.

⇒ Port the seniority *ladder* (it is good), then **invert the filter**: support `--max-seniority`
(default `mid`), keep `--min-seniority` as an option. And add an explicit `entry` rung below
`mid` — their ladder has no bottom, because it was never pointed this way.

## 3. Port from theirs

| # | What | Why | Change on port |
|---|---|---|---|
| P1 | **Seniority inference** (rank ladder + title patterns) | Highest-value thing either build has for this search. Mine has nothing. | Add an `entry` rung (`intern/junior/entry/associate/new grad/I\b`); expose **max** as well as min |
| P2 | **`toSnippet`** — HTML→plain text, capped | Makes results readable; Greenhouse `?content=true` returns HTML | Take as-is |
| P3 | **`author_whoishiring` tag** | A better *anchor* than title matching | ⚠️ Take the tag ONLY. Their query is `search` (relevance) + `hitsPerPage=3` → **live-verified returning a 2020 thread**. Keep MY `search_by_date` + anchored regex + `hitsPerPage=50`, add their tag as an extra constraint. |
| P4 | **RemoteOK source** | Keyless, and 100% remote by definition — directly serves the remote-only requirement | Set `remote: true` (theirs does this correctly). Honour their attribution requirement. |
| P5 | **Source-level `disabledReason`** | A source that cannot run should say why | Fold into my existing state machine as a 5th state: `DISABLED(reason)` |
| P6 | **Concurrent fetch** | Mine is serial + `sleep`; theirs is parallel | Use a bounded thread pool. ⛔ **Keep per-company state — concurrency must not reintroduce the swallow.** |

**Deliberately NOT ported:** `Promise.allSettled`-swallow (the bug) · Adzuna/USAJobs (need creds,
disabled anyway) · the MCP wrapper · `minSeniority`-only semantics · their `matchesText`
substring matcher (false-positives on "ai" → *maintain*, *chairman*).

## 4. Keep from mine (non-negotiable — this is the spine)

4-state machine per company (`OK`/`EMPTY`/`NOT_FOUND`/`ERROR`) + the "not checked ≠ no jobs"
warning · tri-state remote with `unknown` counted separately · `meta.total` truncation check ·
`first_published` over `updated_at` + `date_basis` carried · per-reason drop accounting ·
refuses a typo'd `--only` · exit codes (0 clean / 1 holes / **2 if a control stops failing**).

## 5. TTL cache — a real decision, not a port

Theirs caches in-memory, which is worthless for a short-lived CLI process (dies every run).

**Recommend: on-disk cache** at `~/.cache/job-scout/<sha256(url)>.json`, default TTL 6h,
`--no-cache` to bypass. Politeness toward keyless public endpoints, and makes iterating on
filters free. ⚠️ **A cache is a lie-generator if it is invisible** — every run must print
`fetched N / cached M (oldest Xh)`, and a cached `NOT_FOUND` must never be silently re-served
as fresh truth.

## 6. Scope boundaries — what this will NOT do

- ⛔ **No auto-apply, no scraping of boards that 403** (WWR/RemoteAI/RemoteRocketship). Keyless
  public APIs only.
- ⛔ **No company discovery.** The registry stays hand-curated. **This remains the weakest part
  of the design and the honest limit of the whole tool** — the ATS APIs are per-company, so
  coverage is exactly as good as the list. Discovery is a separate problem; pretending otherwise
  would be the "lying about what it can do" failure named in the script's own docstring.
- ⛔ Nothing personal in the code or comments (see §8).

## 7. Verification plan — controls shipped INSIDE the artifact (B1)

Not a test run afterward. Permanent fixtures, so every future run self-tests:

| Control | Guards |
|---|---|
| `Brex` known-bad registry row (exists) | the `NOT_FOUND` path; exit 2 if it ever stops failing |
| **Seniority fixture** — table of known titles → expected rung, asserted at startup | the ladder silently degrading |
| **HN recency assert** — resolved threads must be within N months | ⭐ exactly the bug that broke theirs (2020 thread as current) |
| **Synthetic `meta.total` mismatch** | the truncation detector itself |
| `--only` typo probe | the zero-scan guard |

## 8. ⚠️ Before any public push

Keep working notes and any personal search context OUT of the repo. This project keeps its
build-state file local and publishes only the tool, the design rationale and the registry.
**Publishing history is a one-way door** — a scrub after the fact does not unpublish.

## 9. Decisions taken

1. **Form factor** — script+skill (recommended) or MCP?
2. **Repo visibility** — private now (recommended) or public immediately?
3. **Persistence** — should it track "what's new since last run"? Neither build has it; it is the
   difference between a search tool and a monitor. Adds a state file. **Not in v1.**
4. **Old MCP disposal** — unregister from `.claude.json` and leave `~/mcp-servers/job-scout-mcp/`
   on disk (archive-first), or remove the directory too? **Recommend: unregister only.**
