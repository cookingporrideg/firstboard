# 嘉立创EDA专业版在线 Bridge 真机联调记录

> 日期：2026-12-27　|　客户端：V4.1.117　|　运行模式：**半离线**　|　结果：连接、真实读取、真实写入、原生 DRC 均已执行

## 模式结论

本次使用**半离线模式**，客户端顶部真实显示 `V4.1.117 | 半离线`。该模式下工程和库保存在本地，同时可以使用在线系统库，适合扩展安装、登录和本地 Bridge 联调。纯离线不是本次首选；如果扩展已提前安装且只操作本地工程，Bridge 本身不依赖公网，但本次未对纯离线模式作通过声明。

## 环境与连接

- 桌面端：`D:\Software\lceda-pro\lceda-pro.exe`，V4.1.117。
- Bridge：`node D:\AITools\skills\easyeda-api\scripts\bridge-server.mjs`，端口 `49620`。
- 扩展：官方 `Run API Gateway v1.0.9-ws-latest`，来源 <https://ext.lceda.cn/item/oshwhub/run-api-gateway>。
- 握手：`service=easyeda-bridge`、`edaConnected=true`、1 个活动 EDA 窗口。
- 窗口 ID：`7dcfadda-e820-4401-9a95-4de00042bc26`。
- 客户端顶部出现 `API Gateway` 菜单，扩展加载状态由真实 UI 与 Bridge 双重确认。

## 真机执行过程

1. 启动 Bridge 和桌面客户端，连接扩展。
2. 通过 `dmt_Team.getAllTeamsInfo()` 与 `dmt_Project.getAllProjectsUuid(teamUuid)` 找到客户端本地示例，不操作用户个人工程。
3. 通过 `dmt_Project.openProject(uuid)` 打开 **示例工程_快速入门**。
4. 通过 `dmt_EditorControl.openDocument(pcbUuid)` 打开 **波形变换电路 / PCB**。
5. 真实读取：33 个元件、19 个字符串、289 个层定义；板框约 80.25 × 60.25 mm。
6. 调用 `eda.pcb_Drc.check(true,true,false)`：签名前 `drcPassed=false`，如实记录教学示例已有 DRC 项。
7. 调用 `eda.pcb_PrimitiveString.create(...)` 在顶层丝印写入 `FB Bridge 2026`。
8. 再调用原生 DRC：仍返回 `false`，不伪造成“全板通过”。
9. 重新读取全部字符串：数量从 19 增至 20，新图元内容、坐标和层完全一致。

## 关键证据

| 项目 | 真实结果 |
|---|---|
| 工程 UUID | `85ffd37c694cc4713042439f9a87101e16ed6629178d72ccecbe31c2956a3f00` |
| PCB UUID | `b2f4d387989c4c63ac68533b05f0eee3` |
| 文档类型 | `documentType=3`（V4.1 真机 DTO） |
| 签名 | `FB Bridge 2026` |
| 新图元 ID | `77787288f31e47fe` |
| 层 / 坐标 | 顶层丝印 `layer=3`，`(1600,-130) mil` |
| 原生 DRC | 签名前 false；签名后 false |
| 保存 / 下单 / 支付 | 均未调用 |

原始证据：`output/online_bridge/evidence.json`；截图：`output/online_bridge/easyeda_bridge_v4_20261227.png`。示例工程保持打开，未调用保存 API；可通过撤销或关闭不保存去除测试签名。

## 真机发现并修复的兼容问题

旧 `EasyEDABridgeGenerator` 只接受 `doc.type === "PCB"`，而 V4.1 真机返回 `documentType: 3`。现统一兼容：

```javascript
doc && (doc.type === "PCB" || doc.documentType === 3)
```

修复后，原 `build_inspect_project_js()` 已在同一真机重新执行成功；`tests/test_stage3_4.py` 增加对应回归断言。Mock 联调与本次真实桌面联调分开记录，不相互替代。
