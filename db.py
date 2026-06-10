#!/usr/bin/env python3
"""SQLite 后端：所有记录/报表脚本共用的库与表结构。

整套记录器只用标准库，sqlite3 也在标准库里。数据库文件 traffic.db 取代了原来的
traffic.csv / connections-*.jsonl / subscription.csv。

三张表：
  traffic       每次采样一行累计计数器(append，精确)。
  connections   每个连接 id 一行，dl/ul 取存活期最大值(upsert 压缩，近似归类用)。
  subscription  订阅余量快照(append，写入端已去重)。
"""
import os
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "traffic.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS traffic (
    id             INTEGER PRIMARY KEY,
    ts             TEXT NOT NULL,
    download_total INTEGER NOT NULL,
    upload_total   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_traffic_ts ON traffic(ts);

CREATE TABLE IF NOT EXISTS connections (
    id       TEXT PRIMARY KEY,           -- mihomo 连接 id(UUID，跨重启不复用)
    host     TEXT,
    proc     TEXT,
    inbound  TEXT,
    node     TEXT,
    dl       INTEGER NOT NULL DEFAULT 0, -- 该连接存活期下行最大值
    ul       INTEGER NOT NULL DEFAULT 0,
    first_ts TEXT,
    last_ts  TEXT
);
CREATE INDEX IF NOT EXISTS idx_conn_last ON connections(last_ts);

CREATE TABLE IF NOT EXISTS subscription (
    id       INTEGER PRIMARY KEY,
    ts       TEXT NOT NULL,
    upload   INTEGER,
    download INTEGER,
    total    INTEGER,
    expire   INTEGER,
    updated  INTEGER
);
CREATE INDEX IF NOT EXISTS idx_sub_ts ON subscription(ts);
"""

# 连接快照 upsert：同一 id 多次出现时，dl/ul 取最大(单调累计 => 生命周期总量)，
# 归类字段填补先前为空者(连接信息有时晚一拍才齐)，first_ts/last_ts 取 min/max。
# record.py(实时)与 migrate.py(回填旧数据)共用，VALUES 里 first/last 都传同一个 :ts。
UPSERT_CONN = """
INSERT INTO connections (id, host, proc, inbound, node, dl, ul, first_ts, last_ts)
VALUES (:id, :host, :proc, :inbound, :node, :dl, :ul, :ts, :ts)
ON CONFLICT(id) DO UPDATE SET
    dl       = MAX(connections.dl, excluded.dl),
    ul       = MAX(connections.ul, excluded.ul),
    host     = COALESCE(NULLIF(connections.host, ''), excluded.host),
    proc     = COALESCE(NULLIF(connections.proc, ''), excluded.proc),
    inbound  = COALESCE(NULLIF(connections.inbound, ''), excluded.inbound),
    node     = COALESCE(NULLIF(connections.node, ''), excluded.node),
    first_ts = MIN(connections.first_ts, excluded.first_ts),
    last_ts  = MAX(connections.last_ts, excluded.last_ts)
"""


def connect(path=None):
    """打开数据库并确保表结构存在。WAL + busy_timeout 让 2 分钟一次的写入与
    随时的报表读取可以并发而不互相阻塞。"""
    con = sqlite3.connect(path or DB, timeout=10)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=5000")
    con.executescript(SCHEMA)
    return con
