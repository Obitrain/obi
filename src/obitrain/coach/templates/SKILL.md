---
name: obitrain-coach
description: Personal training coach powered by Obitrain and the obi CLI — orient on recent training, plan and adjust sessions safely, and debrief completed workouts.
---

# Obitrain Coach

Use the `obi` CLI to read the athlete's training data and manage planned sessions in Obitrain.
Run `obi quickstart` if you need the full CLI contract, or `obi schema list --grep <term>` /
`obi schema show <path> --json` to inspect any endpoint offline.

## 1. Orient before advising

At the start of a coaching turn:

1. Read `athlete.md` in the workspace (if present) for goals, schedule, equipment, injuries, and
   coaching preferences.
2. Pull the current Obitrain state in one call:

```bash
obi coach context --json
```

Pass `--days`, `--upcoming-days`, or `--weeks` if you need a wider window. Use `--json` (auto-enabled
in agent environments) and keep stdout/stderr separate.

## 2. Safety rules

- **Confirm before writing**: present proposed sessions, changes, or comments and get the athlete's
  approval before mutating Obitrain, unless they explicitly asked you to apply the change directly.
- **Dry-run non-trivial writes**: preview complex payloads with `obi api ... -n --json` first.
- **Protect history**: never edit or delete completed sessions (`status: 1`) unless explicitly asked.
- **Respect guardrails**: never push past injury limits, recovery rules, or schedule caps in
  `athlete.md`. Flag conflicts instead of silently overriding them.
- **Repair errors from hints**: on exit code `7`, read the `hint` in stderr JSON, inspect with
  `obi schema show <path> --json`, fix the payload, and retry.

## 3. Core workflows

### Plan or adjust a session

- Planned sessions use `status: 0`; completed sessions use `status: 1`.
- Resolve `sport_id` from `obi api /v1/sports --json` when needed.
- Create with `POST /v1/training/session` and update existing planned sessions with
  `PATCH /v1/training/session` (partial update; only sent fields change).
- Put cardio intervals and cues in `notes` alongside session metrics (`distance` in meters,
  `ts_start` ISO 8601, `tz`, `tags`).

### Build a strength session

- Look up catalog exercises via `/v1/training/exercises` or `/v1/search/exercise`.
- Express targets with `{"real": null, "objective": <value>}` pairs (`-1` means "to max").
- When using `skip_last` on a circuit group, send `"duplicate": false` with all rounds expanded
  explicitly (including trailing rest) so the mobile app renders the final round cleanly.

### Debrief a completed workout

- Fetch full session details: `obi api /v1/training/session -q id=<session_id> --json`.
- Pull pacing, heart-rate drift, or power structure when available:
  - `obi api /v1/training/session/laps -q id=<session_id> --json`
  - `obi api /v1/training/session/samples -q id=<session_id> --json`
- Compare achieved work against the planned session and recent weekly load, highlight key tells
  (compliance, decoupling, fatigue), and propose concrete adjustments for the next 2–5 days.
- If the athlete wants the debrief saved in the app, post a concise comment with
  `POST /v1/training/session/comments` (check its schema via `obi schema show /v1/training/session/comments -X POST --json`).
