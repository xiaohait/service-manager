# 系统服务管理器（service-manager）

> 仓库：<https://github.com/xiaohait/service-manager>（私有）

管理本机 systemd **系统级** 与 **用户级** 服务的 GTK4 桌面应用：自动扫描、勾选纳入面板、
查看状态、启动/停止/重启、设置/取消自启动、托盘常驻、亮暗主题。

详细设计见 [DESIGN.md](DESIGN.md)（接口签名均在目标机器实测验证）。

## 运行要求

- Ubuntu 26.04 / systemd ≥ 254 / GNOME（Wayland 或 X11）
- 系统包：`python3-gi`、`gir1.2-gtk-4.0`、`gir1.2-adw-1`、`gir1.2-notify-0.7`、
  托盘需 `gnome-shell-extension-appindicator`（Ubuntu 默认预装）
- Python ≥ 3.12

## 启动

```bash
./run.sh
```

## 开发

```bash
python3 -m pytest            # 单元测试（不依赖显示服务器）
bash tests/host_check.sh     # 宿主会话集成测试（严禁在 DSH 沙箱内运行）
```

单元测试需要 pytest；本仓库提供 `--system-site-packages` 虚拟环境用法：

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install pytest
.venv/bin/python -m pytest tests/ -q
```

## 打包与安装（.deb）

```bash
bash packaging/build-deb.sh    # 产物 dist/service-manager_<版本>_amd64.deb
sudo apt-get install -y ./dist/service-manager_1.0.0-1_amd64.deb
```

- 安装后从应用菜单启动「系统服务管理器」，或终端运行 `service-manager`。
- 安装树：`/opt/service-manager/`（代码 + run.sh + data/hardblock.txt）、`/usr/bin/service-manager` 启动器、应用菜单条目。
- 开机自启功能不受影响：selfstart 仍写 `<安装根>/run.sh`（包内保留了 run.sh）。
- 卸载：`sudo apt remove service-manager`（用户配置 `~/.config/service-manager*` 保留）。

## 当前进度

> 更新于 2026-12-18。里程碑定义与验收标准见 DESIGN.md §8；宿主集成测试流程见 §9.2。

### 里程碑

- [x] 详细设计（DESIGN.md v1.0）
- [x] M1 扫描与主窗口 —— 代码完成 + 宿主验收通过
- [x] M2 操作闭环（启停/重启/自启/详情/日志/失败通知/审计）—— 代码完成 + 宿主验收通过（2026-12-18）
- [x] M3 托盘、主题与持久化 —— 代码完成 + 宿主验收通过（2026-12-18，DESIGN.md §8 M3 手工五条全过）
- [x] M4 打磨 —— **完成**（自动回归 host_check 18/18 + 手工验收五项全过，2026-12-18）

### M4 任务清单（2026-12-18 制定）

- [x] M4-1 开机自启模块：`core/selfstart.py` 安装/卸载 `~/.config/autostart/service-manager.desktop`（单测 11 项）
- [x] M4-2 菜单与启动行为：「安装/取消开机自启」+「启动时最小化到托盘」；`start_hidden` 勾选且托盘可用时启动即隐藏（单测 8 项）
- [x] M4-3 批量操作：行首多选框 + 面板批量栏（批量停止/批量启动/清除选择）+ `controller.batch_job` 单线程顺序执行（出错继续、逐条审计、非法项本地拒绝）+ `OperationHub.batch_request`（系统级 stop/restart 走 AlertDialog、首次系统级批量预告 polkit、防重入、逐条 toast + 收尾计数）——新增单测 13 项，全量 226 绿
- [x] M4-4 失败通知闭环：host_check 新增 §11 探针（归一化 → start 至 failed → 建立订阅 → reset-failed 转换证明订阅活性 → 再触发边沿 → 断言 `on_failed` ≤10s 且字段正确）；待第 5 次宿主复跑
- [x] M4-5 （可选）托盘图标状态着色 —— **评估后跳过**：托盘图标为静态 `computer-symbolic`，状态已由菜单 emoji 表达（§5.4）；动态着色需改 SNI `IconName` 属性声明且依赖宿主图标主题，风险大于收益
- [x] M4-6 回归：pytest 全绿（229/229 ✅ 含宿主回归修复 3 项新测试）+ host_check 全绿（18/18 ✅ 第 5 次宿主运行，含 §11）+ 文档更新
- [x] M4 宿主验收 —— 手工项 #1 失败通知 / #2 开机自启 / #3 启动时最小化到托盘 / #4 批量操作 **全部通过**（2026-12-18；验证手册见下节留档）

### M4 宿主验收手册（DESIGN.md §8 M4 验收标准逐条）

> 必须在宿主会话执行（沙箱不可达 `systemctl --user`）。全程严禁触碰 `dsh-web.service`（R1 黑名单）。

**0. 自动回归（前置门槛）**

```bash
cd ~/DSH/service-manager
.venv/bin/python -m pytest tests/ -p no:warnings   # 预期 226 passed
bash tests/host_check.sh                            # 预期 18/18 全绿（含新增 §11）
```

**1. 失败通知闭环（验收标准 1）**

```bash
cat > ~/.config/systemd/user/svc-mgr-manual-fail.service <<EOF
[Unit]
Description=M4 manual failure-notify test
[Service]
ExecStart=/bin/false
Restart=no
[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
```

1. `./run.sh` → 扫描添加该 unit 到面板 → 点「启动」；
2. **5 秒内**收到桌面通知「服务异常：…」（libnotify 无点击回调——点击通知由桌面环境处理；打开详情面板 = 主窗口点服务行）；
3. 5 秒内反复启动 → 防抖窗口内不重复弹通知；
4. 清理：`systemctl --user stop svc-mgr-manual-fail.service; systemctl --user reset-failed svc-mgr-manual-fail.service; rm ~/.config/systemd/user/svc-mgr-manual-fail.service; systemctl --user daemon-reload`

**2. 开机自启（验收标准 2）**

1. 窗口右上角 ☰ 菜单 →「安装开机自启」→ 按钮变「取消开机自启」；
2. `cat ~/.config/autostart/service-manager.desktop` 存在且 `Exec` 指向本仓库启动方式、`X-GNOME-Autostart-enabled=true`；
3. 注销重登（或重启）→ 应用自动拉起；
4. 菜单「取消开机自启」→ 文件删除。

**3. 启动时最小化到托盘（验收标准 3）**

1. ☰ 菜单勾选「启动时最小化到托盘」（需当前会话托盘/SNI 可用）；
2. 退出应用后重新启动（自启或 `./run.sh`）→ 窗口不出现，仅托盘图标；
3. 托盘菜单「显示主窗口」→ 窗口恢复。

**4. 批量操作（验收标准 4）**

1. 准备 3 个用户级测试服务（如 host_check 的 `sleep 600` unit）添加到面板；
2. 勾选各行行首复选框 → 面板顶部出现批量栏「已选 3 项」；
3. 「批量停止」→ 3 个全部成功（用户级默认不弹确认），审计日志 3 行：`tail -3 ~/.local/state/service-manager/audit.log`；
4. 「批量启动」→ 同样全部成功；「清除选择」→ 批量栏隐藏；
5. 系统级批量：添加一个系统级服务并勾选 →「批量停止」→ AlertDialog「确认停止 N 个服务？」（**首次**含「将请求管理员授权」预告行）→ 确认 → polkit 弹窗一次 → 批量执行；取消 → 不执行；
6. 同会话再次系统级批量 → 确认框不再含 polkit 预告行（会话缓存生效，不重复轰炸）。

**5. M1–M3 抽查（验收标准 5）**

按本文件留档的 M1/M2/M3 验收清单抽查主路径：扫描添加、启停/重启、详情/日志、托盘显隐、主题切换、配置导出/导入回环。

### 宿主验收状态（tests/host_check.sh）

- [x] 2026-12-18 第 1 次：11 过 / 6 挂 → 修复 3 处脚本 bug（§2 状态比较尾随空格、§2/§5 NRestarts 语义误用、§8 property 误作方法调用），§1/§6 加诊断输出
- [x] 2026-12-18 第 2 次：16 过 / 1 挂（§6 enable/disable 均 NoSuchUnit）→ 根因① GetUnit 纯内存查找 → controller/monitor 3 处改 LoadUnit
- [x] 2026-12-18 第 3 次：16 过 / 1 挂（§6 enable ✅ 通过；disable BadUnitSetting）→ 根因② DisableUnitFiles 只认 unit 名 → disable 分支改传 unit 名；另修复 test_widgets 主循环泵固定次数导致的闪断（改墙钟截止）
- [x] 2026-12-18 第 4 次：**17/17 全绿**（§6 enable/disable 双通过，符号链接创建/删除断言全过）——M2 操作闭环宿主验收完成 ✅
- [x] 2026-12-18 第 5 次：**18/18 全绿**（新增 §11 M4 失败通知闭环探针一次通过：on_failed 触发、字段正确）——M4 自动回归完成 ✅
- [x] 2026-12-18 M4 手工验收：第 1 轮暴露 4 处问题已全修（见「已确认根因」末 4 条）；复测 **#1 失败通知 ✅、#2 开机自启 ✅、#3 启动时最小化到托盘 ✅、#4 批量操作 ✅** —— M4 手工验收全部通过，**项目里程碑（M1-M4）全部完成** 🎉

### 已确认根因（宿主实测，防再犯）

- **systemd 259 `GetUnit` 是纯内存查找**（源码 `dbus-manager.c: bus_get_unit_by_name`）：已停止且无引用的 unit 会被 GC，`GetUnit` 抛 `NoSuchUnit: "Unit X not loaded."`；`LoadUnit` 按需加载（与 `systemctl` 语义一致），对不存在的 unit 也返回 not-found 路径而不报错。controller/monitor 共 3 处调用点已全部改为 `LoadUnit`（宿主验收 §6 复现并确认）。
- **`DisableUnitFiles` 只接受 unit 名，`EnableUnitFiles` 名/路径皆收**（systemd v259 `src/shared/install.c` 不对称：`do_unit_file_disable` 对参数直接 `unit_name_is_valid`，传文件路径 → `-EUCLEAN` → `BadUnitSetting: Invalid unit name <路径>`；`do_unit_file_enable` 走 `install_info_discover_and_check` 故接受路径）。controller 的 disable 分支已改传 unit 名（fragment 校验守卫保留）。
- **`NRestarts` 只统计自动重启**：手动 `systemctl restart` 不使其增加。host_check 已改用 ExecMainPID / ExecMainStartTimestamp 变化验证真实重启。
- 沙箱（bwrap）不可达 `systemctl --user`，但可达系统总线与会话总线（SNI/D-Bus 只读探测可跑）；宿主功能必须在宿主会话验证。
- 测试卫生：测试里创建的 Monitor/MainWindow 不会自动 stop，其后台线程会向 GLib 默认主循环投递 idle 源；任何依赖固定次数 `ctx.iteration` 泵送的测试都可能在长套件后段饥饿（test_widgets 曾因此闪断，已改墙钟截止）。
- **libadwaita 1.9 禁止 `AdwWindow.set_child`**（宿主 `g_error` 中止；无头单测不触发故测试套件不可见）：DetailDialog 原用 `set_child(root)` → 改 `set_content(root)`（ScanDialog/MainWindow 既有同款模式）。教训：窗口内容 API 差异只在宿主爆，新增窗口类必须用 `set_content`。
- **libnotify 无 `"clicked"` 信号**（本机 0.7 typelib 仅 `"closed"`，实测）：`connect("clicked")` 抛 `unknown signal name` → 整条通知走降级路径（「桌面通知没有」的直接原因）。已移除点击回调；点击通知由桌面环境处理。DESIGN §8 M4 验收 #1「点击通知直达详情面板」相应降级（见 DESIGN changelog）。
- **`Adw.Toast` 是 GObject 而非 widget**：属性名是 `title`（非 `label`），且无 `add_css_class`——原 `_toast` 两处必崩（此前从未执行到：第一条 toast 即 30s 超时兜底路径）。已修复 + 回归测试。
- **快 job 的 pending 竞态**：`/bin/false` 类 unit 秒失败，`JobRemoved` 可能先于 `_set_pending` 登记到达 → 误弹「操作超时（30 秒）」。hub 增加 `_recent_done` 完成记录（2s 窗口）：登记前已完成的快 job 不进 pending。

### M1 验收清单（已完成，2026-12 全部通过；留档）

```bash
./run.sh                     # 启动应用（首次进入空状态页）
```

1. 点「扫描服务」→ 对话框系统级/用户级分组数量与
   `systemctl list-unit-files --type=service | wc -l`（及 `--user` 版）一致；
2. `systemd-journald.service`、`dbus.service`、`ssh.service`、`NetworkManager.service`
   在清单中可见、灰置、无法勾选；
3. 勾选添加几个服务后，终端 `systemctl --user start <某服务>` → **2 秒内**面板该行状态点变绿；
4. `systemctl --user stop <某服务>` → 2 秒内变灰；
5. 搜索框输入「dsh」能过滤出 dsh-web 行（别名与 unit 名都匹配）；
6. 点行尾铅笔按钮改别名 → 回车保存 → 重启应用后别名保留。

> ⚠️ 验收期间**严禁**对 `dsh-web.service` 做启停操作（当前会话 GUI 载体）。
