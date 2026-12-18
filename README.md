# 系统服务管理器 Service Manager

管理本机 **系统级** 与 **用户级** systemd 服务的 GTK4 / libadwaita 桌面应用：
自动扫描、勾选纳入面板、实时状态、启停/重启、开机自启管理、失败桌面通知、
操作审计、托盘常驻、亮暗主题。

> 🐧 **仅支持 Linux**：应用依赖 systemd / D-Bus / GTK4，Windows 与 macOS 不适用。

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![Platform](https://img.shields.io/badge/platform-Linux%20·%20systemd-lightgrey)
![Package](https://img.shields.io/badge/package-.deb-orange)

**English**: A GTK4/libadwaita desktop app for managing local **system and user
systemd services** (**Linux only**) — scan, start/stop/restart, autostart, batch
operations, failure notifications, audit log, tray, light/dark themes. Install
the `.deb` or run `./run.sh` from a clone.

> 🤖 本项目由 [DSH（DeepSeek Harness）](https://github.com/deepseek-ai/deepseek-harness) 智能体平台 + [Strata](https://github.com/Niko1221/Strata) / qwen4-35b-a3b 模型开发——
> 设计、编码、测试、打包、发布全流程 AI 辅助完成，详见 [开发方式](#开发方式)。

![主窗口（暗色主题）](docs/screenshot-main.webp)

![扫描对话框](docs/screenshot-scan.webp)

## 特性

- **双 scope 管理** —— 系统级与用户级服务同窗管理；扫描对话框按 scope 分组，面板同时显示 unit 名与自定义别名。
- **实时状态** —— 订阅 systemd D-Bus 信号（UnitNew / UnitChanged / JobRemoved…），状态点 2 秒内变化，无轮询。
- **操作闭环** —— 启动 / 停止 / 重启 / 重置失败状态；用户级服务可设置/取消开机自启；系统级操作经 polkit 授权（应用内首次预告，不重复弹窗）。
- **批量操作** —— 行首复选框多选，批量启动/停止：单线程顺序执行、出错继续、逐条审计、逐条结果提示。
- **详情与日志** —— 详情面板（属性概览 + 页签式 journal 日志，懒加载）。
- **失败通知** —— 服务进入 failed 即推送桌面通知（同服务 5 秒防抖）；通知服务不可用时自动降级为应用内提示。
- **操作审计** —— 全部操作写入 `~/.local/state/service-manager/audit.log`。
- **托盘常驻** —— StatusNotifierItem 托盘图标与菜单；可选「启动时最小化到托盘」。
- **亮暗主题** —— 跟随系统或手动指定；面板配置持久化，支持导出/导入。
- **安全硬屏蔽** —— systemd 核心组件、显示管理器、网络/SSH 等关键服务默认灰置不可选（清单见 `data/hardblock.txt`，支持 `prefix:` / `exact:` 规则扩展）。

## 安装

### 方式一：.deb 包（推荐）

```bash
git clone https://github.com/xiaohait/service-manager.git
cd service-manager
bash packaging/build-deb.sh                                  # 产物 dist/service-manager_<版本>_amd64.deb
sudo apt-get install -y ./dist/service-manager_1.0.0-1_amd64.deb
```

安装后从应用菜单启动「系统服务管理器」，或终端运行 `service-manager`。
卸载：`sudo apt remove service-manager`（用户配置保留）。

### 方式二：源码直接运行

```bash
git clone https://github.com/xiaohait/service-manager.git
cd service-manager
./run.sh
```

### 运行要求（仅 Linux）

- Linux + systemd ≥ 254（在 Ubuntu 26.04 / systemd 259 上开发验收）
- GNOME 或兼容 XDG 桌面（Wayland / X11）；托盘需 AppIndicator 扩展
  （`gnome-shell-extension-appindicator`，Ubuntu 默认预装）
- Python ≥ 3.12 及系统包：

```bash
sudo apt install -y python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-notify-0.7 gnome-shell-extension-appindicator
```

## 使用速览

| 想做的事 | 操作 |
| --- | --- |
| 把服务纳入管理 | 「扫描服务」→ 勾选（按系统级/用户级分组）→ 添加 |
| 启停 / 重启 | 服务行尾按钮；系统级操作会弹 polkit 授权 |
| 开机自启 | 详情面板内 enable / disable（用户级服务） |
| 改别名、搜索 | 行尾铅笔改别名；搜索框同时匹配别名与 unit 名 |
| 批量启停 | 勾选行首复选框 → 面板顶部批量栏 |
| 看日志 | 服务行 → 详情面板 → 日志页签 |
| 常驻托盘 | 关闭窗口即最小化到托盘（托盘菜单「退出」彻底退出） |
| 应用自身开机自启 / 主题 / 配置 | 右上角 ☰ 菜单 |

## 配置与数据

| 路径 | 内容 |
| --- | --- |
| `~/.config/service-manager/config.json` | 面板配置（带版本号，可导出/导入） |
| `~/.local/state/service-manager/audit.log` | 操作审计日志 |
| `~/.config/autostart/service-manager.desktop` | 应用自身开机自启（菜单安装/卸载） |
| `data/hardblock.txt` | 硬屏蔽清单（随包安装，可编辑扩展） |

## 开发

```bash
# 单元测试（229 项，不依赖显示服务器）
python3 -m venv --system-site-packages .venv
.venv/bin/pip install pytest
.venv/bin/python -m pytest tests/ -p no:warnings

# 宿主会话集成测试（18 项；需要真实桌面会话：systemd 用户会话 + 通知服务可达）
bash tests/host_check.sh

# 重新打包 .deb
bash packaging/build-deb.sh
```

### 项目结构

```
service_manager/
  app.py             # GApplication 生命周期、组件接线、通知降级
  main_window.py     # 主窗口：面板 / 搜索 / 批量栏 / toast
  scan_dialog.py     # 扫描对话框（分组勾选）
  detail_dialog.py   # 详情面板（概览 + 日志）
  ops.py             # 操作中枢：pending 态 / 批量 / 确认框 / polkit 预告
  core/
    scanner.py       # unit 扫描 + 硬屏蔽过滤 + 启发式标签
    controller.py    # 启停/enable/disable/重置（systemd1 D-Bus）+ 审计
    monitor.py       # D-Bus 信号订阅 → 状态/作业派发
    config.py        # 面板配置持久化（版本化）
    selfstart.py     # 应用自身 XDG autostart 安装/卸载
    tray.py          # StatusNotifierItem 托盘
    notifier.py      # libnotify 失败通知（防抖/降级）
    audit.py         # 审计日志
    logadapter.py    # journal 日志读取
    units.py / scope.py  # unit 属性助手 / scope 抽象
  widgets/           # ServiceRow、StatusDot、LogView
  data/hardblock.txt # 硬屏蔽清单
  tests/             # 单元测试 + host_check.sh 宿主集成测试
  packaging/         # .deb 构建脚本
```

### 设计文档

[DESIGN.md](DESIGN.md) 是完整设计文档：模块划分、接口签名（全部在目标机器实测验证）、
里程碑与验收标准、术语表。几个有意思的实现决策也记录在案，例如：

- systemd 259 的 `GetUnit` 是纯内存查找（已停止且无引用的 unit 会被 GC），
  因此统一改用 `LoadUnit` 按需加载，与 `systemctl` 语义一致；
- `DisableUnitFiles` 只接受 unit 名而 `EnableUnitFiles` 名/路径皆收，disable 分支单独适配；
- 快失败 job 的 `JobRemoved` 可能先于操作中枢登记 pending 到达，以完成记录窗口消除误报超时。

## 参与贡献

欢迎 Issue 与 PR。提交前请确认：

1. `python -m pytest tests/ -p no:warnings` 全绿；
2. UI 改动在真实桌面会话（GNOME/Wayland 或 X11）验证；
3. 涉及 systemd D-Bus 行为的改动，请在 PR 中说明实测环境（systemd 版本）。

## 开发方式

本项目是一次 **AI 智能体全流程开发** 实践：

- **平台**：[DSH（DeepSeek Harness）](https://github.com/deepseek-ai/deepseek-harness) 智能体开发平台
- **模型**：[Strata](https://github.com/Niko1221/Strata) 推理引擎 + qwen4-35b-a3b 模型（本地运行）
- **流程**：需求讨论 → 设计文档（[DESIGN.md](DESIGN.md)，D-Bus 接口签名均在目标机实测验证）→ 按里程碑编码（M1-M4）→ 229 项单元测试 + 18 项宿主会话集成测试 → 人工宿主验收 → `.deb` 打包 → GitHub Release

分工上，AI 智能体承担设计、编码、自动化测试与文档撰写；开发者负责需求决策、真机手工验收与发布。
宿主相关的坑（如 systemd 259 `GetUnit` 语义、libadwaita 1.9 的 `AdwWindow` 约束）均经实测定位并留档于设计文档。

## 技术基础

[GTK4](https://gtk.org) · [libadwaita](https://gnome.pages.gitlab.gnome.org/libadwaita/) ·
[PyGObject](https://pygobject.readthedocs.io) · [systemd](https://systemd.io) ·
[libnotify](https://gitlab.freedesktop.org/libnotify/libnotify) ·
[StatusNotifierItem](https://www.freedesktop.org/wiki/Specifications/StatusNotifierItem/)

## 许可证

[MIT](LICENSE)