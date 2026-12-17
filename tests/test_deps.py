# -*- coding: utf-8 -*-
"""deps.py 功能测试: 解释器发现 / 版本解析 / 插件名静态提取 / 智能勾选建议。"""
import os
import re
import shutil
import sys
import tempfile
import unittest

from modules import deps


class VersionKeyTest(unittest.TestCase):
    def test_numeric_sort(self):
        items = ["3.8.6", "3.12.3", "3.9.1"]
        self.assertEqual(sorted(items, key=deps._version_key),
                         ["3.8.6", "3.9.1", "3.12.3"])


class ExtractPluginNameTest(unittest.TestCase):
    def test_valid_name(self):
        src = 'plugin_name = "pyqt6"\n'
        self.assertEqual(deps._extract_plugin_names(src), {"pyqt6"})

    def test_illegal_names_rejected(self):
        for bad in ('plugin_name = "bad/../name"',
                    'plugin_name = "Upper"',
                    'plugin_name = "with space"',
                    'plugin_name = 123'):
            self.assertEqual(deps._extract_plugin_names(bad), set(), bad)

    def test_syntax_error_returns_empty(self):
        self.assertEqual(deps._extract_plugin_names("def broken(:"), set())


class PythonDiscoveryTest(unittest.TestCase):
    def test_find_pythons(self):
        pythons = deps.find_pythons()
        self.assertIsInstance(pythons, list)
        self.assertTrue(pythons, "至少应发现当前解释器")
        for info in pythons:
            self.assertIn("path", info)
            self.assertIn("version", info)
            self.assertIn("source", info)
            self.assertTrue(os.path.isfile(info["path"]))
            self.assertRegex(info["version"], r"^\d+\.\d+")
            self.assertNotEqual(os.path.basename(info["path"]).lower(), "py.exe")
        paths = {os.path.normcase(os.path.abspath(i["path"])) for i in pythons}
        self.assertIn(os.path.normcase(os.path.abspath(sys.executable)), paths)

    def test_versions_sorted_desc(self):
        versions = [i["version"] for i in deps.find_pythons()]
        keys = [deps._version_key(v) for v in versions]
        self.assertEqual(keys, sorted(keys, reverse=True))

    def test_check_python_reports_interpreter(self):
        text = deps.check_python()
        self.assertTrue(text.startswith(sys.version.split()[0]), text)
        if deps.resolve_python():
            self.assertIn("(", text)


class PluginScanTest(unittest.TestCase):
    def test_list_plugins_shape(self):
        names = deps.list_nuitka_plugins()
        self.assertIsInstance(names, set)
        for name in names:
            self.assertTrue(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name), name)


class SuggestPluginsTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.mkdtemp(prefix="nuitka_gui_ast_")

    def tearDown(self):
        shutil.rmtree(self._dir, ignore_errors=True)

    def _write(self, name, text):
        path = os.path.join(self._dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_suggest_with_relative_import(self):
        main = self._write("main.py",
                           "import tkinter\nfrom . import helper\n")
        self._write("helper.py", "import PySide6\n")
        suggested = deps.suggest_plugins_from_imports(main)
        self.assertIn("tk-inter", suggested)
        self.assertIn("pyside6", suggested)

    def test_bad_script_returns_empty(self):
        main = self._write("broken.py", "def broken(:\n")
        self.assertEqual(deps.suggest_plugins_from_imports(main), set())

    def test_missing_script_returns_empty(self):
        missing = os.path.join(self._dir, "nope.py")
        self.assertEqual(deps.suggest_plugins_from_imports(missing), set())


if __name__ == "__main__":
    unittest.main()
