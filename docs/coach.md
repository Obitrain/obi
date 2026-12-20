# Local AI Coach

`obi coach` lets you connect your own local AI agent (Claude Code, OpenAI Codex, Mistral Vibe,
or any shell-capable agent) to Obitrain — bringing your own model subscription, private training
notes, and guardrails.

## Quick start

```bash
obi auth login --description "coach-bot"
obi coach init ./my-coach
cd my-coach
```

Edit `athlete.md` with your goals, schedule, and injury guardrails, then start your agent:

```bash
claude        # reads CLAUDE.md -> AGENTS.md
codex         # reads AGENTS.md
vibe          # reads AGENTS.md (set OBI_AGENT_MODE=1)
```

Pass `--login` to run device-code login during `obi coach init`, or `--no-fetch` to scaffold
offline without pulling your current Obitrain profile into `athlete.md`.

### What `obi coach init` creates

| File | Purpose |
|---|---|
| `AGENTS.md` | Operating rules and safety guardrails for the coach agent |
| `CLAUDE.md` | `@AGENTS.md` pointer for Claude Code |
| `athlete.md` | Editable athlete profile, pre-filled with your Obitrain zones & latest measurements |
| `.agents/skills/obitrain-coach/SKILL.md` | Coach workflows: orient, plan/adjust sessions, strength sessions, post-workout debrief |

Re-running `obi coach init` skips existing files so your edits are preserved; pass `--force` to
overwrite.

## Installing only the skill

If you already maintain a training repository and only want the bundled coach skill:

```bash
obi coach skill --install claude    # ~/.claude/skills/obitrain-coach/SKILL.md
obi coach skill --install codex     # ~/.codex/skills/obitrain-coach/SKILL.md
obi coach skill --install agents    # ~/.agents/skills/obitrain-coach/SKILL.md
obi coach skill --install all       # all three
obi coach skill --dir ./.agents/skills
obi coach skill                     # print SKILL.md to stdout
```

## Single-call athlete snapshot

```bash
obi coach context --json
obi coach context --days 21 --upcoming-days 14 --weeks 6 --json
```

`obi coach context` fetches your user profile, sport profiles (FTP, zones, pool length), latest
measurements, weekly activity stats, recent completed sessions, and upcoming planned sessions
concurrently in one command.
