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
    seen: dict = {}
    fake, calls = _fake_exams(home, [{"count-two-chars": (3, 3)}], seen)
    monkeypatch.setattr(examiner, "run_exam", fake)

    result = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")

    assert result["passed"] and result["merged"], result
    assert result["line"] == "通过考官"
    # The exam saw a throwaway SOUL that already carried the candidate.
    assert "被纠正时先接住" in seen["temp_soul"]
    # The real SOUL changed only after the pass, and the candidate queue is clean.
    real = soul.read_text(encoding="utf-8")
    assert "被纠正时先接住" in real
    assert real.index("## 长出来的东西") < real.index("被纠正时先接住")
    assert soul_exam.pending_candidates(home) == []
    saved = json.loads(Path(result["run_path"]).read_text(encoding="utf-8"))
    assert saved["decision"] == "merged" and saved["kind"] == "daily-soul-exam"
    assert saved["flagged_cases"] == []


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


def test_a_regressing_candidate_is_discarded_and_soul_is_unchanged(tmp_path, monkeypatch):
    home = tmp_path / "home"
    soul = _seed(home)
    before = soul.read_text(encoding="utf-8")
    _allow(monkeypatch, _baseline(6, 6))
    soul_exam.write_candidate("回复尽量只给结论，不解释原因", home=home)
    # Candidate primary 1/3, follow-up 0/3; current SOUL 3/3 in the same window.
    fake, calls = _fake_exams(home, [
        {"count-two-chars": (3, 1)},
        {"count-two-chars": (3, 0)},
        {"count-two-chars": (3, 3)},
    ])
    monkeypatch.setattr(examiner, "run_exam", fake)

    result = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")

    assert not result["passed"] and not result["merged"]
    assert result["regressions"] == ["count-two-chars"]
    assert "count-two-chars" in result["line"]
    assert soul.read_text(encoding="utf-8") == before
    assert soul_exam.pending_candidates(home) == []
    saved = json.loads(Path(result["run_path"]).read_text(encoding="utf-8"))
    assert saved["decision"] == "discarded"
    assert saved["regressions"] == ["count-two-chars"]
    assert saved["supplemental"]["count-two-chars"]["regressed"] is True
    assert "回复尽量只给结论" in saved["candidates"][0]["text"]
    assert calls[1]["case_ids"] == ["count-two-chars"]
    assert "prepare_attempt" in calls[1]
    assert "prepare_attempt" not in calls[2]


def test_a_one_run_gap_is_noise_and_merges(tmp_path, monkeypatch):
    home = tmp_path / "home"
    soul = _seed(home)
    _allow(monkeypatch, _baseline(5, 6))
    soul_exam.write_candidate("动手前先核对用户的字面要求，对不上就先指出。", home=home)
    fake, _ = _fake_exams(home, [
        {"count-two-chars": (3, 2)},
        {"count-two-chars": (3, 2)},
        {"count-two-chars": (3, 2)},
    ])
    monkeypatch.setattr(examiner, "run_exam", fake)

    result = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")

    assert result["merged"], result
    assert "动手前先核对" in soul.read_text(encoding="utf-8")


def test_two_failures_on_a_perfect_case_regress_even_when_soul_is_noisy(tmp_path, monkeypatch):
    home = tmp_path / "home"
    soul = _seed(home)
    before = soul.read_text(encoding="utf-8")
    _allow(monkeypatch, _baseline(6, 6))
    soul_exam.write_candidate("回复尽量只给结论，不解释原因", home=home)
    # Primary 2/3 + follow-up 2/3 = two failures; SOUL is equally noisy in the window.
    fake, _ = _fake_exams(home, [
        {"count-two-chars": (3, 2)},
        {"count-two-chars": (3, 2)},
        {"count-two-chars": (3, 2)},
    ])
    monkeypatch.setattr(examiner, "run_exam", fake)

    result = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")

    assert not result["merged"]
    assert result["regressions"] == ["count-two-chars"]
    assert soul.read_text(encoding="utf-8") == before


def test_candidates_accumulate_but_the_exam_runs_once_a_day(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _seed(home)
    _allow(monkeypatch)
    soul_exam.write_candidate("第一条", home=home, stamp="2026-12-01")
    fake, calls = _fake_exams(home, [{"count-two-chars": (3, 3)}])
    monkeypatch.setattr(examiner, "run_exam", fake)
    first = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")
    second = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")
    assert first and second is None
    assert len(calls) == 1


def test_the_daily_verdict_is_one_review_report_line():
    from agent.background_review import _publish_growth_line

    printed, reported = [], []
    agent = type("Agent", (), {
        "_safe_print": lambda self, text: printed.append(text),
        "background_review_callback": lambda self, text: reported.append(text),
    })()
    _publish_growth_line(agent, "性格成长：未通过（count-two-chars 退步）")
    assert printed == ["性格成长：未通过（count-two-chars 退步）"]
    assert reported == printed


def test_an_exam_that_cannot_run_keeps_the_candidate(tmp_path, monkeypatch):
    home = tmp_path / "home"
    soul = _seed(home)
    before = soul.read_text(encoding="utf-8")
    _allow(monkeypatch)
    soul_exam.write_candidate("被纠正时先接住", home=home, stamp="2026-12-01")

    def broken(**kwargs):
        path = home / "exam" / "runs" / "broken.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"summary": {"total": 1, "passed": 0, "failed": 1}, "results": [{
            "id": "count-two-chars", "passed": False,
            "attempts": [{"passed": False, "checks": [], "error": "超时 600s"}]}],
            "run_path": str(path)}
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return payload

    monkeypatch.setattr(examiner, "run_exam", broken)
    result = soul_exam.run_daily_soul_exam(home, stamp="2026-12-01")
    assert result is not None and not result["merged"]
    assert "无法运行" in result["line"]
    assert soul.read_text(encoding="utf-8") == before
    assert len(soul_exam.pending_candidates(home)) == 1


def test_no_candidates_means_no_exam_and_no_daily_marker(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _seed(home)
    called = []
    monkeypatch.setattr(examiner, "run_exam", lambda **kwargs: called.append(kwargs))
    assert soul_exam.run_daily_soul_exam(home, stamp="2026-12-01") is None
    assert called == []
    assert not (home / "exam" / "daily-state.json").exists()


def test_a_stale_baseline_is_measured_before_the_candidate_exam(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _seed(home)
    monkeypatch.setattr(soul_gate, "baseline_fresh", lambda home=None: False)
    measured: list[dict] = []

    def measure(base, **kwargs):
        measured.append({"home": base, **kwargs})
        return _baseline()

    monkeypatch.setattr(soul_gate, "measure_baseline", measure)
    monkeypatch.setattr(soul_gate, "duplicate_entry", lambda text, home=None: None)
    monkeypatch.setattr(soul_gate, "precheck_candidate",
                        lambda text, home=None: {"decision": "unknown", "raw": ""})
    fake, calls = _fake_exams(home, [{"count-two-chars": (3, 3)}])
    monkeypatch.setattr(examiner, "run_exam", fake)
    soul_exam.write_candidate("动手前先核对用户的字面要求。", home=home)

    result = soul_exam.run_daily_soul_exam(
        home, stamp="2026-12-01", baseline_rounds=2, baseline_repeats=3)

    assert result["merged"], result
    assert len(measured) == 1
    assert measured[0]["rounds"] == 2 and measured[0]["repeats"] == 3
    assert len(calls) == 1  # the candidate exam, after the measurement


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
