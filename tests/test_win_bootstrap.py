"""不启动任何进程、窗口或系统授权对话框的启动检查。"""
from contextlib import ExitStack
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from platform_win import bootstrap as boot


class LauncherTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.dll = stack.enter_context(patch.object(boot.ctypes, "WinDLL", create=True))
        stack.enter_context(patch.object(boot.ctypes, "set_last_error", create=True))
        self.error = stack.enter_context(patch.object(boot.ctypes, "get_last_error", create=True))
        self.error.return_value = 0
        self.kernel, self.shell = Mock(), Mock()
        self.kernel.CreateMutexW.return_value = 0x1000000AB
        self.dll.side_effect = lambda name, **k: {"kernel32":self.kernel, "shell32":self.shell}[name]
        self.shell.IsUserAnAdmin.return_value = False
        self.shell.ShellExecuteW.return_value = 45
        self.created = stack.enter_context(patch.object(Path, "mkdir"))
        self.exists = stack.enter_context(patch.object(Path, "is_file", return_value=True))
        self.call = stack.enter_context(patch.object(boot.subprocess, "call", return_value=0))
        stack.enter_context(patch("builtins.print"))

    def test_no_elevation_if_entry_missing(self):
        self.exists.return_value = False
        self.assertEqual(boot.main(), 1)
        self.dll.assert_not_called()
        self.call.assert_not_called()

    def test_elevate_at_most_once(self):
        self.assertEqual(boot.main(), 0)
        self.shell.ShellExecuteW.assert_called_once()
        _, verb, executable, args, root, _ = self.shell.ShellExecuteW.call_args.args
        self.assertEqual(verb, "runas")
        self.assertEqual(executable, str(boot.PYTHON))
        self.assertEqual(root, str(boot.ROOT))
        self.assertIn("--elevated", args)
        self.assertIn("bootstrap.py", args)
        self.assertEqual(boot.main(elevated=True), 1)
        self.shell.ShellExecuteW.assert_called_once()
        self.call.assert_not_called()

    def test_cancel_does_not_start_again(self):
        self.shell.ShellExecuteW.return_value = 5
        self.assertEqual(boot.main(), 1)
        self.shell.ShellExecuteW.assert_called_once()
        self.call.assert_not_called()

    def test_admin_run_only_one_process(self):
        self.shell.IsUserAnAdmin.return_value = True
        self.assertEqual(boot.main(elevated=True), 0)
        self.shell.ShellExecuteW.assert_not_called()
        self.call.assert_called_once()
        self.assertEqual(self.call.call_args.kwargs["cwd"], str(boot.ROOT))
        args = self.call.call_args.args[0]
        self.assertEqual(args[0], str(boot.PYTHON))
        self.assertEqual(args[-1], "main.py")
        self.assertIn("-B", args)
        self.assertIn("-E", args)
        self.kernel.CloseHandle.assert_called_once_with(self.kernel.CreateMutexW.return_value)

    def test_existing_instance_blocks_second(self):
        self.shell.IsUserAnAdmin.return_value = True
        self.error.return_value = 183
        self.assertEqual(boot.main(), 1)
        self.call.assert_not_called()
        self.kernel.CloseHandle.assert_called_once_with(self.kernel.CreateMutexW.return_value)

    def test_mutex_released_if_child_failed(self):
        self.shell.IsUserAnAdmin.return_value = True
        self.call.side_effect = OSError("模拟启动失败")
        with self.assertRaises(OSError):
            boot.main()
        self.kernel.CloseHandle.assert_called_once_with(self.kernel.CreateMutexW.return_value)

    def test_bat_read_only_check(self):
        raw = (boot.ROOT / "启动小助手.bat").read_bytes()
        self.assertTrue(raw.startswith(b"@echo off\r\n"))
        source = raw.decode("utf-8")
        self.assertIn(".venv\\Scripts\\python.exe", source)
        self.assertIn("platform_win\\bootstrap.py", source)
        self.assertIn('cd /d "%~dp0"', source)
