# coding:utf-8

# ---------------------------------------------------------------------------------
# PM-Linux面板
# ---------------------------------------------------------------------------------
# Licensed under the Apache License 2.0. See LICENSE and NOTICE.
# ---------------------------------------------------------------------------------

"""Installed revision of a plugin, so the app store can tell that a plugin changed after it was installed.

The revision is a digest of what the plugin's installer deploys: install.sh, the installed version's
versions/<version>/ directory, configuration templates and other plugin files, plus the release that
info.json lists for that version. Files the panel reads live from the plugin directory (Python callback
modules, the plugin page index.html and js/, icons, docs, tests) take effect without reinstalling and are
left out, so changing them never asks for an update.

A successful install/update task writes the revision it was queued with; nothing else does.
"""

import hashlib
import json
import os
import re
import threading

NAME = re.compile(r'^[A-Za-z0-9_.\-]+$')
VERSION = re.compile(r'^[A-Za-z0-9_.\-]*$')
REVISION = re.compile(r'^[0-9a-f]{64}$')

SKIP_DIRS = {'__pycache__', 'js', 't', 'tests', 'bak', '.git'}
SKIP_SUFFIXES = ('.py', '.pyc', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.ico', '.md')
SKIP_FILES = {'info.json', 'index.html'}

_cache = {}
_cache_lock = threading.Lock()


def _check(name, version):
    if not isinstance(name, str) or not NAME.match(name) or name in ('.', '..'):
        raise ValueError('invalid plugin name')
    if not isinstance(version, str) or not VERSION.match(version) or version in ('.', '..'):
        raise ValueError('invalid plugin version')


def release(info, version):
    """The upstream release info.json lists for an installed version ('' when it lists none)."""
    releases = info.get('release_versions')
    if isinstance(releases, dict) and isinstance(releases.get(version), str):
        return releases[version]
    versions, updates = info.get('versions'), info.get('updates')
    if isinstance(versions, list) and isinstance(updates, list) and version in versions:
        index = versions.index(version)
        if index < len(updates) and isinstance(updates[index], str):
            return updates[index]
    return ''


def _files(plugin_dir, version):
    """(relative path, absolute path) of every deployable file, in a stable order."""
    found = []
    for root, dirs, names in os.walk(plugin_dir):
        rel_root = os.path.relpath(root, plugin_dir)
        parts = [] if rel_root == '.' else rel_root.split(os.sep)
        keep = []
        for d in dirs:
            path = os.path.join(root, d)
            if d in SKIP_DIRS or d.startswith('.') or os.path.islink(path):
                continue
            # Only the installed version's installer belongs to this installation.
            if parts == ['versions'] and d != version:
                continue
            keep.append(d)
        dirs[:] = sorted(keep)
        for n in names:
            path = os.path.join(root, n)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            if not parts and n in SKIP_FILES:
                continue
            if n.startswith('.') or n.lower().endswith(SKIP_SUFFIXES):
                continue
            found.append(('/'.join(parts + [n]), path))
    return sorted(found)


def current(plugin_dir, version, info):
    """Digest of the plugin's deployable files for this version and its listed release."""
    files = _files(plugin_dir, version)
    signature = [release(info, version)]
    for rel, path in files:
        st = os.stat(path)
        signature.append((rel, st.st_size, st.st_mtime_ns))
    key = (plugin_dir, version, json.dumps(signature))
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    digest = hashlib.sha256()
    digest.update(b'release\0' + signature[0].encode('utf-8') + b'\0')
    for rel, path in files:
        digest.update(b'file\0' + rel.encode('utf-8') + b'\0')
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                digest.update(chunk)
        digest.update(b'\0')
    value = digest.hexdigest()
    with _cache_lock:
        if len(_cache) > 512:
            _cache.clear()
        _cache[key] = value
    return value


def record_path(record_dir, name, version, coexist):
    _check(name, version)
    return os.path.join(record_dir, name + '-' + version if coexist else name)


def recorded(record_dir, name, version, coexist):
    """(version, revision) written when this installation was installed or last updated, or None."""
    path = record_path(record_dir, name, version, coexist)
    try:
        if os.path.islink(path):
            return None
        with open(path, 'r') as f:
            parts = f.read().split()
    except (OSError, UnicodeDecodeError):
        return None
    if len(parts) == 2 and REVISION.match(parts[1]):
        return ('' if parts[0] == '-' else parts[0]), parts[1]
    return None


def write(record_dir, name, version, coexist, revision):
    if not REVISION.match(revision):
        raise ValueError('invalid revision')
    path = record_path(record_dir, name, version, coexist)
    os.makedirs(record_dir, mode=0o700, exist_ok=True)
    tmp = path + '.tmp'
    if os.path.islink(tmp):
        os.unlink(tmp)
    with open(tmp, 'w') as f:
        f.write((version or '-') + ' ' + revision + '\n')
    os.replace(tmp, path)


def forget(record_dir, name, version, coexist):
    try:
        os.unlink(record_path(record_dir, name, version, coexist))
    except FileNotFoundError:
        pass


def state(record_dir, plugin_dir, name, version, coexist, info, idle):
    """True when the plugin changed since this installation was installed or last updated.

    An installation from before revisions were recorded has no record: once no task is running for it,
    its current revision becomes the baseline, and later plugin changes are reported from then on.
    """
    now = current(plugin_dir, version, info)
    saved = recorded(record_dir, name, version, coexist)
    if saved is None:
        if idle:
            write(record_dir, name, version, coexist, now)
        return False
    return saved != (version, now)


def record_command(python_bin, script, record_dir, name, version, coexist, revision):
    """Argument list that writes a revision once an install task succeeded."""
    _check(name, version)
    if not REVISION.match(revision):
        raise ValueError('invalid revision')
    return [python_bin, script, 'record', record_dir, name, version or '-', '1' if coexist else '0', revision]


def main(argv):
    if len(argv) != 7 or argv[1] != 'record':
        return 2
    record_dir, name, version, coexist, revision = argv[2:]
    write(record_dir, name, '' if version == '-' else version, coexist == '1', revision)
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(main(sys.argv))
