# FirstBoard Rust v1.3 验收记录

> 日期：2026-12-24　|　实现：Rust 原生 core / eda / cli + 轻量 Web/3D JS　|　参考：Python v1.2（不被 Rust 调用）

## 工具链与构建

- 项目内 stable：`rustc/cargo 1.100.1`。
- 官方 rustup 安装于 `.tools/cargo` 与 `.tools/rustup`；`TMP/TEMP` 使用项目内 `.tools/tmp`，不修改系统权限。
- `Cargo.toml` workspace 可直接 `cargo test --workspace`；Windows 推荐 `scripts/cargo-rust.ps1` 自动设置环境。

## 原生模块

- `firstboard-core`：多源 ingest、规则/OpenAI 兼容降级、OSHWHub、候选落地、QQ 提取。
- `firstboard-eda`：Std/Pro 解析、坐标与几何、签名、装饰隐藏、工程/BOM 回写、真实 7 层 SVG。
- `firstboard-cli`：Clap `doctor/run/web`、AgentEngine、Axum 会话与 API、CLI std fallback、原子报告。
- `rust/assets/workbench.html`：零依赖 3D 三步导览，Rust 注入真实配置和几何。

## 自动化结果

- 默认 workspace：27 项测试通过，0 失败。
- 额外真实联网：`bilibili_public_api_ingestion` 与 `oshwhub_discovery_and_visual_fallback_contract` 均通过。
- EDA 真实样本：OSHWHub JSON 两种 `dataStr` 类型、`.eprj3/.epro2` 往返、装饰隐藏、非阻断 DRC、合成二次曲线参数、相对输出递归保护全部通过。
- Agent/Web：显式选择、含数字硬件名称不误选、`用第2个`、稳定轮询时间戳、统一错误码、32KiB JSON、远程 token 和静态 CSP 通过。
- Skill：DSH 校验和 Codex `quick_validate.py` 均通过，包含 Rust 必需文件检查。

## 浏览器验收

Rust 二进制直接提供 `http://127.0.0.1:8765`，真实 UI 已完成：

- 3 个真实 HoloCubic 候选，第三候选展示纯文本 QQ 群号 `927298543`，未伪造链接。
- 第三候选无公开图元时明确失败且不换板；改选第一候选后生成 `Rust @FirstBoard`。
- 7 层、真实尺寸、背面签名、三步导览、BOM/报告入口和非阻断几何预检文案均正常。
- 轮询不重载 iframe、无持续闪烁、无 EDA Bridge/CSP 请求错误。
- 首轮发现 SVG 弧线与 879px 独立页溢出后，已分别追加生成器和响应式修复；最终复核结果在完成后追加。

## 最终 release 复核

- 使用 `target/release/firstboard.exe` 直接启动 Web，真实 UI 生成 `Rust @FirstBoard`，项目为 `“HoloCubic_Pro（透明小电视）”细节完善`。
- 控制台无 SVG `Expected number`、无 49620–49629 CSP/Fetch 错误。
- 独立 workbench 的 document/main 宽度均不超过视口：879→864、576→561、390→375；三宽度下三步按钮与板图均可用。
- 三步导览在三种宽度均实际执行合拢、7 层爆炸、背面签名聚焦；390px 爆炸态七层完整。
- 主应用连续观察 6.5 秒，iframe src 与 `/workbench` 请求数均不变，无轮询闪烁。

## v1.3.1 模板收尾

- 合入 M4 响应式增强：13 种注入形态 × 2 种模式 × 4 个宽度共 104 项检查通过，覆盖行内超宽 SVG、脚本失效和节点误注入等情况。
- `offBoardReminders` 已接管真实项目提醒，使用安全 DOM/textContent；真实 HoloCubic 页面显示分光棱镜、扬声器、FPC 裸屏 3 条专属提醒，同时保留通用准备事项。
- 最终浏览器复核：390px body/main 375px、导览 321px，无横向溢出；控制台无错误，三步、七层、BOM/报告均正常。

## 诚实边界

- 本地视频当前只登记路径和文本线索，未声称完成画面理解。
- 多 PCB 工程当前只处理首个 PCB；本地几何检查不等于嘉立创EDA 原生 DRC 或制造保证。
- 未执行 EDA 写入或下单。远程监听需要随机 token，但仍建议仅用于受信网络。

## v1.4 Agent 控制 API

新增 `/api/v1/agents` 结构化控制面、OpenAPI 3.1 与独立标准库客户端。真实 API 完整生命周期及三产物下载通过；详见 [AGENT_API.md](AGENT_API.md) 与 [AGENT_API_VALIDATION.md](AGENT_API_VALIDATION.md)。
