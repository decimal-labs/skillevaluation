#!/usr/bin/env python3
"""Reader test, step 1: build the inputs. No AI model is called here.

Set A: 40 answers people wrote on Stack Exchange before 2020 (CC BY-SA), picked by a fixed rule, each with
       its question. The same questions are later given to the model, so every AI draft has a human-written
       answer on the same topic.
Set B: 20 everyday writing requests (post, cover letter, product text, essay, email) from round two,
       with the length raised to about 220 words. No human-written counterpart.

Usage: python3 -I -B build_inputs.py     -> writes inputs.json (and se_raw.json, the API replies it used)
"""
import gzip, html, json, re, sys, time, urllib.parse, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROUND2 = HERE.parent / "humanizer-test-2" / "prompts.json"
SITES = [("workplace", "Workplace"), ("money", "Personal Finance & Money"), ("parenting", "Parenting"),
         ("cooking", "Cooking"), ("travel", "Travel"), ("diy", "Home Improvement"),
         ("gardening", "Gardening & Landscaping"), ("fitness", "Physical Fitness"), ("pets", "Pets"),
         ("interpersonal", "Interpersonal Skills")]
PER_SITE = 4
BEFORE = 1577836800          # answers created before 2020-01-01 UTC
LAST_EDIT_BEFORE = 1667260800  # and not edited on or after 2022-11-01
MIN_WORDS, MAX_WORDS = 150, 260
MAX_PAGES = 4
BAD_TAGS = re.compile(r"<(pre|code|blockquote|ul|ol|img|table|h[1-6]|hr|sup|sub|kbd)\b", re.I)
# Forum furniture that tells a reader "this came from a thread", whoever wrote it.
BAD_TEXT = re.compile(r"(?i)\b(edit(ed)?\s*[:\-]|update\s*[:\-]|upvot|downvot|this answer|other answers?|answers? (above|below)|"
                      r"comments?\b|the OP\b|\bOP\b|asker|stack ?exchange|this site|as (mentioned|noted|pointed out) by)|@\w+|https?://")
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’\-]*")
SETB_KINDS = ["post", "cover_letter", "product", "essay", "email"]
SETB_PER_KIND = 4
SETB_WORDS = 220


def api(path, **params):
    url = "https://api.stackexchange.com/2.3/" + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip", "User-Agent": "reader-test/1.0"})
    with urllib.request.urlopen(req, timeout=40) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip": raw = gzip.decompress(raw)
    d = json.loads(raw)
    if d.get("backoff"): time.sleep(int(d["backoff"]) + 1)
    return d


def to_text(body):
    t = re.sub(r"(?i)<br\s*/?>", "\n", body)
    t = re.sub(r"(?i)</p\s*>", "\n\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t).replace("\r", "")
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def words(t): return len(WORD.findall(t))


def acceptable(a):
    b = a["body"]
    if BAD_TAGS.search(b) or len(re.findall(r"<a\b", b)) > 0: return False
    if a.get("last_edit_date") and a["last_edit_date"] >= LAST_EDIT_BEFORE: return False
    t = to_text(b)
    if not MIN_WORDS <= words(t) <= MAX_WORDS: return False
    if BAD_TEXT.search(t): return False
    if not re.fullmatch(r"[\x09\x0a\x20-\x7e‘’“”–—…£€°½¼¾é]+", t): return False   # English, plain characters
    return True


def main():
    raw, items = {}, []
    for site, label in SITES:
        picked, seen_q = [], set()
        for page in range(1, MAX_PAGES + 1):
            d = api("answers", site=site, todate=BEFORE, sort="votes", order="desc", filter="withbody", pagesize=100, page=page)
            raw[f"{site}/answers/{page}"] = d
            for a in d.get("items", []):
                if len(picked) >= PER_SITE: break
                if a["question_id"] in seen_q or not acceptable(a): continue
                seen_q.add(a["question_id"]); picked.append(a)
            if len(picked) >= PER_SITE or not d.get("has_more"): break
            time.sleep(0.4)
        if len(picked) < PER_SITE: sys.exit(f"{site}: only {len(picked)} answers passed the rule")
        q = api("questions/" + ";".join(str(a["question_id"]) for a in picked), site=site, filter="withbody")
        raw[f"{site}/questions"] = q
        qs = {x["question_id"]: x for x in q["items"]}
        for i, a in enumerate(picked, 1):
            qq = qs[a["question_id"]]
            text = to_text(a["body"])
            qbody = " ".join(to_text(qq["body"]).split()[:200])
            n = words(text)
            items.append({
                "id": f"A-{site}-{i}", "set": "A", "kind": site, "site_label": label,
                "question_title": html.unescape(qq["title"]), "question_body": qbody,
                "human_text": text, "human_words": n,
                "target_words": int(round(n / 10.0) * 10),
                "source": {"answer_url": f"https://{site}.stackexchange.com/a/{a['answer_id']}",
                           "author": html.unescape(a.get("owner", {}).get("display_name", "unknown")),
                           "licence": a.get("content_license", "CC BY-SA"), "votes": a["score"],
                           "created": time.strftime("%Y-%m-%d", time.gmtime(a["creation_date"]))},
                "prompt": (f"Write an answer to this question from the {label} Q&A site. About {int(round(n / 10.0) * 10)} words.\n\n"
                           f"Question: {html.unescape(qq['title'])}\n\n{qbody}"),
            })
        print(f"{site}: {[x['human_words'] for x in items[-PER_SITE:]]} words", flush=True)
        time.sleep(0.4)

    r2 = json.loads(ROUND2.read_text(encoding="utf-8"))["generating_prompts"]
    for kind in SETB_KINDS:
        got = [p for p in r2 if p["kind"] == kind][:SETB_PER_KIND]
        if len(got) < SETB_PER_KIND: sys.exit(f"round two has too few {kind} prompts")
        for i, p in enumerate(got, 1):
            prompt, k = re.subn(r"About \d+ words\.?", f"About {SETB_WORDS} words.", p["prompt"])
            if k != 1: sys.exit(f"no length phrase in {p['id']}")
            items.append({"id": f"B-{kind}-{i}", "set": "B", "kind": kind, "round2_id": p["id"],
                          "target_words": SETB_WORDS, "prompt": prompt})

    (HERE / "se_raw.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    (HERE / "inputs.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {len(items)} inputs: {sum(x['set']=='A' for x in items)} A, {sum(x['set']=='B' for x in items)} B")


if __name__ == "__main__":
    main()
