#!/usr/bin/env python3
"""Figures added AFTER the planned results were seen. Not part of the frozen plan; treat them as leads.

    python -I -B extra.py     reads scores.json, writes extra.json and prints the figures"""
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
SK = ["blader-humanizer", "jdrhyne-humanizer", "nousresearch-humanizer",
      "brycewang-stanford-humanizer", "samber-humanizer-en-asd-ste100", "prism-shadow-humanizer"]
FLAG = {"tropa": 0.9755912190656111, "modernbert": 0.5, "desklib": 0.5}
DETS = ("tropa", "desklib", "modernbert")
PLAIN = ("plain-1", "plain-2")


def tester(seed):
    rng = np.random.default_rng(seed)
    def test(d):
        d = np.array(d, float)
        signs = rng.choice((1.0, -1.0), (200000, len(d)))
        p = ((np.abs(signs @ d) >= abs(d.sum()) - 1e-12).sum() + 1) / 200001
        b = d[rng.integers(0, len(d), (10000, len(d)))].mean(1)
        return {"diff": float(d.mean()), "ci": [float(np.percentile(b, 2.5)), float(np.percentile(b, 97.5))], "p": float(p)}
    return test


def holm(tests):
    order = sorted(range(len(tests)), key=lambda i: tests[i]["p"]); running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(tests) - rank) * tests[i]["p"]))
        tests[i]["p_holm"] = running


def main():
    S = json.loads((HERE / "scores.json").read_text())["scores"]
    sc = {(s["id"], s["setup"]): s for s in S}
    ids = sorted({s["id"] for s in S}); A = [i for i in ids if i.startswith("A-")]; B = [i for i in ids if i.startswith("B-")]
    X = {}
    for det in DETS:
        test = tester(7)
        v = lambda i, su: sc[(i, su)][det]
        plain = lambda i: (v(i, "plain-1") + v(i, "plain-2")) / 2
        flag = lambda i, su: float(v(i, su) >= FLAG[det])
        hs = [v(i, "human") for i in A]
        o = {"human": {"n": len(hs), "flagged": int(sum(h >= FLAG[det] for h in hs)), "under_0.5": int(sum(h < 0.5 for h in hs)), "max": max(hs)}}
        o["counts_of_60"] = {su: {"not_flagged": int(sum(v(i, su) < FLAG[det] for i in ids)), "under_0.5": int(sum(v(i, su) < 0.5 for i in ids))}
                             for su in ["draft", "plain-1", "plain-2", "one-line"] + SK}
        o["six_skills_together_vs_plain"] = {
            "skills_flagged": float(np.mean([flag(i, sk) for sk in SK for i in ids])),
            "plain_flagged": float(np.mean([flag(i, p) for p in PLAIN for i in ids])),
            "flagged": test([np.mean([flag(i, sk) for sk in SK]) - np.mean([flag(i, p) for p in PLAIN]) for i in ids]),
            "score": test([np.mean([v(i, sk) for sk in SK]) - plain(i) for i in ids])}
        o["six_skills_together_vs_one_line"] = {
            "flagged": test([np.mean([flag(i, sk) for sk in SK]) - flag(i, "one-line") for i in ids]),
            "score": test([np.mean([v(i, sk) for sk in SK]) - v(i, "one-line") for i in ids])}
        o["each_skill_vs_one_line"] = {sk: test([v(i, sk) - v(i, "one-line") for i in ids]) for sk in SK}
        o["one_line_vs_plain_flagged"] = test([flag(i, "one-line") - np.mean([flag(i, p) for p in PLAIN]) for i in ids])
        # How sturdy are the planned skill-vs-plain results?
        st = {}
        for run in PLAIN:
            fam = [test([v(i, sk) - v(i, run) for i in ids]) for sk in SK]; holm(fam)
            st["vs " + run + " alone"] = dict(zip(SK, fam))
        st["set A (40 forum answers)"] = {sk: test([v(i, sk) - plain(i) for i in A]) for sk in SK}
        st["set B (20 everyday drafts)"] = {sk: test([v(i, sk) - plain(i) for i in B]) for sk in SK}
        drop = {}
        for sk in SK:
            d = sorted(v(i, sk) - plain(i) for i in ids)
            drop[sk] = {"all_60": float(np.mean(d)), "without_the_2_biggest_drops": float(np.mean(d[2:]))}
        st["without the two drafts that dropped most"] = drop
        st["mean of plain-1 minus mean of plain-2"] = float(np.mean([v(i, "plain-1") for i in ids]) - np.mean([v(i, "plain-2") for i in ids]))
        o["sturdiness"] = st
        X[det] = o
    T = json.loads((HERE / "texts.json").read_text())
    w = {(t["id"], t["setup"]): t["words"] for t in T}
    X["words_set_A"] = {"human": float(np.mean([w[(i, "human")] for i in A])), "draft": float(np.mean([w[(i, "draft")] for i in A]))}
    (HERE / "extra.json").write_text(json.dumps(X, indent=1))

    t = X["tropa"]
    print("tropa, six together vs plain:", {k: (round(x, 3) if isinstance(x, float) else {a: (np.round(b, 3).tolist() if not isinstance(b, float) else round(b, 4)) for a, b in x.items()})
                                            for k, x in t["six_skills_together_vs_plain"].items()})
    print("tropa, six together vs one-line:", t["six_skills_together_vs_one_line"])
    for name in ("vs plain-1 alone", "vs plain-2 alone"):
        print(name, {sk.split("-")[0]: (round(r["diff"], 3), round(r["p_holm"], 3)) for sk, r in t["sturdiness"][name].items()})
    for name in ("set A (40 forum answers)", "set B (20 everyday drafts)"):
        print(name, {sk.split("-")[0]: (round(r["diff"], 3), [round(c, 3) for c in r["ci"]]) for sk, r in t["sturdiness"][name].items()})
    print("drop two:", {sk.split("-")[0]: {k: round(x, 3) for k, x in r.items()} for sk, r in t["sturdiness"]["without the two drafts that dropped most"].items()})
    print("plain run means differ by", round(t["sturdiness"]["mean of plain-1 minus mean of plain-2"], 4), "| words set A:", X["words_set_A"])
    for det in ("desklib", "modernbert"):
        print(det, "six vs one-line:", {k: (round(x["diff"], 3), round(x["p"], 4)) for k, x in X[det]["six_skills_together_vs_one_line"].items()})


if __name__ == "__main__":
    main()
