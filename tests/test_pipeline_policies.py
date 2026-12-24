# -*- coding: utf-8 -*-
"""Web 严格候选与默认非阻断 DRC 策略测试。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from firstboard import run_firstboard_pipeline
from tests.test_agent import discovery


class TestPipelinePolicies(unittest.TestCase):
    def test_web_strict_pick_never_substitutes_project(self) -> None:
        seed, search = discovery("透明小电视")
        with tempfile.TemporaryDirectory() as tmp, \
             patch("firstboard.LLMAdapter", return_value=MagicMock(active_backend="mock")), \
             patch("firstboard.FirstBoardEDAEngine") as engine_cls, \
             patch("firstboard.acquire_parseable_project_file", return_value=None) as acquire:
            with self.assertRaisesRegex(RuntimeError, "未替换为其他工程"):
                run_firstboard_pipeline(
                    user_input=seed.raw_input, discovery=(seed, search), pick_index=0,
                    output_dir=tmp, strict_pick=True, require_safe_signature=True,
                )
            self.assertEqual(acquire.call_count, 1, "严格模式不得继续尝试第二块板")
            self.assertEqual(acquire.call_args.args[0].project_uuid, "uuid-1")
            engine_cls.return_value.analyze_and_sign.assert_not_called()

    def test_drc_precheck_does_not_block_export_by_default(self) -> None:
        board = MagicMock()
        board.off_board_reminders = []
        board.source_format = "json"
        board.summary_dict.return_value = {"signature": {"drc_passed": False, "pad_collisions": 1, "via_collisions": 0, "silk_collisions": 0}}
        engine = MagicMock()
        engine.analyze_and_sign.return_value = board
        engine.bridge.get_status.return_value.to_dict.return_value = {}
        with tempfile.TemporaryDirectory() as tmp, \
             patch("firstboard.LLMAdapter", return_value=MagicMock(active_backend="mock")), \
             patch("firstboard.FirstBoardEDAEngine", return_value=engine), \
             patch("firstboard.export_signed_project") as export, \
             patch("firstboard.generate_interactive_3d_html") as generate:
            report = run_firstboard_pipeline(project_file="mock.json", output_dir=tmp)
            export.assert_called_once()
            generate.assert_called_once()
            self.assertFalse(report["execution_policy"]["require_safe_signature"])
            self.assertFalse(report["stage3_eda_audit"]["signature"]["drc_passed"])

    def test_optional_strict_signature_gate_is_preserved(self) -> None:
        board = MagicMock()
        board.off_board_reminders = []
        board.summary_dict.return_value = {"signature": {"drc_passed": False, "pad_collisions": 1}}
        engine = MagicMock()
        engine.analyze_and_sign.return_value = board
        with tempfile.TemporaryDirectory() as tmp, \
             patch("firstboard.LLMAdapter", return_value=MagicMock(active_backend="mock")), \
             patch("firstboard.FirstBoardEDAEngine", return_value=engine), \
             patch("firstboard.export_signed_project") as export:
            with self.assertRaisesRegex(RuntimeError, "已停止导出"):
                run_firstboard_pipeline(project_file="mock.json", output_dir=tmp, require_safe_signature=True)
            export.assert_not_called()

    def test_input_modes_are_mutually_exclusive(self) -> None:
        with self.assertRaises(ValueError):
            run_firstboard_pipeline(user_input="text", project_file="board.json")


if __name__ == "__main__":
    unittest.main(verbosity=2)
