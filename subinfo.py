#!/usr/bin/env python3
"""读取 Clash Verge 的订阅用量(套餐总量 / 已用 / 剩余 / 到期)。

订阅余量不在 mihomo 的 /connections 里(那只有连接流量)。它来自机场返回的
subscription-userinfo 响应头。本模块提供两个来源：

  cached  默认。解析 Verge 的 profiles.yaml 里 remote profile 的 extra 字段——
          这是 Verge 每隔 update_interval(默认 3h) 拉订阅时缓存下来的同一份数据。
          免费、不触网、随取随有。
  live    直接 GET 订阅 URL，解析 subscription-userinfo 响应头。实时，但会请求
          机场(走代理、消耗极少流量)。仅 --live 时使用。

可单独运行查看，也被 report.py / log-traffic.sh import。

用法:
  subinfo.py            # 当前订阅余量(cached)
  subinfo.py --live     # 实时拉一次机场的 subscription-userinfo
  subinfo.py --all      # 列出所有 remote 订阅(不止当前这条)
  subinfo.py --csv      # 机器可读一行: "upload download total expire updated" (给日志脚本)
  subinfo.py --db TS    # 把当前余量去重后写入 traffic.db 的 subscription 表(给日志脚本)
"""
import os
import re
import sys
import subprocess
from datetime import datetime

# Verge 配置目录(不同打包/版本路径不一，按序探测)
VERGE_DIRS = [
    "~/.local/share/io.github.clash-verge-rev.clash-verge-rev",
    "~/.local/share/io.github.clash-verge-rev.clash-verge",
    "~/.config/io.github.clash-verge-rev.clash-verge-rev",
    "~/.config/clash-verge",
]


def human(n):
    n = float(n)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(n) < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}PB"


def _profiles_path():
    for d in VERGE_DIRS:
        p = os.path.join(os.path.expanduser(d), "profiles.yaml")
        if os.path.exists(p):
            return p
    return None


def _kv(s):
    """'key: value' -> (key, value)；null/空 -> None，纯数字 -> int。"""
    k, _, v = s.partition(":")
    v = v.strip()
    if v in ("null", ""):
        v = None
    elif re.fullmatch(r"-?\d+", v):
        v = int(v)
    return k.strip(), v


def _parse_profiles(text):
    """极简解析 profiles.yaml(只认这个文件已知的缩进结构)。返回 (current_uid, [items])。

    不依赖 PyYAML——整套记录器只用标准库。结构: 顶层 current/items；每个 item 以
    顶格 '- ' 起始，字段缩进 2 空格，extra/option 等嵌套块字段缩进 4 空格。
    """
    current = None
    items = []
    cur = None
    block = None        # 当前所在的 indent-2 嵌套块名(extra/option/selected...)
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw.startswith("current:"):
            current = _kv(raw)[1]
            continue
        if raw.startswith("- "):                 # 新 item
            cur = {}
            items.append(cur)
            block = None
            k, v = _kv(raw[2:])
            cur[k] = v
            continue
        if cur is None:
            continue
        if raw.startswith("    "):                # indent>=4: 嵌套块内字段
            if block:
                k, v = _kv(raw.strip())
                cur.setdefault(block, {})[k] = v
            continue
        if raw.startswith("  "):                  # indent 2: item 字段
            s = raw[2:].rstrip()
            if s.endswith(":") and ":" not in s[:-1]:
                block = s[:-1]                    # 进入嵌套块(extra/option/selected/...)
            else:
                block = None
                k, v = _kv(s)
                cur[k] = v
    return current, items


def _summ(name, up, down, total, expire, updated=None, url=None,
          is_current=False, interval=None, source="cached"):
    up = up or 0
    down = down or 0
    total = total or 0
    used = up + down
    remaining = total - used
    pct = (remaining / total * 100) if total else 0.0
    return {
        "name": name, "source": source, "is_current": is_current,
        "upload": up, "download": down, "used": used,
        "total": total, "remaining": remaining, "pct": pct,
        "expire": expire or 0, "updated": updated or 0,
        "url": url, "interval": interval,
    }


def cached_info(profiles_path=None):
    """返回所有 remote 订阅的用量摘要列表(读 profiles.yaml 的 extra)。无则空列表。"""
    p = profiles_path or _profiles_path()
    if not p:
        return []
    with open(p, encoding="utf-8") as f:
        current, items = _parse_profiles(f.read())
    out = []
    for it in items:
        if it.get("type") != "remote":
            continue
        ex = it.get("extra") or {}
        if not ex:
            continue
        out.append(_summ(
            name=it.get("name") or it.get("uid"),
            up=ex.get("upload"), down=ex.get("download"),
            total=ex.get("total"), expire=ex.get("expire"),
            updated=it.get("updated"), url=it.get("url"),
            is_current=(it.get("uid") == current),
            interval=(it.get("option") or {}).get("update_interval"),
            source="cached",
        ))
    return out


def live_info(url):
    """GET 订阅 URL，解析 subscription-userinfo 响应头。走 curl(继承代理环境变量)。"""
    if not url:
        return None
    try:
        r = subprocess.run(
            ["curl", "-s", "-m", "15", "-A", "clash-verge/v2",
             "-D", "-", "-o", "/dev/null", url],
            capture_output=True, text=True, timeout=20,
        )
    except Exception:
        return None
    m = re.search(r"(?im)^subscription-userinfo:\s*(.+)$", r.stdout)
    if not m:
        return None
    f = dict(re.findall(r"(\w+)=(\d+)", m.group(1)))
    return _summ(
        name=None, up=int(f.get("upload", 0)), down=int(f.get("download", 0)),
        total=int(f.get("total", 0)), expire=int(f.get("expire", 0)),
        source="live",
    )


def current_info(infos):
    """从列表里挑出当前激活的订阅(没有标记就取第一条)。"""
    if not infos:
        return None
    return next((i for i in infos if i["is_current"]), infos[0])


def _expire_str(ts):
    if not ts:
        return "未知", None
    when = datetime.fromtimestamp(ts)
    days = (when - datetime.now()).total_seconds() / 86400
    return when.strftime("%Y-%m-%d"), days


def _bar(pct, width=24):
    fill = int(round(pct / 100 * width))
    return "█" * fill + "░" * (width - fill)


def render(info, prefix=""):
    """打印单条订阅的用量块。info 为 _summ 返回的 dict。"""
    if not info:
        print(prefix + "没找到 Verge 远程订阅(profiles.yaml 无 extra)。")
        return
    tag = "实时" if info["source"] == "live" else "缓存"
    name = info.get("name") or "(订阅)"
    exp_str, days = _expire_str(info["expire"])
    print(f"{prefix}=== 订阅余量: {name} ({tag}) ===")
    print(f"{prefix}套餐 {human(info['total'])}   "
          f"已用 {human(info['used'])}"
          f"(↓{human(info['download'])} ↑{human(info['upload'])})")
    print(f"{prefix}剩余 {human(info['remaining'])}  [{_bar(info['pct'])}] {info['pct']:.1f}%")
    exp_extra = f"  (还剩 {days:.0f} 天)" if days is not None and days >= 0 else \
                ("  (已过期)" if days is not None else "")
    print(f"{prefix}到期 {exp_str}{exp_extra}")
    if info["source"] == "cached" and info["updated"]:
        fresh = datetime.fromtimestamp(info["updated"]).strftime("%Y-%m-%d %H:%M")
        intv = f"，每 {info['interval']}min 自动刷新" if info.get("interval") else ""
        print(f"{prefix}数据快照 {fresh}{intv}")


def write_db(ts):
    """把当前订阅余量去重后写入 traffic.db 的 subscription 表。
    写入时机：(upload,download,total,expire) 较上一条有变化，或当天还没有任何记录——
    既捕捉日内变化，又保证每天至少一条快照。无订阅数据则什么都不做。"""
    import db  # 同目录模块
    cur = current_info(cached_info())
    if not cur:
        return 0
    up, dn, total, expire, updated = (
        cur["upload"], cur["download"], cur["total"], cur["expire"], cur["updated"])
    con = db.connect()
    last = con.execute(
        "SELECT upload, download, total, expire, substr(ts,1,10) "
        "FROM subscription ORDER BY id DESC LIMIT 1").fetchone()
    today = ts[:10]
    if last is None or tuple(last[:4]) != (up, dn, total, expire) or last[4] != today:
        with con:
            con.execute(
                "INSERT INTO subscription (ts, upload, download, total, expire, updated) "
                "VALUES (?,?,?,?,?,?)", (ts, up, dn, total, expire, updated))
    con.close()
    return 0


def main(argv):
    live = "--live" in argv
    show_all = "--all" in argv
    csv_mode = "--csv" in argv

    if "--db" in argv:
        i = argv.index("--db")
        ts = argv[i + 1] if i + 1 < len(argv) else ""
        return write_db(ts)

    infos = cached_info()
    cur = current_info(infos)

    if csv_mode:
        if cur:
            print(cur["upload"], cur["download"], cur["total"], cur["expire"], cur["updated"])
        return 0

    if not infos:
        print("没找到 Verge 远程订阅(profiles.yaml 无 extra)。")
        return 1

    if live and cur and cur.get("url"):
        li = live_info(cur["url"])
        if li:
            li["name"] = cur["name"]
            li["interval"] = cur["interval"]
            cur = li
        else:
            print("(实时拉取失败，回退到缓存数据)\n")

    if show_all and len(infos) > 1:
        for i, info in enumerate(infos):
            render(info)
            if i != len(infos) - 1:
                print()
    else:
        render(cur)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
