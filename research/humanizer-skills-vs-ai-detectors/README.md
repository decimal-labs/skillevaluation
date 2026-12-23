# Humanizer skills against AI-text detectors: the data

The files behind [*Six humanizer skills against AI-text detectors, on two Claude models*](https://docs.decimal.ai/research/humanizer-skills-vs-ai-detectors).

A Claude model wrote 60 drafts and rewrote each one nine ways with the same request ("Rewrite this
so it reads like a person wrote it…"): the request alone (twice), the request plus one sentence of
instruction, and the request with each of six humanizer skills loaded. Three open AI-text detectors
scored every text. The whole thing ran twice, once on Claude Haiku 5.5 and once on Claude Sonnet 5.6.

Recompute every figure on that page from the shipped scores:

```bash
pip install numpy
python3 haiku-5-5/analyze.py && python3 haiku-5-5/extra.py
python3 sonnet-5-6/analyze.py && python3 sonnet-5-6/extra.py
git status --short
```

Each script rewrites `results.json` or `extra.json` in its folder. With numpy 2.5.5 they come out
byte for byte as shipped, so the last line prints nothing. The intervals and p-values use a fixed
seed; a numpy that draws random numbers differently could move their last digits.

## Files

One folder per model, `haiku-5-5/` and `sonnet-5-6/`, each with:

| file | what it is |
| --- | --- |
| `PLAN.md` | the rules, written before any rewrite was scored. The Sonnet plan says what was kept the same and what had to change |
| `freeze.txt` | SHA-256 hashes of the plan, inputs, skills and scripts, taken at that moment |
| `texts.json` | 640 rows: the 60 AI drafts (`setup` = `draft`), the 540 rewrites, and the 40 human answers with their text left out. `words` is the word count the analysis uses |
| `scores.json` | each detector's score for each of the 640 texts (`tropa`, `modernbert`, `desklib`; higher means more AI-like) |
| `results.json` | the planned analysis, as `analyze.py` wrote it |
| `extra.json` | figures added after seeing the results, as `extra.py` wrote it. The page labels each one "added afterwards" |
| `analyze.py`, `extra.py` | the two scripts above. They read `texts.json` and `scores.json` and need only numpy |
| `run.py` | wrote the drafts and rewrites through the Claude API |
| `score.py` | ran the three detectors from local weights |
| `build_inputs.py` | chose the 40 Stack Exchange answers by a fixed rule, and holds the 20 everyday requests |

Beside the two folders:

| file | what it is |
| --- | --- |
| `items.json` | the 60 requests. For the 40 forum items: the site, a link to the human answer, its licence and word count. For the 20 everyday items: the prompt |
| `skills.json` | the six skills: the registry address each was fetched from, its version, and the SHA-256 of the file used (the same hash as in `freeze.txt`) |

In `texts.json` and `scores.json` the setups are `human`, `draft`, `plain-1`, `plain-2` (the bare
request, two runs), `one-line`, and the six skills by label. Ids starting `A-` are the 40 forum
items; `B-` are the 20 everyday ones.

## Run another detector on the same texts

The page's first limit is that these are open detectors. `texts.json` has every AI text from both
runs, so any other detector can be run on exactly what ours read. Before scoring, we removed
Markdown symbols from each text; `texts.json` holds the texts after that step.

## What is not here, and why

- **The 40 human answers and the questions.** They are their authors' work on Stack Exchange, under
  Creative Commons licences that ask for the author to be credited. `items.json` links each answer
  instead of copying it. `build_inputs.py` is the rule that chose them; run today it may choose
  differently, because votes change.
- **The six skills' text.** It belongs to the skills' authors. `skills.json` says where each one
  is and gives a hash, so you can check you have the same file.
- **`inputs.json`, `skills/` and (for the Haiku run) `readers.py`,** which `freeze.txt` names. The
  first two are covered above. `readers.py` builds the pairs for a reader panel that the Haiku plan
  describes and that has not been run.
- **The per-call log.** The Haiku run cost $0.43 in model calls and the Sonnet run $4.02.

## What differs from the frozen files

`PLAN.md`, `build_inputs.py`, `score.py` and `analyze.py` are byte for byte the files hashed in
`freeze.txt`. `extra.py` was written after the Haiku results; the Sonnet run froze it before its
first call. `run.py` differs in one place: here it reads the API key from the `ANTHROPIC_API_KEY`
environment variable, and as run it read it from a file on our machine. So its hash does not match
`freeze.txt`.

## Reading the plans

The plans were written for our own use and are shipped unedited. "The owner" is DecimalAI's
founder, who set a cost limit. "Rounds one and two" were smaller, earlier tries that counted
giveaway phrases and used a model as judge; nothing on the page comes from them. The "People"
section of the Haiku plan describes the reader panel, which has not been run.

Everything in this folder is under the same Apache 2.0 licence as this repository.
