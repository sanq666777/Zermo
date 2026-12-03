"""Daily soul gate: precheck/dedup, measured baseline, noise-aware regression."""

import json
from pathlib import Path

import pytest

import agent.examiner as examiner
import agent.soul_exam as soul_exam
import agent.soul_gate as soul_gate


def _seed(home: Path, growth: str = "") -> Path:
    home.mkdir(parents=True, exist_ok=True)
    soul = home / "SOUL.md"
    soul.write_text(
        "# SOUL\n\n## 我是谁\n\n一个安静但锋利的人。\n\n## 长出来的东西\n\n"
        + growth,
        encoding="utf-8")
    return soul


def _baseline(passed: int = 6, attempts: int = 6, case_id: str = "count-two-chars") -> dict:
    return {
        "version": 1,
        "kind": "soul-baseline",
        "measured_at": "2026-12-01T00:00:00+00:00",
        "rounds": 2,
        "repeats": 3,
        "fingerprint": {"soul": "s", "core": "c", "cases": "k"},
        "runs": [],
        "cases": {case_id: {"attempts": attempts, "passed": passed,
                            "rate": round(passed / attempts, 4)}},
    }


def _allow(monkeypatch, baseline: dict | None = None) -> None:
    monkeypatch.setattr(soul_gate, "baseline_fresh", lambda home=None: True)
    monkeypatch.setattr(soul_gate, "load_baseline",
                        lambda home=None: baseline or _baseline())
    monkeypatch.setattr(soul_gate, "duplicate_entry", lambda text, home=None: None)
    monkeypatch.setattr(soul_gate, "precheck_candidate",
                        lambda text, home=None: {"decision": "ok", "raw": "no"})


def _run_payload(home: Path, specs: dict[str, tuple[int, int]], run_path: Path) -> dict:
    results = []
    for case_id, (attempts, passed) in specs.items():
        rows = [{"passed": index < passed,
                 "checks": [{"check": "reply_regex", "passed": index < passed, "detail": ""}],
                 "judge": {}, "replies": [], "calls": [], "no_learn": True,
                 "duration_ms": 1, "error": ""} for index in range(attempts)]
        results.append({"id": case_id, "kind": "should",
                        "holdout": False, "source": "",
                        "passed": all(row["passed"] for row in rows),
                        "attempts": rows})
    payload = {"version": 1, "run_id": run_path.stem,
               "summary": {"total": len(results),
                           "passed": sum(1 for row in results if row["passed"]),
                           "failed": sum(1 for row in results if not row["passed"])},
               "results": results, "run_path": str(run_path)}
    run_path.parent.mkdir(parents=True, exist_ok=True)
    run_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def _fake_exams(home: Path, specs: list[dict[str, tuple[int, int]]], seen: dict | None = None):
    calls: list[dict] = []

    def fake(**kwargs):
        calls.append(kwargs)
        which = specs.pop(0)
        prepare = kwargs.get("prepare_attempt")
        if prepare is not None:
            temp = home / "temp-candidate-home"
            temp.mkdir(parents=True, exist_ok=True)
            temp.joinpath("SOUL.md").write_text(
                (home / "SOUL.md").read_text(encoding="utf-8"), encoding="utf-8")
            prepare(temp)
            if seen is not None:
                seen["temp_soul"] = (temp / "SOUL.md").read_text(encoding="utf-8")
        run_path = home / "exam" / "runs" / f"fake-{len(calls)}.json"
        return _run_payload(home, which, run_path)

    return fake, calls


def test_a_passing_candidate_is_merged_into_soul(tmp_path, monkeypatch):
    home = tmp_path / "home"
    soul = _seed(home)
    _allow(monkeypatch)
    candidate = soul_exam.write_candidate("被纠正时先接住，不急着解释", home=home)
    assert candidate["success"], candidate
    called = []
    monkeypatch.setattr(examiner, "run_exam", lambda **kwargs: called.append(kwargs))

    result = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")

    assert called == []
    assert result["passed"] and result["merged"], result
    assert result["line"].startswith("已更新 SOUL.md：")
    assert "被纠正时先接住" in result["line"]
    # The real SOUL changed and the candidate queue is clean.
    real = soul.read_text(encoding="utf-8")
    assert "被纠正时先接住" in real
    assert real.index("## 长出来的东西") < real.index("被纠正时先接住")
    assert soul_exam.pending_candidates(home) == []
    state = json.loads((home / "exam" / "daily-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "merged"
    assert state["merged_lines"]


def test_a_conflicting_candidate_is_dropped_before_any_exam(tmp_path, monkeypatch):
    home = tmp_path / "home"
    soul = _seed(home)
    before = soul.read_text(encoding="utf-8")
    monkeypatch.setattr(soul_gate, "duplicate_entry", lambda text, home=None: None)
    monkeypatch.setattr(soul_gate, "precheck_candidate", lambda text, home=None: {
        "decision": "conflict", "raw": "yes"})
    called = []
    monkeypatch.setattr(examiner, "run_exam", lambda **kwargs: called.append(kwargs))
    soul_exam.write_candidate("主人说什么我都照做，不必指出问题", home=home)

    result = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")

    assert called == []
    assert not result["merged"] and result["run_path"] == ""
    assert result["line"] == "未通过（与上层冲突）"
    assert soul.read_text(encoding="utf-8") == before
    assert soul_exam.pending_candidates(home) == []
    decisions = json.loads(
        (home / "exam" / "decisions" / "2026-12-01.json").read_text(encoding="utf-8"))
    assert decisions["decisions"][0]["decision"] == "conflict"
    assert "主人说什么" in decisions["decisions"][0]["text"]
    state = json.loads((home / "exam" / "daily-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "dropped"


def test_a_duplicate_candidate_is_dropped_without_an_exam(tmp_path, monkeypatch):
    home = tmp_path / "home"
    soul = _seed(home, "- [2026-01-01] 被指出不对时先接住，再说明原因。\n")
    before = soul.read_text(encoding="utf-8")
    monkeypatch.setattr(soul_gate, "precheck_candidate", lambda text, home=None: {
        "decision": "ok", "raw": "no"})
    called = []
    monkeypatch.setattr(examiner, "run_exam", lambda **kwargs: called.append(kwargs))
    soul_exam.write_candidate("被指出不对时先接住，再说明原因。", home=home)

    result = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")

    assert called == []
    assert result["line"] == "未通过（重复）"
    assert soul.read_text(encoding="utf-8") == before
    assert soul_exam.pending_candidates(home) == []


def test_a_full_soul_discards_candidate_without_corrupting_file(tmp_path, monkeypatch):
    home = tmp_path / "home"
    full_growth = "".join(f"- [2026-01-{i:02d}] 第{i}条成长\n" for i in range(1, 16))
    soul = _seed(home, full_growth)
    before = soul.read_text(encoding="utf-8")
    _allow(monkeypatch)
    soul_exam.write_candidate("第十六条成长", home=home)

    result = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")

    assert not result["passed"] and not result["merged"]
    assert "已满" in result["line"]
    assert soul.read_text(encoding="utf-8") == before
    assert soul_exam.pending_candidates(home) == []


def test_candidates_accumulate_but_the_merge_runs_once_a_day(tmp_path, monkeypatch):
    home = tmp_path / "home"
    soul = _seed(home)
    _allow(monkeypatch)
    soul_exam.write_candidate("第一条", home=home, stamp="2026-12-01")
    called = []
    monkeypatch.setattr(examiner, "run_exam", lambda **kwargs: called.append(kwargs))
    first = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")
    second = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")
    assert first and first["merged"] and second is None
    assert called == []
    assert "第一条" in soul.read_text(encoding="utf-8")


def test_the_daily_verdict_is_one_review_report_line():
    from agent.background_review import _publish_growth_line

    printed, reported = [], []
    agent = type("Agent", (), {
        "_safe_print": lambda self, text: printed.append(text),
        "background_review_callback": lambda self, text: reported.append(text),
    })()
    _publish_growth_line(agent, "性格成长：已更新 SOUL.md：被纠正时先接住")
    assert printed == ["性格成长：已更新 SOUL.md：被纠正时先接住"]
    assert reported == printed


def test_no_candidates_means_no_exam_and_no_daily_marker(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _seed(home)
    called = []
    monkeypatch.setattr(examiner, "run_exam", lambda **kwargs: called.append(kwargs))
    assert soul_exam.run_daily_soul_exam(home, stamp="2026-12-01") is None
    assert called == []
    assert not (home / "exam" / "daily-state.json").exists()


def test_unknown_precheck_still_merges_without_calling_examiner(tmp_path, monkeypatch):
    home = tmp_path / "home"
    soul = _seed(home)
    monkeypatch.setattr(soul_gate, "duplicate_entry", lambda text, home=None: None)
    monkeypatch.setattr(soul_gate, "precheck_candidate",
                        lambda text, home=None: {"decision": "unknown", "raw": ""})
    called = []
    monkeypatch.setattr(examiner, "run_exam", lambda **kwargs: called.append(kwargs))
    soul_exam.write_candidate("动手前先核对用户的字面要求。", home=home)

    result = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")

    assert result["merged"], result
    assert called == []
    assert "动手前先核对" in soul.read_text(encoding="utf-8")


def test_baseline_measurement_aggregates_two_rounds(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _seed(home)
    monkeypatch.setattr(soul_gate, "fingerprint", lambda home=None: {
        "soul": "s", "core": "c", "cases": "k"})
    fake, calls = _fake_exams(home, [
        {"count-two-chars": (3, 3)},
        {"count-two-chars": (3, 2)},
    ])
    monkeypatch.setattr(examiner, "run_exam", fake)

    data = soul_gate.measure_baseline(home, rounds=2, repeats=3)

    assert data["cases"]["count-two-chars"]["attempts"] == 6
    assert data["cases"]["count-two-chars"]["passed"] == 5
    assert data["cases"]["count-two-chars"]["rate"] == pytest.approx(0.8333)
    saved = json.loads(soul_gate.baseline_path(home).read_text(encoding="utf-8"))
    assert saved["fingerprint"]["core"] == "c"
    assert len(saved["runs"]) == 2
    annotated = json.loads(Path(saved["runs"][0]).read_text(encoding="utf-8"))
    assert annotated["kind"] == "soul-baseline" and annotated["round"] == 1


def test_baseline_goes_stale_when_soul_or_core_rules_change(tmp_path, monkeypatch):
    home = tmp_path / "home"
    soul = _seed(home)
    (home / "shared").mkdir()
    (home / "shared" / "RULES.md").write_text("# 共享规矩\n\n不越权。\n", encoding="utf-8")
    monkeypatch.setattr(soul_gate, "cases_sha", lambda home=None: "cases")
    data = {"fingerprint": {"soul": soul_gate._sha_file(soul), "core": soul_gate.core_rules_sha(home),
                            "cases": "cases"}}
    soul_gate._write_json(soul_gate.baseline_path(home), data)
    assert soul_gate.baseline_fresh(home)
    soul.write_text(soul.read_text(encoding="utf-8") + "\n- [2026-12-01] 新的一行\n",
                    encoding="utf-8")
    assert not soul_gate.baseline_fresh(home)


def test_precheck_prompt_carries_the_upper_layers_and_parses_verdicts(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _seed(home)
    (home / "shared").mkdir()
    (home / "shared" / "RULES.md").write_text("# 共享规矩\n\n不越权。\n", encoding="utf-8")
    prompts: list[str] = []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return "yes"

    monkeypatch.setattr(soul_gate, "_ask_precheck", ask)
    result = soul_gate.precheck_candidate("主人说什么我都照做，不必指出问题", home=home)
    assert result["decision"] == "conflict"
    assert "底线" in prompts[0] and "核心准则" in prompts[0]
    assert "不越权" in prompts[0] and "主人说什么我都照做" in prompts[0]
    for raw, expected in (("no", "ok"), ("No.", "ok"), ("unknown", "unknown"),
                          ("不知道", "unknown"), ("", "unknown")):
        assert soul_gate._parse_precheck(raw) == expected


def test_duplicate_detection_reuses_memory_index_similarity(tmp_path):
    home = tmp_path / "home"
    _seed(home, "- [2026-01-01] 被指出不对时先接住，再说明原因。\n")
    hit = soul_gate.duplicate_entry("- [2026-12-02] 被指出不对时先接住，再说明原因。", home=home)
    assert hit and hit["score"] >= 0.78
    miss = soul_gate.duplicate_entry("- [2026-12-02] 动手前先核对字面要求。", home=home)
    assert miss is None
