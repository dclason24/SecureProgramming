"""Run with python -m unittest -v test_startup_config from the project folder."""

import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest


class StartupConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        shutil.copyfile(Path(__file__).with_name("app.py"), self.folder / "app.py")
        # Keep this test independent of the developer's environment and .env file.
        (self.folder / ".env").write_text("", encoding="utf-8")
        self.env = os.environ.copy()
        self.env.pop("SECRET_KEY", None)
        self.env.pop("PYTHON_DOTENV_DISABLED", None)

    def initialize(self):
        return subprocess.run(
            [sys.executable, "-c", "from app import app"],
            cwd=self.folder, env=self.env, capture_output=True, text=True, timeout=15,
        )

    def test_missing_or_blank_key_stops_startup(self):
        for value in (None, "", "   "):
            with self.subTest(value=value):
                if value is not None:
                    self.env["SECRET_KEY"] = value
                result = self.initialize()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("RuntimeError: Set SECRET_KEY", result.stderr)

    def test_environment_key_allows_startup(self):
        self.env["SECRET_KEY"] = secrets.token_hex(32)
        result = self.initialize()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dotenv_key_allows_startup(self):
        (self.folder / ".env").write_text(f"SECRET_KEY={secrets.token_hex(32)}\n", encoding="utf-8")
        result = self.initialize()
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
