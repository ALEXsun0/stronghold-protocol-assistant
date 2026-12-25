"""通过 Windows 自己的命令解释器验证入口，隐藏界面并禁止游戏连接。"""
import os
from pathlib import Path
import subprocess
import unittest

ROOT=Path(__file__).resolve().parents[1]


class OfflineLauncherTests(unittest.TestCase):
    def test_windows_newlines(self):
        for name in ("离线预览.bat","启动小助手.bat"):
            data=(ROOT/name).read_bytes()
            self.assertTrue(data.startswith(b"@echo off\r\n"))
            self.assertNotIn(b"\n",data.replace(b"\r\n",b""))

    @unittest.skipUnless(os.name=="nt","仅在 Windows 运行批处理")
    def test_offline_batch_to_hidden_window(self):
        script=ROOT/"离线预览.bat"
        text=script.read_text(encoding="utf8")
        self.assertIn('"main.py" --offline',text)
        self.assertNotIn("bootstrap",text)
        self.assertNotIn("runas",text.lower())
        env=dict(os.environ,GARRISON_OFFLINE_CHECK="1",TEMP=str(ROOT/"local/tmp"),TMP=str(ROOT/"local/tmp"))
        result=subprocess.run([env["COMSPEC"],"/d","/c",str(script)],cwd=ROOT/"tests",env=env,
                      stdout=subprocess.PIPE,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,
                      timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stdout)
        self.assertIn(b"OFFLINE_UI_OK",result.stdout)
