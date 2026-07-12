# Per-Repo Overlay — EXAMPLE

Copy this to `review_prompts/<repo-name>.md`, where `<repo-name>` is the LAST
segment of the repo's GitLab path (after the final `/` in `path_with_namespace`).
Example: for `my-group/subgroup/orders-api`, the file is
`review_prompts/orders-api.md`.

When present, this file's contents are appended to the base rubric as
repo-specific guidance for that repo only. Repos without an overlay get the base
rubric plus their own in-repo `CLAUDE.md` / `.agents/wiki` (auto-detected).

Keep it short and repo-specific — the base rubric already covers general review.
Put things here that apply only to this repo, e.g.:

- Architecture rules unique to this service ("all PDF access goes through
  `PdfFinder`; never open files directly").
- Known deprecations to flag ("endpoints under `/legacy/*` are being removed —
  flag any new usage").
- Where this repo keeps domain knowledge ("check `.agents/wiki` gotchas before
  approving migration changes").
- Repo-specific test expectations.

`review_prompts/` is gitignored, so your tailored overlays stay local.
