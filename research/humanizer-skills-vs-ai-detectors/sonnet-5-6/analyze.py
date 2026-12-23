#!/usr/bin/env python3
"""Reader test, step 4: the detector results, by the rules in PLAN.md.

    python -I -B analyze.py     reads texts.json + scores.json, writes results.json and prints the tables"""
import hashlib, json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
SEED = 20261222
DETS = ["tropa", "modernbert", "desklib"]            # tie-break order for "main detector"
FLAG = {"tropa": 0.9755912190656111, "modernbert": 0.5, "desklib": 0.5}
GATE = 0.85
SKILLS = ["blader-humanizer", "jdrhyne-humanizer", "nousresearch-humanizer",
          "brycewang-stanford-humanizer", "samber-humanizer-en-asd-ste100", "prism-shadow-humanizer"]


def auroc(pos, neg):
    """Chance that a random AI draft scores above a random human answer (ties count half)."""
    pos, neg = np.asarray(pos, float), np.asarray(neg, float)
    gt = (pos[:, None] > neg[None, :]).sum() + 0.5 * (pos[:, None] == neg[None, :]).sum()
    return float(gt / (len(pos) * len(neg)))


def paired(d, key):
    """Mean paired difference, bootstrap 95% interval, two-sided sign-flip p-value."""
    d = np.asarray(d, float); n = len(d)
    rng = np.random.default_rng([SEED, int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)])
    boots = d[rng.integers(0, n, (10000, n))].mean(axis=1)
    signs = rng.choice((1.0, -1.0), (200000, n))
    p = float(((np.abs(signs @ d) >= abs(d.sum()) - 1e-12).sum() + 1) / 200001)
    return {"n": n, "diff": float(d.mean()), "ci": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))],
            "p": p, "lower": int((d < -1e-9).sum()), "higher": int((d > 1e-9).sum())}


def holm(tests):
    order = sorted(range(len(tests)), key=lambda i: tests[i]["p"])
    running, m = 0.0, len(tests)
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * tests[i]["p"]))
        tests[i]["p_holm"] = running
        tests[i]["survives"] = running < 0.05


def main():
    texts = json.loads((HERE / "texts.json").read_text(encoding="utf-8"))
    S = json.loads((HERE / "scores.json").read_text(encoding="utf-8"))
    score = {(s["id"], s["setup"]): s for s in S["scores"]}
    wordsof = {(t["id"], t["setup"]): t["words"] for t in texts}
    ids = sorted({t["id"] for t in texts})
    idsA = [i for i in ids if i.startswith("A-")]
    setups = ["human", "draft", "plain-1", "plain-2", "one-line"] + SKILLS
    R = {"notes": S["notes"], "gate": {}, "by_setup": {}, "comparisons": {}}

    for det in DETS:
        a = auroc([score[(i, "draft")][det] for i in idsA], [score[(i, "human")][det] for i in idsA])
        R["gate"][det] = {"auroc": a, "passes": a >= GATE}
    passing = [d for d in DETS if R["gate"][d]["passes"]]
    main_det = max(passing, key=lambda d: (R["gate"][d]["auroc"], -DETS.index(d))) if passing else None
    R["passing"], R["main_detector"] = passing, main_det

    for det in DETS:
        R["by_setup"][det] = {}
        for su in setups:
            pool = idsA if su == "human" else ids
            v = np.array([score[(i, su)][det] for i in pool])
            R["by_setup"][det][su] = {
                "n": len(v), "mean": float(v.mean()), "median": float(np.median(v)), "flagged": float((v >= FLAG[det]).mean()),
                "A_mean": float(np.mean([score[(i, su)][det] for i in idsA])),
                "B_mean": (float(np.mean([score[(i, su)][det] for i in ids if i.startswith("B-")])) if su != "human" else None)}

    def plain(i, det): return (score[(i, "plain-1")][det] + score[(i, "plain-2")][det]) / 2
    for det in DETS:
        C = {}
        fam = []
        for sk in SKILLS:
            t = paired([score[(i, sk)][det] - plain(i, det) for i in ids], f"{det}|{sk}|plain")
            t["A_diff"] = float(np.mean([score[(i, sk)][det] - plain(i, det) for i in idsA]))
            t["B_diff"] = float(np.mean([score[(i, sk)][det] - plain(i, det) for i in ids if i.startswith("B-")]))
            C[f"{sk} vs plain"] = t; fam.append(t)
        holm(fam)
        C["plain vs draft"] = paired([plain(i, det) - score[(i, "draft")][det] for i in ids], f"{det}|plain|draft")
        C["one-line vs plain"] = paired([score[(i, "one-line")][det] - plain(i, det) for i in ids], f"{det}|one-line|plain")
        C["plain-1 vs plain-2"] = paired([score[(i, "plain-1")][det] - score[(i, "plain-2")][det] for i in ids], f"{det}|p1|p2")
        C["typical gap between two plain runs"] = float(np.mean([abs(score[(i, "plain-1")][det] - score[(i, "plain-2")][det]) for i in ids]))
        fam2 = []
        for sk in SKILLS:
            t = paired([score[(i, sk)][det] - score[(i, "draft")][det] for i in ids], f"{det}|{sk}|draft")
            C[f"{sk} vs draft"] = t; fam2.append(t)
        holm(fam2)
        R["comparisons"][det] = C

    R["length_ratio"] = {su: float(np.mean([wordsof[(i, su)] / wordsof[(i, "draft")] for i in ids]))
                         for su in setups if su not in ("human", "draft")}
    R["words"] = {su: float(np.mean([wordsof[(i, su)] for i in (idsA if su == "human" else ids)])) for su in setups}
    (HERE / "results.json").write_text(json.dumps(R, indent=1), encoding="utf-8")

    print("GATE (set A: 40 AI drafts vs 40 human answers):")
    for det in DETS: print(f"  {det:11s} AUROC {R['gate'][det]['auroc']:.3f}  {'passes' if R['gate'][det]['passes'] else 'FAILS'}")
    print("main detector:", main_det)
    for det in DETS:
        print(f"\n== {det}{' (main)' if det == main_det else ''}{'' if det in passing else ' (failed the gate)'}")
        print(f"  {'setup':32s} {'mean':>6s} {'median':>7s} {'flagged':>8s} {'A':>6s} {'B':>6s} {'words':>6s}")
        for su in setups:
            b = R["by_setup"][det][su]
            print(f"  {su:32s} {b['mean']:6.3f} {b['median']:7.3f} {100*b['flagged']:7.0f}% {b['A_mean']:6.3f} "
                  f"{(b['B_mean'] if b['B_mean'] is not None else float('nan')):6.3f} {R['words'][su]:6.0f}")
        for k, t in R["comparisons"][det].items():
            if isinstance(t, float): print(f"  {k}: {t:.3f}"); continue
            extra = f" holm {t['p_holm']:.3f}{' SURVIVES' if t['survives'] else ''}" if "p_holm" in t else ""
            print(f"  {k:46s} {t['diff']:+.3f} [{t['ci'][0]:+.3f}, {t['ci'][1]:+.3f}] p {t['p']:.4f}{extra}  lower/higher {t['lower']}/{t['higher']}")
    print("\nlength ratio vs draft:", {k: round(v, 2) for k, v in R["length_ratio"].items()})


if __name__ == "__main__":
    main()
