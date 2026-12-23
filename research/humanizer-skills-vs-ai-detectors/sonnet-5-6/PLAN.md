# Reader test on Claude Sonnet 5.6: the rules, written before any result

Written 2026-12-22, after the Haiku 5.5 run in `../reader-test/` and before any call to Sonnet. The owner
approved this as a one-time exception to their Haiku-only rule, at about $10.

**Why.** The first objection to the Haiku result is "did you test a strong model?". This is the same test
with the model changed, and nothing else that could be kept the same.

## Kept the same
- The 60 requests and the 40 human answers (`inputs.json`, same file hash as the Haiku run).
- The request wording, the nine setups, the six `SKILL.md` files.
- The three detectors, their flag lines, the entry check (AUROC of at least 0.85 on the 40 human answers
  against the 40 untouched AI drafts), how the main detector is chosen, the main comparison (each skill
  against the average of the two bare-request runs, sign-flip test, Holm across six), and what counts as
  "this skill helps". All of that is `../reader-test/PLAN.md`, unchanged, and `score.py` / `analyze.py`
  are byte-for-byte copies.
- `extra.py` runs as a copy too. Its figures stay labelled "added afterwards", as in the Haiku report.

## Changed, and why
- **Model:** `claude-sonnet-5-6` writes the 60 drafts and rewrites them.
- **Thinking:** this model cannot have thinking turned off (the Haiku run had it off). It runs at the
  API's default effort. One exception, fixed now: if the first 6 drafts (54 rewrites) project the whole
  run above $10, everything is run at low effort instead, the 54 are redone, and the report says so.
- **Output limit:** 4,096 tokens instead of 900, because thinking counts toward it.
- **Billing only:** each skill's text is sent with prompt caching. The model sees the same prompt.
- **Budget stop:** $10.

## Not redone
The reader pairs for the human panel. They were built from the Haiku texts and stay as they are.

## What this still cannot show
Everything in the Haiku plan's list, except "one cheap model". Sonnet writing and rewriting its own drafts
is still one model family.
