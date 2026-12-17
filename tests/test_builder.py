# -*- coding: utf-8 -*-
"""builder.py 功能测试: 命令构造 / 高级参数过滤 / 解释器覆盖。"""
import os
import tempfile
import unittest

from modules import builder

FAKE_PY = os.path.normpath(os.path.join("C:\\", "fake", "python.exe"))


class BuildCommandTest(unittest.TestCase):
    """build_command 只验证本工具生成的参数, 不依赖真实 Nuitka。"""

    def setUp(self):
        self._orig_resolve = builder.resolve_python
        builder.resolve_python = lambda: FAKE_PY

    def tearDown(self):
        builder.resolve_python = self._orig_resolve

    def test_onefile_flags(self):
        cmd, blocked = builder.build_command({"mode": "onefile"})
        self.assertEqual(cmd[0], FAKE_PY)
        self.assertIn("--standalone", cmd)
        self.assertIn("--onefile", cmd)
        self.assertIn("--assume-yes-for-downloads", cmd)
        self.assertEqual(blocked, [])

    def test_onedir_flags(self):
        cmd, _ = builder.build_command({"mode": "onedir"})
        self.assertIn("--standalone", cmd)
        self.assertNotIn("--onefile", cmd)

    def test_module_flags(self):
        cmd, _ = builder.build_command({"mode": "module"})
        self.assertIn("--module", cmd)
        self.assertNotIn("--standalone", cmd)

    def test_console_flag_only_on_windows(self):
        cmd, _ = builder.build_command({"console": False})
        self.assertEqual("--windows-console-mode=disable" in cmd, os.name == "nt")

    def test_extra_args_ui_flags_blocked(self):
        cmd, blocked = builder.build_command({
            "mode": "onefile",
            "extra_args": "--onefile --jobs=8 --python-flag=no_site",
        })
        self.assertIn("--python-flag=no_site", cmd)
        self.assertIn("--onefile", blocked)
        self.assertIn("--jobs", blocked)
        # UI 自己生成的 --onefile 不能被重复追加
        self.assertEqual(cmd.count("--onefile"), 1)
        self.assertNotIn("--jobs=8", cmd)

    def test_extra_args_value_form_blocked(self):
        cmd, blocked = builder.build_command({
            "extra_args": "--output-dir build_tmp"})
        self.assertIn("--output-dir", blocked)
        self.assertNotIn("build_tmp", cmd)

    def test_extra_args_split(self):
        self.assertEqual(builder._split_extra(""), [])
        args = builder._split_extra("--python-flag=no_site --include-module=utils")
        self.assertEqual(args, ["--python-flag=no_site", "--include-module=utils"])

    def test_sanitize_version(self):
        self.assertEqual(builder._sanitize_version("V1.2.3"), "1.2.3")
        self.assertEqual(builder._sanitize_version(" 2.0 "), "2.0")
        self.assertEqual(builder._sanitize_version("abc"), "")

    def test_windows_metadata_flags(self):
        cmd, _ = builder.build_command({"file_version": "V1.0.0",
                                        "company_name": "Acme"})
        self.assertEqual("--file-version=1.0.0" in cmd, os.name == "nt")
        self.assertEqual("--company-name=Acme" in cmd, os.name == "nt")

    def test_mask_path_arg(self):
        if os.name == "nt":
            p = os.path.join("C:\\", "a", "b.py")
        else:
            p = "/a/b.py"
        self.assertEqual(builder._mask_path_arg(p), "b.py")
        self.assertEqual(builder._mask_path_arg("--icon=%s" % p), "--icon=b.py")
        self.assertEqual(builder._mask_path_arg("--jobs=4"), "--jobs=4")

    def test_is_onefile_temp(self):
        tmp = os.path.join(tempfile.gettempdir(), "onefile_abc", "app.exe")
        self.assertTrue(builder._is_onefile_temp(tmp))
        self.assertFalse(builder._is_onefile_temp(
            os.path.join(os.path.expanduser("~"), "app.exe")))


class PythonOverrideTest(unittest.TestCase):
    """手选解释器必须优先于自动探测, 并作用于最终命令。"""

    def tearDown(self):
        builder.set_python_override(None)

    def test_override_used_by_resolve_and_build(self):
        custom = os.path.normpath(os.path.join("D:\\", "py312", "python.exe"))
        builder.set_python_override(custom)
        self.assertEqual(builder.resolve_python(), custom)
        cmd, _ = builder.build_command({"mode": "onefile"})
        self.assertEqual(cmd[0], custom)

    def test_clear_override_restores_auto(self):
        builder.set_python_override(os.path.normpath("D:\\py312\\python.exe"))
        builder.set_python_override(None)
        resolved = builder.resolve_python()
        # 自动探测结果不可能是刚才手选的路径
        self.assertNotEqual(resolved, os.path.normpath("D:\\py312\\python.exe"))


if __name__ == "__main__":
    unittest.main()
