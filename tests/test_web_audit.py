"""在 Node 内跑网页真实回调，模拟 DOM 和本地接口，不启动助手。"""
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "需要 Node.js 运行网页回归")
class WebAuditTests(unittest.TestCase):
    def test_audit_lifecycle(self):
        case = Path(__file__).with_suffix(".mjs")
        result = subprocess.run(
            ["node", str(case)], cwd=case.parents[1], capture_output=True,
            encoding="utf-8", errors="replace", timeout=20,
        )
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-3000:])
