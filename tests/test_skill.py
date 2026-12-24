# -*- coding: utf-8 -*-
"""标准 Agent Skill 的离线契约测试。"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".agents" / "skills" / "firstboard"


class TestFirstBoardSkill(unittest.TestCase):
    def test_skill_validator_and_api_examples(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SKILL / "scripts" / "validate_skill.py")],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("FirstBoard skill validation passed", proc.stdout)
        api = (SKILL / "references" / "WEB_API.md").read_text(encoding="utf-8")
        self.assertIn("X-FirstBoard-Client", api)
        self.assertIn("/workbench", api)

    def test_frontmatter_and_progressive_disclosure(self) -> None:
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: firstboard\n"))
        self.assertIn("description:", text.split("---", 2)[1])
        self.assertLess(len(text.splitlines()), 150)
        for ref in ("references/COMMANDS.md", "references/WEB_API.md"):
            self.assertIn(ref, text)
            self.assertTrue((SKILL / ref).is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
