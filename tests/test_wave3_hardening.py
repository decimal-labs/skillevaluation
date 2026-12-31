"""Regression tests for skill_name traversal protection and setup sandbox/cleanup."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from skillevaluation.runner.adapters.base import AdapterError
from skillevaluation.runner.adapters.claude_code import ClaudeCodeAdapter
from skillevaluation.runner.skill_dir import SkillDirError, load_skill_dir
from skillevaluation.runner.workspace import SetupStepError, prepare_workspace


@pytest.mark.parametrize("bad_name", ["../escape", "a/b", "a\\b", "..", ".", "/abs", "bad\nname"])
def test_load_skill_dir_rejects_unsafe_frontmatter_name(tmp_path: Path, bad_name: str):
    (tmp_path / "SKILL.md").write_text(
        f"---\nname: {bad_name!r}\n---\n\n# Body\n", encoding="utf-8"
    )
    (tmp_path / "eval.yaml").write_text("cases:\n  - id: c1\n    prompt: hi\n", encoding="utf-8")
    with pytest.raises(SkillDirError, match="unsafe skill name"):
        load_skill_dir(tmp_path)


@pytest.mark.parametrize("bad_name", ["../../tmp/pwn", "nested/name", "..", "/abs"])
def test_claude_code_adapter_rejects_traversal_skill_name(tmp_path: Path, bad_name: str):
    adapter = ClaudeCodeAdapter(skill_name=bad_name)
    with pytest.raises(AdapterError, match="unsafe skill_name"):
        adapter._stage_skill(tmp_path, "# Hello world")


def test_claude_code_adapter_quotes_synthesized_frontmatter_name(tmp_path: Path):
    adapter = ClaudeCodeAdapter(skill_name="my-skill:v1")
    adapter._stage_skill(tmp_path, "# Hello world")
    staged_file = tmp_path / ".claude" / "skills" / "my-skill:v1" / "SKILL.md"
    staged = staged_file.read_text(encoding="utf-8")
    assert 'name: "my-skill:v1"' in staged


def test_prepare_workspace_cleans_up_tmpdir_on_strict_setup_failure(tmp_path: Path):
    created: list[Path] = []
    real_mkdtemp = __import__("tempfile").mkdtemp

    def tracking_mkdtemp(prefix: str = "skilleval-") -> str:
        d = real_mkdtemp(prefix=prefix, dir=str(tmp_path))
        created.append(Path(d))
        return d

    with patch("skillevaluation.runner.workspace.tempfile.mkdtemp", side_effect=tracking_mkdtemp):
        with pytest.raises(SetupStepError):
            prepare_workspace(setup_steps=["exit 2"], strict=True)

    assert len(created) == 1
    assert not created[0].exists()
