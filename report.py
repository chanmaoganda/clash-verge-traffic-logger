#!/usr/bin/env python3
"""Clash Verge (mihomo) 流量报表。

数据全部来自 traffic.db(SQLite)。
总量(按天/小时)来自 traffic 表的累计计数器差值——精确。
分维度归类(host/app/node/inbound)来自 connections 表，每个连接 id 已在写入时
按存活期最大累计值压缩成一行，再分组求和——这是近似(漏掉两次采样间瞬开瞬关的连接)。

用法:
  report.py                      # 按天总量
  report.py --hour               # 按小时总量
  report.py --by host            # 按目标域名归类
  report.py --by app             # 按进程/App 归类(需开启 find-process-mode)
  report.py --by node            # 按出口节点归类(静态住宅 / 韩国CN2 ...)
  report.py --by inbound         # 按入站监听归类(static-in:7897 / fun-in:7890)
  report.py --by node --days 3   # 只看最近 3 天的快照
  report.py --top                # = --by host 的简写
"""
import argparse
import os
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))

sys.path.insert(0, HERE)
import db       # noqa: E402  (同目录模块：SQLite 后端)
import subinfo  # noqa: E402  (同目录模块：订阅余量)


def human(n):
    n = float(n)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(n) < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}PB"


# ---------- 总量(来自 traffic 表，精确) ----------
def load_traffic():
    con = db.connect()
    rows = con.execute(
        "SELECT ts, download_total, upload_total FROM traffic ORDER BY ts").fetchall()
    con.close()
    return [(ts, int(dl), int(ul)) for ts, dl, ul in rows]


def deltas(rows):
    out, prev = [], None
    for ts, dl, ul in rows:
        if prev is None:
            prev = (dl, ul)
            continue
        ddl, dul = dl - prev[0], ul - prev[1]
        if ddl < 0:      # 计数器回退 => 内核重启，按从 0 计
            ddl = dl
        if dul < 0:
            dul = ul
        out.append((ts, ddl, dul))
        prev = (dl, ul)
    return out


def totals(by="day"):
    rows = load_traffic()
    if len(rows) < 2:
        print("数据还不够(至少要两次采样)。先让记录脚本多跑一会儿。")
        return
    buckets = defaultdict(lambda: [0, 0])
    for ts, ddl, dul in deltas(rows):
        key = ts[:13] if by == "hour" else ts[:10]
        buckets[key][0] += ddl
        buckets[key][1] += dul
    title = "按小时" if by == "hour" else "按天"
    print(f"\n=== {title}总流量(精确，来自累计计数器) ===")
    print(f"{'时间':<16}{'下行':>12}{'上行':>12}{'合计':>12}")
    tdl = tul = 0
    for key in sorted(buckets):
        ddl, dul = buckets[key]
        tdl += ddl
        tul += dul
        print(f"{key:<16}{human(ddl):>12}{human(dul):>12}{human(ddl + dul):>12}")
    print("-" * 52)
    print(f"{'合计':<16}{human(tdl):>12}{human(tul):>12}{human(tdl + tul):>12}")
    print(f"采样: {rows[0][0]} -> {rows[-1][0]}  (共 {len(rows)} 次)")


# ---------- 分维度归类(来自 JSONL，近似) ----------
DIM_FIELD = {"host": "host", "app": "proc", "node": "node", "inbound": "inbound"}
DIM_NAME = {"host": "目标域名", "app": "进程/App", "node": "出口节点", "inbound": "入站监听(配置)"}


def attribute(dim, days=None, limit=30):
    field = DIM_FIELD[dim]                  # 固定列名(host/proc/node/inbound)，可安全内插
    con = db.connect()

    where, params = "", []
    if days:                               # 取最近 N 个有数据的自然日
        dates = [r[0] for r in con.execute(
            "SELECT DISTINCT substr(last_ts,1,10) d FROM connections "
            "WHERE last_ts IS NOT NULL ORDER BY d")]
        if dates and days < len(dates):
            where = "WHERE last_ts >= ?"
            params = [dates[-days]]

    q = (f"SELECT COALESCE(NULLIF({field}, ''), '(未知)') AS k, "
         f"SUM(dl), SUM(ul), COUNT(*) FROM connections {where} GROUP BY k")
    agg = {}                               # key -> [dl, ul, conn数]
    for k, dl, ul, n in con.execute(q, params):
        agg[k] = [int(dl or 0), int(ul or 0), int(n)]
    con.close()

    if not agg:
        print("还没有连接记录(connections 表为空)。让记录脚本多跑一会儿。")
        return

    span = f"最近 {days} 天" if days else "全部记录"
    print(f"\n=== 按{DIM_NAME[dim]}归类用量({span}，近似) ===")
    print(f"{DIM_NAME[dim]:<28}{'下行':>11}{'上行':>11}{'合计':>11}{'连接数':>7}")
    tdl = tul = 0
    items = sorted(agg.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))
    for label, (dl, ul, n) in items[:limit]:
        tdl += dl
        tul += ul
        show = label if len(label) <= 26 else label[:25] + "…"
        print(f"{show:<28}{human(dl):>11}{human(ul):>11}{human(dl + ul):>11}{n:>7}")
    if len(items) > limit:
        rest = items[limit:]
        rdl = sum(v[0] for _, v in rest)
        rul = sum(v[1] for _, v in rest)
        print(f"{'(其余 %d 项)' % len(rest):<28}{human(rdl):>11}{human(rul):>11}{human(rdl + rul):>11}")
    print("-" * 68)
    print(f"{'归类合计':<28}{human(tdl):>11}{human(tul):>11}{human(tdl + tul):>11}")

    if dim == "app" and set(agg) <= {"(未知)"}:
        print("\n⚠ 进程名全为空。进程由 record.py 通过 /proc 解析(mihomo 在 loopback 监听下识别不了)。")
        print("  确认记录脚本以你本人身份运行(systemd --user)，否则读不到你自己进程的 /proc。")


# ---------- 订阅余量(来自 Verge 缓存或实时拉取) ----------
def show_sub(live=False, prefix=""):
    """打印当前订阅的余量块，返回该订阅 dict(无则 None)。"""
    cur = subinfo.current_info(subinfo.cached_info())
    if cur is None:
        return None
    if live and cur.get("url"):
        li = subinfo.live_info(cur["url"])
        if li:
            li["name"], li["interval"] = cur["name"], cur["interval"]
            cur = li
        else:
            print(prefix + "(实时拉取失败，回退到缓存数据)")
    subinfo.render(cur, prefix=prefix)
    return cur


def load_sub():
    """读 subscription 表 -> [(timestamp, used, total, expire), ...] 按时间排序。"""
    con = db.connect()
    raw = con.execute(
        "SELECT ts, upload, download, total, expire FROM subscription ORDER BY ts").fetchall()
    con.close()
    rows = []
    for ts, up, dn, total, expire in raw:
        try:
            rows.append((ts, int(up) + int(dn), int(total), int(expire)))
        except (TypeError, ValueError):
            continue
    return rows


def sub_daily(days=None):
    """每日订阅剩余量(机场计费口径)：每天取最后一条读数，并算当日消耗。"""
    rows = load_sub()
    if not rows:
        print("\n还没有订阅余量历史(subscription 表)。让记录脚本多跑几天即可积累。")
        return
    last_of_day = {}                       # 日期 -> (used, total, expire)
    for ts, used, total, expire in rows:
        last_of_day[ts[:10]] = (used, total, expire)
    dates = sorted(last_of_day)
    if days:
        dates = dates[-days:]
    span = f"最近 {days} 天" if days else "全部记录"
    print(f"\n=== 每日订阅剩余量({span}，机场计费口径) ===")
    print(f"{'日期':<12}{'剩余':>12}{'当日消耗':>12}{'累计已用':>12}")
    prev_used = None
    for d in dates:
        used, total, expire = last_of_day[d]
        remaining = total - used
        if prev_used is None:
            delta_s = "-"                  # 第一天无基准
        elif used < prev_used:
            delta_s = "续费?"              # 已用回退 => 套餐重置/续费
        else:
            delta_s = human(used - prev_used)
        print(f"{d:<12}{human(remaining):>12}{delta_s:>12}{human(used):>12}")
        prev_used = used
    if len(dates) == 1:
        print("(目前只有 1 天数据——订阅余量从启用本功能当天起才开始记录，无法回填历史。)")


def project(cur):
    """用本地 traffic 表的近期日均消耗，估算订阅流量够不够撑到到期日(近似)。"""
    rows = load_traffic()
    if cur is None or len(rows) < 2:
        return
    buckets = defaultdict(int)
    for ts, ddl, dul in deltas(rows):
        buckets[ts[:10]] += ddl + dul
    today = rows[-1][0][:10]
    full_days = sorted(k for k in buckets if k != today)
    sample = full_days[-7:] if full_days else [today]   # 优先用完整天，不够就用今天
    rate = sum(buckets[d] for d in sample) / len(sample)
    if rate <= 0:
        return
    _, days_left = subinfo._expire_str(cur["expire"])
    burn_days = cur["remaining"] / rate
    print("\n=== 用量预测(本地连接流量日均，近似) ===")
    print(f"近 {len(sample)} 天日均消耗 : {human(rate)}/天")
    print(f"剩余流量按此速度可用 : {burn_days:.0f} 天")
    if days_left is not None and days_left >= 0:
        if burn_days >= days_left:
            left = cur["remaining"] - rate * days_left
            print(f"距到期 {days_left:.0f} 天 → 够用，到期时预计还剩约 {human(max(left, 0))}")
        else:
            print(f"距到期 {days_left:.0f} 天 → ⚠ 预计提前约 {days_left - burn_days:.0f} 天耗尽")
    print("注：本地按连接流量统计，机场计费口径可能略有出入，仅供参考。")


if __name__ == "__main__":
    p = argparse.ArgumentParser(add_help=True)
    p.add_argument("--hour", action="store_true", help="按小时汇总总量")
    p.add_argument("--top", action="store_true", help="= --by host")
    p.add_argument("--by", choices=["host", "app", "node", "inbound"], help="按维度归类用量")
    p.add_argument("--days", type=int, help="只统计最近 N 天的快照")
    p.add_argument("--sub", action="store_true", help="只看订阅余量 + 用量预测")
    p.add_argument("--live", action="store_true", help="订阅余量实时拉取(请求机场，走代理)")
    p.add_argument("--no-sub", action="store_true", help="不在报表顶部显示订阅余量")
    a = p.parse_args()

    if a.sub:                                   # 专门看订阅
        cur = show_sub(live=a.live)
        sub_daily(days=a.days)                  # 每日剩余量历史
        project(cur)
    else:
        if not a.no_sub:                        # 默认：拉用量时一并显示订阅余量
            if show_sub(live=a.live):
                print()
        dim = a.by or ("host" if a.top else None)
        if dim:
            attribute(dim, days=a.days)
        else:
            totals(by="hour" if a.hour else "day")
