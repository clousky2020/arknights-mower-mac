# Mower 接入 PlayCover 双号长草改造技术指导书

> 交付对象：本地 coding agent（可直接读取并执行）
> 目标：在 Apple Silicon Mac 上，把两个《明日方舟》账号从「Android 模拟器 + Mower/MAA」迁移到「PlayCover 原生实例 + Mower/MAA」，去掉安卓模拟器以释放内存；保留本地已装的 MAA 与 Mower 两者共存。
> 结论先行：**可行，但必须 fork Mower，新增一个 PlayCover 设备后端；协议层不要自己凭记忆硬编码，复用/对照 MAA 与 MaaFramework 的现成实现。** 本文件是实施规格，不是科普。

---

## 0. 给 agent 的硬约束（违反即返工）

1. **先勘察，后动码**：动手前把三份源码拉到工作区并核对符号与协议，禁止凭本文档的片段臆造函数签名或帧格式。
   - `ArkMowers/arknights-mower`（主改造对象）
   - `MaaAssistantArknights/MaaAssistantArknights` 的 `src/MaaCore/Controller/PlayToolsController.{h,cpp}`（PlayTools 协议权威实现）
   - `MaaXYZ/MaaFramework` 的 `source/MaaMacOSControlUnit` / `PlayCoverControlUnit`（可选依赖）
2. **不删除、不破坏 ADB 路径**：新增后端与原有 ADB/scrcpy/MaaTouch/DroidCast/MuMu12 IPC 后端并存，由配置选择。必须能一键切回 ADB 跑回归测试。
3. **不引入 ADB 依赖到 PlayCover 分支**：PlayCover 是 iOS 应用原生运行，没有 ADB、没有 Android 包名/Activity。凡是 `adb devices`、`am start`、`package_name`、`scrcpy`、`minitouch` 的调用点都要在该分支绕开。
4. **端口绝不写死**：MaaTools 的 `localhost:端口` 每次启动/每台机器可能不同，必须实现发现 + 握手校验 + 缓存失效重探。
5. **不要重写识别层**：Mower 的 OpenCV 模板匹配 / OCR / Recognizer 保持不动，只在设备层输出与之兼容的图像与坐标基准；UI 差异通过资源覆盖层解决。
6. **改动以最小 diff 为原则**：新增文件优先，修改现有文件集中在配置模型、设备工厂、启动入口、MAA 连接预设四处。
7. **所有新增行为必须可观测**：截图失败、握手失败、端口漂移、串号都要写日志并落盘失败截图，长草场景没有人工盯屏。

---

## 1. 现状摸底（为什么不能直接配一下就用）

### 1.1 Mower 侧

| 项 | 现状 |
|---|---|
| 设备抽象 | `arknights_mower/utils/device/device.py` 的 `Device` / `Control`，统一提供截图、点击、滑动、应用生命周期 |
| 现有后端 | 自研 ADB TCP 客户端 `utils/device/adb_client/`、scrcpy、MaaTouch、DroidCast、MuMu12 IPC |
| 初始化 | `Device.__init__()` 会创建 ADB 会话、检查 server 存活、校验分辨率、按需拉起 DroidCast/scrcpy |
| 配置 | `conf.yml` + `plan.json`，通过 `@app/` 别名解析；`Conf` 为多继承组合（11 个配置节），其中 `SimulatorPart` 含 `adb`、`maa_adb_path`，`MaaConfig` 管 MAA 集成 |
| 入口 | `webview_ui.py`（GUI）、`manager.py`（多开管理器）、`arknights_mower/__main__.py`（无头）；WebUI 有 `/check-maa`、`/maa-conn-preset`、`/sss-copilot` 端点 |
| 调度 | `solver.py::BaseSchedulerSolver.transition()` 驱动状态机与任务队列 |
| 识别 | 自有 `recognize.py` / `matcher.py` / `models/*.pkl`，与设备层已解耦 |
| MAA 用途 | 肉鸽、保全等任务调用 MAA；日常/基建/公招/线索/邮件/森空岛由 Mower 自己跑 |

官方 macOS 配置示例本质是 ADB 方案：`/Applications/BlueStacks.app/Contents/MacOS/hd-adb` + `127.0.0.1:5555` + `截图方案: ADB+Gzip` + `启动游戏: 使用 adb 命令启动` + MAA `连接配置: BlueStacks`。**这套配置在 PlayCover 上全部无效。**

### 1.2 PlayCover / MAA 侧（桥已经修好）

- MAA 官方对 macOS + PlayCover 为**实验性支持**，要求 MAA ≥ v4.13.0-rc.1、hguandl 的 PlayCover fork（内含 MaaTools，官方主线版没有）、脱壳的 `com.hypergryph.arknights` IPA，并在应用「设置 → 绕过」勾选：启用 PlayChain、启用绕过越狱检测、插入内省库、MaaTools。启动后标题栏出现 `[localhost:端口]`，MAA 连接设置选 `MacPlayTools`、填该地址（来源 1）。
- MaaFramework 提供 `PlayCoverController(address: "host:port", uuid: bundle_id)` / `MaaPlayCoverControllerCreate(address, uuid)`：支持截图、点击、滑动、单点触控；**不支持 `start_app`、`input_text`、`click_key`、`key_down/key_up`、`scroll`**（来源 2、3）。
- 底层是 `PlayToolsController` 走 TCP 与游戏内注入的 MaaTools 服务通信，不经过 ADB；截图走 RGBA 原始数据，触控由 `touch_down` + `touch_up` 合成（来源 3、4）。

### 1.3 PlayTools / MaaTools 协议要点（**必须核对源码后再实现**）

握手：客户端发 `MAA\0`（4 字节），服务端回 `OKAY`。

命令集（不同版本实现有差异，**以你本地 MAA 版本的 `PlayToolsController.cpp` 为准**）：

| 命令 | 作用 | 典型响应 |
|---|---|---|
| `SCRN` | 截图 | 宽高 + RGBA 位图（需转 BGR 供 OpenCV） |
| `SIZE` | 屏幕尺寸 | 宽、高 |
| `TUCH` | 触控 | phase 0=Began / 1=Moved / 3=Ended + x,y；无返回或 `OKAY` |
| `VERN` | 协议版本 | 版本号（较新实现要求最低版本 2/3） |
| `TERM` | 终止应用 | `OKAY` |

⚠️ 帧格式在历史版本间不一致：早期 PR #4161 描述「2 字节长度 + 请求内容」「SCRN 返回 4 字节长度头 + RGBA」「SIZE 返回各 2 字节宽高」「TUCH 后接 1 字节类型 + 各 2 字节 x/y」；较新的 MaaFramework / PlayCoverControlUnit 实现描述「4 字节命令 + 4 字节 little-endian 宽高 + RGBA」「phase(1B) + float x(4B) + float y(4B)」（来源 3、4、5）。 **两者都对过，但都不是给你抄的。** 第 0 步勘察时把本地实际版本的实现逐字节读清楚，再写客户端。

### 1.4 实现路径（2026-12 社区调研后调整：推荐路径 B）

> 调研结论见 §1.5：**底层控制器与 iOS 资源适配，MaaFramework 生态已经做完并长期维护；Mower 侧无人实现。** 因此优先复用现成控制器，而不是再写一份协议客户端。

- **路径 B（首选）**：引入 MaaFramework 的 Python binding（`from maa.controller import PlayCoverController`），用它的 `screencap` / `click` / `swipe` 作为设备后端数据源。MaaFramework v5.9.2 起随包附带 `libMaaPlayCoverControlUnit.dylib`，PlayCover 控制器是一等公民；协议版本升级、握手、RGBA→BGR、三次样条轨迹、坐标缩放均由上游维护。前置确认：binding 在 macOS/arm64 + Python 3.12 下可用，且能拿到与现有 `Device.screencap()` 一致的数据结构。
- **路径 A（备选）**：Python 直写最小 `PlayToolsClient`（约 200 行，标准库 `socket` + `struct`），挂到 Mower 设备层。仅在路径 B 的 binding 不可用、或需要绕开其限制时采用。优点：零新依赖、与 Mower 现有架构一致。缺点：要自己跟着 MaaTools 版本维护协议。
- **兜底路径 C**：若 MaaTools RGBA 截图在特定 macOS 版本异常（见 §7），用 MaaFramework 的 macOS 原生 `ScreenCaptureKit` / `MacSCK` 截图作为备用截图源，触控仍走 PlayTools。
- **可抄的作业**：MaaFramework 生态中已有项目把 PlayCover 适配做成了「控制器选择 + `resource/playcover` iOS 资源覆盖层 + 游戏内设置适配」三件套（如棕色尘埃 2 的 MaaBD2/MFABD2 适配指南，含 34 分钟无人值守实测数据）；§5.6 的资源覆盖层设计直接照这个模式做，不要另起炉灶。

### 1.5 开源社区现状核查（2026-12-09）

| 层次 | 是否有人做 | 证据 |
|---|---|---|
| PlayCover 注入与协议 | ✅ 已做且成熟 | hguandl 的 PlayCover/PlayTools fork 增加 MaaTools（"类似 adb 的本地 server"）；MAA PR #4161（2023）实现 MacController/MacPlayTools |
| MAA 本体支持 PlayCover | ✅ 官方实验性支持 | MAA ≥ v4.13.0-rc.1，macOS 文档给出完整步骤与已知限制 |
| 通用控制器 | ✅ 一等公民 API | MaaFramework v5.9.2+ `libMaaPlayCoverControlUnit.dylib` / `PlayCoverController(address, uuid)` |
| 生态项目的 PlayCover 适配 | ✅ 多个游戏已落地 | MaaYYs（阴阳师）、MaaBD2（棕色尘埃 2，含 iOS 资源覆盖层）、MaaEnd（终末地）等 |
| **Mower 接 PlayCover** | ❌ **无** | 仓库 `is:issue PlayCover` 仅 #806 一条（2025-11-22 提出，至今 Open）；维护者回复「不清楚呢，我没用过，你方便写一下使用攻略吗？」，提问者贴完 MAA 文档后无后续；`is:pr PlayCover` 为 **0 条** |
| Mower 设备层近期方向 | ❌ 仍在安卓体系 | #2129（2026-11-26）讨论的是 MuMu IPC、ADB 截图择优与 MAA 原生截图连接，未涉及 PlayCover |
| Mower-NG（前开发者独立项目） | ❓ 检索不到支持证据 | 官方 README 声明其已与 Mower 无关联 |
| MaaTools → 假 ADB server 桥 | ❓ 未检索到 | 若存在此类桥，Mower 可免改造接入；调研中未发现公开项目，agent 可在动手前再确认一次 |

**为什么空着**：Mower 不是 MAA 的前端，而是另一套自研识别 + 调度系统，设备层深度绑定 ADB/scrcpy/MaaTouch/DroidCast，MAA 生态的 PlayCover 控制器与 iOS 资源无法直接继承；叠加 Mac 端维护人手少、需求面窄、还要脱壳 IPA + 注入库，社区没有投入产出比合适的贡献者。

**对用户方案的直接影响（需求已锁定，勿再提替代方案）**：用户明确表示「两个号都要低负载的 PlayCover 客户端」「MAA 和 Mower 功能差距太大」，**已拒绝**以下两条退路，agent 不得把它们当作可交付结果：
- ❌ 两个号都交给 MAA macOS GUI + PlayCover（零改造，但丢失 Mower 的动态跑单、心情监控、基建报表、森空岛等精细调度）
- ❌ 只让一个号吃 Mower、另一个号长期交给 MAA GUI

唯一可交付形态见 §2：**两个号都跑 PlayCover，两个号都吃全套 Mower 调度**；MAA 仅作 Mower 内部调用的内核。P1 阶段 MAA GUI 顶班属于**临时过渡**，有明确退役时点（P3 完成），不是最终方案。

---

## 2. 目标拓扑（两个号都是 PlayCover + 都吃全套 Mower）

> **需求锁定（用户 2026-12-09 澄清）**：两个号都必须脱离 Android 模拟器，全部跑在 PlayCover 原生客户端上；且必须保留 Mower 的精细调度（动态跑单、心情监控、基建报表、森空岛等），MAA 与 Mower 功能差距过大，**不接受「两个号都交给 MAA GUI」的零改造方案**。MAA 仅作为 Mower 内部调用的内核（肉鸽/保全），不再是独立管一个号的前端。

**关键判断：设备层改造一次，跑两个 Mower 进程的边际成本几乎为零。** Mower 本来就有 `manager.py` 多开管理器与「每个实例独立数据保存路径」的设计，双实例只是两份 `conf.yml` / `plan.json` / 日志目录 + 两个 Flask 端口，不需要写第二套后端。因此目标不是「一个号 Mower、一个号 MAA」，而是**两个号都跑 Mower 实例**。

推荐最终形态：

```
┌─ Apple Silicon Mac ───────────────────────────────────────────────────────┐
│  同一份 Mower fork 代码（feat/playcover-backend），两个独立进程             │
│                                                                          │
│  实例A（主号）  PlayCover App: 明日方舟-A   bundle: ...arknights          │
│    └─ MaaTools  localhost:PORT_A  ←→  Mower-A 进程（Flask :53703）       │
│         ├─ 自有识别层：基建/跑单/心情/公招/邮件/线索/信用/森空岛         │
│         └─ MaaCore（本机 MAA 动态库，独立 Asst 实例）：肉鸽/保全          │
│                                                                          │
│  实例B（副号）  PlayCover App: 明日方舟-B   bundle: ...arknights.b        │
│    └─ MaaTools  localhost:PORT_B  ←→  Mower-B 进程（Flask :53704）       │
│         ├─ 自有识别层：同上，任务配置独立                               │
│         └─ MaaCore（同一动态库，另一个独立 Asst 实例 + 独立回调/资源）    │
│                                                                          │
│  硬约束：A/B 靠 bundle_id + pid + window_id 三重绑定，端口漂移不串号；    │
│          两窗口同屏常驻可见、任务错峰、不切桌面；无任何 AVD/模拟器        │
└──────────────────────────────────────────────────────────────────────────┘
```

**分阶段落地（P1 的临时形态里 MAA GUI 只做顶班，不是最终方案）：**

| 阶段 | 内容 | 模拟器数量 | 风险 |
|---|---|---|---|
| P0 | fork 版 PlayCover + 脱壳 IPA + MaaTools + MAA GUI 单实例连通 | 2（暂不动） | 低 |
| P1 | 两个 PlayCover 实例都装好并登录两个号；两个号先由 MAA GUI 顶着，**两个 AVD 全部下线** | **0** | 低 |
| P2 | fork Mower，实现 PlayCover 后端；先单实例（号B）跑通全套 Mower 任务 | 0 | 中 |
| P3 | 起第二个 Mower 进程（号A 也切过来），双实例隔离、端口绑定、MAA 集成切 iOS 资源、24h 长跑加固 | 0 | 中高 |

> P1 是「投入产出比最高」的一步：**不改一行 Mower 代码，两个 AVD 就能全下线**，内存问题当场解决；代价是这一时期两个号只有 MAA 的能力，属于临时过渡。P2 完成后把号B 的 MAA GUI 摘掉，P3 完成后把号A 也摘掉，两个号都回到 Mower 的精细调度下。agent 必须按 P0→P1→P2→P3 顺序验收，不要跳级。

**为什么不走「MaaTools → 假 ADB server」桥**：理论上写个代理把 ADB 协议翻译成 PlayTools TCP，Mower 就能零改造接入；但 Mower 用的是自研 ADB TCP 客户端 + scrcpy/MaaTouch/DroidCast 混合链路，桥要模拟 `screencap`、`input`、`am start`、`adb devices` 乃至 scrcpy 控制协议，实现量远超直接加一个设备后端，且同样逃不掉 iOS 资源适配。调研未发现公开的此类桥接项目。**不要走这条。**

---

## 3. P0：环境与链路验证（人工 + agent 各一半）

1. 安装 **hguandl/PlayCover** fork 的 Release 版本（官方主线 PlayCover 无 MaaTools，连不上）（来源 1、6）。
2. 安装**脱壳**的《明日方舟》iOS IPA（`com.hypergryph.arknights`；B 服使用对应 bundle id）。⚠️ **每次游戏客户端更新后必须重新准备脱壳包并重装**（来源 1）。
3. 右键应用 → 设置 → 绕过：勾选 **启用 PlayChain / 启用绕过越狱检测 / 插入内省库 / MaaTools**，保存。
4. 启动游戏，确认窗口标题栏末尾出现 `[localhost:xxxxx]`；把内容抄给 MAA GUI。
5. MAA GUI → 设置 → 连接设置：触控模式 `MacPlayTools`，连接地址填标题栏方括号内容（**不要写死示例端口**）。做一次「截图测试」并跑一轮一键长草（来源 1、7）。
6. 分辨率统一设为 **1080P / 1920×1080**（图像识别出错时的官方建议）（来源 1）。
7. 确认本地 MAA.app 的 MaaCore 路径（官方 macOS 示例：`/Applications/MAA.app/Contents/Resources`），记录版本号，后面 Mower 的 MAA 集成要用同一套动态库与资源（来源 8）。

**P0 验收**：MAA 能连续截图 100 次无失败；点击/滑动各 20 次命中；能完整跑完一轮日常任务。失败先按 §7 排查截图模式，不要急着改代码。

---

## 4. P1：双实例 PlayCover（两个号互不串号）

1. **生成两个独立签名实例**：PlayCover 中「复制应用」或对同一 IPA 重复导入并修改应用名称，让 PlayCover 分配**不同 Bundle ID**；每个实例独立容器、独立存档，分别登录两个账号（来源 9、10）。
   - 禁止直接复制已安装 App 的快捷方式（软链接会共用同一进程）。
   - hguandl fork 仍存在「存档与 App Store 版分离」相关的开放 issue，**必须实测两个实例登录态互不串号**：A 登录后启动 B，确认 B 不是 A 的账号；反之亦然（来源 11）。
2. 两个实例各设一次绕过四选项，各自启动，记录各自标题栏端口 `PORT_A` / `PORT_B`。示例端口（1717/1718 等）**仅供参考**；若 fork 支持自定义固定端口，此时就给 A/B 各配一个不同端口并记牢。
3. 窗口设置：取消「启动时全屏」「始终置顶」，关闭台前调度，固定单一桌面，两个窗口并排且**全程可见**；禁用屏保与自动睡眠（长跑时挂 `caffeinate -d -i -s`）。
4. **两个 AVD/安卓模拟器全部卸载或停用**，两个号都只跑 PlayCover。这一步做完内存问题即解决，务必立刻记录内存基线。
5. **过渡期顶班**：按 MAA 多开惯例复制 MAA 应用/配置目录为两份，各自填自己的 `localhost:PORT_x`，共享同一份 MaaCore 但配置隔离，让两个号先由 MAA GUI 的一键长草维持日常（来源 12）。 ⚠️ 这只是 P2/P3 完成前的临时形态，**不是最终方案**——Mower 后端就绪后逐步把两个号接回来，MAA GUI 退役，MAA 降级为 Mower 内部调用的内核。

**P1 验收**：两个窗口同时前台可见，MAA 分别连 A、B 都能截图成功；两个账号登录态独立；**确认系统中已无任何 AVD/模拟器进程**；记录 `ps`/活动监视器中两个游戏进程 + PlayCover 的内存占用，与改造前「两个 AVD」对比，形成基线数据。

---

## 5. P2：Mower fork 改造（核心工作量）

### 5.1 配置模型改造

在 `Conf` 中新增一节（字段命名遵循现有 Pydantic 风格，中文键名沿用 `conf.yml` 现状则由 agent 判断），示例：

```yaml
# conf.yml 新增段（示意，字段名以现有模型风格为准）
# 本文件放在实例自己的工作目录：instances/account_a/conf.yml、instances/account_b/conf.yml
device_backend: playcover          # adb（默认，保持兼容） | playcover
playcover:
  instance_name: account_b         # 用于日志、registry、plan.json 隔离，全局唯一
  bundle_id: com.hypergryph.arknights.b   # 必须与 PlayCover 里该实例的 Bundle ID 一致
  app_name: 明日方舟-B             # 窗口标题匹配用
  address: auto                    # auto = 固定端口优先 + 标题栏发现 + 握手探测
  preferred_port: 1718             # 仅当 fork 支持自定义端口时生效；见下方说明
  resolution: [1920, 1080]         # 与 PlayCover 窗口设置一致
  coordinate_base: [1280, 720]     # 现有模板/坐标基准，按实测校准
  screencap: rgba                  # rgba | macsck（异常时回退）
  handshake_timeout_ms: 1500
  screencap_retry: 3
webui:
  flask_port: 53704                # ★ 每个 Mower 进程必须不同，否则第二个起不来
maa:
  touch_mode: MacPlayTools         # 替代原 ADB 预设（BlueStacks 等）
  config: CompatMac
  platform_diff_resource: iOS      # MAA CLI 配置中已有该字段
  resource_dir: /Applications/MAA.app/Contents/Resources
  adb_path: null                   # 显式置空，防止误用
```

**双实例四份隔离，一个都不能少：**

| 隔离项 | 实例A | 实例B | 不隔离的后果 |
|---|---|---|---|
| 工作目录 / `conf.yml`、`plan.json` | `instances/account_a/` | `instances/account_b/` | 排班表、心情记录、任务队列互相覆盖，两个号数据串行 |
| Flask / WebView 端口 | `53703` | `53704` | 第二个进程端口占用直接起不来（Mower 默认 `127.0.0.1:53703`，Docker 版用 58000） |
| MaaTools `bundle_id` + 端口 + `window_id` | `...arknights` / `PORT_A` | `...arknights.b` / `PORT_B` | **串号**，A 的指令打到 B 上（本次改造最严重事故） |
| MaaCore Asst 实例 / 回调 / 资源 | 独立 | 独立 | 共享连接状态导致肉鸽任务互锁 |

实现 `--conf-dir` / `--instance` 启动参数，把 `@app/` 别名解析到实例目录：`conf.yml`、`plan.json`、日志、失败截图归档、registry 全部落在该目录。`manager.py` 多开管理器已有「每个实例独立数据保存路径」的概念，复用它而不是另起炉灶；macOS 下没有「多开管理器.exe」，直接起两个 `webview_ui.py` 进程即可（来源 8）。

**端口策略（双实例专用）**：部分 fork（如 MaaEnd 适配文档所述）允许在绕过设置里为 MaaTools **自定义固定端口**——若你用的 hguandl fork 支持，务必给 A/B 各配一个不同固定端口并写入 `preferred_port`，这能从根上消除漂移与撞端口；若不支持，就完全依赖 §5.4 的发现 + 握手 + 三重绑定，且**绝不能把示例端口 1717 写死**。两种情况下都必须实测「两个实例同时运行、两个端口都能握手成功」。

### 5.2 新增设备后端

新增文件：

```
arknights_mower/utils/device/playcover/
    __init__.py
    client.py        # PlayToolsClient：TCP 连接、握手、SCRN/SIZE/TUCH/VERN/TERM
    discover.py      # 端口/窗口发现与注册表
    device.py        # PlayCoverDevice：实现与 Device 相同的对外接口
    launcher.py      # 启动/关闭 App（不依赖 ADB）
```

`PlayCoverDevice` 必须补齐与现有 `Device` 对等的契约，供上层无感调用：

| 接口 | 要求 |
|---|---|
| `connect()` | 握手 `MAA\0`→`OKAY`；`VERN` 校验最低协议版本；失败按 `screencap_retry` 退避重连 |
| `screencap()` | 返回与现有 ADB 截图**同格式**（BGR / `np.ndarray`）；RGBA→BGR 转换；记录耗时 |
| `size()` / `display_frames()` | 返回实际宽高，供坐标缩放使用 |
| `tap(point)` | `touch_down(0, x, y)` + ~50ms + `touch_up(0)`；**仅单点触控**（contact 必须为 0） |
| `swipe()` / `swipe_ext()` | 三次样条/线性插值发送 `phase=1` 轨迹，默认 500ms、间隔 10ms；`swipe_ext` 的「额外滑动」语义要保留 |
| `check_alive()` | 连续 N 次截图全黑/全灰/尺寸异常 → 判定链路失效，触发重探端口 |
| `start_app()` | **不能用协议**。见 5.3 |
| `stop_app()` | 协议有 `TERM`，但能力以本地版本实现为准；不支持时用 AppleScript / `osascript` 退出 |

**坐标缩放是关键**：Mower 现有模板与点击坐标是按安卓客户端与既有基准标定的，PlayCover 实际输出可能是 1920×1080 或其它尺寸。在 `PlayCoverDevice` 内做一层 `coordinate_base → 实际截图尺寸` 的双向映射，点击前换算、截图后统一缩放到 `coordinate_base` 再交给识别层；**缩放参数必须可配置**，方便后续逐任务校准。不要直接改 `matcher.py`。

### 5.3 启动游戏与登录（最容易踩的坑）

- PlayCover 控制器**不支持 `start_app`、不支持 `input_text`/按键**（来源 2、3）。 Mower 现有的「自动登录（账户密码手动输入）」「使用 adb 命令启动」在 PlayCover 分支必须整体禁用。
- 启动方式（按可用性顺序，agent 需实测确认）：
  1. 若所用 fork 带内置 CLI：`PlayCover.app/Contents/MacOS/PlayCover launch <bundle_id>`（注意 CLI 是较新分支功能，hguandl fork 未必包含，先 `--help` 确认）（来源 13）。
  2. `open -a "<实例 App 路径>"` 或 AppleScript `tell application ... to activate`。
  3. 兜底：**要求人工先启动到主界面**，Mower 只做「检测已连接」不做「拉起」。长草场景建议直接采用兜底，最稳。
- 登录态：首次人工登录一次，之后**保持常驻登录**；禁止在 PlayCover 分支实现自动输密码、禁止任务结束后杀游戏进程重登。客户端更新后重做脱壳包时，也要重新验证登录态。
- `start_app` 缺失会影响「自动打开游戏 / 断点续跑」类逻辑：在 `BaseSchedulerSolver.transition()` 里把该状态改为「等待 MaaTools 握手就绪」而不是「adb 拉起」，超时后告警而不是崩溃。

### 5.4 端口发现（必做，不能写死）

```python
# discover.py 逻辑（示意）
def discover(bundle_id: str) -> dict:
    # 1) 通过 CGWindowListCopyWindowInfo / osascript 枚举窗口标题，
    #    匹配 "[localhost:port]"，并按窗口归属关联 bundle_id / pid / window_id
    # 2) 候选优先级：标题栏解析值 > instance_registry.json 缓存值 > 本机 LISTEN 端口扫描
    # 3) 对每个候选做握手：send b"MAA\x00"，expect b"OKAY"（带 1.5s 超时）
    # 4) 成功后写 registry：{bundle_id: {port, pid, window_id, ts, protocol_version}}
    # 5) 任何一次 connect/screencap 失败 → 标记缓存失效 → 重新发现
```

注意：读窗口标题/截图在 macOS 上可能需要「屏幕录制」「辅助功能」权限，首次运行要引导授权并在日志里给出明确提示；**不要静默失败**。两个实例靠 `window_id`/`pid`/`bundle_id` 三重绑定，防止端口漂移后 A 的控制指令打到 B（串号是本次改造最严重的事故）。

### 5.5 MAA 集成改造

- `MaaConfig` / `/check-maa` / `/maa-conn-preset`：新增 `PlayCover` 预设，取代原来的 ADB 类预设。对齐 MAA CLI 的配置语义：`touch_mode = MacPlayTools`（MaaCore 内部触控模式名以本地版本为准）、`address = 发现的端口`、`config = CompatMac`、`platform_diff_resource = "iOS"`、`adb_path` 忽略（来源 14）。
- Mower 调用 MaaCore 时，用本机 MAA.app 内的动态库与资源目录；确认版本 ≥ v4.13.0-rc.1，建议直接用当前稳定版（来源 1、8）。
- 若号A 由独立 MAA GUI 管、号B 由 Mower 管，两者可以共用同一份 MaaCore 动态库，但**必须创建各自独立的 Asst 实例、独立的回调与资源目录**，不要共享连接状态。
- 任务链（肉鸽/保全/抄作业）在 iOS 客户端上的资源差异，走 `platform_diff_resource = iOS`，不要用安卓资源硬跑。

### 5.6 iOS 客户端资源适配（隐形大头）

Mower 的模板图、OCR、干员头像模型、点击坐标全部按安卓客户端调过；iOS 版 UI 存在差异。做法：

1. 新建资源覆盖层目录（如 `arknights_mower/resources/playcover/` 或按现有资源结构扩展），**只放差异项**，base 资源保持不动，避免污染 ADB 分支。
2. 按优先级逐任务校准，建议顺序：主界面识别 → 登录态检测 → 基建/跑单 → 公招 → 邮件/线索 → 信用/访友 → 刷体力 → 森空岛 → MAA 任务。每跑通一项打一个勾，不要一次性全量替换模板。
3. 建立「模板命中率日志 + 失败截图自动归档」（按任务名/时间戳存到实例独立目录），这是无人值守下定位问题的唯一手段。
4. 已知需人工确认的差异：iOS 客户端的按钮位置、字号、结算页面标题、横竖屏判定；以及部分游戏内设置项（同类的 PlayCover 适配项目中出现过「必须把移动方式改为触摸移动，否则长按类动作全部失效」的案例，说明**游戏内设置也会改变自动化语义**）（来源 6）。

---

## 6. P3：双号长跑与稳定性加固

1. **错峰调度**：两个号不要同时进行截图密集任务。给调度器加实例级互斥/时间片（例如 A 的任务窗口与 B 错开 30–60s），并在 `playcover` 配置里暴露开关。Mac 窗口焦点切换、台前调度、跨桌面移动都会让截图异常，错峰能显著降低碰撞（来源 1）。
2. **截图异常自愈**：全灰/全黑/尺寸突变/连续 N 次超时 → 依次尝试：重连 → 重新发现端口 → 切换备用截图源（`macsck` / 系统屏幕捕捉）→ 仍失败则暂停该实例并告警，绝不带着坏截图继续跑任务（来源 15）。
3. **客户端更新钩子**：检测到游戏版本变化 → 提示「需重新准备脱壳 IPA 并重做绕过四选项」，并暂停自动任务，避免用旧包跑到一半失效（来源 1）。
4. **内存收益验收**：用 `ps -o rss= -p <pid>` 或活动监视器记录「改造前两个安卓模拟器」与「改造后两个 PlayCover 实例 + Mower + MAA」的常驻内存，写入验收报告。两个 PlayCover 实例仍是两个完整游戏进程，**收益不是线性减半**，以实测为准。
5. **24h 无人值守验收**：见 §9。

---

## 7. 已知限制与风险（必须在 README 与日志里写清楚）

| 风险 | 说明 / 缓解 |
|---|---|
| 实验性支持 | MAA 官方标注 PlayCover 为试验性支持，Mac 端维护人手少、迭代慢；别指望上游修，自己 fork 维护（来源 1）。 |
| 截图依赖窗口状态 | 最小化、台前调度切走、把窗口移到别的桌面/屏幕后截图出问题（MAA Issue #4371）。**这台 Mac 建议专机专用**，不切桌面、不开台前调度、两窗常驻可见（来源 1）。 |
| macOS 27 + BGR 截图 | 已有「优化加速模式」下任务连续失败、切「系统屏幕捕捉」后恢复的案例（MAA Issue #19288）。P0 阶段就把截图模式定为可切换，默认优先稳定而非最快（来源 15）。 |
| 无 `start_app` / 无文本输入 / 无按键 | 首次登录人工完成并保持常驻；ESC 类操作不可用，任务链里依赖按键的分支要评估（来源 2、3）。 |
| 仅单点触控 | MaaTools 协议 contact 只能为 0；多点手势类任务需降级或跳过（来源 2、3）。 |
| 客户端更新 | 每次更新都要重新准备脱壳 IPA 并重做绕过设置（来源 1）。 |
| PlayCover fork 自身缺陷 | 后台截图、Retina 截图、游戏进程退出等仍有开放 issue（hguandl/PlayCover #30/#31/#35 等），长跑要有进程存活监控（来源 11）。 |
| 多实例存档隔离 | 存在已知相关 issue，务必实测两个号不串号（来源 11）。 |
| 账号与合规 | 脱壳 IPA + 注入库 + 绕过越狱检测属注入式方案，账号风险自担；Mower 仅支持国服（官服/B 服），注意两个实例对应的 bundle id 与区服一致（来源 16）。 |
| Intel Mac | 官方建议直接装 Windows 用 Windows 版 MAA；本方案仅适用 Apple Silicon（来源 1）。 |

---

## 8. 交付物清单（agent 完成后应产出）

- [ ] fork 分支：`feat/playcover-backend`，ADB 回归测试通过
- [ ] 新增 `arknights_mower/utils/device/playcover/`（client / discover / device / launcher）
- [ ] `conf.yml` 配置模型新增段 + 示例配置（`conf.playcover.example.yml`）
- [ ] `--conf-dir` / `--instance` 多实例隔离参数 + Flask 端口可配 + `manager.py` 适配
- [ ] `instances/account_a/`、`instances/account_b/` 两份实例目录模板（conf/plan/log/registry 全隔离）
- [ ] `PlayCover` MAA 连接预设（`/maa-conn-preset`、`MaaConfig`）+ 每实例独立 Asst 实例
- [ ] iOS 资源覆盖层目录 + 已校准任务清单
- [ ] 端口发现与握手脚本（可独立运行：`python -m ...discover --bundle-id ...`，支持同时校验两个实例）
- [ ] 失败截图归档 + 命中率日志（按实例分目录）
- [ ] 更新 README：PlayCover 环境要求、双实例启动命令、限制清单、回退到 ADB 的方法
- [ ] 验收报告：两个 AVD 下线证明、内存对比数据、24h 长跑日志摘要、串号检查结果

---

## 9. 验收标准（逐条打勾，未过不算完成）

**P0 环境**
1. 两个 PlayCover 实例标题栏均出现 `[localhost:端口]`，MAA GUI 分别连接成功。
2. 连续 100 次截图无失败；20 次点击 / 20 次滑动命中；完整跑完一轮一键长草。

**P1 隔离（两个 AVD 全部下线）**
3. 两个实例登录态互不串号（双向验证）。
4. 两窗同屏常驻可见，切到其它 App 再回来仍能正常截图。
5. **系统中确认无任何 AVD/安卓模拟器进程**；两个号都由 PlayCover 承载，内存基线数据已记录。
6. 两个 MaaTools 端口同时可握手（若支持自定义端口，A/B 固定为不同值）；记录各自的 `bundle_id` / `pid` / `window_id`。

**P2 后端（单实例先跑通）**
7. `device_backend: adb` 与 `device_backend: playcover` 双模式均可启动，ADB 模式原有任务全量回归通过。
8. `PlayCoverDevice` 单实例跑通 Mower 全套任务：主界面识别 → 基建/跑单/心情换班 → 公招 → 邮件 → 线索 → 信用 → 刷体力 → 森空岛，任务链无超时卡死。
9. 端口变更（重启游戏后端口漂移）能自动重新发现，不串号、不需改配置。
10. Mower 内 MAA 任务（肉鸽/保全）在 `iOS` 资源下跑通一轮。

**P3 双实例长跑（本项目真正的交付点）**
11. **两个 Mower 进程同时运行**（不同 `--conf-dir`、不同 Flask 端口），各自连各自的 PlayCover 实例，两个号都吃全套 Mower 调度，MAA GUI 已退役。
12. 两份实例的 `plan.json` / 心情记录 / 日志 / 失败截图 / Asst 实例互不覆盖；人为把 A 的排班改乱，B 不受影响。
13. 两个 PlayCover 窗口同屏常驻可见、任务错峰，连续运行 **24 小时**人工干预次数为 0；截图失败率 < 0.5%，失败均被自愈或安全暂停。
14. 模拟一次游戏进程退出 / 一次端口漂移，调度器能恢复且**不误控另一实例**（串号零容忍）。
15. 最终内存占用显著低于「两个 AVD」基线，且两个号的任务完成率与改造前持平。

---

## 10. 参考来源

1. MAA 官方文档《Mac 模拟器》— PlayCover 要求、绕过四选项、MacPlayTools、窗口截图限制、客户端更新需重装：https://maa.plus/docs/zh-cn/manual/device/macos.html
2. MaaFramework `MaaPlayCoverControllerCreate(address, uuid)` 能力边界：https://maaxyz.github.io/MaaFramework.Binding.CSharp/api/MaaFramework.Binding.Interop.Native.MaaController.MaaPlayCoverControllerCreate.html
3. MaaFramework «2.4 Control Methods» / PlayCoverControlUnit 实现说明（握手、SCRN/SIZE/TUCH/VERN/TERM、三次样条、单点触控、不支持的操作）
4. MAA PR #4161 «初步实现 MacController»（MaaTools 初版协议）：https://github.com/MaaAssistantArknights/MaaAssistantArknights/pull/4161
5. MAA/MaaFramework `PlayToolsController.cpp`、`source/MaaMacOSControlUnit`（本地勘察必读）
6. PlayCover(iOS) 适配实践（fork 版 PlayCover + MaaTools、分辨率、iOS 资源覆盖层、游戏内设置差异）
7. MaaYYs / MaaYYs 类项目 macOS PlayCover 手册：「不要把示例端口写死」
8. Mower 官方文档《下载及更新》— macOS 运行方式、MAA 目录、多开管理器：https://docs.mower.dev/manual/install
9. PlayCover 多开实践：重复导入并改名以生成不同 Bundle ID、独立容器、关闭自动全屏
10. PlayCover CLI 文档（launch / install / sign / list）：https://www.playcover.com.cn/other-features/cli
11. hguandl/PlayCover Issues（存档分离、后台截图、进程退出等已知问题）
12. MAA 多开惯例：复制程序目录、共享内核组件、各实例独立配置与连接地址
13. PlayCover CLI dispatch 说明（首个参数决定 CLI/GUI 模式，CLI 为较新分支能力）
14. MAA CLI 配置文档（`connection` / `resource.platform_diff_resource = "iOS"` / `instance_options.touch_mode`）：https://docs.maa.plus/zh-cn/manual/cli/config.html
15. MAA Issue #19288（macOS 27 + 优化加速截图模式失败，切系统屏幕捕捉恢复）
16. Mower README（不支持国服以外区服、ADB 为运行前提、低于 1080p 可能有问题）

---

**最后一句给 agent**：先把 P0+P1 跑通、把内存基线测出来，再动 Mower 源码。如果 P2 的 iOS 资源适配成本超出预期，保留 P1 形态（MAA 管一个号 + Mower/模拟器管另一个号）也是可交付结果，不要为了「全量迁移」把改造做成不可维护的巨石。
