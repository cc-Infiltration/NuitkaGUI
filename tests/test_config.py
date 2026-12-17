# -*- coding: utf-8 -*-
"""config.py 功能测试: 配置读写 / 完整性校验 / 默认字段。"""
import os
import shutil
import tempfile
import unittest

from modules import config


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.mkdtemp(prefix="nuitka_gui_cfg_")
        self._orig = (config.CONFIG_DIR, config.CONFIG_PATH)
        config.CONFIG_DIR = self._dir
        config.CONFIG_PATH = os.path.join(self._dir, "config.json")

    def tearDown(self):
        config.CONFIG_DIR, config.CONFIG_PATH = self._orig
        shutil.rmtree(self._dir, ignore_errors=True)

    def test_defaults(self):
        cfg = config.DEFAULT_CONFIG
        for key in ("script", "mode", "plugins", "data_dirs", "python", "theme"):
            self.assertIn(key, cfg)
        self.assertEqual(cfg["python"], "")
        self.assertEqual(cfg["mode"], "onefile")

    def test_missing_file_returns_defaults(self):
        self.assertEqual(config.load_config(), dict(config.DEFAULT_CONFIG))

    def test_save_load_roundtrip(self):
        cfg = dict(config.DEFAULT_CONFIG)
        cfg["script"] = os.path.join("项目", "主程序.py")
        cfg["python"] = os.path.join("C:\\", "Python312", "python.exe")
        cfg["plugins"] = ["pyside6", "tk-inter"]
        cfg["data_dirs"] = ["assets=assets"]
        config.save_config(cfg)

        self.assertTrue(os.path.isfile(config.CONFIG_PATH))
        self.assertTrue(os.path.isfile(config.CONFIG_PATH + ".sha256"))

        loaded = config.load_config()
        for key in ("script", "python", "plugins", "data_dirs"):
            self.assertEqual(loaded[key], cfg[key])

    def test_unknown_keys_dropped(self):
        cfg = dict(config.DEFAULT_CONFIG)
        cfg["not_a_real_key"] = "x"
        config.save_config(cfg)
        self.assertNotIn("not_a_real_key", config.load_config())

    def test_tampered_file_falls_back(self):
        config.save_config(dict(config.DEFAULT_CONFIG))
        with open(config.CONFIG_PATH, "ab") as f:
            f.write(b" ")  # 内容变化 → SHA-256 不匹配
        loaded = config.load_config()
        self.assertEqual(loaded, dict(config.DEFAULT_CONFIG))

    def test_corrupted_json_falls_back(self):
        with open(config.CONFIG_PATH, "w", encoding="utf-8") as f:
            f.write("{broken json")
        self.assertEqual(config.load_config(), dict(config.DEFAULT_CONFIG))

    def test_no_partial_tmp_left(self):
        config.save_config(dict(config.DEFAULT_CONFIG))
        self.assertFalse(os.path.isfile(config.CONFIG_PATH + ".tmp"))


if __name__ == "__main__":
    unittest.main()
