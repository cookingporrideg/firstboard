# 一板成真 FirstBoard — 赛事立项申报书与目标验收表

> **参赛话题**：`#嘉立创EDA AI生态热身赛`  
> **文档用途**：官方报名立项审核、开源交付核验、现场演示与回归验收。  
> **项目目录**：`D:\AI\firstboard`  
> **主入口**：[firstboard.py](../firstboard.py)  
> **实现模块**：[src/ingest.py](../src/ingest.py)、[src/oshwhub.py](../src/oshwhub.py)、[src/eda_engine.py](../src/eda_engine.py)、[src/visualizer_3d.py](../src/visualizer_3d.py)、[src/eda_bridge.py](../src/eda_bridge.py)、[src/llm_adapter.py](../src/llm_adapter.py)  
> **测试入口**：[tests/test_stage1_2.py](../tests/test_stage1_2.py)、[tests/test_stage3_4.py](../tests/test_stage3_4.py)、[tests/test_e2e.py](../tests/test_e2e.py)

## 0. 一句话立项

> 刷到一条很酷的硬件视频，不知道它叫什么；看完想自己做一块，又怕买漏零件、看不懂焊接难度、签个名字还把板子弄短路。**FirstBoard 把「短视频种草」一路接成「可打开的 EDA 工程 + 可打样的 PCB + 可下单的 BOM + 可跟着焊的 3D 说明书」。**

本项目是一个面向零基础小白的硬件复刻启蒙 Agent：它先理解小白看到的「外观、光效、屏幕、互动玩法」，再到立创开源广场找到可复刻的真实开源工程，读取真实 `.eprj3` / `.epro2` / PCB 图元数据，完成免费打样券体检、手焊难度审计、丝印三分类保护和 PCB 安全落签，最终交付一个可交互的七层 3D 爆炸剖视工作台、立创商城标准 BOM 与 EasyEDA Pro Bridge 一键交付脚本。

---

## 1. 立项基本信息

| 项目 | 内容 |
|---|---|
| 项目名称 | **一板成真 FirstBoard —— 面向零基础小白的「短视频种草 → 人生第一块 PCB」硬件复刻启蒙 Agent** |
| 参赛赛道 | **AI Agent 赛道**（独立 Agent + CLI / EasyEDA Pro Bridge 协同） |
| 作品形态 | **Rust 原生 Agent + CLI / Axum Agent 控制 API + Web 多轮界面 + 独立 3D 工作台**，保留 EasyEDA Pro Bridge 协同 |
| 运行方式 | `target/release/firstboard.exe doctor` / `run ...` / `web --open`；外部程序通过 `/api/v1/agents` 控制 |
| 核心输入 | B 站视频链接、公众号文章、抖音分享口令、本地视频、纯文字外观描述，或本地 EDA 工程 |
| 核心输出 | 无损回写的签名工程、7 层 3D 工作台 HTML、立创商城 BOM CSV、结构化 `*_e2e_report.json` |
| 工程基线 | 嘉立创EDA专业版 V3/V4 `.eprj3` / `.epro2` / `.epcb2`，立创开源广场 PCB 图元 JSON |
| 开源交付核验 | 代码、样例工程、测试与产物均在项目内；同一输入可通过环境变量切换多家大模型复验 |

### 1.1 目标用户

- 刷抖音、B 站、公众号时被桌面小电视、HoloCubic、辉光钟、小智 AI、电子沙漏、磁悬浮摆件「种草」，但完全不知道作品名和搜索关键词的小白。
- 想拥有人生第一块自己打样的 PCB、想把名字印在板子上做纪念，但不了解 `0402`、`QFN`、`BGA`、`FPC 0.5mm` 到底难不难焊的学生、创作者和硬件爱好者。
- 已经拿到开源工程，却容易漏买分光棱镜、屏幕裸屏、3.7V 锂电池、3D 打印外壳、固件烧录器等「BOM 表之外」物料的初次复刻者。
- 想独立走完「找项目 → 看难度 → 签个名 → 领免费券 → 下单打板 → 买元件 → 收货焊接」全流程，但缺少一个从需求到交付的中文引导 Agent。

### 1.2 典型痛点与对应能力

| 小白原话 | 真实阻塞点 | FirstBoard 的回应 |
|---|---|---|
| 「这个透明方块里面有太空人，叫什么？」 | 不知道项目名，搜不到同款 | 从标题、简介、标签、封面与置顶评论提取语义；用内置硬件原型词典或 LLM 反推 `HoloCubic / 透明小电视` 等标准检索词 |
| 「视频里也没写叫啥，评论说去置顶找」 | 开源地址藏在评论区 | B 站公开接口抓取 UP 主置顶评论与高赞评论，正则提取 `oshwhub.com/<用户>/<工程>` 直达链接并优先直取 |
| 「0201 还是 0402？到底能不能手焊？」 | 看不懂封装与焊接难度 | 解析真实封装，识别 `0201/0402`、`BGA/CSP`、`QFN/DFN/LGA`、`0.5mm FPC`、`16P/24P Type-C`，给出「手焊友好 / 建议 SMT」结论 |
| 「板子焊好了，怎么还缺屏幕和棱镜？」 | `BOM` 只列板载元件，不含结构件、光学件、电池和固件 | 从开源正文、附件与 BOM 座子反推「板外必配防漏买」条目；输出到 HTML 提醒区 |
| 「我想在板子上签名字，但怕把电路弄短路」 | 不知道丝印层是否导电 | 七层剖视讲义说明丝印环氧油墨不导电；几何求解器在板框边界、挖槽、焊盘、过孔、已有丝印之间找无碰撞安全位 |
| 「我是小白，不想删掉 R1、U1、GND 这些标记」 | 不会区分功能丝印、作者署名和装饰文字 | 丝印三分类保护：功能防呆锁定、作者开源署名礼貌保留、纯装饰可选择是否隐藏 |
| 「我没买过板，怎么领券、怎么买齐？」 | 下单和配单链路分散 | 板框/层数判定免费券资格，导出 `*_bom_lcsc.csv`，并给出 `bom.szlcsc.com` 上传与 EDA 内 `placeComponentsOrder(true)` 路径 |
| 「换个大模型会不会整套不能用？」 | 供应商锁定 | 统一通过 `FIRSTBOARD_LLM_BASE_URL/API_KEY/MODEL` 接入 OpenAI 兼容接口，失败自动回退内置词典，几何与 EDA 能力不依赖模型 |

### 1.3 产品边界

- FirstBoard 不替代嘉立创EDA的完整原理图/PCB 编辑器，也不重建一个 EDA；它负责理解需求、检索项目、解析真实工程、做小白体检、生成可执行的交付动作。
- `placePcbOrder(true)` 与 `placeComponentsOrder(true)` 的行为是**拉起嘉立创EDA/下单页的交互式检查窗口**，不自动付款、不自动提交订单；最终优惠券、板厚、颜色、运费、数量和地址由用户在下单页确认。
- 离线模式下仍可完成真实工程解析、体检、签名字符串回写、3D 工作台和 BOM 导出；在线 Bridge 只在其可用时负责实时写入签名、调用 EDA DRC 和唤起下单窗口。
- 符号丝印只负责标识，不导电；安全落签解决的是「不布在焊盘/边界/已有丝印上」的可制造性问题，不替代最终 EDA DRC 与人工审核。

---

## 2. 总体架构与四步闭环

```text
种草输入
  │  B站链接 / 公众号 / 抖音口令 / 本地视频 / 模糊文字 / 本地工程
  ▼
Stage 1  内容理解（src/ingest.py + src/llm_adapter.py）
  │  HardwareSeed：inferred_project_name、search_queries、visual_tags、
  │  direct_oshwhub_urls、core_modules、confidence
  ▼
Stage 2  开源匹配（src/oshwhub.py）
  │  直达链接优先 → 精确检索 → 强匹配校验
  │  搜不到 100% 同款 → 按视觉/互动标签检索，最多 Top 3 高完整度近似作品
  │  同时提取：PCB/原理图 UUID、附件、BOM、板外配件、固件与外壳线索
  ▼
Stage 3  真实 EDA 工程处理（src/eda_engine.py）
  │  离线解析 .eprj3 / .epro2 / .epcb2 / OSHWHub JSON
  │  免费打样券体检 → 手焊难度审计 → 丝印三分类
  │  空白安全区求解 → 碰撞检查 → 追加签名记录 / 导出签名工程
  ▼
Stage 4  交付（src/visualizer_3d.py + src/eda_bridge.py）
  ├─ 7 层 3D 爆炸剖视工作台 HTML（零外部依赖、可离线打开）
  ├─ 立创商城 BOM CSV（UTF-8-SIG）
  ├─ EasyEDA Pro Bridge 可执行 JS（写入签名、DRC、拉下单）
  └─ *_e2e_report.json（每步结构化证据）
```

### 2.1 Stage 1：从「看到」到可检索的硬件特征

`ingest_hardware_seed()` 统一接收并归一化五类输入：

1. **B 站**：解析 `BV` 号、`av` 号、`b23.tv` 短链；通过公开 Web API 获取标题、简介、动态、UP 主、标签、封面、UP 主置顶评论与高赞评论，并抽取评论里的立创开源广场直链。
2. **微信公众号**：抓取 `og:title` / `og:description`、正文硬件关键段落与超链接；页面不可读时保留链接降级，不阻塞后续文字推理。
3. **抖音分享口令**：清洗「复制打开抖音…」等口令，保留描述文本与话题标签。
4. **本地视频**：在 FFmpeg 可用时按固定间隔抽取最多 3 张关键帧，和文字一起交给多模态模型。
5. **纯文字/外观描述**：直接进入语义推理。

推理层是「**模型可选、规则保底**」的双路径：

- 配置任意 OpenAI 兼容模型后，模型输出 `inferred_project_name`、`search_queries`、`visual_tags`、`visual_traits`、`core_modules`、`confidence`。
- 未配置模型、模型超时或返回 JSON 不合法时，自动回退到 `RuleBasedHardwareReasoner` 内置硬件原型词典。词典把小白能感知的特征（如「透明 + 方块 + 太空人 + 天气」）映射为标准项目词和视觉标签。
- 对于「磁悬浮 + 沙漏 + 辉光」这类多概念跨界幻想词，会先保留完整复合词尝试精确检索；若没有强匹配，再进入同外观近似推荐，避免拆词误判为「100% 同款」。

Stage 1 的关键结构字段：

```json
{
  "source_type": "bilibili | wechat | douyin | local_video | text",
  "inferred_project_name": "HoloCubic 透明小电视（分光棱镜桌面天气摆件）",
  "search_queries": ["HoloCubic", "透明小电视", "桌面小电视 ESP32"],
  "visual_tags": ["透明小电视", "桌面小电视", "太空人 天气时钟"],
  "direct_oshwhub_urls": ["https://oshwhub.com/EZIOPQR/nixie_clock_ultimate"],
  "is_compound_novel": false,
  "confidence": 0.96,
  "llm_backend": "builtin_hardware_lexicon"
}
```

### 2.2 Stage 2：优先真同款，搜不到就「像造型/像玩法」

`search_oshwhub()` 的检索顺序明确写出优先级：

1. **直达链接优先**：若 Stage 1 从简介/置顶评论抽取到立创开源广场工程 URL，先解析 UUID 并拉取真实详情。
2. **精确词检索**：按 `search_queries` 检索；对普通项目用结果详情评分，对跨界复合词启用强匹配校验（查询串整体命中，或去掉噪声后的英文词/中文二字词命中率 ≥ 65%），避免擦边结果误报。
3. **同外观/同玩法软兜底**：精确检索无强匹配时 `fallback_mode=true`，按 `visual_tags` 逐标签检索，过滤测试板、纯转接板、最小系统等非成品，按「PCB、原理图、BOM、固件/源码、文档完整度、社区热度」综合评分，最后按完整度降序给出最多 3 个候选，并给每个候选写 `similarity_reason`。
4. **板外配件提取**：从正文描述、附件类型和 BOM 括号/座子反推屏幕裸屏、分光棱镜、锂电池、3D 外壳、辉光管、轴体键帽、喇叭、磁铁、烧录工具等；既给出规格线索，也给出采购建议。
5. **真实工程落地**：附件有 `.epro2` 优先下载；标准版项目拉取 `pcb_uuids` 对应图元 `dataStr` 和完整 `boms`，组装本地 bundle JSON 交给 Stage 3。

匹配不是「把相似图片强行说成同款」。`fallback_mode` 会显式暴露，并在工作台和报告中写入近似原因。推荐标准是**小白看得见的外观、光效、屏幕、互动玩法**，而非底层原理图或芯片拓扑。

### 2.3 Stage 3：在真实工程上做小白体检与安全落签

`FirstBoardEDAEngine.load_project()` 统一完成：

- 板框外轮廓与内部挖槽还原；
- 铜层计数、焊盘、过孔、走线、覆铜、元件和丝印读取；
- 板框尺寸与免费打样券资格判定（`w <= 100.05mm`、`h <= 100.05mm`、铜层为 1 或 2）；
- 元件封装难度审计，输出 `beginner_friendly` 或 `smt_recommended`；
- 丝印分类与作者署名保护；
- 生成板外配件提醒。

落签并不只是「在角落写一行字」，而是几何求解：

- 候选字体大小依次尝试 `1.35 / 1.15 / 1.0 / 0.85 mm`；在极密/环形小板上还会追加一轮 `0.8mm` 字体、`0.25mm` 细网格的放宽搜索，所有候选均保持不低于 0.8mm 的可制造底线；允许横排/竖排，必要时从首选面换到另一面。
- 候选框的四角、中心和边界采样点必须在板框多边形内，并避开内部挖槽；默认板边留 0.75mm。
- 把该面的焊盘、过孔、已有丝印线和选中保留的丝印文字当作硬障碍，默认额外留 0.35mm 净空。
- 尽量不压在元件本体下方，优先让签名在焊完后仍然可见。
- 求解结果会报告 `drc_passed`、焊盘/过孔/丝印碰撞数、是否在板框内、是否满足 0.8mm 丝印可制造性。若极密小板没有合法空位，保留真实 DRC 结果并阻止在线自动下单分支，不伪造「通过」。

输出时：

- **Pro 工程**：复制原工程目录或 `.epro2` ZIP，对 PCB 的 `.epcb2` 追加一条新的 `ticket = 最大 ticket + 1` 的 `STRING` 记录，其他文件/记录原样保留。
- **标准版 JSON**：在原 `dataStr.shape` 后追加一条 `TEXT~L` 记录，保留原有图元；支持隐藏被分类为纯装饰的丝印，同时不触碰功能丝印与作者署名。

### 2.4 Stage 4：把所有交付放到一个可离线打开的工作台

生成 `*_3d_workbench.html` 与 `*_bom_lcsc.csv`：

- **七层剖视**：真实 SVG 图元渲染顶层丝印、顶层阻焊、顶层铜箔、FR-4 芯板、底层铜箔、底层阻焊、底层丝印；支持爆炸间距、旋转视角和单层聚焦。
- **小白体检卡**：免费券绿标/黄标、手焊难度、功能丝印/作者署名/装饰丝印统计、签名位置与碰撞结果。
- **交付区**：BOM 表格、`bom.szlcsc.com` 上传入口、连线按钮、`placePcbOrder` / `placeComponentsOrder` 触发按钮、焊接辅助工具指引、板外配件防漏买卡片和固件资料提示。
- **报告**：每个阶段写入 `*_e2e_report.json`，包括后端、检索结果、板卡指标、签名参数、产物路径和 Bridge 状态。

---

## 3. 嘉立创EDA CLI / Bridge API 与 `.eprj3` 工程实质接入

### 3.1 离线双格式解析与无损回写

真实接入不依赖「把图片/文本转成示意板」，而是解析真实嘉立创EDA工程和图元数据。核心实现位于 [src/eda_engine.py](../src/eda_engine.py)。

| 输入形态 | 识别与解析 | 数据单位/坐标 | 回写策略 |
|---|---|---|---|
| 嘉立创EDA专业版 V3/V4 `.eprj3`（解包目录或索引文件） | 读取 `.eprj3` 索引元数据，在 `pcb/*.epcb2` 中定位 PCB 日志，再解析 PCB 文档、元件、图层、图元和引用封装 | `mil`，`1 mil = 0.0254mm`；专业版 PCB 为 Y-up，解析后转为本地 mm 坐标 | 复制整个工程目录，仅向首个 `.epcb2` 追加字符串记录，原原理图/配置/其他文件不改 |
| `.epro2`（ZIP 工程包） | 遍历 ZIP，读取 `.epcb2` / `.epcb` 日志，形成解释后的文档 | 同上，`mil` / Y-up | 逐项拷贝 ZIP 成员，只改首个 `.epcb2` 的追加记录；保留未知文件和条目顺序 |
| `.epcb2` / `.epcb` 单文件 | 直接读取日志文档；支持独立封装、器件与 PCB 文档 | 同上 | 在文件末尾追加新记录，保留原有事件 |
| 立创开源广场 / EasyEDA 标准版 PCB JSON | 读取 `pcb_document.dataStr`、`result.dataStr` 或直接 `dataStr` 中的 `shape` / `layers` | 标准版画布单位 `10 mil = 0.254mm`，Y-down；解析后转为本地 mm 坐标 | 追加标准版 `TEXT~L` 字符串图元；在支持的 JSON 路径中可隐藏纯装饰项 |

**`.epcb2` 最终一致性日志的关键语义**（`_parse_epcb2_log_documents`）：

- `DOCHEAD` 开启一篇文档；其后每行 `头部 JSON || 正文 JSON |` 是一条记录。
- 同一文档内，同一 `(type, id)` 的记录保留 `ticket` 最大的一条；相同 `ticket` 时后出现的覆盖先出现的。
- 该记录最终正文为空，表示删除；含 `DELETE_DOC` 的文档被丢弃。
- 解析后按原始出现顺序恢复存活记录，因此跨版本日志里的历史记录不会被误当成当前图元。
- 追加签名时重新扫描文本中的最大 `ticket`，生成 `max + 1`，避免覆盖已有事件。

这里的「无损」指：**不重排、不重写原工程结构，不做“读取—重新生成整个工程”的高风险转换；只复制原件并追加一条目标记录。** 回写后的工程仍必须在嘉立创EDA中打开并执行生产前检查，这是交付验收的一部分；当前解析器不声称对所有未来版本和历史损坏文件自动修复。

### 3.2 在线 EasyEDA Pro Bridge（端口 49620–49629）

在线桥接实现位于 [src/eda_bridge.py](../src/eda_bridge.py)，可连接本地 `node bridge-server.mjs` 启动的桥接服务；客户端会扫描 `localhost:49620-49629`，用 `/health` 返回的 `service == "easyeda-bridge"` 握手，通过 `/eda-windows` 查询连接的桌面窗口，再向 `/execute` 提交 `async function(eda)` 可执行的 JS。

| EDA API | FirstBoard 调用场景 | 说明 |
|---|---|---|
| `eda.dmt_Project.getCurrentProjectInfo()` | 在线检查当前工程 | 防止在空工程或错误工程上写入 |
| `eda.pcb_Layer.getAllLayers()` | 读取当前 PCB 图层栈 | 在交付脚本和项目探查中使用 |
| `eda.pcb_PrimitiveString.create(...)` | 写入专属签名 | 使用 `1 mil` 坐标，顶层丝印层 3 / 底层丝印层 4；底层自动镜像；字体与线宽以 mil 传递 |
| `eda.pcb_Drc.check(true, true, false)` | 写入后执行 DRC | 返回布尔结果；只有 DRC 通过才继续拉起 PCB 下单 |
| `eda.pcb_ManufactureData.placePcbOrder(true)` | 一键拉取嘉立创 PCB 下单检查窗口 | 参数 `true` 表示交互式确认，不越过用户直接支付/提交 |
| `eda.pcb_ManufactureData.placeComponentsOrder(true)` | 一键拉取立创商城元器件配单 | 与 BOM CSV 上传路径互为补充 |

桥接离线时的行为是可验证的：

- `get_status()` 返回 `bridge_running=false`，`doctor` 打印离线指引；
- 工作台显示「未连接 Bridge」提示、复制脚本按钮和 30 秒开启步骤；
- 生成的 JS 仍保存于 HTML 与报告，用户可在 EDA 中手动执行；
- 离线解析、体检、签名、3D 工作台和 BOM 导出继续工作，不把在线桥接当成单点依赖。

本地默认桥接脚本路径为 `D:\AITools\skills\easyeda-api\scripts\bridge-server.mjs`（实现中可配置）；EDA 侧需要启用官方 `run-api-gateway` 扩展：`https://ext.lceda.cn/item/oshwhub/run-api-gateway`。工作台会实际 `fetch` 本机桥接端口并调用 `/execute`，不是只展示伪代码。

---

## 4. 量化目标验收表

### 4.1 评分口径

6 项核心目标权重合计 100%。每项按「目标值全部满足 = 1，未满足 = 0」做二元验收（如需部分完成，可在评审表内拆子项，但本表不预先自报满分）：

```text
加权完成度 = 0.15×P1 + 0.20×P2 + 0.20×P3 + 0.15×P4 + 0.15×P5 + 0.15×P6
```

赛事 AI 评审门槛为 **加权完成度 ≥ 80%**；本申报的目标基线为 **6/6 通过、加权 100%**。表中结果是**目标验收标准**，最终以对应命令、报告和 EDA 打开/DRC 记录为准。

### 4.2 目标验收表

| 编号 | 核心目标 | 权重 | 可核验指标（目标值） | 验证命令 / 产物 |
|---|---|---:|---|---|
| **G1** | 多源种草理解与语义反推 | **15%** | ① B 站固定样例 `BV1VP4y1x7A3` 的 `source_type=bilibili`，抓取到标题与 UP 主；② 该样例从 UP 主置顶评论提取出 `oshwhub.com/EZIOPQR/nixie_clock_ultimate`，并进入 `direct_oshwhub_urls`；③ 无项目名的「透明小方块 + 棱镜 + 太空人 + 天气」描述反推出 `HoloCubic` / `透明小电视`；④ 「磁悬浮 + 沙漏 + 辉光」被标记为复合冷门需求，`is_compound_novel=true` | `python firstboard.py run --input ...`；查看报告 `stage1_seed`；运行 [tests/test_stage1_2.py](../tests/test_stage1_2.py) |
| **G2** | 真同款匹配、视觉软兜底与防漏买 | **20%** | ① B 站辉光钟与 HoloCubic 两个正常案例 `fallback_mode=false`；② HoloCubic 选中项目名含 `HoloCubic` 或 `小电视`，`off_board_reminders_count ≥ 2` 且出现分光棱镜/屏幕类防漏买提示；③ 跨界幻想案例 `fallback_mode=true`，返回最多 Top 3 且每项含 `similarity_reason`；④ 明确提示「未找到 100% 同款」，不使用电路拓扑作为推荐主依据；⑤ 附件/固件/外壳线索被带入报告和 3D 工作台；⑥ 项目页明确给出的 QQ 邀请链接或群号进入 `qq_groups`、候选与报告，无链接时不得伪造 | 查看报告 `stage2_oshwhub`、`stage4_deliverables.off_board_reminders_count` 与 HTML 防漏买区（内部模型字段 `board.off_board_reminders`）；核对 `src/oshwhub.py` 检索日志与 [tests/test_stage1_2.py](../tests/test_stage1_2.py) |
| **G3** | 真实 EDA 离线工程解析与无损回写 | **20%** | ① 官方样例 `samples/eprj3_official_demo`（`.eprj3` 目录）与 `samples/eprj3_official_demo.epro2`（ZIP）都被识别并解析出 **37.47mm × 23.88mm、2 层、12 个元件**；② `.epro2` 的 `ticket` 最终一致性去重生效；③ 两份输入均生成签名工程，重解析后签名仍在、原工程文件仍可读；④ 输出路径为副本，不覆盖 `samples/` 原件 | `python firstboard.py run --project-file samples/eprj3_official_demo ...`；`... --project-file samples/eprj3_official_demo.epro2 ...`；运行 [tests/test_stage3_4.py](../tests/test_stage3_4.py) 中的解析/回写测试 |
| **G4** | 丝印三分类保护与签名几何参考 | **15%** | ① 官方样例的 12 处功能丝印全部标记为 `locked_functional`；② B 站辉光钟样例保留 `BY PQR` 为 `author_attribution`，功能丝印 23 处不被隐藏；③ 正常样本记录 `drc_passed`、碰撞计数与板框状态作为参考；④ 找不到理想签名位时如实返回 `drc_passed=false`，但仍导出签名副本、3D 和 BOM，不阻断复刻；⑤ `--hide-decorative` 不影响锁定功能丝印和作者署名 | 查看报告 `stage3_eda_audit.silkscreen_summary/signature`；运行 [tests/test_stage3_4.py](../tests/test_stage3_4.py) 的三分类与 DRC 测试；在线时核对 `eda.pcb_Drc.check(true, true, false)` |
| **G5** | 小白教育型 3D 交付与配单材料 | **15%** | ① 生成的 HTML 含 L1–L7 七个中文层名、专属签名、`bom.szlcsc.com` 入口和「焊接辅助工具」指引；② BOM CSV 为 UTF-8-SIG，含 `Comment/Designator/Footprint/LCSC Part #/Quantity/Manufacturer/Manufacturer Part/FirstBoard Soldering Advice`；③ 正常样例均能判定免费打样券资格，HoloCubic 样例为 43.91×39.00mm、2 层且符合；④ 3D 工作台离线打开可切换层、拖动爆炸间距、显示体检卡与提醒；⑤ 签名工程和 `*_e2e_report.json` 同目录可追溯 | 打开 `output/.../*_3d_workbench.html`；检查 `*_bom_lcsc.csv`；运行 [tests/test_e2e.py](../tests/test_e2e.py) 与 [tests/test_stage3_4.py](../tests/test_stage3_4.py) 的产物生成测试 |
| **G6** | CLI、Bridge 与多模型协同可复验 | **15%** | ① `python firstboard.py doctor` 正常退出并输出 Python、模型后端、EDA/Bridge 状态；② Bridge 在线时能完成工程/图层查询、写签名、DRC、`placePcbOrder(true)`、`placeComponentsOrder(true)` 的调用链；离线时可生成并可复制完整 JS；③ 使用同一个固定案例集，通过 3 个环境变量切换 DeepSeek、Qwen、GLM、Kimi、MiniMax、OpenAI、Gemini 和本地 LM Studio，逐家生成报告；④ 报告中的 `llm_backend` 指向实际配置的 OpenAI 兼容端点，不出现静默回退标记；⑤ API Key 不出现在报告和 HTML | `python firstboard.py doctor`；按第 6 节切换环境变量并运行四个固定案例；查看 `runtime/model_eval/<provider>/.../*_e2e_report.json` 和汇总 CSV |

### 4.3 目标值的一句话版本

- **G1**：看懂「视频里是什么」，并能把置顶评论里的开源链接直接接上。
- **G2**：找得到就找真同款；找不到就诚实说明，并按小白感知的视觉/玩法给出最多 Top 3。
- **G3**：吃的是真 `.eprj3` / `.epro2` / 图元 JSON，不是示意图；回写是副本追加，不是破坏式重画。
- **G4**：功能丝印与作者署名优先保护；签名几何预检只作参考，不阻断开源项目复刻与导出。
- **G5**：交付不是一份文字建议，而是可打开的 3D 工作台、可上传的 BOM 和可导入的工程。
- **G6**：模型可换、EDA 可离线、每步有结构化证据。

---

### 4.4 Agent API 控制验收（v1.4 工程补充）

- 稳定控制面：`/api/v1/agents`，覆盖创建、发现、按 UUID/序号选择、配置、执行、状态、消息、重置与产物下载。
- 机器可读契约：`api/openapi.json`（OpenAPI 3.1）与运行时 `GET /api/v1/openapi.json`。
- 可复现客户端：`scripts/firstboard_api_client.py demo`，不依赖第三方库，不操作浏览器 UI。
- 真实证据：3 个候选、按 UUID 选择、`API Control @FirstBoard`、执行 `completed`、3D/BOM/报告均 HTTP 200 且有 SHA256。
- 安全与真实性：token/Bearer、32KiB JSON、显式候选、忙时 409、202 必须轮询；不自动写 EDA 或下单。
- 详见 [Agent API 指南](AGENT_API.md) 与 [实测验收记录](AGENT_API_VALIDATION.md)。

---

## 5. 正常与异常场景测试案例矩阵

四个案例均以项目当前 CLI 为入口，输入、输出字段和验收判据可复现。建议统一写到 `output\acceptance\caseN`；重复运行时**不要覆盖已有证据目录**，以便保留每次模型/版本记录。

### 5.1 案例总览

| 案例 | 类型 | 输入 | 主要验证路径 | 核心验收 |
|---|---|---|---|---|
| **C1** | 正常 | 真实 B 站硬件 DIY 视频 `https://www.bilibili.com/video/BV1VP4y1x7A3` | B 站信息抓取 → 置顶评论直链提取 → 开源工程详情 → 真实 PCB → 签名 → 3D/BOM | 抓到标题/UP 主；直链进入 `direct_oshwhub_urls`；非 fallback；签名 DRC 0 碰撞 |
| **C2** | 无项目名 | 「刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，作者没写叫啥名字」 | 外观/互动标签反推 → `HoloCubic` 精准检索 → 板外配件提取 → 签名 | 命中 HoloCubic/透明小电视；提示分光棱镜/屏幕；`fallback_mode=false`；板外提醒 ≥ 2 |
| **C3** | 异常软兜底 | 「赛博朋克磁悬浮沙漏辉光摆件」 | 复合幻想词 → 强匹配失败 → 外观/玩法标签检索 → 高完整度近似 Top 3 | `fallback_mode=true`；最多 3 项；每项说明相似点；不得冒充同款或拿电路原理近似顶替 |
| **C4** | 专业版离线工程 | `samples/eprj3_official_demo` 与 `samples/eprj3_official_demo.epro2` | `.eprj3`/`.epro2` 日志解析 → 免费券核验 → 手焊难度 → 丝印保护 → 安全落签 → 副本回写 | 37.47×23.88mm、2 层、12 元件；12 处功能丝印锁定；签名 DRC 0 碰撞；回写文件可重解析 |

### 5.2 案例 1（正常）：真实 B 站硬件 DIY 视频

**复现命令**

```powershell
python firstboard.py run `
  --input "https://www.bilibili.com/video/BV1VP4y1x7A3" `
  --signature "1st Nixie @小林" `
  --output-dir "output\acceptance\case1"
```

**预期链路**

1. B 站公开 API 返回标题、UP 主、简介、标签、封面和评论。
2. 置顶评论里出现开源链接；`extract_oshwhub_urls()` 只接受 `oshwhub.com/<owner>/<project>` 形式，过滤 `explore/`、`search/`、`project/` 等保留入口。
3. 直达链接优先进入 Stage 2；工程详情返回 PCB UUID、附件、BOM 与正文。
4. Stage 3 解析真实板框和图元；测试签名在安全区落位。
5. 输出 HTML、CSV、签名 JSON 和报告。

**当前仓库可核对证据**

- 历史端到端报告：[基于Arduino_nano的辉光钟 e2e report](<../output/e2e_runs/基于Arduino_nano的辉光钟/基于Arduino_nano的辉光钟_e2e_report.json>)。
- `source_type=bilibili`，标题为「【diy】自制IN8-2辉光钟」，UP 主为 `EZIOpqr`。
- `top_comments` 捕获：`[UP主置顶] 项目地址：https://oshwhub.com/EZIOPQR/nixie_clock_ultimate`。
- `direct_oshwhub_urls` 包含该链接；`fallback_mode=false`，选中「基于Arduino nano的辉光钟」。
- 板框 79.0×28.0mm、2 层；免费券 badge 为绿色；手焊评级为新手友好。
- 丝印统计：功能锁定 23 处，作者署名 1 处（`BY PQR`），装饰 1 处；签名 `1st Nixie @小林` 位于顶层，字体 1.35mm，焊盘/过孔/丝印碰撞均为 0，`drc_passed=true`；板外提醒 4 条。

**补充语义反推样例**

同一测试集还使用 `BV1Rru4zrER5`（标题未直接给项目名）验证「标题/简介/标签 → 标准硬件词」链路；该样例应能反推「小智 AI」相关项目，而不是只在有开源直链时才工作。

**判据**

- `stage1_seed.source_type == "bilibili"` 且 `extracted_title` 非空；
- 对当前固定样例，`direct_oshwhub_urls` 含上述 URL；
- `stage2_oshwhub.fallback_mode == false` 且有选中工程；
- 报告的签名字段满足碰撞 0、板框内、`drc_passed=true`。

### 5.3 案例 2（无项目名）：纯外观模糊描述 → HoloCubic

**复现命令**

```powershell
python firstboard.py run `
  --input "刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，作者没写叫啥名字" `
  --signature "Holo @FirstBoard" `
  --hide-decorative `
  --output-dir "output\acceptance\case2"
```

**机制拆解**

- 「透明」「小方块/棱镜/屏幕」命中 HoloCubic 原型的造型组；
- 「太空人」「转圈」「天气」命中玩法/显示组；
- 两组共现后，内置词典给出 `HoloCubic 透明小电视（分光棱镜桌面天气摆件）` 和检索词（含 `HoloCubic`、`透明小电视`、`桌面小电视 ESP32`）；
- Stage 2 检索并选中真实 HoloCubic 开源工程；
- 工程正文/附件识别「光学分光棱镜（半透半反立方体棱镜）」「屏幕裸屏」等板外件；BOM 只含板载器件，不会假定这些外购件已在 BOM 中；
- 工作台同时给出免费券、手焊难度、签名和防漏买提醒。

**当前仓库可核对证据**

- 历史端到端报告：[HoloCubic e2e report](<../output/e2e_runs/HoloCubic_Pro_透明小电视_细节完善/HoloCubic_Pro_透明小电视_细节完善_e2e_report.json>)。
- `stage1_seed.inferred_project_name` 为「HoloCubic 透明小电视（分光棱镜桌面天气摆件）」，置信度 0.96。
- 选中「“HoloCubic_Pro（透明小电视）”细节完善」，`fallback_mode=false`、`matched_query=HoloCubic`。
- 板框 43.91×39.00mm、2 层，符合免费券；手焊审计识别到 `0201/0402` 微型阻容、`QFN`、`0.5mm FPC`、`16P Type-C` 等高难封装，给出 SMT 建议。
- 板外提醒 8 条，包含「光学分光棱镜（半透半反立方体棱镜）」及 25.4×25.4×25.4mm 的分光棱镜采购提示（详见该次生成的 `*_3d_workbench.html` 防漏买区；报告中的计数为 `off_board_reminders_count=8`）。
- 签名 `Holo @FirstBoard` 位于顶层、字体 1.15mm，焊盘/过孔/丝印碰撞均为 0，`drc_passed=true`。

**判据**

- `stage1_seed.search_queries` 或 `inferred_project_name` 含 `HoloCubic` / `透明小电视`；
- `fallback_mode=false`，选中工程名含 `HoloCubic` 或 `小电视`；
- `off_board_reminders_count ≥ 2`，至少一条与屏幕裸屏或分光棱镜相关；
- `--hide-decorative` 只作用于装饰丝印，功能防呆和作者署名仍在分类结果中。

### 5.4 案例 3（异常软兜底）：搜不到 100% 同款的跨界幻想描述

**复现命令**

```powershell
python firstboard.py run `
  --input "赛博朋克磁悬浮沙漏辉光摆件" `
  --signature "Cyber @2026" `
  --output-dir "output\acceptance\case3"
```

**为什么不应该硬找同款**

这个描述同时包含三种物理形态与互动逻辑：磁悬浮（反重力悬浮/无线供电）、沙漏（翻转/粒子流落）、辉光（真空管/暖橙数字）。它不等于某一个已经存在的 PCB 原理图。强行用电路词典匹配，只会产生「看起来相关、实际上做不出视频效果」的错误推荐。因此：

1. 先保留完整复合词在开源广场试搜；
2. 精确检索无强匹配后进入 `fallback_mode=true`，由 Stage 2 按视觉标签拆分检索；
3. 候选按视觉/互动维度轮询，再按完整度排序，最多给 3 个，不足则如实返回可用项，不凑数；
4. 每个候选写明「像在哪里」：透明/棱镜/屏、粒子掉落、悬浮旋转、暖橙辉光、RGB 律动等；
5. 不把「电路原理相似」当作推荐理由；不把近似项目标成「同款」。

**当前仓库可核对证据**

- 历史端到端报告：[开源磁悬浮 8H3K32S2 e2e report](<../output/e2e_runs/开源磁悬浮8H3K32S2_-8592_d60-d50/开源磁悬浮8H3K32S2_-8592_d60-d50_e2e_report.json>)。
- `stage1_seed.is_compound_novel=true`，识别名保留「赛博朋克磁悬浮沙漏辉光摆件」；
- 视觉标签为「辉光钟、电子沙漏、磁悬浮灯、RGB 辉光、LED 点阵 摆件、无线供电 灯光」；
- Stage 2 报告 `fallback_mode=true`，`candidate_count=3`，首选项为「开源磁悬浮8H3K32S2 -8592 d60-d50」；
- `fallback_notice` 明确写了「暂未找到 100% 完全同款的现成工程，按视觉外观与互动玩法精选 Top 3」；
- 该候选板解析为 98.55×98.34mm、2 层、55 颗元件、24 组 BOM，免费券判定为符合；签名 `Cyber @2026` 位于顶层、字体 1.35mm，焊盘/过孔/丝印碰撞均为 0，`drc_passed=true`。

**异常边界**

- 该案例的验收重点是**软兜底行为的诚实性和相似理由**，不是要求 3 个候选都实现同一个幻想功能。
- 若近似候选板卡是极小高密度板，即使经过 `0.8mm` 细网格的放宽搜索仍找不到无碰撞签名空位，报告中会得到 `drc_passed=false`。此时仍生成签名副本、3D 工作台和 BOM，预检状态只作参考，不影响 C3 对视觉检索的判定；当前版本不做更细致的 DRC 处理，也不把状态改成 true。
- `tests/test_stage1_2.py` 的检索级断言以「`fallback_mode=true` 且返回 3 个候选」为固定样例判据；若平台候选数量本身不足，报告应记录真实数量，不伪造第 3 条。

### 5.5 案例 4（专业版离线工程）：官方 `.eprj3` / `.epro2`

**复现命令**

```powershell
python firstboard.py run `
  --project-file "samples\eprj3_official_demo" `
  --signature "EPRJ3 @JLC" `
  --output-dir "output\acceptance\case4-eprj3"

python firstboard.py run `
  --project-file "samples\eprj3_official_demo.epro2" `
  --signature "EPRO2 @JLC" `
  --output-dir "output\acceptance\case4-epro2"
```

**预期结果（本地只读复算基准）**

| 指标 | `.eprj3` 目录 | `.epro2` ZIP |
|---|---:|---:|
| 解析格式 | `eprj3` | `epro2` |
| 板框尺寸 | 37.47 × 23.88 mm | 37.47 × 23.88 mm |
| 铜层数 | 2 | 2 |
| 元件数 | 12 | 12 |
| BOM 分组 | 3 | 3 |
| 符合免费打样券 | 是 | 是 |
| 手焊难度 | 建议 SMT（含 0201/0402 微小封装） | 建议 SMT |
| 可见丝印 | 12 处功能锁定 | 12 处功能锁定 |
| 作者署名/装饰丝印 | 0 / 0 | 0 / 0 |
| 签名示例/位置 | `EPRJ3 @JLC` 顶层 (7.34, 2.873)mm | `EPRO2 @JLC` 顶层 (7.34, 2.873)mm |
| 签名 DRC | 焊盘/过孔/丝印碰撞均为 0，板框内，通过 | 同左 |

**回写与验证**

- `.eprj3` 输出为目录副本，内部 `pcb/*.epcb2` 追加签名记录，其他文件保持原样。
- `.epro2` 输出为 ZIP 副本，只修改其中第一个 `.epcb2`，其他 ZIP 条目逐项拷贝。
- 再次用 `FirstBoardEDAEngine.load_project()` 读取输出，应仍能识别尺寸、层数、元件和签名；随后在嘉立创EDA专业版中打开导出工程，切换到 PCB 图页，人工执行一次 DRC 和制造预览。
- 该样例没有作者署名丝印，所以作者计数为 0；作者署名保护由案例 1 的 `BY PQR` 与 Stage 3/4 单测共同验证。

---

## 6. 多模型厂商兼容性验证规范

### 6.1 配置入口与调用边界

`LLMAdapter` 只从三个主环境变量读取配置，模型供应商不进入核心几何算法：

| 环境变量 | 作用 | 示例 |
|---|---|---|
| `FIRSTBOARD_LLM_BASE_URL` | OpenAI 兼容 API 根地址 | `https://api.deepseek.com/v1` |
| `FIRSTBOARD_LLM_API_KEY` | 该供应商的 API Key | 本地 LM Studio 可填 `EMPTY` |
| `FIRSTBOARD_LLM_MODEL` | 该供应商的模型 ID | `deepseek-chat` |

可选 `FIRSTBOARD_LLM_TIMEOUT` 控制超时，默认 25 秒。适配器仅在 Stage 1 的「种子理解」中调用模型；Stage 3 的几何求解、丝印保护、DRC 和 Stage 4 的 3D/BOM 生成都是确定性的本地逻辑。这样换模型不会改变真实 PCB 的结构安全性。

配置后，`doctor` 和报告中的后端字段会显示实际端点；如调用失败，报告会带有 `->fallback:builtin_hardware_lexicon` 标记。**做兼容性验收时，这种回退不算模型通过。**

### 6.2 目标厂商与示例配置

入口为示例，模型 ID 和 API 入口可能随厂商调整，以各自控制台的 OpenAI 兼容文档为准；验收记录应写明实际使用的 `BASE_URL`、模型 ID 和日期。

| 供应商 | `FIRSTBOARD_LLM_BASE_URL` 示例 | 模型 ID 示例 | 说明 |
|---|---|---|---|
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` | OpenAI 兼容对话接口 |
| Qwen（通义千问） | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` | 使用百炼兼容模式地址 |
| GLM（智谱） | `https://open.bigmodel.cn/api/paas/v4` | `glm-4-flash` | 使用开放平台 v4 接口 |
| Kimi（月之暗面） | `https://api.moonshot.cn/v1` | `moonshot-v1-8k` | OpenAI 兼容接口 |
| MiniMax | `https://api.minimaxi.com/v1` | `MiniMax-Text-01` | 以控制台当前兼容端点为准 |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` | 标准 OpenAI 接口 |
| Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.0-flash` | 使用 Gemini 的 OpenAI 兼容入口 |
| 本地 LM Studio | `http://127.0.0.1:1234/v1` | `<本机已加载模型 ID>` | 无需外部 Key；回环地址绕过系统代理 |

也可不设置环境变量，让适配器自动探测 LM Studio（`127.0.0.1:1234/v1`）或 Ollama（`127.0.0.1:11434/v1`）。内网探针只在本机回环执行。

### 6.3 同一组测试案例的切换命令

在 PowerShell 控制台中逐家示例（不要把真实 Key 写入仓库或截图）：

```powershell
$env:FIRSTBOARD_LLM_BASE_URL = "https://api.deepseek.com/v1"
$env:FIRSTBOARD_LLM_API_KEY  = "<YOUR_API_KEY>"
$env:FIRSTBOARD_LLM_MODEL    = "deepseek-chat"

python firstboard.py doctor

$Out = "runtime\model_eval\deepseek"

python firstboard.py run --input "https://www.bilibili.com/video/BV1VP4y1x7A3" --signature "MultiModel @2026" --output-dir "$Out\case1"
python firstboard.py run --input "刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，作者没写叫啥名字" --signature "MultiModel @2026" --hide-decorative --output-dir "$Out\case2"
python firstboard.py run --input "赛博朋克磁悬浮沙漏辉光摆件" --signature "MultiModel @2026" --output-dir "$Out\case3"
python firstboard.py run --project-file "samples\eprj3_official_demo" --signature "MultiModel @2026" --output-dir "$Out\case4"
```

切换下一家时，重复覆盖三个环境变量和 `$Out`；每次使用独立输出目录。若要验证本地模型：

```powershell
$env:FIRSTBOARD_LLM_BASE_URL = "http://127.0.0.1:1234/v1"
$env:FIRSTBOARD_LLM_API_KEY  = "EMPTY"
$env:FIRSTBOARD_LLM_MODEL    = "<本机已加载的模型 ID>"
python firstboard.py doctor
```

**固定变量**：四组输入文本、四个签名（统一为 `MultiModel @2026` 也可以）、是否 `--hide-decorative`、运行日期、项目版本。每次只换模型端点与输出目录，避免把输入差异误判为模型差异。

### 6.4 运行证据采集

每个案例结束后读取报告，至少记录以下字段：

```powershell
Get-ChildItem "runtime\model_eval" -Recurse -Filter "*_e2e_report.json" |
  ForEach-Object {
    $r = Get-Content $_.FullName -Raw | ConvertFrom-Json
    [pscustomobject]@{
      Report          = $_.FullName
      LLMBackend      = $r.llm_backend
      SourceType      = $r.stage1_seed.source_type
      InferredName    = $r.stage1_seed.inferred_project_name
      FallbackMode    = $r.stage2_oshwhub.fallback_mode
      CandidateCount  = $r.stage2_oshwhub.candidate_count
      SelectedProject = $r.stage2_oshwhub.selected_project.name
      DimsMM          = ($r.stage3_eda_audit.dimensions_mm -join "x")
      SignatureDRC    = $r.stage3_eda_audit.signature.drc_passed
      HTML            = $r.stage4_deliverables.workbench_3d_html
      BOM             = $r.stage4_deliverables.lcsc_bom_csv
    }
  } | Export-Csv "runtime\model_eval\summary.csv" -NoTypeInformation -Encoding UTF8
```

建议在 `runtime/model_eval/<provider>/<case>/` 归档：

1. 该案例的 `*_e2e_report.json`；
2. 控制台输出或日志（重点保留 `llm_backend` 与异常栈）；
3. 如果模型改变了 Stage 1 结果，原样保留其 `search_queries` / `visual_tags`，不要手工改回规则词；
4. 如有图片或多模态覆盖，记录实际模型是否支持图片、是否走了纯文本回退；
5. 报告内的路径和 URL 足以定位 HTML、BOM、签名工程；无需把 API Key、完整请求头或供应商控制台截图放进归档。

### 6.5 模型兼容性的通过/失败判据

| 判据 | 通过 | 失败或需重试 |
|---|---|---|
| 端点识别 | `doctor` 的模型后端为 `openai_compat:<MODEL>@<BASE_URL>`（本地为 `local_openai_compat:...`） | 仍为 `builtin_hardware_lexicon` |
| 调用是否成功 | 报告 `llm_backend` 等于配置后端，无 `->fallback` | 含 `->fallback:builtin_hardware_lexicon` |
| 语义结构 | Stage 1 至少有非空 `inferred_project_name`、`search_queries`、`visual_tags` | JSON 解析失败、字段为空、模型超时 |
| C1 | B 站标题与置顶直链仍被提取，Stage 2 非 fallback | API Key 或 B 站接口异常；与模型无关，应记环境问题 |
| C2 | `HoloCubic` / `透明小电视` 被反推，Stage 2 命中；板外提醒 ≥ 2 | 推断为无关项目；需要记录该模型的失败并对比规则兜底 |
| C3 | 明确进入 fallback，最多 3 个近似候选且带相似理由 | 把幻想描述判成单一已有同款，或推荐纯驱动板 |
| C4 | 工程离线解析结果不依赖模型，仍为 37.47×23.88mm、2 层、12 元件、签名 DRC 0 碰撞 | 不应因模型变化而变化；若变化说明把模型错误接进了几何链路 |
| 证据完整性 | 四个案例均有报告/产物，环境与模型 ID 可追溯 | 缺报告、缺产物或 Key 泄漏 |

**最终可接受基线**：8 个目标后端逐一运行同一组案例，至少每家的 C1–C4 都生成可定位报告；C2/C3 的检索语义与 C4 的几何结果达到上表判据；所有成功运行均记录实际模型名称、链路和是否为回退。某供应商临时限流、余额不足或接口变更时，记录为「环境失败/待复测」，不用修改输入或手工覆盖报告伪装通过。

---

## 7. 开源交付与现场验收清单

### 7.1 一次完整运行应存在的产物

以一次成功 run 的 `run_dir` 为根：

- `*_3d_workbench.html`：七层 3D 爆炸展示、体检、BOM、Bridge 按钮、防漏买提醒。
- `*_bom_lcsc.csv`：立创商城 BOM 上传表（UTF-8-SIG，Excel 中文不乱码）。
- `*_signed_eprj3/`、`*_signed.epro2`、`*_signed.epcb2` 或 `*_signed.json`：对应输入格式的签名副本。
- `*_e2e_report.json`：所有阶段的证据，含最终产物路径。

### 7.2 推荐复验顺序

```powershell
python firstboard.py doctor
python firstboard.py run --input "https://www.bilibili.com/video/BV1VP4y1x7A3" --signature "1st Nixie @小林" --output-dir "output\acceptance\case1"
python firstboard.py run --input "刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，作者没写叫啥名字" --signature "Holo @FirstBoard" --hide-decorative --output-dir "output\acceptance\case2"
python firstboard.py run --input "赛博朋克磁悬浮沙漏辉光摆件" --signature "Cyber @2026" --output-dir "output\acceptance\case3"
python firstboard.py run --project-file "samples\eprj3_official_demo" --signature "EPRJ3 @JLC" --output-dir "output\acceptance\case4-eprj3"
```

然后按需运行：

```powershell
python -B tests\test_stage1_2.py
python -B tests\test_stage3_4.py
python -B tests\test_e2e.py
```

测试中的联网案例取决于 B 站、立创开源广场和立创EDA公开接口当时是否可达；离线样例测试与本地静态产物不依赖公网。测试与正式验收应保留各自输出目录；不要把历史报告当作本次运行结果。

### 7.3 当前已明确的边界与风险

1. **平台接口会变**：B 站公开接口、立创开源广场字段、`dataStr` 结构和易变接口状态可能调整；Stage 1/2 已做降级，但降级时结果会减少，验收报告应如实展示。
2. **抖音只解析分享文案**：当前链路提取口令中的描述与话题标签，不下载抖音视频、不绕过平台风控，也不对抖音视频做自动语音识别；没有文字描述时，推荐结果取决于口令携带的文字。
3. **公众号页面可能不可读**：抓取失败时降级为链接文本，不阻塞后续关键词语义推理；这不是登录态抓取方案。
4. **标准版 JSON 与专业版日志能力不同**：Pro 工程使用 `ticket` 追加记录，标准版使用 `TEXT~L` 追加图元；标准版的可编辑能力仍受 EDA 自身导入行为约束。最终以在嘉立创EDA中打开、DRC 和制造预览为准。
5. **在线 Bridge 依赖本地桌面环境**：需要 Node 桥接服务、EDA 桌面端和 `run-api-gateway` 扩展都在运行；桥接不可用时仍能生成脚本，但不能声称已经实时写入了工程。
6. **免费打样券是活动权益**：项目的判定线是 `≤ 100×100mm` 且 `1~2` 层；具体每月券数、颜色、板厚、运费和活动期限以嘉立创下单页当时规则为准。
7. **近似推荐不是同款承诺**：Stage 2 明确用 `fallback_mode` 和 `fallback_notice` 标注近似，不承诺近似工程具备原视频相同的结构、固件或效果。
8. **没有自动支付与自动提交**：`placePcbOrder(true)` / `placeComponentsOrder(true)` 只唤起交互式页面；用户确认后才会成为真实订单。

### 7.4 立项目标达成声明

FirstBoard 的目标不是「再做一个聊天框」，而是把小白从「我想做这个」带到「工程能打开、板能打样、料能买齐、板能焊成」。本申报以真实工程解析、可复验的 CLI、离线可打开的 3D 工作台、可选择的模型后端和四类可复现案例为交付核心，并接受上述 6 项加权目标的逐项核验。  
