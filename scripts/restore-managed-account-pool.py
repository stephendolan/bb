from contextlib import closing
from pathlib import Path
import json
import os
import shutil
import sqlite3
import subprocess
import time

PLUGIN = 'account-pool-balanced'
SOURCE = 'git:https://github.com/stephendolan/bb.git@feat/account-pool-least-usage'


def cli(*args):
    result = subprocess.run([os.environ.get('BB_CLI', 'bb'), *args, '--json'], capture_output=True, text=True, timeout=600)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return json.loads(result.stdout)


def snapshot(data, root, backup):
    backup.mkdir(parents=True, mode=0o700)
    source = data / 'plugins' / PLUGIN
    shutil.copytree(source, backup / 'files', ignore=shutil.ignore_patterns('data.db', 'data.db-wal', 'data.db-shm'))
    with closing(sqlite3.connect(source / 'data.db')) as db, closing(sqlite3.connect(backup / 'files/data.db')) as target:
        db.backup(target)
    (backup / 'files/data.db').chmod(0o600)
    shutil.copytree(root, backup / 'code', ignore=shutil.ignore_patterns('node_modules', '.git'))
    with closing(sqlite3.connect(data / 'bb.db')) as db:
        rows = {}
        for table in ('plugin_kv', 'plugin_settings', 'plugin_schedules'):
            columns = [row[1] for row in db.execute(f'PRAGMA table_info({table})')]
            rows[table] = {'columns': columns, 'rows': db.execute(f'SELECT * FROM {table} WHERE plugin_id=?', (PLUGIN,)).fetchall()}
    (backup / 'state.json').write_text(json.dumps(rows))
    (backup / 'state.json').chmod(0o600)


def restore(data, backup):
    target = data / 'plugins' / PLUGIN
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    for file in (backup / 'files').rglob('*'):
        relative = file.relative_to(backup / 'files')
        destination = target / relative
        if file.is_dir():
            destination.mkdir(parents=True, exist_ok=True, mode=0o700)
        elif not destination.exists():
            shutil.copy2(file, destination)
    state = json.loads((backup / 'state.json').read_text())
    with closing(sqlite3.connect(data / 'bb.db')) as db:
        with db:
            for table, saved in state.items():
                db.execute(f'DELETE FROM {table} WHERE plugin_id=?', (PLUGIN,))
                columns = ','.join(saved['columns'])
                placeholders = ','.join('?' for _ in saved['columns'])
                db.executemany(f'INSERT INTO {table}({columns}) VALUES({placeholders})', saved['rows'])


def main():
    data = Path(cli('status')['dataDir'])
    plugins = cli('plugin', 'list')['plugins']
    installed = next(plugin for plugin in plugins if plugin['id'] == PLUGIN)
    if not installed['source'].startswith('path:'):
        raise RuntimeError('Expected a local source; refusing an unneeded migration.')
    root = Path(installed['rootDir'])
    before = cli('pool', 'status')
    config = cli('pool', 'config')
    backup = data / 'plugin-backups' / PLUGIN / f'git-restore-{time.time_ns()}'
    cli('plugin', 'disable', PLUGIN)
    try:
        snapshot(data, root, backup)
    except Exception:
        cli('plugin', 'enable', PLUGIN)
        raise
    try:
        cli('plugin', 'remove', PLUGIN)
        restore(data, backup)
        cli('plugin', 'install', SOURCE, '--subdirectory', 'exported/account-pool-balanced', '--yes')
        after = cli('pool', 'status')
        if not after['accepting'] or {a['id'] for a in before['accounts']} != {a['id'] for a in after['accounts']}:
            raise RuntimeError('Hub health or account identity verification failed.')
        if cli('pool', 'config') != config:
            raise RuntimeError('Configuration changed during migration.')
        with closing(sqlite3.connect(backup / 'files/data.db')) as old, closing(sqlite3.connect(data / 'plugins' / PLUGIN / 'data.db')) as new:
            pins = dict(old.execute('SELECT affinity_key,account_id FROM pool_thread_affinity'))
            migrated = dict(new.execute('SELECT affinity_key,account_id FROM pool_thread_affinity'))
            if any(migrated.get(key) != account for key, account in pins.items()):
                raise RuntimeError('Saved assignments changed.')
        print(json.dumps({'ok': True, 'backup': str(backup), 'preservedPins': len(pins), 'source': cli('plugin', 'source', PLUGIN)}))
    except Exception:
        current = cli('plugin', 'list')['plugins']
        if any(p['id'] == PLUGIN for p in current):
            cli('plugin', 'disable', PLUGIN)
            latest = data / 'plugins' / PLUGIN / 'secrets'
            if latest.exists():
                shutil.copytree(latest, backup / 'latest-secrets')
            cli('plugin', 'remove', PLUGIN)
        restore(data, backup)
        if (backup / 'latest-secrets').exists():
            shutil.copytree(backup / 'latest-secrets', data / 'plugins' / PLUGIN / 'secrets', dirs_exist_ok=True)
        cli('plugin', 'install', 'path:' + str(root), '--yes')
        print('Migration failed; original local installation restored. Backup: ' + str(backup))
        raise


if __name__ == '__main__':
    main()
