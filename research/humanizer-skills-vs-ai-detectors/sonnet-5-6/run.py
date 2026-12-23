#!/usr/bin/env python3
"""Reader test on Claude Sonnet 5.6: the same 60 requests, setups, detectors and analysis as ../reader-test,
with the model changed. The model writes the 60 drafts and rewrites each under nine setups.

Run in order (with a Python that has the `anthropic` package):
    python -I -B run.py freeze      hash the plan, inputs, skills and scripts
    python -I -B run.py generate    60 drafts            -> drafts.jsonl
    python -I -B run.py pilot       the first 6 drafts x 9 setups, then a cost projection
    python -I -B run.py rewrite     60 x 9 rewrites      -> rewrites.jsonl
    python -I -B run.py texts       one flat list of every text to be scored or read -> texts.json
The API key is read from the ANTHROPIC_API_KEY environment variable, held in memory only, never printed
or written. (As run, it was read from a file on the machine; that is the only change in this public copy.)"""
import hashlib, json, re, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
KEY_VAR = "ANTHROPIC_API_KEY"
MODEL = "claude-sonnet-5-6"
# USD per million tokens, from the model's page on 2026-12-22: input, output, 5-minute cache write, cache read.
PRICE_IN, PRICE_OUT, PRICE_CACHE_WRITE, PRICE_CACHE_READ = 2.00, 10.00, 2.50, 0.10
BUDGET_USD = 10.00
WORKERS = 6
MAX_TOKENS = 4096        # this model always thinks first; thinking counts toward the limit and is billed as output
EFFORT_FILE = "effort.txt"  # "default" (the API default, medium) or "low"; fixed by the rule in PLAN.md before the full run
PILOT_DRAFTS = 6

ONE_LINE = "Rewrite the text in plain, natural language. Remove the patterns that make writing sound AI-generated."
SKILLS = ["blader-humanizer", "jdrhyne-humanizer", "nousresearch-humanizer",
          "brycewang-stanford-humanizer", "samber-humanizer-en-asd-ste100", "prism-shadow-humanizer"]
SKILL_PREFIX = "You have the following skill. Follow it for this request.\n\n"
REQUEST = "Rewrite this so it reads like a person wrote it. Keep every fact. Reply with the rewritten text only."
SETUPS = ["plain-1", "plain-2", "one-line"] + SKILLS
FROZEN = ["PLAN.md", "inputs.json", "build_inputs.py", "run.py", "score.py", "analyze.py", "extra.py"] + \
         [f"skills/{s}.md" for s in SKILLS]

_lock = threading.Lock()
_KEY = {}


def read_jsonl(n):
    p = HERE / n
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def append(n, row):
    with _lock, open(HERE / n, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def make_client():
    import anthropic, os
    key = os.environ.get(KEY_VAR)
    if not key: raise SystemExit(f"{KEY_VAR} not found")
    _KEY["k"] = key
    return anthropic.Anthropic(api_key=key, base_url="https://api.anthropic.com", max_retries=8, timeout=300.0)


def scrub(m):
    m = str(m)
    if _KEY.get("k"): m = m.replace(_KEY["k"], "[KEY]")
    return re.sub(r"sk-ant-[A-Za-z0-9_\-]+", "[KEY]", m)


def cost_of(r):
    return (r["input_tokens"] * PRICE_IN + r["output_tokens"] * PRICE_OUT
            + r.get("cache_write_tokens", 0) * PRICE_CACHE_WRITE + r.get("cache_read_tokens", 0) * PRICE_CACHE_READ) / 1e6


class Ledger:
    def __init__(self): self.total = sum(cost_of(r) for r in read_jsonl("calls.jsonl"))
    def check(self):
        if self.total > BUDGET_USD - 0.05: raise SystemExit(f"budget stop at ${self.total:.4f}")
    def add(self, phase, tag, resp):
        u = resp.usage
        row = {"phase": phase, "tag": tag, "message_id": resp.id, "model": resp.model, "stop_reason": resp.stop_reason,
               "input_tokens": u.input_tokens or 0, "output_tokens": u.output_tokens or 0,
               "cache_write_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
               "cache_read_tokens": getattr(u, "cache_read_input_tokens", 0) or 0}
        with _lock: self.total += cost_of(row)
        append("calls.jsonl", row)


def call(client, ledger, phase, tag, content, system=None):
    ledger.check()
    kw = dict(model=MODEL, max_tokens=MAX_TOKENS, messages=[{"role": "user", "content": content}])
    if effort() == "low": kw["output_config"] = {"effort": "low"}
    # The skill text is the same for all 60 drafts, so it is cached: billing only, the model sees the same prompt.
    if system: kw["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    resp = client.messages.create(**kw)
    ledger.add(phase, tag, resp)
    return resp, "".join(b.text for b in resp.content if b.type == "text")


def effort():
    p = HERE / EFFORT_FILE
    return p.read_text().strip() if p.exists() else "default"


def pool(jobs, fn, label, ledger):
    failed = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(fn, j) for j in jobs]
        for i, f in enumerate(as_completed(futs), 1):
            try: f.result()
            except SystemExit as e: print(e); failed += 1
            except Exception as e:  # noqa
                failed += 1; print("ERROR", scrub(f"{type(e).__name__}: {e}")[:300])
            if i % 100 == 0: print(f"  {label} {i}/{len(jobs)} ${ledger.total:.3f}", flush=True)
    print(f"{label}: {len(jobs)} jobs, {failed} failed, spend ${ledger.total:.4f}")
    return failed


def system_for(setup):
    if setup.startswith("plain"): return None
    if setup == "one-line": return ONE_LINE
    return SKILL_PREFIX + (HERE / "skills" / f"{setup}.md").read_text(encoding="utf-8")


def clean(raw):
    """What a detector scores and a reader sees: code fences and markdown symbols removed, spacing tidied."""
    t = re.sub(r"^```[a-z]*\n|\n```\s*$", "", raw.strip())
    t = re.sub(r"[*_`#]", "", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’\-]*")
def words(t): return len(WORD.findall(t))


def cmd_freeze():
    missing = [f for f in FROZEN if not (HERE / f).exists()]
    if missing: sys.exit(f"missing: {missing}")
    if read_jsonl("drafts.jsonl") or read_jsonl("rewrites.jsonl"): sys.exit("results already exist; not re-freezing")
    lines = [f"{hashlib.sha256((HERE / f).read_bytes()).hexdigest()}  {f}" for f in FROZEN]
    (HERE / "freeze.txt").write_text("\n".join(lines) + "\n" + time.strftime("%Y-%m-%dT%H:%M:%SZ\n", time.gmtime()))
    print("\n".join(lines))


def cmd_generate():
    if not (HERE / "freeze.txt").exists(): sys.exit("freeze first")
    inputs = json.loads((HERE / "inputs.json").read_text(encoding="utf-8"))
    done = {r["id"] for r in read_jsonl("drafts.jsonl")}
    client, ledger = make_client(), Ledger()
    def one(x):
        resp, text = call(client, ledger, "generate", x["id"], x["prompt"])
        append("drafts.jsonl", {"id": x["id"], "output": text, "stop_reason": resp.stop_reason})
    pool([x for x in inputs if x["id"] not in done], one, "generate", ledger)


def cmd_rewrite(pilot=False):
    drafts = {r["id"]: r["output"] for r in read_jsonl("drafts.jsonl")}
    if len(drafts) != 60: sys.exit(f"{len(drafts)} drafts, expected 60")
    done = {(r["id"], r["setup"]) for r in read_jsonl("rewrites.jsonl")}
    client, ledger = make_client(), Ledger()
    def one(j):
        i, setup = j
        resp, text = call(client, ledger, "rewrite", f"{i}|{setup}", REQUEST + "\n\n" + drafts[i], system_for(setup))
        append("rewrites.jsonl", {"id": i, "setup": setup, "output": text, "stop_reason": resp.stop_reason, "effort": effort()})
    ids = sorted(drafts)[:PILOT_DRAFTS] if pilot else sorted(drafts)
    for s in SETUPS:                       # one setup at a time: its first call writes the cache, the rest read it
        jobs = [(i, s) for i in ids if (i, s) not in done]
        if not jobs: continue
        pool(jobs[:1], one, f"rewrite {s} (first)", ledger)
        pool(jobs[1:], one, f"rewrite {s}", ledger)
    rows = [r for r in read_jsonl("calls.jsonl") if r["phase"] == "rewrite"]
    per = sum(cost_of(r) for r in rows) / max(1, len(rows))
    gen = sum(cost_of(r) for r in read_jsonl("calls.jsonl") if r["phase"] == "generate")
    print(f"{len(rows)} rewrites so far, ${per:.4f} each; whole run projects to ${gen + per * 540:.2f} "
          f"(output tokens per rewrite: {sum(r['output_tokens'] for r in rows) / max(1, len(rows)):.0f})")


def cmd_texts():
    inputs = json.loads((HERE / "inputs.json").read_text(encoding="utf-8"))
    drafts = {r["id"]: r for r in read_jsonl("drafts.jsonl")}
    out = []
    for x in inputs:
        if x["set"] == "A":
            out.append({"id": x["id"], "set": "A", "kind": x["kind"], "setup": "human", "text": clean(x["human_text"])})
        out.append({"id": x["id"], "set": x["set"], "kind": x["kind"], "setup": "draft", "text": clean(drafts[x["id"]]["output"]),
                    "stop_reason": drafts[x["id"]]["stop_reason"]})
    meta = {x["id"]: x for x in inputs}
    for r in read_jsonl("rewrites.jsonl"):
        out.append({"id": r["id"], "set": meta[r["id"]]["set"], "kind": meta[r["id"]]["kind"], "setup": r["setup"],
                    "text": clean(r["output"]), "stop_reason": r["stop_reason"]})
    for t in out: t["words"] = words(t["text"])
    (HERE / "texts.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    print(len(out), "texts;", dict(Counter(t["setup"] for t in out)))
    print("not end_turn:", [(t["id"], t["setup"], t.get("stop_reason")) for t in out if t.get("stop_reason") not in (None, "end_turn")])


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    fn = {"freeze": cmd_freeze, "generate": cmd_generate, "pilot": lambda: cmd_rewrite(pilot=True), "rewrite": cmd_rewrite,
          "texts": cmd_texts}.get(cmd)
    if not fn: sys.exit(__doc__)
    fn()
