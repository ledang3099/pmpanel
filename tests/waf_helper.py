"""Shared setup for the website firewall tests: temp runtime dir + import path."""
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest

WEB = Path(__file__).resolve().parents[1] / 'web'
if str(WEB) not in sys.path:
    sys.path.insert(0, str(WEB))


class WafTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='pmwaf-'))
        self._env = {k: os.environ.get(k) for k in ('PM_WAF_ROOT', 'PM_WAF_SERVER')}
        os.environ['PM_WAF_ROOT'] = str(self.tmp / 'pm_waf')
        os.environ['PM_WAF_SERVER'] = str(self.tmp / 'server')

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(str(self.tmp), ignore_errors=True)


# ---------------------------------------------------------------- tiny MMDB writer (tests only)

def _ctrl(dtype, size):
    if dtype <= 7:
        first = dtype << 5
        ext = b''
    else:
        first = 0
        ext = bytes([dtype - 7])
    if size < 29:
        return bytes([first | size]) + ext
    if size < 29 + 256:
        return bytes([first | 29]) + ext + bytes([size - 29])
    return bytes([first | 30]) + ext + struct.pack('>H', size - 285)


def encode(value):
    if isinstance(value, dict):
        out = _ctrl(7, len(value))
        for k, v in value.items():
            out += encode(str(k)) + encode(v)
        return out
    if isinstance(value, str):
        raw = value.encode('utf-8')
        return _ctrl(2, len(raw)) + raw
    if isinstance(value, int):
        raw = value.to_bytes(max(1, (value.bit_length() + 7) // 8), 'big') if value else b''
        return _ctrl(6, len(raw)) + raw  # uint32
    raise TypeError(value)


def build_mmdb(networks, ip_version=6, db_type='Test-Country'):
    """networks: list of (cidr, record dict). Returns MMDB bytes (24-bit records)."""
    import ipaddress
    nodes = [[None, None]]
    data = b''
    offsets = []
    for cidr, record in networks:
        offsets.append(len(data))
        data += encode(record)
    for idx, (cidr, _) in enumerate(networks):
        net = ipaddress.ip_network(cidr)
        bits = 128 if ip_version == 6 else 32
        value = int(net.network_address)
        prefix = net.prefixlen
        if net.version == 4 and ip_version == 6:
            prefix += 96
        node = 0
        for i in range(prefix):
            bit = (value >> (bits - 1 - i)) & 1
            if i == prefix - 1:
                nodes[node][bit] = ('data', offsets[idx])
            else:
                nxt = nodes[node][bit]
                if not isinstance(nxt, int):
                    nodes.append([None, None])
                    nxt = len(nodes) - 1
                    nodes[node][bit] = nxt
                node = nxt
    count = len(nodes)

    def rec(v):
        if v is None:
            return count
        if isinstance(v, tuple):
            return count + 16 + v[1]
        return v
    tree = b''.join(rec(l).to_bytes(3, 'big') + rec(r).to_bytes(3, 'big') for l, r in nodes)
    meta = {'node_count': count, 'record_size': 24, 'ip_version': ip_version,
            'database_type': db_type, 'build_epoch': 1700000000,
            'binary_format_major_version': 2, 'binary_format_minor_version': 0}
    return tree + b'\x00' * 16 + data + b'\xab\xcd\xefMaxMind.com' + encode(meta)
