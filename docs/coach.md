# Local AI Coach

Connect your own local AI agent (Claude Code, OpenAI Codex, Mistral Vibe, or any shell-capable
agent) to Obitrain — bringing your own model subscription, private notes, and guardrails.

## Quick start

```bash
obi auth login --description "coach-bot"
obi init ./my-coach
cd my-coach
```

Launch your agent (`claude`, `codex`, or `vibe`) inside `my-coach`. On the first run, the agent
reads `AGENTS.md`, fetches your Obitrain profile via `obi api`, interviews you on your goals,
schedule, and injury guardrails, and writes `athlete.md`.

### What `obi init` creates

| File | Purpose | Overwritten by `--force`? |
|---|---|---|
| `AGENTS.md` | Entry point and safety guardrails (read by Claude Code, Codex, Vibe) | Yes |
| `.agents/skills/obitrain-coach/SKILL.md` | Onboarding interview, orient recipes, planning & debrief workflows | Yes |
| `athlete.md` | Your goals, schedule, equipment, and injury guardrails | **Never** |

Re-run `obi init ./my-coach --force` after upgrading `obi` to refresh the managed templates without
touching your personal `athlete.md`.

## Installing only the skill

If you already maintain a training repository and only want the bundled coach skill:

```bash
obi skill list                                          # list bundled skills
obi skill show obitrain-coach                           # print SKILL.md to stdout
obi skill install obitrain-coach                        # -> ~/.agents/skills/obitrain-coach/SKILL.md
obi skill install obitrain-coach --target claude        # -> ~/.claude/skills/obitrain-coach/SKILL.md
obi skill install obitrain-coach --target codex         # -> ~/.codex/skills/obitrain-coach/SKILL.md
obi skill install obitrain-coach --target all           # all three
obi skill install obitrain-coach --dir ./.agents/skills # custom project directory
```

## Reacting to workouts automatically

Pair your coach workspace with `obi watch` (see [Events & watch](events.md)) to debrief synced or
completed workouts automatically — either continuously or from a cron/systemd timer with `--once`:

```bash
obi watch --once --exclude-agent -t session.synced -t session.completed \
  --exec 'claude -p "Debrief the workout event on stdin using the obitrain-coach skill"'
```

Pass `--exclude-agent` so comments or edits written by your coach via `obi` never trigger a loop.

## Privacy & safety notes

- **Model provider privacy:** running an agent locally still sends the Obitrain data it fetches
  (and `athlete.md`) to whichever remote LLM provider backs your agent. Body measurements are kept
  opt-in in the coach skill.
- **Keep `athlete.md` private:** avoid committing personal health or schedule notes to a public git
  repository.
- **Guardrails are advisory:** the "confirm before writing" and "never edit completed sessions"
  rules live in Markdown; your `obi` API token has write access to sessions. Revoke the token from
  the Obitrain app (**Account → API tokens**) at any time.
