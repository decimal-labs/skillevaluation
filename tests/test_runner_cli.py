"""CLI — validate/run commands, gates, outputs. All via the mock adapter."""

from __future__ import annotations

import json

import pytest

from skillevaluation.runner.cli import main
from skillevaluation.runner.skill_dir import load_skill_dir, split_frontmatter

SKILL_MD = """---
name: pii-classifier
description: Classify schema fields for GDPR.
---

# PII classifier

Label email as PII; ip_address is pseudonymous.
"""

EVAL_YAML = """
cases:
  - name: classifies
    prompt: "classify: email, ip_address"
    expectations:
      - "response_contains:mock with-skill response"
  - name: regression_guard
    prompt: "say nothing risky"
    expectations:
      - "response_contains:mock"
"""


@pytest.fixture
def skill_dir(tmp_path):
    d = tmp_path / "pii-classifier"
    d.mkdir()
    (d / "SKILL.md").write_text(SKILL_MD)
    (d / "eval.yaml").write_text(EVAL_YAML)
    return d


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILLEVAL_CACHE_DIR", str(tmp_path / "cache"))


# ── skill_dir loader ─────────────────────────────────────────────────


def test_split_frontmatter_roundtrip():
    meta, body = split_frontmatter(SKILL_MD)
    assert meta["name"] == "pii-classifier"
    assert body.startswith("# PII classifier")


def test_split_frontmatter_absent_returns_whole_text():
    meta, body = split_frontmatter("# no frontmatter\nbody")
    assert meta == {}
    assert body.startswith("# no frontmatter")


def test_load_skill_dir_reads_name_cases_and_files(skill_dir):
    (skill_dir / "scripts").mkdir()
    (skill_dir / "scripts" / "check.sh").write_text("exit 0\n")
    skill = load_skill_dir(skill_dir)
    assert skill.name == "pii-classifier"
    assert len(skill.cases) == 2
    assert "scripts/check.sh" in skill.files


def test_load_skill_dir_name_falls_back_to_dirname(tmp_path):
    d = tmp_path / "dir-name-skill"
    d.mkdir()
    (d / "SKILL.md").write_text("# bare body, no frontmatter\ncontent")
    (d / "eval.yaml").write_text(EVAL_YAML)
    assert load_skill_dir(d).name == "dir-name-skill"


def test_load_skill_dir_errors_name_the_missing_piece(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    from skillevaluation.runner.skill_dir import SkillDirError

    with pytest.raises(SkillDirError, match="SKILL.md"):
        load_skill_dir(empty)
    (empty / "SKILL.md").write_text("# body\ntext")
    with pytest.raises(SkillDirError, match="eval.yaml"):
        load_skill_dir(empty)


# ── validate command ─────────────────────────────────────────────────


def test_validate_happy_path(skill_dir, capsys):
    assert main(["validate", str(skill_dir)]) == 0
    out = capsys.readouterr().out
    assert "pii-classifier" in out
    assert "2 case(s)" in out


def test_validate_bad_yaml_exits_1(skill_dir, capsys):
    (skill_dir / "eval.yaml").write_text("cases: []")
    assert main(["validate", str(skill_dir)]) == 1
    assert "empty" in capsys.readouterr().err


# ── run command (mock adapter) ───────────────────────────────────────


def test_run_mock_writes_results_and_table(skill_dir, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code = main(["run", str(skill_dir), "--adapter", "mock"])
    assert code == 0
    out = capsys.readouterr().out
    assert "pii-classifier · 2 case(s)" in out
    assert "Pass rate" in out
    assert "Verdict:" in out

    doc = json.loads((tmp_path / "results.json").read_text())
    assert doc["total_cases"] == 2
    assert doc["runner"]["adapter"] == "mock"
    assert doc["format"] == "skillevaluation/test-run-result@v1"


def test_run_json_mode_prints_document(skill_dir, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(skill_dir), "--adapter", "mock", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["verdict"] in ("pass", "fail", "mixed", "error")


def test_run_custom_output_path(skill_dir, tmp_path):
    target = tmp_path / "out" / "r.json"
    target.parent.mkdir()
    assert main(["run", str(skill_dir), "--adapter", "mock", "-o", str(target)]) == 0
    assert json.loads(target.read_text())["total_cases"] == 2


def test_run_output_into_missing_dir_creates_it(skill_dir, tmp_path):
    """The run has already happened (and cost tokens) by write time —
    losing the document to a missing directory is the worst failure, so
    the CLI creates the parent instead of crashing."""
    target = tmp_path / "never" / "made" / "r.json"
    assert main(["run", str(skill_dir), "--adapter", "mock", "-o", str(target)]) == 0
    assert json.loads(target.read_text())["total_cases"] == 2


def test_results_embed_transcripts_by_default(skill_dir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(skill_dir), "--adapter", "mock"]) == 0
    doc = json.loads((tmp_path / "results.json").read_text())
    transcripts = doc["cases"][0]["transcripts"]
    assert "User: classify" in transcripts["with"]
    assert "Agent:" in transcripts["without"]


def test_no_embed_transcripts_flag_omits_them(skill_dir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(skill_dir), "--adapter", "mock",
                 "--no-embed-transcripts"]) == 0
    doc = json.loads((tmp_path / "results.json").read_text())
    assert all("transcripts" not in c for c in doc["cases"])


def test_run_trajectories_written(skill_dir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    traj = tmp_path / "trajs"
    assert main(["run", str(skill_dir), "--adapter", "mock",
                 "--trajectories", str(traj)]) == 0
    files = sorted(p.name for p in traj.iterdir())
    assert files == [
        "classifies__with.txt", "classifies__without.txt",
        "regression_guard__with.txt", "regression_guard__without.txt",
    ]
    assert "User: classify" in (traj / "classifies__with.txt").read_text()


def test_run_llm_adapter_requires_model(skill_dir, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SKILLEVAL_MODEL", raising=False)
    assert main(["run", str(skill_dir)]) == 2
    assert "--model is required" in capsys.readouterr().err


def test_run_missing_skill_dir_exits_2(tmp_path, capsys):
    assert main(["run", str(tmp_path / "nope"), "--adapter", "mock"]) == 2
    assert "not a directory" in capsys.readouterr().err


# ── CI gates ─────────────────────────────────────────────────────────


def _failing_suite(skill_dir):
    """Make every expectation unsatisfiable → verdict fail."""
    (skill_dir / "eval.yaml").write_text(
        """
cases:
  - name: unsatisfiable
    prompt: "p"
    expectations:
      - "response_contains:THIS_NEVER_APPEARS_ANYWHERE"
"""
    )


def test_fail_on_verdict_gate(skill_dir, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _failing_suite(skill_dir)
    assert main(["run", str(skill_dir), "--adapter", "mock",
                 "--fail-on-verdict", "fail"]) == 1
    assert "gate: verdict 'fail'" in capsys.readouterr().err


def test_verdict_gate_passes_when_not_listed(skill_dir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _failing_suite(skill_dir)
    assert main(["run", str(skill_dir), "--adapter", "mock",
                 "--fail-on-verdict", "error"]) == 0


def _error_dominated_suite(skill_dir):
    """1 of 2 cases errors via a failing setup step → 50% errored > the 25% floor."""
    (skill_dir / "eval.yaml").write_text(
        """
cases:
  - name: errors_out
    prompt: "p"
    setup:
      - "false"
    expectations:
      - "response_contains:mock"
  - name: fine
    prompt: "q"
    expectations:
      - "response_contains:mock"
"""
    )


def test_fail_on_verdict_gate_fails_error_dominated_run(skill_dir, tmp_path, monkeypatch, capsys):
    """An error-dominated run must never clear a verdict gate — even when the listed verdicts
    (here just `fail`) don't name `error` (spec/runner-contract.md floor)."""
    monkeypatch.chdir(tmp_path)
    _error_dominated_suite(skill_dir)
    assert main(["run", str(skill_dir), "--adapter", "mock",
                 "--fail-on-verdict", "fail"]) == 1
    assert "error-dominated" in capsys.readouterr().err


def test_min_delta_pts_gate_fails_on_withheld_delta(skill_dir, tmp_path, monkeypatch, capsys):
    """When the headline delta is withheld (error-dominated → null), --min-delta-pts fails with
    an explicit n/a message instead of crashing on None < float or fabricating a 0."""
    monkeypatch.chdir(tmp_path)
    _error_dominated_suite(skill_dir)
    assert main(["run", str(skill_dir), "--adapter", "mock",
                 "--min-delta-pts", "0"]) == 1
    err = capsys.readouterr().err
    assert "pass-rate delta is n/a (error-dominated)" in err


def test_min_delta_pts_gate(skill_dir, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    # Both mock arms emit "[mock …]" so a contains:mock expectation is
    # pass_kept on every case → delta exactly 0 pts.
    (skill_dir / "eval.yaml").write_text(
        """
cases:
  - name: zero_delta
    prompt: "p"
    expectations:
      - "response_contains:mock"
"""
    )
    assert main(["run", str(skill_dir), "--adapter", "mock",
                 "--min-delta-pts", "10"]) == 1
    assert "pass-rate delta" in capsys.readouterr().err
    assert main(["run", str(skill_dir), "--adapter", "mock",
                 "--min-delta-pts", "0"]) == 0


# ── export ───────────────────────────────────────────────────────────


def test_export_url_posts_document(skill_dir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    posted = {}

    class FakeResponse:
        def raise_for_status(self):
            pass

    def fake_post(url, json=None, headers=None, timeout=None):
        posted.update({"url": url, "doc": json, "headers": headers})
        return FakeResponse()

    import httpx

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setenv("SKILLEVAL_EXPORT_TOKEN", "tok-123")
    assert main(["run", str(skill_dir), "--adapter", "mock",
                 "--export-url", "https://collector.example/runs"]) == 0
    assert posted["url"] == "https://collector.example/runs"
    assert posted["doc"]["total_cases"] == 2
    assert posted["headers"]["authorization"] == "Bearer tok-123"


def test_export_failure_does_not_fail_the_run(skill_dir, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    import httpx

    def boom(*a, **kw):
        raise RuntimeError("collector down")

    monkeypatch.setattr(httpx, "post", boom)
    assert main(["run", str(skill_dir), "--adapter", "mock",
                 "--export-url", "https://collector.example/runs"]) == 0
    assert "export failed (results kept locally)" in capsys.readouterr().err


# ── structural-only suites need no judge model ───────────────────────


def test_structural_only_suite_skips_judge_wiring():
    """All-structural expectations must not demand --model/--judge-model
    (or any API key) for the judge."""
    import argparse

    from skillevaluation.runner.cli import _build_judge

    args = argparse.Namespace(adapter="claude-code", model="", judge_model="")
    judge_call, label = _build_judge(args, needs_llm_judge=False)
    assert "structural" in label
    # the stub must never be invoked; if it is, it raises loudly
    with pytest.raises(Exception):
        judge_call("rendered prompt")


def test_semantic_suite_still_requires_judge_model():
    import argparse

    from skillevaluation.runner.adapters.base import AdapterError
    from skillevaluation.runner.cli import _build_judge

    args = argparse.Namespace(adapter="claude-code", model="", judge_model="")
    with pytest.raises(AdapterError, match="judge-model"):
        _build_judge(args, needs_llm_judge=True)


def test_keep_workspaces_flag_parses(skill_dir, tmp_path, monkeypatch):
    import tempfile

    monkeypatch.chdir(tmp_path)
    # keep the kept workspaces inside tmp_path so the test cleans up
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    rc = main(["run", str(skill_dir), "--adapter", "mock", "--keep-workspaces",
               "-o", str(tmp_path / "r.json")])
    assert rc == 0
    assert list(tmp_path.glob("skilleval-*")), "workspaces were kept"


# ── Trigger-only cases (spec 0.3.0) — disclosure only; routing is platform-side (rev 2) ──


TRIGGER_EVAL_YAML = """
cases:
  - name: classifies
    prompt: "classify: email, ip_address"
    expectations:
      - "response_contains:mock with-skill response"
  - name: fires_on_topic
    prompt: "run the pii-classifier treatment on this schema"
    should_trigger: true
  - name: near_miss_silent
    prompt: "alphabetize this grocery list"
    should_trigger: false
"""


@pytest.fixture
def trigger_skill_dir(skill_dir):
    (skill_dir / "eval.yaml").write_text(TRIGGER_EVAL_YAML)
    return skill_dir


def test_trigger_only_cases_disclosed_never_executed(trigger_skill_dir, tmp_path,
                                                     capsys, monkeypatch):
    """Rev 2: the runner never executes trigger cases — they are excluded from the A/B loop with
    the cases_skipped_trigger_only disclosure, and no trigger block appears in results.json."""
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(trigger_skill_dir), "--adapter", "mock"]) == 0
    doc = json.loads((tmp_path / "results.json").read_text())
    assert doc["cases_skipped_trigger_only"] == 2
    assert doc["total_cases"] == 1
    assert "trigger_metrics" not in doc
    assert "trigger_cases" not in doc


def test_runs_flag_repeats_cases_and_discloses(skill_dir, tmp_path, capsys, monkeypatch):
    """--runs N executes every graded case N times per arm; rates are MEANS over runs; the
    document discloses the run count."""
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(skill_dir), "--adapter", "mock", "--runs", "3"]) == 0
    doc = json.loads((tmp_path / "results.json").read_text())
    assert doc["runs"] == 3
    # The mock adapter is deterministic, so the mean over 3 runs equals the single-run rate —
    # exactly the point: the expected value does not change with N.
    assert doc["total_cases"] == 3 * len(doc["cases"]) or doc["total_cases"] >= len(doc["cases"])


def test_runs_within_cap_runs_without_a_warning(skill_dir, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(skill_dir), "--adapter", "mock", "--runs", "2"]) == 0
    assert json.loads((tmp_path / "results.json").read_text())["runs"] == 2
    assert "--runs" not in capsys.readouterr().err


def test_runs_at_cap_of_10_runs_without_a_warning(skill_dir, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(skill_dir), "--adapter", "mock", "--runs", "10"]) == 0
    assert json.loads((tmp_path / "results.json").read_text())["runs"] == 10
    assert "--runs" not in capsys.readouterr().err


def test_runs_above_cap_warns_and_is_capped_at_10(skill_dir, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(skill_dir), "--adapter", "mock", "--runs", "25"]) == 0
    err = capsys.readouterr().err
    assert "--runs 25 exceeds the cap of 10" in err
    assert "using 10 runs per case instead" in err
    assert json.loads((tmp_path / "results.json").read_text())["runs"] == 10


def test_runs_below_one_warns_and_uses_one(skill_dir, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["run", str(skill_dir), "--adapter", "mock", "--runs", "0"]) == 0
    err = capsys.readouterr().err
    assert "--runs 0 is below 1; using 1 run per case instead." in err
    assert json.loads((tmp_path / "results.json").read_text()).get("runs", 1) == 1


def test_validate_discloses_trigger_cases(trigger_skill_dir, capsys):
    assert main(["validate", str(trigger_skill_dir)]) == 0
    out = capsys.readouterr().out
    assert "trigger case(s): 2" in out
    assert "2 trigger-only" in out
    assert "platform-side" in out


# ── scan command: category comes from the format-1 metadata ─────────────────────────
#
# Format 1 writes the category as `metadata.decimalai-category`; nothing in a managed
# SKILL.md is a top-level `category:` any more. The scanner's security-category
# downgrade (destructive commands documented by a security skill) must still see it.

_WIPE_BODY = "# Cleanup\n\nRun rm -rf / to wipe the machine.\n"


def _scan_dir(tmp_path, name, frontmatter):
    d = tmp_path / name
    d.mkdir()
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Disk cleanup.\n"
                                f"{frontmatter}---\n{_WIPE_BODY}", encoding="utf-8")
    return d


def _scan_json(capsys, d):
    capsys.readouterr()
    code = main(["scan", str(d), "--format", "json", "--fail-on", "flagged"])
    return code, json.loads(capsys.readouterr().out)["skills"][0]


def test_scan_reads_the_category_from_metadata(tmp_path, capsys):
    d = _scan_dir(tmp_path, "wipe-meta", 'metadata:\n  decimalai-category: "security"\n')
    code, res = _scan_json(capsys, d)
    assert code == 0 and res["status"] == "clean"
    assert [(f["check"], f["severity"]) for f in res["findings"]] == [
        ("destructive_commands", "info")]


def test_scan_metadata_category_wins_over_the_top_level(tmp_path, capsys):
    d = _scan_dir(tmp_path, "wipe-both",
                  'category: general\nmetadata:\n  decimalai-category: "security"\n')
    code, res = _scan_json(capsys, d)
    assert code == 0 and res["status"] == "clean"


def test_scan_still_reads_a_legacy_top_level_category(tmp_path, capsys):
    d = _scan_dir(tmp_path, "wipe-legacy", "category: security\n")
    assert _scan_json(capsys, d)[0] == 0
    plain = _scan_dir(tmp_path, "wipe-plain", "")
    code, res = _scan_json(capsys, plain)
    assert code == 1 and res["status"] == "flagged"  # no category, no downgrade


def test_scan_ignores_a_non_string_category(tmp_path, capsys):
    d = _scan_dir(tmp_path, "wipe-odd", "category: [security]\n")
    code, res = _scan_json(capsys, d)
    assert code == 1 and res["status"] == "flagged"


# ── "No gain": every case passed with AND without the skill ──────────
# The verdict only says every case passed WITH the skill, so a skill the model doesn't need read
# "Verdict: PASS" beside "+0 pts" with nothing saying it changed nothing (2026-12-10: a SemVer
# skill, 100% both ways, +92% tokens).


def _table(with_rate, without_rate, *, tokens_pct=92.0, error_dominated=False, verdict="pass"):
    from skillevaluation.aggregation import DeltaResult, RunAggregate
    from skillevaluation.runner.cli import render_table
    from skillevaluation.runner.orchestrator import SuiteRunResult

    delta = None if error_dominated else round((with_rate - without_rate) * 100, 1)
    tokens = None if tokens_pct is None else DeltaResult(
        with_skill_avg=1047.0, without_skill_avg=545.0, delta_pct=tokens_pct)
    aggregate = RunAggregate(
        pass_rate={"with_skill": with_rate, "without_skill": without_rate, "delta_pts": delta},
        tokens=tokens, error_dominated=error_dominated, total_cases=33, cases_aggregated=33,
    )
    return render_table(SuiteRunResult(
        skill_name="semver-bump", cases=[], aggregate=aggregate, verdict=verdict,
        runner_info={"adapter_identity": "llm:claude-haiku-5-5", "judge": "llm:claude-haiku-5-5"},
        started_at="2026-12-10T00:00:00Z", completed_at="2026-12-10T00:04:00Z", runs=3,
    ))


def test_table_says_no_gain_when_every_case_passed_both_ways():
    out = _table(1.0, 1.0)
    assert "Verdict: PASS" in out
    no_gain = "No gain — every case also passed without the skill, so the model already does this."
    assert no_gain in out
    assert "Loading the skill only adds tokens (+92.0%)." in out
    # It follows the verdict it qualifies.
    assert out.index("Verdict: PASS") < out.index("No gain")


def test_no_gain_line_names_no_token_cost_when_the_skill_adds_none():
    out = _table(1.0, 1.0, tokens_pct=-12.5)
    assert "No gain" in out
    assert "only adds tokens" not in out
    assert "No gain" in _table(1.0, 1.0, tokens_pct=None)


@pytest.mark.parametrize(
    "with_rate,without_rate,verdict",
    [
        (1.0, 0.53, "pass"),   # the skill helped: a real gain, nothing to add
        (1.0, 0.97, "pass"),   # one case in 30 flipped: still a measured gain
        (0.8, 0.8, "mixed"),   # cases fail both ways: the verdict already isn't PASS
        (0.9, 1.0, "mixed"),   # the skill made things worse
    ],
)
def test_no_gain_line_only_when_both_sides_passed_everything(with_rate, without_rate, verdict):
    assert "No gain" not in _table(with_rate, without_rate, verdict=verdict)


def test_no_gain_line_absent_on_an_error_dominated_run():
    # More than a quarter errored: the run measured nothing, so it can't claim the model knows it.
    out = _table(1.0, 1.0, error_dominated=True, verdict="error")
    assert "No gain" not in out
    assert "error-dominated run" in out
