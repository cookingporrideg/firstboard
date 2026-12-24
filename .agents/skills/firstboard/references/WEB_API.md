# FirstBoard Web API 契约

Web 服务默认只监听本机回环地址，提供多轮会话与本地 3D 工作台、BOM、报告的访问入口。若启动时改了 host 或 port，下方的 `$Base` 要同步替换。

## 1. 启动与通用约定

```powershell
# 默认 127.0.0.1:8765；默认不自动打开浏览器
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py web --host 127.0.0.1 --port 8765

# 可选：启动后打开浏览器；--port 0 表示自动分配端口
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py web --host 127.0.0.1 --port 8765 --open
```

默认地址：`http://127.0.0.1:8765`。

- **所有 `POST` 请求**（包括 `/api/sessions` 与 `/api/sessions/{id}/messages`）都必须同时带：
  - `Content-Type: application/json`（`application/json; charset=utf-8` 可用）；
  - `X-FirstBoard-Client: web`。
  缺少 `X-FirstBoard-Client` 返回 `403 CLIENT_HEADER_REQUIRED`，Content-Type 不符返回 `400 INVALID_JSON`。
- `POST /api/sessions` 的 JSON body 使用 `{}`，成功返回 `201`。
- `POST /api/sessions/{id}/messages` 的 JSON body 为 `{"message":"..."}`，成功返回 `202`；任务异步执行，继续轮询会话。
- 消息正文不超过 8000 字符，消息请求 JSON 不超过 32 KiB；`message` 不是字符串时返回 `422 INVALID_MESSAGE`。
- `GET` 不要求 `X-FirstBoard-Client` 头。`POST` 若带 `Origin`，必须与当前 `Host` 同源；命令行客户端省略 `Origin` 时仍必须满足上述 `POST` 请求头和 Content-Type 要求。
- 错误响应为 `{"error":{"code":"...","message":"..."}}`。

## 2. 健康检查

```http
GET /api/health
```

当前实现返回 `200` 和 JSON，字段如下；字段与含义以运行中的实际响应为准：

```json
{
  "service": "firstboard-web-agent",
  "status": "ok",
  "version": "1.3.0",
  "sessions": 0,
  "worker_count": 1,
  "engine": "rust"
}
```

`sessions` 是当前内存中的会话数量（示例的 `0` 仅表示尚无会话），`worker_count` 为 `1`（各会话共享单 worker 串行执行耗时任务）。

## 3. 端点总览

| 方法 | 路径 | 请求 | 成功响应 |
|---|---|---|---|
| `GET` | `/api/health` | 无 | `200`，health JSON |
| `POST` | `/api/sessions` | 必要请求头 + JSON body `{}` | `201`，新会话 snapshot |
| `GET` | `/api/sessions/{id}` | 无 | `200`，当前会话 snapshot |
| `POST` | `/api/sessions/{id}/messages` | 必要请求头 + `{"message":"..."}` | `202`，当前会话 snapshot；任务异步继续 |
| `GET` | `/api/sessions/{id}/workbench` | 无 | 已就绪时 `200`，3D 工作台 HTML |
| `GET` | `/api/sessions/{id}/bom` | 无 | 已就绪时 `200`，BOM CSV 下载 |
| `GET` | `/api/sessions/{id}/report` | 无 | 已就绪时 `200`，报告 JSON 下载 |

## 4. Session 快照字段

`POST /api/sessions`、`GET /api/sessions/{id}` 和 `POST .../messages` 都返回同一种会话 snapshot，当前字段为：

| 字段 | 实际含义 |
|---|---|
| `session_id` | 会话 ID；创建响应中直接给出，用于后续 URL。 |
| `state` | 当前状态，取值为下文列出的 7 种。 |
| `busy` | 是否有后台任务正在执行（`true`/`false`）。 |
| `messages` | 会话消息数组；消息项当前包含 `id`、`role`、`content`、`kind`、`created_at`。 |
| `candidates` | 候选方案数组；候选项的 `index` 为 0 起序号，界面显示为 1 起。 |
| `config` | 当前配置：`signature_text`、`preferred_side`、`keep_decorative`、`pick_index`、`selected_number`。 |
| `seed` | 识别种子 `HardwareSeed` 的字典；尚未发现时为 `null`。 |
| `search` | 发现结果摘要，含 `fallback_mode`、`fallback_notice`、`matched_query`；尚未发现时为 `null`。 |
| `report` | 当前运行的公开报告 DTO；尚未生成时为 `null`。 |
| `artifacts` | 产物 URL 对象，含 `workbench_url`、`bom_url`、`report_url`；报告不存在时为 `null`。 |
| `error` | 最近错误的字符串说明；无错误时为 `null`。 |
| `created_at` / `updated_at` | UTC ISO 8601 时间戳。 |

`report` 是公开 DTO：已移除本机交付物路径字段，交付物的读取使用 `artifacts` 中的 URL，不使用会话报告拼接本地路径。`report` 仍包含 `execution_policy`、`stage1_seed`、`stage2_oshwhub`、`stage3_eda_audit`、`stage4_deliverables` 等公开结果字段。

## 5. 状态取值

状态实际为以下 7 种：

| `state` | 含义 |
|---|---|
| `idle` | 会话新建或重置后，等待发现线索。 |
| `discovering` | 正在识别硬件特征并检索立创开源广场。 |
| `awaiting_choice` | 候选已返回，等待用户选择。 |
| `ready` | 已选定候选，签名/面/装饰配置可继续调整。 |
| `running` | 正在获取工程图元、签名并生成交付物。 |
| `completed` | 本轮生成完成，`report` 和 `artifacts` 可用。 |
| `error` | 发现或生成失败；`error` 给出说明。 |

`busy=true` 表示后台任务尚未结束；发现和生成期间按实际 `state` 与 `busy` 轮询。`completed` 时应读取当前 `report` 和 `artifacts`；失败时以 `error` 为准，不用旧报告冒充本轮结果。

## 6. 消息提交与异步流程

```http
POST /api/sessions/{id}/messages
Content-Type: application/json
X-FirstBoard-Client: web

{"message":"选第2个"}
```

返回 `202` 和当前 snapshot；这表示消息已提交，不代表发现或生成已经完成。随后轮询：

```http
GET /api/sessions/{id}
```

直到 `busy=false`，再根据实际 `state`、`error`、`report` 汇报。`busy=true` 时再次发送调整消息，服务会记录该消息并回复等待提示，不会把它作为下一任务排队；应先等本轮结束再发。

## 7. Web 严格候选策略与参考性 DRC

Web 会话执行时固定：

- `strict_pick=true`：`candidates` 中选中的工程若没有可下载、可解析的 PCB 图元，流水线直接报错并停止，不会顺延到其他候选或替换为其他工程；用户需要重新选择候选后再生成。
- `require_safe_signature=false`：本地几何预检仅作参考，不阻断签名工程、3D 工作台或 BOM 的导出；报告仍如实记录 `drc_passed` 和碰撞计数。

CLI 的默认值不同：`strict_pick=false` 时首选候选不可解析会尝试顺延；`require_safe_signature=false` 时即使本地 `drc_passed=false` 仍可能导出并如实标记。详细 CLI 行为见 [COMMANDS.md](COMMANDS.md)。

`preferred_side`/“印背面/印正面”是首选落签面；实际落面取决于安全区求解结果，最终以 `report.stage3_eda_audit.signature.side` 为准。几何预检失败也会在报告和界面中提示，但默认不阻断导出。

## 8. 产物端点与隔离

`snapshot.artifacts` 只在报告存在时给出三个相对 URL，例如：

```json
{
  "workbench_url": "/api/sessions/<id>/workbench",
  "bom_url": "/api/sessions/<id>/bom",
  "report_url": "/api/sessions/<id>/report"
}
```

- `GET /api/sessions/{id}/workbench`：返回当前会话 3D 工作台 HTML（`text/html; charset=utf-8`）。
- `GET /api/sessions/{id}/bom`：返回 BOM CSV 下载（`text/csv; charset=utf-8`，附件）。
- `GET /api/sessions/{id}/report`：返回当前会话报告 JSON 下载（`application/json; charset=utf-8`，附件）。
- 只允许当前会话 `output` 根目录内、由真实报告登记的三类产物路径；不接受任意文件路径或文件名参数。尚未生成、文件缺失或不在白名单内时返回 `404 ARTIFACT_NOT_READY`；会话不存在时返回 `404 SESSION_NOT_FOUND`。
- 会话快照的 `report` 是去除本机路径的公开 DTO；`/report` 下载的是当前会话报告文件。工作台所需的本机路径不通过公开 `report` 暴露。

**3D 工作台隔离**：页面以 `sandbox="allow-scripts allow-downloads allow-popups allow-popups-to-escape-sandbox"` 加载（不含 `allow-same-origin`），工作台响应 CSP 含 `connect-src 'none'`、`form-action 'none'`、`default-src 'none'`、`object-src 'none'`、`base-uri 'none'`。因此工作台脚本不能调用会话 API、不能连接 EDA Bridge，也不能通过表单提交触发下单。整套 Web 流程不会自动下单；打样和付款仍需用户在嘉立创EDA/下单页确认。

## 9. PowerShell 调用流程

```powershell
$Base = "http://127.0.0.1:8765"

# 健康检查
Invoke-RestMethod -Uri "$Base/api/health" | ConvertTo-Json -Depth 8

# 创建会话：必须带自定义头、JSON Content-Type，body 使用 {}
$created = Invoke-RestMethod -Method Post -Uri "$Base/api/sessions" `
  -Headers @{ 'X-FirstBoard-Client'='web' } `
  -ContentType "application/json; charset=utf-8" `
  -Body "{}"
$sid = $created.session_id

function Send-FirstBoardMessage {
  param([string]$Message)
  $json = @{ message = $Message } | ConvertTo-Json -Compress
  $body = [System.Text.Encoding]::UTF8.GetBytes($json)
  Invoke-RestMethod -Method Post -Uri "$Base/api/sessions/$sid/messages" `
    -Headers @{ 'X-FirstBoard-Client'='web' } `
    -ContentType "application/json; charset=utf-8" `
    -Body $body
}

function Wait-FirstBoard {
  $deadline = (Get-Date).AddSeconds(180)
  do {
    Start-Sleep -Milliseconds 700
    $snapshot = Invoke-RestMethod -Uri "$Base/api/sessions/$sid"
  } while ($snapshot.busy -and (Get-Date) -lt $deadline)
  if ($snapshot.busy) { throw "轮询超时" }
  return $snapshot
}

# 发现
Send-FirstBoardMessage "刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气"
$session = Wait-FirstBoard
$session.state

# 选择候选；Web 为严格选择
Send-FirstBoardMessage "选第2个"
$session = Wait-FirstBoard

# 调整设置；修改设置不会自动产出新报告，之后需要“重新生成”
Send-FirstBoardMessage "签名改成 My First PCB"
$session = Wait-FirstBoard
Send-FirstBoardMessage "印背面"
$session = Wait-FirstBoard
Send-FirstBoardMessage "保留装饰丝印"
$session = Wait-FirstBoard

# 异步生成并等待
Send-FirstBoardMessage "开始生成"
$session = Wait-FirstBoard
$session.state

# 成功后用 artifacts URL 读取产物
$workbenchUrl = "$Base$($session.artifacts.workbench_url)"
$workbenchUrl
```

`Send-FirstBoardMessage` 的 `202` 响应和 `Wait-FirstBoard` 读到的都是 snapshot；不要用发送请求的瞬间状态判断任务完成。若 `$session.state` 为 `error`，读取 `$session.error` 并如实汇报；`report` 为 `null` 时不汇报已完成生成。

## 10. 多轮消息与语义

| 建议消息 | 作用 |
|---|---|
| 直接发送链接、分享文本、本地视频路径或外观描述 | 开始发现；无需额外发送“开始发现”。 |
| `选第2个` | 选择候选展示顺序中的第 2 个；后续由用户确认要生成。 |
| `签名改成 My First PCB` | 更新签名文本；需要新结果时再发送“重新生成”。 |
| `印背面` / `印正面` | 设置首选落签面（底/顶）；最终以 `report` 的 `signature.side` 为准。 |
| `隐藏装饰丝印` / `保留装饰丝印` | 设置装饰丝印偏好；是否在所选格式生效，要看实际产物。 |
| `开始生成` / `重新生成` | 按当前选择和设置异步生成新结果。 |
| `状态` | 返回状态说明并可通过 `GET /api/sessions/{id}` 读取最新快照。 |
| `重新开始` | 重置当前会话上下文（候选、报告、配置回到初始状态，`state=idle`）。 |

Web 是多轮交互入口；CLI 的 `run` 是单次执行。CLI 参数与多轮语义的对应关系见 [COMMANDS.md](COMMANDS.md)。

## 11. 错误与结果汇报

- 连接失败或超时：确认服务进程、host、port 和 `GET /api/health`；不要反复创建会话掩盖启动问题。
- HTTP 非成功响应：记录状态码与错误体中的 `error.code`/`error.message`；不要伪造 `state`、候选或报告。
- `state=error` 或 `error` 非空：如实报告失败，并说明未完成阶段；`report=null` 时不要声称已生成。
- `report` 与 `artifacts` 以实际 snapshot 为准；成功生成后使用 artifacts URL 获取产物，不使用公开展示报告中的本机路径。
- 默认只绑定 `127.0.0.1`。不要在会话消息中放入 API Key、Cookie、Token 等敏感值，也不要主动暴露本地端口。
