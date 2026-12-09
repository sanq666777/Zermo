"""Build a merged Hermes home from an old Zermo data/home (Zero folded into Hermes).

  python merge_zero_into_hermes.py --src <old data/home> --dst <new HERMES_HOME> [--soul <SOUL.md>]

Reads only from --src. Writes a fresh --dst (refuses a non-empty one unless --force):

* SOUL.md            = the merged soul file passed with --soul (Zero's positioning, Hermes's reporting);
* DEEP.md, WRITING.md = Zero's (identical to Hermes's);
* memories/          = Hermes MEMORY + Zero MEMORY merged (duplicates dropped), Zero's daily notes,
                       archive, mood, heart light; index.db is not copied (rebuilt on first use);
* examples/          = Hermes's + Zero's cards;
* skills/            = Hermes's library + Zero's own skills (Zero's copy wins on a name clash);
* zermo-mind/open_work.json = Zero's `kind=open` memory entries, moved out of MEMORY;
* profiles/<comic-*> = the comic bots, copied as they are (minus logs/caches/sessions/secrets);
* shared/            = roster, rules, notes;
* config.yaml        = Hermes's config, plus `memory.provider: zermo-mind`, the plugin enabled, and the
                       weixin/qqbot platform blocks dropped (official plugins; the owner logs in again);
* plugins/           = Zero's image_gen plugins + zermo-mind.

Not copied: chat history (state.db, sessions), logs, caches, .env secrets, auth.json, platform logins,
browser profiles, distribution data.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
import uuid
from pathlib import Path

DELIM = "\n§\n"
META_RE = re.compile(r"\s*<!--\s*mem\b(?P<body>[^>]*)-->\s*$", re.IGNORECASE)
SKIP_DIRS = {"logs", "cache", "audio_cache", "image_cache", "sessions", "runtime", "backups", "browser-profile",
             "pairing", "pending", "pending_messages", "hosted-room-attachments", "composer-pastes",
             "attachments", "weixin", "vault", "gateway", "gateway-service", "installs", "state", "bot_relay",
             "processes", "distribution", "kanban", "photon", "pets", "tools", "bin", "desktop-plugins"}
SKIP_FILES = {".env", "auth.json", "auth.lock", "state.db", "state.db-shm", "state.db-wal", "gateway.pid",
              "gateway.lock", "kanban.db", "kanban.db-shm", "kanban.db-wal", "projects.db", "processes.json",
              "spawn-ledger.json", "gateway_state.json", "channel_directory.json", "install_id", "log_hash_salt"}


def entries(path: Path) -> list[str]:
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return []
    return [e.strip() for e in raw.split(DELIM) if e.strip()]


def body(entry: str) -> str:
    m = META_RE.search(entry)
    return (entry[: m.start()] if m else entry).strip()


def kind(entry: str) -> str:
    m = META_RE.search(entry)
    if not m:
        return ""
    for tok in m.group("body").split():
        if tok.startswith("kind="):
            return tok.split("=", 1)[1].strip().lower()
    return ""


def copy_tree(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    def ignore(dirpath: str, names: list[str]) -> set[str]:
        return {n for n in names if n in SKIP_DIRS or n in SKIP_FILES or n.endswith((".lock", ".pyc"))
                or n == "__pycache__" or n.startswith("config.yaml.bak") or n.startswith("index.db")}
    shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)


def merge(src: Path, dst: Path, soul: Path | None, plugin_dir: Path) -> dict:
    zero = src / "profiles" / "zero"
    report: dict = {}
    dst.mkdir(parents=True, exist_ok=True)

    # identity
    if soul and soul.exists():
        shutil.copy2(soul, dst / "SOUL.md")
    for name in ("DEEP.md", "WRITING.md"):
        source = zero / name if (zero / name).exists() else src / name
        if source.exists():
            shutil.copy2(source, dst / name)
    if (src / "profile.yaml").exists():
        shutil.copy2(src / "profile.yaml", dst / "profile.yaml")

    # memories
    mem = dst / "memories"
    mem.mkdir(exist_ok=True)
    merged: list[str] = []
    seen: set[str] = set()
    opened: list[str] = []
    for entry in entries(zero / "memories" / "MEMORY.md") + entries(src / "memories" / "MEMORY.md"):
        key = re.sub(r"\s+", "", body(entry))
        if not key or key in seen:
            continue
        seen.add(key)
        if kind(entry) == "open":
            opened.append(body(entry))
            continue
        merged.append(entry)
    (mem / "MEMORY.md").write_text(DELIM.join(merged), encoding="utf-8")
    users = entries(zero / "memories" / "USER.md") + entries(src / "memories" / "USER.md")
    if users:
        (mem / "USER.md").write_text(DELIM.join(dict.fromkeys(users)), encoding="utf-8")
    report["memory_entries"] = len(merged)
    report["open_items"] = len(opened)
    for sub in ("daily", "archive", "mood-context", "reports"):
        for base in (src / "memories" / sub, zero / "memories" / sub):
            if base.exists():
                shutil.copytree(base, mem / sub, dirs_exist_ok=True,
                                ignore=lambda d, n: {x for x in n if x.endswith(".lock")})
    for name in ("mood.json", "fatigue.json", "heart_light.json", "metabolism.json"):
        if (zero / "memories" / name).exists():
            shutil.copy2(zero / "memories" / name, mem / name)

    # unfinished work
    data = dst / "zermo-mind"
    data.mkdir(exist_ok=True)
    now = time.time()
    (data / "open_work.json").write_text(json.dumps(
        [{"id": uuid.uuid4().hex[:8], "text": t[:700], "updated": now, "session": "migrated"} for t in opened],
        ensure_ascii=False, indent=1), encoding="utf-8")

    # examples, skills
    for base in (src / "examples", zero / "examples"):
        copy_tree(base, dst / "examples")
    copy_tree(src / "skills", dst / "skills")
    copy_tree(zero / "skills", dst / "skills")
    report["skills"] = len(list((dst / "skills").rglob("SKILL.md")))
    report["example_cards"] = len([p for p in (dst / "examples").rglob("*.md") if p.name not in ("INDEX.md", "README.md")])

    # bots, shared layer, recipes
    for prof in sorted((src / "profiles").iterdir()) if (src / "profiles").exists() else []:
        if prof.is_dir() and prof.name != "zero":
            copy_tree(prof, dst / "profiles" / prof.name)
    for name in ("shared", "bot-recipes", "bot-packs", "first-meet", "assets"):
        copy_tree(src / name, dst / name)
    # Zero's own lane of notes becomes Hermes's.
    zn, hn = dst / "shared" / "notes" / "zero.md", dst / "shared" / "notes" / "default.md"
    if zn.exists():
        with hn.open("a", encoding="utf-8") as out:
            out.write("\n" + zn.read_text(encoding="utf-8"))
        zn.unlink()

    # plugins
    plugins = dst / "plugins"
    plugins.mkdir(exist_ok=True)
    copy_tree(zero / "plugins" / "image_gen", plugins / "image_gen")
    shutil.copytree(plugin_dir, plugins / "zermo-mind", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    # config
    import yaml

    cfg = yaml.safe_load((src / "config.yaml").read_text(encoding="utf-8")) or {}
    zcfg = yaml.safe_load((zero / "config.yaml").read_text(encoding="utf-8")) if (zero / "config.yaml").exists() else {}
    for key in ("image_gen", "security", "stt", "browser"):
        if zcfg.get(key) and not cfg.get(key):
            cfg[key] = zcfg[key]
    cfg.pop("platforms", None)
    cfg.pop("_left_core_installed", None)
    cfg.setdefault("memory", {})["provider"] = "zermo-mind"
    pl = cfg.setdefault("plugins", {})
    enabled = [p for p in (pl.get("enabled") or []) if p not in ("weixin", "qqbot", "zero-distribute")]
    extra = ([f"image_gen/{p.name}" for p in (plugins / "image_gen").iterdir() if p.is_dir()]
             if (plugins / "image_gen").exists() else [])
    for name in ("zermo-mind", *extra):
        if name not in enabled:
            enabled.append(name)
    pl["enabled"] = enabled
    skills = cfg.get("skills") or {}
    if isinstance(skills, dict):
        skills.pop("external_dirs", None)
    ww = cfg.get("wake_word")
    if isinstance(ww, dict):
        ww["phrase"] = "hey hermes"
        ww.pop("phrases", None)
    (dst / "config.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    report["plugins_enabled"] = enabled
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--dst", required=True)
    ap.add_argument("--soul")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    src, dst = Path(a.src), Path(a.dst)
    if dst.exists() and any(dst.iterdir()) and not a.force:
        print(f"refusing: {dst} is not empty", file=sys.stderr)
        return 2
    plugin_dir = Path(__file__).resolve().parent.parent / "plugins" / "zermo-mind"
    report = merge(src, dst, Path(a.soul) if a.soul else None, plugin_dir)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
