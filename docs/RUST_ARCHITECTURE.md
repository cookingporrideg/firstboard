# FirstBoard Rust 架构与迁移契约

> 目标版本：v1.3（Rust 原生核心）　|　参考实现：Python v1.2（保留，不被 Rust 调用）

## 最终形态

```text
firstboard-cli (Clap + Axum)
  ├── AgentEngine trait / 多轮状态机 / 单 worker
  ├── firstboard-core
  │   ├── B站/公众号/分享文本/外观描述
  │   ├── OSHWHub 检索、详情、候选落地
  │   ├── OpenAI 兼容模型与规则降级
  │   └── QQ 群真实链接与群号
  └── firstboard-eda
      ├── OSHWHub / EasyEDA 工程解析
      ├── 几何签名与真实碰撞计数
      ├── 工程副本 / UTF-8-SIG BOM
      └── 原生 7 层 SVG + 报告数据
```

- Rust 负责业务逻辑、网络、文件、几何、CLI、HTTP 与安全边界。
- 现有 `web/` 仅负责浏览器展示，继续由 Rust 静态托管。
- `rust/assets/workbench.html` 仅负责 3D 浏览器运行时；Rust 注入真实板卡几何和配置。
- 嘉立创EDA 内部执行仍必须是 JavaScript `eda.*`，不使用 Rust 冒充桌面 API。

## 工作区

- `rust/crates/firstboard-core`：共享 DTO、识别、OSHWHub、QQ。
- `rust/crates/firstboard-eda`：工程解析、签名、导出、3D 数据。
- `rust/crates/firstboard-cli`：`firstboard` 可执行文件、Agent、Web、pipeline。
- `rust/assets`：零依赖 3D 模板。

## 本机构建

```powershell
$env:CARGO_HOME = 'D:\AI\firstboard\.tools\cargo'
$env:RUSTUP_HOME = 'D:\AI\firstboard\.tools\rustup'
$env:PATH = "$env:CARGO_HOME\bin;$env:PATH"
$env:TMP = 'D:\AI\firstboard\.tools\tmp'
$env:TEMP = $env:TMP

powershell -NoProfile -ExecutionPolicy Bypass -File scripts/cargo-rust.ps1 test --workspace
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/cargo-rust.ps1 run -p firstboard-cli -- doctor
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/cargo-rust.ps1 run -p firstboard-cli -- web --open
```

发布：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/cargo-rust.ps1 build --release -p firstboard-cli
# 产物：target/release/firstboard.exe
```

## Agent API 控制面（v1.4）

`/api/v1/agents` 是面向外部程序的结构化控制面，复用同一 `AgentSession`、单 worker 与 RustPipeline，不另写执行引擎：

- `POST /api/v1/agents` 创建 Agent；响应含 `agent_id/control/allowed_actions`。
- `discoveries` 异步发现；`selection` 按当前候选 UUID/序号明确选择；`configuration` 更新签名与丝印偏好。
- `executions` 异步执行；状态接口必须轮询至 `busy=false`，成功只看 `state=completed`。
- `messages` 提供自然语言兼容控制；`artifacts/{kind}` 下载白名单产物；`reset` 重置会话。
- `X-FirstBoard-Token` 与 Bearer 二选一；本地默认无 token，可用 `FIRSTBOARD_API_TOKEN` 显式配置，远程未配置时自动生成。
- 原 `/api/sessions` 保留给 Web 前端，外部自动化不依赖中文指令解析。

OpenAPI 契约：`api/openapi.json`；独立客户端：`scripts/firstboard_api_client.py`；实测说明：`docs/AGENT_API.md`。

## 不变的兼容契约

- `doctor/run/web` 三种入口。
- Web 状态、消息、候选、配置、报告和三个产物 URL 与现有前端兼容。
- Web 必须显式选择候选，且不静默换板；DRC/几何预检默认只作参考，不阻断导出。
- QQ 只接受真实官方链接或群号，不伪造邀请地址。
- 每次执行独立目录、原子写入报告、产物 canonical path 白名单。
- 真实 samples 用于 Rust 与 Python 结果对照。

## 安全与诚实边界

- 不伪造视频理解、联网检索、开源工程、QQ 链接或 EDA 执行结果。
- 默认只绑定回环地址；显式远程监听会生成随机 `X-FirstBoard-Token`，启动日志打印带 token 的访问 URL，前端从 query 读取后随 API 请求发送。
- 内存会话硬上限 64，单 worker；全部繁忙时拒绝新会话，避免无限排队。
- 本地几何检查不等于嘉立创EDA 原生 DRC，更不等于制造保证。
- 不执行 EDA 写入或下单；桥接代码仍需后续单独确认。
- `.tools/`、`target/`、`output/` 不进入 Git。
