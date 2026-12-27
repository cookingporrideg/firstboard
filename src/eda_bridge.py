"""
FirstBoard (一板成真) — EasyEDA Pro Online Bridge Client & JS Payload Engine
=============================================================================
Connects to the EasyEDA WebSocket/HTTP Bridge Server (ports 49620-49629,
compatible with `D:\\AITools\\skills\\easyeda-api\\scripts\\bridge-server.mjs`)
to drive a running 嘉立创EDA专业版 (EasyEDA) desktop client:

- Auto-discovers active bridge port and verifies `service == "easyeda-bridge"`
- Queries opened project & layer stackup (`dmt_Project`, `pcb_Layer`)
- Places safe user silkscreen signature (`pcb_PrimitiveString.create`) + runs DRC (`pcb_Drc.check`)
- Pulls native PCB / Component / SMT ordering (`pcb_ManufactureData.placePcbOrder`, `placeComponentsOrder`)
- Exports standard BOM (`pcb_ManufactureData.getBomFile`)
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

PORT_START = 49620
PORT_END = 49629
SERVICE_ID = "easyeda-bridge"

# PCB coordinate unit in EasyEDA Pro API: 1 unit = 1 mil (1 mm = 39.37007874 mil)
MM_TO_MIL = 1000.0 / 25.4
MIL_TO_MM = 25.4 / 1000.0

# EasyEDA Pro EPCB_LayerId constants
LAYER_TOP_COPPER = 1
LAYER_BOTTOM_COPPER = 2
LAYER_TOP_SILKSCREEN = 3
LAYER_BOTTOM_SILKSCREEN = 4
LAYER_TOP_SOLDER_MASK = 5
LAYER_BOTTOM_SOLDER_MASK = 6
LAYER_BOARD_OUTLINE = 11
LAYER_MULTI = 12

# EasyEDA Pro EPCB_PrimitiveStringAlignMode.CENTER = 5
ALIGN_CENTER = 5

DEFAULT_SKILL_BRIDGE_SCRIPT = r"D:\AITools\skills\easyeda-api\scripts\bridge-server.mjs"
EXTENSION_DOWNLOAD_URL = "https://ext.lceda.cn/item/oshwhub/run-api-gateway"


def mm_to_mil(val_mm: float) -> float:
    """Convert millimeters to EasyEDA PCB units (1 mil)."""
    return round(float(val_mm) * MM_TO_MIL, 4)


def mil_to_mm(val_mil: float) -> float:
    """Convert EasyEDA PCB units (1 mil) to millimeters."""
    return round(float(val_mil) * MIL_TO_MM, 4)


@dataclass
class BridgeStatus:
    """Connection status of the local EasyEDA Bridge Server and EDA windows."""

    bridge_running: bool = False
    port: Optional[int] = None
    base_url: Optional[str] = None
    eda_connected: bool = False
    eda_window_count: int = 0
    active_window_id: Optional[str] = None
    windows: List[Dict[str, Any]] = field(default_factory=list)
    bridge_script_path: str = DEFAULT_SKILL_BRIDGE_SCRIPT
    extension_url: str = EXTENSION_DOWNLOAD_URL
    message: str = ""
    setup_steps: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class EasyEDABridgeGenerator:
    """
    Generates verified JavaScript snippets for EasyEDA Pro's `async function(eda)`
    execution runtime. Useful both for live `/execute` calls and for one-click
    copy-paste fallback scripts when the local bridge is offline.
    """

    @staticmethod
    def build_inspect_project_js() -> str:
        """Read current project info, active document state, and all PCB layers."""
        return """
const project = await eda.dmt_Project.getCurrentProjectInfo();
if (!project) {
  return { ok: false, error: "当前未打开任何工程，请先在嘉立创EDA中打开目标工程。" };
}
const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!doc || (doc.type !== "PCB" && doc.documentType !== 3)) {
  return {
    ok: false,
    error: "当前激活标签页不是 PCB 文档，请先切换到 PCB 图页。",
    project: { uuid: project.uuid, name: project.friendlyName || project.name || "" },
    activeDocType: doc ? (doc.type || doc.documentType) : null
  };
}
const layers = await eda.pcb_Layer.getAllLayers();
const components = await eda.pcb_PrimitiveComponent.getAll();
const strings = await eda.pcb_PrimitiveString.getAll();
return {
  ok: true,
  project: {
    uuid: project.uuid,
    name: project.friendlyName || project.name || "",
    description: project.description || ""
  },
  document: doc,
  layerCount: Array.isArray(layers) ? layers.length : 0,
  layers: layers || [],
  componentCount: Array.isArray(components) ? components.length : 0,
  stringCount: Array.isArray(strings) ? strings.length : 0
};
""".strip()

    @staticmethod
    def build_place_signature_and_drc_js(
        signature_text: str,
        x_mil: float,
        y_mil: float,
        layer_id: int = LAYER_TOP_SILKSCREEN,
        font_size_mil: float = 50.0,
        line_width_mil: float = 6.0,
        rotation_deg: float = 0.0,
        mirror: Optional[bool] = None,
        lock_primitive: bool = False,
        run_drc: bool = True,
    ) -> str:
        """
        Build EasyEDA Pro JS to place a custom silkscreen string at (x_mil, y_mil)
        in 1-mil PCB coordinates and run strict DRC check.
        """
        if mirror is None:
            mirror = layer_id == LAYER_BOTTOM_SILKSCREEN
        safe_text_json = json.dumps(signature_text, ensure_ascii=False)
        mirror_js = "true" if mirror else "false"
        lock_js = "true" if lock_primitive else "false"
        run_drc_js = "true" if run_drc else "false"

        return f"""
const project = await eda.dmt_Project.getCurrentProjectInfo();
if (!project) {{
  return {{ ok: false, error: "未检测到打开的嘉立创EDA工程，请先打开工程并切换到 PCB 页。" }};
}}
const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!doc || (doc.type !== "PCB" && doc.documentType !== 3)) {{
  return {{ ok: false, error: "请先在嘉立创EDA中切换到 PCB 文档标签页后再写入签名。" }};
}}

// PCB 坐标单位为 1mil (1mm ≈ 39.37mil)；丝印层 3=顶层丝印, 4=底层丝印（底层自动镜像）
const created = await eda.pcb_PrimitiveString.create(
  {int(layer_id)},
  {round(float(x_mil), 3)},
  {round(float(y_mil), 3)},
  {safe_text_json},
  "default",
  {round(float(font_size_mil), 3)},
  {round(float(line_width_mil), 3)},
  {ALIGN_CENTER},
  {round(float(rotation_deg), 2)},
  false,
  0,
  {mirror_js},
  {lock_js}
);

let drcPassed = true;
if ({run_drc_js}) {{
  drcPassed = await eda.pcb_Drc.check(true, true, false);
}}

const primitiveId = created && typeof created.getState_PrimitiveId === "function"
  ? created.getState_PrimitiveId()
  : null;

eda.sys_Message.showToastMessage(
  drcPassed
    ? "✅ FirstBoard 专属签名已安全落位，DRC 检查 0 冲突！"
    : "⚠️ 签名已写入，但 DRC 检测到规则告警，请检查间距。"
);

return {{
  ok: Boolean(created),
  primitiveId,
  signature: {safe_text_json},
  layerId: {int(layer_id)},
  xMil: {round(float(x_mil), 3)},
  yMil: {round(float(y_mil), 3)},
  drcPassed: Boolean(drcPassed)
}};
""".strip()

    @staticmethod
    def build_export_bom_js(
        file_name: str = "FirstBoard_BOM.csv",
        file_type: str = "csv",
    ) -> str:
        """Build EasyEDA Pro JS to generate BOM file via `pcb_ManufactureData.getBomFile`."""
        fn_json = json.dumps(file_name, ensure_ascii=False)
        ft_json = json.dumps(file_type, ensure_ascii=False)
        return f"""
const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!doc || (doc.type !== "PCB" && doc.documentType !== 3)) {{
  return {{ ok: false, error: "请先激活 PCB 文档以导出生产 BOM。" }};
}}
const bomFile = await eda.pcb_ManufactureData.getBomFile({fn_json}, {ft_json});
if (!bomFile) {{
  return {{ ok: false, error: "BOM 生成返回为空，请确认当前 PCB 含有器件。" }};
}}
let csvText = "";
if (typeof bomFile.text === "function") {{
  csvText = await bomFile.text();
}}
return {{
  ok: true,
  fileName: bomFile.name || {fn_json},
  size: bomFile.size || csvText.length,
  csvText
}};
""".strip()

    @staticmethod
    def build_place_order_js(
        order_pcb: bool = True,
        order_components: bool = False,
        order_smt: bool = False,
        interactive: bool = True,
    ) -> str:
        """
        Build EasyEDA Pro JS to trigger native JLC PCB ordering (`placePcbOrder`),
        LCSC component ordering (`placeComponentsOrder`), or SMT ordering (`placeSmtComponentsOrder`).
        """
        inter_js = "true" if interactive else "false"
        pcb_js = "true" if order_pcb else "false"
        comp_js = "true" if order_components else "false"
        smt_js = "true" if order_smt else "false"
        return f"""
const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!doc || (doc.type !== "PCB" && doc.documentType !== 3)) {{
  return {{ ok: false, error: "请先在嘉立创EDA中激活 PCB 图页后再发起一键下单。" }};
}}
const results = {{}};
if ({pcb_js}) {{
  results.pcbOrder = await eda.pcb_ManufactureData.placePcbOrder({inter_js});
}}
if ({comp_js}) {{
  results.componentsOrder = await eda.pcb_ManufactureData.placeComponentsOrder({inter_js});
}}
if ({smt_js}) {{
  results.smtOrder = await eda.pcb_ManufactureData.placeSmtComponentsOrder({inter_js});
}}
eda.sys_Message.showToastMessage("🚀 已拉起嘉立创一键下单检查窗口！");
return {{ ok: true, results }};
""".strip()

    @staticmethod
    def build_full_delivery_pipeline_js(
        signature_text: str,
        x_mil: float,
        y_mil: float,
        layer_id: int = LAYER_TOP_SILKSCREEN,
        font_size_mil: float = 50.0,
        line_width_mil: float = 6.0,
        rotation_deg: float = 0.0,
        trigger_pcb_order: bool = True,
    ) -> str:
        """
        End-to-end one-click workflow inside EasyEDA Pro:
        1. Verify active PCB document
        2. Write safe silkscreen signature
        3. Run DRC check (`pcb_Drc.check(true, true, false)`)
        4. Pull up native JLC PCB order dialog (`pcb_ManufactureData.placePcbOrder(true)`)
        """
        mirror_js = "true" if layer_id == LAYER_BOTTOM_SILKSCREEN else "false"
        safe_text_json = json.dumps(signature_text, ensure_ascii=False)
        order_js = "true" if trigger_pcb_order else "false"
        return f"""
const project = await eda.dmt_Project.getCurrentProjectInfo();
if (!project) {{
  return {{ ok: false, error: "未检测到已打开的工程，请先在嘉立创EDA专业版打开目标工程。" }};
}}
const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!doc || (doc.type !== "PCB" && doc.documentType !== 3)) {{
  return {{ ok: false, error: "当前标签页不是 PCB，请先打开 PCB 文档。" }};
}}

const layers = await eda.pcb_Layer.getAllLayers();
const sigPrim = await eda.pcb_PrimitiveString.create(
  {int(layer_id)},
  {round(float(x_mil), 3)},
  {round(float(y_mil), 3)},
  {safe_text_json},
  "default",
  {round(float(font_size_mil), 3)},
  {round(float(line_width_mil), 3)},
  {ALIGN_CENTER},
  {round(float(rotation_deg), 2)},
  false,
  0,
  {mirror_js},
  false
);

const drcPassed = await eda.pcb_Drc.check(true, true, false);
let orderTriggered = false;
if (drcPassed && {order_js}) {{
  orderTriggered = await eda.pcb_ManufactureData.placePcbOrder(true);
}}

eda.sys_Message.showToastMessage(
  drcPassed
    ? "✅ 专属签名写入成功 & DRC 零冲突！正在拉起嘉立创打样下单..."
    : "⚠️ DRC 存在告警，已暂停自动下单，请查看 DRC 面板。"
);

return {{
  ok: true,
  projectName: project.friendlyName || project.name || "",
  layerCount: Array.isArray(layers) ? layers.length : 0,
  signaturePlaced: Boolean(sigPrim),
  drcPassed: Boolean(drcPassed),
  orderTriggered: Boolean(orderTriggered)
}};
""".strip()


class EasyEDABridgeClient:
    """
    HTTP client for the local EasyEDA WebSocket Bridge Server (`localhost:49620-49629`).
    Gracefully degrades to offline script-generation mode when no bridge is running.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port_start: int = PORT_START,
        port_end: int = PORT_END,
        bridge_script_path: str = DEFAULT_SKILL_BRIDGE_SCRIPT,
    ) -> None:
        self.host = host
        self.port_start = port_start
        self.port_end = port_end
        self.bridge_script_path = bridge_script_path
        self._cached_port: Optional[int] = None
        self.generator = EasyEDABridgeGenerator()

    def _http_json(
        self,
        url: str,
        method: str = "GET",
        payload: Optional[Dict[str, Any]] = None,
        timeout: float = 1.0,
    ) -> Dict[str, Any]:
        data_bytes = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}

    def discover_port(self, timeout: float = 0.45) -> Optional[int]:
        """Scan ports 49620-49629 and verify handshake `service == 'easyeda-bridge'`."""
        candidates = []
        if self._cached_port is not None:
            candidates.append(self._cached_port)
        candidates.extend(
            p for p in range(self.port_start, self.port_end + 1) if p != self._cached_port
        )
        for port in candidates:
            try:
                health = self._http_json(
                    f"http://{self.host}:{port}/health", method="GET", timeout=timeout
                )
                if health.get("service") == SERVICE_ID:
                    self._cached_port = port
                    return port
            except (urllib.error.URLError, TimeoutError, OSError, ValueError):
                continue
        self._cached_port = None
        return None

    def get_status(self, timeout: float = 0.45) -> BridgeStatus:
        """Probe bridge health and connected EasyEDA desktop windows."""
        setup_steps = [
            f"1. 启动本地 Bridge 服务：`node \"{self.bridge_script_path}\"`（自动监听 49620-49629 端口）",
            f"2. 在嘉立创EDA专业版中安装并启用桥接扩展：{EXTENSION_DOWNLOAD_URL}",
            "3. 打开你的工程并切换到 PCB 图页，即可一键自动写入专属签名、跑 DRC 并拉起免费打样下单！",
        ]
        port = self.discover_port(timeout=timeout)
        if port is None:
            return BridgeStatus(
                bridge_running=False,
                port=None,
                base_url=None,
                eda_connected=False,
                bridge_script_path=self.bridge_script_path,
                extension_url=EXTENSION_DOWNLOAD_URL,
                message="本地 EasyEDA Bridge 未启动（当前处于离线解析与脚本生成就绪模式）",
                setup_steps=setup_steps,
            )

        base_url = f"http://{self.host}:{port}"
        try:
            health = self._http_json(f"{base_url}/health", timeout=timeout)
            win_info = self._http_json(f"{base_url}/eda-windows", timeout=timeout)
        except Exception as exc:
            return BridgeStatus(
                bridge_running=False,
                port=port,
                base_url=base_url,
                eda_connected=False,
                bridge_script_path=self.bridge_script_path,
                extension_url=EXTENSION_DOWNLOAD_URL,
                message=f"Bridge 状态读取异常: {exc}",
                setup_steps=setup_steps,
            )

        eda_connected = bool(health.get("edaConnected"))
        win_count = int(win_info.get("count", health.get("edaWindowCount", 0)) or 0)
        active_win = win_info.get("activeWindowId") or health.get("activeWindowId")
        msg = (
            f"✅ 已连接嘉立创EDA客户端（端口 {port}，活动窗口 {active_win}）"
            if eda_connected
            else f"🟡 Bridge 服务已运行于端口 {port}，等待嘉立创EDA加载 run-api-gateway 扩展连接"
        )
        return BridgeStatus(
            bridge_running=True,
            port=port,
            base_url=base_url,
            eda_connected=eda_connected,
            eda_window_count=win_count,
            active_window_id=active_win,
            windows=win_info.get("windows") or [],
            bridge_script_path=self.bridge_script_path,
            extension_url=EXTENSION_DOWNLOAD_URL,
            message=msg,
            setup_steps=setup_steps,
        )

    def start_bridge_background(self, wait_seconds: float = 2.0) -> BridgeStatus:
        """
        Start `bridge-server.mjs` in the background if not already running and Node.js is available.
        """
        status = self.get_status()
        if status.bridge_running:
            return status
        if not os.path.isfile(self.bridge_script_path):
            status.message = f"未找到桥接脚本: {self.bridge_script_path}"
            return status
        try:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "DETACHED_PROCESS", 0
            )
            subprocess.Popen(
                ["node", self.bridge_script_path],
                cwd=os.path.dirname(self.bridge_script_path),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
            )
            deadline = time.time() + wait_seconds
            while time.time() < deadline:
                time.sleep(0.25)
                st = self.get_status(timeout=0.4)
                if st.bridge_running:
                    return st
        except Exception as exc:
            status.message = f"启动 Bridge 失败: {exc}"
        return self.get_status()

    def select_window(self, window_id: str, timeout: float = 3.0) -> Dict[str, Any]:
        """Select a specific connected EasyEDA window on the bridge."""
        status = self.get_status()
        if not status.bridge_running or not status.base_url:
            return {"success": False, "error": status.message}
        try:
            return self._http_json(
                f"{status.base_url}/eda-windows/select",
                method="POST",
                payload={"windowId": window_id},
                timeout=timeout,
            )
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def execute_js(
        self,
        code: str,
        window_id: Optional[str] = None,
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        """
        Execute JavaScript inside EasyEDA Pro via `POST /execute`.
        If offline, returns `{success: False, offline: True, generated_code: code}`
        so callers always receive both status and the exact executable script.
        """
        status = self.get_status()
        if not status.bridge_running or not status.base_url:
            return {
                "success": False,
                "offline": True,
                "error": status.message,
                "generated_code": code,
                "setup_steps": status.setup_steps,
            }
        if not status.eda_connected:
            return {
                "success": False,
                "offline": True,
                "bridge_port": status.port,
                "error": "Bridge 已启动，但尚未检测到嘉立创EDA客户端连接（请启用 run-api-gateway.eext）",
                "generated_code": code,
                "setup_steps": status.setup_steps,
            }

        payload: Dict[str, Any] = {"code": code}
        if window_id:
            payload["windowId"] = window_id

        try:
            resp = self._http_json(
                f"{status.base_url}/execute",
                method="POST",
                payload=payload,
                timeout=timeout,
            )
            resp["generated_code"] = code
            return resp
        except urllib.error.HTTPError as http_err:
            err_body = http_err.read().decode("utf-8", errors="replace")
            return {
                "success": False,
                "offline": False,
                "error": f"HTTP {http_err.code}: {err_body}",
                "generated_code": code,
            }
        except Exception as exc:
            return {
                "success": False,
                "offline": False,
                "error": str(exc),
                "generated_code": code,
            }

    def inspect_project(self, window_id: Optional[str] = None) -> Dict[str, Any]:
        code = self.generator.build_inspect_project_js()
        return self.execute_js(code, window_id=window_id)

    def place_signature_and_check_drc(
        self,
        signature_text: str,
        x_mil: float,
        y_mil: float,
        layer_id: int = LAYER_TOP_SILKSCREEN,
        font_size_mil: float = 50.0,
        line_width_mil: float = 6.0,
        rotation_deg: float = 0.0,
        window_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        code = self.generator.build_place_signature_and_drc_js(
            signature_text=signature_text,
            x_mil=x_mil,
            y_mil=y_mil,
            layer_id=layer_id,
            font_size_mil=font_size_mil,
            line_width_mil=line_width_mil,
            rotation_deg=rotation_deg,
        )
        return self.execute_js(code, window_id=window_id)

    def trigger_one_click_order(
        self,
        order_pcb: bool = True,
        order_components: bool = False,
        order_smt: bool = False,
        interactive: bool = True,
        window_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        code = self.generator.build_place_order_js(
            order_pcb=order_pcb,
            order_components=order_components,
            order_smt=order_smt,
            interactive=interactive,
        )
        return self.execute_js(code, window_id=window_id)

    def export_bom(
        self,
        file_name: str = "FirstBoard_BOM.csv",
        file_type: str = "csv",
        window_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        code = self.generator.build_export_bom_js(file_name=file_name, file_type=file_type)
        return self.execute_js(code, window_id=window_id)
