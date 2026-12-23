"""Private R2 persistence for Actions; only standard library + AWS CLI."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
import tarfile
import tempfile

PREFIX = 'radar-state/'
LATEST = PREFIX + 'latest.json'
REQUIRED_TABLES = {'items', 'snaps', 'runs', 'topics', 'briefs', 'deeps'}


def sha256(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


class R2:
    def __init__(self):
        self.bucket = os.environ['R2_BUCKET']
        self.endpoint = os.environ['R2_ENDPOINT']
        if not self.endpoint.startswith('https://'):
            raise ValueError('R2_ENDPOINT must be HTTPS')

    def cli(self, *args):
        return subprocess.check_output(['aws', '--endpoint-url', self.endpoint, '--region', 'auto', '--no-cli-pager', *args], text=True)

    def exists(self, prefix, exact=False):
        result = json.loads(self.cli('s3api', 'list-objects-v2', '--bucket', self.bucket, '--prefix', prefix, '--max-keys', '1', '--no-paginate', '--output', 'json'))
        return any(not exact or x['Key'] == prefix for x in result.get('Contents', []))

    def get(self, key, path):
        self.cli('s3', 'cp', f's3://{self.bucket}/{key}', str(path), '--only-show-errors')

    def put(self, key, path):
        self.cli('s3', 'cp', str(path), f's3://{self.bucket}/{key}', '--only-show-errors')


def check_db(path):
    if not path.is_file():
        raise ValueError('Missing radar.db')
    with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as con:
        if con.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise ValueError('SQLite quick_check failed')
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not REQUIRED_TABLES <= tables:
            raise ValueError('Unexpected SQLite schema')


def restore(store, data, initialize=False):
    if data.exists() and any(data.iterdir()):
        raise ValueError('Restore destination is not empty')
    if not store.exists(LATEST, exact=True):
        if not initialize or store.exists(PREFIX):
            raise ValueError('Missing state pointer. Refusing to reset history; recover backup or explicitly initialize an empty prefix.')
        data.mkdir(parents=True, exist_ok=True)
        print('Explicit first-run initialization of empty state prefix')
        return
    if initialize:
        raise ValueError('State already exists; use run, not initialize')
    with tempfile.TemporaryDirectory(dir=data.parent) as tmp:
        tmp = Path(tmp)
        pointer, archive, staged = tmp / 'pointer.json', tmp / 'state.tar.gz', tmp / 'data'
        store.get(LATEST, pointer)
        meta = json.loads(pointer.read_text())
        key = meta['key']
        if meta['version'] != 1 or not re.fullmatch(r'radar-state/snapshots/[0-9]+-[0-9]+\.tar\.gz', key):
            raise ValueError('Invalid state pointer')
        store.get(key, archive)
        if archive.stat().st_size != meta['size'] or sha256(archive) != meta['sha256']:
            raise ValueError('State archive checksum mismatch')
        staged.mkdir()
        with tarfile.open(archive, 'r:gz') as tar:
            members = tar.getmembers()
            for member in members:
                p = PurePosixPath(member.name)
                if p.is_absolute() or '..' in p.parts or not p.parts or (p.parts[0] != 'site' and p.parts != ('radar.db',)) or not (member.isfile() or member.isdir()):
                    raise ValueError('Unsafe archive member')
            tar.extractall(staged, members=members, filter='data')
        check_db(staged / 'radar.db')
        if not (staged / 'site/index.html').is_file():
            raise ValueError('Missing restored site')
        if data.exists():
            data.rmdir()
        staged.rename(data)
    print('Restored verified private state:', key)


def save(store, data, run_id):
    if not re.fullmatch(r'[0-9]+-[0-9]+', run_id):
        raise ValueError('Invalid run identity')
    check_db(data / 'radar.db')
    site = data / 'site'
    if not (site / 'index.html').is_file():
        raise ValueError('No rendered index')
    for p in site.rglob('*'):
        if p.is_symlink() or not (p.is_file() or p.is_dir()):
            raise ValueError('Unexpected site file type')
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        snapshot = tmp / 'radar.db'
        with sqlite3.connect((data / 'radar.db').resolve().as_uri() + '?mode=ro', uri=True) as src, sqlite3.connect(snapshot) as dst:
            src.backup(dst)
        check_db(snapshot)
        archive = tmp / 'state.tar.gz'
        with tarfile.open(archive, 'w:gz') as tar:
            tar.add(snapshot, arcname='radar.db')
            tar.add(site, arcname='site')
        key = PREFIX + 'snapshots/' + run_id + '.tar.gz'
        if store.exists(key, exact=True):
            raise ValueError('Snapshot key already exists')
        store.put(key, archive)
        meta = {'version': 1, 'key': key, 'size': archive.stat().st_size, 'sha256': sha256(archive)}
        pointer = tmp / 'latest.json'
        pointer.write_text(json.dumps(meta), encoding='utf-8')
        # Update the small pointer only after the complete immutable archive is uploaded.
        store.put(LATEST, pointer)
    print('Saved private state:', key)


def validate_result(data):
    check_db(data / 'radar.db')
    from datetime import datetime, timezone, timedelta
    day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    with sqlite3.connect((data / 'radar.db').resolve().as_uri() + '?mode=ro', uri=True) as con:
        row = con.execute('SELECT payload FROM briefs WHERE day=?', (day,)).fetchone()
    if not row or not (data / 'site/index.html').is_file():
        raise ValueError('No current Beijing-day report')
    stats = json.loads(row[0]).get('stats', {})
    if not stats.get('items'):
        raise ValueError('No collected items; refusing to replace saved state')
    if stats.get('errors') or any(v.get('error') for v in (stats.get('collect') or {}).values()):
        print('::warning::Radar report has partial failures. Inspect the Actions log.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=['restore', 'initialize', 'save', 'validate'])
    args = parser.parse_args()
    data = Path(os.environ['RADAR_DATA_DIR']).resolve()
    if args.operation == 'validate':
        validate_result(data)
    elif args.operation == 'save':
        save(R2(), data, os.environ['GITHUB_RUN_ID'] + '-' + os.environ['GITHUB_RUN_ATTEMPT'])
    else:
        restore(R2(), data, initialize=args.operation == 'initialize')


if __name__ == '__main__':
    main()
