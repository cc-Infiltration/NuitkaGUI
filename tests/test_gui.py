# -*- coding: utf-8 -*-
"""GUI 功能测试: 页签构建 / 日志跳转 / Nuitka 缺失置灰 / 配置收集。

使用 offscreen 平台无头运行, 不依赖真实显示器。
"""
import os
import shutil
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # 未安装 PySide6 时跳过全部 GUI 用例
    QApplication = None

from modules import config


@unittest.skipUnless(QApplication is not None, "需要安装 PySide6")
class GuiFunctionalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 隔离配置目录, 不污染真实用户配置
        cls._cfg_dir = tempfile.mkdtemp(prefix="nuitka_gui_ui_")
        cls._cfg_orig = (config.CONFIG_DIR, config.CONFIG_PATH)
        config.CONFIG_DIR = cls._cfg_dir
        config.CONFIG_PATH = os.path.join(cls._cfg_dir, "config.json")

        cls.app = QApplication.instance() or QApplication([])
        from modules.app import NuitkaGUI
        cls.win = NuitkaGUI()
        cls.win.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.app.processEvents()
        config.CONFIG_DIR, config.CONFIG_PATH = cls._cfg_orig
        shutil.rmtree(cls._cfg_dir, ignore_errors=True)

    def setUp(self):
        self.win.log_text.clear()

    def test_all_tabs_built(self):
        from modules.app import TAB_SPECS
        self.win._ensure_all_tabs()
        titles = [self.win.tabs.tabText(i) for i in range(self.win.tabs.count())]
        self.assertEqual(titles, [title for title, _ in TAB_SPECS])
        self.assertIn("解释器", titles)
        self.assertTrue(hasattr(self.win, "lst_pythons"))

    def test_jump_to_first_error(self):
        self.win._log("普通日志行", "normal")
        self.win._log("FATAL: boom", "error")
        self.win._jump_to_first_error()  # 回归: 曾因 doc.block() 不存在报错
        self.assertIn("FATAL", self.win.log_text.textCursor().block().text())

    def test_build_button_gated_by_nuitka(self):
        base = [
            ("Python 版本", "ok", "3.12.3", ""),
            ("onefile 压缩 (zstandard)", "ok", "0.22", ""),
        ]
        self.win._on_env_result(base + [("Nuitka", "error", "未检测到", "请安装")])
        self.assertFalse(self.win.btn_start.isEnabled())
        self.assertTrue(self.win.btn_start.toolTip())

        self.win._on_env_result(base + [("Nuitka", "ok", "4.3.4", "")])
        self.assertTrue(self.win.btn_start.isEnabled())
        self.assertEqual(self.win.btn_start.toolTip(), "")

    def test_env_error_status(self):
        items = [("Nuitka", "error", "未检测到", "请安装")]
        self.win._on_env_result(items)
        self.assertEqual(self.win.env_nuitka_ok, False)

    def test_collect_config(self):
        self.win.ed_script.setText("demo.py")
        cfg = self.win._collect_config()
        self.assertEqual(cfg["script"], "demo.py")
        self.assertIn("python", cfg)
        self.assertEqual(cfg["python"], self.win._python_choice)
        self.assertEqual(cfg["theme"], self.win.theme)

    def test_python_choice_roundtrip(self):
        self.win._set_python_choice("")
        self.assertEqual(self.win._python_choice, "")
        self.assertEqual(self.win._collect_config()["python"], "")


if __name__ == "__main__":
    unittest.main()
