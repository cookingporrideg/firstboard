# FirstBoard CLI 与多轮指令参考

以下命令均在 `D:\AI\firstboard` 下执行。**v1.3 起优先使用原生 Rust**；Python `firstboard.py` 仅作 v1.2 参考实现。CLI 每次 `run` 都是一次独立执行；需要在同一会话里反复改候选、签名或面时，改用 [WEB_API.md](WEB_API.md) 描述的 Web 模式。

## 0. Rust 主命令

```powershell
$fb = 'D:\AI\firstboard\scripts\cargo-rust.ps1'
powershell -NoProfile -ExecutionPolicy Bypass -File $fb test --workspace
powershell -NoProfile -ExecutionPolicy Bypass -File $fb run -p firstboard-cli -- doctor
powershell -NoProfile -ExecutionPolicy Bypass -File $fb run -p firstboard-cli -- run --input '<链接或外观描述>' --signature '<签名>'
powershell -NoProfile -ExecutionPolicy Bypass -File $fb run -p firstboard-cli -- run --project-file '<工程路径>' --signature '<签名>'
powershell -NoProfile -ExecutionPolicy Bypass -File $fb run -p firstboard-cli -- web --open
```

`firstboard-core` 负责识别、OSHWHub 与 QQ，`firstboard-eda` 负责工程解析/几何/导出，`firstboard-cli` 负责 CLI、Agent 和 Axum Web。真实联网测试使用 `test -p firstboard-core --test online -- --ignored --nocapture`。发布使用 `build --release -p firstboard-cli`。

## 1. Python 参考实现环境自检

```powershell
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py doctor
```

`doctor` 输出 Python、Node.js、FFmpeg、嘉立创EDA 检测路径、模型后端和 EDA Bridge 状态。命令正常执行时退出码为 0，但这只表示自检完成，不代表模型、Node.js 或 Bridge 全部在线；以对应行的实际输出为准。

## 2. `run` 命令

```powershell
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  (--input "<链接/分享文本/外观描述/本地视频>" | --project-file "<工程路径>") `
  --signature "<签名>" `
  [--side top|bottom] [--hide-decorative] [--pick <0起的序号>] `
  [--output-dir "<输出根目录>"] [--open]
```

`--input` 与 `--project-file` 必须恰好提供一个；同时给出或都不给出都会抛出参数错误。

### 2.1 联网发现模式

```powershell
# B 站视频链接
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  --input "https://www.bilibili.com/video/BV1VP4y1x7A3" `
  --signature "1st PCB @小林"

# 模糊外观描述
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  --input "刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，不知道叫啥" `
  --signature "Holo @FirstBoard" --hide-decorative

# 本地视频
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  --input "D:\AI\firstboard\samples\<video>.mp4" `
  --signature "My First PCB" --side bottom

# 指定候选序号（--pick 从 0 开始，--pick 1 即候选列表第 2 个）
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  --input "赛博朋克磁悬浮沙漏辉光摆件" `
  --signature "Cyber @2026" --pick 1
```

`--input` 可接受 B 站视频链接/短链、微信公众号文章链接、抖音分享文本、本地视频 `.mp4/.mov/.mkv/.avi/.webm` 或纯外观描述。抖音文本和纯描述只做本地清洗/推理；后续仍会访问立创开源广场检索和下载工程。

`--pick` 是首选候选的 0 起序号。CLI 默认 `strict_pick=false`：首选工程没有公开可解析图元或下载附件时，会顺延其他候选或补充检索标准版工程；最终以报告里的 `stage2_oshwhub.selected_project` 为准，不能仅凭 `--pick` 断言命中了第几个。Web 会话固定 `strict_pick=true`：选中工程无可用图元时执行失败并让用户重选，绝不顺延或替换成其他工程。

### 2.2 本地工程模式（离线优先）

```powershell
# 官方 .eprj3 示例目录
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  --project-file "D:\AI\firstboard\samples\eprj3_official_demo" `
  --signature "EPRJ3 @JLC"

# 其他支持格式：.epro2 压缩包、.epcb2 文件、立创开源广场/标准版 JSON
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py run `
  --project-file "D:\AI\firstboard\samples\eprj3_official_demo.epro2" `
  --signature "My First PCB" --output-dir "D:\AI\firstboard\output\my_run"
```

本地工程模式不要求外网；模型和 Bridge 的本机探测仍可能发生，失败时会按实际情况降级或记为离线。源文件不被覆盖，结果写到输出目录。

### 2.3 参数表

| 参数 | 默认 | 说明 |
|---|---|---|
| `--input`, `-i` | 无 | 种草链接、分享文本、描述或本地视频路径。 |
| `--project-file`, `-p` | 无 | 本地 `.eprj3` 目录/索引、`.epro2`、`.epcb2` 或 JSON 工程。 |
| `--signature`, `-s` | `FirstBoard @小林` | 追加到 PCB 丝印安全区的纪念签名。 |
| `--side` | `top` | 首选落签面：`top` 或 `bottom`。它是首选，不是硬保证；密集板可能落到另一面，以报告 `signature.side` 为准。 |
| `--hide-decorative` | 关闭 | 请求隐藏纯装饰丝印，功能防呆丝印和作者署名始终保护。当前代码只在 OSHWHub/EasyEDA JSON 导出路径应用隐藏逻辑；`.eprj3/.epro2/.epcb2` 导出路径当前只追加签名记录，需检查实际产物。 |
| `--pick` | `0` | 候选首选序号（0 起）。CLI 默认（`strict_pick=false`）下首选不可解析时可能顺延；Web 固定 `strict_pick=true`，失败后由用户重选，不替换。 |
| `--output-dir`, `-o` | `D:\AI\firstboard\output` | 输出产物根目录。 |
| `--open` | 关闭 | 成功后用默认浏览器打开生成的 3D 工作台。 |

## 3. Web 子命令

```powershell
# 默认监听 127.0.0.1:8765，不自动打开浏览器
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py web --host 127.0.0.1 --port 8765

# 可选：启动后打开浏览器
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py web --host 127.0.0.1 --port 8765 --open

# 可选：端口 0 让系统自动分配
D:\Software\Miniconda\python.exe D:\AI\firstboard\firstboard.py web --host 127.0.0.1 --port 0
```

`--host` 默认 `127.0.0.1`，`--port` 默认 `8765`（`0` 表示自动分配），`--open` 默认关闭。只有显式传入 `--allow-remote` 才能绑定非回环地址；本 Skill 默认保持回环使用，不暴露本地端口。Web 执行固定 `strict_pick=true` 与 `require_safe_signature=false`：选中工程无图元会失败并要求重选，但本地签名几何预检只作参考，不阻断导出。Web 的 3D 工作台在受限 iframe/CSP 中运行，不会自动下单。完整契约、健康检查和会话轮询方式见 [WEB_API.md](WEB_API.md)。实际可用的参数以 `web --help` 为准。

## 4. 本次运行的产物

`run` 在 `<output-dir>/<run_slug>/` 下写入产物，并在终端打印路径。`<run_slug>` 由所选开源工程名或输入工程名推导；不要自行猜测，优先读取报告 `stage4_deliverables`。

| 产物 | 典型名称/形态 |
|---|---|
| 7 层 3D 工作台 | `<run_slug>_3d_workbench.html` |
| 立创商城 BOM CSV | `<run_slug>_bom_lcsc.csv` |
| 签名工程副本 | `<run_slug>_signed_eprj3/`、`<run_slug>_signed.epro2`、`<run_slug>_signed.epcb2` 或 `<run_slug>_signed.json`，取决于源格式 |
| 结构化报告 | `<run_slug>_e2e_report.json` |

原始工程只读，产物都是本次生成的副本。`stage4_deliverables.report_json` 在落盘前写入报告，报告通过临时文件原子替换写出；落盘 JSON 和返回对象都包含该字段。

## 5. 读取报告（如实汇报）

报告顶层结构：

- `agent`、`llm_backend`、`execution_policy`：`execution_policy` 记录本次 `strict_pick` 与 `require_safe_signature`。
- `stage1_seed`：发现模式存在，包含 `source_type`、识别名称、检索词、视觉标签等。
- `stage2_oshwhub`：发现模式存在，包含 `fallback_mode`、`fallback_notice`、`matched_query`、`candidate_count`、`selected_project`。`selected_project.qq_groups` 保存项目页真实 QQ 群链接/群号；只有群号时不生成邀请链接。本地工程模式为 `null`。
- `stage3_eda_audit`：包含 `source_format`、`source_path`、`project_name`、`author`、`dimensions_mm`、`copper_layers`、`counts`、`free_sample`、`soldering`、`silkscreen_summary`、`signature`。
- `stage4_deliverables`：包含 `run_dir`、`workbench_3d_html`、`lcsc_bom_csv`、`signed_project_path`、`off_board_reminders_count`、`lcsc_bom_portal`、`jlc_soldering_tool_menu`、`easyeda_bridge`、`report_json`。

汇报时必须区分这些口径：

1. **联网与模型**：`llm_backend` 为 `builtin_hardware_lexicon` 或带 `->fallback:builtin_hardware_lexicon` 时，只说明语义识别使用了内置规则。`stage2_oshwhub.fallback_mode=true` 时，候选是外观/玩法近似项目，不是 100% 同款；要原样带出 `fallback_notice` 的含义。
2. **候选完整性**：`stage2_oshwhub.selected_project` 是实际选中工程；`candidate_count` 是候选数量，不等于全部都可下载、可解析。CLI 默认可能顺延；Web 固定 `strict_pick=true`，不会替换选中工程，无图元时需用户重选。
3. **签名**：`stage3_eda_audit.signature` 的 `text`、`side`、`x_mm`、`y_mm`、`drc_passed`、`pad_collisions`、`via_collisions`、`silk_collisions`、`inside_board_outline` 是本地解析和几何检查结果。`signature.drc_passed` 不是嘉立创EDA 客户端在线 DRC 的结果。CLI 与 Web 默认均为 `require_safe_signature=false`，本地几何预检仅供参考，即使 `drc_passed=false` 也继续导出签名工程、3D 工作台和 BOM，并在报告中如实标记。
4. **免费券与焊接**：`free_sample`、`soldering` 是体检/建议，不替代嘉立创下单页的优惠券条件和结算价格。
5. **EDA Bridge**：`stage4_deliverables.easyeda_bridge` 中有 `bridge_running`、`eda_connected`、`port`、`message` 等状态。`bridge_running=true` 只表示 Bridge 服务在跑；只有 `eda_connected=true` 才能说已与 EDA 窗口连接。当前 `run` 只读取并记录 Bridge 状态，不据报告声称已经在线写入签名、执行 EDA DRC 或拉起下单。
6. **装饰丝印**：检查实际导出文件是否隐藏纯装饰项；参数已给出不自动等于所有格式都已生效。`silkscreen_summary` 中可核对分类计数。
7. **Web 隔离**：Web 的 3D 工作台通过 `artifacts` URL 在受限 iframe 中加载，sandbox 不含 `allow-same-origin`，响应 CSP 设 `connect-src 'none'` 与 `form-action 'none'`，不能连接会话 API 或 EDA Bridge；整套 Web 流程不会自动下单。

## 6. 离线降级路径

- 首选本地工程：`run --project-file ...`，配合已有 3D 工作台和 BOM。无需外部网络。
- 如果只有种草线索而网络/开源广场不可用：记录实际失败或候选不足；可改用用户手头的本地工程，或使用之前真实生成的产物。不要将规则推理结果、缓存或旧 HTML 说成本轮联网结果。
- 如果模型不可用：内置硬件规则仍可输出识别词；这不消除发现模式对立创开源广场的网络依赖。
- 如果 Bridge 离线：本地解析、签名副本、3D 工作台、BOM 和报告仍可生成；在线 Bridge 动作另按实际状态与 EDA 客户端执行结果汇报。

## 7. 多轮对话示例

多轮指令由 Web 会话处理；在 CLI 中，相同调整通过重新执行 `run` 并改参数完成。异步执行期间，每轮先等待本次消息处理结束（轮询 session），再发下一条；Web 在 `busy=true` 时收到的新消息只记录并提示等待，不会作为下一任务排队。

| 用户消息 | 语义 | CLI 对应做法 |
|---|---|---|
| `https://www.bilibili.com/video/BV...` 或一段外观描述 | 开始发现，不要求额外说“发现” | `run --input "..."` |
| `选第2个` | 选择候选展示顺序中的第 2 个 | `run --input "..." --pick 1` |
| `签名改成 My First PCB` | 更新签名文本 | 重新 `run ... --signature "My First PCB"` |
| `印背面` | 首选底层面 | 重新 `run ... --side bottom` |
| `印正面` | 首选顶层面 | 重新 `run ... --side top` |
| `隐藏装饰丝印` | 请求隐藏纯装饰丝印 | 重新 `run ... --hide-decorative` |
| `保留装饰丝印` | 恢复保留装饰丝印 | 重新 `run ...`（不加 `--hide-decorative`） |
| `开始生成` | 按当前选择/配置开始生成，异步执行 | 执行完整的 `run` |
| `重新生成` | 用当前配置再执行一次生成 | 再次执行 `run` |
| `状态` | 查询会话当前状态、消息、候选、报告或错误 | 重新读取 `-e2e_report.json`，或看终端摘要 |
| `重新开始` | 重新开始发现流程 | 不带旧结果地重新 `run --input ...` |

一轮典型 Web 对话：

```text
用户：刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气
助手：（发现并展示候选，等待用户选择）
用户：选第2个
助手：（更新选择）
用户：签名改成 My First PCB
用户：印背面
用户：保留装饰丝印
用户：开始生成
助手：（生成完成后汇报实际工程、实际签名面、DRC 结果与产物；未完成则说明）
用户：状态
用户：重新生成
用户：重新开始
```

注意：对话里“第 2 个”面向用户展示顺序；CLI 的 `--pick` 是 0 起，所以第二个对应 `--pick 1`。Web 的状态取值、候选/消息字段、报告 DTO 与产物地址见 [WEB_API.md](WEB_API.md)。Web 固定 `strict_pick=true`：选中的候选无可用图元时生成失败并保留重选机会，不会替换成其他工程；默认 `require_safe_signature=false`：本地几何预检只作参考，不阻断导出。签名的“背面/正面”是首选面，最终看 `report.signature.side`；“隐藏装饰”是否在所选格式生效也要看实际产物。仅修改签名、面或装饰设置不会自动产出新报告，需发送“重新生成”。
