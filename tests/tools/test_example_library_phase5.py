"""Phase 5 example library: Markdown cards, retrieval, feedback, distillation.

Run directly (no pytest in the packaged runtime):
    python tests/tools/test_example_library_phase5.py
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path


def _home():
    home = Path(tempfile.mkdtemp(prefix="hermes-examples-"))
    return home


def _card(**fields):
    return {key: value for key, value in fields.items()}


def _seed(lib) -> None:
    cases = [
        ("mistakes", _card(id="cover-filter", domain="short-drama", scene="短剧竖屏封面",
                           problem="点击率低", anti="整张脸高饱和滤镜，四行花字堆底部",
                           example="半张脸侧光，只两个字压右下，留大片黑",
                           why="反例没有视觉落点；正例只有一个主体加一句话",
                           pitfall="群像平铺时观众分不清主角，完播掉 12%",
                           result="点击率 2.1% → 6.4%", source="自己的发布数据")),
        ("mistakes", _card(id="wechat-length", domain="distribution", scene="视频号上传",
                           problem="上传失败 411", anti="只带 Content-Type 直接 POST",
                           example="请求头补 Content-Length", why="视频号服务端要求长度才能收流",
                           source="实测")),
        ("mistakes", _card(id="director-axis", domain="director", scene="导演 排站位",
                           problem="越轴穿帮", anti="先写镜头再想人物位置",
                           example="先排人物位置和移动，再写镜头", why="位置先定，视线和道具才接得上",
                           source="排练记录")),
        ("own", _card(id="cover-two-words", domain="short-drama", scene="短剧封面文案",
                      problem="封面字太多没人看", example="只留两个字，压右下角",
                      why="封面在信息流里只有一个视觉落点", hits=2)),
        ("own", _card(id="xhs-note", domain="distribution", scene="小红书发笔记",
                      problem="接口签名失败", example="页面里走 axios，带 XYS_ 签名",
                      why="直连 API 拿不到页面上下文的签名", source="实测")),
        ("own", _card(id="wechat-multi", domain="distribution", scene="多账号同时登录视频号",
                      problem="登录窗口误判成功", example="一账号一分区，登录后核对账号名",
                      why="窗口关掉不等于登录成功", source="踩坑记录")),
        ("own", _card(id="cover-group", domain="short-drama", scene="短剧封面群像",
                      problem="群像分不清主角", example="三人前后错位，焦点只给中间",
                      why="关系并列时用位置差建立主次")),
        ("external", _card(id="ext-light", domain="photo", scene="人像布光",
                           problem="面部平", example="侧前方 45 度主光加反光板",
                           why="侧光给鼻梁和下颌留阴影，脸才有体积", license="CC0",
                           source="https://example.com/light")),
        ("external", _card(id="ext-hook", domain="short-drama", scene="短剧前三秒钩子",
                           problem="开头留不住人", example="第一句就抛冲突，不解释背景",
                           why="观众前 3 秒决定划不划走", license="CC0",
                           source="https://example.com/hook")),
        ("external", _card(id="ext-color", domain="photo", scene="色彩分级",
                           problem="画面脏", example="先统一白平衡，再压高光",
                           why="白平衡不统一时，后面加的风格都会互相打架", license="CC0",
                           source="https://example.com/color")),
    ]
    for bucket, card in cases:
        if bucket == "external":
            # external is created by placing files directly (importers write there).
            target = lib.root / "external" / f"{card['id']}.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(lib._render_card({**card, "status": "active", "weight": 1.0,
                                                "hits": 0, "rejects": 0, "created": "2026-11-01"}),
                              encoding="utf-8")
        else:
            assert lib.add(card, bucket=bucket)["ok"], card
    lib.rebuild()


def test_ten_cards_recall_by_scene_and_mistakes_first():
    home = _home()
    try:
        from agent.example_library import ExampleLibrary

        lib = ExampleLibrary(home)
        _seed(lib)
        status = lib.status()
        assert status["cards"] == 10, status

        result = lib.recall("短剧封面 点击率", limit=3)
        assert result["ok"] and result["count"]
        assert result["cards"][0]["bucket"] == "mistakes", [c["bucket"] for c in result["cards"]]
        assert "visual" not in result["text"]

        assert "Content-Length" in lib.recall("视频号上传失败", limit=2)["text"]
        assert "先排人物位置" in lib.recall("导演 站位 越轴", limit=2)["text"]
        assert "XYS_" in lib.recall("小红书 签名", limit=2)["text"]
        assert (lib.root / "INDEX.md").exists()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_deleted_index_rebuilds_and_hand_edit_is_absorbed():
    home = _home()
    try:
        from agent.example_library import ExampleLibrary

        lib = ExampleLibrary(home)
        _seed(lib)
        (lib.index_path).unlink()
        assert "Content-Length" in lib.recall("视频号上传", limit=2)["text"]
        assert lib.index_path.exists()

        card = lib.root / "own" / "hand-written.md"
        card.write_text(
            "---\nid: hand-written\ndomain: ops\nweight: 1.4\n---\n"
            "## 场景：发布前自检\n## 问题：漏检查\n## 正例：先跑 dryRun 再真发\n"
            "## 为什么：真发不可逆\n", encoding="utf-8")
        fresh = ExampleLibrary(home)
        assert "dryRun" in fresh.recall("发布前自检", limit=2)["text"]
        assert "dryRun" in fresh.recall("漏检查", limit=2)["text"]
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_feedback_updates_card_and_external_is_read_only():
    home = _home()
    try:
        from agent.example_library import ExampleLibrary

        lib = ExampleLibrary(home)
        _seed(lib)
        own = lib.recall("小红书 签名", limit=1)["cards"][0]
        before = lib._find(own["uid"])
        result = lib.feedback(own["uid"], "unhelpful", "这条太旧")
        assert result["ok"] and result["weight"] < before["weight"]
        after = lib._find(own["uid"])
        assert after["rejects"] == 1 and after["hits"] == before["hits"]

        external = lib.recall("人像布光", limit=1)["cards"][0]
        assert external["bucket"] == "external"
        blocked = lib.feedback(external["uid"], "helpful")
        assert not blocked["ok"] and "只读" in blocked["error"]
        assert (Path(external["path"]).read_text(encoding="utf-8").count("hits: 0")) == 1
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_duplicate_add_absorbs_into_existing_card():
    home = _home()
    try:
        from agent.example_library import ExampleLibrary

        lib = ExampleLibrary(home)
        winner = lib.add(_card(
            id="cover-a", domain="short-drama",
            scene="用户要短剧封面文案，并说「越详细越好」",
            problem="把「越详细越好」理解成输出要详细，于是拿方法论罗列代替交付物。",
            example="第一句直接给两个字和位置，再展开理由。",
            why="框架清单看起来专业，实际是把判断推回给用户。", hits=3), bucket="own")
        loser = lib.add(_card(
            id="cover-b", domain="short-drama",
            scene="写短剧封面文案，用户强调越详细越好。",
            problem="把「越详细越好」误读成输出要详细，用方法论罗列代替交付物。",
            example="第一句直接给两个字和位置，再展开理由和备选。",
            why="框架清单看着专业，实际是把判断推回给用户。", hits=1,
            pitfall="群像平铺时主角不突出"), bucket="own")
        assert winner["ok"] and loser["ok"], (winner, loser)
        assert loser["duplicate"] is True and loser["id"] == "cover-a", loser
        assert len(list((lib.root / "own").glob("*.md"))) == 1
        kept = lib._find("own:cover-a")
        assert kept is not None and kept["hits"] == 4, dict(kept) if kept else None
        assert "群像平铺" in (lib.root / "own" / "cover-a.md").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_distill_merges_hand_written_near_duplicates_into_archive():
    home = _home()
    try:
        from agent.example_library import ExampleLibrary

        lib = ExampleLibrary(home)
        lib.ensure()
        first = lib.add(_card(id="cover-a", domain="short-drama", scene="短剧封面",
                              problem="点击率低", example="半张脸侧光，留大片黑",
                              why="单一视觉落点", hits=3), bucket="own")
        assert first["ok"]
        # A hand-written card bypasses add(): only distill can catch it.
        card = _card(id="cover-b", domain="short-drama", scene="短剧封面",
                     problem="点击率低", example="半张脸侧光，留大片黑，只两个字",
                     why="单一视觉落点，字少")
        target = lib.root / "own" / "cover-b.md"
        target.write_text(lib._render_card({**card, "status": "active", "weight": 1.0,
                                            "hits": 1, "rejects": 0, "created": "2026-11-01"}),
                          encoding="utf-8")

        result = lib.distill()
        assert result["ok"] and result["merged"] == 1, result
        archive = list((lib.root / "archive").glob("*.md"))
        assert len(archive) == 1
        text = archive[0].read_text(encoding="utf-8")
        assert "status: merged" in text and "merged_into: cover-a" in text
        kept = lib._find("own:cover-a")
        assert kept is not None and kept["hits"] == 4, dict(kept) if kept else None
        assert len(list((lib.root / "own").glob("*.md"))) == 1
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_card_fields_roundtrip():
    home = _home()
    try:
        from agent.example_library import ExampleLibrary

        lib = ExampleLibrary(home)
        card = _card(id="full", domain="short-drama", scene="竖屏封面",
                     problem="没有落点", anti="花字堆满", example="两个字压右下",
                     why="信息流只看得见一处", alternative="三人前后错位",
                     switch="人物超过两个且关系并列", pitfall="群像平铺掉完播",
                     result="2.1% → 6.4%", boundary="9:16", source="主人改定",
                     license="自有", images="assets/cover.jpg")
        assert lib.add(card, bucket="own")["ok"]
        hit = lib.recall("竖屏封面 没有落点", limit=1)["cards"][0]
        for key in ("alternative", "switch", "pitfall", "result", "boundary",
                    "source", "license", "images"):
            assert hit[key] == card[key], (key, hit[key], card[key])
        assert "备选做法" in lib.recall("竖屏封面", limit=1)["text"]
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_explicit_example_request_injects_core_recall():
    home = _home()
    try:
        from agent.example_library import ExampleLibrary

        lib = ExampleLibrary(home)
        assert lib.add({"scene": "封面选择", "example": "先给三个方向再挑",
                        "why": "把判断权留在人手里", "domain": "导演"}, bucket="own")["ok"]

        import hermes_constants

        original = hermes_constants.get_hermes_home
        hermes_constants.get_hermes_home = lambda: home
        try:
            from agent.turn_context import _example_recall_text

            text = _example_recall_text("给我看一个以前类似的封面案例")
            # Its own shell: reference material, never "authoritative memory".
            assert "<example-reference>" in text and "三个方向" in text
            assert "不是规定" in text and "authoritative" not in text
            # The same card is not injected twice in one session.
            seen: set = set()
            first = _example_recall_text("给我看一个以前类似的封面案例", seen)
            assert "三个方向" in first
            assert _example_recall_text("给我看一个以前类似的封面案例", seen) == ""
            # No explicit ask: stay quiet instead of flooding the turn.
            assert _example_recall_text("直接帮我把这条文案写完") == ""
            assert _example_recall_text("例子") == ""
            # Narrowed trigger words: "参考 / 上次 / 类似" no longer count, the explicit
            # ask still does.
            from agent.turn_context import _EXAMPLE_REQUEST_WORDS

            for quiet in ("参考一下这个方案", "上次那个方案", "类似的做法", "以前是这么干的"):
                assert not any(word in quiet for word in _EXAMPLE_REQUEST_WORDS), quiet
            for ask in ("有没有类似的案例", "以前是怎么做的", "给我看个例子"):
                assert any(word in ask for word in _EXAMPLE_REQUEST_WORDS), ask
        finally:
            hermes_constants.get_hermes_home = original
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_profile_sees_own_cards_before_launch_library():
    root = _home()
    try:
        from agent.example_library import ExampleLibrary

        shared = ExampleLibrary(root)
        assert shared.add({"id": "shared-cover", "scene": "短剧封面决定点击",
                           "example": "半张脸侧光，两个字压右下",
                           "why": "信息流只留一个视觉落点", "domain": "短剧"}, bucket="own")["ok"]
        assert shared.add({"id": "shared-mistake", "scene": "短剧封面花字堆满",
                           "example": "标题只留冲突句，画面留白",
                           "why": "字多时观众找不到主角", "domain": "短剧"}, bucket="mistakes")["ok"]

        profile = root / "profiles" / "director"
        own = ExampleLibrary(profile)
        assert own.add({"id": "own-cover", "scene": "短剧封面先定情绪",
                        "example": "先选情绪词，再决定画面",
                        "why": "情绪是观众点开的理由", "domain": "短剧"}, bucket="own")["ok"]

        result = own.recall("短剧封面", limit=3)
        ids = [card["id"] for card in result["cards"]]
        assert ids.index("shared-mistake") == 0, ids  # mistakes stay first
        assert ids.index("own-cover") < ids.index("shared-cover"), ids  # own beats shared
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_injected_card_is_scored_on_the_next_turn():
    home = _home()
    try:
        from agent.example_library import ExampleLibrary
        from agent.turn_context import _record_example_feedback

        lib = ExampleLibrary(home)
        assert lib.add({"id": "cover-auto", "scene": "短剧封面", "problem": "点击率低",
                        "example": "半张脸侧光", "why": "单一视觉落点"}, bucket="own")["ok"]
        card = lib.recall("短剧封面", limit=1)["cards"][0]

        class _Agent:
            pass

        agent = _Agent()
        agent._example_pending_feedback = [(str(lib.home), card["uid"])]
        _record_example_feedback(agent, "不对，这个封面方案太暗了")
        after = ExampleLibrary(home)._find(card["uid"])
        assert after is not None and after["rejects"] == 1 and after["hits"] == 0
        assert agent._example_pending_feedback == []

        agent._example_pending_feedback = [(str(lib.home), card["uid"])]
        _record_example_feedback(agent, "就按这个方向来")
        after = ExampleLibrary(home)._find(card["uid"])
        assert after is not None and after["hits"] == 1 and after["rejects"] == 1
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_repeatedly_rejected_card_retires_to_archive():
    home = _home()
    try:
        from agent.example_library import ExampleLibrary

        lib = ExampleLibrary(home)
        assert lib.add({"id": "bad-card", "scene": "短剧封面", "problem": "没人点",
                        "example": "满屏花字", "why": "没有视觉落点",
                        "rejects": 3, "hits": 0, "weight": 1.2}, bucket="own")["ok"]

        result = lib.retire_negative()

        assert result["ok"] and result["retired"] == 1, result
        assert not (lib.root / "own" / "bad-card.md").exists()
        archived = lib.root / "archive" / "own-bad-card.md"
        assert archived.exists()
        text = archived.read_text(encoding="utf-8")
        assert "status: retired" in text and "retired_at:" in text
        assert all(card.get("id") != "bad-card" for card in lib.recall("短剧封面", limit=5)["cards"])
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
