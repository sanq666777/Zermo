"""把旧 Zero 的账号和登录 cookie 搬进 Hermes 分发服务。

只读旧 Zero 的 data/channels-accounts.json 和 %APPDATA%\\zero 下的 Electron 分区；
写入 HERMES_HOME/distribution/{accounts.json,storage/*.json}（Playwright storageState）。
搬完之后不需要旧 Zero 也能查到账号、保持登录。

用法：python migrate-zero.py --zero-root <旧 Zero 目录> [--merge]
（也可以先设 ZERO_ROOT 环境变量）
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

EPOCH_DELTA = 11644473600  # 1601-01-01 -> 1970-01-01, seconds
SAMESITE = {0: "None", 1: "Lax", 2: "Strict"}


def hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    if env:
        return Path(env)
    return Path(os.environ["LOCALAPPDATA"]) / "hermes"


def partition_dir(appdata: Path, partition: str) -> Path:
    name = partition.split("persist:", 1)[-1]
    return appdata / "zero" / "Partitions" / name


def cookie_rows(db: Path):
    uri = "file:" + db.as_posix() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "select host_key,name,value,encrypted_value,path,expires_utc,is_secure,is_httponly,samesite,is_persistent from cookies"
    ).fetchall()
    con.close()
    return rows


def to_storage_cookie(row) -> dict | None:
    value = row["value"] or ""
    enc = row["encrypted_value"] or b""
    if not value and enc:
        return None  # DPAPI 加密的 cookie 这里不猜，交给重新扫码
    expires = -1
    if row["is_persistent"] and row["expires_utc"]:
        expires = int(row["expires_utc"] / 1_000_000 - EPOCH_DELTA)
    return {
        "name": row["name"],
        "value": value,
        "domain": row["host_key"],
        "path": row["path"] or "/",
        "expires": expires,
        "httpOnly": bool(row["is_httponly"]),
        "secure": bool(row["is_secure"]),
        "sameSite": SAMESITE.get(row["samesite"] or 0, "Lax"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zero-root", default=os.environ.get("ZERO_ROOT", ""), help="旧 Zero 安装目录；默认读 ZERO_ROOT")
    ap.add_argument("--merge", action="store_true", help="保留 Hermes 已有账号，只补缺的")
    args = ap.parse_args()
    if not args.zero_root:
        print("请用 --zero-root 指定旧 Zero 安装目录，或设置 ZERO_ROOT。")
        return 2

    zero_data = Path(args.zero_root) / "data"
    old_accounts_file = zero_data / "channels-accounts.json"
    if not old_accounts_file.is_file():
        print(f"找不到旧账号文件：{old_accounts_file}")
        return 1
    old = json.loads(old_accounts_file.read_text(encoding="utf-8")).get("accounts") or []
    appdata = Path(os.environ["APPDATA"])
    home = hermes_home()
    dist = home / "distribution"
    storage_dir = dist / "storage"
    storage_dir.mkdir(parents=True, exist_ok=True)
    accounts_file = dist / "accounts.json"

    existing = []
    if args.merge and accounts_file.is_file():
        existing = json.loads(accounts_file.read_text(encoding="utf-8")).get("accounts") or []
    by_key = {(a.get("platform"), a.get("name")): a for a in existing}
    out = list(existing)
    imported = 0
    skipped = 0
    migrated = []

    for acc in old:
        key = (acc.get("platform"), acc.get("name"))
        target = by_key.get(key)
        if not target:
            target = {
                "id": acc["id"],
                "platform": acc["platform"],
                "name": acc.get("name") or acc["id"],
                "nickname": acc.get("nickname") or "",
                "avatar": acc.get("avatar") or "",
                "createdAt": acc.get("createdAt") or "",
            }
            out.append(target)
            by_key[key] = target
        pdir = partition_dir(appdata, acc.get("partition") or "")
        db = pdir / "Network" / "Cookies"
        if not db.is_file():
            db = pdir / "Cookies"
        if not db.is_file():
            print(f"跳过 {target['name']}（{target['platform']}）：没有 cookie 库 {pdir}")
            skipped += 1
            continue
        cookies = []
        for row in cookie_rows(db):
            c = to_storage_cookie(row)
            if c:
                cookies.append(c)
        state = {"cookies": cookies, "origins": []}
        (storage_dir / (target["id"] + ".json")).write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        migrated.append((target["platform"], target["name"], len(cookies)))
        imported += 1

    accounts_file.write_text(json.dumps({"accounts": out}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Hermes 数据目录：{dist}")
    print(f"账号：{len(out)} 个（本次迁移 {imported}，跳过 {skipped}）")
    for platform, name, n in migrated:
        print(f"  {platform:16s} {name}  cookies={n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
