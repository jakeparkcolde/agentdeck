"""Read local Orca-managed linked Git worktrees through the public CLI."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from config import CFG

CLI = (CFG.get('worktrees') or {}).get('orca_cli', '/Applications/Orca.app/Contents/Resources/bin/orca')


def call(*args: str) -> dict:
    result = subprocess.run([CLI, *args, '--environment', 'local', '--json'],
                            capture_output=True, text=True, timeout=20)
    payload = json.loads(result.stdout)
    if result.returncode or payload.get('ok') is not True:
        raise ValueError('Orca query failed')
    return payload['result']


def git(path: str, *args: str) -> str:
    return subprocess.run(['git', '-C', path, *args], capture_output=True, text=True,
                          timeout=5, check=True).stdout.strip()


def collect():
    from hook_agents import _scan
    from worktrees import Worktree, ORDER
    try:
        result = call('worktree', 'list', '--limit', '10000')
        rows = result['worktrees']
        if not isinstance(rows, list) or result.get('truncated'):
            return None
        records = _scan(None)
        items = []
        for row in rows:
            # Main checkouts and plain folder workspaces are not separate worktrees.
            if row.get('hostId') != 'local':
                continue
            path = row['path']
            if not Path(path, '.git').is_file():
                continue
            status = git(path, 'status', '--porcelain=v1', '-z')
            # Rename entries have a second path; count status records, not paths.
            chunks, dirty, i = status.split('\0'), 0, 0
            while i < len(chunks) and chunks[i]:
                entry = chunks[i]
                dirty += 1
                i += 2 if 'R' in entry[:2] or 'C' in entry[:2] else 1
            last = git(path, 'log', '-1', '--format=%ct')
            common = Path(git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
            agents = [r for r in records if os.path.realpath(r.get('cwd', '')) == os.path.realpath(path)
                      or os.path.realpath(r.get('cwd', '')).startswith(os.path.realpath(path) + os.sep)]
            items.append(Worktree(path=path, repo=common.parent.name,
                                  name=row.get('displayName') or Path(path).name,
                                  branch=row.get('branch') or '', dirty=dirty,
                                  age_h=(time.time() - int(last)) / 3600 if last else None,
                                  base='', ahead=None, agents=agents, source='orca',
                                  selector='id:' + row['id']))
        return sorted(items, key=lambda w: (ORDER[w.state], w.repo, w.name))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return None


def activate(selector: str) -> bool:
    try:
        call('worktree', 'activate', '--worktree', selector)
        return True
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return False
