# Events & Watch

`obi events` and `obi watch` let local agents and scripts react automatically to Obitrain training
events without exposing a public webhook URL or surviving firewall/NAT setup.

## Event types

| `event_type` | When it fires |
|---|---|
| `session.completed` | A manual workout is logged or a planned session is marked done (`status: 0 → 1`) |
| `session.synced` | A recent third-party workout (Polar, Garmin, Wahoo, Suunto, Apple/Samsung/Health Connect) is imported |
| `session.commented` | A comment is added to one of your sessions |
| `measurement.recorded` | A measurement entry is created or updated |

Events carry thin identifiers (`entity_id`, `payload.session_id`, `actor_kind`, `occurred_at`) so
your agent fetches only the details it needs via `obi api`.

## One-shot pull (`obi events`)

```bash
obi events --tail --json                                   # get current latest cursor
obi events --after 42 --exclude-agent --json               # pull new non-agent events
obi events --after 42 -t session.synced -t session.completed --json
```

## Continuous or cron watch (`obi watch`)

```bash
# Stream new events as JSONL (cursor persisted per profile in ~/.config/obi/cursors/<profile>.json)
obi watch --exclude-agent

# Trigger a local coach agent whenever a workout finishes or syncs
obi watch --exclude-agent -t session.synced -t session.completed \
  --exec 'claude -p "Debrief the workout event on stdin using the obitrain-coach skill"'

# Run from cron or a systemd timer instead of keeping a daemon alive
obi watch --once --exclude-agent -t session.synced \
  --exec 'claude -p "Debrief the synced workout on stdin"'
```

### Delivery guarantees

- **No history replay on first start:** with no saved cursor and no `--after`, `obi watch` anchors
  at `--tail` so connecting a watcher never replays old workouts.
- **At-least-once `--exec`:** the cursor advances only after `--exec` exits `0`. Non-zero exits are
  logged as JSON on stderr and retried with exponential backoff (or exit non-zero under `--once`).
- **Loop prevention:** pass `--exclude-agent` when your `--exec` command writes back to Obitrain
  (for example, posting a debrief comment) so your bot never re-triggers itself.
- **Environment variables passed to `--exec`:** `OBI_EVENT_ID`, `OBI_EVENT_TYPE`,
  `OBI_EVENT_ENTITY_TYPE`, `OBI_EVENT_ENTITY_ID` (full event JSON is passed on stdin).
