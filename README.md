# clash-verge-traffic-logger

> 给 [Clash Verge Rev](https://github.com/clash-verge-rev/clash-verge-rev)（mihomo 内核）用的轻量流量记录器：定时抓 `/connections`，把**累计总量**、**逐连接归类**、**订阅余量**写进一个 SQLite 库，再用一个报表脚本按天 / 小时 / 域名 / App / 节点 / 入站口查看用量，并预测订阅流量够不够撑到到期。
>
> A lightweight traffic logger for **Clash Verge Rev** (mihomo core). It periodically samples mihomo's `/connections` endpoint and stores **cumulative totals**, **per-connection attribution**, and **subscription quota** in a single SQLite file, then ships a reporting CLI for usage by day / hour / host / app / node / inbound — plus a burn-rate projection against your plan's expiry.

**纯标准库** —— 只用 `bash` + `python3`（含 `sqlite3`）+ `curl`，没有任何 pip 依赖。
**Zero dependencies** — just `bash` + `python3` (with the stdlib `sqlite3`) + `curl`. No pip packages.

---

## 它能做什么 / What it does

- **精确总量**：从 mihomo 的累计计数器取差值，按天 / 小时汇总，内核重启自动识别归零。
- **逐连接归类**：每条连接按 id 去重压缩成一行（取存活期最大值），可按目标域名 / 进程(App) / 出口节点 / 入站监听分组求和（近似，会漏掉两次采样间瞬开瞬关的连接）。
- **进程名解析**：mihomo 在 loopback HTTP/SOCKS 监听下识别不了本机进程，本工具自己读 `/proc`（`sourcePort → socket inode → pid → comm`）补上 App 名。
- **订阅余量**：从 Verge 缓存的 `profiles.yaml`（不触网）或实时请求机场读出套餐总量 / 已用 / 剩余 / 到期，并按本地日均消耗预测能否撑到到期日。

EN: exact totals from monotonic counters (handles core restarts), approximate per-connection attribution grouped by host/app/node/inbound, process-name resolution via `/proc` (works around mihomo's loopback limitation), and subscription quota read from Verge's cached `profiles.yaml` or live from the provider — with a burn-rate forecast.

---

## 运行环境 / Requirements

- **Linux**（进程归类依赖 `/proc`）。
- **Clash Verge Rev**，mihomo 内核监听一个 Unix socket，默认 `/tmp/verge/verge-mihomo.sock`。
- **Python 3**（脚本只用标准库；开发于 3.14，3.8+ 应该都行）。
- **curl**。

> Socket 路径不一样？改 `log-traffic.sh` 顶部的 `SOCK=`。
> Different socket path? Edit `SOCK=` at the top of `log-traffic.sh`.

---

## 文件总览 / Layout

| 文件 / File | 作用 / Role |
|---|---|
| `log-traffic.sh` | 入口脚本，定时跑一次：抓 `/connections` → 写库 → 记订阅余量。Entry point — one sample per run. |
| `record.py`      | 解析 `/connections` JSON，累计总量入 `traffic` 表，逐连接 upsert 进 `connections` 表，并用 `/proc` 补进程名。 |
| `subinfo.py`     | 读订阅余量（`profiles.yaml` 缓存或实时拉取）；可单独运行查看，也被 `report.py` / `log-traffic.sh` 调用。 |
| `report.py`      | 报表 CLI（见下）。Reporting CLI. |
| `db.py`          | SQLite 后端：表结构 + 连接（WAL 模式，读写并发不互锁）。Schema + connection helper. |
| `migrate.py`     | 一次性把旧的 `traffic.csv` / `connections-*.jsonl` / `subscription.csv` 导入 `traffic.db`。One-shot importer. |
| `legacy/parse.py`| `record.py` 的旧版（输出 JSONL，而非直接写库），留档。Old JSONL-output version, archived. |

**三张表 / Three tables**：`traffic`（append，精确累计）、`connections`（按 id upsert，存活期最大值）、`subscription`（append，写入端去重）。

> ⚠️ `traffic.db` 及任何 `*.csv` / `*.jsonl` 采样数据**含个人浏览记录与流量明细**，已在 `.gitignore` 中排除，不会进入本仓库。
> ⚠️ `traffic.db` and any `*.csv` / `*.jsonl` samples **contain personal browsing/traffic data** and are git-ignored — they are intentionally **not** part of this repo.

---

## 快速开始 / Quick start

```bash
# 1) 克隆到 $HOME/clash-traffic-logger
#    （log-traffic.sh 里 OUTDIR 默认指向这个路径；想换目录就改脚本里的 OUTDIR=）
git clone https://github.com/chanmaoganda/clash-verge-traffic-logger.git ~/clash-traffic-logger
cd ~/clash-traffic-logger
chmod +x log-traffic.sh

# 2) 手动跑一次，确认能连上 mihomo 的 socket（没报错、traffic.db 生成即成功）
./log-traffic.sh
python3 report.py            # 看到按天总量就说明通了

# 3) 让它定时跑（见下）
```

### 定时采样：systemd --user（推荐 / recommended）

**务必以你本人的用户身份运行**（systemd `--user`），这样 `record.py` 才能读到你自己进程的 `/proc`、补出 App 名；用 root 跑反而读不到。

`~/.config/systemd/user/clash-traffic.service`：
```ini
[Unit]
Description=Clash Verge traffic logger (one sample)

[Service]
Type=oneshot
ExecStart=%h/clash-traffic-logger/log-traffic.sh
```

`~/.config/systemd/user/clash-traffic.timer`：
```ini
[Unit]
Description=Sample Clash Verge traffic every 2 minutes

[Timer]
OnBootSec=1min
OnUnitActiveSec=2min
Persistent=true

[Install]
WantedBy=timers.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now clash-traffic.timer
systemctl --user list-timers clash-traffic.timer   # 确认在排程里
```

### 定时采样：cron（替代方案 / alternative）

```cron
*/2 * * * * $HOME/clash-traffic-logger/log-traffic.sh
```

---

## 看报表 / Reporting

```bash
python3 report.py                 # 按天总量（默认顶部带订阅余量）
python3 report.py --hour          # 按小时总量
python3 report.py --by host       # 按目标域名归类
python3 report.py --by app        # 按进程 / App 归类
python3 report.py --by node       # 按出口节点归类
python3 report.py --by inbound    # 按入站监听归类
python3 report.py --top           # = --by host 的简写
python3 report.py --by node --days 3   # 只看最近 3 天
python3 report.py --sub           # 只看订阅余量 + 用量预测
python3 report.py --sub --live    # 实时拉机场的 subscription-userinfo（走代理，耗极少流量）
python3 report.py --no-sub        # 顶部不显示订阅余量
```

订阅信息也能单独看 / Subscription info standalone:

```bash
python3 subinfo.py            # 当前订阅余量（读 Verge 缓存，不触网）
python3 subinfo.py --live     # 实时拉一次
python3 subinfo.py --all      # 列出所有 remote 订阅
```

---

## 迁移旧数据 / Migrating old data

如果你之前用的是 CSV/JSONL 版本，把旧文件放在仓库目录下，跑一次：
If you previously used the CSV/JSONL version, drop the old files in the repo dir and run once:

```bash
python3 migrate.py            # 已有数据则拒绝重跑；强制重导用 --force
```

导入后旧文件原样保留，确认报表无误可自行删除。
Old files are kept as-is afterward; delete them yourself once you've verified the reports.

---

## 工作原理（简） / How it works (brief)

```
                每 ~2 分钟 / every ~2 min
                        │
   curl --unix-socket  ▼  /connections (JSON)
        ┌───────────────────────────┐
        │ log-traffic.sh            │
        └───────────────────────────┘
              │                    │
   stdin │ JSON              │ argv ts
        ▼                    ▼
  record.py            subinfo.py --db
   │  · downloadTotal/uploadTotal → traffic 表(append)
   │  · 每条连接 → connections 表(按 id upsert，取存活期最大 dl/ul)
   │  · 进程名: sourcePort → /proc/net/tcp inode → /proc/<pid>/comm
   │                        │
   └──────────► traffic.db ◄┘   (SQLite, WAL)
                   ▲
                   │ 读 / read
              report.py  →  按天/小时/host/app/node/inbound + 订阅预测
```

- **总量精确**：`traffic` 表存累计计数器，报表取相邻差值；差为负即视为内核重启，从 0 重算。
- **归类近似**：`connections` 表按连接 id（mihomo 的 UUID，跨重启不复用）压缩，漏掉采样间隙里瞬开瞬关的短连接。
- **订阅余量**默认读 `profiles.yaml` 里 Verge 每隔 `update_interval` 缓存的 `extra` 字段，免费且不触网；`--live` 才会请求机场。

---

## 备注 / Notes

- 这是个人自用工具，按现状提供，不保证适配所有 Verge 版本 / 打包方式（`subinfo.py` 已按序探测几个常见配置目录）。
- A personal tool, provided as-is; it probes a few common Verge config dirs but may need path tweaks on your setup.
