"""所有机器人共用的文件层共享记忆。

一个安装下所有 profile（默认的 Zero + 每个领域机器人）都读同一份
``<root>/shared``：

  USER.md            主人画像（相处中累积，所有机器人可读、可补充观察）
  USER-REFERENCE.md  画像参考：怎么读、怎么积累、哪些不能碰
  RULES.md           共享规矩（只有主人能改，经 Zero 执行）
  BOTS.md            机器人名册（自动生成：谁负责什么、会什么）
  notes/<bot>.md     每个机器人自己的对接笔记，所有机器人可读
  proposals/         对共享规矩的改动提议，等主人批准
  archive/           画像/规矩被整体替换前的旧版本
  audit.log          谁在什么时候写了什么

权限边界：
  * 画像通过相处累积：任何机器人可以追加观察（profile_add），默认 Zero
    的 USER.md 新增条目也会自动并进来；整体重写只允许 Zero 且要主人批准。
  * 规矩只允许 Zero 在主人明确批准后改；其他机器人只能提议。
  * 机器人之间不能互改记忆：写自己 profile 之外的文件会被工具层挡住。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from hermes_constants import get_default_hermes_root, get_hermes_home, profile_name_for_home

logger = logging.getLogger(__name__)

SHARED_DIRNAME = "shared"
USER_FILE = "USER.md"
REFERENCE_FILE = "USER-REFERENCE.md"
RULES_FILE = "RULES.md"
ROSTER_FILE = "BOTS.md"
PROFILE_SECTION = "## 相处积累"
MAX_USER_CHARS = 24000
MAX_RULE_CHARS = 12000
MAX_NOTE_CHARS = 4000
MAX_PROFILE_ADD = 1000

DEFAULT_USER = """# 主人画像（共享正本）

> 这份画像所有机器人都能读，也只有这一份正本。
> 任何机器人记下关于主人的事实，都直接写进下面的「相处积累」，带日期和记录人。
> 整体重写只允许 Zero，并且要主人明确同意。

## 基本信息

- 称呼：主人

## 偏好与习惯

- 还没有积累。

## 相处积累

"""

DEFAULT_REFERENCE = """# 用户画像参考

这份文件说明共享画像怎么用、怎么长。

## 正本在哪

- `shared/USER.md` 是所有机器人共用的主人画像正本，也是唯一一份。
- 机器人的 USER 记忆工具直接写这份正本，不再另存本地副本。
- 每条记录带日期和记录人，重置时只清这个机器人自己写的那几条。

## 画像怎么积累

1. 相处中发现主人稳定的事实、偏好、禁区，直接用记忆工具记下（目标 `user`），
   每条会带上日期和记录人。
2. 只有画像已经乱到需要重排时，才由 Zero 在主人明确同意后整体重写。

## 一份好画像包含什么

- 称呼、沟通习惯
- 正在做的项目、工作区、不能碰的东西
- 稳定的偏好和反感
- 明确说过的规矩（发布前确认、只读目录等）
- 最近发生、会影响协作的事

不写：一次性的情绪、没有根据的猜测、账号密码、Cookie、Token、API Key。

## 更新边界

- 画像：可以靠相处累积，任何机器人都能用记忆工具（目标 `user`）补充观察。
- 共享规矩：只有主人能改；机器人可以用记忆工具（目标 `proposal`）提议，Zero 在主人批准后应用。
- 别的机器人的记忆：不能跨权限修改；需要改就告诉主人，由主人决定。

## 模板

```markdown
## 基本信息
- 称呼：

## 工作与项目
-

## 偏好与禁区
-

## 明确说过的规矩
-

## 相处积累
- 2026-01-01 · 机器人：观察到的事
```
"""

DEFAULT_RULES = r"""# 共享规矩（最高权力：主人）

1. 主人是唯一最高权力。共享规矩只能由主人决定，机器人只能提议。
2. 共享画像靠相处累积：可以追加观察，但整体重写要主人同意。
3. 每个机器人只写自己的对接笔记；所有人的笔记和名册都能读。
4. 拿不准是不是越权时，停下来问主人，不要先做再解释。
5. 主人之下 Zero 统筹全局：活由 Zero 拿主意和分派，Hermes 和其他机器人按 Zero 的安排做事、做完向 Zero 交差。Zero 也不能越过主人。
"""


def _now() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


def _day() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def _file_stamp() -> str:
    return datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")


def _read(path: Path, limit: int = 0, *, tail: bool = False) -> str:
    """Read a shared file, optionally clipped.

    ``tail=True`` keeps the newest end of a long file (profiles and notes append, so
    the newest facts live at the bottom); the default keeps the original head clip.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return ""
    if limit and len(text) > limit:
        if tail:
            marker = "…（更早的已省略）\n"
            room = limit - len(marker)
            if room <= 0:
                return text[-limit:]
            cut = text[-room:]
            newline = cut.find("\n")
            if newline != -1:
                cut = cut[newline + 1:]
            return marker + cut.lstrip()
        return text[:limit].rstrip() + "\n…（截断）"
    return text


def _without_quoted_lines(text: str) -> str:
    """Drop ``>`` explanation lines (template/roster headers) from a block headed for the prompt."""
    return "\n".join(line for line in (text or "").splitlines()
                     if not line.lstrip().startswith(">"))


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _append(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _norm(path: Any) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def _under(path: Any, base: Any) -> bool:
    try:
        child, parent = _norm(path), _norm(base)
    except (OSError, ValueError):
        return False
    return child == parent or child.startswith(parent + os.sep)


def _one_line(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text[:limit].rstrip()


def _yaml_field(text: str, key: str) -> str:
    m = re.search(rf"^{re.escape(key)}:[ \t]*(.*)$", text or "", re.M)
    if not m:
        return ""
    value = m.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        try:
            return json.loads(value) if value[0] == '"' else value[1:-1]
        except Exception:
            return value[1:-1]
    return value


def _soul_temperament(directory: Path, limit: int = 260) -> str:
    """A short verbatim excerpt of a bot's SOUL.md: its opening sentence plus the
    bold headings of its traits, so other bots judge its character for themselves
    instead of reading a fixed description."""
    text = _read(directory / "SOUL.md", limit=6000).split("## 长出来的东西", 1)[0]
    body = [line.strip() for line in text.splitlines()
            if line.strip() and not line.strip().startswith(("#", ">"))]
    if not body:
        return ""
    opening = re.split(r"(?<=[.!?。！？])\s", body[0], maxsplit=1)[0]
    traits = [m.group(1).strip().rstrip(".。") for line in body
              for m in [re.match(r"^[-*]\s*\*\*([^*]+)\*\*", line)] if m]
    joined = " ".join([opening] + [f"{t}." for t in traits])
    return joined if len(joined) <= limit else joined[: limit - 1] + "…"


def _profile_identity(directory: Path) -> bool:
    return any((directory / name).exists() for name in
               ("config.yaml", "SOUL.md", "profile.yaml", "state.db", "auth.json"))


def _clean_memory_entry(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text or "").strip()


def shared_actor_label(home: str | Path | None = None) -> str:
    """Name this bot writes alongside its observations: default is Hermes, zero is Zero."""
    try:
        name = (profile_name_for_home(Path(home)) if home is not None
                else profile_name_for_home(get_hermes_home()))
    except Exception:
        name = None
    if not name or name == "default":
        return "Hermes"
    return "Zero" if name == "zero" else name


def same_shared_actor(left: str, right: str) -> bool:
    """``default`` and ``Hermes`` name the same bot (older lines used 爱马仕)."""
    left, right = (left or "").strip(), (right or "").strip()
    if not left or not right:
        return False
    norm = lambda value: "Hermes" if value in {"Hermes", "爱马仕", "default"} else value
    return norm(left) == norm(right)


def profile_entries(raw: str) -> list[str]:
    """The bullets under ``## 相处积累``, without their leading ``- ``."""
    entries: list[str] = []
    current = ""
    in_section = False
    for line in (raw or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            if in_section:
                break
            in_section = stripped == PROFILE_SECTION
            continue
        if not in_section:
            continue
        if stripped.startswith("- "):
            if current:
                entries.append(current)
            current = stripped[2:].strip()
        elif stripped and current:
            current = f"{current} {stripped}"
    if current:
        entries.append(current)
    return entries


def write_profile_entries(raw: str, entries: list[str]) -> str:
    """Rewrite only the ``## 相处积累`` section; headings and basic info stay verbatim."""
    body = "\n".join(f"- {entry}" for entry in entries if entry)
    head = (raw or "").find(PROFILE_SECTION)
    if head < 0:
        prefix = (raw or "").rstrip()
        text = (prefix + "\n\n" if prefix else "") + PROFILE_SECTION + "\n\n"
        tail = ""
    else:
        after = head + len(PROFILE_SECTION)
        nxt = (raw or "").find("\n## ", after)
        tail = raw[nxt:] if nxt >= 0 else ""
        text = raw[:head] + PROFILE_SECTION + "\n\n"
    if body:
        text += body + "\n"
    if tail:
        text += "\n" + tail.lstrip("\n")
    return text


def profile_entry_actor(entry: str) -> str:
    """The bot named in a bullet's ``date · actor：`` marker, or "" when it has none."""
    text = (entry or "").strip()
    match = re.match(r"^\d{4}-\d{2}-\d{2} · (.+?)(?:（[^）]*）|：|$)", text)
    if not match:
        return ""
    actor = match.group(1).strip()
    if actor.startswith("来自 ") and actor.endswith(" 的记忆"):
        actor = actor[3:-4].strip()
    return actor


def profile_entry_body(entry: str) -> str:
    """The fact text of a bullet without its marker (for duplicate detection)."""
    text = (entry or "").strip()
    match = re.match(r"^\d{4}-\d{2}-\d{2} · ", text)
    if not match:
        return text
    rest = text[match.end():]
    marker = re.match(r"^(?:来自 .+? 的记忆|.+?（[^）]*）|.+?)：", rest)
    return rest[marker.end():].strip() if marker else rest


class SharedMemory:
    """一个安装下所有机器人共用的共享记忆。"""

    def __init__(self, root: str | Path | None = None,
                 actor_home: str | Path | None = None,
                 actor: str | None = None) -> None:
        self._root = Path(root) if root is not None else None
        self._actor_home = Path(actor_home) if actor_home is not None else None
        self._actor = actor

    @property
    def root(self) -> Path:
        return self._root if self._root is not None else get_default_hermes_root()

    @property
    def actor_home(self) -> Path:
        return self._actor_home if self._actor_home is not None else get_hermes_home()

    @property
    def actor(self) -> str:
        if self._actor:
            return self._actor
        try:
            return profile_name_for_home(self.actor_home) or "default"
        except Exception:
            return "default"

    @property
    def directory(self) -> Path:
        return self.root / SHARED_DIRNAME

    def path(self, name: str) -> Path:
        return self.directory / name

    # ── 初始化 ────────────────────────────────────────────────────────────

    def ensure(self) -> "SharedMemory":
        directory = self.directory
        for child in ("notes", "proposals", "archive"):
            (directory / child).mkdir(parents=True, exist_ok=True)
        self._seed(USER_FILE, DEFAULT_USER)
        self._seed(REFERENCE_FILE, DEFAULT_REFERENCE)
        self._seed(RULES_FILE, DEFAULT_RULES)
        self.refresh_roster()
        return self

    def _seed(self, name: str, content: str) -> None:
        target = self.path(name)
        if not target.exists():
            _write_atomic(target, content)

    # ── 画像 ──────────────────────────────────────────────────────────────

    def profile_text(self) -> str:
        return _read(self.path(USER_FILE), limit=MAX_USER_CHARS)

    def user_prompt_text(self, *, limit: int = 2500) -> str:
        """The shared profile tail that goes into the prompt (one copy, no local duplicate)."""
        return _without_quoted_lines(
            _read(self.path(USER_FILE), limit=limit, tail=True)).strip()

    def profile_add(self, text: str, *, kind: str = "观察") -> dict[str, Any]:
        """任何机器人补一条对主人的观察；这是画像随相处积累的正常路径。"""
        from agent.review_signals import writes_blocked

        if writes_blocked():
            return {"ok": False, "error": "测试模式，不写入长期记忆", "reason": "test_mode"}
        from agent.redact import redact_for_persistence

        entry = redact_for_persistence(_one_line(text, MAX_PROFILE_ADD))
        if len(entry) < 2:
            return {"ok": False, "error": "要写一条具体的观察。"}
        self.ensure()
        profile_path = self.path(USER_FILE)
        current = _read(profile_path)
        known = {profile_entry_body(item) for item in profile_entries(current)}
        if entry in known:
            return {"ok": True, "duplicate": True, "path": str(profile_path), "actor": self.actor}
        line = f"- {_day()} · {self.actor}（{kind}）：{entry}\n"
        if "## 相处积累" in current:
            text = current if current.endswith("\n") else current + "\n"
            text += line
        else:
            text = current.rstrip() + "\n\n## 相处积累\n\n" + line
        _write_atomic(profile_path, text)
        self._audit("profile_add", "user", entry[:200])
        return {"ok": True, "path": str(profile_path), "actor": self.actor, "entry": line.strip()}

    def profile_replace(self, content: str, *, confirm: bool = False,
                        approve: Optional[Callable[[str], Optional[str]]] = None) -> dict[str, Any]:
        """整体重写画像：只有主机器人 Zero，且要主人批准。"""
        if self.actor != "zero":
            return {"ok": False, "error": "越权：画像整体重写只允许主机器人 Zero；你可以用 profile_add 补充观察。"}
        text = (content or "").strip()
        if len(text) < 20:
            return {"ok": False, "error": "新画像太短，至少要能看出主人是谁。"}
        if len(text) > MAX_USER_CHARS:
            return {"ok": False, "error": f"新画像超过 {MAX_USER_CHARS} 字，先精简。"}
        if not text.startswith("#"):
            text = "# 主人画像（共享正本）\n\n" + text
        if not text.endswith("\n"):
            text += "\n"
        archive = self.directory / "archive" / f"{Path(USER_FILE).stem}-{_file_stamp()}.md"
        if not confirm:
            return {"ok": True, "dry_run": True, "target": USER_FILE,
                    "preview": text[:800], "archive": str(archive),
                    "note": "还没写入；主人同意后再 confirm=true。"}
        denied = self._approve("共享记忆 USER.md（主人画像整体重写）", approve)
        if denied:
            return {"ok": False, "error": denied, "target": USER_FILE}
        self._archive_and_write(USER_FILE, text, archive)
        self._audit("profile_replace", "user", f"rewrote {USER_FILE}")
        return {"ok": True, "target": USER_FILE, "path": str(self.path(USER_FILE)),
                "archive": str(archive), "note": "画像已整体替换。"}

    # ── 笔记 ──────────────────────────────────────────────────────────────

    def note(self, text: str, *, topic: str = "") -> dict[str, Any]:
        """写自己的对接笔记；所有机器人都能读，别人不能替你写。"""
        from agent.review_signals import writes_blocked

        if writes_blocked():
            return {"ok": False, "error": "测试模式，不写入长期记忆", "reason": "test_mode"}
        body = (text or "").strip()
        if len(body) < 2:
            return {"ok": False, "error": "笔记内容不能为空。"}
        if len(body) > MAX_NOTE_CHARS:
            return {"ok": False, "error": f"一条笔记不要超过 {MAX_NOTE_CHARS} 字。"}
        self.ensure()
        lane = self.directory / "notes" / f"{self.actor}.md"
        head = f"## {_now()}" + (f" · {_one_line(topic, 60)}" if topic.strip() else "")
        lane.parent.mkdir(parents=True, exist_ok=True)
        if not lane.exists():
            _write_atomic(lane, f"# {self.actor} 的对接笔记\n\n")
        _append(lane, f"{head}\n\n{body}\n\n")
        self._audit("note", "notes", f"{self.actor}: {_one_line(topic, 60) or body[:80]}")
        return {"ok": True, "path": str(lane), "actor": self.actor}

    # ── 规矩提议 / 应用 ────────────────────────────────────────────────────

    def propose(self, target: str, content: str, *, reason: str = "") -> dict[str, Any]:
        target = (target or "").strip().lower()
        if target != "rules":
            return {"ok": False, "error": "只能提议改共享规矩（target=rules）。画像请直接用 profile_add 补充观察。"}
        body = (content or "").strip()
        if len(body) < 4:
            return {"ok": False, "error": "提议内容不能为空。"}
        if len(body) > MAX_RULE_CHARS:
            return {"ok": False, "error": f"提议内容超过 {MAX_RULE_CHARS} 字。"}
        self.ensure()
        pid = f"{_file_stamp()}-{self.actor}-rules-{uuid.uuid4().hex[:6]}"
        path = self.directory / "proposals" / f"{pid}.md"
        text = (
            "# 提议：改共享规矩\n"
            f"- id: {pid}\n"
            f"- 提议人: {self.actor}\n"
            f"- 时间: {_now()}\n"
            "- 目标: rules\n"
            f"- 理由: {_one_line(reason, 300) or '（未写）'}\n"
            "- 状态: pending\n\n"
            "## 提议内容\n\n"
            f"{body}\n"
        )
        _write_atomic(path, text)
        self._audit("propose", "rules", f"{self.actor}: {_one_line(reason, 120) or pid}")
        return {"ok": True, "id": pid, "path": str(path), "status": "pending",
                "note": "已记下提议。共享规矩只能由主人在明确同意后让 Zero 应用。"}

    def apply(self, *, target: str = "", content: str = "", proposal: str = "",
              confirm: bool = False,
              approve: Optional[Callable[[str], Optional[str]]] = None) -> dict[str, Any]:
        """应用共享规矩改动：只有 Zero，且要主人批准。"""
        if self.actor != "zero":
            return {"ok": False, "error": "越权：共享规矩只能由主机器人 Zero 在主人批准后修改；你可以用 propose 提议。"}
        target = (target or "").strip().lower()
        proposal_id = _safe_id(proposal)
        prop_path: Optional[Path] = None
        if proposal_id:
            prop_path = self.directory / "proposals" / f"{proposal_id}.md"
            if not prop_path.is_file():
                return {"ok": False, "error": f"找不到提议：{proposal_id}"}
            parsed = _parse_proposal(_read(prop_path))
            target = parsed.get("target") or target or "rules"
            if not content:
                content = parsed.get("content") or ""
        if target != "rules":
            return {"ok": False, "error": "只能应用共享规矩（target=rules）。画像改动请用 profile_add 或 profile_replace。"}
        body = (content or "").strip()
        if len(body) < 4:
            return {"ok": False, "error": "要应用的新规矩不能为空。"}
        if len(body) > MAX_RULE_CHARS:
            return {"ok": False, "error": f"新规矩超过 {MAX_RULE_CHARS} 字。"}
        if not body.startswith("#"):
            body = "# 共享规矩（最高权力：主人）\n\n" + body
        if not body.endswith("\n"):
            body += "\n"
        archive = self.directory / "archive" / f"{Path(RULES_FILE).stem}-{_file_stamp()}.md"
        if not confirm:
            return {"ok": True, "dry_run": True, "target": RULES_FILE,
                    "preview": body[:800], "archive": str(archive),
                    "proposal": proposal_id or None,
                    "note": "还没写入；主人同意后再 confirm=true。"}
        denied = self._approve("共享记忆 RULES.md（所有机器人共用的规矩）", approve)
        if denied:
            return {"ok": False, "error": denied, "target": RULES_FILE}
        self._archive_and_write(RULES_FILE, body, archive)
        if prop_path is not None:
            _mark_proposal(prop_path, "accepted")
        self._audit("apply", "rules", f"applied {proposal_id or 'direct content'}")
        return {"ok": True, "target": RULES_FILE, "path": str(self.path(RULES_FILE)),
                "archive": str(archive), "proposal": proposal_id or None,
                "note": "共享规矩已更新；最先提到它的 robot 会从下一次会话开始读到。"}

    def proposals(self) -> list[dict[str, Any]]:
        folder = self.directory / "proposals"
        if not folder.is_dir():
            return []
        rows = []
        for path in sorted(folder.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
            parsed = _parse_proposal(_read(path))
            rows.append({
                "id": path.stem,
                "actor": parsed.get("actor") or "",
                "target": parsed.get("target") or "",
                "reason": parsed.get("reason") or "",
                "status": parsed.get("status") or "pending",
                "content": _one_line(parsed.get("content") or "", 500),
            })
        return rows

    # ── 名册 ──────────────────────────────────────────────────────────────

    def roster_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        profiles = self.root / "profiles"
        if profiles.is_dir():
            for directory in sorted(profiles.iterdir(), key=lambda p: p.name.lower()):
                if not directory.is_dir() or directory.name.startswith("."):
                    continue
                if not _profile_identity(directory):
                    continue
                rows.append(self._roster_row(directory.name, directory))
        # Zero 排第一；default 就是 Hermes（会话页那个），和 Zero 一样是这台电脑上的
        # agent，必须在名册里，否则两边都不知道对方存在、没法互相派活。
        if _profile_identity(self.root):
            rows.append(self._roster_row("default", self.root, is_default=True))
        rows.sort(key=lambda row: (row["id"] != "zero", row["id"] != "default", row["id"].lower()))
        return rows

    def _roster_row(self, profile_id: str, directory: Path, *, is_default: bool = False) -> dict[str, Any]:
        meta_text = _read(directory / "profile.yaml", limit=8000)
        display = _yaml_field(meta_text, "display_name") or _yaml_field(meta_text, "title") or (
            "Hermes" if is_default else profile_id)
        # A purpose line only when the owner wrote one; no canned fallback, so the
        # roster never hands the model a sentence to recite about a bot.
        purpose = _yaml_field(meta_text, "description")
        temperament = _soul_temperament(directory)
        skills_dir = directory / "skills"
        skills = sorted(p.name for p in skills_dir.iterdir() if (p / "SKILL.md").is_file()) \
            if skills_dir.is_dir() else []
        if is_default:
            # The default home's skills/ is the whole installed library, not a
            # bot's own kit; listing it would flood the roster.
            skills = []
        packs: list[str] = []
        recipe = self.root / "bot-recipes" / f"{profile_id}.json"
        try:
            data = json.loads(recipe.read_text(encoding="utf-8"))
            if isinstance(data.get("packs"), list):
                packs = [str(p) for p in data["packs"] if str(p).strip()]
        except Exception:
            pass
        return {"id": profile_id, "display_name": display, "purpose": _one_line(purpose, 300),
                "temperament": temperament, "skills": skills, "packs": packs, "home": str(directory)}

    def roster_text(self) -> str:
        lines = [
            "# 机器人名册（自动生成）",
            "",
            "> 所有机器人共用。想知道谁负责什么就看这里；派活时用下面的 id。",
            "> 这份文件由机器人自动刷新，不要手改。",
            "",
            "下面每个机器人后面是它灵魂里写的性子（原文摘录），再后面是主人给它定的分工。"
            "分工决定活归谁：一件事落在别人的分工里，就交给它去做，用 `message_agent`（Hermes 写 `hermes`，Zero 写 `zero`），"
            "把要做什么、素材在哪、要交出什么说清楚，做完你来验收再交给主人。它的技能、工具和习惯是照这份分工配的，"
            "它来做比你自己临时摸索更快更稳；主人说“交给它”“它负责这块”时，指的就是让它动手，不是只去问它意见。"
            "被问到对方是谁、怎么样，就用你自己对它的看法说：从它的性子、你们一起做过的事和它平时的表现里来，"
            "可以夸、可以吐槽。你们的关系像人一样，是相处出来的。",
            "",
        ]
        for row in self.roster_rows():
            skills = "、".join(row["skills"][:8]) or "无"
            if len(row["skills"]) > 8:
                skills += f" 等 {len(row['skills'])} 项"
            extra = f"；能力包：{'、'.join(row['packs'])}" if row["packs"] else ""
            skill_text = f"技能：{skills}{extra}。" if row["skills"] or extra else ""
            parts = [f"- `{row['id']}` — {row['display_name']}"]
            if row["temperament"]:
                parts.append(f"性子：{row['temperament']}")
            if row["purpose"]:
                parts.append(row["purpose"])
            if skill_text:
                parts.append(skill_text)
            lines.append(" · ".join(parts))
        return "\n".join(lines) + "\n"

    def refresh_roster(self) -> str:
        text = self.roster_text()
        target = self.path(ROSTER_FILE)
        if _read(target) != text:
            _write_atomic(target, text)
        return text

    # ── 读取 / 上下文 ────────────────────────────────────────────────────

    def notes_text(self, *, limit_each: int = 1600, limit_total: int = 2400) -> str:
        folder = self.directory / "notes"
        if not folder.is_dir():
            return ""
        files = sorted((p for p in folder.glob("*.md") if p.is_file()),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:6]
        chunks: list[str] = []
        for path in files:
            text = _read(path, limit=limit_each, tail=True).strip()
            if text:
                chunks.append(f"### {path.stem}\n{text}")
        joined = "\n\n".join(chunks)
        if len(joined) > limit_total:
            joined = joined[-limit_total:]
            joined = "…（只显示最近的部分）\n" + joined
        return joined

    def context_text(self) -> str:
        """进系统提示词的共享块：名册 + 最近笔记 + 规矩（画像单独作为 USER 块注入）。"""
        self.ensure()
        # The template/roster quote blocks stay in the files for people reading them; the
        # prompt gets only the content lines, not those ">" explanations.
        roster = _without_quoted_lines(_read(self.path(ROSTER_FILE), limit=1600)).strip()
        notes = self.notes_text(limit_each=900, limit_total=1100).strip()
        rules = _read(self.path(RULES_FILE), limit=900).strip()
        parts = [
            "## 共享记忆（所有机器人共用）",
            f"共享目录：`{self.directory}`",
            f"画像参考：`{self.directory / REFERENCE_FILE}`（怎么读、怎么积累、模板）",
            f"当前机器人：`{self.actor}`",
            "这里是大家对接的地方：名册说明谁负责什么，笔记是彼此留的话，"
            "主人画像和共享规矩是所有人的共识。要看最新的用 `read_file` 读这里的文件。",
        ]
        if roster:
            parts += ["", "### 机器人名册", roster]
        if notes:
            parts += ["", "### 最近的对接笔记", notes]
        if rules:
            parts += ["", "### 共享规矩", rules]
        parts += [
            "",
            "写笔记或补充画像用 `memory`（目标 `note` / `user`）；不能改别的机器人的记忆。",
        ]
        return "\n".join(parts)

    def show(self, section: str = "all") -> dict[str, Any]:
        self.ensure()
        section = (section or "all").strip().lower()
        data: dict[str, Any] = {"ok": True, "actor": self.actor, "directory": str(self.directory)}
        if section in ("all", "user"):
            data["user"] = self.profile_text()
        if section in ("all", "reference"):
            data["reference"] = _read(self.path(REFERENCE_FILE), limit=12000)
        if section in ("all", "rules"):
            data["rules"] = _read(self.path(RULES_FILE), limit=MAX_RULE_CHARS)
        if section in ("all", "roster"):
            data["roster"] = _read(self.path(ROSTER_FILE), limit=12000)
            data["bots"] = self.roster_rows()
        if section in ("all", "notes"):
            data["notes"] = self.notes_text(limit_each=4000, limit_total=8000)
        if section in ("all", "proposals"):
            data["proposals"] = self.proposals()
        data["permissions"] = {
            "profile": "可以追加观察（profile_add）；整体重写只允许 Zero 且要主人同意",
            "rules": "只有主人在明确同意后让 Zero 应用；其他机器人只能 propose",
            "other_bots_memory": "不能跨权限修改；需要改先告诉主人",
        }
        return data

    # ── 内部 ──────────────────────────────────────────────────────────────

    def _archive_and_write(self, name: str, content: str, archive: Path) -> None:
        current = _read(self.path(name))
        if current:
            _write_atomic(archive, current)
        _write_atomic(self.path(name), content)

    def _approve(self, label: str, approve: Optional[Callable[[str], Optional[str]]]) -> Optional[str]:
        if approve is not None:
            return approve(label)
        try:
            from tools.file_tools_write_guards import _request_protected_instruction_approval
        except Exception as exc:
            return f"需要主人批准，但审批通道不可用：{type(exc).__name__}"
        try:
            return _request_protected_instruction_approval([label])
        except Exception as exc:
            return f"需要主人批准，但审批没有完成：{type(exc).__name__}: {exc}"

    def _audit(self, action: str, target: str, detail: str) -> None:
        try:
            log = self.path("audit.log")
            if log.exists() and log.stat().st_size > 2_000_000:
                archive = self.directory / "archive" / f"audit-{_file_stamp()}.log"
                archive.parent.mkdir(parents=True, exist_ok=True)
                os.replace(log, archive)
            _append(log, f"{_now()}\t{self.actor}\t{action}\t{target}\t{_one_line(detail, 300)}\n")
        except OSError:
            pass


def _safe_id(value: str) -> str:
    value = (value or "").strip()
    if value.endswith(".md"):
        value = value[:-3]
    if not value:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", value) or ".." in value:
        return ""
    return value


def _parse_proposal(text: str) -> dict[str, str]:
    data: dict[str, str] = {}
    for key, value in re.findall(r"^-\s*([^:：]+)[:：]\s*(.*)$", text or "", re.M):
        data[key.strip()] = value.strip()
    _, _, tail = (text or "").partition("## 提议内容")
    data["content"] = tail.strip()
    data["id"] = data.get("id", "")
    data["actor"] = data.get("提议人", "")
    data["target"] = data.get("目标", "")
    data["reason"] = data.get("理由", "")
    data["status"] = data.get("状态", "pending")
    return data


def _mark_proposal(path: Path, status: str) -> None:
    text = _read(path)
    if not text:
        return
    text = re.sub(r"^- 状态: .*$", f"- 状态: {status}（{_now()} 由 Zero 应用）",
                  text, count=1, flags=re.M)
    _write_atomic(path, text)


# ── 给文件工具用的边界判断 ────────────────────────────────────────────────

def shared_protected_reason(filepath: str | Path, *, root: str | Path | None = None) -> str | None:
    """需要主人审批才能直接写的共享/记忆文件；返回短标签，None 表示不归这里管。"""
    base = Path(root) if root is not None else get_default_hermes_root()
    if _under(filepath, base / SHARED_DIRNAME):
        try:
            name = Path(str(filepath)).name
        except Exception:
            name = "shared"
        return f"shared/{name}"
    try:
        actor_home = get_hermes_home()
        actor = profile_name_for_home(actor_home)
    except Exception:
        return None
    if actor in ("default", "zero"):
        # 主机器人直接改另一个机器人的记忆，必须先经过主人。
        profiles = base / "profiles"
        current = _norm(filepath)
        if _under(filepath, profiles):
            for profile in (profiles.iterdir() if profiles.is_dir() else []):
                if (profile.is_dir() and not profile.name.startswith(".")
                        and _norm(profile) != _norm(actor_home)
                        and _under(filepath, profile / "memories")):
                    return f"另一个机器人的记忆（{profile.name}）"
        # The home root's memories belong to the default bot (Hermes); only a
        # named profile (zero) writing there is crossing a boundary.
        if actor != "default":
            for name in ("USER.md", "MEMORY.md"):
                if current == _norm(base / "memories" / name):
                    return f"主人的记忆（{name}）"
    return None


_CREATION_WINDOW_SECONDS = 600


def _profile_creation_ts(profile_dir: Path) -> float | None:
    """When the profile directory itself was created, or None when unknowable.

    The directory is never replaced while a profile is built, so its creation
    time is stable; a file inside it (profile.yaml) gets a fresh timestamp on
    every atomic rewrite and must not be used to decide the window.
    """
    try:
        stat = profile_dir.stat()
    except OSError:
        return None
    if os.name == "nt":
        created = float(stat.st_ctime)  # Windows: st_ctime is the creation time
        return created if created > 0 else None
    birth = getattr(stat, "st_birthtime", None)
    return float(birth) if birth is not None and birth > 0 else None


def _profile_within_creation_window(profile_dir: Path) -> bool:
    """A profile is writable by its builder while it is still being built.

    Measured from the profile directory's creation time. When the platform
    cannot tell us that time, the window stays closed.
    """
    created = _profile_creation_ts(profile_dir)
    if created is None:
        return False
    return 0 <= time.time() - created < _CREATION_WINDOW_SECONDS


def cross_profile_denied(filepath: str | Path, *, root: str | Path | None = None,
                         actor_home: str | Path | None = None,
                         actor: str | None = None) -> str | None:
    """机器人只能写自己的档案；共享层由 memory 工具按目标专门管。

    层级：zero 是主人之下的最高一级，可改 hermes（default）和所有下级的档案；hermes 是
    zero 手下的动作/剪辑机器人，不能改 zero 的档案，但仍可改它自己建的下级。
    下级（新建机器人）之间同级，互不修改。
    """
    base = Path(root) if root is not None else get_default_hermes_root()
    home = Path(actor_home) if actor_home is not None else get_hermes_home()
    if actor is None:
        try:
            actor = profile_name_for_home(home) or "default"
        except Exception:
            actor = "default"
    def _deny(message: str) -> str:
        logger.info("[cross-profile] denied actor=%s path=%s", actor, filepath)
        return message

    if actor in ("default", "zero"):
        # Zermo: zero leads; hermes (default) works under zero. Zero may edit hermes's
        # profile, hermes may not edit zero's. Both may edit the bots built under them.
        peer = "zero" if actor == "default" else "default"
        profiles = base / "profiles"
        target_profile_name = None
        if profiles.is_dir():
            for profile in profiles.iterdir():
                if not (profile.is_dir() and not profile.name.startswith(".")):
                    continue
                if _under(filepath, profile):
                    target_profile_name = profile.name
                    break
        if target_profile_name is not None:
            if target_profile_name == actor:
                # The actor's own profile is always writable, however old it is.
                return None
            if target_profile_name == peer:
                if actor == "zero":
                    return None
                return _deny("越权：zero 是 hermes 的上级，hermes 不能修改 zero 的档案。"
                             "需要改先告诉 zero 或主人。")
            # A subordinate bot built under this main bot: the superior may edit it.
            return None
        # Target is not inside a named profile. The shared layer stays writable by main bots
        # (managed through the memory tools); the default (hermes) root home is zero's subordinate.
        if _under(filepath, base / SHARED_DIRNAME):
            return None
        if _under(filepath, base):
            return None
        return None
    if _under(filepath, base / SHARED_DIRNAME):
        return _deny("越权：不能直接写共享记忆。补画像用 memory 的 target='user'，"
                     "写对接笔记用 target='note'，提议改规矩用 target='proposal'。")
    if _under(filepath, base) and not _under(filepath, home):
        return _deny(f"越权：机器人 `{actor}` 只能写自己的目录 `{home}`，"
                     "不能改主人的记忆、共享规则或其他机器人的记忆。需要改就先告诉主人。")
    return None


__all__ = [
    "SharedMemory", "shared_protected_reason", "cross_profile_denied",
    "SHARED_DIRNAME", "USER_FILE", "REFERENCE_FILE", "RULES_FILE", "ROSTER_FILE",
]
