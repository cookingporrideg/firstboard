# 一板成真 FirstBoard

**从刷到，到做到。**

> 别让你的硬件想法，止步于收藏夹。

嘉立创EDA · AI Agent 赛道 · #嘉立创EDA AI生态热身赛

[赛事申报与目标验收表](docs/CONTEST_PROPOSAL.md) · [小白实操手册](docs/BEGINNER_GUIDE.md) · [Rust 架构](docs/RUST_ARCHITECTURE.md) · [API 指南](docs/AGENT_API.md)

## 是什么

“刷到一个透明小方块，里面有个太空人转圈，还能看天气。它叫什么？我能自己做吗？”

一板成真是一款面向硬件初学者的 AI 助手。你可以从一句外观描述、一条视频链接或手头的嘉立创EDA工程开始。它帮你找开源项目，读懂电路板，列出动手前还要确认的零件和工序。

| 你关心的问题 | FirstBoard 怎么帮你 |
|---|---|
| 这是哪个项目？ | 从描述或可获取的视频信息中提取外观、功能和检索词，到立创开源广场找候选。比如透明方块可能是 HoloCubic 系列。 |
| 买齐 BOM 就够了吗？ | 分开列出板上元件和项目页提到的板外配件。以透明小电视为例，还要核对棱镜、屏幕、外壳和固件版本。 |
| 第一次焊能做吗？ | 读取实际板框、铜层和元件封装，标出难焊器件，给出手焊或 SMT 建议。 |
| 能加上我的名字吗？ | 区分功能标记、作者署名和装饰文字，在工程副本上添加丝印。打开交互式工作台，查看分层结构和签名位置。 |

**AI 参与识别，Rust 负责工程核验。** 接入模型后，识别阶段可结合文本和可用图像生成检索线索。模型不可用时可退回内置词典。尺寸、焊盘、BOM 和签名位置由 Rust 从工程数据计算。用户仍需核对候选版本、配件规格及制造条件。

## 怎么跑

主版本为 **Rust v1.4**。在仓库根目录打开 PowerShell。新环境请安装 [Rust stable 和 Cargo](https://www.rust-lang.org/tools/install)，Windows MSVC 环境需安装 C++ 构建工具。首次构建需要下载依赖。运行时保留仓库中的 `rust/assets/` 和 `web/`。

```powershell
cargo build --locked --release -p firstboard-cli
$fb = '.\target\release\firstboard.exe'
& $fb doctor
& $fb web --open
```

在浏览器输入上面的描述，确认候选项目，设置签名，再生成工作台。默认地址为 `http://127.0.0.1:8765`。如需启用模型，请先按下文配置再启动服务。使用 CLI 案例时可按 Ctrl+C 停止服务。

本机已在 `.tools` 安装独立 Rust 工具链时，也可用以下命令构建。该脚本不会自动安装工具链。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\cargo-rust.ps1 build --locked --release -p firstboard-cli
```

### 先用三个本地案例验证工程处理

构建后无需模型、网络或 EDA 客户端。每次执行以下整段命令会新建一组输出目录。

```powershell
$fb = '.\target\release\firstboard.exe'
$out = Join-Path 'output' (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
& $fb run --project-file .\samples\eprj3_official_demo --signature 'My 1st PCB @小林' --output-dir "$out\folder"
& $fb run --project-file .\samples\eprj3_official_demo.epro2 --signature 'My 1st PCB @小林' --output-dir "$out\archive"
& $fb run --project-file .\samples\oshwhub_ch340_downloader.json --signature 'FirstBoard' --hide-decorative --output-dir "$out\ch340"
```

| 案例 | 预期结果 |
|---|---|
| 专业版工程目录 | 报告格式为 `eprj3`，板框约 37.47 × 23.88 mm、2 个铜层，提示有难焊器件。生成带签名的目录副本。 |
| 专业版压缩包 | 格式为 `epro2`，尺寸和铜层数与目录一致。可重新读取签名压缩包，检查新增文字。 |
| CH340 下载器 | 生成带签名的 PCB 图元 JSON。检查工作台中的功能标记，并与原图对照装饰文字的隐藏结果。 |

成功后终端列出工程副本、`*_3d_workbench.html`、`*_bom_lcsc.csv` 和 `*_e2e_report.json` 四个路径。先打开 HTML，再核对报告的 `stage3_eda_audit`。工作台的七个教学分层包含丝印、阻焊、铜箔和芯板，实际铜层数看 `copper_layers`。

### 再试 AI 识别与联网检索

在当前终端设置 OpenAI 兼容接口，替换地址和模型名。密钥通过本地环境注入 `FIRSTBOARD_LLM_API_KEY`，请勿写进仓库。只测试词典时，在未配置模型的终端运行下面的检索命令。

```powershell
$env:FIRSTBOARD_LLM_BASE_URL = 'https://<YOUR_HOST>/v1'
$env:FIRSTBOARD_LLM_MODEL = '<YOUR_MODEL>'
```

```powershell
$fb = '.\target\release\firstboard.exe'
$out = Join-Path 'output' (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
& $fb run --input '刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，不知道叫啥' --output-dir "$out\cube"
& $fb run --input 'https://www.bilibili.com/video/BV1VP4y1x7A3' --output-dir "$out\video"
& $fb run --input '赛博朋克磁悬浮沙漏辉光摆件' --output-dir "$out\unusual"
```

- **透明小方块**：查看 `stage1_seed` 的检索词，核对候选是否与 HoloCubic 或桌面小电视相关。对照原帖检查配件提示。
- **视频链接**：检查实际获取的标题和识别线索。报告含 `text_only` 时仅使用文本，不能据此宣称识别了画面。
- **混合描述**：若无确切匹配，查看 `stage2_oshwhub.fallback_mode` 和推荐理由。候选随平台变化，无法取得工程时记录错误，不计作成功生成。

CLI 会尝试其他可解析候选，请核对 `stage2_oshwhub.selected_project`。需要严格指定版本时用 Web 或 API 明确选择。模型回退与检索近似推荐是两件事，前者看 `llm_backend`，后者看 `fallback_mode`。

### 测试与外部接入

```powershell
cargo test --locked --workspace
cargo test --locked -p firstboard-core --test online -- --ignored --nocapture
```

第二条需要联网。Rust 服务通过 `/api/v1/agents` 提供发现、选择、配置、执行和下载接口，详见 [OpenAPI](api/openapi.json) 与 [实测记录](docs/AGENT_API_VALIDATION.md)。可用 `FIRSTBOARD_API_TOKEN` 开启鉴权。另有[项目级 Agent Skill](.agents/skills/firstboard/SKILL.md) 和可选的 [Python API 客户端](scripts/firstboard_api_client.py)。Rust 主程序运行无需 Python。

## 当前状态

- [Rust 验收记录](docs/RUST_VALIDATION.md)覆盖工程解析、回写、检索及 Web 流程。[v1.4 API 记录](docs/AGENT_API_VALIDATION.md)展示了按 UUID 确认候选并下载 HTML、CSV 和报告的过程。
- [EDA 桌面联调](docs/ONLINE_BRIDGE_VALIDATION.md)在 V4.1.117 半离线模式下完成读取、写入和原生 DRC。示例工程的文字数从 19 增至 20，写入前后 DRC 均返回 `false`。这项独立测试没有证明全板通过或未新增违规。

## 已知问题

- 几何预检不阻断导出。打板前请在嘉立创EDA打开副本，核对丝印、原生 DRC 明细和制造预览。免费打样提示仅按尺寸和铜层初筛。Rust 流程不自动操作桌面 EDA、下单或支付。
- 视频访问、附件下载和检索结果受平台限制。部分云端工程需另行获取本地副本。板外清单仅覆盖可提取线索，采购前请核对原作者说明和许可。
- Web 会话保存在内存中，重启后不恢复。本地工程请走 CLI。模型厂商验证以实际运行记录为准，见[验收方案](docs/CONTEST_PROPOSAL.md)。

## 目录

| 路径 | 用途 |
|---|---|
| `rust/crates/firstboard-core/` | 输入识别、模型适配、开源广场检索 |
| `rust/crates/firstboard-eda/` | 工程解析、几何检查、签名和导出 |
| `rust/crates/firstboard-cli/` | CLI、Agent 状态、Axum Web 和 API |
| `rust/assets/`、`web/` | 工作台模板和网页界面 |
| `samples/`、`output/` | 随仓样例与本地生成结果 |
| `docs/`、`api/`、`scripts/` | 说明、接口契约、辅助脚本 |
| `firstboard.py`、`src/`、`tests/` | Python v1.2 参考实现与历史测试，保留供对照 |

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

## 变更记录

- 2026-12-23　立项建仓，通过双子智能体并行完成阶段 1–2（种草识别 + 立创开源广场检索与视觉软兜底）和阶段 3–4（`.eprj3`/JSON 解析 + 丝印三分类安全落签 + 7 层 3D 爆炸分层工作台）核心模块及样本单元测试。
- 2026-12-24　完成端到端主控 `firstboard.py` 与 `tests/test_e2e.py` 全链路串联实测；通过 `dsh-baton` 协同 DSH（`qoder-cn/dfmodel`）按严格目录边界补齐 `docs/` 赛事立项与小白手册，并同步登记至 `D:\AI\README.md`。

- 2026-12-24　升级 v1.1：补齐本地 Web 多轮对话 Agent 与标准 Agent Skill；新增严格候选/安全签名策略、沙箱 3D 预览、异步单 worker、独立运行目录及 Agent/Web/Skill 自动化测试，修复磁盘报告缺少 `report_json` 自指字段的问题。

- 2026-12-24　真实浏览器验收通过：HoloCubic 第 1 候选从描述检索到安全签名与 7 层 3D/BOM 全流程一次成功；修复 Web 沙箱 Bridge 初始化探测造成的 CSP 噪音，并在完成消息中明确首选丝印面与实际安全落面。

- 2026-12-24　升级 v1.2：默认 DRC/签名几何预检仅提示不阻断导出；新增开源项目 QQ 邀请链接/群号提取与展示；M4 完成小白三步首页、3D 导览和进阶折叠区；通过真实浏览器交互验收并建立本地 Git 版本基线。

- 2026-12-24　落地 Rust 原生重写：`firstboard-core` / `firstboard-eda` / `firstboard-cli` workspace，原生 Axum Web、真实 Std/Pro 解析与 7 层 SVG；补齐远程 token、会话上限、统一 API 错误码和输出递归保护。详见 [docs/RUST_ARCHITECTURE.md](docs/RUST_ARCHITECTURE.md) 与 [docs/RUST_VALIDATION.md](docs/RUST_VALIDATION.md)。

- 2026-12-25　升级 v1.4：新增 `/api/v1/agents` 结构化 Agent 控制面、token/Bearer 鉴权、原子配置与忙时冲突语义；提供 OpenAPI 3.1、19 项客户端测试、独立 demo 客户端及真实 API 全生命周期与三产物下载证据。详见 [docs/AGENT_API.md](docs/AGENT_API.md) 和 [docs/AGENT_API_VALIDATION.md](docs/AGENT_API_VALIDATION.md)。

- 2026-12-27　完成嘉立创EDA专业版 V4.1.117 **半离线模式**在线 Bridge 真机联调：真实打开本地示例工程/PCB、读取图元、写入 `FB Bridge 2026` 并执行签名前后原生 DRC；修复 V4.1 `documentType=3` 兼容。未保存、未下单，详见 [ONLINE_BRIDGE_VALIDATION.md](docs/ONLINE_BRIDGE_VALIDATION.md)。
- 2026-12-27　Codex 统一 Rust v1.4 运行入口和赛事说明，补充离线案例、模型验证与桌面 DRC 边界。
