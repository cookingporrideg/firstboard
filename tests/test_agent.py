# -*- coding: utf-8 -*-
"""FirstBoard 多轮 Agent 状态机离线测试。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent import FirstBoardAgent
from src.ingest import HardwareSeed
from src.oshwhub import OshwProject, OshwSearchResult, QQGroupContact


def project(idx: int) -> OshwProject:
    return OshwProject(
        project_uuid=f"uuid-{idx}", name=f"测试透明小电视 {idx}", url=f"https://oshwhub.com/demo/p{idx}",
        cover_url="", author="Tester", author_username="tester", license="CC-BY-SA", views=10, likes=2, stars=3,
        completeness_score=80 + idx, bom_count=12,
        qq_groups=[QQGroupContact(url="https://qm.qq.com/q/FirstBoardDemo", number="123456789")] if idx == 2 else [],
    )


def discovery(_text: str):
    seed = HardwareSeed(source_type="text", raw_input=_text, inferred_project_name="HoloCubic 透明小电视")
    return seed, OshwSearchResult(projects=[project(1), project(2), project(3)], matched_query="透明小电视")


def fake_pipeline(**kwargs):
    run_dir = Path(kwargs["output_dir"]) / "测试透明小电视_2"
    run_dir.mkdir(parents=True, exist_ok=True)
    html = run_dir / "board.html"
    bom = run_dir / "board.csv"
    report_path = run_dir / "board.json"
    html.write_text("<html><script>const FB_CONFIG = {\"bridgePortStart\": 49620};</script>seven layers</html>", encoding="utf-8")
    bom.write_text("Comment,Designator\n", encoding="utf-8")
    selected = discovery("x")[1].projects[kwargs["pick_index"]]
    report = {
        "stage2_oshwhub": {"selected_project": selected.to_dict()},
        "stage3_eda_audit": {"signature": {"text": kwargs["signature_text"], "drc_passed": True}},
        "stage4_deliverables": {
            "run_dir": str(run_dir), "workbench_3d_html": str(html), "lcsc_bom_csv": str(bom),
            "signed_project_path": str(run_dir / "signed.json"), "report_json": str(report_path),
        },
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    fake_pipeline.calls.append(kwargs)
    return report


fake_pipeline.calls = []


class TestFirstBoardAgent(unittest.TestCase):
    def setUp(self) -> None:
        fake_pipeline.calls = []
        self.tmp = tempfile.TemporaryDirectory()
        self.agent = FirstBoardAgent(output_root=self.tmp.name, discover_fn=discovery, pipeline_fn=fake_pipeline)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_full_multiturn_flow_and_safe_rerun(self) -> None:
        snap = self.agent.handle_message("透明方块里有个太空人", background=False)
        self.assertEqual(snap["state"], "awaiting_choice")
        self.assertEqual(len(snap["candidates"]), 3)
        self.assertEqual(snap["candidates"][1]["qq_group_links"], ["https://qm.qq.com/q/FirstBoardDemo"])
        self.assertEqual(snap["candidates"][1]["qq_group_numbers"], ["123456789"])
        self.assertFalse(snap["selection_confirmed"])

        snap = self.agent.handle_message("开始生成", background=False)
        self.assertEqual(snap["state"], "awaiting_choice")
        self.assertEqual(len(fake_pipeline.calls), 0, "未明确选择候选时不得执行")

        self.agent.handle_message("选第2个", background=False)
        self.agent.handle_message("签名改成 My First PCB", background=False)
        self.agent.handle_message("印背面", background=False)
        self.agent.handle_message("隐藏装饰丝印", background=False)
        snap = self.agent.handle_message("开始生成", background=False)
        self.assertEqual(snap["state"], "completed")
        call = fake_pipeline.calls[-1]
        self.assertEqual(call["pick_index"], 1)
        self.assertEqual(call["signature_text"], "My First PCB")
        self.assertEqual(call["preferred_side"], "bottom")
        self.assertFalse(call["keep_decorative"])
        self.assertTrue(call["strict_pick"])
        self.assertFalse(call["require_safe_signature"])
        self.assertEqual(len(snap["report"]["stage4_deliverables"]), 0, "公开 DTO 不应泄露本机路径")
        self.assertTrue(self.agent.artifact_path("workbench").is_file())
        self.assertIsNone(self.agent.artifact_path("unknown"))
        first_output = call["output_dir"]

        self.agent.handle_message("签名改成 Second Version", background=False)
        snap = self.agent.handle_message("重新生成", background=False)
        self.assertEqual(snap["state"], "completed")
        self.assertEqual(len(fake_pipeline.calls), 2)
        self.assertNotEqual(first_output, fake_pipeline.calls[-1]["output_dir"])
        self.assertEqual(fake_pipeline.calls[-1]["signature_text"], "Second Version")

    def test_status_reset_and_discovery_error(self) -> None:
        self.agent.handle_message("透明小电视", background=False)
        snap = self.agent.handle_message("状态", background=False)
        self.assertIn("当前状态", snap["messages"][-1]["content"])
        snap = self.agent.handle_message("重新开始", background=False)
        self.assertEqual(snap["state"], "idle")
        self.assertEqual(snap["candidates"], [])

        def fail(_text):
            raise RuntimeError("mock network offline")

        failing = FirstBoardAgent(output_root=self.tmp.name, discover_fn=fail, pipeline_fn=fake_pipeline)
        snap = failing.handle_message("任意描述", background=False)
        self.assertEqual(snap["state"], "error")
        self.assertIn("mock network offline", snap["error"])
        self.assertFalse(snap["busy"])

    def test_message_validation(self) -> None:
        with self.assertRaises(ValueError):
            self.agent.handle_message("  ", background=False)
        with self.assertRaises(ValueError):
            self.agent.handle_message("x" * 8001, background=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
