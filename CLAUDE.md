# CLAUDE.md — GitLab MR Review Agent

## Read this first

Before doing any work in this repo, read `README.md` for setup, usage, and
tradeoffs.

If a local `.claude/tasks/context_session_*.md` working doc exists (gitignored,
not in the public repo), read it for the full plan and decisions, and **update it**
so the next session inherits context.

## What this project is

A fully local agent that auto-reviews GitLab merge requests where you are
**assigned** or **@-mentioned**, using Claude Code in headless mode. No hosting,
no webhook: it polls the GitLab **Todos API** on a launchd schedule, runs
`claude -p` against the MR branch, and posts the review as an MR comment.

- Platform: gitlab.com, group, hand-selected repos.
- Trigger source: pending GitLab todos (`assigned` + `mentioned` in one poll).
- Auth: GitLab PAT in `.env`; Claude reuses the existing Claude Code login.
- Zero pip dependencies — Python stdlib only.

## Key files

| File | Purpose |
|---|---|
| `mr_reviewer.py` | The agent — one pass per invocation (launchd repeats it) |
| `review_prompt.example.md` | Review rubric template — copy to `review_prompt.md` (gitignored) to customise |
| `config.json` | Repo allowlist + behaviour (gitignored; copy from `config.example.json`) |
| `.env` | `GITLAB_TOKEN` (gitignored; copy from `.env.example`) |
| `gitlab-mr-reviewer.plist.example` | launchd schedule template, 30-min default (filled-in `.plist` gitignored) |
| `state/reviewed.json` | Idempotency: `project_id:iid → head_sha` |

## Conventions

- Keep `mr_reviewer.py` dependency-free (stdlib only).
- Secrets live only in `.env` — never in `config.json` or the plist.
- Claude runs with a read-only tool allowlist; don't widen it without reason.
- The review rubric is data, not code — behaviour tweaks go in `review_prompt.md`.
