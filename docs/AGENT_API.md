# FirstBoard Agent 控制 API v1 文档

> 稳定控制面（`api_version = "v1"`）　|　默认地址 `http://127.0.0.1:8765`　|　机器可读契约：[api/openapi.json](../api/openapi.json)

本文档面向脚本、CI 与独立 Agent 客户端，说明 FirstBoard Rust Web 服务新增的 v1 控制面。旧的 `/api/sessions` 接口继续服务现有浏览器前端；两者并存并共享内存会话与单 worker。v1 在其上提供稳定的 snapshot 包装、控制 URL 与错误码契约。

- 本文覆盖：鉴权、错误码、全部端点、快照结构、异步轮询语义、PowerShell `Invoke-RestMethod` / `curl.exe` 示例、Python 客户端用法、能力边界。
- 客户端实现：[scripts/firstboard_api_client.py](../scripts/firstboard_api_client.py)
- 离线测试：[tests/test_agent_api_client.py](../tests/test_agent_api_client.py)

## 1. 快速开始

服务默认监听本机回环地址。启动方式（由服务端负责，客户端不会自动启动服务）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File D:\AI\firstboard\scripts\cargo-rust.ps1 `
  run -p firstboard-cli -- web --host 127.0.0.1 --port 8765
```

服务启动后，所有接口都以 `$Base` 为根：

```powershell
$Base = "http://127.0.0.1:8765"
```

一条命令跑完整条链路并输出结构化 JSON 证据：

```powershell
& 'D:\Software\Miniconda\python.exe' D:\AI\firstboard\scripts\firstboard_api_client.py `
  --base-url http://127.0.0.1:8765 demo --output-dir .\firstboard_demo_artifacts
```

## 2. 鉴权与服务实例

- 本地回环（`127.0.0.1` / `localhost` / `::1`）默认不需要 token：`X-FirstBoard-Token` 为空时服务不校验。
- 远程监听（非回环，需要启动参数 `--allow-remote`）默认生成随机 token；启动日志中的 URL 带 `?token=...`。
- 若启动环境存在非空的 `FIRSTBOARD_API_TOKEN`，服务使用该值作为 token；它在本地回环也会生效。
- token 通过请求头 `X-FirstBoard-Token: <token>` 提供；服务端同时接受 `Authorization: Bearer <token>`。
- **v1 不要求** 旧前端的 `X-FirstBoard-Client: web` 头；`/api/sessions` 旧接口仍有该要求。
- `GET /api/v1/openapi.json` 与 `GET /api/v1/health` 在启用 token 时同样需要鉴权。

| 场景 | 状态码 | 错误码 |
|---|---|---|
| 启用 token，但未提供凭据 | `401` | `TOKEN_REQUIRED`（也可能为 `UNAUTHORIZED`） |
| 提供了错误的 token | `403` | `INVALID_TOKEN` |
| Host 不在允许列表（如回环监听时使用非本机 Host） | `403` | `HOST_BLOCKED` |
| mutation（`POST` / `PATCH`）携带与 Host 不同源的 `Origin` | `403` | `ORIGIN_BLOCKED` |

**密钥处理**：客户端把 token 只放进请求头；同源请求才发送 `X-FirstBoard-Token`。成功输出与错误消息都不会打印 token；服务端错误消息中若回显 token，客户端会替换为 `***`。客户端禁用自动重定向：重定向响应（301/302/303/307/308）会被拦截并报告为网络或 API 错误，跨源 Location 不会收到第二跳请求，也不会收到 token。本仓库文档不包含真实 token，示例统一读取环境变量。

## 3. HTTP、JSON 与错误约定

- 请求体：`POST` / `PATCH` 使用 `Content-Type: application/json`，顶层必须是 JSON 对象；最大 **32 KiB**（32768 字节）。超过时返回 `413 BODY_TOO_LARGE`。
- Content-Type 不符、请求体为空、JSON 解析失败或顶层不是对象：`400 INVALID_JSON`。
- 成功响应：JSON（产物端点返回文件字节）。`202` 是异步受理，**不是完成**。
- 请求体字段白名单：所有 JSON body 只接受契约字段；出现未知字段返回 `422 UNKNOWN_FIELD`（不是 `400 INVALID_JSON`）。详见 3.1。
- 错误响应统一为：

```json
{
  "error": {
    "code": "INVALID_CANDIDATE",
    "message": "candidate_index 超出范围，当前共 2 个候选。"
  }
}
```

| 状态码 | 错误码 | 含义 |
|---|---|---|
| `400` | `INVALID_JSON` | Content-Type、空 body、JSON 语法或顶层类型错误 |
| `401` | `TOKEN_REQUIRED` / `UNAUTHORIZED` | 启用 token 但未带凭据 |
| `403` | `INVALID_TOKEN` | token 不匹配 |
| `403` | `HOST_BLOCKED` | Host 校验失败 |
| `403` | `ORIGIN_BLOCKED` | mutation 请求的 `Origin` 与 `Host` 不同源 |
| `404` | `AGENT_NOT_FOUND` | `agent_id` 不存在或已被清理 |
| `404` | `ARTIFACT_NOT_READY` | 产物尚未生成或不在当前会话白名单内 |
| `404` | `ARTIFACT_NOT_FOUND` | 产物 `kind` 不是 `workbench` / `bom` / `report` |
| `404` | `OPENAPI_NOT_FOUND` | 服务项目根下的 `api/openapi.json` 缺失 |
| `409` | `AGENT_BUSY` | Agent 正在执行后台任务；等待 `busy=false` 后重试 |
| `413` | `BODY_TOO_LARGE` | JSON 请求体超过 32 KiB |
| `422` | `INVALID_INPUT` | `discoveries.input` 不是有效字符串或长度为 0 / 超长 |
| `422` | `UNKNOWN_FIELD` | JSON body 含契约外字段；各端点允许的字段见 3.1 |
| `422` | `INVALID_CANDIDATE` | 候选不存在、索引越界、`project_uuid` 不属于当前候选、两个字段同时提供或都未提供 |
| `422` | `NO_CANDIDATES` | 尚未发现候选就调用 selection |
| `422` | `INVALID_CONFIGURATION` | 配置字段类型/取值/长度错误，或一个字段都没有提供 |
| `422` | `INVALID_STATE` | 例如未完成发现就调用 executions |
| `422` | `SELECTION_REQUIRED` | 未通过 selection 明确选择就调用 executions |
| `422` | `INVALID_MESSAGE` | `messages.message` 不是字符串、为空或超长 |
| `503` | `SESSION_LIMIT_REACHED` | 会话数量达到上限且没有可回收的空闲会话 |

> `422` 的 `code` 以服务端实际返回为准；客户端会原样保留并输出，不会把它改写成笼统错误。

### 3.1 请求体字段白名单

所有 `POST` / `PATCH` 的 JSON body 都只接受契约字段；出现未知字段返回 `422 UNKNOWN_FIELD`。契约字段本身缺失、类型错误或取值非法时，仍按各操作返回对应的 `422`（如 `INVALID_INPUT`、`INVALID_CANDIDATE`、`INVALID_CONFIGURATION`、`INVALID_MESSAGE`）。`400 INVALID_JSON` 用于 Content-Type 不符、请求体为空或不是合法 JSON 对象的情况；未知字段单独返回 `422 UNKNOWN_FIELD`。

| 端点 | 允许字段 | 说明 |
|---|---|---|
| `POST /api/v1/agents` | 无 | 只允许 `{}`；任何字段都返回 `422 UNKNOWN_FIELD` |
| `POST .../discoveries` | `input` | 只允许 `input`；其他字段返回 `422 UNKNOWN_FIELD` |
| `POST .../selection` | `project_uuid`、`candidate_index` | 二选一；两个同时提供或都未提供返回 `422 INVALID_CANDIDATE`；其他字段返回 `422 UNKNOWN_FIELD` |
| `PATCH .../configuration` | `signature_text`、`preferred_side`、`keep_decorative` | 至少一项；其他字段返回 `422 UNKNOWN_FIELD` |
| `POST .../executions` | 无 | 只允许 `{}`；任何字段都返回 `422 UNKNOWN_FIELD` |
| `POST .../messages` | `message` | 只允许 `message`；其他字段返回 `422 UNKNOWN_FIELD` |
| `POST .../reset` | 无 | 只允许 `{}`；任何字段都返回 `422 UNKNOWN_FIELD` |

客户端在构造请求时只发送上述字段；测试对 create/execute/reset 的空对象、discover 的 `input`、selection 的单一字段、configuration 的三个字段、messages 的 `message` 均有校验。

## 4. 端点总览

| # | 方法 | 路径 | 请求体 | 成功状态 | 说明 |
|---|---|---|---|---|---|
| 1 | `GET` | `/api/v1/health` | — | `200` | 服务标识、版本、鉴权要求、能力列表 |
| 2 | `POST` | `/api/v1/agents` | `{}` | `201` | 创建 Agent，返回 snapshot |
| 3 | `POST` | `/api/v1/agents/{id}/discoveries` | `{"input":"..."}` | `202` | 发起发现（异步） |
| 4 | `POST` | `/api/v1/agents/{id}/selection` | `{"project_uuid":"..."}` 或 `{"candidate_index":0}` | `200` | 确认选择当前候选之一 |
| 5 | `PATCH` | `/api/v1/agents/{id}/configuration` | 至少一项：`signature_text` / `preferred_side` / `keep_decorative` | `200` | 修改签名/丝印配置 |
| 6 | `POST` | `/api/v1/agents/{id}/executions` | `{}` | `202` | 发起执行（异步；必须已确认选择） |
| 7 | `POST` | `/api/v1/agents/{id}/messages` | `{"message":"..."}` | `202` | 自然语言控制兼容入口 |
| 8 | `GET` | `/api/v1/agents/{id}` | — | `200` | 读取 snapshot；轮询入口 |
| 9 | `GET` | `/api/v1/agents/{id}/artifacts/{kind}` | — | `200` | 下载产物；`kind=workbench\|bom\|report` |
| 10 | `POST` | `/api/v1/agents/{id}/reset` | `{}` | `200` | 重置上下文，保留会话 |
| 11 | `GET` | `/api/v1/openapi.json` | — | `200` | 返回本仓库 `api/openapi.json` 的内容 |

## 5. 快照与状态机

创建、读取、选择、配置、重置以及 202 响应都返回同一种 snapshot。契约要求包含以下字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `session_id` | string | 原始会话 ID |
| `agent_id` | string | 与 `session_id` 同值；后续 URL 使用它 |
| `api_version` | string | 固定 `"v1"` |
| `state` | string | 生命周期状态，见下表 |
| `busy` | boolean | 是否有后台任务；轮询到 `false` 才表示当前异步步骤结束 |
| `selection_confirmed` | boolean | 是否已明确选择当前候选 |
| `candidates` | array | 当前候选项目卡；`selection` 只接受这里的项目 |
| `config` | object | 签名/丝印配置与 `pick_index` |
| `report` | object \| null | 公开执行报告；尚未生成为 `null` |
| `artifacts` | object \| null | 产物相对 URL；未生成为 `null` |
| `error` | string \| null | 最近错误说明 |
| `created_at` / `updated_at` | string | UTC ISO 8601 时间戳 |
| `allowed_actions` | string[] | 服务端按当前状态计算的可执行动作，例如 `discover`、`reset`、`select`、`configure`、`execute`、`artifacts` |
| `control` | object | 六个控制端点相对 URL：`discover_url`、`select_url`、`configure_url`、`execute_url`、`messages_url`、`status_url` |

当前实现还包含 `messages`、`seed`、`search`（现有兼容字段）；OpenAPI 中已列出，客户端不依赖它们完成控制流程。

**状态机**（以实际服务端快照为准）：

| 状态 | 含义 |
|---|---|
| `idle` | 新建或 reset 后 |
| `discovering` | 发现任务执行中（通常 `busy=true`） |
| `awaiting_choice` | 发现完成，有候选待选择 |
| `ready` | 已明确选择，待执行 |
| `running` | 执行任务执行中（通常 `busy=true`） |
| `completed` | 执行成功，产物就绪 |
| `error` | 最近一次发现或执行失败，原因在 `error` |

**`config` 字段**：

| 字段 | 类型 | 约束 |
|---|---|---|
| `signature_text` | string | 1..48 个字符（服务端过滤控制字符） |
| `preferred_side` | string | `"top"` 或 `"bottom"`；实际落面以几何求解和报告为准 |
| `keep_decorative` | boolean | 是否保留纯装饰丝印 |
| `pick_index` | integer | 当前选中的 0 起候选索引；`PATCH configuration` **不会改变**它 |
| `selected_number` | integer | 现有前端兼容字段，`pick_index + 1` |

**候选对象**：至少含 `index`（0 起）与 `project_uuid`；其余为现有项目卡字段（`name`、`author`、`license`、`url`、`completeness_score` 等）。`selection` 的 `project_uuid` 必须属于当前 `candidates`，`candidate_index` 必须落在当前数组范围内。

**产物 URL**：

```json
{
  "artifacts": {
    "workbench_url": "/api/v1/agents/<id>/artifacts/workbench",
    "bom_url": "/api/v1/agents/<id>/artifacts/bom",
    "report_url": "/api/v1/agents/<id>/artifacts/report"
  }
}
```

## 6. 异步语义与轮询

1. `POST .../discoveries`、`POST .../executions`、`POST .../messages` 返回 `202`。这只说明请求已受理；**不要把 202 当完成**。202 响应通常已是一个 snapshot，其中 `busy=true`（例如 `state=discovering` 或 `state=running`）。
2. 轮询 `GET /api/v1/agents/{id}`，建议间隔 0.5–1 秒，直到 `busy=false`；服务端忙时，发现/选择/配置/执行/重置/消息会返回 `409 AGENT_BUSY`，等待后重试。
3. 发现完成后：检查 `state`。若 `state=error`，读取 `error` 并按失败处理；成功时通常 `state=awaiting_choice` 且 `candidates` 非空。
4. 执行运行中：继续轮询，直到 `busy=false` 且 `state` 进入终态。`state=completed` 才是成功；`state=error` 是失败，即使 202 响应里曾出现过看似完成的内容也不要采信。
5. 超时策略：客户端默认单次请求 `--timeout 30` 秒，单次异步等待总预算 `--poll-timeout 600` 秒，轮询间隔 `--poll-interval 1` 秒。若只显式给了 `--timeout` 而未给 `--poll-timeout`，每个异步等待阶段的预算会采用 `--timeout` 的值（便于用一个参数收紧单次请求和每个异步等待阶段的超时）；两者都显式给出时以 `--poll-timeout` 为准。超时返回非零退出码（见第 8.4 节）。

发现会清空旧候选、旧选择与旧报告，并把 `pick_index` 重置为 0。`selection` 成功会设置 `selection_confirmed=true` 与 `state=ready`。`executions` 每次都会在会话的专属目录下生成新的运行目录，不覆盖旧报告。`reset` 重置发现/选择/配置/报告、保留会话 ID，消息历史与运行计数保留，状态回到 `idle`。

## 7. PowerShell `Invoke-RestMethod` 完整示例

以下脚本在 Windows PowerShell 5.1 与 PowerShell 7 下均可按原样运行（把 `$Base` 改成实际地址；token 为空时不会发送鉴权头）。JSON 通过 UTF-8 字节发送，避免中文被错误编码。若把脚本保存为 `.ps1` 并用 Windows PowerShell 5.1 运行，请保存为 UTF-8 with BOM（脚本含中文）；直接粘贴到控制台不受此限制。`-ErrorAction Stop` 让 API 错误进入 `catch`，便于保留服务端错误码。

```powershell
$Base = "http://127.0.0.1:8765"
$AuthHeaders = @{}
if ($env:FIRSTBOARD_API_TOKEN) {
    $AuthHeaders["X-FirstBoard-Token"] = $env:FIRSTBOARD_API_TOKEN
}

function Invoke-FbJson {
    param(
        [Parameter(Mandatory = $true)][string]$Method,
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Json
    )
    $body = [System.Text.Encoding]::UTF8.GetBytes($Json)
    Invoke-RestMethod -Method $Method -Uri "$Base$Path" -Headers $AuthHeaders `
        -ContentType "application/json; charset=utf-8" -Body $body -ErrorAction Stop
}

function Wait-FbAgent {
    param(
        [Parameter(Mandatory = $true)][string]$AgentId,
        [int]$TimeoutSeconds = 600,
        [switch]$Terminal
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $snap = Invoke-RestMethod -Uri "$Base/api/v1/agents/$AgentId" -Headers $AuthHeaders -ErrorAction Stop
        if (-not $snap.busy) {
            if ($Terminal) {
                if ($snap.state -in @("completed", "error")) { return $snap }
            }
            else {
                return $snap
            }
        }
        Start-Sleep -Milliseconds 800
    }
    throw "等待 Agent $AgentId 超时（${TimeoutSeconds}s）。"
}

# 1) health
$health = Invoke-RestMethod -Uri "$Base/api/v1/health" -Headers $AuthHeaders -ErrorAction Stop
Write-Host "service=$($health.service) token_required=$($health.authentication.required)"

# 2) create
$agent = Invoke-FbJson -Method Post -Path "/api/v1/agents" -Json "{}"
$agentId = $agent.agent_id
Write-Host "agent_id=$agentId"

# 3) discover（202 仅代表受理）
$discoverBody = @{
    input = "HoloCubic 透明小电视：透明小方块里有个太空人转圈显示天气"
} | ConvertTo-Json -Compress
$null = Invoke-FbJson -Method Post -Path "/api/v1/agents/$agentId/discoveries" -Json $discoverBody
$found = Wait-FbAgent -AgentId $agentId
if ($found.state -eq "error") { throw "发现失败：$($found.error)" }
if (-not $found.candidates -or $found.candidates.Count -eq 0) { throw "没有候选方案。" }

# 4) select（0 起索引；也可发送 {"project_uuid":"..."}）
$selectBody = @{ candidate_index = 0 } | ConvertTo-Json -Compress
$selected = Invoke-FbJson -Method Post -Path "/api/v1/agents/$agentId/selection" -Json $selectBody
if (-not $selected.selection_confirmed) { throw "selection 未确认。" }

# 5) configure（至少一个字段；保持 pick_index 不变）
$configBody = @{
    signature_text  = "Holo @FirstBoard"
    preferred_side  = "bottom"
    keep_decorative = $false
} | ConvertTo-Json -Compress
$null = Invoke-FbJson -Method Patch -Path "/api/v1/agents/$agentId/configuration" -Json $configBody

# 6) execute（202 仅代表受理）
$null = Invoke-FbJson -Method Post -Path "/api/v1/agents/$agentId/executions" -Json "{}"
$final = Wait-FbAgent -AgentId $agentId -Terminal
if ($final.state -ne "completed") { throw "执行失败：$($final.error)" }

# 7) 下载三个产物
$outDir = Join-Path (Get-Location) "firstboard_artifacts"
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
foreach ($kind in @("workbench", "bom", "report")) {
    $target = Join-Path $outDir "${agentId}.${kind}"
    Invoke-WebRequest -Uri "$Base/api/v1/agents/$agentId/artifacts/$kind" `
        -Headers $AuthHeaders -OutFile $target -ErrorAction Stop
    Write-Host "saved $target"
}

# 8) 可选：自然语言消息、重置
$null = Invoke-FbJson -Method Post -Path "/api/v1/agents/$agentId/messages" `
    -Json (@{ message = "状态" } | ConvertTo-Json -Compress)
$reset = Invoke-FbJson -Method Post -Path "/api/v1/agents/$agentId/reset" -Json "{}"
Write-Host "after reset: $($reset.state)"
```

自然语言选择/配置：拆成独立消息；开始生成使用结构化 executions。每条消息只表达一个动作。

```powershell
# 1) 选择候选（自然语言，单独一条消息）
Invoke-FbJson -Method Post -Path "/api/v1/agents/$agentId/messages" `
  -Json (@{ message = "选第 2 个" } | ConvertTo-Json -Compress)

# 2) 修改签名（自然语言，单独一条消息）
Invoke-FbJson -Method Post -Path "/api/v1/agents/$agentId/messages" `
  -Json (@{ message = "签名改成 My First PCB" } | ConvertTo-Json -Compress)

# 3) 开始生成：使用结构化 executions；202 后继续轮询 GET
Invoke-FbJson -Method Post -Path "/api/v1/agents/$agentId/executions" -Json "{}"
```

消息可能触发异步发现或执行；收到 202 后继续用 `GET /api/v1/agents/$agentId` 轮询 `busy` 和 `state`。上面的选择/配置消息通常很快完成；若返回快照显示 `busy=true`，先等 `busy=false` 再发下一条。

错误处理（保留服务端真实错误码）：

```powershell
try {
    Invoke-FbJson -Method Post -Path "/api/v1/agents/$agentId/executions" -Json "{}"
}
catch {
    $detail = $_.ErrorDetails.Message
    if ($detail) { Write-Host $detail } else { Write-Host $_.Exception.Message }
    throw
}
```

### 7.1 PowerShell `curl.exe` 示例

> `curl` 在 Windows PowerShell 中是 `Invoke-WebRequest` 的别名；要使用真正的 curl，请写 `curl.exe`。Windows PowerShell 5.1 向原生程序传递含双引号的 JSON 参数时容易丢引号；含中文或复杂 JSON 时，推荐上面的 `Invoke-RestMethod`，或把 JSON 以 UTF-8（无 BOM）写入文件后用 `--data-binary "@file"`。无 token 时 `$AuthArgs` 为空数组，不会发送空 token 头。

```powershell
$Base = "http://127.0.0.1:8765"
$AuthArgs = @()
if ($env:FIRSTBOARD_API_TOKEN) {
    $AuthArgs = @("-H", "X-FirstBoard-Token: $($env:FIRSTBOARD_API_TOKEN)")
}

# health
curl.exe -sS @AuthArgs "$Base/api/v1/health"

# create
$agent = ((curl.exe -sS -X POST -H "Content-Type: application/json" `
    @AuthArgs --data-raw "{}" "$Base/api/v1/agents") -join "`n") | ConvertFrom-Json
$agentId = $agent.agent_id

# discover：把 UTF-8 无 BOM 的 JSON 写入文件再发送，最稳
$discoverJson = @{ input = "HoloCubic 透明小电视：透明小方块里有个太空人转圈显示天气" } |
    ConvertTo-Json -Compress
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $PWD "discover.json"), $discoverJson, $utf8NoBom)
curl.exe -sS -X POST -H "Content-Type: application/json" @AuthArgs `
    --data-binary "@discover.json" "$Base/api/v1/agents/$agentId/discoveries"

# 轮询发现：等待 busy=false
do {
    Start-Sleep -Milliseconds 800
    $snap = ((curl.exe -sS @AuthArgs "$Base/api/v1/agents/$agentId") -join "`n") | ConvertFrom-Json
} while ($snap.busy)
if ($snap.state -eq "error") { throw "发现失败：$($snap.error)" }

# 选择（PowerShell 7 可直接单引号；5.1 请改用 UTF-8 文件 + --data-binary）
curl.exe -sS -X POST -H "Content-Type: application/json" @AuthArgs `
    --data-raw '{"candidate_index":0}' "$Base/api/v1/agents/$agentId/selection"

# 配置（PATCH）
curl.exe -sS -X PATCH -H "Content-Type: application/json" @AuthArgs `
    --data-raw '{"signature_text":"Holo @FirstBoard"}' "$Base/api/v1/agents/$agentId/configuration"

# 执行并轮询到终态
curl.exe -sS -X POST -H "Content-Type: application/json" @AuthArgs `
    --data-raw "{}" "$Base/api/v1/agents/$agentId/executions"
do {
    Start-Sleep -Milliseconds 800
    $snap = ((curl.exe -sS @AuthArgs "$Base/api/v1/agents/$agentId") -join "`n") | ConvertFrom-Json
} while ($snap.busy -or ($snap.state -notin @("completed", "error")))
if ($snap.state -eq "error") { throw "执行失败：$($snap.error)" }

# 下载产物
curl.exe -sS @AuthArgs -o workbench.html "$Base/api/v1/agents/$agentId/artifacts/workbench"
curl.exe -sS @AuthArgs -o bom.csv "$Base/api/v1/agents/$agentId/artifacts/bom"
curl.exe -sS @AuthArgs -o report.json "$Base/api/v1/agents/$agentId/artifacts/report"

# 重置
curl.exe -sS -X POST -H "Content-Type: application/json" @AuthArgs `
    --data-raw "{}" "$Base/api/v1/agents/$agentId/reset"
```

## 8. Python 客户端（纯标准库）

```powershell
& 'D:\Software\Miniconda\python.exe' D:\AI\firstboard\scripts\firstboard_api_client.py --help
```

### 8.1 全局参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--base-url URL` | `http://127.0.0.1:8765` | 服务根地址；可写在子命令前或后 |
| `--token TOKEN` | 读取 `FIRSTBOARD_API_TOKEN` | 只发送请求头，不在输出中打印；`--token ""` 可显式清空环境值 |
| `--timeout SECONDS` | `30` | 单次 HTTP 请求超时；显式指定且未给 `--poll-timeout` 时，异步等待预算也采用该值 |
| `--poll-timeout SECONDS` | `600` | 一次异步等待的总预算；显式给出时优先于 `--timeout` 派生的等待预算 |
| `--poll-interval SECONDS` | `1` | 轮询间隔 |

`--base-url` 解析失败（例如不完整 IPv6）时，客户端输出结构化 `usage` 错误（退出码 2），不打印 traceback；快照产物 URL 解析失败则为 `protocol` 错误（退出码 1）。

### 8.2 子命令

| 子命令 | 示例 | 输出 |
|---|---|---|
| `health` | `... health` | health JSON |
| `create` | `... create` | 201 snapshot；取 `agent_id` |
| `discover` | `... discover <AGENT_ID> --input "HoloCubic 透明小电视"` | 默认轮询到 `busy=false` 并输出最终 snapshot；`--no-wait` 输出 202 受理包装 |
| `select` | `... select <AGENT_ID> --candidate-index 0` 或 `--project-uuid <UUID>` | 200 snapshot |
| `configure` | `... configure <AGENT_ID> --signature-text "Holo @FirstBoard" --preferred-side bottom --hide-decorative` | 200 snapshot |
| `execute` | `... execute <AGENT_ID>` | 默认轮询到终态并输出 snapshot；`--no-wait` 输出 202 受理包装 |
| `status` | `... status <AGENT_ID>` | snapshot |
| `artifacts` | `... artifacts <AGENT_ID> --output-dir .\artifacts` | 下载证据 JSON（路径、字节数、SHA-256） |
| `reset` | `... reset <AGENT_ID>` | 200 snapshot |
| `demo` | `... demo --output-dir .\demo` | 全流程证据 JSON |

`discover` / `execute` 带 `--no-wait` 时输出：

```json
{
  "accepted": true,
  "status": 202,
  "agent_id": "agent-id",
  "snapshot": { "...": "202 返回的快照，可能 busy=true" }
}
```

`artifacts` 选项：

- 省略 `--kind`：下载全部三个产物到 `--output-dir`（默认当前目录）。
- `--kind workbench|bom|report`：只下载一种；可再加 `--output <FILE>` 指定单文件路径。
- 文件命名优先使用响应 `Content-Disposition` 中的 `filename`（经 basename 清洗）；否则使用 `<agent_id>_<kind>.<html|csv|json>`。
- 下载前会先 GET 一次 snapshot，以便复用 `snapshot.artifacts` 中的相对 URL；产物未就绪时保留 `404 ARTIFACT_NOT_READY`。

### 8.3 `demo` 子命令

```powershell
# 默认：HoloCubic 描述、候选 0、签名 "Holo @FirstBoard"、输出到 firstboard_demo_artifacts
& 'D:\Software\Miniconda\python.exe' D:\AI\firstboard\scripts\firstboard_api_client.py `
  --base-url http://127.0.0.1:8765 `
  --token $env:FIRSTBOARD_API_TOKEN `
  --poll-timeout 900 --poll-interval 1 `
  demo --output-dir .\firstboard_demo_artifacts

# 覆盖输入、候选、签名、丝印面与装饰策略
& 'D:\Software\Miniconda\python.exe' D:\AI\firstboard\scripts\firstboard_api_client.py `
  demo `
  --input "透明小方块里有个太空人转圈显示天气的 HoloCubic 桌面小电视" `
  --candidate-index 1 `
  --signature-text "My HoloCubic" `
  --preferred-side bottom `
  --hide-decorative `
  --output-dir .\custom_demo
```

`demo` 固定执行：

`create → discover(指定 input) → 轮询候选 → select(candidate-index，默认 0) → configure(signature_text，可选 side/decorative) → execute → 轮询到 completed → 下载 3 个产物 → 输出证据 JSON`。

- 默认 input 是 HoloCubic 描述（`DEFAULT_DEMO_INPUT`），`--input` 可覆盖。
- 默认只向配置接口发送 `signature_text`；`--preferred-side`、`--keep-decorative`/`--hide-decorative` 仅在显式传入时加入 PATCH。
- 202 不作为完成证据：discover 和 execute 步骤的 `polls` 来自后续 GET 轮询。
- 最终 `state=error`、API 错误、网络错误、轮询超时都会以非零退出码结束。
- 失败时 stderr 仍为 JSON，并带上 `agent_id` 与已执行的 `steps`，便于定位。

成功证据示例（节选）：

```json
{
  "ok": true,
  "api_version": "v1",
  "base_url": "http://127.0.0.1:8765",
  "agent_id": "4f0c...",
  "session_id": "4f0c...",
  "input": "HoloCubic 透明小电视：...",
  "candidate_index": 0,
  "selected_candidate": {
    "index": 0,
    "project_uuid": "project-uuid",
    "name": "HoloCubic ..."
  },
  "selection_confirmed": true,
  "config": {
    "signature_text": "Holo @FirstBoard",
    "preferred_side": "top",
    "keep_decorative": true,
    "pick_index": 0,
    "selected_number": 1
  },
  "final": {
    "state": "completed",
    "busy": false,
    "error": null
  },
  "artifacts": {
    "workbench": {
      "kind": "workbench",
      "status": 200,
      "url": "/api/v1/agents/4f0c.../artifacts/workbench",
      "path": "D:\\AI\\firstboard\\firstboard_demo_artifacts\\4f0c..._workbench.html",
      "filename": "4f0c..._workbench.html",
      "bytes": 463474,
      "sha256": "...",
      "content_type": "text/html; charset=utf-8"
    },
    "bom": { "...": "同样结构" },
    "report": { "...": "同样结构" }
  },
  "output_dir": "D:\\AI\\firstboard\\firstboard_demo_artifacts",
  "steps": [
    { "step": "create", "method": "POST", "path": "/api/v1/agents", "status": 201 },
    { "step": "discover", "method": "POST", "status": 202, "polls": 3, "state": "awaiting_choice", "candidates": 3 },
    { "step": "select", "method": "POST", "status": 200, "selection_confirmed": true },
    { "step": "configure", "method": "PATCH", "status": 200, "fields": ["signature_text"] },
    { "step": "execute", "method": "POST", "status": 202, "polls": 8, "state": "completed" },
    { "step": "artifacts", "method": "GET", "statuses": { "workbench": 200, "bom": 200, "report": 200 } }
  ]
}
```

失败示例：

```json
{
  "ok": false,
  "error": {
    "kind": "api",
    "code": "AGENT_BUSY",
    "message": "Agent 正在执行其他任务，请轮询到 busy=false 后再操作。",
    "status": 409,
    "method": "POST",
    "path": "/api/v1/agents/<id>/executions"
  },
  "agent_id": "<id>",
  "steps": [ "...已执行步骤..." ]
}
```

`error.kind` 取值为 `api`、`network`、`timeout`、`agent`、`protocol`、`io`、`usage`。API 错误保留真实 `status` 与 `code`。

### 8.4 退出码与输出流

| 退出码 | 含义 |
|---|---|
| `0` | 成功 |
| `1` | API 错误、Agent 终态为 `error`、协议校验失败、产物/IO 错误 |
| `2` | 用法错误（参数缺失/冲突、非法数值等） |
| `3` | 超时（请求超时 `REQUEST_TIMEOUT`、轮询超时 `POLL_TIMEOUT`） |
| `4` | 网络错误（连接失败、DNS、连接被重置、3xx 重定向被拦截 `REDIRECT_BLOCKED`） |

- 成功结果（JSON）写 **stdout**；失败结构（JSON）写 **stderr**。这样管道中可直接解析成功结果，同时错误仍可机读。
- `--no-wait` 的 202 包装中 `accepted=true` 只表示受理，不代表完成。
- 客户端不会输出 token；错误消息中的 token 片段会被替换成 `***`。
- 重定向：客户端使用禁止自动重定向的 opener；带有效 Location 的重定向响应（301/302/303/307/308）转为网络错误 `REDIRECT_BLOCKED`（退出码 4），错误 JSON 的 `status` 与 `location` 给出跳转信息；Location 缺失或协议异常时作为普通 API 错误返回。两种情况下都不会向 Location 发起第二跳。JSON 接口与 artifacts 下载共用同一传输层，因此跨源目标不会收到 `X-FirstBoard-Token` 或 `Authorization`。其他 3xx（如 304）不会被自动跟随，作为普通 API 错误返回。

### 8.5 客户端库调用（包括 messages）

CLI 子命令按交付清单提供；需要直接调用自然语言消息接口时，可使用同一模块的 `FirstBoardClient`。多个动作请拆成独立消息，或改用结构化接口：

```python
import os
import sys

sys.path.insert(0, r"D:\AI\firstboard\scripts")
from firstboard_api_client import FirstBoardClient

client = FirstBoardClient(
    base_url="http://127.0.0.1:8765",
    token=os.environ.get("FIRSTBOARD_API_TOKEN", ""),
)
# 自然语言：选择和改签名分别发送独立消息
status, snapshot = client.message("AGENT_ID", "选第 2 个")
status, snapshot = client.message("AGENT_ID", "签名改成 My First PCB")
# 开始生成：使用结构化 executions；202 后轮询 client.get_agent(...)
status, snapshot = client.execute("AGENT_ID")
print(status, snapshot["state"] if snapshot else None)
```

其他可用方法：`health()`、`create_agent()`、`discover()`、`select()`、`configure()`、`execute()`、`get_agent()`、`wait_for_discovery()`、`wait_for_execution()`、`fetch_artifact()`、`reset()`。

## 9. OpenAPI 3.1 契约

- 仓库文件：[api/openapi.json](../api/openapi.json)
- 在线获取：

```powershell
Invoke-RestMethod -Uri "$Base/api/v1/openapi.json" -Headers $AuthHeaders | ConvertTo-Json -Depth 20
```

- 该端点直接返回仓库文件内容（启用 token 时需带 token）；文件缺失时返回 `404 OPENAPI_NOT_FOUND`。
- 文档覆盖：11 个路径/方法、请求体（`additionalProperties: false`，未知字段对应 `422 UNKNOWN_FIELD`）与成功响应、统一错误结构、安全 scheme（`X-FirstBoard-Token` 与 `Authorization: Bearer`）、异步轮询语义、快照/配置/产物结构、`422`/`409`/`404` 等错误响应。
- 根 `security` 同时包含 `{}` 分支，表示本地无 token 模式允许匿名访问；启用 token 时由服务端按鉴权要求强制校验。
- mutation（`POST`/`PATCH`）的 403 响应为 `ForbiddenMutation`，包含 `ORIGIN_BLOCKED`；GET 的 403 仍为 `INVALID_TOKEN` / `HOST_BLOCKED`。
- 该端点从服务确定的项目根读取 `api/openapi.json` 并直接返回。

## 10. 能力边界

- **只做本机生成与读取**：本 API 编排“发现候选 → 明确选择 → 配置 → 执行 → 读取 3D 工作台/BOM/报告”。不自动写入嘉立创EDA工程，不触发 EDA 原生 DRC，不自动下单、支付或提交打样。
- **执行是本地流水线**：`executions` 生成工作台 HTML、BOM CSV、报告 JSON 和签名后的工程副本到当前会话独立目录；不会访问在线 EDA 写入接口，也不会调用 `easyeda-bridge` 的写入/下单方法。
- **DRC/几何预检仅供参考**：本地签名几何检查不等于嘉立创EDA 原生 DRC，也不构成可制造性保证。
- **产物按不可信内容处理**：工作台 HTML 是可执行前端内容；请只在浏览器沙箱/现有 Web 前端 iframe 中打开，不要在服务端执行其脚本。产物可能引用外部图片或项目页链接，下载前核对来源。
- **会话在内存中**：服务重启后会话消失；执行由单 worker 串行处理，耗时任务请用轮询并设置合理超时。会话数量有上限，达到上限时创建接口可能返回 `503 SESSION_LIMIT_REACHED`。
- **结构化接口优先**：自动化流程建议使用 `discoveries` / `selection` / `configuration` / `executions`；`messages` 是兼容入口，解析规则更宽松，且同样会修改会话状态。
- **鉴权仅保护访问，能力边界不变**：token 不会写入文档、日志或客户端输出；远程暴露需要显式 `--allow-remote` 与 token。客户端只对同源 URL 附带 token，对与 `base_url` 不同源的快照产物 URL 报协议错误，并禁用自动重定向（跨源 Location 不会收到凭据）。公开演示时请使用占位 token 与本地地址。

## 11. 验证

客户端离线测试（常规 HTTP mock 传输层；跨源重定向用例使用本机回环临时 mock 服务，不访问外网、不启动真实 FirstBoard 服务）：

```powershell
& 'D:\Software\Miniconda\python.exe' -m unittest tests.test_agent_api_client -v
```

OpenAPI 结构自检（Python 标准库）：

```powershell
& 'D:\Software\Miniconda\python.exe' -c "import json; d=json.load(open('api/openapi.json', encoding='utf-8')); print(d['openapi'], len(d['paths']), len(d['components']['schemas']))"
```

在真实服务已启动时（由主线程或使用者自行执行）：

```powershell
& 'D:\Software\Miniconda\python.exe' scripts\firstboard_api_client.py --base-url http://127.0.0.1:8765 health
```
