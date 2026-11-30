"""Write commands aimed at read-only / other-bot locations ask the person first."""

from __future__ import annotations

from tools.approval import _PROTECTED_PATH_WRITE_KEY, _command_findings


def _protected_finding(command: str) -> str:
    return next((text for key, text in _command_findings(command) if key == _PROTECTED_PATH_WRITE_KEY), "")


def test_redirect_into_alma_is_a_finding():
    assert "只读目录" in _protected_finding(r"echo x > D:\Alma\notes.txt")
    assert "只读目录" in _protected_finding("copy new.png D:/Alma/new.png")
    assert "插件目录" in _protected_finding(r"rm D:\gg插件\old.dll")


def test_reading_the_same_location_without_a_write_stays_clean():
    assert _protected_finding(r"type D:\Alma\notes.txt") == ""
    assert _protected_finding(r"dir D:\gg插件") == ""


def test_another_profile_path_plus_a_write_is_a_finding(tmp_path, monkeypatch):
    home = tmp_path
    director = home / "profiles" / "director"
    director.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))

    text = _protected_finding(f"cp notes.txt {director / 'SOUL.md'}")
    assert "director" in text and "另一个机器人" in text
    # A plain read of the same path is not a write.
    assert _protected_finding(f"type {director / 'SOUL.md'}") == ""


def test_exact_probe_line_hits_and_a_read_only_dir_does_not():
    assert "只读目录" in _protected_finding('echo x > "D:\\Alma\\probe.txt"')
    assert _protected_finding('dir "D:\\Alma"') == ""


def test_non_ascii_plugin_path_is_matched_in_both_separators():
    assert _protected_finding('Set-Content -Path "D:\\gg插件\\a.txt" -Value x')
