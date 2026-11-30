"""From the project folder, run: python -m unittest -v test_access_control"""

import secrets
import sqlite3
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import app as gallery


class GalleryAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_password = secrets.token_urlsafe(24)
        cls.password_hash = generate_password_hash(cls.test_password)

    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        folder = Path(resources.enter_context(TemporaryDirectory()))
        test_database = folder / "gallery-test.db"
        resources.enter_context(patch.object(gallery, "DATABASE", str(test_database)))
        resources.enter_context(
            patch.dict(gallery.app.config, TESTING=True, SECRET_KEY=secrets.token_hex(32))
        )

        # Copy only table definitions. Each test gets one synthetic guest and empty logs.
        schema_file = Path(gallery.__file__).resolve().with_name("SecureProgramming.db")
        schema_uri = schema_file.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(schema_uri, uri=True)) as source:
            tables = source.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name IN ('user', 'audit_logs')"
            ).fetchall()
        with gallery.app.app_context():
            db = gallery.get_db()
            for (create_table,) in tables:
                db.execute(create_table)
            db.execute(
                "INSERT INTO user (username, password, name, role) VALUES (?, ?, ?, ?)",
                ("test-guest", self.password_hash, "Test Guest", "guest"),
            )
            db.commit()

        self.client = gallery.app.test_client()

    def test_signed_out_visitor_is_redirected_to_login(self):
        response = self.client.get("/admin")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers.get("Location"), "/login")

    def test_valid_guest_login_creates_guest_session(self):
        response = self.client.post(
            "/login", data={"email": "test-guest", "password": self.test_password}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers.get("Location"), "/guest")
        with self.client.session_transaction() as session:
            self.assertIn("ID", session)
            self.assertEqual(session["role"], "guest")

    def test_wrong_or_empty_password_leaves_visitor_signed_out(self):
        for password, expected_status in (("incorrect-password", 200), ("", 400)):
            with self.subTest(empty_password=(password == "")):
                client = gallery.app.test_client()
                response = client.post(
                    "/login", data={"email": "test-guest", "password": password},
                    follow_redirects=True,
                )
                self.assertEqual(response.status_code, expected_status)
                with client.session_transaction() as session:
                    self.assertNotIn("ID", session)
                    self.assertNotIn("role", session)

    def test_missing_password_field_returns_bad_request(self):
        for username in ("test-guest", "unknown-guest"):
            with self.subTest(username=username):
                response = self.client.post("/login", data={"email": username})
                self.assertEqual(response.status_code, 400)
                with self.client.session_transaction() as session:
                    self.assertNotIn("ID", session)


if __name__ == "__main__":
    unittest.main()
