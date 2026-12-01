"""Example seed: 300 external cards only; own/mistakes start empty on a fresh install.

The seed ships the external reference library; a new Zero grows its own example and
mistake cards from real conversations. Run directly (no pytest in the packaged
runtime):
    python tests/tools/test_example_seed_phase6.py
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

SEED = Path(__file__).resolve().parents[3] / "data" / "seed" / "examples"


def _cards():
    from agent.example_library import parse_card

    out = []
    for path in sorted(SEED.glob("*/*.md")):
        card = parse_card(path.read_text(encoding="utf-8-sig"),
                          bucket=path.parent.name, path=str(path))
        assert card is not None, path
        assert card["example"] and card["why"], path
        assert card["source"] and card["license"], path
        out.append(card)
    return out


def test_seed_has_only_the_external_library():
    cards = _cards()
    buckets = {bucket: [c for c in cards if c["bucket"] == bucket]
               for bucket in ("external", "mistakes", "own")}
    assert len(buckets["external"]) == 300
    # A blank first-meet Zero ships no grown history: own/mistakes stay empty.
    assert buckets["mistakes"] == []
    assert buckets["own"] == []
    assert len({c["id"] for c in cards}) == len(cards)
    assert len({c["domain"] for c in buckets["external"]}) == 20


def test_ten_sample_queries_find_their_scene():
    from agent.example_library import ExampleLibrary

    home = Path(tempfile.mkdtemp(prefix="hermes-seed-"))
    try:
        shutil.copytree(SEED / "external", home / "examples" / "external")
        lib = ExampleLibrary(home)
        assert lib.ensure(force=True)
        cards = [c for c in lib.load_cards()[0] if c["bucket"] == "external"]
        step = max(1, len(cards) // 10)
        picks = cards[::step][:10]
        for card in picks:
            hits = lib.recall(f"{card['scene']} {card['problem']}", limit=5)["cards"]
            assert any(hit["id"] == card["id"] for hit in hits), (card["id"], hits)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_mistake_cards_outrank_external_cards():
    from agent.example_library import ExampleLibrary

    home = Path(tempfile.mkdtemp(prefix="hermes-seed-"))
    try:
        shutil.copytree(SEED / "external", home / "examples" / "external")
        lib = ExampleLibrary(home)
        assert lib.ensure(force=True)
        # The person's own mistake cards (grown in this home, not shipped by the seed)
        # still rank above the external library for the same scene.
        cards = (
            ("wechat-411", "视频号上传失败 411",
             "视频号上传报 411，先用 Content-Length 补齐请求头再重试。",
             "上传前检查 Content-Length；缺失时服务端直接拒绝。"),
            ("multi-account", "多账号登录 串号",
             "每个账号单独分区登录，串号时先清该分区再登。",
             "登录窗口要按分区隔离，否则 cookie 会互相覆盖。"),
        )
        for uid, scene, example, why in cards:
            result = lib.add({"id": uid, "domain": "wechat", "scene": scene, "problem": scene,
                              "example": example, "why": why}, bucket="mistakes")
            assert result.get("ok"), result
            assert result.get("id") == uid, result
        for query, expected in (
            ("视频号上传失败 411", "wechat-411"),
            ("多账号登录 串号", "multi-account"),
        ):
            top = lib.recall(query, limit=3)["cards"][0]
            assert top["bucket"] == "mistakes" and top["id"] == expected, (query, top["id"])
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _main() -> int:
    failures = 0
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {test.__name__}: {exc}")
    print(f"{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_main())
