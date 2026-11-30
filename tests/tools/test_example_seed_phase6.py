"""Phase 6 example seed: 300 external, 20 real mistakes, 10 own cards.

Run directly (no pytest in the packaged runtime):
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


def test_seed_has_the_first_batch():
    cards = _cards()
    buckets = {bucket: [c for c in cards if c["bucket"] == bucket]
               for bucket in ("external", "mistakes", "own")}
    assert len(buckets["external"]) == 300
    assert len(buckets["mistakes"]) == 20
    assert len(buckets["own"]) == 10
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


def test_real_mistakes_outrank_external_cards():
    from agent.example_library import ExampleLibrary

    home = Path(tempfile.mkdtemp(prefix="hermes-seed-"))
    try:
        for bucket in ("external", "mistakes", "own"):
            shutil.copytree(SEED / bucket, home / "examples" / bucket)
        lib = ExampleLibrary(home)
        assert lib.ensure(force=True)
        for query, expected in (
            ("视频号上传失败 411", "real-17"),
            ("多账号登录 串号", "real-18"),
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
