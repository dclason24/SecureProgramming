"""Regression checks for gallery visits. Each test uses an empty, temporary database."""

import re
import secrets
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import app as gallery


class GalleryVisitTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        folder = Path(resources.enter_context(TemporaryDirectory()))
        self.path = folder / "test.db"
        resources.enter_context(patch.object(gallery, "DATABASE", str(self.path)))
        resources.enter_context(patch.dict(gallery.app.config, TESTING=True, SECRET_KEY=secrets.token_hex(32)))
        source_path = Path(gallery.__file__).with_name("SecureProgramming.db").resolve()
        with closing(sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)) as source:
            schema = source.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name IN ('user','rooms','audit_logs')"
            ).fetchall()
        with closing(sqlite3.connect(self.path)) as db, db:
            for (definition,) in schema:
                db.execute(definition)
            db.executemany(
                "INSERT INTO user (ID, username, name, password, role) VALUES (?, ?, ?, 'unused', ?)",
                [(1, 'first', 'First', 'guest'), (2, 'second', 'Second', 'guest'), (3, 'admin', 'Admin', 'admin')],
            )
            db.executemany(
                "INSERT INTO rooms (room_id, room_name, max_capacity, current_capacity) VALUES (?, ?, 10, 2)",
                [(1, 'One'), (2, 'Two'), (3, 'Three')],
            )
            db.execute("INSERT INTO audit_logs (user_id, action, outcome, person_id, ip_address) VALUES (1, 'prior event', 'success', 0, 'local')")
        self.client = self.signed_in(1)

    def signed_in(self, user_id):
        client = gallery.app.test_client()
        with client.session_transaction() as sess:
            sess.update(ID=user_id, role='admin' if user_id == 3 else 'guest', visit_browser=f'browser-{user_id}')
        return client

    def one(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql, args).fetchone()[0]

    def occupancy(self, room=1):
        return self.one('SELECT current_capacity FROM rooms WHERE room_id=?', (room,))

    def count_logs(self, action):
        return self.one('SELECT COUNT(*) FROM audit_logs WHERE action=?', (action,))

    def enter(self, client, page):
        response = client.get(page)
        self.assertEqual(response.status_code, 200)
        match = re.search(rb'data-visit-token="([^"]+)" data-exit-url="([^"]+)"', response.data)
        self.assertIsNotNone(match)
        return tuple(part.decode() for part in match.groups())

    def leave(self, client, page):
        token, url = page
        return client.post(url, data={'visit_token': token}).status_code

    def test_room_pages_count_one_entry_and_one_exit(self):
        for room in (1, 2, 3):
            with self.subTest(room=room):
                page = self.enter(self.client, f'/room{room}')
                self.assertEqual(self.occupancy(room), 3)
                self.assertEqual(self.leave(self.client, page), 204)
                self.assertEqual(self.leave(self.client, page), 204)
                self.assertEqual(self.occupancy(room), 2)
                self.assertEqual(self.count_logs(f'leaveRoom{room}'), 1)
        self.assertEqual(self.count_logs('prior event'), 1)

    def test_signed_out_pages_cannot_change_visits_or_logs(self):
        visitor = gallery.app.test_client()
        for endpoint in ('/logPageExit', '/logPageExit2', '/logPageExit3', '/logPageExit4'):
            self.assertEqual(visitor.post(endpoint).status_code, 401)
        self.assertEqual(self.one('SELECT COUNT(*) FROM audit_logs'), 1)
        self.assertEqual([self.occupancy(i) for i in (1, 2, 3)], [2, 2, 2])

    def test_exit_requires_the_matching_account_room_and_token(self):
        page = self.enter(self.client, '/room1')
        self.assertEqual(self.leave(self.signed_in(2), page), 204)
        self.assertEqual(self.leave(self.client, (page[0], '/logPageExit2')), 204)
        self.assertEqual(self.client.post(page[1]).status_code, 204)
        self.assertEqual(self.occupancy(), 3)
        self.assertEqual(self.count_logs('leaveRoom1'), 0)

    def test_refresh_and_move_ignore_old_exit_notifications(self):
        first = self.enter(self.client, '/room1')
        refresh = self.enter(self.client, '/room1')
        self.assertNotEqual(first[0], refresh[0])
        self.leave(self.client, first)
        self.assertEqual(self.occupancy(), 3)
        self.assertEqual(self.count_logs('EnterRoom1'), 1)
        second = self.enter(self.client, '/room2')
        self.leave(self.client, refresh)
        self.assertEqual((self.occupancy(1), self.occupancy(2)), (2, 3))
        self.assertEqual(self.count_logs('leaveRoom1'), 1)
        self.leave(self.client, second)
        self.assertEqual(self.occupancy(2), 2)

    def test_parallel_callbacks_close_a_visit_only_once(self):
        page = self.enter(self.client, '/room1')
        clients = [self.signed_in(1), self.signed_in(1)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(lambda client: self.leave(client, page), clients)), [204, 204])
        self.assertEqual(self.count_logs('leaveRoom1'), 1)
        self.assertEqual(self.occupancy(), 2)

    def test_dashboard_and_logout_clean_up_when_the_browser_misses_an_exit(self):
        for path in ('/guest', '/logout'):
            page = self.enter(self.client, '/room1')
            self.assertIn(self.client.get(path).status_code, (200, 302))
            self.assertEqual(self.occupancy(), 2)
            self.leave(self.client, page)
        self.assertEqual(self.count_logs('leaveRoom1'), 2)

    def test_admin_log_exit_records_one_visit_without_changing_capacity(self):
        admin = self.signed_in(3)
        page = self.enter(admin, '/log')
        self.leave(admin, page)
        self.leave(admin, page)
        self.assertEqual(self.count_logs('leaveLogPage'), 1)
        self.assertEqual(self.occupancy(), 2)
        self.assertEqual(self.client.get('/log').status_code, 403)

    def test_full_room_keeps_the_previous_visit(self):
        first = self.enter(self.client, '/room1')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE rooms SET current_capacity=max_capacity WHERE room_id=2')
        self.assertEqual(self.client.get('/room2').status_code, 409)
        self.assertEqual(self.occupancy(), 3)
        self.assertEqual(self.count_logs('leaveRoom1'), 0)
        self.leave(self.client, first)
        self.assertEqual(self.occupancy(), 2)

    def test_audit_failure_rolls_back_exit_and_allows_a_retry(self):
        page = self.enter(self.client, '/room1')
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER temporary_failure BEFORE INSERT ON audit_logs
                          WHEN NEW.action='leaveRoom1' BEGIN SELECT RAISE(ABORT,'test failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.leave(self.client, page)
        self.assertEqual(self.occupancy(), 3)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('DROP TRIGGER temporary_failure')
        self.assertEqual(self.leave(self.client, page), 204)
        self.assertEqual(self.occupancy(), 2)
        self.assertEqual(self.count_logs('leaveRoom1'), 1)
