---
name: firstboard
description: FirstBoard（一板成真）硬件复刻工作流：把短视频、模糊外观描述或本地开源工程线索，转换为立创开源广场候选匹配、嘉立创EDA PCB 安全丝印签名、7 层 3D 工作台与 BOM 配单结果。用于 FirstBoard、一板成真、短视频复刻PCB、开源硬件匹配、丝印签名、BOM配单，以及 FirstBoard CLI/Web 会话和 Web API 的调用与结果核对。
---

# FirstBoard（一板成真）

把模糊的硬件种草线索或本地工程，变成可核对的候选工程、安全丝印签名、7 层 3D 工作台和 BOM。

## 何时使用

- 用户给出 B 站/公众号/抖音分享文本、本地视频、模糊外观描述，想找可复刻的开源硬件项目。
- 用户要用 FirstBoard/一板成真执行匹配、选择 Top 候选、添加或调整 PCB 丝印签名。
- 用户要读 `run` 的报告与产物，核对候选来源、签名 DRC 状态、3D 工作台和 BOM 配单。
- 用户要启动 Web 工作台，或排查 `/api/health`、会话创建、轮询及多轮指令问题。

## 何时不使用

- 要做通用原理图/PCB 布线或可靠的生产级 DRC/DFM/电气验证：使用嘉立创EDA 等完整 EDA 流程；FirstBoard 只做解析、几何体检和签名落位。
- 要最终确认打样价格、SMT 费用或付款：以嘉立创下单页和结算页为准；FirstBoard 的免费券判断只作预检。
- 要把离线几何检查、规则兜底或未执行的在线脚本说成已验证的联网搜索、EDA DRC 或下单成功。

## Rust 主入口（v1.3 起优先）

优先使用原生 Rust workspace，不调用 Python。项目内构建脚本会自动设置 `CARGO_HOME/RUSTUP_HOME/TMP/TEMP`：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File D:\AI\firstboard\scripts\cargo-rust.ps1 test --workspace
powershell -NoProfile -ExecutionPolicy Bypass -File D:\AI\firstboard\scripts\cargo-rust.ps1 run -p firstboard-cli -- doctor
powershell -NoProfile -ExecutionPolicy Bypass -File D:\AI\firstboard\scripts\cargo-rust.ps1 run -p firstboard-cli -- web --open
```

发布使用 `build --release -p firstboard-cli`，产物为 `target/release/firstboard.exe`。Rust 架构见项目 `docs/RUST_ARCHITECTURE.md`；原 Python `firstboard.py` 仅作 v1.2 参考实现。

### 通过 API 控制 Agent（优先用于自动化）

启动 Web 后使用 `/api/v1/agents`：创建 Agent → `discoveries` → 轮询候选 → `selection`（优先 project_uuid）→ `configuration` → `executions` → 轮询完成 → `artifacts/{kind}`。长任务 202 仅表示接受，必须轮询 `busy=false` 且检查 `state/error`。token 使用 `X-FirstBoard-Token` 或 Bearer，环境变量为 `FIRSTBOARD_API_TOKEN`。

项目提供标准库客户端 `scripts/firstboard_api_client.py`、OpenAPI 3.1 `api/openapi.json` 和完整指南 `docs/AGENT_API.md`。API 不会自动写 EDA 或下单，不把几何预检当制造保证。

## 执行步骤

1. **先确认环境**：运行 `doctor`，记录模型后端、嘉立创EDA 是否被检测到、Bridge 是否正在运行。Web 模式按 [WEB_API.md](references/WEB_API.md) 启动并请求 `GET /api/health`，确认服务可达后再创建会话。
2. **选择入口**：
   - 离线或已有工程：`run --project-file "<工程路径>" --signature "<签名>"`。
   - 联网发现：`run --input "<链接/分享文本/描述/本地视频>" --signature "<签名>"`；候选序号用 `--pick`（0 起）。CLI 默认允许在首选工程无可用图元时顺延；Web 会话固定严格选择，不替换所选工程。实际结果以报告为准。
   - Web 会话：启动 `web`，创建 session，通过消息驱动发现、选候选、改签名/面、装饰丝印开关、生成和状态查询。
3. **读取真实结果**：CLI 读取本次 `run_dir` 的 `*_e2e_report.json`；Web 读取 `GET /api/sessions/{id}` 的 `report` 与 `artifacts`，公开 `report` 不含本机交付物路径，产物通过 `artifacts` URL 获取。核对候选、签名、产物和错误，不要只凭终端退出码或页面状态下结论。完整参数、报告字段和多轮示例见 [COMMANDS.md](references/COMMANDS.md)。
4. **汇报与交付**：回答实际命中的工程（或“近似推荐”）、签名文本与实际落面、本地几何预检状态（仅供参考）、生成的文件路径，以及项目页真实提供的 QQ 群链接/群号和仍未完成的联网/EDA 动作。

## 离线降级与结果口径

- **直接工程模式优先离线**：`--project-file` 从本地 `.eprj3` 目录/索引、`.epro2`、`.epcb2` 或 JSON 解析并生成新副本，不依赖外网；`doctor`/运行过程仍可能探测本机模型和 EDA Bridge 端口，探测失败不等于流水线失败。
- **发现模式的网络边界**：`--input` 的平台抓取（B 站/公众号）和立创开源广场检索、工程下载需要外网；抖音分享文本和模糊描述可本地清洗，但后续仍要联网检索/下载，本地视频抽帧后也要联网匹配。
- **LLM 降级不是整条流水线离线**：`llm_backend` 显示 `builtin_hardware_lexicon` 或 `...->fallback:builtin_hardware_lexicon` 时，只表示语义识别改用内置规则；不能据此声称本轮联网检索成功。网络失败时如实报告错误，可改用已有本地工程或已生成的工作台，不把旧产物写成新一轮结果。
- **候选真实性**：`stage2_oshwhub.fallback_mode=true` 表示未命中完全同款，展示的是按视觉/玩法近似的候选；必须按“近似推荐”报告，并带出 `fallback_notice`。CLI 默认（`strict_pick=false`）下，`--pick` 是首选序号，若该工程缺少可解析公开图元会顺延或补充检索，实际选择以 `selected_project` 为准；Web 固定 `strict_pick=true`，选中工程无可用图元时直接失败并要求重选，绝不顺延或换成其他工程。
- **签名真实性**：`--side`/“印背面”是首选落签面，密集板可能落到另一安全面；以 `stage3_eda_audit.signature.side` 和坐标为准。`signature.drc_passed` 及碰撞计数来自本地几何检查，不等同于嘉立创EDA 客户端执行的在线 DRC。CLI 与 Web 默认均为 `require_safe_signature=false`：本地预检只作参考，即使 `drc_passed=false` 也继续导出并如实标记，不阻断复刻流程。
- **QQ 群真实性**：`selected_project.qq_groups` 只保存开源项目页明确给出的 QQ 邀请链接或群号。链接在候选卡片、完成消息和 3D 页面中展示；只有群号时如实写“未提供邀请链接”，绝不按群号猜测或拼接跳转地址。
- **EDA 在线状态与 Web 隔离**：区分 `bridge_running`（Bridge 服务已起）与 `eda_connected`（EDA 窗口已连接）。当前 `run` 只生成本地签名副本、3D 工作台和报告，并记录 Bridge 状态，不因报告里存在脚本或 Bridge 在线就声称已在线写签、跑 EDA DRC 或拉起下单。Web 的 3D 工作台在 iframe 中加载，sandbox 不含 `allow-same-origin`，响应 CSP 设 `connect-src 'none'` 和 `form-action 'none'`，不能连接会话 API 或 EDA Bridge；整套 Web 流程也不会自动下单。
- **装饰丝印**：`--hide-decorative`/“隐藏装饰丝印”可能只在支持的导出格式生效；原生 `.eprj3/.epro2/.epcb2` 导出路径以实际产物为准，功能丝印和作者署名仍应保留。

## 本地数据与路径边界

- 只读取用户明确提供的输入路径、工程路径和本项目产物；默认产物根目录是 `D:\AI\firstboard\output`，用 `--output-dir` 或 Web 会话指定的目录时可写到对应目录。
- 原工程和样本只读；签名写入、HTML、BOM、报告都生成副本。不要覆盖源工程或用旧产物冒充新运行。
- Web 会话只通过 `snapshot.artifacts` 的 URL 暴露当前会话 output 根内、由报告登记的工作台/BOM/报告白名单文件；公开 `report` 不提供这些本机路径，不能用它拼接或请求任意本地文件。
- 模型配置仅从 `FIRSTBOARD_LLM_BASE_URL`、`FIRSTBOARD_LLM_API_KEY`、`FIRSTBOARD_LLM_MODEL` 等已支持环境项读取；汇报和日志中隐藏 API Key、Cookie、Token 等敏感值。
- Web 服务默认只绑定 `127.0.0.1`；仅在用户明确要求时才使用 `--allow-remote`，不主动暴露本地端口。会话消息只用于当前任务，不写入密钥或无关本地文件。

## 验证

```powershell
D:\Software\Miniconda\python.exe D:\AI\firstboard\.agents\skills\firstboard\scripts\validate_skill.py
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py doctor
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run --help
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py web --help
```

## 参考

- [COMMANDS.md](references/COMMANDS.md)：完整 CLI、报告字段、离线降级和多轮对话示例。
- [WEB_API.md](references/WEB_API.md)：Web API 契约、异步轮询与调用示例。
