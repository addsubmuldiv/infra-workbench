"""Read the launching user's VS Code folder history locally, without caching it."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import quote, unquote, urlsplit


def history_databases():
    home = Path.home()
    yield home / '.vscode-shared/sharedStorage/state.vscdb'
    if sys.platform == 'win32':
        root = Path(os.environ.get('APPDATA') or home / 'AppData/Roaming')
    elif sys.platform == 'darwin':
        root = home / 'Library/Application Support'
    else:
        root = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config')
    yield root / 'Code/User/globalStorage/state.vscdb'


def _read_history(path):
    uri = path.as_uri() + '?mode=ro'
    # A checkpointed WAL database in a read-only directory cannot create
    # sidecars. Never ignore an existing WAL containing newer entries.
    wal = path.with_name(path.name + '-wal')
    with path.open('rb') as source:
        wal_mode = source.read(20)[18:] == b'\x02\x02'
    if wal_mode and not wal.exists():
        uri += '&immutable=1'
    with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
        row = db.execute(
            "SELECT value FROM ItemTable WHERE key = 'history.recentlyOpenedPathsList'"
        ).fetchone()
    return json.loads(row[0]) if row else None


def _folder_uri(entry, target):
    if not isinstance(entry, dict) or entry.get('remoteAuthority', target) != target:
        return None
    uri = entry.get('folderUri')
    if not isinstance(uri, str) or not uri.startswith('vscode-remote://'):
        return None
    if re.search(r'[\x00-\x20\x7f?#]|%(?![0-9a-fA-F]{2})', uri):
        return None
    try:
        parts = urlsplit(uri)
        if unquote(parts.netloc, errors='strict') != target:
            return None
        path = unquote(parts.path, errors='strict')
        if not path.startswith('/') or re.search(r'[\x00-\x1f\x7f]', path):
            return None
        return 'vscode-remote://' + quote(target, safe='+') + quote(path, safe='/')
    except ValueError:
        return None


def recent_folder_uri(target):
    try:
        for path in history_databases():
            if not path.is_file():
                continue
            history = _read_history(path)
            if history is None:
                continue
            entries = history.get('entries') if isinstance(history, dict) else None
            if isinstance(entries, list):
                for entry in entries:
                    folder = _folder_uri(entry, target)
                    if folder:
                        return folder
            # A cleared or unrelated shared history supersedes the old store.
            break
    except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError):
        pass  # History is optional. Keep normal Remote - SSH launch available.
    return None
