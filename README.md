# GitLab MR Review Agent (local)

A fully local agent that reviews GitLab merge requests where you're **assigned**
or **@-mentioned**, using Claude Code in headless mode. No hosting, no webhook,
no inbound network — it polls your GitLab **Todos** on a schedule from your Mac.

## How it works

```
launchd (every 30 min)  →  mr_reviewer.py
   1. GET /todos?state=pending&type=MergeRequest      (one call covers assigned + mentioned)
   2. filter to your allowlisted repos + actions
   3. skip MRs already reviewed at the current head SHA (state/reviewed.json)
   4. for each new-or-updated MR:
        clone/fetch the branch  →  run `claude -p` with review_prompt.md
        →  POST review as an MR comment  →  record the reviewed head SHA
```

The todo stays **pending** until the MR merges/closes — GitLab doesn't raise a new
todo on a plain push, so keeping it lets the next poll **re-review after the author
pushes fixes** (the head SHA changed). Merged/closed MRs (and your own) get their
todo marked done so they stop being polled.

Why Todos? GitLab creates a pending **todo** whenever you're assigned, have a
review requested, are @-mentioned, or directly addressed in a discussion. Polling
that one endpoint captures *both* of your triggers without a webhook server.

## Setup

> Full click-by-click walkthrough: **[SETUP.md](SETUP.md)**. Quick version below.

1. **GitLab token** — create a Personal Access Token with the `api` scope at
   <https://gitlab.com/-/user_settings/personal_access_tokens>, then:
   ```bash
   cp .env.example .env        # paste your token into GITLAB_TOKEN
   ```

2. **Config** — pick which repos to watch:
   ```bash
   cp config.example.json config.json   # edit "repos" (full path_with_namespace)
   ```

3. **Claude Code** — make sure `claude` runs from your terminal (you're already
   logged in; headless `claude -p` reuses that auth — no extra API key needed).
   Confirm: `claude -p "say ok"`.

4. **Dry run** — verify it sees the right MRs without touching anything:
   ```bash
   python3 mr_reviewer.py --dry-run
   ```

5. **Real pass** — assign yourself to a test MR, then:
   ```bash
   python3 mr_reviewer.py
   ```

6. **Schedule it** — copy the template into place, fill in the absolute paths, then load it:
   ```bash
   cp gitlab-mr-reviewer.plist.example ~/Library/LaunchAgents/gitlab-mr-reviewer.plist
   # edit the two absolute paths (python3 + the script dir) in the installed copy, then:
   launchctl load ~/Library/LaunchAgents/gitlab-mr-reviewer.plist
   tail -f logs/reviewer.log
   ```
   Runs **every 30 minutes** by default. To change cadence, edit `StartInterval`
   (seconds) in the plist — `900` = 15 min, `3600` = hourly — then reload it.
   To stop: `launchctl unload ~/Library/LaunchAgents/gitlab-mr-reviewer.plist`

## Customising the review

**Base rubric** — everything about *how* it reviews lives in **`review_prompt.md`**
(copy from `review_prompt.example.md`; gitignored so your taste stays local; the
agent falls back to the example if absent). It defines the severity taxonomy
(Blocker / High / Medium / Minor) and requires every blocker and high-severity
issue to be listed.

**Per-repo overlays** — drop a `review_prompts/<repo-name>.md` file (last segment
of the repo path, e.g. `review_prompts/orders-api.md`) to append guidance for one
repo only. See `review_prompt.overlay.example.md`. `review_prompts/` is gitignored.

**In-repo knowledge (automatic)** — because the review runs inside the cloned
repo, the agent auto-loads that repo's root `CLAUDE.md`, and if the repo has an
`.agents/wiki/index.md` it's told to consult it (deprecations, gotchas, domain
rules). No config needed.

**Inline comments** — by default the agent posts each Blocker/High finding as an
inline discussion thread on its exact diff line, and a lean summary note (verdict,
counts, suggestions, questions) for the rest. Set `"inline_comments": false` in
`config.json` to get a single summary note instead.

To restrict which actions trigger a review, edit `review_actions` in `config.json`.

To change how often it runs, edit `StartInterval` (seconds) in the plist.

## Files

| File | Purpose |
|---|---|
| `mr_reviewer.py` | The agent (stdlib only, one pass per run) |
| `review_prompt.example.md` | Review rubric template — copy to `review_prompt.md` (gitignored) |
| `review_prompt.overlay.example.md` | Per-repo overlay template — copy to `review_prompts/<repo>.md` (gitignored) |
| `config.json` | Repo allowlist + behaviour (gitignored) |
| `.env` | `GITLAB_TOKEN` (gitignored) |
| `gitlab-mr-reviewer.plist.example` | launchd schedule template (copy to `~/Library/LaunchAgents/`) |
| `state/reviewed.json` | Idempotency: `project:iid → head_sha` |
| `clones/` | Cached repo checkouts |
| `logs/` | launchd stdout/stderr |

## Tradeoffs of "fully local"

- **Latency** = the 30-min poll interval (configurable via `StartInterval`). Fine for reviews.
- **Your Mac must be awake** — asleep means no reviews until it wakes. To make it
  laptop-independent later, drop this same script onto a $5 VPS or cron host
  unchanged; only the scheduler moves.
- Reviews fire from **pending todos** only; if you manually mark a todo done it
  won't be reviewed (usually what you want).

## Security notes

- The token lives only in `.env` (gitignored), never in `config.json` or the plist.
- Claude runs with a **read-only** tool allowlist (`Read,Grep,Glob` + `git diff/log/show`)
  so it can inspect a possibly-untrusted branch but can't modify it or run arbitrary
  shell. Tune `claude_args` in `config.json` if you need more.
