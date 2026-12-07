import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from config import APP_ROOT, load_config


class ConfigTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "config.yml").write_text(
            "default:\n"
            "  storage_path: /legacy/storage\n"
            "  main_log_file: /legacy/logs/{DATE}_main.log\n"
            "  database_details:\n"
            "    database: base\n"
            "    collection: flights\n"
            "    auth_mechanism: SCRAM-SHA-256\n",
            encoding="utf-8",
        )
        (self.root / "sandbox.config.yml").write_text(
            "storage_path: /overlay/storage\n"
            "database_details:\n"
            "  database: overlay\n",
            encoding="utf-8",
        )
        self.env = {"APP_CONFIG_DIR": str(self.root), "ENVIRONMENT": "sandbox"}

    def test_overlay_preserves_unmodified_nested_defaults(self):
        cfg = load_config(self.env)
        self.assertEqual(cfg["storage_path"], "/overlay/storage")
        self.assertEqual(cfg["database_details"]["database"], "overlay")
        self.assertEqual(cfg["database_details"]["collection"], "flights")
        self.assertEqual(cfg["database_details"]["auth_mechanism"], "SCRAM-SHA-256")

    def test_runtime_overrides_take_precedence(self):
        frontend = self.root / "build"
        storage = self.root / "data"
        logs = self.root / "logs"
        cfg = load_config({
            **self.env,
            "APP_FRONTEND_DIR": str(frontend),
            "APP_STORAGE_DIR": str(storage),
            "APP_LOG_DIR": str(logs),
            "MONGODB_URI": "mongodb://example.invalid:27017",
            "MONGODB_DATABASE": "sandbox-db",
            "MONGODB_COLLECTION": "sandbox-flights",
        })
        self.assertEqual(cfg["frontend_dir"], str(frontend))
        self.assertEqual(cfg["storage_path"], str(storage))
        log_file = Path(cfg["main_log_file"])
        self.assertEqual(log_file.parent, logs)
        self.assertRegex(log_file.name, r"^\d{4}_\d{2}_\d{2}_main\.log$")
        self.assertEqual(cfg["database_details"]["connection_string"], "mongodb://example.invalid:27017")
        self.assertEqual(cfg["database_details"]["database"], "sandbox-db")
        self.assertEqual(cfg["database_details"]["collection"], "sandbox-flights")

    def test_default_config_is_independent_of_working_directory(self):
        original = os.getcwd()
        self.addCleanup(os.chdir, original)
        os.chdir(self.root)
        cfg = load_config({})
        self.assertEqual(cfg["frontend_dir"], str(APP_ROOT.parent / "drone-image-manipulation" / "build"))
        self.assertEqual(cfg["database_details"]["collection"], "flight-information")
        self.assertNotIn("password", cfg["database_details"])

    def test_missing_optional_overlay_uses_base(self):
        cfg = load_config({**self.env, "ENVIRONMENT": "not-present"})
        self.assertEqual(cfg["database_details"]["database"], "base")

    def test_missing_required_base_is_not_silently_ignored(self):
        with self.assertRaises(FileNotFoundError):
            load_config({"APP_CONFIG_DIR": str(self.root / "missing")})

    def test_empty_overrides_are_rejected(self):
        for key in ("APP_STORAGE_DIR", "APP_LOG_DIR", "APP_FRONTEND_DIR",
                    "MONGODB_URI", "MONGODB_DATABASE", "MONGODB_COLLECTION",
                    "ENVIRONMENT", "APP_CONFIG_DIR"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                load_config({**self.env, key: " "})

    def test_invalid_environment_name_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "ENVIRONMENT"):
            load_config({**self.env, "ENVIRONMENT": "../outside"})

    def test_app1_variables_are_not_inherited(self):
        cfg = load_config({**self.env, "DPU_MONGODB_CONNECTION_STRING": "mongodb://example.invalid",
                           "DPU_MONGODB_DATABASE": "app1"})
        self.assertNotIn("connection_string", cfg["database_details"])
        self.assertEqual(cfg["database_details"]["database"], "overlay")


if __name__ == "__main__":
    unittest.main()
