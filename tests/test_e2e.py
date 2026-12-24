# -*- coding: utf-8 -*-
"""
FirstBoard (一板成真) — 全链路端到端实测套件 (tests/test_e2e.py)
==================================================================
覆盖赛事要求与小白初版 v1.0 的 4 大完整端到端验收场景：
  1. E2E Case 1 (真实 B站硬件视频链接)      : B站视频 URL -> 捕获/匹配立创开源广场工程 -> 拉取真实 PCB -> 签名&DRC -> 7层 3D 剖视工作台 + 立创商城 BOM CSV
  2. E2E Case 2 (评论区无项目名的模糊描述)  : 小白纯外观描述 ("透明小方块太空人棱镜时钟") -> 反推 HoloCubic -> 板外棱镜/裸屏防漏买 -> 7层 3D 剖视工作台
  3. E2E Case 3 (搜不到同款的视觉近似兜底)  : 跨界幻想描述 ("赛博朋克磁悬浮沙漏辉光摆件") -> 同外观/玩法 Top 3 软兜底 -> 首选近似开源板卡 7层 3D 剖视工作台
  4. E2E Case 4 (嘉立创EDA专业版 .eprj3)    : 官方 `.eprj3` 工程目录 -> 免费券&0201手焊预警 -> 丝印三分类保护 + `.eprj3` 无损签名回写 + 7层 3D 剖视工作台
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from firstboard import run_doctor, run_firstboard_pipeline  # noqa: E402


class TestFirstBoardEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.e2e_out_dir = os.path.join(ROOT_DIR, "output", "e2e_runs")
        os.makedirs(cls.e2e_out_dir, exist_ok=True)

    def _assert_valid_deliverables(self, rep: dict, expected_sig: str) -> None:
        s3 = rep["stage3_eda_audit"]
        s4 = rep["stage4_deliverables"]

        self.assertGreater(s3["dimensions_mm"][0], 5.0)
        self.assertGreater(s3["dimensions_mm"][1], 5.0)
        self.assertIsNotNone(s3["free_sample"])
        self.assertIsNotNone(s3["soldering"])
        self.assertIsNotNone(s3["silkscreen_summary"])

        sig = s3["signature"]
        self.assertIsNotNone(sig)
        self.assertEqual(sig["text"], expected_sig)
        self.assertTrue(sig["drc_passed"], f"签名 DRC 校验未通过: {sig}")
        self.assertEqual(sig["pad_collisions"], 0)
        self.assertEqual(sig["via_collisions"], 0)
        self.assertEqual(sig["silk_collisions"], 0)

        html_path = s4["workbench_3d_html"]
        bom_path = s4["lcsc_bom_csv"]
        signed_path = s4["signed_project_path"]
        report_path = s4["report_json"]

        for p in (html_path, bom_path, signed_path, report_path):
            self.assertTrue(os.path.exists(p), f"交付产物缺失: {p}")

        with open(html_path, "r", encoding="utf-8") as f:
            html_txt = f.read()
        with open(report_path, "r", encoding="utf-8") as f:
            import json
            disk_report = json.load(f)
        self.assertEqual(disk_report["stage4_deliverables"].get("report_json"), report_path)
        # 校验 7 层 3D 爆炸剖视核心结构与嘉立创生态跳转链接
        self.assertIn("顶层丝印层", html_txt)
        self.assertIn("顶层阻焊层", html_txt)
        self.assertIn("顶层铜箔信号层", html_txt)
        self.assertIn("FR-4", html_txt)
        self.assertIn("底层丝印层", html_txt)
        self.assertIn(expected_sig, html_txt)
        self.assertIn("bom.szlcsc.com", html_txt)
        self.assertIn("焊接辅助工具", html_txt)

    def test_00_doctor_check(self) -> None:
        code = run_doctor()
        self.assertEqual(code, 0)

    def test_01_bilibili_video_url_to_3d_workbench(self) -> None:
        rep = run_firstboard_pipeline(
            user_input="https://www.bilibili.com/video/BV1VP4y1x7A3",
            signature_text="1st Nixie @小林",
            output_dir=self.e2e_out_dir,
        )
        self.assertEqual(rep["stage1_seed"]["source_type"], "bilibili")
        self.assertFalse(rep["stage2_oshwhub"]["fallback_mode"])
        self._assert_valid_deliverables(rep, "1st Nixie @小林")

    def test_02_unnamed_visual_description_holocubic(self) -> None:
        rep = run_firstboard_pipeline(
            user_input="刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，作者没写叫啥名字",
            signature_text="Holo @FirstBoard",
            keep_decorative=False,
            output_dir=self.e2e_out_dir,
        )
        self.assertFalse(rep["stage2_oshwhub"]["fallback_mode"])
        sel_name = rep["stage2_oshwhub"]["selected_project"]["name"].lower()
        self.assertTrue("holocubic" in sel_name or "小电视" in sel_name, f"未命中透明小电视: {sel_name}")
        self.assertGreaterEqual(rep["stage4_deliverables"]["off_board_reminders_count"], 2)
        self._assert_valid_deliverables(rep, "Holo @FirstBoard")

    def test_03_niche_visual_similarity_fallback(self) -> None:
        rep = run_firstboard_pipeline(
            user_input="赛博朋克磁悬浮沙漏辉光摆件",
            signature_text="Cyber @2026",
            output_dir=self.e2e_out_dir,
        )
        self.assertTrue(rep["stage2_oshwhub"]["fallback_mode"])
        self.assertGreaterEqual(rep["stage2_oshwhub"]["candidate_count"], 2)
        self._assert_valid_deliverables(rep, "Cyber @2026")

    def test_04_official_eprj3_directory_e2e(self) -> None:
        eprj3_dir = os.path.join(ROOT_DIR, "samples", "eprj3_official_demo")
        rep = run_firstboard_pipeline(
            project_file=eprj3_dir,
            signature_text="EPRJ3 @JLC",
            output_dir=self.e2e_out_dir,
        )
        self.assertEqual(rep["stage3_eda_audit"]["source_format"], "eprj3")
        self.assertTrue(os.path.isdir(rep["stage4_deliverables"]["signed_project_path"]))
        self._assert_valid_deliverables(rep, "EPRJ3 @JLC")


if __name__ == "__main__":
    unittest.main(verbosity=2)
