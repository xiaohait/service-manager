# 系统服务管理器 · 详细设计文档

| 项目 | 内容 |
|---|---|
| 版本 | v1.0（待评审） |
| 日期 | 2026-12-18 |
| 作者 | 软件架构师（DSH 会话） |
| 适用环境 | Ubuntu 26.04 · systemd 259 · GNOME（Wayland/X11）· Python 3.14 + GTK4 |
| 已定决策 | 原生桌面应用 / 仅 Linux / polkit 权限 / 关窗缩托盘 + 开机自启 + 异常通知 |

> 本文档是「系统服务管理器」项目的详细设计，评审通过后进入 M1 开发。
> 文中所有接口签名、环境结论、JSON 字段结构均已在目标机器实测验证（附录 B、§2）。

## 1. 背景与目标

### 1.1 需求（用户原始诉求整理）

1. **自动扫描**：扫描系统级、用户级服务（不含 Linux 底层核心服务），列出清单，用户可选择添加到管理面板；
2. **管理面板**：每行显示一个服务——可自定义中文名称、显示当前运行状态；操作按钮：查看状态（status）、启动服务（start）、重启（restart）、停止（stop）、设置为自启动、取消自启动；
3. **托盘与主题**：最小化至托盘；主题选择（亮主题、暗主题）。

### 1.2 已确认决策

| # | 决策点 | 结论 |
|---|---|---|
| D1 | 应用形态 | 原生桌面应用：Python + PyGObject + GTK4 + libadwaita |
| D2 | 目标平台 | 仅 Linux（systemd），不做跨平台 |
| D3 | 权限模型 | 纯 polkit 密码弹窗（系统级操作），零部署、无常驻 root |
| D4 | 管理器自身行为 | ① 关窗口 → 最小化到托盘（仅托盘「退出」真退出）② 开机自启（用户级）③ 服务异常时桌面通知 |
| D5 | 托盘摘要 | 不做托盘常驻运行摘要徽标（用户未选），托盘为菜单模式 |

### 1.3 非目标（明确不做，超出 v1 范围）

- ❌ 跨平台（Windows / macOS）；
- ❌ 多用户管理（只管当前用户的用户级服务 + 系统级服务）；
- ❌ 编辑 unit 文件 / drop-in override（只读查看）；
- ❌ snap / flatpak 分发（沙箱会阻断 D-Bus 访问）；
- ❌ 特权守护进程（未来若需「无人值守批量管理」再加，见 §11）；
- ❌ runtime enable（enabled-runtime）管理、unmask 操作（未来可选）。

## 2. 运行环境基线（实测）

以下结论均来自 2026-12-18 在目标机器上的实测：

| 项目 | 实测结果 | 对设计的影响 |
|---|---|---|
| OS / 内核 | Ubuntu 26.04.1 LTS · kernel 7.0.0-48 · x86_64 | systemd 是唯一 init，方案完全围绕 systemd 设计 |
| systemd | 259 | D-Bus 接口签名见附录 B；版本下限设 ≥254 |
| 桌面 / 托盘 | GNOME（Wayland + X11 双栈）；已装 `ubuntu-appindicators` 扩展与 AyatanaAppIndicator3 typelib | 托盘开箱即用；其他桌面环境需降级策略（§5.5） |
| GUI 工具链 | Python 3.14 + PyGObject + GTK4 4.22 + libadwaita 1.9 + libnotify 均验证可导入；Node v24；无 Qt | 原生方案在本机零障碍 |
| 服务规模 | 系统级 unit-files 329 个（其中 loaded 228 个）；用户级 104 个 | 不能全量罗列，需硬屏蔽清单 + 用户勾选 |
| 用户服务实例 | `~/.config/systemd/user/` 下有 `dsh-web.service`、`openclaw-gateway.service` | dsh-web 是真实测试对象（但见下方警告 2） |
| polkit | `org.freedesktop.systemd1.manage-units` / `manage-unit-files` 均为 `auth_admin_keep`；无本地 pkla 覆盖、无 sudoers.d 配置 | 系统级操作每会话弹一次密码，之后缓存 |
| 用户管理器 | user manager 正在运行（会话 leader 6126） | 用户级操作走 session bus，完全免密 |

**两条关键警告（开发与测试期间必须遵守）**：

1. **DSH 沙箱限制**：DSH agent 的 shell 运行在 bwrap 沙箱内（no-new-privileges），沙箱内 `sudo` 被禁、`systemctl --user` 不可达——这是沙箱限制而非主机限制。**所有用户级功能的验证必须在宿主会话里进行**。
2. **dsh-web 自我指涉**：`dsh-web.service` 正是承载当前会话 Web GUI 的服务。联调时**严禁 stop / restart 它**（会断开当前会话）。集成测试一律使用一次性测试 unit（见 §9）。

## 3. 总体架构

### 3.1 分层与数据流

```mermaid
flowchart TB
    subgraph APP["系统服务管理器（单进程桌面应用）"]
        subgraph UIL["UI 层 · GTK4 + libadwaita"]
            MW["主窗口：管理面板 / 扫描对话框 / 详情面板"]
            TRAY["托盘菜单 · Ayatana AppIndicator"]
        end
        subgraph CTL["核心层"]
            SCAN["scanner 扫描+过滤"]
            CTRL["controller 操作编排"]
            MON["monitor 信号监听+状态缓存"]
            NOTI["notifier 异常通知"]
            CFG["config 配置读写"]
            LOGA["logadapter 日志"]
        end
    end
    subgraph SYS["系统侧"]
        USRM["systemd --user（session bus）"]
        SYSD["systemd system（system bus）"]
        POLKIT["polkit agent 密码弹窗"]
        JOURNAL["journald 日志"]
        NTFY["桌面通知 libnotify"]
    end
    MW --> SCAN
    MW --> CTRL
    MW --> MON
    MW --> LOGA
    MW --> CFG
    TRAY --> MW
    SCAN -->|"list-unit-files / list-units --output=json"| USRM
    SCAN --> SYSD
    CTRL -->|"session bus · 免密"| USRM
    CTRL -->|"system bus · polkit 授权"| SYSD
    SYSD -.->|"首次授权弹窗"| POLKIT
    MON -->|"PropertiesChanged / Job 信号"| USRM
    MON --> SYSD
    MON -->|"active→failed 边沿"| NOTI
    NOTI --> NTFY
    LOGA -->|"journalctl -u [-M user] -f"| JOURNAL
```

设计要点：**核心层不直接依赖 GTK，也不直接拼 D-Bus 细节**——适配器把 system/user 两个总线、polkit、journalctl 的差异封装在内部，核心层只面对统一的 `Scope` 抽象。UI 通过信号/回调与核心层通信，全部异步。

### 3.2 技术选型与理由

| 组件 | 选型 | 理由 |
|---|---|---|
| UI 框架 | GTK4 + libadwaita（PyGObject） | 本机依赖全部验证可用；原生亮暗主题（`Adw.StyleManager`）；Adw 组件（PreferencesPage/ActionRow/Dialog/Toast）成熟 |
| 服务控制 | `org.freedesktop.systemd1` D-Bus | 事件驱动（`PropertiesChanged`/`Job*` 信号），零轮询开销；结构化返回，不用解析文本 |
| 服务扫描 | `systemctl list-unit-files / list-units --output=json` 子进程 | systemd 259 实测字段稳定（附录 B）；一次调用拿全量，比逐个 D-Bus `GetAll` 高效 |
| 托盘 | Ayatana AppIndicator3（gi typelib） | 本机扩展已装、typelib 已验证；缺失时降级窗口模式（§5.5） |
| 通知 | libnotify（gi `Notify`） | 已验证可导入；GNOME 原生集成 |
| 日志 | `journalctl -u <unit> [-M user] -f` 子进程 | 唯一可靠的日志通道；跟随模式输出流式 |
| 配置 | JSON 文件 `~/.config/service-manager/config.json` | 简单可手工编辑、可导入导出；原子写 |
| 权限 | polkit（经 D-Bus 自动触发） | D3 决策；`auth_admin_keep` 每会话缓存一次 |

### 3.3 进程与线程模型

- **单进程**：UI + 核心 + 适配器同进程，GLib 主循环单线程跑 UI；不引入常驻守护进程。
- **D-Bus 调用全部异步**：用 `Gio._promisify(Gio.DBusConnection, "call")` + 协程（由 GLib 主循环驱动）；若协程模式在目标 PyGObject 版本上有兼容问题，退路是「线程池 + `GLib.idle_add` 回主线程」。**UI 线程绝不出现阻塞 D-Bus 调用**。
- **journalctl 子进程**：独立线程读 stdout，按行 `GLib.idle_add` 回主线程喂 TextView（见 §4.6）。
- **扫描子进程**：`systemctl ... --output=json` 用 `Gio.Subprocess` 异步启动 + 主循环读管道，不阻塞 UI。
- **退出清理**：`app.quit` 时统一 terminate 所有子进程（journalctl、扫描）。

### 3.4 关键流程

**扫描流程（需求 1）**

1. 并行发起 4 个异步子进程：system 与 user 各自的 `list-unit-files --type=service` 与 `list-units --type=service --all`（均 `--output=json`）；
2. 按 unit 名合并两路结果（字段结构见附录 B）：`unit_file` 给出持久化状态（enabled/static/masked…），`list-units` 给出运行时状态（active/sub）与描述；
3. 过三级过滤（§4.1）：类型过滤 → 硬屏蔽标记 → 启发式标记；
4. 结果写入 `StateCache`，UI 渲染「可添加清单」；已勾选进面板的 unit 标记「已添加」。

**操作流程（需求 2，以系统级 stop 为例）**

```mermaid
sequenceDiagram
    participant U as 用户
    participant UI as 主窗口
    participant C as controller
    participant B as systemd D-Bus
    U->>UI: 点击「停止」（系统级服务）
    UI->>UI: 危险操作 → AlertDialog 二次确认
    U->>UI: 确认
    UI->>C: stop(scope=system, unit)
    C->>B: StopUnit(name, "replace")（system bus，异步）
    B->>B: polkit 授权（每会话首次需密码）
    B-->>C: 返回 job 对象路径
    UI->>UI: 行进入 pending 态（按钮旋转，禁重入）
    B-->>UI: JobRemoved + PropertiesChanged(ActiveState=inactive)
    UI->>UI: 刷新状态点、写审计日志、失败则 Toast
```

**状态推送流程（实时性保障）**

- monitor 对面板内每个 unit 订阅其对象路径的 `PropertiesChanged`，对 manager 订阅 `UnitNew/UnitRemoved/JobNew/JobRemoved/UnitFilesChanged`；
- 收到变化 → 更新 `StateCache` → 边沿检测（失败通知、pending 结束）→ `GLib.idle_add` 批量刷新 UI（合并同一帧内的多次变化，避免抖动）。

### 3.5 项目结构

```
service-manager/
├── DESIGN.md                 # 本文档
├── README.md                 # 使用说明（M1 起维护）
├── pyproject.toml            # 依赖声明（PyGObject 等）
├── run.sh                    # 启动脚本（托盘/自启调用）
├── data/
│   └── hardblock.txt         # 硬屏蔽清单（纯文本，可编辑，附录 A）
├── service_manager/
│   ├── __init__.py
│   ├── app.py                # Adw.Application 入口、窗口生命周期、退出清理
│   ├── main_window.py        # 主窗口：管理面板、搜索、空状态
│   ├── scan_dialog.py        # 扫描对话框：清单 + 勾选添加
│   ├── detail_dialog.py      # 详情面板：概览 + 日志
│   ├── tray.py               # AppIndicator 托盘菜单 + 降级逻辑
│   ├── core/
│   │   ├── scope.py          # Scope 枚举与 D-Bus 连接选择（system/user）
│   │   ├── scanner.py        # 扫描 + 三级过滤
│   │   ├── controller.py     # 启停/自启/重置，job 跟踪，审计
│   │   ├── monitor.py        # 信号订阅 + StateCache + 重连
│   │   ├── notifier.py       # active→failed 边沿 → libnotify
│   │   ├── config.py         # 配置 schema、原子读写、迁移
│   │   ├── logadapter.py     # journalctl 跟随子进程
│   │   ├── selfstart.py      # 管理器自身 XDG autostart 安装/卸载
│   │   └── audit.py          # JSONL 审计日志
│   └── widgets/
│       ├── statusdot.py      # 状态圆点（CSS 着色）
│       ├── servicerow.py     # Adw.ActionRow 服务行
│       └── logview.py        # TextView 日志区
└── tests/
    ├── test_filter.py        # 过滤/校验单元测试
    ├── test_config.py        # 配置读写/迁移测试
    └── host_check.sh         # 宿主会话集成测试（§9，严禁碰 dsh-web）
```

## 4. 模块设计

### 4.1 scanner —— 扫描与过滤

**数据源（全部实测于 systemd 259，字段结构见附录 B）**

| 命令 | 提供 |
|---|---|
| `systemctl list-unit-files --type=service --output=json` | 全量 unit 文件清单 + 持久化状态（enabled/disabled/static/masked/…）+ preset |
| `systemctl list-units --type=service --all --output=json` | loaded unit 的运行时状态（active/sub）+ Description |
| 同上两条加 `--user` | 用户级对应数据（走 session bus） |

合并规则：以 unit 名为键。`list-unit-files` 是全量基准；`list-units` 补充描述与运行态；只出现在前者的（未加载/损坏）标记 `load=not-found` 一类降级展示。

**三级过滤**

1. **类型过滤**：只保留 `.service`（命令本身 `--type=service`），target/slice/mount/socket 等不进清单；
2. **硬屏蔽**（`data/hardblock.txt`，附录 A）：命中者**在扫描结果中可见但灰置**，带「核心」标签，不可勾选、不可操作。目的：防止误停 `systemd-*`、`dbus`、`ssh`、`NetworkManager`、显示管理器等导致系统/网络/桌面中断；清单是纯文本，用户可自行增删，改后重扫描即生效；
3. **启发式标记**（不隐藏，只打标）：
   - `static` → 标签「不支持 enable」，自启动开关禁用 + tooltip；
   - `masked` → 标签「已屏蔽」，全部操作禁用，tooltip 提示终端 `systemctl unmask`（本应用不提供 unmask）；
   - `not-found` / 加载失败 → 标签「损坏」，仅可查看。

**用户级可用性探测**：发起 `--user` 扫描前探测 session bus 上 `org.freedesktop.systemd1` 是否存在（`NameHasNoOwner` 即不可用）。不可用时：用户级分组显示「用户级服务不可用（未登录图形会话或 linger 未启用）」，系统级照常——**优雅降级，不报错弹窗**。

**输出**：`list[ServiceInfo]`（结构见 §6）+ 扫描时间戳。`UnitFilesChanged` 信号触发后台自动重扫（§4.3），UI 以 Toast 提示「服务清单已更新」。

### 4.2 controller —— 操作编排

**操作 → D-Bus 映射（签名均已实测，详见附录 B）**

| UI 操作 | D-Bus 调用 | 说明 |
|---|---|---|
| 启动 | `StartUnit(name, "replace")` → job | mode 与 `systemctl start` 默认一致 |
| 停止 | `StopUnit(name, "replace")` → job | |
| 重启 | `RestartUnit(name, "replace")` → job | |
| 设置自启动 | `GetUnit(name)` → `GetAll` 取 `FragmentPath` → `EnableUnitFiles([path], runtime=false, force=true)` | **必须传 unit 文件路径而非 unit 名**；`runtime=false` 写持久化 wants（系统级 `/etc/systemd/system/…`，用户级 `~/.config/systemd/user/…`） |
| 取消自启动 | 同上取路径 → `DisableUnitFiles([path], runtime=false)` | |
| 重置失败状态 | `ResetFailedUnit(name)` | 仅 failed 态可用，详情面板提供 |

**为什么自启动必须走 D-Bus 而非 CLI**：`systemctl enable` 需要写 `/etc/systemd/system/` 下的符号链接，非 root 直接失败；而 D-Bus 的 `EnableUnitFiles` 由 polkit（`manage-unit-files` action）把关，普通用户经密码弹窗即可生效。这是 D3 决策的技术基础。

**双 scope 适配**：`Scope.SYSTEM` 用 system bus（调用触发 polkit 弹窗）；`Scope.USER` 用 session bus（免密）。同一套代码，仅连接对象不同（`core/scope.py`）。

**Job 跟踪与 pending 态**：操作方法返回 job 对象路径；monitor 订阅 `JobRemoved` 判定完成/失败。UI 行进入 pending 态（旋转图标、按钮禁用防重入）；**30 秒未收到 job 结果则超时回退**并提示查看状态。`force=true` 仅用于跳过交互确认，不做 unmask 类破坏性语义。

**错误处理**

| 错误 | 用户侧表现 |
|---|---|
| `ACCESS_DENIED`（polkit 被拒） | AlertDialog：「需要管理员授权才能操作系统级服务」+ 重试按钮 |
| job 失败（`JobRemoved` state=failed） | Toast 显示 unit 的 `Result`/`StatusText`；failed 态引导「重置失败状态」 |
| start-limit 触发 | Toast 提示启动频率超限，建议稍后重试或 reset-failed |
| session bus 无 systemd（用户管理器未运行） | 用户级操作入口整体置灰 + 分组提示（同 §4.1 降级） |
| unit 名非法 | 本地校验直接拒绝（规则见 §7.2），不发 D-Bus |

**审计日志**：每次操作写一行 JSONL 到 `~/.local/state/service-manager/audit.log`（`{ts, scope, unit, action, ok, error}`），用于排错与追溯；>1 MB 时截断保留尾部。

### 4.3 monitor —— 状态监听与缓存

**订阅集合**

| 级别 | 信号 | 用途 |
|---|---|---|
| 每个面板内 unit 的对象路径 | `org.freedesktop.DBus.Properties.PropertiesChanged` | 增量更新 ActiveState/SubState/UnitFileState/ExecMainPID 等 |
| Manager | `UnitNew` / `UnitRemoved` | 面板内 unit 被外部移除/新增时刷新 |
| Manager | `JobNew` / `JobRemoved` | 操作完成判定（配合 §4.2 pending 态） |
| Manager | `UnitFilesChanged` | 触发 scanner 后台重扫 |

**StateCache**：内存字典 `(scope, unit) → ServiceInfo 运行时字段`。UI 永远只读缓存，不直接发 D-Bus 查询——保证刷新一致性与性能。

**刷新合并**：信号到达 → 更新缓存 → 标记脏 → `GLib.idle_add` 在下一主循环批次统一通知 UI（同帧多次变化只刷一次）。

**边沿检测**（交给 notifier 与 UI）：
- `ActiveState: active → failed` → 触发桌面通知（§4.4）；
- pending job 对应的 unit 状态落定 → 解除行 pending 态；
- `UnitFileState` 变化（外部 enable/disable）→ 同步自启动开关显示。

**重连策略**：D-Bus 连接断开或 `NameHasNoOwner` → 指数退避重连（1s/2s/4s/…上限 30s），重连成功后全量重扫 + 全量刷新；期间 UI 显示「连接中断，重连中…」横幅。用户会话注销/锁屏恢复同样走此路径。

### 4.4 notifier —— 异常通知

- **触发条件**：monitor 边沿检测命中 `ActiveState` 进入 `failed`（含从 activating/deactivating 失败）；
- **实现**：libnotify（gi `Notify`），标题「服务异常：<别名或 unit 名>」，正文含 `SubState` + 最近一条日志摘要（从 logadapter 环形缓冲取，不另起子进程）；
- **防抖**：同一 unit 5 秒内不重复通知（restart 风暴防护，openclaw-gateway 这类 `Restart=always` 服务尤其需要）；
- **通知动作**：点击通知 → 唤起主窗口并打开该服务详情面板；
- **配置**：`notify.on_failure` 默认 true；`on_stop`（计划外停止也通知）默认 false，M4 可开；
- **注意**：通知失败（无通知服务）时静默降级为应用内 Toast，不抛错。

### 4.5 config —— 配置管理

**路径**：`~/.config/service-manager/config.json`（XDG 规范；用户可见、可手工编辑、可导入导出）。

**Schema（v1）**

```json
{
  "version": 1,
  "theme": "auto",
  "panel": [
    {
      "unit": "dsh-web.service",
      "scope": "user",
      "alias": "DSH 网页服务",
      "added_at": "2026-12-18T09:00:00+08:00"
    }
  ],
  "notify": { "on_failure": true, "on_stop": false },
  "selfstart": { "installed": false, "start_hidden": false },
  "confirm_destructive": true,
  "tray": { "enabled": true }
}
```

| 字段 | 说明 |
|---|---|
| `theme` | `auto` / `light` / `dark`，映射 `Adw.ColorScheme.DEFAULT / FORCE_LIGHT / FORCE_DARK`（§5.6） |
| `panel[]` | 管理面板条目；`alias` 即用户自定义中文名（null 则显示 unit 名）；`scope` 决定 D-Bus 总线与 polkit 路径 |
| `confirm_destructive` | 系统级 stop/restart 二次确认开关（默认开，§7.3） |
| `selfstart.start_hidden` | 开机自启后直接缩托盘不弹主窗口（默认关） |

**读写规则**：
- 原子写：写临时文件 + `os.replace`，避免断电/崩溃产生半截 JSON；
- 任何写操作失败（磁盘满/权限）→ Toast 报错，内存态不回滚但标记「未保存」；
- `version` 字段用于未来迁移：读到更高版本 → 只读模式 + 提示升级应用；
- 面板条目以 `(scope, unit)` 为唯一键，重复添加自动去重。

### 4.6 logadapter —— 日志查看

- **命令**：系统级 `journalctl -u <unit> -f -n 200 -o cat`；用户级 `journalctl --user -u <unit> -f -n 200 -o cat`（`-o cat` 去掉元数据噪声，级别过滤用 `-p <level>` 追加）；
- **线程模型**：独立线程阻塞读 stdout，按行 `GLib.idle_add` 喂 TextView；主线程永不等待子进程；
- **环形缓冲**：内存保留最近 2000 行（`collections.deque(maxlen=2000)`），TextView 同步显示，超出自动裁剪头部——防止长日志撑爆内存；
- **跟随开关**：`-f` 持续跟随；关闭跟随 = terminate 子进程并保留已显示内容；重新开启 = 带 `--since` 重新拉起；
- **生命周期**：详情面板关闭即 terminate；应用退出统一清理（§3.3）；
- **权限降级**：系统级 journal 读取要求用户在 `adm` / `systemd-journal` 组（Ubuntu 默认首个用户满足）。启动时检测 `id -nG`，不满足则日志页显示「无系统日志读取权限（加入 adm 组后可用）」，不报错；
- **不解析日志格式**：v1 只做流式展示 + 级别过滤 + 复制，不做结构化检索（§11 未来项）。

### 4.7 selfstart —— 管理器自身开机自启

**方案（推荐）：XDG autostart**。安装动作 = 写 `~/.config/autostart/service-manager.desktop`：

```ini
[Desktop Entry]
Type=Application
Name=系统服务管理器
Exec=<项目路径>/run.sh
Icon=service-manager
X-GNOME-Autostart-enabled=true
```

- 登录时由桌面环境拉起，天然拥有图形会话与 session bus——托盘、通知、用户级服务管理全部可用；
- 卸载动作 = 删除该 .desktop 文件；配置 `selfstart.installed` 记录状态，菜单项「安装开机自启 / 取消开机自启」切换；
- 主菜单提供「启动时最小化到托盘」开关（对应 `selfstart.start_hidden`）。

**备选方案（不采用，记录理由）**：systemd 用户服务（`~/.config/systemd/user/service-manager.service` + `WantedBy=graphical-session.target`）。它更适合无人值守守护，但对 GUI 应用而言：登录前拉起无显示环境、与 XDG 会话目标耦合、Wayland 下排查成本高。XDG autostart 是托盘类应用的事实标准，故 v1 采用之；若未来需要「不登录也保持运行」，再评估 systemd 方案 + 特权守护进程（§11）。

**注意**：管理器自身作为用户级服务管理对象时，会出现在扫描清单里（它自己也是一个 unit）——允许用户把它加进面板（自管理），但 UI 对「操作自己」不做特殊拦截，仅在停止时照常二次确认。

## 5. UI 设计

### 5.1 信息架构与主窗口

- **主窗口**：`Adw.ApplicationWindow` + `Adw.ToolbarView`（顶栏悬浮风格）；
- **HeaderBar**：左侧标题「系统服务管理器」；中部搜索框（按别名/unit 名/描述即时过滤面板行）；右侧按钮「扫描服务」（打开扫描对话框）+ 主菜单（⋮）：主题三档、安装/取消开机自启、启动时最小化到托盘、关于；
- **内容区**：`Adw.PreferencesPage`，单一分组「已管理的服务（N）」，行按添加顺序排列，每行带 scope 徽章区分用户级/系统级；
- **空状态**：`Adw.StatusPage`（图标 + 「还没有管理任何服务」+ 按钮「扫描并添加」），首次启动直达此状态引导用户完成需求 1 的勾选流程。

### 5.2 服务行（`Adw.ActionRow`，需求 2 的落点）

```
┌─[●]─ 别名（中文，可编辑）───────────────────────┬─[▶][↻][■][自启动 ⬤][⋮]─┐
│       dsh-web.service · DeepSeek Harness Web 服务 │                         │
│       [用户级]                                    │                         │
└──────────────────────────────────────────────────┴─────────────────────────┘
```

| 部位 | 设计 |
|---|---|
| prefix 状态点 | 自绘圆点（CSS 类着色），映射见附录 C；pending 操作时叠加旋转 spinner |
| title | 中文别名；无别名时显示 unit 名。别名编辑：点击标题旁铅笔按钮 → 原位切换 `Gtk.Entry` → 回车/失焦保存进 config，Esc 取消 |
| subtitle | `unit 名（等宽字体）· Description` + scope 徽章（用户级/系统级，`Adw style class` 小标签） |
| suffix 按钮 | 启动 ▶ / 重启 ↻ / 停止 ■（icon button）+ **自启动开关**（`Adw.Switch`，即「设置为自启动/取消自启动」二合一，状态来自 `UnitFileState`）+ 溢出菜单（查看状态、查看日志、从面板移除） |
| 「查看状态」 | 打开详情面板（§5.4），即需求中的 status 按钮语义 |

**行级禁用规则**（与 §4.1 过滤联动）：
- `masked` → 全部按钮禁用 + 标签「已屏蔽」；
- `static` → 启动/停止/重启可用，自启动开关禁用 + tooltip「此服务不支持 enable」；
- pending（有未结束 job）→ 全部按钮禁用 + spinner；
- 用户管理器不可用 → 用户级行整体置灰 + 分组提示。

**危险操作确认**：系统级服务的 stop / restart 且 `confirm_destructive=true` 时，弹 `Adw.AlertDialog`（说明影响 + 确认/取消）；用户级服务默认不弹（可自行撤销，且停掉自己的服务影响面小）——确认矩阵见 §7.3。

### 5.3 扫描对话框（需求 1 的落点）

- **容器**：`Adw.Dialog`（模态），标题「发现的服务」，HeaderBar 含搜索框 + 「重新扫描」按钮；
- **内容**：`Adw.PreferencesPage` 两个分组：「用户级服务（104）」「系统级服务（329）」（数字随实测变化）；每行 = 复选框 + unit 名 + 描述 + 状态标签；
- **行状态**：
  - 已添加进面板 → 复选框勾选且禁用，行尾「已添加」标签；
  - 硬屏蔽命中 → 整行 insensitive + 「核心服务」标签（可见但不可选，满足「不含底层服务」又不隐藏信息）；
  - masked/static/not-found → 对应标签（§4.1 启发式）；
  - 用户管理器不可用 → 用户级分组显示降级提示（§4.1）；
- **底部操作条**：「添加所选（N）」+「关闭」；添加成功 → `Adw.Toast`「已添加 N 个服务到管理面板」，对话框可不关闭继续追加；
- **性能**：329+104 行一次性渲染可接受；若未来规模增长，改 `Gtk.ColumnView` + 虚拟化（§11）。

### 5.4 详情面板（查看状态 / 日志）

- **容器**：`Adw.Dialog` + `Adw.ViewStack` 两页签：**概览** / **日志**；
- **概览页**（`Adw.PreferencesGroup` 属性行，数据来自 StateCache + 按需 `GetAll`）：运行状态（ActiveState/SubState 双态显示）、描述、自启动状态、主进程 PID、启动时间、已运行时长、自动重启次数（NRestarts）、内存/CPU 占用（有 cgroup 统计时显示）、FragmentPath、drop-in 列表、ControlGroup 路径、`Result`（上次操作结果）；
- **日志页**：顶部工具条 = 跟随开关 + 级别过滤（`-p`）+ 清空 + 复制；主体 = 等宽 `TextView`（§4.6 环形缓冲）；
- **底部操作**：启动/停止/重启（与行按钮同逻辑同确认规则）；failed 态额外显示「重置失败状态」按钮；
- 面板打开期间该 unit 的 monitor 订阅保持激活，状态实时刷新。

### 5.5 托盘（需求 3 的落点之一）

- **实现**：`AppIndicator3.Indicator`（本机扩展已装）；图标用通用系统图标（如 `computer-symbolic`），v1 不做状态着色徽标（D5 决策）；
- **菜单结构**：

```
系统服务管理器
──────────────────────
● dsh-web.service          ▸（子菜单：启动/重启/停止/详情）
● openclaw-gateway.service ▸
   …（最多显示 8 个，超出显示「更多…」打开主窗口）
──────────────────────
显示主窗口
主题 ▸（跟随系统 / 亮色 / 暗色）
──────────────────────
退出
```

- **关窗行为**：拦截 `close-request` → `hide()` 并返回 True（进程存活）；只有菜单「退出」才真正 `app.quit()`（退出前清理子进程，§3.3）；
- **服务条目状态点**：菜单项文字前缀用 ●（绿/红/灰字符或标签），点击子菜单执行对应操作——操作逻辑与主窗口共用 controller，不复制代码；
- **降级策略**：启动时探测 AppIndicator typelib 与 `StatusNotifierWatcher`；均不可用（非 GNOME 且无扩展）→ 窗口模式运行 + 一次性通知「当前桌面不支持托盘，已以窗口模式运行」，`tray.enabled` 自动置 false 不再重试报错。

### 5.6 主题（需求 3 的落点之二）

- 三档：跟随系统（`Adw.ColorScheme.DEFAULT`）/ 亮色（`FORCE_LIGHT`）/ 暗色（`FORCE_DARK`）；
- 选择持久化到 `config.theme`，启动时应用；菜单与主窗口 ⋮ 菜单都可切换，立即生效；
- 「跟随系统」档由 libadwaita 原生响应 GNOME 的明暗切换（含日落日出），无需应用监听；
- 亮暗两套下状态点颜色需分别校验对比度（状态点用 libadwaita 语义色：`success`/`warning`/`error`/`dim-label`，自动适配主题）。

## 6. 数据结构与模块接口

### 6.1 核心数据结构（dataclass 定义级，非实现代码）

```python
Scope = Literal["system", "user"]

@dataclass(frozen=True)
class ServiceInfo:
    """扫描/缓存中的服务快照（运行时字段由 monitor 增量更新）"""
    scope: Scope
    unit: str                    # 如 "dsh-web.service"
    description: str             # 来自 list-units JSON，可能为空
    load_state: str              # loaded / not-found / …
    active_state: str            # active / inactive / failed / activating / …
    sub_state: str               # running / exited / dead / …
    unit_file_state: str         # enabled / disabled / static / masked / …
    is_enabled: bool
    can_start: bool              # RefuseManualStart=False 等综合判断
    can_stop: bool
    fragment_path: str           # 操作自启动时需要；懒加载，可为空
    n_restarts: int
    exec_main_pid: int           # 0 = 无主进程
    active_enter_ts: int         # 微秒时间戳，0 = 未知
    blocked: bool                # 硬屏蔽命中
    block_reason: str            # 命中的规则文本
    tags: tuple[str, ...]        # "static" / "masked" / "broken" / "core"

@dataclass
class PanelEntry:
    unit: str
    scope: Scope
    alias: str | None            # 用户自定义中文名
    added_at: str                # ISO 8601

@dataclass
class AppConfig:
    version: int
    theme: str                   # auto / light / dark
    panel: list[PanelEntry]
    notify: dict                 # {on_failure, on_stop}
    selfstart: dict              # {installed, start_hidden}
    confirm_destructive: bool
    tray: dict                   # {enabled}
```

### 6.2 模块接口签名（约定级）

```python
class Scanner:
    def scan(self) -> list[ServiceInfo]: ...          # 全量扫描（异步，await）
    def rescan_if_dirty(self) -> None: ...            # UnitFilesChanged 触发

class Controller:
    async def start(scope: Scope, unit: str) -> JobHandle: ...
    async def stop(scope: Scope, unit: str) -> JobHandle: ...
    async def restart(scope: Scope, unit: str) -> JobHandle: ...
    async def set_enabled(scope: Scope, unit: str, enabled: bool) -> None: ...
    async def reset_failed(scope: Scope, unit: str) -> None: ...

class Monitor:
    def watch(units: set[tuple[Scope, str]], on_change: Callable[[ServiceInfo], None]) -> None: ...
    def unwatch(unit: tuple[Scope, str]) -> None: ...
    # 内部：StateCache 维护、重连、边沿检测分发给 notifier 与 UI

class Notifier:
    def on_transition(prev: str, cur: ServiceInfo) -> None: ...   # active→failed 发通知

class ConfigStore:
    def load() -> AppConfig: ...
    def save(cfg: AppConfig) -> None: ...             # 原子写
    # 面板增删改、别名更新统一走此入口，save 后广播变更

class LogAdapter:
    def follow(scope: Scope, unit: str, level: str | None) -> None: ...
    def stop_following(self) -> None: ...
    def recent_lines(self) -> collections.deque[str]: ...  # 供通知摘要
```

**约定**：
- 所有 `async` 方法内部不阻塞主循环（异步 D-Bus 或线程池 + idle_add 回投）；
- UI 与核心层之间只通过「回调 + 信号」通信，核心层不 import GTK；
- `JobHandle` 暴露 `done: asyncio-like future` 与 `job_path`，供 pending 态与超时回退使用。

## 7. 权限与安全

### 7.1 polkit 权限模型（D3 决策落地）

| 操作类别 | polkit action | 本机默认 | 行为 |
|---|---|---|---|
| 系统级 start/stop/restart/reset-failed | `org.freedesktop.systemd1.manage-units` | `auth_admin_keep` | 每会话首次弹密码，之后缓存 |
| 系统级 enable/disable（写 wants 符号链接） | `org.freedesktop.systemd1.manage-unit-files` | `auth_admin_keep` | 同上 |
| 用户级全部操作 | —（session bus） | 免密 | 直接执行 |

- **弹窗由桌面 polkit agent 负责**，应用只处理结果：授权成功 → 执行；`ACCESS_DENIED`（用户拒绝）→ §4.2 错误表处理，不重试轰炸；
- **批量操作提示策略**（M4 批量功能）：一次会话内 polkit 缓存命中后不再弹窗；首次批量前用 AlertDialog 预告「将请求管理员授权」；
- **不引入**：setuid 二进制（高危）、sudoers 修改、pkexec 逐条包装（体验差）——均明确排除。

### 7.2 输入校验

- **unit 名校验**（任何来自扫描结果、配置、剪贴板的名字，发 D-Bus 前必过）：
  - 正则 `^[A-Za-z0-9_:.@\-]+\.service$`，长度 ≤ 256；
  - 拒绝含 `..`、`/`、空白、控制字符的名字；
  - 校验失败 → 本地报错，绝不把非法名字送进 D-Bus 或子进程参数；
- **子进程参数**：journalctl / systemctl 一律用参数数组形式启动（不经 shell），unit 名作为独立参数，杜绝注入；
- **unit 文件路径**：`EnableUnitFiles` 使用的 `FragmentPath` 必须来自 D-Bus `GetAll` 实时读取（不缓存旧路径，防包升级后路径漂移），且校验其位于预期目录（`/etc/systemd/system`、`/usr/lib/systemd/system`、`/run/systemd/system`、`~/.config/systemd/user` 等）才使用；
- **绝不执行 unit 文件内容**：应用只调用 systemd 已知方法，不解析/不执行 `ExecStart` 等字段（只读展示）。

### 7.3 危险操作确认矩阵

| 操作 | scope=system | scope=user |
|---|---|---|
| stop / restart | `confirm_destructive=true` 时 AlertDialog 二次确认 | 默认直接执行（可配置开启确认） |
| start | 直接执行 | 直接执行 |
| enable / disable | polkit 弹窗即确认 | 直接执行 |
| reset-failed | 直接执行（本身是恢复操作） | 直接执行 |
| 从面板移除 | 直接执行（只改本地配置，不碰服务） | 同左 |

### 7.4 其他安全边界

- 应用以普通用户身份运行，**不申请任何常驻特权**；所有提权都是 per-call、用户可见（polkit 弹窗）、可拒绝；
- 审计日志（§4.2）记录每次系统级操作的 scope/unit/action/结果，本地留存；
- 配置文件权限 0600（含服务清单与别名，虽非秘密但按惯例收紧）；
- 网络面：应用不监听任何端口、不发起任何网络请求（日志/通知全部本地），攻击面最小化。

## 8. 里程碑与验收标准

每个里程碑独立可演示、可验收；验收标准全部是**可观测行为**，不写虚词。

### M1 · 骨架与扫描（只读）

**交付**：应用可启动；主窗口空状态 → 扫描对话框 → 勾选添加 → 面板行显示（状态点 + 别名 + 描述 + scope 徽章）；硬屏蔽灰置；搜索过滤；monitor 实时状态刷新。

**验收标准**：
1. 扫描对话框系统级分组数量与 `systemctl list-unit-files --type=service | wc -l` 一致（±0）；用户级同理；
2. 硬屏蔽样本（`systemd-journald.service`、`dbus.service`、`ssh.service`、`NetworkManager.service`）在清单中可见、灰置、无法勾选；
3. 终端里 `systemctl --user start dsh-web`（或启动 openclaw-gateway）后，**2 秒内**面板对应行状态点变绿，无需任何手动刷新；
4. 停止某测试服务后状态点 2 秒内变灰；
5. 搜索「dsh」能过滤出 dsh-web 行（别名与 unit 名都匹配）；
6. 别名可编辑、重启应用后保留（config 落盘验证）。

### M2 · 操作闭环

**交付**：start/stop/restart/自启动开关/reset-failed；polkit 弹窗链路；详情面板（概览 + 日志跟随）；审计日志；错误处理与 pending 态。

**验收标准**：
1. 用户级测试 unit：点击启动 → pending → 2 秒内 running；点击停止 → inactive；重启计数正确；
2. 系统级操作首次触发 polkit 密码弹窗，取消后 Toast 提示且服务状态不变；同会话第二次操作不再弹窗；
3. 自启动开关：打开后 `~/.config/systemd/user/<unit>.service` 所在目录出现对应 `.wants/` 符号链接（用户级）或 `/etc/systemd/system/…wants/`（系统级，经 polkit）；关闭后链接消失；重启服务后开关状态与实际一致；
4. static 服务的自启动开关禁用且有 tooltip；masked 服务全按钮禁用；
5. 详情面板日志页：跟随模式实时滚动；关闭面板后无残留 journalctl 进程（`pgrep -f journalctl` 验证）；
6. 每次操作后 `audit.log` 追加一行合法 JSON；
7. 系统级 stop 弹二次确认（confirm_destructive 开），取消后服务不动。

### M3 · 托盘、主题与持久化

**交付**：关窗缩托盘；托盘菜单（服务快捷操作/显示主窗口/主题/退出）；主题三档；配置导入导出（基础版）。

**验收标准**：
1. 点窗口关闭按钮 → 窗口消失、进程存活（`pgrep` 验证）；托盘菜单「显示主窗口」恢复窗口；
2. 托盘子菜单对某服务执行「停止」→ 主窗口该行状态同步变灰；
3. 托盘「退出」→ 进程结束、无残留子进程；
4. 主题切到暗色 → 立即生效且写盘；重启应用保持暗色；切「跟随系统」→ GNOME 切换明暗时应用联动；
5. 面板列表（含别名、勾选状态）重启后完整恢复；导出 JSON 再导入另一台机器（或清库重导）面板一致。

### M4 · 打磨

**交付**：失败通知；管理器开机自启安装/卸载；批量操作；「启动时最小化到托盘」；（可选）托盘图标状态着色。

**验收标准**：
1. 构造失败服务（测试 unit `ExecStart=/bin/false`）→ failed 后 **5 秒内**收到桌面通知，点击通知直达详情面板；5 秒内重启风暴不重复轰炸；
2. 菜单「安装开机自启」→ `~/.config/autostart/service-manager.desktop` 出现且内容正确；「取消」后删除；注销重登后应用自动拉起；
3. 勾选 `start_hidden` 后，自启场景下应用启动即隐藏于托盘；
4. 批量 stop 3 个用户级测试服务全部成功、审计日志 3 行、polkit 弹窗不重复轰炸；
5. 回归：M1-M3 验收项抽查通过。

## 9. 测试策略

### 9.1 单元测试（pytest，不依赖显示服务器）

| 对象 | 用例要点 |
|---|---|
| 过滤器 | 硬屏蔽前缀/精确匹配；static/masked/broken 标签判定；类型过滤 |
| unit 名校验 | 合法名通过；`..`、`/`、空串、超长、控制字符拒绝 |
| config | 原子写（写一半崩溃不坏文件）；version 迁移；重复添加去重；0600 权限 |
| StateCache 合并 | list-unit-files 与 list-units 两路合并；缺失字段降级 |

D-Bus 相关逻辑用 mock（假连接返回构造的 Variant），不在单测里碰真实系统。

### 9.2 宿主集成测试（tests/host_check.sh）

**前置警告（脚本头部大写加粗）**：
- 必须在**宿主会话**运行——DSH bwrap 沙箱内 `systemctl --user` 不可达（§2 警告 1）；
- **严禁脚本触碰 `dsh-web.service`**——它是当前会话 GUI 的载体（§2 警告 2）。

脚本流程（全部使用一次性测试 unit `svc-mgr-test-<pid>.service`，`ExecStart=/bin/sleep 600`）：
1. 写入测试 unit → `systemctl --user daemon-reload` → 断言出现在扫描结果；
2. start → 轮询断言 active/running；restart → 断言 NRestarts 增加；stop → 断言 inactive；
3. enable → 断言 `.wants` 符号链接存在；disable → 断言消失；
4. `ExecStart=/bin/false` 变体 → 断言进入 failed（供通知测试）；
5. （M2 起）Controller 代码通路 start/restart/stop + 审计日志每行合法 JSON；
6. （M2 起）Controller enable/disable 符号链接；reset_failed（failed → inactive）；
7. （M2 起）LogAdapter 日志流有行 + stop 后 `pgrep` 无残留 journalctl；
8. （M3 起）托盘探测 + SNI 条目端到端注册/销毁（TrayController.start/destroy）；
9. （M3 起）配置导出/导入回环一致（cfg_to_dict → parse_config_text）；
10. 清理：stop + disable + 删除 unit 文件 + daemon-reload，`trap` 保证异常退出也清理；
11. 退出码 0 = 全部断言通过，供 CI/回归使用。

R1 黑名单断言：脚本开头校验测试 unit 变量不含 `dsh-web`（dsh-web 为当前会话载体，严禁触碰）。

### 9.3 手动验收清单

按 §8 各里程碑验收标准逐条人工执行；重点人工项：polkit 弹窗体验、托盘降级（在临时用户/无扩展环境验证一次窗口模式）、Wayland 与 X11 双栈各跑一次（本机双栈都在）。

### 9.4 回归纪律

每个里程碑完成后跑一遍 host_check.sh + 手动抽查；M4 收尾做全量回归。所有 bug 修复必须附回归用例。

## 10. 风险登记册

| # | 风险 | 影响 | 等级 | 缓解措施 |
|---|---|---|---|---|
| R1 | 测试误碰 dsh-web（当前会话载体） | 会话中断、开发环境失联 | 高 | host_check.sh 只用一次性 unit；脚本头部大写警告；dsh-web 加入脚本黑名单断言 |
| R2 | DSH 沙箱内 `--user` 不可达导致误判「功能坏了」 | 误排查、错误结论 | 中 | §2 警告 1 明示；所有验证在宿主会话；脚本在沙箱内运行时直接拒绝并提示 |
| R3 | polkit 弹窗频繁（批量操作、多系统级操作） | 体验差 | 中 | `auth_admin_keep` 会话缓存；批量前预告；操作排队合并 |
| R4 | AppIndicator 在其他桌面环境缺失 | 托盘不可用 | 中 | §5.5 降级窗口模式 + 一次性通知；未来可加 KDE SNI 注册（§11） |
| R5 | Python 3.14 过新，部分第三方库滞后 | 依赖安装失败 | 中 | 仅依赖系统包（PyGObject 系）+ 标准库；锁版本测试；避免重第三方依赖 |
| R6 | 系统 journal 读取权限（adm/systemd-journal 组） | 系统级日志页空白 | 低 | §4.6 启动检测 + 优雅提示；Ubuntu 默认用户已在 adm |
| R7 | user manager 未运行（未登录图形会话 / linger 未开） | 用户级分组不可用 | 低 | §4.1/§4.3 降级路径 + 重连；UI 明示原因 |
| R8 | 包升级导致 unit 文件路径漂移 | enable/disable 作用到旧路径 | 低 | §7.2 FragmentPath 操作时实时读取 + 目录白名单校验 |
| R9 | 误操作核心服务（清单漏网） | 系统/网络/桌面中断 | 中 | 硬屏蔽清单保守起步（附录 A）+ 系统级危险操作二次确认 + 清单可维护 |
| R10 | 长日志撑爆内存 | 卡顿/崩溃 | 低 | §4.6 环形缓冲 2000 行上限 |
| R11 | Wayland/X11 行为差异（托盘、通知） | 局部体验问题 | 低 | 本机双栈都在，M3 起双栈各验收一次 |

## 11. 未来选项（明确不在 v1，记录方向）

| 方向 | 说明 | 触发条件 |
|---|---|---|
| 特权守护进程 | root 系统服务 + 私有 D-Bus 白名单接口，免弹窗、支持无人值守批量与审计 | 用户需要「不弹窗的批量管理」或定时巡检时 |
| KDE SNI 托盘注册 | 直接实现 StatusNotifierItem D-Bus 接口，覆盖 KDE/其他 DE | AppIndicator 缺失用户出现时 |
| IM 通知 | 飞书/钉钉/邮件推送服务异常 | 桌面通知不满足时 |
| unit 编辑 / drop-in | 图形化编辑 override | 用户明确提出（当前只读是安全决策） |
| 日志结构化检索 | 按时间/级别/关键词检索历史 journal、归档导出 | journal 跟随不够用时 |
| ColumnView 虚拟化列表 | 万级 unit 规模下的渲染性能 | 扫描规模显著增长时 |
| 多用户 / 远程主机 | 管理其他用户或远程主机的 systemd | 超出「本机个人工具」定位时（架构需重估） |
| unmask / runtime enable | 更多 unit 文件态操作 | 用户提出且确认安全边界后 |
| 服务依赖树视图 | `list-dependencies` 图形化 | M4 后用户提出 |

## 附录 A · 硬屏蔽清单 v0 草案（data/hardblock.txt）

**规则语法**：每行一条，`#` 开头为注释；`prefix:<前缀>` 前缀匹配 unit 名；`exact:<unit名>` 精确匹配。修改后重新扫描即生效（§4.1）。

```text
# ---- systemd 核心组件（停了系统就坏了）----
prefix:systemd-
exact:dbus.service
prefix:getty@
prefix:user@
prefix:session-

# ---- 显示管理器（停了直接掉桌面）----
prefix:gdm
exact:sddm.service
exact:lightdm.service

# ---- 网络 / 远程通道（防误断，本地桌面用不到管理它们）----
exact:NetworkManager.service
exact:ssh.service

# ---- 可选：默认不屏蔽，注释去掉即纳入硬屏蔽 ----
#prefix:libvirt
#prefix:docker
#prefix:lxc
```

设计说明：清单**保守起步、宁严勿松**——漏屏蔽的代价是误操作风险，多屏蔽的代价只是用户改一行文本。`cron`、`cups`、`bluetooth` 等常见用户服务**不在**屏蔽之列，正常可管理。

## 附录 B · systemd D-Bus / CLI 接口速查（systemd 259 实测）

**Manager 对象**：`org.freedesktop.systemd1` @ `/org/freedesktop/systemd1`

| 方法 | 签名（实测） | 用途 |
|---|---|---|
| `GetUnit` | `(s name) → (o unit)` | 取 unit 对象路径 |
| `StartUnit` | `(s name, s mode) → (o job)` | 启动 |
| `StopUnit` | `(s name, s mode) → (o job)` | 停止 |
| `RestartUnit` | `(s name, s mode) → (o job)` | 重启 |
| `ResetFailedUnit` | `(s name)` | 重置 failed 状态 |
| `EnableUnitFiles` | `(as files, b runtime, b force) → (b carries_install_info, a(sss) changes)` | 设置自启动（传 unit 文件路径） |
| `DisableUnitFiles` | `(as files, b runtime) → (a(sss) changes)` | 取消自启动 |
| `ListUnits` | `() → (a(ssssssouso))` | 备选：D-Bus 版全量列表 |

**Manager 信号**（实测存在）：`PropertiesChanged`、`UnitNew`、`UnitRemoved`、`JobNew`、`JobRemoved`、`StartupFinished`、`UnitFilesChanged`、`Reloading`。Job 信号参数遵循标准签名（job 路径、id、unit、job 类型、状态），实现时以 introspection 复核。

**Unit 对象**（`org.freedesktop.systemd1.Unit`，service 另有 `.Service` 扩展接口）：

- 方法：`Start` / `Stop` / `Restart` / `Reload` / `ResetFailed` / `Kill` / `GetAll` / `Get` 等；信号：`PropertiesChanged`；
- 关键属性：`Id`、`Description`、`LoadState`、`ActiveState`、`SubState`、`UnitFileState`、`UnitFilePreset`、`CanStart`、`CanStop`、`NeedDaemonReload`、`StateChangeTimestamp`、`ActiveEnterTimestamp`、`InactiveExitTimestamp`、`FragmentPath`、`SourcePath`、`DropInPaths`、`Job`；
- Service 扩展属性：`Type`、`Restart`、`ExecMainPID`、`ExecMainStartTimestamp`、`NRestarts`、`MainPID`、`ControlGroup`、`MemoryCurrent`、`CPUUsageNSec`、`StatusText`、`Result`。

**CLI JSON（systemd 259 实测字段）**：

| 命令 | 顶层结构 | 字段 |
|---|---|---|
| `systemctl list-unit-files --type=service --output=json` | 数组 | `unit_file`、`state`、`preset` |
| `systemctl list-units --type=service --all --output=json` | 数组 | `unit`、`load`、`active`、`sub`、`description` |

**polkit（实测）**：`org.freedesktop.systemd1.manage-units` 与 `org.freedesktop.systemd1.manage-unit-files` 均 `auth_admin_keep`。

## 附录 C · 状态与图标映射表

| ActiveState / SubState | 显示文案 | 状态点 | 可用操作 |
|---|---|---|---|
| `active` / `running` | 运行中 | 绿（success） | 停止、重启 |
| `active` / `exited`（一次性服务 RemainAfterExit） | 运行中（已完成） | 绿 | 停止、重启 |
| `activating` / `auto-restart` 等 | 启动中 | 黄（warning）+ spinner | 等待 |
| `deactivating` / `stop-sigterm` 等 | 停止中 | 黄 + spinner | 等待 |
| `failed` / 任意 | 已失败 | 红（error） | 启动、重启、重置失败状态 |
| `inactive` / `exited`、`inactive` / `dead` | 已停止 | 灰（dim-label） | 启动 |
| 未加载（not-found 等） | 未知/损坏 | 浅灰 | 仅查看 |
| 有未结束 job（pending） | 操作中 | 蓝 + spinner | 全部禁用 |

状态点颜色使用 libadwaita 语义色（success/warning/error/dim-label），亮暗主题自动适配（§5.6）。

## 附录 D · 术语表

| 术语 | 含义 |
|---|---|
| unit | systemd 的配置/管理单元，本应用只管其中的 service 类型 |
| scope | 服务作用域：`system`（系统级，system bus + polkit）/ `user`（用户级，session bus 免密） |
| D-Bus | Linux 桌面标准进程间通信总线；system bus 与 session bus 是其中两条 |
| polkit | 桌面权限仲裁框架，管理系统级操作的密码弹窗 |
| `auth_admin_keep` | polkit 规则：需管理员密码，且结果在会话内缓存 |
| AppIndicator / SNI | 系统托盘图标标准/实现；本机 GNOME 经 ubuntu-appindicators 扩展支持 |
| fragment / drop-in | unit 主文件 / 其覆盖配置片段 |
| wants 符号链接 | enable 操作在 `*.wants/` 目录创建的依赖链接，即「自启动」的落盘形式 |
| linger | 允许用户管理器在用户未登录时继续运行的机制 |
| journal / journald | systemd 日志系统 / 其守护进程；`journalctl` 为查看 CLI |
| XDG autostart | `~/.config/autostart/*.desktop`，桌面环境登录时自动拉起应用的机制 |
| pending / job | 已发出但未落定的操作；systemd 以 job 对象跟踪，经 `JobRemoved` 信号回报 |

---

## Changelog

### 2026-12-18（M4 宿主手工验收第 1 轮反馈）

- **§4.4 / §8 M4 验收 #1 调整**：libnotify 无点击回调（本机 0.7 typelib 实测仅 `closed` 信号），「点击通知直达详情面板」降级为「点击通知由桌面环境处理（可能聚焦应用窗口）；打开详情面板 = 主窗口点服务行」。
- **实现约束（宿主实测）**：libadwaita 1.9 禁止 `AdwWindow.set_child`（用 `set_content`）；`Adw.Toast` 为 GObject（属性 `title`，无 CSS class 支持）；systemd 快 job 的 `JobRemoved` 可能先于 hub pending 登记（以完成记录窗口修复）。详见 README「已确认根因」。

### 2026-12-18（M4 收官）

- M4 手工验收五项全部通过（#1 失败通知复测 / #2 开机自启 / #3 启动时最小化到托盘 / #4 批量操作 / M1-M3 抽查随批）——**项目里程碑 M1-M4 全部完成** 🎉

---

*文档结束。评审通过后按 §8 里程碑进入 M1 开发；疑问与修订直接在本文件追加 changelog。*
