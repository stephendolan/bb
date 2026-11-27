import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import shutil
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('migration', Path(__file__).with_name('restore-managed-account-pool.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class RestoreTests(unittest.TestCase):
    def test_restores_deleted_credentials_settings_quota_and_pins(self):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            source = data / 'plugins' / m.PLUGIN
            (source / 'secrets').mkdir(parents=True)
            (source / 'secrets/auth.json').write_text('fixture-login')
            root = data / 'source'
            root.mkdir()
            (root / 'package.json').write_text('{}')
            with m.closing(sqlite3.connect(source / 'data.db')) as db:
                db.execute('CREATE TABLE pool_thread_affinity(affinity_key TEXT,account_id TEXT)')
                db.execute("INSERT INTO pool_thread_affinity VALUES('session-one','account-one')")
                db.commit()
            with m.closing(sqlite3.connect(data / 'bb.db')) as db:
                for table in ('plugin_kv','plugin_settings','plugin_schedules'):
                    db.execute(f'CREATE TABLE {table}(plugin_id TEXT,key TEXT,value TEXT)')
                    db.execute(f'INSERT INTO {table} VALUES(?,?,?)',(m.PLUGIN,'fixture','preserved'))
                db.commit()
            backup = data / 'backup'
            m.snapshot(data, root, backup)
            shutil.rmtree(source)
            with m.closing(sqlite3.connect(data / 'bb.db')) as db:
                for table in ('plugin_kv','plugin_settings','plugin_schedules'):
                    db.execute(f'DELETE FROM {table}')
                db.commit()
            m.restore(data, backup)
            self.assertEqual((source / 'secrets/auth.json').read_text(),'fixture-login')
            with m.closing(sqlite3.connect(source / 'data.db')) as db:
                self.assertEqual(db.execute('SELECT * FROM pool_thread_affinity').fetchall(),[('session-one','account-one')])
            with m.closing(sqlite3.connect(data / 'bb.db')) as db:
                for table in ('plugin_kv','plugin_settings','plugin_schedules'):
                    self.assertEqual(db.execute(f'SELECT key,value FROM {table}').fetchall(),[('fixture','preserved')])
            (source / 'secrets/auth.json').write_text('refreshed-login')
            m.restore(data, backup)
            self.assertEqual((source / 'secrets/auth.json').read_text(),'refreshed-login')
            registered = [True]
            def fake_cli(*args):
                if args == ('status',): return {'dataDir': str(data)}
                if args == ('plugin','list'):
                    return {'plugins': [{'id':m.PLUGIN,'source':'path:'+str(root),'rootDir':str(root)}] if registered[0] else []}
                if args == ('pool','status'): return {'accepting':True,'accounts':[{'id':'account-one'}]}
                if args == ('pool','config'): return {'config':{'selectionMode':'least-usage','balanceThreshold':.05}}
                if args[:2] == ('plugin','remove'):
                    registered[0] = False
                    shutil.rmtree(source)
                    with m.closing(sqlite3.connect(data / 'bb.db')) as db:
                        for table in ('plugin_kv','plugin_settings','plugin_schedules'): db.execute(f'DELETE FROM {table}')
                        db.commit()
                if args[:2] == ('plugin','install'):
                    if args[2] == m.SOURCE: raise RuntimeError('Git network failure')
                    registered[0] = True
                return {}
            with patch.object(m,'cli',fake_cli):
                with self.assertRaisesRegex(RuntimeError,'Git network failure'): m.main()
            self.assertEqual(registered, [True])
            self.assertEqual((source / 'secrets/auth.json').read_text(),'refreshed-login')
            with m.closing(sqlite3.connect(source / 'data.db')) as db:
                self.assertEqual(db.execute('SELECT * FROM pool_thread_affinity').fetchall(),[('session-one','account-one')])


if __name__ == '__main__':
    unittest.main()
