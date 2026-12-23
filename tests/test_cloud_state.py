import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from radar.db import SCHEMA
from scripts import radar_state as state


class FakeR2:
    def __init__(self):
        self.objects = {}
        self.fail_key = None

    def exists(self, prefix, exact=False):
        return any(k == prefix if exact else k.startswith(prefix) for k in self.objects)

    def get(self, key, path):
        path.write_bytes(self.objects[key])

    def put(self, key, path):
        if key == self.fail_key:
            raise RuntimeError('Simulated upload failure')
        self.objects[key] = path.read_bytes()


class CloudStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = FakeR2()
        self.data = self.root / 'data'
        self.data.mkdir()
        (self.data / 'site').mkdir()
        (self.data / 'site/index.html').write_text('first report')
        (self.data / 'site/data').mkdir()
        (self.data / 'site/data/history.json').write_text('historical report')
        (self.data / 'logs').mkdir()
        (self.data / 'logs/private.log').write_text('not public or archived')
        with sqlite3.connect(self.data / 'radar.db') as con:
            con.executescript(SCHEMA)
            con.execute("INSERT INTO briefs(day, created, payload) VALUES('2026-12-22', 1, '{}')")

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip_preserves_history_and_excludes_logs(self):
        state.save(self.store, self.data, '123-1')
        dest = self.root / 'restored'
        state.restore(self.store, dest)
        with sqlite3.connect(dest / 'radar.db') as con:
            self.assertEqual(con.execute('SELECT day FROM briefs').fetchone()[0], '2026-12-22')
        self.assertEqual((dest / 'site/data/history.json').read_text(), 'historical report')
        self.assertFalse((dest / 'logs').exists())
        # Next run can extend history and retain the first immutable backup.
        with sqlite3.connect(dest / 'radar.db') as con:
            con.execute("INSERT INTO briefs(day, created, payload) VALUES('2026-12-23', 2, '{}')")
        state.save(self.store, dest, '124-1')
        again = self.root / 'again'
        state.restore(self.store, again)
        with sqlite3.connect(again / 'radar.db') as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM briefs').fetchone()[0], 2)
        self.assertIn('radar-state/snapshots/123-1.tar.gz', self.store.objects)

    def test_missing_state_and_explicit_initialize(self):
        dest = self.root / 'new'
        with self.assertRaises(ValueError):
            state.restore(self.store, dest)
        state.restore(self.store, dest, initialize=True)
        self.assertFalse(any(dest.iterdir()))
        self.store.objects['radar-state/snapshots/123-1.tar.gz'] = b'old'
        with self.assertRaises(ValueError):
            state.restore(self.store, dest, initialize=True)

    def test_corrupt_archive_does_not_restore(self):
        state.save(self.store, self.data, '123-1')
        key = json.loads(self.store.objects[state.LATEST])['key']
        self.store.objects[key] = b'bad'
        dest = self.root / 'new'
        with self.assertRaises(ValueError):
            state.restore(self.store, dest)
        self.assertFalse(dest.exists())

    def test_failed_pointer_update_preserves_previous_state(self):
        state.save(self.store, self.data, '123-1')
        previous = self.store.objects[state.LATEST]
        self.store.fail_key = state.LATEST
        with self.assertRaises(RuntimeError):
            state.save(self.store, self.data, '124-1')
        self.assertEqual(self.store.objects[state.LATEST], previous)

    def test_invalid_database_does_not_publish(self):
        (self.data / 'radar.db').write_bytes(b'invalid')
        with self.assertRaises(sqlite3.DatabaseError):
            state.save(self.store, self.data, '123-1')
        self.assertNotIn(state.LATEST, self.store.objects)

    def test_reject_nonempty_destination_and_reinitialization(self):
        state.save(self.store, self.data, '123-1')
        with self.assertRaises(ValueError):
            state.restore(self.store, self.data)
        with self.assertRaises(ValueError):
            state.restore(self.store, self.root / 'new', initialize=True)


if __name__ == '__main__':
    unittest.main()
