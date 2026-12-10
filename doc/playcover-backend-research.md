# 勘察结论与实施方案：Mower 接入 PlayCover 设备后端

> 对应指导书：`doc/Mower接入PlayCover双号长草技术指导书.md`（主工作区）
> 本轮范围：仅勘察与方案，未修改任何 Mower 代码。
> 勘察时间：2026-12-09。代码基线：`dsh-ef5479f1-1b18`（含上游 `337439b65`）。

## 1. 结论先行

指导书的技术前提（协议、能力边界、资源层差异）全部成立，但有四处需要修正，其中两处会改变工作量估算：

1. **Mower 的设备层已具备后端扩展点。** `DeviceAdapter` 协议与 `LegacyDeviceAdapter` 已存在（`arknights_mower/utils/device/application.py:87-121`），`DeviceControl` 通过构造函数注入 adapter。指导书设计的“新增 `PlayCoverDevice` 子类”比实际需要更笨重：应当新增一个 `PlayCoverDeviceAdapter`，而不是继承 1798 行的 `Device`。
2. **`start_app` 不缺失。** MAA 的 `PlayToolsController::start_game` 确实返回 true 而不做事（`src/MaaCore/Controller/PlayToolsController.cpp:175-180`），但 MaaFramework 的 `PlayCoverControlUnitMgr::start_app` 通过 `NSWorkspace` 与 bundle id 真实启动应用。指导书 §5.3 的“必须整体禁用自动启动”可以放宽为“用 bundle id 启动，不重登”。
3. **截图尺寸约束比指导书预想更硬。** `validate_frame` 要求实际帧**严格等于 1920×1080**（`screenshot_backend.py:72-75`）。PlayCover 输出的不会是游戏画面而是 iPad 窗口画面，含黑边与状态栏，因此后端必须做**裁剪 + 缩放到一个 1920×1080 的帧**，而不仅是指导书 §5.2 说的“双向映射”。这层几何变换是本次改造最大的隐藏成本。
4. **多实例隔离在 Mower 里已经存在，只是入口不是 `--conf-dir`。** `webview_ui.py:872-879` 接受 `argv[1]` 作为配置 space，`manager.py` 通过 `InstanceController` 启动多个实例并分配端口（`arknights_mower/utils/manager_instances.py:1219-1300`）。指导书的 `--conf-dir` / `--instance` 参数是重复发明。

## 2. 本机勘察事实

| 项 | 实测结果 |
|---|---|
| MAA 运行时 | `/Users/mac/software_project/MAA`，`libMaaCore.dylib` **v6.23.3**，无可读源码 |
| PlayCover | `/Applications/PlayCover.app`，`CFBundleShortVersionString = 4.0.0.maa`（hguandl fork，`CFBundleIdentifier = io.playcover.PlayCover`） |
| PlayCover 容器版本 | `~/Library/Containers/io.playcover.PlayCover/VERSION = 3.1` |
| 已安装游戏 | `~/Library/Containers/io.playcover.PlayCover/Applications/com.hypergryph.arknights.app`，`CFBundleIdentifier = com.hypergryph.arknights`，`CFBundleShortVersionString = 2.8.01` |
| PlayTools | `~/Library/Frameworks/PlayTools.framework`，版本 **1.1.7**，`DTPlatformVersion 27.1`；`otool -L` 确认已注入 `Arknights` 可执行文件 |
| 实例数量 | **1 个**（仅 `com.hypergryph.arknights.app`），没有第二个 bundle id |
| 图省事但要紧的一点 | 容器布局是 `Applications/<bundle>.app`，**没有** `Data` 目录；MaaFramework 的 `start_app` 搜索路径 `.mm` 写成 `~/Library/Containers/io.playcover.PlayCover/Applications` 是对的 |

游戏当前未运行，无 MaaTools 监听端口，因此本轮的协议结论来自源码而非抓包。

## 3. 协议：以源码为准

指导书 §1.3 提示“帧格式在历史版本间不一致”，要求逐字节核对。核对结果：

**权威客户端**：`MaaXYZ/MaaFramework` → `source/MaaPlayCoverControlUnit/Client/PlayToolsClient.cpp`（285 行，读全）。
**权威服务端**：hguandl 的 PlayTools（本机 1.1.7），作为 `PlayTools.framework` 注入游戏。

逐字节的帧格式：

| 命令 | 请求 | 响应 |
|---|---|---|
| 握手 | 4 字节 `4D 41 41 00`（`MAA\0`） | 4 字节 `OKAY` |
| `VERN` | 6 字节 `00 04 'V' 'E' 'R' 'N'` | 4 字节大端 `uint32` 版本号，最小要求 **2** |
| `SIZE` | 6 字节 `00 04 'S' 'I' 'Z' 'E'` | 2 字节大端 `uint16` 宽 + 2 字节大端 `uint16` 高 |
| `SCRN` | 6 字节 `00 04 'S' 'C' 'R' 'N'` | 4 字节大端 `uint32` 长度 + 该长度的 **RGBA** 数据 |
| `TUCH` | 2 字节长度 `00 0A` + `'T' 'U' 'C' 'H'` + 6 字节负载（总线共 12 字节） | 无（写成功即成立） |
| `TERM` | 6 字节 `00 04 'T' 'E' 'R' 'M'` | 无 |

`TUCH` 负载 6 字节：`phase(1B)` + `x(2B 大端)` + `y(2B 大端)` + `contact(1B)`。phase 取值 `Began=0`、`Moved=1`、`Ended=3`。

**长度字段必须覆盖命令与坐标，值恒为 `0x000A`。** 服务端按长度只读这么多字节，随后按固定偏移取 `content[4]` 作 phase、`u16(5)`/`u16(7)` 作坐标、`content[9]` 作 contact。只声明 `0x0004` 而把坐标接在帧外，会让服务端拿到 4 字节的 `TUCH` 后读 `content[4]` 越界，`MaaTools.toucherDispatch` 直接触发 `EXC_BREAKPOINT` 把整个游戏进程打崩（2026-12 实测：`Arknights-2026-12-10-103421.ips`，栈顶 `Data._Representation.subscript.getter`）。

几个影响实现的细节：

- **请求头布局是“2 字节长度 + 4 字节 ASCII 命令”**，长度字段在命令之后字节的个数。指导书提到的“4 字节命令 + 4 字节小端宽高”那一版属于 MaaFramework 内部 `PlayCoverControlUnit` 自己的事务封装，**不是 wire format**，不要照抄。
- `SCRN` 返回的长度理论上应等于 `宽 × 高 × 4`；不等时 MaaFramework 只记警告继续读（`PlayToolsClient.cpp:238-242`）。我方客户端应当把不等视为协议异常。
- `SCRN` 不重连：一次读失败即 `close()`，下次调用重新 `open()`（重握手 + `VERN` + `SIZE`）。
- `contact` 是单字节，PlayCover 实际只支持 **contact 0**。

**MAA 侧的差异（用于 MAA 集成，不是设备后端）**：`PlayToolsController::connect` 的第三个参数 `config` 支持 `"MacBGR"`（要求协议版本 ≥ 3）与 `"MacSCK"`（改用 ScreenCaptureKit 抓窗口）。默认是 `"MacRPC"` 以外的 RGBA 路径。指导书 §7 说“macOS 27 + 优化加速截图失败可切系统屏幕捕捉”对应的就是这个 `MacSCK`。

## 4. 能力边界（源码实证）

| 能力 | MaaFramework `PlayCoverControlUnitMgr` | MAA `PlayToolsController` | Mower 后端处置 |
|---|---|---|---|
| 截图 | 支持，`COLOR_RGBA2BGR`（`PlayCoverControlUnitMgr.cpp:96`） | 支持，RGBA 或 MacSCK | 实现，自己转 BGR→RGB |
| 点击 | `click`/`swipe` 标记 deprecated，改走 `touch_down`/`touch_up` | `click = down && up` | 实现：`down(0,x,y)` → 约 50 ms → `up(0)` |
| 滑动 | `touch_down`/`touch_move`/`touch_up`，`with_pause` 不支持 | 有绝对节拍的逐步插值，支持 extra swipe | 实现：分段插值 + 抬手兜底 |
| `start_app` | **支持**，`MacOSAppLifecycle::start_app(intent, .../Applications)` | 返回 `true` 但不做事 | 由后端用 bundle id 启动 |
| `stop_app` | 支持，发 `TERM` | 支持，发 `TERM` | 实现，`TERM` 后重新发现 |
| `input_text` | **不支持** | **不支持** | 禁用登录输密码路径 |
| `click_key` / `key_down` / `key_up` / `press_esc` | **不支持** | **不支持** | 依赖按键的分支需降级 |
| `inactive` | 返回 `true` | — | 无需后台化 |
| 多点触控 | 协议层 contact 可传但实际只有 0 | 只有 0 | 单点手势，不能模拟双指缩放 |

MaaFramework 里 `uuid`（bundle id）**只被原样保存与回读**（`PlayCoverControlUnitMgr::request_uuid`），完全不参与连接与启动——连接只靠 `address`。所以**基于端口串号的风险是真实存在的**，不能指望 bundle id 帮你校验：同一台机器上两个实例，如果拿错端口，协议层不会报错。

## 5. Mower 侧的关键勘察

### 5.1 后端扩展点（好消息）

`DeviceControl` 的构造签名接收 `adapter: DeviceAdapter[D]`（`application.py:253-271`），`create_device_control()` 目前固定传 `LegacyDeviceAdapter()`（`application.py:189`、`:200`）。`DeviceAdapter` 只要求三个方法：`open`、`open_verified`、`rebind`。

真正的耦合点在于 `DeviceControl._start` 的流程（`application.py:960-1120`）：

1. `self._session.bind(profile, ...)` —— ADB 会话绑定
2. `self._recover_adb_server(deadline)` —— 共享 ADB server 恢复
3. `self._preparation.begin(...)` / `self._session.resolve_adb(...)` —— ADB 路径解析与整备
4. `self._session.ensure_ready(...)` —— 等待设备就绪
5. `self._preflight` → `self._check_profile(profile)` —— **完整的 ADB 预检**
6. `self._adapter.open_verified(...)` —— 打开设备

第 1–5 步全部是 ADB 专属。`PlayCoverDeviceAdapter` 无法“在 adapter 里绕开”这些步骤，因为它们在 adapter 被调用之前就执行了。**必须给 `DeviceControl` 增加一条按 `preset_id` 分支的短路径**，跳过 ADB 会话/预检，直接走 `adapter.open`。

这意味着改造点比指导书 §5.2 描述的多一处：`DeviceControl._start` 需要认识“无需 ADB 的 preset”。这是必要的，但也意味着要非常小心，不能改变 `LegacyDeviceAdapter` 的任何现有路径。

### 5.2 截图契约是硬约束

- `DeviceControl.capture_once()`（`application.py:1339-1357`）在未降级时直接调用 `self._device.capture_frame()`，随后 `validate_frame` 要求 `(1080, 1920, 3)`。
- `Device.screencap()` 自己返回 `(None, img, gray)`，其中 `img` 是 RGB（`device.py:882-960`，`cv2.COLOR_RGB2GRAY` 印证）。
- 所以：`PlayCoverDevice.capture_frame()` 必须返回**已经是 1920×1080 的 RGB `np.ndarray`**。

PlayCover 给出的画面是 iPad 窗口的整屏，含：
- 顶部状态栏（时间、电量）
- 左右/上下黑边（窗口宽高比与游戏渲染比例不一致时）
- 若窗口非全屏或 Retina 缩放，尺寸还会变化

因此后端需要的是一条**几何管线**：`SCRN 原始帧 → 抠出游戏内容矩形 → 重采样到 1920×1080`。指导书 §5.2 只说“坐标双向映射”，实际上由于 `validate_frame` 的存在，**只能缩放到基准尺寸，不能保留原尺寸**。这是本次实现最大的技术点，也是我最建议先做一个离线标定工具的地方。

### 5.3 坐标

`Recognizer` 把 `w`、`h` 写死为 1920×1080（`recognize.py:80-81`），所有模板、scope、点击坐标都按这个基准标定。后端只要保证“交给识别层的是 1920×1080、点击时反向换算回设备坐标”，识别层一行都不用改——与指导书 §5.2 的最后一句一致。

### 5.4 启动 / 退出 / 按键

调用点（非测试）：

| 位置 | 行为 | PlayCover 分支处置 |
|---|---|---|
| `utils/solver.py:249-250` `restart_game()` | `device.exit()` → `device.launch()` | `exit` 用 `TERM`；`launch` 用 bundle id 拉起 |
| `utils/device/device.py:553-592` `launch()` | `am start` / `input tap` / 自定义命令 | 全部不可用，需分支 |
| `utils/device/device.py:678-684` `exit()` | `am force-stop` | 换成 `TERM` |
| `solvers/base_schedule.py:26153`、`solvers/reclamation_algorithm.py:617`、`solvers/secret_front.py:441`、`solvers/local_operation_execution.py:433` | `device.exit()` | 同上 |
| `utils/solver.py:439` | `send_keyevent(KEYCODE_BACK)` | **无按键能力**，需降级 |
| `utils/solver.py:190-201` `input()` | 登录输账号密码 | **无文本输入**，PlayCover 分支必须禁用 |
| `utils/solver.py:595+` `login()` | 完整登录状态机 | 仅保留“点快捷登录”，跳过 `LOGIN_INPUT` |
| `utils/device/device.py:701-704` `return_home()` | `send_keyevent(3)` | **无 HOME**，改为 `TERM` + 重启 |
| `config.conf.close_simulator_when_idle` / `return_home_when_idle` | 空闲关模拟器 | PlayCover 无“模拟器”概念，需禁用或改写为 `TERM` |

`login()` 里的 `LOGIN_INPUT` 分支（`solver.py:657-663`）是必须显式跳过的——否则 `self.input()` 会走到 `input()` 内置函数去等标准输入，长草场景直接挂住。这是最容易踩坑的一处。

### 5.5 MAA 集成

Mower 在本机通过 `asst.Asst` 直接连接：

```
asst.set_instance_option(2, conf.maa_touch_option)   # 2 = touch_type
asst.connect(adb_path, device_id, conf.maa_conn_preset)
```

（`solvers/base_schedule.py:25554-25579`，`utils/maa_check.py:47-48`）

已从 MAA 源码（`dev-v2` 分支）确认整条链路：

**触摸模式与连接配置是两条独立的通路。**

- `AsstSetInstanceOption(handle, 2, value)` → `Assistant::set_instance_option(InstanceOptionKey::TouchMode)`（`src/MaaCore/Assistant.cpp:180-195`），**只有** `value == "MacPlayTools"` 时才 `set_touch_mode(TouchMode::MacPlayTools)`。小写 `"adb"`/`"minitouch"`/`"maatouch"` 对应安卓模式。`InstanceOptionType.touch_type = 2`（`Python/asst/utils.py:6-10`）。
- `AsstConnect(handle, adb_path, address, config)` → `Assistant::ctrl_connect`（`Assistant.cpp:258-278`），第三个参数 `config` **只**被转发给 `PlayToolsController::connect(adb_path, address, config)`，该函数里只比较 `"MacBGR"` / `"MacSCK"` 来决定截图方式，其余一律走默认 RGBA。**它不负责选择控制器类型**——控制器类型由 `set_touch_mode` 决定（`Controller::set_touch_mode` → `m_controller_type`，`Controller.cpp:413-430`）。

因此 PlayCover 分支的正确调用是：

```python
asst.set_instance_option(2, "MacPlayTools")   # 必须，否则仍是 ADB 控制器
asst.connect("", f"127.0.0.1:{port}", "")     # 空串 → 内部回落 "General"，被 PlayToolsController 忽略
```

`adb_path` 与 `config` 都可以传空/任意值，PlayToolsController 都不使用。指导书 §5.5 说的 `touch_mode = MacPlayTools` 是对的，但把它写在“连接预设”里是错的——它是实例选项。

**副作用**：`PlayToolsController::get_uuid()` 硬编码返回 `"com.hypergryph.arknights"`（`PlayToolsController.cpp:56-60`），与实例实际 bundle id 无关。Mower 内部若用 uuid 区分实例，在 PlayCover 下会全部相同，**不能拿它做串号防护**。

**资源覆盖层**：`resource/platform_diff/iOS/resource/{tasks.json, template/*.png}` 在 MAA 官方仓库存在。MAA 的 `ResourceLoader::load(path)` 只加载传入的单一根目录（`init` 与 `platform_diff` 的叠加发生在调用方 CLI/Python 侧，不在 Core 内）；Mower 通过 `load_options(target)` 传的是 `path=Path(target)` 与 `incremental_path`。**`platform_diff_resource` 是 MAA CLI 的配置项，Mower 的 `Asst.load(**options)` 入参里没有这一项**，所以指导书 §5.5 「用 `platform_diff_resource = iOS`」在 Mower 现有集成方式下**不生效**，需要另行实现资源叠加（仿照 MAA CLI 把 `platform_diff/iOS/resource` 作为增量层传入，或在 `maa_storage` 里合并）。这是一个指导书没有预料到的额外改造点。

### 5.6 资源覆盖层

模板入口是单点：`arknights_mower/utils/image.py:31`

```python
res_name = f"{__rootdir__}/resources/{res}"
```

这是**唯一**的模板查找位置，改造成本很低——加一层“先查覆盖目录，未命中回落 base”即可，不必动 `matcher.py`，与指导书 §5.6 一致。

但要注意：OCR 与干员头像走的是 `arknights_mower/models/*.pkl`（`NORMAL.pkl`、`CONSUME.pkl`、`operator_*.model`），**不是图片覆盖层能覆盖的**。如果 iOS 版字体、字号与安卓不同，字符识别模型会失效，而这批模型文件需要重新训练，不是一个 override 目录能解决的。指导书把这一块归为“隐形大头”是准确的，但低估了：它可能不是“校准模板”而是“重训模型”。

### 5.7 多实例

已存在，不需要新建：

- `webview_ui.py:872` `space = sys.argv[1]`，`path.global_space = space` → `@app/` 全部落到该实例目录
- `manager.py` + `InstanceController.start()`（`manager_instances.py:1219+`）分配 `MOWER_MANAGER_PORT`、`MOWER_LAUNCH_ID`，走 `instance_supervisor` 监督
- 端口配置在 `ExtraPart.WebViewConf.port`（`conf.py:153`，默认 58000），`desktop_port()` 决定最终监听端口
- `views/instances.py` 在远程访问时直接 403 提示“请在运行 Mower 的电脑上使用多开管理器”

所以 P3 的隔离工作量主要在**验证既有机制在新 preset 下仍然成立**，而不是新建参数。

### 5.8 失败截图与日志

`utils/log.py:876-892` 的 `should_archive_record` 只对 `ERROR` 级别与特定文件（`_VISUAL_SOLVER_FILES`）归档截图，落到 `@app/screenshot/errors/`。PlayCover 后端需要显式打上 `archive_screenshots=True` 的 `extra`，否则握手/截帧失败不会留下画面证据。指导书 §8 要求的“失败截图归档”在这里有现成机制可复用，但**必须主动触发**。

## 6. 与指导书的出入汇总

| 指导书条目 | 勘察结论 |
|---|---|
| §1.3 “两种帧格式都对过，但都不是给你抄的” | 已核对源码：请求是 `2B len + 4B cmd`，`TUCH` 负载 6 字节大端。MaaFramework 客户端可直接参考 |
| §5.2 “新增 `PlayCoverDevice` 子类，与 `Device` 同接口” | 不可取。应新增 `DeviceAdapter` 实现，并给 `DeviceControl._start` 加免 ADB 短路径 |
| §5.2 “双向坐标映射” | 不足。`validate_frame` 硬性要求 1920×1080，必须裁剪 + 重采样 |
| §5.3 “`start_app` 不支持，必须整体禁用” | 部分不符。`TERM`/`NSWorkspace` 启动可用；不可用的是 `input_text`、按键、HOME |
| §5.1 “实现 `--conf-dir` / `--instance`” | 已存在等价机制（`argv[1]` space + `InstanceController`），不要重复实现 |
| §5.5 “`platform_diff_resource = iOS`” | 资源在官方仓库存在，但 MAA Core 的 `ResourceLoader` 只加载单一根目录；这是 **MAA CLI** 的配置项，Mower 的 `Asst.load(**options)` 不含它。**现有集成方式下不生效**，需自行实现资源叠加 |
| §5.6 “只放差异项的覆盖层” | 图片模板可覆盖；**OCR 与头像模型不可覆盖**，可能需要重训 |
| §1.4 路径 B（MaaFramework binding） | 可行（`source/binding/Python/maa/controller.py:1125` 有 `PlayCoverController`），但引入整套 MaaFramework 运行时对 Mower 是重依赖 |
| §2 “A/B 靠 bundle_id + pid + window_id 三重绑定” | bundle_id **不参与连接**。真正的绑定只能靠端口发现 + 进程/窗口校验 |

## 7. 推荐实现路径

### 7.1 路径 A：自写最小客户端（推荐）

理由不是“零依赖”本身，而是**与既有架构同构**：Mower 的 `utils/device/adb_client/` 就是自研 TCP 客户端，`DroidCast`/`scrcpy`/`MaaTouch` 也都是自管的本地 helper。再引进一个 MaaFramework 运行时会让设备层出现两套生命周期与两套错误语义。

路径 B（MaaFramework binding）的合理用途是**临时验证工具**：先用它跑通 P0，确认本机 PlayCover + MaaTools 正常，再写我们自己的客户端。不建议作为最终形态。

### 7.2 分层设计

```
arknights_mower/utils/device/playcover/
    __init__.py
    protocol.py    # 纯字节层：MAA\0 握手、VERN/SIZE/SCRN/TUCH/TERM；无 I/O 策略
    client.py      # PlayToolsClient：socket 生命周期、超时、重连、失败分类
    geometry.py    # 内容矩形标定：设备像素 ↔ 1920×1080 基准
    discover.py    # 端口发现：窗口标题 → registry 缓存 → LISTEN 扫描，逐一握手
    device.py      # PlayCoverDevice：capture_frame/standard_frame/tap/swipe/launch/exit
    adapter.py     # PlayCoverDeviceAdapter（实现 DeviceAdapter）
    launcher.py    # bundle id → 进程启动/终止（NSWorkspace 或 open -b）
```

**关键分层原则**：`protocol.py` 不持有 socket。这样协议层可以用纯字节测试覆盖（构造一个假的 TCP server，或者直接对 codec 函数做单元测试），不依赖本机有 PlayCover。

### 7.3 几何层（最需要先做实验）

建议先写一个独立的离线标定工具，不碰 Mower：

1. 连上 MaaTools，`SCRN` 存一帧原始 RGBA
2. 人眼找出游戏内容的矩形边界（上下左右黑边）
3. 计算到 1920×1080 的仿射参数
4. 把参数写进配置

配置形态建议：

```yaml
device:
  preset_id: macos.playcover
  playcover:
    bundle_id: com.hypergryph.arknights
    address: auto
    preferred_port: 0          # 0 = 不指定
    content_rect: [0, 0, 0, 0] # null/全 0 = 自动探测并报错
    target_size: [1920, 1080]
    handshake_timeout_ms: 1500
    screencap_timeout_ms: 5000
    screencap_retry: 3
```

自动探测黑边可以用“逐行/逐列方差”或“与边缘颜色一致性”判定，但**第一版建议要求人工填**，并把它作为连接失败的诊断输出（“检测到画面 1180×820，与 1920×1080 基准不符，请提供 content_rect”）。自动探测留给第二版。

### 7.4 必须改动的现有文件

| 文件 | 改动 | 风险 |
|---|---|---|
| `utils/config/device_profile.py` | `PresetId` 加 `macos.playcover`；新增 `PlayCoverConf` 子模型；`TouchBackend`/`ScreenshotBackend` 扩展或旁路 | 中：`extra="forbid"`，旧版本读到新字段会拒绝 |
| `utils/config/conf.py` | `SimulatorPart` 暴露新段；`sync_legacy_device_fields` 处理新 preset | 中 |
| `utils/device/application.py` | `create_device_control()` 按 preset 选 adapter；`_start` 增加免 ADB 短路径 | **高**：改的是所有设备共用的启动流程 |
| `utils/device/screenshot_backend.py` | `BACKEND_LABELS` 加 playcover；`validate_frame` 保持不变 | 低 |
| `utils/device/touch_backend.py` | `TOUCH_LABELS` 加 playcover | 低 |
| `utils/solver.py` | `login()` 跳过 `LOGIN_INPUT`；`restart_game()` 分支 | 中 |
| `solvers/base_schedule.py` | MAA 连接参数按 preset 分支 | 中 |
| `utils/maa_check.py` | 同上 | 低 |
| MAA 资源加载（`utils/maa_storage.py` → `load_maa_with_navigation`） | 叠加 `resource/platform_diff/iOS/resource` | **中**：指导书未提及，需独立设计 |
| `utils/image.py` | `loadres` 加覆盖层查找 | 低 |
| `ui/src/utils/deviceSettings.js` | 新增 preset 的标签与表单 | 低 |

## 8. 分阶段建议（修正后的 P0–P3）

**P0（本机已具备大半）**：本机 PlayCover 4.0.0.maa + PlayTools 1.1.7 + 游戏 2.8.01 已就位，`com.hypergryph.arknights` 已安装并注入。缺的是：
- 启动游戏，确认标题栏出现 `[localhost:端口]`
- MAA GUI 用 `MacPlayTools` 连上，跑 100 次截图
- 确认 MAA 安装目录下有 `resource/platform_diff/iOS/`

**P1**：需要**第二个实例**。当前只有 1 个 bundle id。PlayCover 复制应用会生成新 bundle id，需要分别登录；这一步必须人工。

**P2**：按 §7.3 先做几何标定工具 → 再接 `PlayCoverDevice` → 再接 adapter → 最后才动 `DeviceControl._start`。**顺序很重要**：几何层不确定之前改 `_start` 是浪费。

**P3**：验证既有 `InstanceController` 机制在新 preset 下成立。

## 9. 未解决 / 需实测的项

1. ~~MAA `Asst.connect` 的 `MacPlayTools` 连接模式名~~ —— **已解决**（§5.5）：它是 `set_instance_option(2, "MacPlayTools")`，不是连接预设。
2. ~~PlayCover 窗口实际像素尺寸~~ —— **已实测**：`SIZE` 返回窗口逻辑尺寸 1440×810，画面帧是 1920×1080；识别帧坐标乘 1.3333 得到窗口坐标，点击已按此闭环。
3. ~~游戏画面在 iPad 窗口内的实际矩形~~ —— **已实测**：窗口 1440×810 时整窗就是游戏画布，`TERM` 下按内容区居中推算的矩形直接命中；偏差时可用 `DeviceProfile.playcover_content_rect` 覆盖。
4. **iOS 版 OCR 可用性**：`NORMAL.pkl` 等模型按安卓字体训练，iOS 字体差异是否影响识别率，需在 P2 早期用单帧验证。
5. **`TERM` 后 PlayCover 的行为**：是回到桌面、还是保持进程？影响 `restart_game()` 的重启策略。
6. **hguandl fork 是否支持固定端口**：`preferred_port` 能否生效取决于绕过设置页。
7. **Mower 是否需要 iOS 资源叠加**：若 `platform_diff_resource` 不生效（§5.5），需自己写一个把 `resource/platform_diff/iOS/resource` 作为增量层合并的逻辑；这本身也是 P2 一块独立工作量。

## 10. 本轮未做的事

- ~~未修改任何 Mower 源码。~~ 已修改（见 §11）。
- 未启动游戏，未做实时协议抓包（协议结论来自 MaaFramework 与 MAA 源码）。
- 未验证 MAA `MacPlayTools` 连接模式名（见 §9.1）。
- 未新增第二个 PlayCover 实例。
## 11. 已落地的接入与测试方式

### 实现

- `arknights_mower/utils/config/device_profile.py`：`PresetId` 增加 `macos.playcover`；新增 `playcover_content_rect`（`[x, y, w, h]`，空表示按窗口尺寸推算居中矩形）。
- `arknights_mower/utils/device/application.py`：`create_device_control()` 按 `preset_id` 返回 `PlayCoverDeviceAdapter`，地址取 `Conf.adb`（即 `conf.yml` 的 `adb:`，或由 `device.last_serial` 带出）；不注册实例发现、AVD、redroid 等控制器。
- `arknights_mower/utils/device/playcover/preflight.py`：`PlayCoverPreflight` 用「连一次 PlayTools 并截一帧」作为“测试连接”的判据，替代 adb 预检。失败分 `playcover_address_missing` / `playcover_unreachable`，后者提示确认游戏已启动、窗口可见、屏幕未锁定。
- `ui/src/utils/deviceSettings.js`：预设菜单新增「PlayCover（iOS）」（仅 macOS 主机显示）；选中后只显示“连接地址”一个字段，隐藏实例、ADB 路径与启动按钮；地址占位为 `127.0.0.1:1717`。

### 实测（隔离数据目录）

`MOWER_DATA_DIR=/tmp/mower-pc-test`，`conf.yml` 写 `adb: 127.0.0.1:1717` 与 `device.preset_id: macos.playcover`：

- `create_device_control()` 返回 `PlayCoverDeviceAdapter`；`start()` 成功，`serial=127.0.0.1:1717`，`capture_frame()` 得到 1080×1920，识别为 `INDEX`（首页）。
- `preflight()` 返回 `ok=true`、`status=connected`，`observations={'frame': [1920, 1080]}`。
- 空地址与错端口分别返回 `playcover_address_missing`、`playcover_unreachable`，并带屏幕未锁定提示。

### 测试方式（不影响正在运行的 Mower + AVD）

1. **只读验证**：`python -m arknights_mower.utils.device.playcover.verify`——默认只连接、截帧、识别，不点击，不读写 Mower 配置。
2. **隔离实跑**：`MOWER_DATA_DIR=/tmp/mower-pc-test python -m arknights_mower`——配置、计划、运行状态全部落在该目录，与正在运行的实例互不可见。
3. **Web UI**：在隔离实例里选「PlayCover（iOS）」→ 填地址 → 测试连接 → 保存。

不要直接改正在运行的 Mower 所用的 `conf.yml`：`device.preset_id` 一旦改成 PlayCover，那个实例下一次读配置就会改用新后端。

## 12. 真实运行的实测结果（2026-12-10）

隔离实例用主检出的虚拟环境启动：

```bash
/Users/mac/software_project/arknights-mower/.venv/bin/python -m flask --app server run --port 5899 --host 127.0.0.1
```

`python -m arknights_mower` 没有 `__main__` 守卫，什么也不做；跑调度要显式调用入口：

```bash
MOWER_DATA_DIR=/tmp/mower-pc-test python -c "from arknights_mower.__main__ import main; main({})"
```

实测结论：

1. `/device/preflight` 走真实 HTTP 可用：成功返回 `ok=true / status=connected / observations.frame=[1920,1080]`；空地址返回 `playcover_address_missing`，错端口返回 `playcover_unreachable`。
2. 启动 → 登录 → 主界面**全自动**：日志从 `Scene 105 启动` → `9998 场景跳转` → `103 登录页面（快速）` → `首页` → 进入基建，无需人工点击。
3. `is_avd_like` 缺 `@property`，导致 `login_quickly` 走进 AVD 分支并访问不存在的 `device.control`（已修）。
4. **返回键（keycode=4）未实现**：PlayTools 只有 VERN/SIZE/SCRN/TUCH/TERM，没有按键通道。基建放大查看等场景靠 `solver.back()` 退出，异常后场景转移连续失败，最终连接超时。
5. 客户端异常断开后，游戏侧 PlayTools 会停止应答（连接被接受但 0 字节），只能重启游戏恢复；每次失败运行后约一分钟内游戏进程会退出。

## 13. 返回键的替代方案与实测（2026-12-10）

PlayTools 没有按键通道，MAA 在 PlayCover 上同样如此：`src/MaaCore/Controller/PlayToolsController.cpp` 只实现 `click()`，`back_to_home()` 直接 `Log.info("HOME is not supported on iOS"); return;`。MAA 的解法是模板点击——`resource/tasks/tasks.json` 里 `InfrastRotationReturn` 用 `Return.png` 配 `roi [0,0,180,80]` 执行 `ClickSelf`，动作类型中没有 Key 类动作。

Mower 采用同一思路：

1. `Device.supports_keyevent`（默认 `True`）声明后端是否有按键通道，`PlayCoverDevice` 返回 `False`。
2. `BaseSolver.back()` 在有按键时照旧发 `KEYCODE_BACK`，否则调用 `tap_return_button()`。
3. `tap_return_button()` 依次尝试两个固定区域模板：
   - `return`：左上角返回箭头，`scope ((0,0),(270,120))`，模板 36×58 裁自 1920×1080 真实帧；
   - `return_close`：右上角关闭按钮，`scope ((1800,0),(1920,130))`，模板 62×61。
   两个资源都登记在 `recognize.find()` 的 `template_matching` 表里，走 `cv2.matchTemplate`（阈值 0.9）。这两个图标尺寸太小，`Matcher` 的特征匹配点不足，直接走通用路径会匹配失败——这是第一次实跑仍然报"未找到返回按钮"的原因。

实测（隔离实例 `MOWER_DATA_DIR=/tmp/mower-pc-test`，PlayCover 窗口 1920×1080）：

- 一次 5 分钟运行，场景序列 `105 启动 → 103 登录 → 1 首页 → 201 基建全局 → 205 放大查看 → 203 线索主界面 → 213 传递线索 → 202 待办事项 → 301 名片 → 302 好友 → 303 访问好友 → 209 控制中枢`，全程无人工点击。
- 基建任务真的执行了：`快速摆放线索`、`收取订单`、`收取制造站产物`、`记录本次补货时间`。
- `205 基建放大查看` 进出 4 次、`213 传递线索` 进出 8 次，均靠模板点击退出。
- 全程 `未找到返回按钮` 0 次、`ERROR` 0 次。

限制：模板是固定区域匹配，只覆盖已实测的两个出口。别的全屏面板若出口位置不同，仍会落到"未找到返回按钮"的告警分支。
