# 酷态科 10 号 Ultra 悬浮窗（Cuktech 10U Widget）

![CI](https://github.com/long5021314/cuktech-10u-widget/actions/workflows/ci.yml/badge.svg)

一个 Windows 桌面悬浮小窗：**通过电脑蓝牙直接控制酷态科 10 号 Ultra 充电器**（型号 `njcuk.fitting.ad1204`）。
不经过米家云端控制——扫码只用来换取本地蓝牙凭据，之后全部走本地 BLE；界面上能控，脚本 / AI 也能通过本地 HTTP API 控制。

> **English**: A Windows desktop widget for the CUKTECH 10 Ultra charger (`njcuk.fitting.ad1204`): local BLE control, live port telemetry, over-voltage guard with CSV audit log, auto-stop when fully charged, and a local HTTP API / CLI.

![仪表盘](docs/screenshots/dashboard.png)

**它解决什么问题**：10 号 Ultra 的旧固件在极低概率下会让端口卡在 20V 不协商，小电流设备（耳机、键鼠）插上去有烧毁风险。
本工具除了日常的端口开关、倒计时、场景设置之外，内置了**过压防护**（检测到高压小电流取电自动切断并落盘记录）和**充满自动停**。
> ⚠️ 软件防护只是兜底，**能升级固件请优先升级**（详见下文「过压防护与安全」）。

## 功能特性

| 模块 | 能力 |
|---|---|
| **悬浮球 / 面板** | 贴边半透明小球只显示总功率；鼠标靠近自动展开面板，离开自动收回；可拖动、贴边吸附、固定展开 |
| **实时功率** | 总功率大数字 + 120W 进度环 + 约 80 秒曲线；四口 C1/C2/C3/A 的电压、电流、功率、协议 |
| **端口控制** | 每个口独立开关；端口详情里设倒计时断电（15/30/60/90/120 分钟） |
| **充电器设置** | 场景模式（AI 智能 / 数码生态 / 单口 / 均衡）、息屏时间、屏幕语言、空闲息屏、方向锁、USB-A 小电流 |
| **过压防护** | 高压口出现小电流取电时自动断开该口；普通 / 严格两种模式；触发记录落盘 CSV（含四口读数快照）；防护离线提醒 |
| **充满自动停** | 高压口 0A 空载持续 N 分钟自动断电；四口可独立勾选 |
| **外观** | 深色经典 / 透明（跟随 Wallpaper Engine 或系统壁纸）/ 模糊（Win11 亚克力）；展开 / 收起过场动画 |
| **连接与通知** | 托盘图标、断线 / 重连 / 防护离线系统通知、连接诊断统计（断线次数与时间）、开机自启、单实例、多设备管理 |
| **自动化接口** | 本地 HTTP API（`127.0.0.1:8765`）+ 命令行 `tools/ctl.py`；`--demo` 演示模式无需硬件 |

## 截图

| 设置 | 端口详情 | 添加设备（米家扫码） |
|---|---|---|
| ![设置](docs/screenshots/settings.png) | ![端口详情](docs/screenshots/port-sheet.png) | ![扫码](docs/screenshots/login-qr.png) |

| 过压防护（设置页） | 自动切断后（面板） | 防护离线提示 |
|---|---|---|
| ![过压防护设置](docs/screenshots/guard-settings.png) | ![切断后](docs/screenshots/guard-tripped.png) | ![防护离线](docs/screenshots/guard-offline.png) |

| 贴边悬浮球 | 透明背景 | 模糊背景 |
|---|---|---|
| ![悬浮球](docs/screenshots/dock-ball.png) | ![透明](docs/screenshots/bg-clear.png) | ![模糊](docs/screenshots/bg-blur.png) |

> 截图使用演示模式数据（界面带 `DEMO` 标记）；透明 / 模糊两张是真实窗口叠在测试条纹背景上拍的。

---

## 安装与运行

**系统要求**：Windows 10 / 11（64 位）、带 BLE 的蓝牙适配器、已安装 Microsoft Edge WebView2 Runtime（Win11 自带，Win10 通常已随 Edge 安装）。
只支持**酷态科 10 号 Ultra（`njcuk.fitting.ad1204`）**；同协议型号未验证。

### 方式一：下载打包好的 exe

到 [Releases](../../releases) 下载 `CuktechWidget.exe`，双击运行即可（免安装单文件，首次启动解包 + 连接蓝牙约 15~30 秒）。

- exe 版数据目录：`%LOCALAPPDATA%\CuktechWidget\`（`config.json`、`app.log`、`data\`、WebView2 缓存）。
- 未签名单文件，个别杀软可能对 PyInstaller 打包程序误报。

### 方式二：从源码运行

需要 **Python 3.11+**（开发验证于 3.13）。

```powershell
git clone https://github.com/long5021314/cuktech-10u-widget.git
cd cuktech-10u-widget
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

然后双击 `run.bat` 启动（无控制台，悬浮球出现在屏幕右侧；托盘有图标）。
其他入口：

```powershell
run-console.bat    # 带控制台窗口，方便看日志
run-demo.bat       # 演示模式：模拟数据，不碰蓝牙
.venv\Scripts\python.exe app.py --demo --server-only --port 8794   # 只跑演示 API
```

> 源码方式的数据（`config.json`、`app.log`、`data\`）就在项目根目录；可用环境变量 `CUKTECH_WIDGET_HOME` 指定其它目录。

### 方式三：自己打包 exe

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
build.bat          # 产物 dist\CuktechWidget.exe（PyInstaller onefile，约 27 MB）
```

### 快速上手

1. 启动后以**贴边悬浮球**出现（只露半个圆，显示总功率）；鼠标移上去展开面板。
2. 点顶栏设备名 ▾ →「添加设备（米家扫码）」，用**米家 App** 扫弹窗里的二维码。
   - 账号下有多台设备时会列出型号含 `njcuk / ad1204 / cuktech` 的候选供选择。
   - 扫码只需联网访问小米云一次（国内接口直连，不需要代理），用于换取 `token` 与 `BLE Key`；之后控制全部走本地蓝牙。
3. 扫码成功后凭据保存在本地 `config.json`，自动连接充电器；面板右上角变 `LIVE`、能看到实时功率即就绪。

**扫码 / 连接注意**

- **一台充电器同一时刻只能被一台主机连接**：手机米家正连着它时，电脑这边会一直「连接中…」——把米家 App 从后台划掉 / 关掉手机蓝牙即可。
- 充电器空闲一段时间会停止 BLE 广播，扫不到属正常；**插上负载或按一下充电器屏幕**即可唤醒。
- 反复扫不到但手机能看到：BLE 芯片偶发挂住，**断电 10 秒再插上**即可恢复。
- 多次重连失败可在「设置 → 设备 → 蓝牙复位」手动关 / 开蓝牙无线电（约 6 秒，会短暂断开本机其它蓝牙设备）。

---

## 使用指南

### 主面板

- **总功率**：实时总功率 + 120W 进度环 + 最近约 80 秒曲线（设备每秒推送；C3 / A 口每 10 秒兜底轮询）。
- **四口卡片**：`C1 / C2 / C3 / A` 的功率、电压、电流、协议（PD / PPS / QC / UFCS / SCP / 空闲）与开关。
- 点卡片弹出**端口详情**：三个大读数、端口输出开关、**倒计时断电**（关闭 / 15 / 30 / 60 / 90 / 120 分钟）。
- 开关关闭后卡片置灰并显示「已关闭」；被过压防护切断的显示「防护切断」。

### 设置页

- **过压防护**（最上方）：见下文「过压防护」。
- **充满自动停**：高压口 0A 空载持续设定时间后自动关闭该口（默认 10 分钟，可选 5 / 10 / 20 / 30 分钟），四口可独立勾选。
- **场景模式**：AI 智能 / 数码生态 / 单口模式 / 均衡模式。
- **屏幕与交互**：息屏时间（1 / 5 / 10 / 30 分钟 / 常亮）、屏幕语言（中文 / English）、空闲息屏、方向锁、USB-A 小电流。
- **外观与悬浮球**：小窗背景（经典 / 透明 / 模糊）、贴边悬浮球开关。
- **窗口与启动**：开机自启（写入 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，静默驻留托盘，无需管理员）。
- **设备**：型号 / 固件 / 蓝牙地址、重新连接、断开 / 连接、蓝牙复位、移除设备（需二次确认）；累计断线 / 恢复次数、上次断线时间与原因、上次连接时间（跨重启保留）。

### 外观与贴边悬浮球

- **小窗背景**：
  - `透明`（默认）：壁纸底图**跟随 Wallpaper Engine** 当前壁纸——视频壁纸循环播放，scene / web 类用预览图；当前台是全屏 / 最大化应用或 WE 未运行时回退到 Windows 系统壁纸；卡片带半透明深色底保证可读；
  - `经典`：深色玻璃；
  - `模糊`：Win11 系统级毛玻璃，窗口后方的壁纸被模糊（Win10 上可能只表现为半透明）。
- **过场动画**：收起 → 面板时从小球位置放大淡入；面板 → 收起先缩小淡出再缩窗口；展开后有 0.65 秒宽限期，光标还没离开就不倒计时收起。
- **贴边悬浮球**（默认开启）：
  - 光标停在小球上约 0.16 秒 → 弹出面板预览；光标在面板内或小球上则保持，移开约 0.65 秒后收回；
  - 点击小球 → 固定展开面板（点「—」收起并取消固定）；
  - 按住小球拖动 → 松手靠近屏幕边（26 逻辑 px 内）吸附贴边成**半圆**，松在中间则漂浮成完整圆；位置存 `ui.ball_pos`；
  - 按住顶栏 `⋮⋮` 拖动柄、左上角 logo 或顶栏空白处可拖动面板；松手时贴近屏幕边会缩成该边的半圆小球；
  - 面板里打开弹层（添加设备、端口详情、设备菜单）时不会被收回；
  - 该模式下窗口隐藏任务栏按钮（只在托盘）；是否置顶由「窗口置顶」开关独立控制（v0.8.5 起不再强制置顶），不想要这种交互可在设置里关闭。
- 设置保存在 `config.json` 的 `ui`：`{"background": "solid|clear|blur", "dock_ball": true|false, "ball_pos": {...}|null, ...}`。

### 顶栏、托盘与通知

- 顶栏：设备名 ▾ 切换 / 添加设备；图钉切换置顶（悬浮球模式同样生效）；「—」最小化（悬浮球模式下 = 收成小球）；电源键「退出」= 彻底退出悬浮窗。
- 托盘图标（闪电）：显示面板 / 窗口置顶 / 重新连接 / 退出。
- **彻底退出 vs 最小化**：关窗 / Alt+F4 只是收进托盘（进程和过压防护继续运行）；要彻底退出（过压防护一并停止），点右上角电源键或托盘菜单「退出」，并在确认框里点「是」。
- **托盘通知**：过压防护自动断电 / 切断失败、充满自动停断电 / 失败、蓝牙断线 / 重连 / 认证失败、防护离线 / 已恢复，均通过系统托盘气泡提示（不抢焦点），面板内同时弹 toast。
- 关闭窗口或 Alt+F4 会收进托盘；彻底退出请用托盘菜单「退出」。若还有真实设备开着过压防护，退出前会弹确认框（默认「否」）。
- 单实例：重复启动只会把已有窗口提到前面；源码版与 exe 版共用同一个单实例锁和 8765 端口，**不要同时运行两者**。

### 多设备

- 设备列表存在 `config.json` 的 `devices` 数组；每台设备一个独立后台 BLE 会话线程。
- 顶栏设备名可随时切换或继续添加新设备；同一台重新扫码会就地更新凭据并重连。

---

## 过压防护（20V 卡死保护）

**背景**：酷态科 10 号 Ultra（AD1204U）在旧固件（如 `2.1.2_0073`）上存在极低概率的协议芯片不响应问题——端口未经协商就可能维持在最高 20V（空载电压也不归零），此时接耳机、键盘、鼠标等低压设备可能被烧毁。官方已确认该问题，并在 `2.1.2_0079` 固件中修复（2026-11 起通过米家 App 推送）。

> **强烈建议先把充电器固件升级到 `2.1.2_0079` 或更新**。本功能只是**软件兜底**：
> 它依赖「悬浮窗正在运行 + 蓝牙已连接」，断线 / 电脑睡眠 / 程序未运行期间不工作；
> 从异常出现到切断还有「持续时间 + 约 1~3 秒蓝牙写入」的延迟。不要把它当成唯一防线。

**工作方式**：后台看门狗每 0.2 秒巡检一次已连接设备，对每个「监控端口」判断：

```
普通模式（默认）：端口开启，且  电压 ≥ 15.0 V  且  有非零小电流（≤ 0.2 A）  并持续 1.0 秒
严格模式（可选）：端口开启，且  电压 ≥ 15.0 V  并持续 1.0 秒（不看电流）
→ 立即把该端口从端口开关位图（PIID 16）里清掉，写完 0.25 秒回读确认
```

- **0A 空载不触发**（普通模式）：笔记本 / 手机在 20V 档充满、睡眠或暂停取电时是「20V / 0A」，属于正常 PD 保持电压，不会烧设备。把「电流 = 0」排除在条件外后，给电脑充电时哪怕暂时不取电也不会被误切；真有低耐压设备插上取电（出现 0.1~0.2A 小电流），仍在持续时间后自动切断。
- **严格模式适合谁**：某个监控口**只接耳机、键鼠这类低压小设备**时打开更稳——即使端口已经卡在 20V 且设备正在取电（电流高于 0.2A）也会被切断。代价是该口一插 15V+ 快充设备就会被当成异常切掉。
- 默认配置：**开启 / 普通模式，监控 C1、C2，15V / 0.2A / 1 秒**。设置页可改：总开关、严格模式、监控端口（C1 / C2 / C3 / A 多选）、电压阈值（9 / 12 / 15 / 18V）、电流阈值（0.1 / 0.2 / 0.5A）、持续时间（1 / 2 / 3 / 5 秒）。

**界面与提醒**

- 被监控端口显示绿色小盾牌；条件命中但未到持续时间时，端口徽标显示「判定 0.7s」倒计时。
- 自动切断后：弹出红色提示「过压防护：C2 口 20.0V / 0.1A，已自动断电」，端口变灰、徽标显示「防护切断」、开关自动关闭；发送失败则记录并提示「切断失败」，下一轮继续重试。
- 设置页卡片显示状态（「监控中 / 防护离线 / 已关闭 / 防护异常」）、已自动断电次数、最近触发记录与落盘条数。
- **看门狗心跳**：巡检线程异常停止时显示「防护异常」并提示重启悬浮窗。
- **触发记录落盘**：每次触发（成功或失败）追加一行到 `data/guard-events.csv`（exe 版在 `%LOCALAPPDATA%\CuktechWidget\data\guard-events.csv`；UTF-8 带 BOM，Excel 可直接打开）。列：`ts,time,device_id,device,port,voltage,current,elapsed,ok,error,seq,firmware,snapshot`，其中 `snapshot` 是触发瞬间的 JSON 快照（四口 V/A/W/协议/开关 + 当时阈值配置 + 固件 + 端口位图）。重启后自动恢复最近事件、累计次数与 `seq`；CSV 最多保留最近 5000 条，裁剪按 CSV 记录处理（兼容多行字段）；文本字段若以 `=` `+` `-` `@` 开头（含前导空白绕过）会前置 `'` 防止 Excel 公式注入。可用 `GET /api/devices/{id}/guard/log?limit=50` 或 `tools\ctl.py guard-log 20` 读取。
- **防护离线提醒**：避免「以为它还在守」——
  - 开着防护时蓝牙断开 / 认证失败，托盘通知变为「**过压防护离线**」（恢复时「过压防护已恢复」）；页面弹 toast，设置页状态变「防护离线」，端口盾牌变暗黄，仪表盘遮罩追加离线说明，小球 tooltip 标注离线；
  - 悬浮窗每 15 秒写心跳 `data/guard-heartbeat.json`；下次启动若距上次超过 90 秒，界面与托盘提示「上次离线 X（时间 → 时间），该时段没有自动断电保护」（`/api/state` 的 `guard_gap`）；
  - 运行中检测到巡检循环停顿（电脑休眠 / 系统挂起）：相邻两轮间隔 ≥10 秒且中断 ≥90 秒时记为运行期离线时段（`guard_gap.during="runtime"`）并立即提醒；只有存在开着防护的真实设备时才会触发；
  - 开机自启未开时设置页明确提示「电脑重启后悬浮窗不会自动运行，防护将失效」。

**注意事项（务必读）**

- **可能误切**：普通模式下，用 15/20V 充电的手机 / 笔记本在低功率非零涓流（0.1~0.2A）时仍可能被判定并切断。所以监控端口尽量只勾选接小电流设备的口；经常插高电压设备并会长时间涓流的口请取消勾选。
- **依赖链路**：BLE 断线、程序未运行、手机米家占着蓝牙时无法保护；从异常出现到切断约有「1 秒判定 + 1~3 秒蓝牙写入」延迟；若插上负载瞬间就异常输出，软件可能来不及。
- **遥测分辨率**：电压 0.1V、电流 0.1A；端口数据以设备推送为主，另有 10 秒兜底轮询。
- **演示模式**（`run-demo.bat`）设置页有「模拟 C1/C2 20V 小电流」按钮，可完整演练判定 → 切断 → 提示；真机模式不存在任何伪造读数的入口。
- 端口被切断后保持关闭；确认安全后可手动重新打开（防护继续生效，若仍异常会再次切断）。

### 充满自动停

- **规则**：端口开启、在自动停勾选列表里，且 `电压 ≥ 15.0V`、`电流 ≤ 0.05A`（0A 空载）持续 `minutes`（默认 **10 分钟**）→ 自动关闭该口，记录事件，弹面板提示 + 托盘通知。
- 默认开启（10 分钟、15V、四口全选）；只对 ≥15V 的口计时，5V 等低压空口不会被误关；`20V / 0.1A` 非零小电流归过压防护管，不归自动停。
- 设置页可分口独立勾选（取消的口不计时、不断电；全不选 = 都不自动停）；`ports` 为空即全关；旧配置缺 `ports` 时按四口全开兼容。
- 被停掉的口不会自动重开，需要时手动打开；非预期断电可关掉该口 / 总开关或调长时间。

---

## 本地 HTTP API 与命令行

悬浮窗运行时在 `127.0.0.1:8765` 提供本地 API（界面自己也用它）。完整接口列表：浏览器打开或 `curl http://127.0.0.1:8765/api/help`。

- 仅监听 `127.0.0.1`，校验 `Host` / `Origin`，拒绝其它网页的跨站写入。
- 写操作只允许公开的开关 / 显示 / 场景 / 倒计时 / 协议开关，带白名单与范围校验；不改电压电流与保护参数；设备未就绪返回 `409`。
- 端口 8765 被占用时自动顺延到 8766…8775；实际端口写在 `data/runtime.json`（`ctl.py` 会自动找到）。

### 命令行封装

```powershell
.venv\Scripts\python.exe tools\ctl.py status                 # 四口读数与设置一览
.venv\Scripts\python.exe tools\ctl.py devices                # 列出设备
.venv\Scripts\python.exe tools\ctl.py port c1 off            # 关 C1 口
.venv\Scripts\python.exe tools\ctl.py countdown c1 60        # C1 口 60 分钟后断电（0=取消）
.venv\Scripts\python.exe tools\ctl.py mode balance           # 场景：ai / digital / single / balance
.venv\Scripts\python.exe tools\ctl.py settings screen_timeout=4 language=0 idle_screen=0
.venv\Scripts\python.exe tools\ctl.py set 19 1               # 按 PIID 写（白名单）
.venv\Scripts\python.exe tools\ctl.py connect|disconnect|reconnect [dev_id]
.venv\Scripts\python.exe tools\ctl.py guard                      # 过压防护配置 + 最近触发记录
.venv\Scripts\python.exe tools\ctl.py guard-log 20               # 读取落盘的触发记录（含四口读数快照）
.venv\Scripts\python.exe tools\ctl.py guard-set enabled=true strict=false ports=c1,c2 voltage=15 current=0.2 hold=1
.venv\Scripts\python.exe tools\ctl.py guard-sim c2 20 0.1        # 仅演示模式：注入 20V/0.1A 小电流演练
.venv\Scripts\python.exe tools\ctl.py auto-stop                  # 充满自动停配置与最近记录
.venv\Scripts\python.exe tools\ctl.py raw GET /api/help          # 直接调任意接口
```

### 主要接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 全部设备快照 + 登录状态 + UI 偏好 + `guard_gap`（离线时段 `{from_ts,to_ts,seconds,during?}`；`during="runtime"` 为运行中检测到的休眠/挂起中断；无则 `null`） |
| GET | `/api/devices/{id}` | 单设备快照（`phase / total_power / ports / settings / props`） |
| POST | `/api/devices/{id}/ports/{port}` | `{"on": true\|false}`，port = `c1/c2/c3/a` |
| POST | `/api/devices/{id}/ports/{port}/countdown` | `{"minutes": 0~1440}` |
| POST | `/api/devices/{id}/mode` | `{"mode": "ai"\|"digital"\|"single"\|"balance"}` 或 1~4 |
| POST | `/api/devices/{id}/settings` | `{scene?, screen_timeout?, language?, usb_a_low_current?, idle_screen?, orientation_lock?}` |
| POST | `/api/devices/{id}/props/{piid}` | `{"value": int}`，通用白名单写入（见下表） |
| POST | `/api/devices/{id}/guard` | 过压防护配置 `{enabled?, strict?, ports?, voltage?, current?, hold?}`（纯本地配置，不要求蓝牙在线） |
| POST | `/api/devices/{id}/guard/simulate` | 仅 `--demo`：`{port, voltage?, current?, seconds?}` 注入模拟读数演练防护 / 自动停 |
| GET | `/api/devices/{id}/guard/log` | 落盘的防护触发记录 `?limit=50`（1~2000，新的在前，含 `snapshot` 读数快照） |
| POST | `/api/devices/{id}/auto_stop` | 充满自动停配置 `{enabled?, minutes?(0.05~720), voltage?(5~20), ports?(["c1","c2","c3","a"])}` |
| POST | `/api/devices/{id}/connect / disconnect / reconnect` | 会话控制 |
| POST | `/api/login/start` → GET `/api/login/status` → POST `/api/login/pick` `{did}` | 扫码添加设备流程（通常由小窗界面驱动） |
| POST | `/api/ui` | `{always_on_top?, auto_start?, background?: solid\|clear\|blur, dock_ball?: bool, ball_pos?: {dock,x,y}\|null}` |
| POST | `/api/system/radio-reset` | 蓝牙无线电关→开复位 |

另有 `POST /api/devices`（手动给 `mac/token/ble_key`）、`PATCH /api/devices/{id}`（改名）、`DELETE /api/devices/{id}`。

设备快照关键字段：

- `guard`：`{enabled, strict, ports, voltage, current, hold, active, alive, heartbeat_age, pending: {"c1": 0.6}, trips, seq, events, log_total, log_file}`（`events` 每条可带 `snapshot`）；
- `auto_stop`：`{enabled, minutes, voltage, ports, active, alive, heartbeat_age, pending: {"c1": 12.3}, trips, seq, events}`（`pending` 为已空载秒数）；
- `conn`：`{drops, reconnects, auth_failures, down, auth, ever_ready, last_drop_ts, last_ready_ts, last_auth_ts, last_detail}`（累计值跨重启保留，存 `data/conn.json`）；
- `pending` 是命中条件后已持续的秒数，`alive` 是看门狗心跳是否正常，`events` 新的在前（`{seq, ts, port, voltage, current, elapsed, ok, error}`）。

**可写 PIID 白名单**：

| PIID | 含义 | 取值 |
|---|---|---|
| 5 | 场景模式 | 1 AI 智能 / 2 数码生态 / 3 单口 / 4 均衡 |
| 6 | 息屏时间 | 1=5 分钟、2=10 分钟、3=30 分钟、4=常亮、5=1 分钟 |
| 8 / 9–12 | 倒计时设置 / C1–C3、A 口倒计时（分钟） | 0–1440 |
| 13 | 语言 | 0=English、1=中文 |
| 15 | USB-A 小电流 | 0/1 |
| 16 | 端口位掩码 | bit0=C1、bit1=C2、bit2=C3、bit3=A |
| 19 | 空闲息屏 | 0/1 |
| 20 | 屏幕方向锁 | 0/1 |
| 21 | 协议开关位图 | 32 位（PD/PPS/UFCS/SCP 按位） |

> 设备在界面里点「断开」后，任何写操作返回 409。

### 只跑后端（不建窗口）

```powershell
.venv\Scripts\python.exe app.py --server-only            # 仅本地 API，供脚本控制
.venv\Scripts\python.exe app.py --demo --server-only     # 演示数据
```

`--server-only` 不占单实例互斥量，可与悬浮窗用 `--port` 并存；没有 `config.json` 时需先扫码或用 `POST /api/devices` 填凭据。

---

## 项目结构

```
cuktech-10u-widget/
├─ app.py                    入口：HTTP 服务线程 + pywebview 无边框置顶小窗 + 托盘 + 单实例
│                            （打包后只读资源在 sys._MEIPASS，数据写 %LOCALAPPDATA%\CuktechWidget）
├─ run.bat / run-demo.bat / run-console.bat / build.bat
├─ requirements.txt / requirements-dev.txt / config.example.json
├─ backend/
│  ├─ manager.py             多设备管理、config.json、写入白名单/串行锁、扫码登录回调、看门狗线程
│  ├─ guard.py               过压防护规则、运行态、触发记录 CSV 落盘（纯逻辑，可单测）
│  ├─ autostop.py            充满自动停规则与运行态（高压口 0A 空载计时 → 自动断电；分口）
│  ├─ dock.py                贴边悬浮球/面板窗口控制：悬停保持、点击、拖动停靠、过场动画调度、背景模糊（Win32）
│  ├─ session.py             单设备 BLE 会话（连接→认证→推送监听→重连）
│  ├─ ble/                   MiOT BLE 控制器与协议常量（移植自上游 MIT 项目，见致谢）
│  ├─ state.py / state_protocol_v2.py   端口数据与协议解码
│  ├─ xcloud.py / login.py   小米云设备码登录（扫码）→ 设备列表 → token / beaconkey
│  ├─ server.py              aiohttp 本地 API + 静态页服务（Host/Origin 校验）
│  ├─ demo.py                演示模式模拟会话
│  └─ winutil.py             开机自启（HKCU Run）
├─ web/
│  ├─ index.html / style.css / app.js    前端（无外部依赖，离线可用）
│  ├─ _preview.html / _selftest.html     开发用：界面状态预览壳 / 无头浏览器交互自测
├─ tools/
│  ├─ ctl.py                 命令行控制（自动查找项目或 AppData 的 runtime.json）
│  ├─ make_icon.py           生成图标
│  ├─ shot_window.py         开发用：截取真实窗口
│  ├─ run_selftest.py        开发用：无头 Chrome/Edge 跑 _selftest.html（107 项）
│  ├─ test_guard_demo.py     演示模式防护全链路（落盘/快照/guard-log/ctl.py）
│  ├─ test_guard_persist.py  进程内：落盘/重启恢复/CSV 裁剪多行字段/公式注入/乱序排序/休眠中断
│  ├─ test_autostop_demo.py  演示模式充满自动停（分口独立，10 步）
│  ├─ test_conn_demo.py      进程内：断线 / 重连 / 认证失败通知 + 连接统计持久化
│  ├─ test_autostop_notify.py 进程内：满电通知文案
│  ├─ test_dock_anim.py      真窗口过场动画逐帧抓取（会短暂移动鼠标）
│  ├─ test_real_regression.py 真机回归（写+回读+还原、真机触发防护、重连；见 docs/真机回归报告）
│  └─ archive_release.py     本地版本归档工具（dist/archive/<版本>/）
├─ assets/                   图标
├─ docs/screenshots/         界面截图
├─ docs/真机回归报告-20261221.md
├─ LICENSE / THIRD-PARTY-NOTICES.md / licenses/
```

## 开发与测试

全部测试都不需要真实充电器（除 `test_real_regression.py`）：

```powershell
# 1) 语法检查
.venv\Scripts\python.exe -m compileall -q app.py backend tools
node --check web\app.js

# 2) 进程内单测 / 集成（无需启动服务）
.venv\Scripts\python.exe tools\test_guard_persist.py
.venv\Scripts\python.exe tools\test_conn_demo.py
.venv\Scripts\python.exe tools\test_autostop_notify.py

# 3) 演示模式全链路（先起一个演示服务）
.venv\Scripts\python.exe app.py --demo --server-only --port 8794
#   另开一个终端：
.venv\Scripts\python.exe tools\test_guard_demo.py
.venv\Scripts\python.exe tools\test_autostop_demo.py
.venv\Scripts\python.exe tools\run_selftest.py http://127.0.0.1:8794/static/_selftest.html
```

- 测试写临时目录，不会碰你的 `config.json` / 真实数据。
- `run_selftest.py` 会自动寻找 Chrome 或 Edge；找不到时设置环境变量 `CHROME_PATH` 指向 `chrome.exe`。
- `tools\test_guard_demo.py` 会改动演示服务里的防护 / 端口状态，前端自测假设演示服务处于初始状态——请对**全新启动**的演示服务运行自测（或另起一个端口）。
- `tools\test_real_regression.py` 会启动真实实例并逐项写设备设置再还原（含一次真机过压防护触发）；**仅在确认安全、没有其它悬浮窗实例运行时使用**。
- CI（GitHub Actions，Windows）：编译检查 + 上述非蓝牙测试 + 演示服务集成测试 + 前端自测，见 `.github/workflows/ci.yml`。

## 已知限制

- 只在**酷态科 10 号 Ultra（`njcuk.fitting.ad1204`，固件验证于 `2.1.2_0073`）**上验证过协议；其它型号未测试。
- 非官方逆向接口，固件升级可能失效；只操作公开开关 / 显示设置，**不能改输出电压电流、不能改保护参数、不能自定义充电器屏幕画面**。
- ⚠️ 旧固件 `2.1.2_0073` 属于官方确认有缺陷的版本，请优先升级到 `2.1.2_0079` 或更新。过压防护只是兜底：**需要小窗在运行且蓝牙已连接**，离线期间不工作（会通过通知、界面状态和 `guard_gap` 提示，但无法保护）。
- **读不到接入设备的类型与电量**：协议（PIID 1~21）里没有任何设备品牌 / 型号 / 类型 / 电量字段（PIID 22+ 属性不存在），USB-C 线也没有数据通道；所以没有设备识别、没有电量显示。
- 协议开关（PIID 21）可从 API 读写，界面暂未提供开关面板。
- 默认**不自动复位蓝牙无线电**（避免把耳机 / 鼠标断掉），需要时在设置页手动点「蓝牙复位」。
- 认证连续失败 3 次停在「认证失败」状态（通常 token 失效，需移除设备后重新扫码）。
- 展开动画前约 0.32 秒的停顿是故意的：WebView2 透明窗改尺寸后画面需要 0.2~0.45 秒刷新，立即播动画会被吞掉。
- 透明窗口缩放采用「先隐藏 → 改尺寸 → 显示」（`backend/dock.py`），否则 WebView2 透明底会失效露出白底。
- exe 为未签名 PyInstaller 单文件。
- 电源事件 / 真实 Windows 休眠恢复的离线检测：逻辑经单测覆盖，并在 2026-12-22 真机实测通过（电脑睡眠 2 分钟以上再唤醒 → 托盘弹出「过压防护离线提醒」、设置页显示离线时段并标注「疑似电脑休眠/系统挂起」）。

## 排障

| 现象 | 处理 |
|---|---|
| 小窗打不开 / 没反应 | 看 `app.log`；确认 8765 未被占用；用 `run-console.bat` 看输出 |
| 一直「连接中…」 | 断开手机米家对充电器的连接；插负载或按屏幕唤醒充电器；拔插充电器电源等 10 秒 |
| 扫不到设备 | 充电器 BLE 可能挂住 → 断电 10 秒；或点「蓝牙复位」 |
| 认证失败 | token 可能失效（换绑 / 重配对）→ 移除该设备重新扫码 |
| 添加设备报「账号下没有可用的设备」 | 确认充电器已在米家 App 绑定并在线过 |
| 过压防护不触发 | 确认防护开关开着、该口已勾选监控端口、设备为「已连接」；再核对阈值 / 持续时间是否满足 |
| 设置页显示「防护离线」 | 蓝牙未连接（重连中 / 休眠 / 手机米家占用 / 手动断开），此时没有自动断电保护；连上后自动恢复 |
| 正常充电被「防护切断」 | 该口接了高压设备且电流降到了阈值以下；在设置里取消勾选该口，或调大电流阈值 / 持续时间 |
| 触发记录在哪 | `%LOCALAPPDATA%\CuktechWidget\data\guard-events.csv`（源码版在 `data\guard-events.csv`），或 `tools\ctl.py guard-log 50 --json` |
| 开了悬浮球后小窗变白 / 不透明 | 退出托盘后重新启动；仍不行看 `app.log` 有无 `dock` 报错 |
| 鼠标移到小球上没反应 | 小球只露半个圆，光标需进入其周围约 22px；刚收回的 0.6 秒内不会再次展开 |
| 「模糊」背景看起来只是半透明 | 依赖 Win11 窗口合成；Win10 上可能只表现为半透明 |
| 鼠标靠近后约半秒面板才出来 | 正常：0.32s 等 WebView2 刷新 + 0.24s 放大淡入；可调小 `web/app.js` 的 `PANEL_IN_DELAY_MS` |
| exe 启动慢 | onefile 解包 + BLE 连接需 15~30 秒；日志在 `%LOCALAPPDATA%\CuktechWidget\app.log` |

## 安全与凭据

- `config.json` 里的 `token` 与 `ble_key` **等于这台充电器的蓝牙控制权**：只存本地，不要发给别人或提交到仓库。`.gitignore` 已排除 `config.json`、`app.log`、`data/`、`webview/`、`dist/` 等；提交前请再确认 `git status`。
- 如果怀疑泄漏：在米家里重置设备 / 换绑，或移除设备后重新扫码，会自动更新凭据。
- HTTP API 仅绑定 `127.0.0.1` 并校验 `Host`/`Origin`；仍建议只在可信的本机环境运行。
- 本项目为爱好者作品，与酷态科（CUKTECH）/ 小米无任何关联；涉及高功率充电器和官方确认的硬件缺陷，请自行评估使用风险，**优先升级固件**。

## 版本记录

| 版本 | 说明 |
|---|---|
| v0.1 | 基础悬浮窗、四口控制、倒计时、场景、米家扫码、多设备、本地 API + CLI |
| v0.2 | 过压防护（自动切断、严格模式、看门狗心跳） |
| v0.3 | 三种背景 + 贴边悬浮球 |
| v0.4 | 过场动画、真机回归、exe 打包、透明跟随 Wallpaper Engine 壁纸 |
| v0.5 | 充满自动停、托盘通知 |
| v0.6 | 自动停分口独立、断线 / 重连通知 |
| v0.7 | 连接诊断统计、版本归档 |
| v0.8.0 | 尝试桌面电量卡片（后因协议无电量数据且体验不佳于 v0.8.1 移除） |
| v0.8.1 | 移除电量小组件与设备电量弹层 |
| v0.8.2 | 防护触发记录落盘（CSV + 读数快照）、防护离线提醒、退出确认、启动离线时段 |
| v0.8.3 | 独立审计修复：CSV 裁剪按记录、日志按 ts/seq 排序、公式注入中和、运行期休眠中断检测 |
| v0.8.4 | 二次复核修复：公式注入前导空白绕过、休眠提醒仅在防护启用时触发；**开源发布** |
| v0.8.5 | 置顶开关与贴边悬浮球解耦（悬浮球不再强制置顶，点图钉立即生效）；新增面板右上角电源「退出」键；修复托盘退出确认框看不到导致进程退不掉、退出卡死兜底看门狗 |

## 致谢与许可

[MIT License](LICENSE) © 2026 longlong

BLE 协议实现与登录流程大量参考并移植自以下 MIT 开源项目（详见 `THIRD-PARTY-NOTICES.md` 与 `licenses/`）：

- [li-hardy-han/cuktech-10-ultra-control](https://github.com/li-hardy-han/cuktech-10-ultra-control)：Windows BLE 控制器、会话重连策略、米家扫码登录
- [kairui1108/cuktech-ble-ha](https://github.com/kairui1108/cuktech-ble-ha)：原始协议逆向、状态解码
- [PiotrMachowski/Xiaomi-cloud-tokens-extractor](https://github.com/PiotrMachowski/Xiaomi-cloud-tokens-extractor)：小米云设备码登录思路
