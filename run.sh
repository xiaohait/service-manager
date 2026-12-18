#!/usr/bin/env bash
# 系统服务管理器启动脚本（手动运行 / XDG autostart / 开机自启均调用它）
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
exec python3 -m service_manager "$@"
