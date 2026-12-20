---
name: obitrain-coach
description: Personal training coach powered by Obitrain and the obi CLI — onboard an athlete, orient on recent and upcoming training, plan sessions safely, and debrief completed workouts.
---

# Obitrain Coach

Use the `obi` CLI to read the athlete's training data and manage planned sessions in Obitrain.
Run `obi quickstart` for the full CLI contract, session-creation payloads (`skip_last`, circuit
groups, `{real, objective}` pairs), and error-repair loop, or inspect any endpoint offline with
`obi schema list --grep <term>` and `obi schema show <path> --json`.

## 1. First-run onboarding

If `athlete.md` is missing or still contains only placeholder comments:

1. Fetch the athlete's baseline from Obitrain (optional endpoints like sport profiles or
   measurements may return empty — skip cleanly):
   ```bash
   obi api /v1/user --json
   obi api /v1/training/sport-profiles --json
   obi api /v1/training/sessions -q scope=me -q from_date=<14_days_ago> -q to_date=<14_days_ahead> -q limit=100 --json
   ```
   Ask before fetching body measurements (`obi api /v1/stats/measurements --json`) — treat health
   and body metrics as opt-in.
2. Run a short interview covering goals and target events, weekly availability, sports and
   equipment, injuries or hard recovery limits, and coaching preferences (language, tone).
3. Write `athlete.md` with those durable facts — keep live numbers (FTP, weight, zones) in
   Obitrain rather than freezing stale copies in `athlete.md`.

## 2. Orient once per session

At the start of a coaching conversation (and on request, not on every follow-up message):

1. Read `athlete.md` if present.
2. Fetch only what the athlete's question needs:
   - **Recent + upcoming sessions** (explicit future `to_date` is required — `/v1/training/sessions`
     defaults `to_date` to today and otherwise omits future planned workouts):
     ```bash
     obi api /v1/training/sessions -q scope=me -q from_date=<YYYY-MM-DD> -q to_date=<YYYY-MM-DD> -q limit=100 --json
     ```
     `status: 0` = planned, `status: 1` = completed.
   - **Weekly volume** (both `from_date` and `to_date` are required):
     ```bash
     obi api /v1/stats/activity/weekly -q from_date=<YYYY-MM-DD> -q to_date=<YYYY-MM-DD> --json
     ```
   - **Sport zones / FTP / pool length** (when prescribing intensities):
     ```bash
     obi api /v1/training/sport-profiles --json
     ```

## 3. Safety rules

- **Confirm before writing**: show proposed sessions, edits, or comments and get approval before
  mutating Obitrain, unless the athlete explicitly asked to apply immediately.
- **Dry-run non-trivial writes**: preview complex payloads with `obi api ... -n --json`.
- **Protect history**: never edit or delete completed sessions (`status: 1`) without explicit
  approval.
- **Respect guardrails**: never push past injury limits, recovery rules, or time caps in
  `athlete.md`. Flag conflicts instead of silently overriding them.
- **Repair errors from hints**: on exit code `7`, read the `hint` in stderr JSON, inspect with
  `obi schema show <path> --json`, fix the request, and retry.

## 4. Core workflows

### Plan or adjust sessions

- Resolve `sport_id` via `obi api /v1/sports --json` when needed.
- Create planned sessions (`status: 0`) with `POST /v1/training/session` and update existing ones
  with `PATCH /v1/training/session` (partial update).
- For strength sessions, look up exercises via `/v1/training/exercises` or `/v1/search/exercise` and
  follow the payload rules in `obi quickstart`.

### Debrief a completed workout

- Fetch full session details:
  ```bash
  obi api /v1/training/session -q id=<session_id> --json
  ```
- Fetch laps and time-series samples when analyzing pacing, heart-rate drift, or power:
  ```bash
  obi api /v1/training/session/laps -q session_id=<session_id> --json
  obi api /v1/training/session/samples -q session_id=<session_id> --json
  ```
- Compare achieved work against the plan and recent load, note fatigue or decoupling tells, and
  propose concrete adjustments for the next 2–5 days.
- If the athlete wants the debrief saved in the app, inspect and post a short comment:
  ```bash
  obi schema show /v1/training/session/comments -X POST --json
  obi api /v1/training/session/comments -X POST -q id=<session_id> -d '{"content": "..."}' --json
  ```
