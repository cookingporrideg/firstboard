"""
FirstBoard (一板成真) — Stage 3 & Stage 4 End-to-End Verification Suite
========================================================================
Tests:
  1. Offline parsing of EasyEDA Pro `.eprj3` (folder) & `.epro2` (ZIP) log format
  2. Offline parsing of real 立创开源广场 (OSHWHub) projects:
       - `oshwhub_ne555_chaser_kit.json` (🟢 新手电烙铁手焊友好)
       - `oshwhub_ch340_downloader.json` (CH340N Type-C 下载器)
       - `oshwhub_esp32_desktop_tv.json` (ESP32 桌面小电视 · 异形板框+内部挖槽+作者署名丝印)
  3. 嘉立创免费打样券合规判定 (`<= 100mm x 100mm` & `1~2 copper layers`)
  4. 新手电烙铁手焊难度评级 (`🟢 新手电烙铁手焊友好` vs `🟡 含微距贴片/无引脚芯片，建议勾选嘉立创 SMT 贴片`)
  5. AI 丝印三分类保护（🔒功能防呆锁定 / 📜作者署名礼貌保留 / 🎨纯装饰可切换）
  6. 空白安全区几何求解 & 零碰撞 DRC 验证 + 签名后工程无损回写导出
  7. EasyEDA Pro Online Bridge (`localhost:49620-49629` 协议握手与真实 API 代码生成 + Mock 联调)
  8. 零外部依赖 3D 爆炸分层剖视 + 一站式嘉立创交付工作台 (`output/demo_board_3d.html`) 与标准 BOM CSV 生成
"""

from __future__ import annotations

import csv
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC_DIR = os.path.join(ROOT_DIR, "src")
SAMPLES_DIR = os.path.join(ROOT_DIR, "samples")
OUTPUT_DIR = os.path.join(ROOT_DIR, "output")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from eda_bridge import (  # noqa: E402
    LAYER_BOTTOM_SILKSCREEN,
    LAYER_TOP_SILKSCREEN,
    EasyEDABridgeClient,
    EasyEDABridgeGenerator,
    mm_to_mil,
)
from eda_engine import (  # noqa: E402
    SILK_AUTHOR_ATTRIBUTION,
    SILK_DECORATIVE,
    SILK_LOCKED_FUNCTIONAL,
    FirstBoardEDAEngine,
    export_lcsc_bom_csv,
    export_signed_project,
)
from visualizer_3d import generate_interactive_3d_html  # noqa: E402


class _MockEasyEDABridgeHandler(http.server.BaseHTTPRequestHandler):
    """Simulates `bridge-server.mjs` HTTP handshake & `/execute` endpoints."""

    executed_codes = []

    def log_message(self, format, *args):  # noqa: A002
        return

    def _send_json(self, code: int, obj: dict) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            self._send_json(
                200,
                {
                    "service": "easyeda-bridge",
                    "status": "ok",
                    "edaConnected": True,
                    "edaWindowCount": 1,
                    "activeWindowId": "mock-eda-win-01",
                },
            )
        elif self.path == "/eda-windows":
            self._send_json(
                200,
                {
                    "windows": [{"windowId": "mock-eda-win-01", "connected": True, "active": True}],
                    "activeWindowId": "mock-eda-win-01",
                    "count": 1,
                },
            )
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        if self.path == "/execute":
            code = body.get("code", "")
            self.__class__.executed_codes.append(code)
            self._send_json(
                200,
                {
                    "success": True,
                    "windowId": "mock-eda-win-01",
                    "result": {"ok": True, "drcPassed": True, "mockExecuted": True},
                },
            )
        elif self.path == "/eda-windows/select":
            self._send_json(200, {"success": True, "activeWindowId": body.get("windowId")})
        else:
            self._send_json(404, {"error": "Not found"})


class TestFirstBoardStage3And4(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.engine = FirstBoardEDAEngine()
        os.makedirs(OUTPUT_DIR, exist_ok=True)

    def test_01_eprj3_folder_and_epro2_zip_parsing_and_roundtrip(self) -> None:
        """Verify EasyEDA Pro V3/V4 `.eprj3` folder & `.epro2` ZIP container parsing + signed export."""
        eprj3_dir = os.path.join(SAMPLES_DIR, "eprj3_official_demo")
        epro2_zip = os.path.join(SAMPLES_DIR, "eprj3_official_demo.epro2")

        b_folder = self.engine.analyze_and_sign(eprj3_dir, signature_text="My 1st PCB @小林")
        b_zip = self.engine.analyze_and_sign(epro2_zip, signature_text="My 1st PCB @小林")

        self.assertEqual(b_folder.source_format, "eprj3")
        self.assertEqual(b_zip.source_format, "epro2")
        # 1475 mil x 940 mil = 37.465 mm x 23.876 mm
        self.assertAlmostEqual(b_folder.width_mm, 37.465, places=1)
        self.assertAlmostEqual(b_folder.height_mm, 23.876, places=1)
        self.assertEqual(b_folder.copper_layers, 2)
        self.assertTrue(b_folder.free_sample.eligible)

        # Contains 0201 micro resistor -> must recommend JLC SMT
        self.assertEqual(b_folder.soldering.level, "smt_recommended")
        self.assertIn("建议勾选嘉立创 SMT 贴片", b_folder.soldering.rating_badge)
        self.assertGreater(b_folder.soldering.hard_count, 0)

        # Safe signature DRC pass
        self.assertIsNotNone(b_zip.signature)
        self.assertTrue(b_zip.signature.drc_passed)
        self.assertEqual(b_zip.signature.pad_collisions, 0)
        self.assertEqual(b_zip.signature.via_collisions, 0)

        # Export signed .epro2 and re-parse to verify new signature string exists in PCB log
        with tempfile.TemporaryDirectory() as tmpdir:
            signed_epro2 = os.path.join(tmpdir, "signed_demo.epro2")
            export_signed_project(b_zip, signed_epro2)
            self.assertTrue(os.path.isfile(signed_epro2))
            reparsed = self.engine.load_project(signed_epro2)
            texts = [s.text for s in reparsed.silkscreens]
            self.assertIn("My 1st PCB @小林", texts)

    def test_02_beginner_hand_solder_friendly_ne555_board(self) -> None:
        """Verify beginner-friendly NE555 chaser kit gets `🟢 新手电烙铁手焊友好` & free sample pass."""
        ne555_path = os.path.join(SAMPLES_DIR, "oshwhub_ne555_chaser_kit.json")
        board = self.engine.analyze_and_sign(ne555_path, signature_text="FirstBoard @小林")

        self.assertTrue(board.free_sample.eligible)
        self.assertLessEqual(board.width_mm, 100.0)
        self.assertLessEqual(board.height_mm, 100.0)
        self.assertIn(board.copper_layers, (1, 2))

        self.assertEqual(board.soldering.hard_count, 0)
        self.assertEqual(board.soldering.rating_badge, "🟢 新手电烙铁手焊友好")
        self.assertTrue(board.signature.drc_passed)

        # Generate secondary 3D preview HTML for NE555 beginner board
        ne555_html = os.path.join(OUTPUT_DIR, "ne555_beginner_3d.html")
        generate_interactive_3d_html(board, ne555_html)
        self.assertTrue(os.path.isfile(ne555_html))

    def test_03_silkscreen_three_tier_classification_and_protection(self) -> None:
        """Verify AI 3-tier silkscreen classification on real CH340 & ESP32 Desktop TV boards."""
        ch340_path = os.path.join(SAMPLES_DIR, "oshwhub_ch340_downloader.json")
        tv_path = os.path.join(SAMPLES_DIR, "oshwhub_esp32_desktop_tv.json")

        b_ch340 = self.engine.analyze_and_sign(ch340_path, signature_text="CH340 @小林")
        b_tv = self.engine.analyze_and_sign(tv_path, signature_text="My 1st PCB @小林")

        # Check CH340 silkscreens
        ch340_by_text = {s.text: s for s in b_ch340.silkscreens if s.visible}
        for func_tok in ("VCC", "GND", "TXD", "RXD"):
            self.assertIn(func_tok, ch340_by_text)
            self.assertEqual(ch340_by_text[func_tok].category, SILK_LOCKED_FUNCTIONAL)
            self.assertTrue(ch340_by_text[func_tok].locked)
        self.assertEqual(ch340_by_text["CH340N下载器"].category, SILK_DECORATIVE)
        self.assertFalse(ch340_by_text["CH340N下载器"].locked)

        # Check ESP32 Desktop TV silkscreens
        tv_by_text = {s.text: s for s in b_tv.silkscreens if s.visible}
        self.assertEqual(tv_by_text["Designed By xutoubee"].category, SILK_AUTHOR_ATTRIBUTION)
        self.assertTrue(tv_by_text["Designed By xutoubee"].keep_by_default)
        self.assertEqual(tv_by_text["v1.2"].category, SILK_AUTHOR_ATTRIBUTION)
        self.assertEqual(tv_by_text["ESP32桌面小电视"].category, SILK_DECORATIVE)
        self.assertEqual(tv_by_text["1"].category, SILK_LOCKED_FUNCTIONAL)
        self.assertTrue(tv_by_text["1"].locked)

        # Also generate CH340 3D HTML
        ch340_html = os.path.join(OUTPUT_DIR, "ch340_downloader_3d.html")
        generate_interactive_3d_html(b_ch340, ch340_html)
        self.assertTrue(os.path.isfile(ch340_html))

    def test_04_primary_demo_3d_workbench_and_lcsc_bom_generation(self) -> None:
        """Generate `output/demo_board_3d.html` & LCSC standard BOM CSV and validate all 3 modules."""
        tv_path = os.path.join(SAMPLES_DIR, "oshwhub_esp32_desktop_tv.json")
        board = self.engine.analyze_and_sign(tv_path, signature_text="My 1st PCB @小林")

        # Validate non-rectangular board outline + cutout extraction & DRC zero-collision signature
        self.assertGreaterEqual(len(board.outline_polygons_mm), 1)
        self.assertGreaterEqual(len(board.cutout_polygons_mm), 1)
        self.assertTrue(board.free_sample.eligible)
        self.assertEqual(board.soldering.rating_badge, "🟡 含微距贴片/无引脚芯片，建议勾选嘉立创 SMT 贴片")
        self.assertTrue(board.signature.drc_passed)
        self.assertEqual(board.signature.pad_collisions, 0)
        self.assertEqual(board.signature.via_collisions, 0)
        self.assertEqual(board.signature.silk_collisions, 0)
        self.assertTrue(board.signature.inside_board_outline)

        demo_html_path = os.path.join(OUTPUT_DIR, "demo_board_3d.html")
        board.qq_groups = [
            {"label": "项目 QQ 交流群", "url": "https://qm.qq.com/q/FirstBoardDemo", "number": "123456789", "source": "测试项目页"},
            {"label": "备用 QQ 群", "url": "", "number": "927298543", "source": "测试项目页"},
        ]
        demo_bom_path = os.path.join(OUTPUT_DIR, "demo_board_bom_lcsc.csv")
        signed_json_path = os.path.join(OUTPUT_DIR, "demo_board_signed.json")

        out_html = generate_interactive_3d_html(
            board,
            output_html_path=demo_html_path,
            bom_csv_output_path=demo_bom_path,
        )
        export_signed_project(board, signed_json_path, keep_decorative=True)

        self.assertTrue(os.path.isfile(out_html))
        self.assertTrue(os.path.isfile(demo_bom_path))
        self.assertTrue(os.path.isfile(signed_json_path))

        with open(out_html, "r", encoding="utf-8") as f:
            html_content = f.read()

        # Zero external CDN scripts/stylesheets check
        self.assertNotIn('<script src="http', html_content)
        self.assertNotIn('<link rel="stylesheet" href="http', html_content)

        # Check all 7 physical PCB SVG layers exist
        for layer_key in (
            "top_silk",
            "top_mask",
            "top_copper",
            "fr4_core",
            "bottom_copper",
            "bottom_mask",
            "bottom_silk",
        ):
            self.assertIn(f'data-layer="{layer_key}"', html_content)

        # Check Module B & Module C essential elements
        self.assertIn("My 1st PCB @小林", html_content)
        self.assertIn("https://bom.szlcsc.com", html_content)
        self.assertIn("placePcbOrder(true)", html_content)
        self.assertIn("placeComponentsOrder(true)", html_content)
        self.assertIn("焊接辅助工具", html_content)
        self.assertIn('"qqGroups"', html_content)
        self.assertIn("https://qm.qq.com/q/FirstBoardDemo", html_content)
        self.assertIn("927298543", html_content)
        self.assertIn("function tourStep", html_content)
        self.assertIn('id="advanced-3d"', html_content)
        self.assertIn("不阻断导出", html_content)

        # Validate generated LCSC BOM CSV format
        csv_text = export_lcsc_bom_csv(board)
        reader = list(csv.reader(io.StringIO(csv_text)))
        self.assertGreater(len(reader), 10)
        self.assertEqual(
            reader[0][:5],
            ["Comment", "Designator", "Footprint", "LCSC Part #", "Quantity"],
        )

    def test_05_easyeda_bridge_js_generation_and_mock_live_execution(self) -> None:
        """Verify EasyEDA Pro Bridge JS API signatures & live HTTP `/health` + `/execute` round-trip."""
        gen = EasyEDABridgeGenerator()
        inspect_js = gen.build_inspect_project_js()
        self.assertIn("eda.dmt_Project.getCurrentProjectInfo()", inspect_js)
        self.assertIn("eda.pcb_Layer.getAllLayers()", inspect_js)
        self.assertIn("doc.documentType !== 3", inspect_js, "V4.1 real document DTO compatibility")

        x_mil = mm_to_mil(15.0)
        y_mil = mm_to_mil(20.0)
        sig_js = gen.build_place_signature_and_drc_js(
            "My 1st PCB @小林",
            x_mil=x_mil,
            y_mil=y_mil,
            layer_id=LAYER_BOTTOM_SILKSCREEN,
        )
        self.assertIn("eda.pcb_PrimitiveString.create(", sig_js)
        self.assertIn("eda.pcb_Drc.check(true, true, false)", sig_js)
        self.assertIn("true,\n  false\n);", sig_js)  # bottom silkscreen auto-mirror = true

        bom_js = gen.build_export_bom_js()
        self.assertIn("eda.pcb_ManufactureData.getBomFile(", bom_js)

        order_js = gen.build_place_order_js(order_pcb=True, order_components=True)
        self.assertIn("eda.pcb_ManufactureData.placePcbOrder(true)", order_js)
        self.assertIn("eda.pcb_ManufactureData.placeComponentsOrder(true)", order_js)

        # Spin up ephemeral local mock server to test live port discovery & /execute handshake
        _MockEasyEDABridgeHandler.executed_codes.clear()
        httpd = http.server.HTTPServer(("127.0.0.1", 0), _MockEasyEDABridgeHandler)
        mock_port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            client = EasyEDABridgeClient(host="127.0.0.1", port_start=mock_port, port_end=mock_port)
            st = client.get_status()
            self.assertTrue(st.bridge_running)
            self.assertTrue(st.eda_connected)
            self.assertEqual(st.port, mock_port)

            res = client.place_signature_and_check_drc(
                signature_text="My 1st PCB @小林",
                x_mil=590.55,
                y_mil=787.40,
                layer_id=LAYER_TOP_SILKSCREEN,
            )
            self.assertTrue(res.get("success"))
            self.assertTrue(res["result"]["drcPassed"])
            self.assertEqual(len(_MockEasyEDABridgeHandler.executed_codes), 1)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    print("=" * 72)
    print("FirstBoard (一板成真) — Stage 3 & Stage 4 Verification Runner")
    print("=" * 72)
    unittest.main(verbosity=2)
