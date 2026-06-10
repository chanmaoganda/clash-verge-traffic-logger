#!/usr/bin/env python3
"""一次性把旧的 traffic.csv / connections-*.jsonl / subscription.csv 导入 traffic.db。

幂等保护：若 DB 里已有数据则拒绝运行(除非 --force)，避免重复导入把 traffic 行翻倍。
导入后旧文件原样保留，可自行备份或删除。
"""
import csv
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db  # noqa: E402

HERE = db.HERE


def migrate(force=False):
    con = db.connect()
    n = con.execute("SELECT COUNT(*) FROM traffic").fetchone()[0]
    if n and not force:
        print(f"traffic 表已有 {n} 行，看起来已经导入过了。要强制重导请加 --force。")
        con.close()
        return 1

    # ---- traffic.csv ----
    t_path = os.path.join(HERE, "traffic.csv")
    t_rows = dup = 0
    seen_ts = set()
    if os.path.exists(t_path):
        with open(t_path) as f, con:
            for r in csv.DictReader(f):
                try:
                    ts = r["timestamp"]
                    dl = int(r["download_total"])
                    ul = int(r["upload_total"])
                except (KeyError, ValueError):
                    continue
                if ts in seen_ts:
                    dup += 1
                seen_ts.add(ts)
                con.execute(
                    "INSERT INTO traffic (ts, download_total, upload_total) VALUES (?,?,?)",
                    (ts, dl, ul),
                )
                t_rows += 1
    print(f"traffic.csv      -> {t_rows} 行" + (f"（含 {dup} 个重复时间戳，已全部保留）" if dup else ""))

    # ---- connections-*.jsonl ----
    files = sorted(glob.glob(os.path.join(HERE, "connections-*.jsonl")))
    c_lines = c_noid = 0
    with con:
        for fp in files:
            with open(fp) as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    cid = r.get("id")
                    if not cid:                 # 旧格式无 id，无法去重
                        c_noid += 1
                        continue
                    con.execute(db.UPSERT_CONN, {
                        "id": cid,
                        "host": r.get("host", ""),
                        "proc": r.get("proc", ""),
                        "inbound": r.get("inbound", ""),
                        "node": r.get("node", ""),
                        "dl": r.get("dl", 0),
                        "ul": r.get("ul", 0),
                        "ts": r.get("ts", ""),
                    })
                    c_lines += 1
    uniq = con.execute("SELECT COUNT(*) FROM connections").fetchone()[0]
    print(f"connections-*.jsonl -> 读 {c_lines} 行 -> 去重成 {uniq} 个连接"
          + (f"（跳过 {c_noid} 条无 id 旧记录）" if c_noid else ""))

    # ---- subscription.csv ----
    s_path = os.path.join(HERE, "subscription.csv")
    s_rows = 0
    if os.path.exists(s_path):
        with open(s_path) as f, con:
            for r in csv.DictReader(f):
                try:
                    con.execute(
                        "INSERT INTO subscription (ts, upload, download, total, expire, updated) "
                        "VALUES (?,?,?,?,?,?)",
                        (r["timestamp"], int(r["upload"]), int(r["download"]),
                         int(r["total"]), int(r["expire"]), int(r["updated"])),
                    )
                    s_rows += 1
                except (KeyError, ValueError):
                    continue
    print(f"subscription.csv -> {s_rows} 行")

    con.close()
    print("\n导入完成。旧文件仍在原处，确认报表无误后可自行备份/删除。")
    return 0


if __name__ == "__main__":
    sys.exit(migrate(force="--force" in sys.argv[1:]))
