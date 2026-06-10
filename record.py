#!/usr/bin/env python3
"""被 log-traffic.sh 调用：stdin 读 /connections JSON，argv[1] = 时间戳。
把累计总量写入 traffic 表，把每个连接 upsert 进 connections 表。

进程名(App)自行通过 /proc 解析(sourcePort -> socket inode -> pid -> comm)，
绕过 mihomo 在 loopback HTTP/SOCKS 监听下无法识别进程的限制(它会错配到自己 uid=0)。
以本用户身份运行时，只能解析本用户自己的进程——这正是我们想要的。
"""
import sys
import json
import os
import glob

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db  # noqa: E402


def read_net(path):
    """解析 /proc/net/tcp{,6}: 返回 {本地端口(int): socket inode(str)}"""
    res = {}
    try:
        with open(path) as f:
            lines = f.readlines()[1:]          # 跳过表头
    except OSError:
        return res
    for ln in lines:
        p = ln.split()
        if len(p) < 10:
            continue
        try:
            port = int(p[1].split(":")[1], 16)  # local_address "IP:PORT"(十六进制)
        except (IndexError, ValueError):
            continue
        res.setdefault(port, p[9])              # 客户端临时端口唯一，保留首个
    return res


def resolve(needed_inodes):
    """{inode: 进程名}。扫描 /proc/*/fd 找持有这些 socket 的进程，凑齐即停。"""
    want = set(needed_inodes)
    res = {}
    if not want:
        return res
    for fd_dir in glob.glob("/proc/[0-9]*/fd"):
        if not want:
            break
        pid = fd_dir.split("/")[2]
        try:
            entries = os.listdir(fd_dir)        # 非本用户进程会 PermissionError，跳过
        except OSError:
            continue
        for e in entries:
            try:
                tgt = os.readlink(fd_dir + "/" + e)
            except OSError:
                continue
            if tgt.startswith("socket:["):
                ino = tgt[8:-1]
                if ino in want:
                    try:
                        comm = open("/proc/" + pid + "/comm").read().strip()
                    except OSError:
                        comm = pid
                    res[ino] = comm
                    want.discard(ino)
                    if not want:
                        break
    return res


def main():
    ts = sys.argv[1] if len(sys.argv) > 1 else ""
    d = json.load(sys.stdin)
    conns = d.get("connections", [])

    # 端口 -> inode（一次性建表）
    port2inode = read_net("/proc/net/tcp")
    for k, v in read_net("/proc/net/tcp6").items():
        port2inode.setdefault(k, v)

    def inode_of(meta):
        try:
            return port2inode.get(int(meta.get("sourcePort")))
        except (TypeError, ValueError):
            return None

    # 只解析当前连接用到的 inode
    needed = [ino for c in conns if (ino := inode_of(c.get("metadata", {})))]
    ino2comm = resolve(needed)

    rows = []
    for c in conns:
        m = c.get("metadata", {})
        host = m.get("host") or m.get("destinationIP", "")
        proc = m.get("process", "") or m.get("processPath", "").split("/")[-1]
        if not proc:                            # mihomo 没给 -> 自己查 /proc
            ino = inode_of(m)
            if ino:
                proc = ino2comm.get(ino, "")
        inbound = (m.get("inboundName", "") + ":" + m.get("inboundPort", "")).strip(":")
        cid = c.get("id", "")
        if not cid:                             # 无 id 无法去重，跳过
            continue
        rows.append({
            "id": cid,
            "host": host,
            "proc": proc,
            "inbound": inbound,
            "node": (c.get("chains") or [""])[0] or "",
            "dl": c.get("download", 0),
            "ul": c.get("upload", 0),
            "ts": ts,
        })

    con = db.connect()
    with con:                                   # 一次事务，要么全写要么全不写
        con.execute(
            "INSERT INTO traffic (ts, download_total, upload_total) VALUES (?, ?, ?)",
            (ts, d.get("downloadTotal", 0), d.get("uploadTotal", 0)),
        )
        if rows:
            con.executemany(db.UPSERT_CONN, rows)
    con.close()


if __name__ == "__main__":
    main()
