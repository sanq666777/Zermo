"""Zero 心跳的廉价前置：心光照到的信号 + 每天一次身边的事。

cron 用 ``monitor_script`` 跑它；输出和上次一样就跳过模型调用，所以没有信号时
心跳连模型都不调。身边的事按 ``shared/USER.md`` 的常驻城市和兴趣，用无钥匙搜索
（ddgs）每天最多查一次，结果缓存在 ``memories/nearby.json``。
"""

import json
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

HALF_LIFE_HOURS = 2.0
EXIT_THRESHOLD = 0.5

home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def _log(line):
    try:
        path = home / "logs" / "heartbeat.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _heart_light_lines():
    try:
        data = json.loads((home / "memories" / "heart_light.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    now = time.time()
    lines = []
    for name, row in (data.get("signals") or {}).items():
        if not isinstance(row, dict) or not row.get("entered"):
            continue
        hours = max(0.0, (now - float(row.get("at") or now)) / 3600.0)
        activation = float(row.get("activation") or 0.0) * 0.5 ** (hours / HALF_LIFE_HOURS)
        if activation >= EXIT_THRESHOLD:
            lines.append(f"{name}\t{activation:.2f}\t{row.get('note') or ''}")
    return sorted(lines)


def _profile():
    """(city, interests) from shared/USER.md; either may be empty."""
    candidates = [home / "shared" / "USER.md"]
    if home.parent.name == "profiles" and home.parent.parent != home.parent:
        candidates.append(home.parent.parent / "shared" / "USER.md")
    text = ""
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8-sig")
            break
        except (OSError, UnicodeDecodeError):
            continue
    if not text:
        return "", []
    city = ""
    match = re.search(r"(?:常驻|住在|所在城市)[:：\s]*([一-龥]{2,8})", text)
    if match:
        city = match.group(1)
    interests = []
    match = re.search(r"关注[:：\s]*([^\n]+)", text)
    if match:
        raw = re.split(r"[、，,；;/]|和|以及", match.group(1))
        interests = [item.strip(" 。.!！?？") for item in raw if item.strip(" 。.!！?？")][:3]
    return city, interests


def _keywords(interests):
    words = []
    for item in interests:
        words.append(item)
        if item.upper() == "AI":
            words.append("人工智能")
    return [word for word in words if word]


def _search(city, interests):
    """(hits, kept items) from the keyless ddgs backend; never raises."""
    query = f"{city} {' '.join(interests) or ''} 活动 讲座 展会".strip()
    try:
        from ddgs import DDGS

        rows = DDGS(timeout=8).text(query, region="cn-zh", max_results=8) or []
    except Exception as exc:
        _log(f"[nearby] skipped reason=search_failed ({type(exc).__name__})")
        return 0, []
    words = _keywords(interests)
    kept, seen = [], set()
    for row in rows:
        title = str(row.get("title") or "").strip()
        url = str(row.get("href") or row.get("url") or "").strip()
        snippet = str(row.get("body") or "").strip()
        if not title or not url or url in seen:
            continue
        haystack = title + " " + snippet
        if words and not any(word.lower() in haystack.lower() for word in words):
            continue
        seen.add(url)
        kept.append({"title": title, "url": url, "snippet": snippet[:160]})
        if len(kept) >= 2:
            break
    return len(rows), kept


def _nearby_lines(city, interests):
    if not city:
        _log("[nearby] skipped reason=no_city")
        return []
    today = date.today().isoformat()
    state_path = home / "memories" / "nearby.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if state.get("date") == today and state.get("city") == city:
        hits = int(state.get("hits") or 0)
        items = state.get("items") or []
    else:
        hits, items = _search(city, interests)
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(
                {"date": today, "city": city, "interests": interests,
                 "hits": hits, "items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        _log(f"[nearby] city={city} hits={hits} kept={len(items)}")
    if not items:
        return []
    lines = [f"[nearby] city={city} hits={hits} kept={len(items)}"]
    for item in items:
        lines.append(f"- {item.get('title')} | {item.get('url')} | {item.get('snippet')}")
    return lines


def main():
    lines = _heart_light_lines()
    city, interests = _profile()
    lines += _nearby_lines(city, interests)
    if lines:
        sys.stdout.write("\n".join(lines))


if __name__ == "__main__":
    main()
