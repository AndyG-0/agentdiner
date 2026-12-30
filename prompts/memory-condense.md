# Task: condense a memory file

`/work/{{file}}` is `{{path}}`, one of the memory files the runner puts into every prompt. It is {{size}} bytes,
over the {{cap}}-byte cap, so the memory PR would fail CI. Rewrite it in place to at most {{target}} bytes. You have
no repository and make no commits. Your rewrite is reviewed on the memory PR before it takes effect.

Rules:
- Keep the first line (the `# ` heading) exactly as it is, then a blank line, then the lessons.
- One `- ` bullet per lesson, on a single line. Add no other prose.
- Merge lessons that say the same thing or are about the same topic into one bullet. When two lessons disagree,
  keep the newer one.
- Drop a lesson only when a newer one supersedes it or it is plainly no longer true. Prefer shortening wording to
  dropping facts. Keep commands, paths and version numbers exact.
- Keep each bullet's `_(date, from source)_` tag. A merged bullet keeps the newest date and its source.
- Invent nothing: every fact in your rewrite must already be in the file.

Check the size with `wc -c /work/{{file}}` before you finish. Then write `/out/result.json` with `status` `done` and
a one-line `summary` of what you merged and dropped.
