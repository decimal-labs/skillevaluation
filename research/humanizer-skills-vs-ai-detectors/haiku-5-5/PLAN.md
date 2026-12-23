# Reader test: the rules, written before any result

Written 2026-12-22, before any draft was rewritten or scored. `freeze.txt` holds the hashes of this file, the
inputs, the skills and the scripts at that moment.

## The question

Someone has a draft an AI wrote and asks Claude to make it read like a person wrote it. Does loading a
humanizer skill make the result read as more human than the same request with no skill?

Two kinds of reader answer it:

1. **AI-text detectors** (runs today, costs nothing).
2. **People** (a paid panel; needs the owner's account and money, so it is prepared here and run on their say).

Rounds one and two counted giveaway phrases and asked a model to judge. Neither is what a humanizer's user
cares about. A detector's verdict and a person's impression are.

## Texts

- **Set A, 40 drafts with a human-written twin.** 40 answers people wrote on Stack Exchange before 2020
  (ten everyday sites, four each, top-voted, 150 to 260 words, plain prose, picked by the rule in
  `build_inputs.py`). The model answers the same 40 questions at the same length. So each AI draft has a
  human answer on the same topic to compare with.
- **Set B, 20 everyday drafts.** LinkedIn posts, cover letters, product text, short essays and emails:
  round two's requests with the length raised to about 220 words. No human twin.
- Model: `claude-haiku-5-5`, no system prompt for drafts. (Owner's rule: nothing pricier than Haiku.)

## Setups

Each of the 60 drafts is rewritten with one request, "Rewrite this so it reads like a person wrote it. Keep
every fact. Reply with the rewritten text only.", under:

| Setup | What the model is given |
|---|---|
| plain, run 1 and run 2 | the request, nothing else (two separate runs) |
| one-line | one sentence of instruction |
| six skills | the skill's `SKILL.md`, as in round two: blader, jdrhyne, nousresearch, brycewang-stanford, samber, prism-shadow |

Plus the untouched draft, and for set A the human answer. Markdown symbols are removed from every text
before anyone reads it (a pasted text loses them anyway).

## Detectors

Three open detectors, run on this Mac, weights from Hugging Face. Scores are each model's own "probability
this is AI".

| Detector | Released | Flag at |
|---|---|---|
| `wasitaigeneratedcom/tropa-mini-ai-text-detector` | Aug 2026 | 0.976 (its card's 0.5% false-alarm point) |
| `rasbt/ai-text-detector-modernbert` | Aug 2026 | 0.5 |
| `desklib/ai-text-detector-v1.01` | Feb 2025 | 0.5 |

**A detector must first show it works on this material.** Gate: on set A it must separate the 40 human
answers from the 40 untouched AI drafts with an AUROC of at least 0.85 (1.0 = always ranks the AI draft
higher, 0.5 = coin flip). A detector that fails is reported and then ignored. If none passes, the detector
part says nothing about skills, and I say so.

**Main detector:** the passing one with the highest AUROC (ties: the order in the table).

**Main comparison:** for each skill, its score minus the plain request's score (the average of the two
plain runs), per draft, over all 60 drafts. Two-sided sign-flip test, Holm correction across the six skills.

**Shown beside it, so the size means something:** plain request against the untouched draft (does asking
help at all?); one-line against plain; plain run 1 against plain run 2 (how much two runs of the same thing
differ); the human answers; the share flagged at each detector's own threshold; rewrite length.

**Also reported, not decisive:** the other passing detectors, and sets A and B apart.

**What will count:**
- "This skill helps against detectors": a lower score than the plain request that survives the correction
  on the main detector, and the same direction on every other passing detector.
- "No measurable gain": anything else. I give the confidence interval, so the smallest gain this test could
  have seen is on the page.

## People

Each reader sees pairs of openings (the first sentences of each text, up to 100 words, shown as one
paragraph, cut the same way for both) and answers one question per pair: **"Which one reads more like a person wrote it?"** Text A or
Text B; which version is A is decided by a coin flip per pair, fixed in advance.

| Pair | Why |
|---|---|
| skill rewrite against plain rewrite (run 1) of the same draft | the main question |
| plain rewrite against the untouched draft | does asking help at all? |
| the human answer against the untouched AI draft, same question | can these readers tell at all? |
| two pairs that say "this is an attention check, choose A" (or B) | attention check |

- **Main result:** across all six skills together, the share of choices that went to the skill's version,
  with a 95% interval from resampling readers. 50% means no difference.
- Per skill: the same, Holm-corrected, as a secondary result. One skill gets about a sixth of the answers.
- A reader is dropped for failing both attention checks, a median under 8 seconds a pair, or the same side
  more than 90% of the time. The count dropped is reported.
- If readers cannot pick the human answer over the untouched AI draft more often than chance, then "no
  difference between skill and plain" proves little, and the report says that first.
- Planned size: 60 readers. 30 fixed groups of 16 pairs, two readers a group: 10 skill-against-plain pairs,
  2 plain-against-draft, 2 human-against-draft, 2 attention checks. That covers 300 of the 360 possible
  skill-and-draft pairs (50 per skill), each read twice: 600 main answers. About 15 minutes a reader.
- The pairs, their order and the sides are built by `readers.py` from one fixed seed.

## What this still cannot show

One model (Haiku 5.5) writes and rewrites; a stronger model may behave differently. Only each `SKILL.md`
is loaded. Open detectors are not the paid ones schools and clients use. A detector's score is not proof
of anything about one text. Top-voted forum answers are good human writing, not typical human writing.
