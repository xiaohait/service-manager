#!/usr/bin/env bash
# 构建 service-manager 的 .deb 安装包。
# 产物：dist/service-manager_<版本>_amd64.deb（版本取自 pyproject.toml）
#
# 安装树布局（与 selfstart.resolve_exec_path 兼容：开机自启写 <root>/run.sh）：
#   /opt/service-manager/run.sh              —— 启动脚本（与仓库 run.sh 相同）
#   /opt/service-manager/service_manager/    —— 应用代码（剔除 __pycache__）
#   /opt/service-manager/data/hardblock.txt  —— 硬屏蔽清单（scanner 按包内相对路径加载）
#   /usr/bin/service-manager                 —— 启动器（应用菜单 / 终端入口）
#   /usr/share/applications/service-manager.desktop
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PKG="service-manager"
VERSION="$(grep -m1 '^version' pyproject.toml | cut -d'"' -f2)"
ARCH="$(dpkg --print-architecture)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

# ---- 安装树 ----
mkdir -p "$STAGE/DEBIAN" "$STAGE/opt/$PKG" "$STAGE/usr/bin" "$STAGE/usr/share/applications"

cp -r service_manager "$STAGE/opt/$PKG/"
find "$STAGE/opt/$PKG" -name __pycache__ -type d -exec rm -rf {} +
mkdir -p "$STAGE/opt/$PKG/data"
cp data/hardblock.txt "$STAGE/opt/$PKG/data/"
cp run.sh "$STAGE/opt/$PKG/run.sh"
chmod 0755 "$STAGE/opt/$PKG/run.sh"

# 启动器：应用菜单 / 终端统一入口
cat > "$STAGE/usr/bin/$PKG" <<'EOF'
#!/bin/sh
exec /opt/service-manager/run.sh "$@"
EOF
chmod 0755 "$STAGE/usr/bin/$PKG"

# 应用菜单条目
cat > "$STAGE/usr/share/applications/$PKG.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Version=1.0
Name=系统服务管理器
Name[en]=Service Manager
GenericName=System Service Manager
Comment=管理系统级与用户级 systemd 服务
Exec=/usr/bin/service-manager
Icon=utilities-system-monitor
Terminal=false
Categories=System;Monitor;GTK;
Keywords=systemd;service;服务;管理;
StartupNotify=true
EOF

# ---- DEBIAN 控制 ----
cat > "$STAGE/DEBIAN/control" <<EOF
Package: $PKG
Version: ${VERSION}-1
Architecture: $ARCH
Maintainer: xiaohait <22576218+xiaohait@users.noreply.github.com>
Depends: python3 (>= 3.12), python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1, gir1.2-notify-0.7
Recommends: gnome-shell-extension-appindicator
Section: utils
Priority: optional
Description: 系统服务管理器（GTK4/libadwaita systemd 服务管理）
 管理本机 systemd 系统级与用户级服务：自动扫描、勾选纳入面板、
 状态查看、启动/停止/重启、开机自启管理、详情面板与日志、失败桌面
 通知、操作审计、托盘常驻、亮暗主题。
 .
 安装后从应用菜单启动「系统服务管理器」，或在终端运行 service-manager。
EOF

mkdir -p dist
# ---- 权限规范化：源文件权限混杂（含 0600），root 所有的 0600 文件用户态不可读 ----
find "$STAGE" -type d -exec chmod 0755 {} +
find "$STAGE/opt" "$STAGE/usr" -type f -exec chmod 0644 {} +
chmod 0755 "$STAGE/opt/$PKG/run.sh" "$STAGE/usr/bin/$PKG"
OUT="dist/${PKG}_${VERSION}-1_${ARCH}.deb"
rm -f "$OUT"
dpkg-deb --build --root-owner-group "$STAGE" "$OUT"
echo "构建完成：$OUT"