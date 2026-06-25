# Setup — step by step

Follow these in order. Everything runs from the project folder (wherever you
cloned this repo). Estimated time: ~10 minutes.

---

## Prerequisites (verify first)

Run these three checks. All must succeed before continuing.

```bash
# 1. Claude Code is installed and logged in (should print "ok")
claude -p "say ok"

# 2. git is available
git --version

# 3. python3 is available (3.9+)
python3 --version
```

If `claude -p` asks you to log in, run `claude` once interactively and sign in,
then retry. No Anthropic API key is needed — the agent reuses this login.

---

## Step 1 — Create a GitLab access token

1. Open <https://gitlab.com/-/user_settings/personal_access_tokens>
2. **Add new token**:
   - Name: `mr-reviewer`
   - Expiration: your choice (e.g. 1 year)
   - Scopes: tick **`api`** (this single scope covers reading todos/MRs and posting comments)
3. **Create**, then copy the `glpat-...` value (you won't see it again).

---

## Step 2 — Save the token locally

```bash
cd ~/gitlab-mr-reviewer   # wherever you cloned it
cp .env.example .env
```

Open `.env` and replace the placeholder with your real token:

```
GITLAB_TOKEN=glpat-your-real-token-here
```

`.env` is gitignored — it will never be committed.

---

## Step 3 — Choose which repos to watch

```bash
cp config.example.json config.json
```

Open `config.json` and edit the `"repos"` list. Use each repo's **full path**
(the part after `gitlab.com/` in its URL), for example:

```json
"repos": [
  "your-group/your-repo",
  "your-group/subgroup/another-repo"
]
```

Tip: to find the exact path, open the repo on GitLab — it's the URL minus
`https://gitlab.com/` and any trailing `/-/...`.

Other options in `config.json` you can leave as-is for now:
- `skip_own_mrs: true` — don't review MRs you authored.
- `review_actions` — which events trigger a review. Drop `"mentioned"` if you only
  want explicit assignments.

---

## Step 4 — Dry run (no changes made)

This confirms the token works and the agent finds the right MRs, without cloning,
reviewing, or commenting on anything.

```bash
python3 mr_reviewer.py --dry-run
```

Expected output looks like:

```
[...] Polling todos as @your-username | repos=2 | dry_run=True
[...] 3 pending MR todos, 1 match repos+actions
[...]   your-group/your-repo!42: reviewing (assigned) @ 1a2b3c4d
[...]     [dry-run] would clone, run claude, post comment, mark done
[...] Pass complete.
```

If you see `0 match repos+actions`, either you have no pending todos, or the repo
paths in `config.json` don't match. To create a test todo: open an MR in a watched
repo and **assign yourself** (or have someone @-mention you).

Troubleshooting:
- `GITLAB_TOKEN is not set` → check Step 2.
- HTTP 401 → token is wrong or expired.
- HTTP 403 on a write → token authenticates but lacks write access (you created a
  `read_api` token instead of **`api`**). Recreate it with the `api` scope.
- `config.json not found` warning → check Step 3.

---

## Step 5 — One real review

With a pending todo on a watched MR (assign yourself to a small test MR):

```bash
python3 mr_reviewer.py
```

This will clone the repo (first time only), run Claude on the diff, **post a real
comment** on the MR, and mark the todo done. Go check the MR on GitLab.

Not happy with the review style? Copy the template and edit it
(`cp review_prompt.example.md review_prompt.md`), then run again on a new MR
(it won't re-review the same MR at the same commit — bump the MR or pick another).

---

## Step 6 — Run it automatically (every 30 minutes)

1. Copy the template into place, then fill in the absolute paths in the installed
   copy — replace `/ABSOLUTE/PATH/TO/gitlab-mr-reviewer` with this folder and
   confirm the `python3` path.

2. Install and start it:

```bash
cp gitlab-mr-reviewer.plist.example ~/Library/LaunchAgents/gitlab-mr-reviewer.plist
# edit the paths in the installed copy, then:
launchctl load ~/Library/LaunchAgents/gitlab-mr-reviewer.plist
```

3. Watch it work:

```bash
tail -f logs/reviewer.log
```

It now runs a pass every 30 minutes whenever your Mac is awake.

**Change the frequency:** edit `StartInterval` (in seconds) in the installed plist
— e.g. `900` = 15 min, `1800` = 30 min (default), `3600` = hourly — then reload it
(see *Managing the schedule* below).

### Managing the schedule

```bash
# stop / disable
launchctl unload ~/Library/LaunchAgents/gitlab-mr-reviewer.plist

# restart after editing config, the rubric, or the schedule
launchctl unload ~/Library/LaunchAgents/gitlab-mr-reviewer.plist
launchctl load   ~/Library/LaunchAgents/gitlab-mr-reviewer.plist

# check it's loaded
launchctl list | grep mr-reviewer
```

---

## Done

| Want to... | Do this |
|---|---|
| Change *how* it reviews | Edit `review_prompt.md` (copy from `review_prompt.example.md`) |
| Add/remove repos | Edit `config.json` → restart launchd job |
| Change how often it runs | Edit `StartInterval` in the plist → reload launchd job |
| Stop reviews temporarily | `launchctl unload ...` |
| See what happened | `tail -f logs/reviewer.log` |
| Re-review an MR | Push a new commit to it (state tracks head SHA) |

Notes:
- Your Mac must be awake for a scheduled pass to fire.
- The first run for each repo clones it into `clones/` (cached afterward).
- If the token expires, create a new one and update `.env`.
