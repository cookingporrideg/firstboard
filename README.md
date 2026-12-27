# 一板成真 FirstBoard (`firstboard`)

> 建立：2026-12-23　|　类别：B（其他 AI 工具 / 嘉立创EDA AI Agent 赛道参赛作品，支持接入本地与云端多模型）  
> 参赛话题：**#嘉立创EDA AI生态热身赛**　|　立项与目标验收表：[docs/CONTEST_PROPOSAL.md](docs/CONTEST_PROPOSAL.md)

## 是什么

**「一板成真 FirstBoard」** 是面向零基础硬件小白的 **「短视频种草 → 人生第一块 PCB」硬件复刻启蒙 Agent**（对应嘉立创EDA「AI驱动硬件开发工具生态热身赛」AI Agent 赛道）。

当小白在抖音、B站或微信公众号刷到一个酷炫硬件作品却不知道项目名字、看不懂电路板结构、不敢下手打板时，FirstBoard 用四步闭环帮他迈出第一步：

1. **阶段一：多模态种草识项目 (`src/ingest.py`)**
   输入 B 站视频链接、微信公众号文章、抖音分享口令、本地视频（`ffmpeg` 抽关键帧）或纯小白模糊外观描述，提取文案、置顶评论与视觉特征，反推标准开源项目名与感官外观标签。
2. **阶段二：立创开源广场检索与防漏买排雷 (`src/oshwhub.py`)**
   在立创开源广场（`oshwhub.com`）检索匹配开源方案，自动提取**板外配件防漏买提示**（分光棱镜、裸屏、3.7V 锂电池、3D 打印外壳 `.stl` 等不在贴片 BOM 表中的配件）与**固件附件**；若搜不到 100% 同款，自动按**视觉外观与互动玩法相似**（而非电路原理）推荐 Top 3 高完整度近似开源项目。
3. **阶段三：实质接入嘉立创EDA工程 —— 体检 + AI 丝印三分类保护 + 零风险专属签名 (`src/eda_engine.py`, `src/eda_bridge.py`)**
   原生解析嘉立创EDA专业版 `.eprj3` / `.epro2` / `.epcb2` 与立创开源广场底层 PCB 图元 JSON：
   - 自动核验**嘉立创免费打样券条件**（板框 `≤ 100mm × 100mm` 且 `1~2 层`）；
   - 扫描全部元件封装（`0201 / 0402 / QFN / BGA / 0.5mm FPC / 16P Type-C`），给出手焊友好度或嘉立创 SMT 贴片建议；
   - **AI 丝印三分类保护**：强制锁定 `R1/U1/GND/+/-` 等功能防呆丝印、礼貌保留原作者开源署名、允许自由开关纯装饰丝印，并在空白区进行几何避障落位（本地预检仅供参考，不阻断导出），支持无损回写工程或通过 `easyeda-bridge`（端口 `49620-49629`）在线执行 `pcb_PrimitiveString.create` + `pcb_Drc.check`。
4. **阶段四：7 层 3D 爆炸剖视科普 + 嘉立创一站式交付工作台 (`src/visualizer_3d.py`)**
   生成零外部依赖的独立交互式 HTML5 工作台：
   - **7 层真实几何 3D 爆炸分层剖视图**：拖动滑块从上到下剖开 `顶层丝印层 → 顶层阻焊层 → 顶层铜箔层 → FR-4 绝缘芯板 → 底层铜箔层 → 底层阻焊层 → 底层丝印层`，高亮展示个人签名位并直观解释为何改丝印绝不会短路电路；
   - **一键 BOM 配单与焊接直达**：导出 UTF-8-SIG 标准立创商城 BOM CSV，联动 **立创商城 BOM智能云表 (`https://bom.szlcsc.com`)** / EDA 原生 `placeComponentsOrder(true)` & `placePcbOrder(true)`，并指引直达嘉立创EDA专业版 **`工具 -> 焊接辅助工具`**。

---

## Rust 主实现（v1.4，推荐）

项目已建立原生 Rust workspace：`firstboard-core` 负责多源识别/OSHWHub/QQ，`firstboard-eda` 负责工程解析/几何/导出，`firstboard-cli` 负责 Clap CLI、Axum 多轮 Agent 和 Web API。**Rust 不调用 Python**；现有 `web/` 仅负责浏览器展示，嘉立创EDA 内执行片段仍保留必要 JavaScript。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File D:\AI\firstboard\scripts\cargo-rust.ps1 test --workspace
powershell -NoProfile -ExecutionPolicy Bypass -File D:\AI\firstboard\scripts\cargo-rust.ps1 run -p firstboard-cli -- doctor
powershell -NoProfile -ExecutionPolicy Bypass -File D:\AI\firstboard\scripts\cargo-rust.ps1 run -p firstboard-cli -- web --open
powershell -NoProfile -ExecutionPolicy Bypass -File D:\AI\firstboard\scripts\cargo-rust.ps1 build --release -p firstboard-cli
```

真实联网测试使用 `test -p firstboard-core --test online -- --ignored --nocapture`。架构见 [docs/RUST_ARCHITECTURE.md](docs/RUST_ARCHITECTURE.md)。

---

## Agent 控制 API（v1.4）

Rust Web 服务现同时提供稳定的外部控制面 `/api/v1/agents` 与原网页会话 API。外部程序可直接创建 Agent、提交发现、按 UUID/序号选候选、修改配置、执行、轮询状态和下载产物，无需拼接自然语言指令。

```powershell
# 本地默认无需 token；显式设置后所有 API 均需携带
$env:FIRSTBOARD_API_TOKEN = '<YOUR_TOKEN>'
D:\AI\firstboard\target\release\firstboard.exe web --host 127.0.0.1 --port 8765

# 独立标准库客户端：完整 API 控制与产物下载
D:\Software\Miniconda\python.exe D:\AI\firstboard\scripts\firstboard_api_client.py demo `
  --base-url http://127.0.0.1:8765 --token $env:FIRSTBOARD_API_TOKEN `
  --input '刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气' `
  --candidate-index 0 --signature-text 'API @FirstBoard' --output-dir D:\AI\firstboard\output\api_demo
```

也支持 `Authorization: Bearer <token>`。完整契约见 [docs/AGENT_API.md](docs/AGENT_API.md) 与 [api/openapi.json](api/openapi.json)，运行时提供 `GET /api/v1/openapi.json`。API 只控制 FirstBoard Agent，不会自动写入嘉立创EDA 或下单。

---

## Python 参考实现（v1.2）

### 1. 环境要求
- Python 3.10+（本机实测：`D:\Software\Miniconda\python.exe`，依赖 `requests`, `beautifulsoup4`）
- 可选本地工具：`ffmpeg`（`D:\software\ffmpeg\bin\ffmpeg.exe`，用于本地视频关键帧抽取）、Node.js 18+ 与嘉立创EDA专业版（配合 `D:\AITools\skills\easyeda-api\scripts\bridge-server.mjs` 开启实时在线操控）
- 可选多模型配置（不配也可通过内置硬件特征推理器 + 本地 LM Studio 自动探测零配置运行）：
  ```powershell
  $env:FIRSTBOARD_LLM_BASE_URL = "https://api.deepseek.com/v1"
  $env:FIRSTBOARD_LLM_API_KEY  = "<YOUR_KEY>"
  $env:FIRSTBOARD_LLM_MODEL    = "deepseek-chat"
  ```

### 2. 本地 Web 多轮对话 Agent（v1.1 新增）

```powershell
# 启动并自动打开浏览器；默认地址 http://127.0.0.1:8765
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py web --open

# 或手动指定地址/端口（非回环监听必须额外显式加 --allow-remote）
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py web --host 127.0.0.1 --port 8765
```

浏览器中可连续输入：

1. 「刷到一个透明小方块，里面有个太空人会转」→ 异步识别并给出 Top 3 候选；
2. 「选第 2 个」→ 明确锁定候选（Web 严格模式绝不静默换成其他工程）；
3. 「签名改成 My First PCB」「印背面」「隐藏装饰丝印」→ 多轮调整偏好；
4. 「开始生成」→ 后台调用真实四阶段流水线，在右侧打开 7 层 3D 工作台并下载 BOM/JSON；
5. 「签名改成 Second Version」+「重新生成」→ 复用原识别结果，在新运行目录重新计算安全位置，不覆盖旧报告。

Web 会话只在内存中保存，服务重启后需新建会话；真实任务由单 worker 串行执行。API 默认要求 `X-FirstBoard-Client: web` 请求头，产物仅从当前会话白名单读取。完整契约见 `.agents/skills/firstboard/references/WEB_API.md`。

### 3. 常用 CLI 命令

```powershell
# 1) 环境与嘉立创EDA Bridge 连通性自检
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py doctor

# 2) 案例 A：输入真实 B站 DIY 硬件视频链接，端到端生成 3D 分层工作台与 BOM 清单
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  --input "https://www.bilibili.com/video/BV1VP4y1x7A3" `
  --signature "1st PCB @小林"

# 3) 案例 B：作者没写项目名时，输入小白纯外观描述（支持 --hide-decorative 隐藏原装饰丝印）
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  --input "刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，不知道叫啥" `
  --signature "Holo @FirstBoard" --hide-decorative

# 4) 案例 C：搜不到 100% 同款时，触发「同视觉外观/互动玩法近似 Top 3」软兜底
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  --input "赛博朋克磁悬浮沙漏辉光摆件" `
  --signature "Cyber @2026"

# 5) 案例 D：直接对嘉立创EDA专业版 .eprj3 / .epro2 离线工程做体检、安全签名与 3D 剖视
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  --project-file "D:\AI\firstboard\samples\eprj3_official_demo" `
  --signature "Hello JLC!"

# 6) 运行全部自动化测试套件（阶段 1-2 / 阶段 3-4 / 全链路 E2E）
D:\Software\Miniconda\python.exe D:\AI\firstboard\tests\test_stage1_2.py
D:\Software\Miniconda\python.exe D:\AI\firstboard\tests\test_stage3_4.py
D:\Software\Miniconda\python.exe D:\AI\firstboard\tests\test_e2e.py
D:\Software\Miniconda\python.exe D:\AI\firstboard\tests\test_agent.py
D:\Software\Miniconda\python.exe D:\AI\firstboard\tests\test_pipeline_policies.py
D:\Software\Miniconda\python.exe D:\AI\firstboard\tests\test_web.py
D:\Software\Miniconda\python.exe D:\AI\firstboard\tests\test_qq_groups.py
D:\Software\Miniconda\python.exe D:\AI\firstboard\tests\test_skill.py
```

---

## 标准 Agent Skill

项目内置符合 Agent Skills 规范的项目级技能：`.agents/skills/firstboard/SKILL.md`。将 `D:\AI\firstboard` 作为工作区打开后，支持该目录约定的 Agent 可按需发现；技能包含触发描述、CLI/Web 工作流、真实性边界、离线降级与验证命令。

```powershell
# 离线校验 frontmatter、触发词、渐进披露相对链接与 doctor/run/web 子命令
D:\Software\Miniconda\python.exe D:\AI\firstboard\.agents\skills\firstboard\scripts\validate_skill.py
```

---

## 当前状态

- **已完成（v1.3 Rust 原生重写）**：新增 Cargo workspace 与三个原生 crate；核心识别、OSHWHub、QQ、EDA 解析、几何、工程/BOM 导出、CLI、Axum Agent 均由 Rust 执行；保留现有 Web 前端和 JS 3D 运行时，Python 仅作参考实现。

- **已完成（v1.1 AI Agent 形态）**：新增本地 Web 多轮对话 Agent、显式会话状态机、Top 3 候选确认、签名/丝印面/装饰策略调整、单 worker 异步执行、独立运行目录、产物白名单与沙箱预览；新增标准 Agent Skill 及 API/CLI 参考。Web 默认严格候选确认，不自动下单。
- **已完成（v1.2 小白体验与复刻优先）**：首页改为三步简易引导，3D 默认提供“看整体 / 拆开看看 / 找签名”导览，复杂参数收进进阶区；开源项目页中的真实 QQ 邀请链接或群号进入候选、报告和 3D 展示；DRC/签名几何预检只作参考，不再阻断导出。
- **已完成（初版 MVP v1.0）**：
  - 阶段一至阶段四全链路代码实现与 `firstboard.py` CLI 统一编排；
  - 兼容嘉立创EDA专业版 `.eprj3`（解包目录）、`.epro2`（ZIP 归档）、`.epcb2`（`ticket` 最终一致性日志）与立创开源广场在线 PCB 图元 JSON；
  - 4 套真实开源硬件测试样本（`eprj3-example`、`NE555流水灯`、`通用CH340下载电路`、`ESP32桌面小电视_CH340K`）及端到端联网实测全部通过；
  - 赛事立项申报书（`docs/CONTEST_PROPOSAL.md`）与零基础小白实操手册（`docs/BEGINNER_GUIDE.md`）配套齐全。
- **已知问题与后续计划**：
  - Web 会话当前为单机内存态，未实现跨重启恢复、多用户鉴权与工程文件上传；本地 `.eprj3/.epro2` 工程仍推荐走 CLI。
  - 3D 工作台在 Web 中以沙箱 iframe + CSP 隔离，禁止直接调用会话 API 或 EDA Bridge；**嘉立创EDA V4.1.117 半离线模式的真实 Bridge、工程/PCB 读取、丝印写入与原生 DRC 已于 2026-12-27 联调**，见 [ONLINE_BRIDGE_VALIDATION.md](docs/ONLINE_BRIDGE_VALIDATION.md)。下单、支付仍未执行。
  - 抖音网页端直链在未登录时普遍带平台滑块限制，当前通过「清洗抖音分享口令文案 + 话题标签」或「拖入已下载本地视频抽帧」合规解析（不触碰任何平台反爬/验证码）；
  - 立创开源广场部分纯云端专业版（`origin == "pro"` 且未上传 `.epro2` 附件）工程需在登录态克隆至嘉立创EDA专业版客户端后通过本地 `easyeda-bridge` 在线操控。CLI 默认会按可解析性顺延或补充同主题标准版图元；Web 严格模式不会替换用户所选工程，而是提示重新选择。

---

## Agent 协作记录

- **Antigravity（主控架构与端到端集成）**：完成赛事规则与《不予立项情形》核验、初版 v1.0 四步闭环架构设计、主控入口 `firstboard.py`、统一包导出 `src/__init__.py`、端到端实测套件 `tests/test_e2e.py` 及根目录索引同步。
- **Antigravity 子智能体 1（Video & OSHWHub Pipeline Builder）**：实现 `src/llm_adapter.py` 多模型兼容解耦层、`src/ingest.py` 多源种草线索提取、`src/oshwhub.py` 立创开源广场真实接口检索/板外防漏买提取/同视觉外观 Top 3 软兜底及 `tests/test_stage1_2.py`。
- **Antigravity 子智能体 2（EDA Engine & 3D Visualizer Builder）**：探明 `.eprj3`/`.epcb2` 日志格式与坐标体系，实现 `src/eda_engine.py`、`src/eda_bridge.py`、`src/visualizer_3d.py`（7 层 3D 爆炸剖视工作台）、`samples/` 真实样本库及 `tests/test_stage3_4.py`。
- **DSH（经 `dsh-baton` MCP 调度 `magpie/qoder-cn/dfmodel` DeepSeek-Flash）**：在独立 `docs/` 写入边界内编写赛事立项申报与目标验收表 `docs/CONTEST_PROPOSAL.md` 及零基础小白实操手册 `docs/BEGINNER_GUIDE.md`。

- **Antigravity（v1.1 Web Agent 集成）**：新增 `src/agent.py` 多轮状态机、`src/web_server.py` 本地 HTTP/API 安全边界、`web/` 对话与 3D 工作台前端，并为 Web 执行加入严格候选和安全签名门禁。
- **Antigravity 子智能体（Architecture / Skill Review）**：只读复核会话状态机、候选静默替换与安全签名风险、Skill 触发和渐进披露契约。
- **DSH（v1.1，`dsh-baton` + Qoder CN DeepSeek-Flash）**：在 `.agents/skills/firstboard/` 独立写入边界内实现标准 `SKILL.md`、CLI/API references 与离线校验脚本，并同步真实 API 安全头与产物端点。

- **Antigravity（v1.2 后端与集成）**：实现非阻断 DRC 默认策略、真实 QQ 群链接/群号提取与全链路展示、CLI/报告字段、官方域名校验、Git 基线与回归测试。
- **DSH（v1.2，`dsh-baton` + Qoder CN MiniMax-M4）**：负责 `web/` 与 `src/visualizer_3d.py` 小白化改版，完成三步首页、可选个性化设置、3D 三步导览、进阶折叠区、动态几何预检与 QQ 群安全 DOM 展示。

- **DSH（v1.3 Rust Core）**：实现 `firstboard-core` 的多源 ingest、OSHWHub、视觉兜底、候选落地和 QQ 提取。
- **Antigravity 子智能体（Rust EDA Builder）**：实现 `firstboard-eda` 的 Std/Pro 工程解析、几何签名、无损回写、BOM 与真实 7 层 SVG。
- **DSH（v1.3 Rust 3D Template）**：实现 `rust/assets/workbench.html` 零依赖三步导览模板。
- **Antigravity（v1.3 CLI/Web 集成）**：实现 `firstboard-cli`、Axum 会话与 API、pipeline、构建脚本、样本/契约测试和 Git 版本化。

---

## 目录

```text
D:\AI\firstboard\
├── Cargo.toml                      # Rust workspace 根入口
├── Cargo.lock
├── rust\                           # 原生 crates 与零依赖 3D 模板
├── scripts\cargo-rust.ps1          # 项目内 Rust 工具链包装脚本
├── README.md                       # 项目主说明文档（本文件）
├── firstboard.py                   # 主控 CLI 入口（doctor / run / web）
├── src\
│   ├── __init__.py                 # 统一模块导出入口
│   ├── llm_adapter.py              # 多模型厂商 OpenAI 兼容解耦层 + 本地探测 + 内置硬件词典
│   ├── ingest.py                   # 阶段一：B站/公众号/抖音口令/本地视频抽帧/模糊外观描述解析
│   ├── oshwhub.py                  # 阶段二：立创开源广场检索、板外配件防漏买、同外观近似 Top 3 兜底
│   ├── eda_engine.py               # 阶段三：.eprj3/.epro2/JSON 双模解析、免费券与手焊体检、丝印三分类与安全落签
│   ├── eda_bridge.py               # 阶段三：嘉立创EDA专业版 WebSocket Bridge (49620-49629) 在线指令器
│   ├── visualizer_3d.py            # 阶段四：7 层 3D 爆炸剖视科普 + 立创商城 BOM 配单 + 焊接辅助交付工作台
│   ├── agent.py                    # v1.1：多轮会话状态机、候选确认、偏好调整与独立运行记录
│   └── web_server.py               # v1.1：本地 HTTP/API、单 worker、安全请求头与产物白名单
├── web\                            # v1.1：浏览器对话、Top 3 卡片、参数配置与沙箱 3D 预览
├── .agents\skills\firstboard\      # 标准 Agent Skill（SKILL.md + references + 离线校验脚本）
├── docs\
│   ├── CONTEST_PROPOSAL.md         # 赛事立项申报书、量化目标验收表与多模型验证规范（DSH 协作生成）
│   └── BEGINNER_GUIDE.md           # 零基础小白《人生第一块 PCB 实操手册》（DSH 协作生成）
├── samples\                        # 真实嘉立创EDA .eprj3/.epro2 与立创开源广场工程测试样本
├── tests\
│   ├── test_stage1_2.py            # 阶段一 & 阶段二真实联网单元测试
│   ├── test_stage3_4.py            # 阶段三 & 阶段四多样本解析与 3D 渲染单元测试
│   ├── test_e2e.py                 # 四步闭环全链路端到端集成测试
│   ├── test_agent.py               # 多轮状态机、改签名重跑与错误降级测试
│   ├── test_pipeline_policies.py   # Web 严格候选与安全签名门禁测试
│   ├── test_web.py                 # HTTP 契约、CSP/Origin/Host 与请求体边界测试
│   ├── test_qq_groups.py           # QQ 邀请链接/纯群号提取、恶意域名排除与报告注入测试
│   └── test_skill.py               # 标准 Skill 与 API 文档契约测试
└── output\                         # 生成的 3D 交互 HTML 工作台、立创商城 BOM CSV、签名工程与验收 JSON
```

---

## 变更记录

- 2026-12-23　立项建仓，通过双子智能体并行完成阶段 1–2（种草识别 + 立创开源广场检索与视觉软兜底）和阶段 3–4（`.eprj3`/JSON 解析 + 丝印三分类安全落签 + 7 层 3D 爆炸分层工作台）核心模块及样本单元测试。
- 2026-12-24　完成端到端主控 `firstboard.py` 与 `tests/test_e2e.py` 全链路串联实测；通过 `dsh-baton` 协同 DSH（`qoder-cn/dfmodel`）按严格目录边界补齐 `docs/` 赛事立项与小白手册，并同步登记至 `D:\AI\README.md`。

- 2026-12-24　升级 v1.1：补齐本地 Web 多轮对话 Agent 与标准 Agent Skill；新增严格候选/安全签名策略、沙箱 3D 预览、异步单 worker、独立运行目录及 Agent/Web/Skill 自动化测试，修复磁盘报告缺少 `report_json` 自指字段的问题。

- 2026-12-24　真实浏览器验收通过：HoloCubic 第 1 候选从描述检索到安全签名与 7 层 3D/BOM 全流程一次成功；修复 Web 沙箱 Bridge 初始化探测造成的 CSP 噪音，并在完成消息中明确首选丝印面与实际安全落面。

- 2026-12-24　升级 v1.2：默认 DRC/签名几何预检仅提示不阻断导出；新增开源项目 QQ 邀请链接/群号提取与展示；M4 完成小白三步首页、3D 导览和进阶折叠区；通过真实浏览器交互验收并建立本地 Git 版本基线。

- 2026-12-24　落地 Rust 原生重写：`firstboard-core` / `firstboard-eda` / `firstboard-cli` workspace，原生 Axum Web、真实 Std/Pro 解析与 7 层 SVG；补齐远程 token、会话上限、统一 API 错误码和输出递归保护。详见 [docs/RUST_ARCHITECTURE.md](docs/RUST_ARCHITECTURE.md) 与 [docs/RUST_VALIDATION.md](docs/RUST_VALIDATION.md)。

- 2026-12-25　升级 v1.4：新增 `/api/v1/agents` 结构化 Agent 控制面、token/Bearer 鉴权、原子配置与忙时冲突语义；提供 OpenAPI 3.1、19 项客户端测试、独立 demo 客户端及真实 API 全生命周期与三产物下载证据。详见 [docs/AGENT_API.md](docs/AGENT_API.md) 和 [docs/AGENT_API_VALIDATION.md](docs/AGENT_API_VALIDATION.md)。

- 2026-12-27　完成嘉立创EDA专业版 V4.1.117 **半离线模式**在线 Bridge 真机联调：真实打开本地示例工程/PCB、读取图元、写入 `FB Bridge 2026` 并执行签名前后原生 DRC；修复 V4.1 `documentType=3` 兼容。未保存、未下单，详见 [ONLINE_BRIDGE_VALIDATION.md](docs/ONLINE_BRIDGE_VALIDATION.md)。
