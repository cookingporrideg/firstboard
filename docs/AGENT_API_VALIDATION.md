# FirstBoard Agent 控制 API 验收记录

> 日期：2026-12-25　|　版本：v1.4　|　控制面：`/api/v1/agents`　|　实现：Rust / Axum

## 验收目标

外部程序不操作网页、不拼接中文控制指令，直接通过结构化 HTTP API 完成：

```text
创建 Agent → 提交发现 → 异步轮询 → 明确选择候选 → 配置签名
→ 启动执行 → 轮询完成 → 下载 3D / BOM / JSON 报告
```

## 真实端到端结果

使用独立标准库客户端 `scripts/firstboard_api_client.py`，连接本机 `8766` 上启用 `FIRSTBOARD_API_TOKEN` 的 Rust 服务。整个流程仅通过 HTTP API 完成，未调用 UI 或后端内部函数。

| 步骤 | 方法与路径 | 结果 |
|---|---|---|
| 创建 | `POST /api/v1/agents` | 201，`agent_id=e8f100b151cf491a9c485ac5b43f0602` |
| 发现 | `POST .../discoveries` | 202，轮询 8 次后 `awaiting_choice`，3 个真实候选 |
| 选择 | `POST .../selection` | 200，按 `project_uuid=092e1d6065634df08be300f8ad375649` 选择 |
| 配置 | `PATCH .../configuration` | 200，`API Control @FirstBoard`、top、保留装饰 |
| 执行 | `POST .../executions` | 202，轮询 4 次后 `completed` |
| 产物 | `GET .../artifacts/{kind}` | workbench / bom / report 全部 200 |

实际项目：`“HoloCubic_Pro（透明小电视）”细节完善`。公开快照包含 `allowed_actions/control/artifacts`，不暴露本机交付物路径。

### 下载证据

| 产物 | 字节数 | SHA256 |
|---|---:|---|
| 3D Workbench | 500462 | `a36da59d70c0d5f75d0d2777fe1cc303ce6c77a874a9f5219a07d695a5c98ddf` |
| BOM CSV | 4619 | `344056a180ee8d13b4d8072be25557f314509e81e857d693d61d12df40406eba` |
| JSON Report | 14083 | `00bb4ed71887d45851584b1635c3b7ca5f3c13c29da9df2939d6d3b2fd5607f5` |

完整脱敏 JSON 证据与产物保存在本机 `output/api_validation/client_demo/`（运行产物，不入 Git）。未记录 token 或模型 API Key。

## 鉴权与异常

- 无 token：`401 TOKEN_REQUIRED`。
- 错误 token：`403 INVALID_TOKEN`。
- Bearer 与 `X-FirstBoard-Token` 均实测可用。
- 未选择候选执行：`422 SELECTION_REQUIRED`。
- Agent 忙时提交新发现：`409 AGENT_BUSY`，不排队、不伪装接受。
- 配置采用原子更新：任一字段非法则全部不写入。
- OpenAPI：`GET /api/v1/openapi.json` 返回 3.1.0，11 条路径，`FirstBoardToken` / `FirstBoardBearer` 两种 security scheme。

## 自动化

- Rust workspace：30 项通过，其中新增 3 项 API 生命周期/鉴权/严格 schema 测试。
- 独立 Python 客户端：25 项 mock HTTP 单测通过，覆盖 token、跨源重定向拦截、轮询、错误、超时、字段白名单和 demo 参数。
- Skill：DSH 校验与 Codex `quick_validate.py` 通过。
- 首轮真实下载发现中文 `Content-Disposition` 导致 `InvalidHeaderValue`，已改为 ASCII 安全文件名、移除 panic，并加入中文文件名回归测试；最终真实三产物下载全部成功。

## 最终契约加固

- v1 消息的忙时检查与状态迁移共用会话锁；并发忙时请求均为 409，且不会追加伪接受消息。
- 所有 v1 mutation 严格拒绝 OpenAPI 未声明字段：`422 UNKNOWN_FIELD`，并有逐端点测试。
- 客户端禁止自动重定向，避免自定义 token 头被带到跨源 Location；自然语言文档示例全部拆成独立动作。
- OpenAPI 安全声明支持本地可选 token，并补充 Origin 与 OpenAPI 缺失错误语义。

## 边界

API 控制 FirstBoard 的发现、选择、配置、执行和交付，不自动写入嘉立创EDA、不自动下单。202 只表示任务接受，最终成功必须以轮询后的 `state=completed` 和真实报告为准。

## 最终 release 复跑

- 二进制：`target/release/firstboard.exe`（v1.4.0），本地默认无 token。
- 独立客户端再次完成 6 个步骤，`agent_id=92c67f5c1e724a7a88811bbc9a5083ce`，最终 `completed`。
- 项目同上，签名为 `Release API @FirstBoard`；3D 500462 字节、BOM 4619 字节、报告 13923 字节，全部下载成功。
- 脱敏证据：`output/api_validation/release_demo/evidence.json`。
