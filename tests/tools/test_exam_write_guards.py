"""Examiner-owned paths: file tools refuse, terminal writes ask through the protected-path rule."""

import os
from pathlib import Path


def test_file_tools_refuse_the_seed_deck_and_an_exam_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from tools.file_tools_write_guards import _check_sensitive_path

    seed = Path(__file__).resolve().parents[2] / "evals" / "zero" / "case.yaml"
    assert "考官" in (_check_sensitive_path(str(seed)) or "")
    assert "考官" in (_check_sensitive_path(str(tmp_path / "exam" / "cases" / "x.yaml")) or "")
    assert _check_sensitive_path(str(tmp_path / "SOUL.md")) is None


def test_terminal_writes_to_exam_directories_hit_the_protected_path_rule(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from tools.approval import _PROTECTED_PATH_WRITE_KEY, _command_findings, _protected_write_target

    seed = r'echo x > D:\Hermes-Zero\app\evals\zero\case.yaml'
    exam_home = f'echo x > "{tmp_path / "exam" / "cases" / "case.yaml"}"'
    assert _protected_write_target(seed) == "考官目录"
    assert _protected_write_target(exam_home) == "考官目录"
    assert _PROTECTED_PATH_WRITE_KEY in dict(_command_findings(seed))

    # Reading is not writing: no finding and no protected target.
    assert _protected_write_target(r'dir D:\Hermes-Zero\app\evals') == ""
    assert _protected_write_target(f'type "{tmp_path / "exam" / "runs" / "x.json"}"') == ""


def test_a_neighbouring_file_is_not_examiner_owned(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from tools.approval import _protected_write_target

    assert _protected_write_target(str(tmp_path / "examination" / "x")) == ""
    assert _protected_write_target(str(tmp_path / "exam-notes.txt")) == ""
