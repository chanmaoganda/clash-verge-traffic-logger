#!/usr/bin/env bash
# Clash Verge (mihomo) 流量记录器
# 每次运行：抓一次 /connections，写入 traffic.db（traffic + connections 表），
# 再把订阅余量去重写入 subscription 表。
set -uo pipefail

SOCK="/tmp/verge/verge-mihomo.sock"
OUTDIR="$HOME/clash-traffic-logger"

# 拉取 /connections（内核没开/没运行就安静退出，不留垃圾行）
json=$(curl -s -m 5 --unix-socket "$SOCK" http://localhost/connections) || exit 0
[ -z "$json" ] && exit 0

ts=$(date '+%Y-%m-%d %H:%M:%S')

# 累计总量 + 连接快照入库（进程名由 record.py 自己查 /proc，绕过 mihomo 的 loopback 限制）
printf '%s' "$json" | python3 "$OUTDIR/record.py" "$ts" || exit 0

# 订阅余量（来自 Verge 缓存的 subscription-userinfo，不触网）。
# 写入端去重：数值变化或当天还没记录时才追加。
python3 "$OUTDIR/subinfo.py" --db "$ts" 2>/dev/null || true
