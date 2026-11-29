"""Run from the project folder with: python -m unittest -v test_access_control"""

import unittest
from unittest.mock import patch

import app as gallery


class AdminAccessTests(unittest.TestCase):
    def test_signed_out_visitor_is_redirected_to_login(self):
        # Use a fresh browser session and keep test traffic out of the gallery database.
        with patch.object(gallery, "DATABASE", ":memory:"), patch.object(gallery, "log_activity"):
            client = gallery.app.test_client()
            response = client.get("/admin", follow_redirects=False)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers.get("Location"), "/login")


if __name__ == "__main__":
    unittest.main()
