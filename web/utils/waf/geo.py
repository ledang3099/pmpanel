# coding:utf-8
"""Minimal MaxMind DB (MMDB) reader and country range compiler.

Only the parts of the MMDB format needed to read country databases are
implemented (GeoLite2-Country, DB-IP Country Lite and compatible files).
The blocked countries are compiled into sorted address ranges that the Lua
engine searches with a binary search, so OpenResty needs no extra C library.
"""
import ipaddress
import struct

from . import store

META_MARKER = b'\xab\xcd\xefMaxMind.com'
MAX_DB = 512 * 1024 * 1024


class GeoError(ValueError):
    pass


class Reader(object):
    def __init__(self, data):
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise GeoError('数据库内容无效')
        self.buf = memoryview(bytes(data))
        pos = bytes(self.buf[-128 * 1024:]).rfind(META_MARKER)
        if pos < 0:
            raise GeoError('不是有效的 MMDB 数据库')
        meta_start = len(self.buf) - min(len(self.buf), 128 * 1024) + pos + len(META_MARKER)
        self.meta, _ = self._decode(meta_start, meta_start)
        try:
            self.node_count = int(self.meta['node_count'])
            self.record_size = int(self.meta['record_size'])
            self.ip_version = int(self.meta['ip_version'])
        except (KeyError, TypeError, ValueError):
            raise GeoError('MMDB 元数据不完整')
        if self.record_size not in (24, 28, 32) or self.ip_version not in (4, 6):
            raise GeoError('不支持的 MMDB 格式')
        self.node_bytes = self.record_size * 2 // 8
        self.tree_size = self.node_count * self.node_bytes
        self.data_start = self.tree_size + 16
        if self.data_start > meta_start:
            raise GeoError('MMDB 文件已损坏')
        self._ipv4_start = None
        self._cache = {}

    @classmethod
    def open(cls, path):
        with open(path, 'rb') as f:
            data = f.read(MAX_DB + 1)
        if len(data) > MAX_DB:
            raise GeoError('数据库过大')
        return cls(data)

    # --------------------------------------------------------------- tree
    def record(self, node, index):
        off = node * self.node_bytes
        b = self.buf
        if self.record_size == 24:
            o = off + index * 3
            return (b[o] << 16) | (b[o + 1] << 8) | b[o + 2]
        if self.record_size == 28:
            if index == 0:
                return ((b[off + 3] & 0xF0) << 20) | (b[off] << 16) | (b[off + 1] << 8) | b[off + 2]
            return ((b[off + 3] & 0x0F) << 24) | (b[off + 4] << 16) | (b[off + 5] << 8) | b[off + 6]
        o = off + index * 4
        return struct.unpack('>I', bytes(b[o:o + 4]))[0]

    def ipv4_start(self):
        if self._ipv4_start is None:
            node = 0
            if self.ip_version == 6:
                for _ in range(96):
                    if node >= self.node_count:
                        break
                    node = self.record(node, 0)
            self._ipv4_start = node
        return self._ipv4_start

    def lookup(self, ip):
        addr = ipaddress.ip_address(ip)
        if addr.version == 6 and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        if addr.version == 6 and self.ip_version == 4:
            return None
        bits = addr.max_prefixlen
        node = self.ipv4_start() if addr.version == 4 else 0
        value = int(addr)
        for i in range(bits):
            if node >= self.node_count:
                break
            node = self.record(node, (value >> (bits - 1 - i)) & 1)
        if node == self.node_count or node < self.node_count:
            return None
        return self.resolve(node)

    def resolve(self, pointer):
        offset = pointer - self.node_count - 16 + self.data_start
        if offset in self._cache:
            return self._cache[offset]
        if not self.data_start <= offset < len(self.buf):
            raise GeoError('MMDB 数据指针越界')
        value, _ = self._decode(offset, self.data_start)
        self._cache[offset] = value
        return value

    # --------------------------------------------------------------- data
    def _decode(self, offset, base, depth=0):
        if depth > 32:
            raise GeoError('MMDB 数据嵌套过深')
        b = self.buf
        ctrl = b[offset]
        offset += 1
        dtype = ctrl >> 5
        if dtype == 1:  # pointer
            size = (ctrl >> 3) & 0x3
            low = ctrl & 0x7
            if size == 0:
                ptr = (low << 8) | b[offset]
                offset += 1
            elif size == 1:
                ptr = ((low << 16) | (b[offset] << 8) | b[offset + 1]) + 2048
                offset += 2
            elif size == 2:
                ptr = ((low << 24) | (b[offset] << 16) | (b[offset + 1] << 8) | b[offset + 2]) + 526336
                offset += 3
            else:
                ptr = struct.unpack('>I', bytes(b[offset:offset + 4]))[0]
                offset += 4
            value, _ = self._decode(base + ptr, base, depth + 1)
            return value, offset
        if dtype == 0:  # extended
            dtype = 7 + b[offset]
            offset += 1
        size = ctrl & 0x1F
        if size >= 29:
            n = size - 28
            extra = int.from_bytes(bytes(b[offset:offset + n]), 'big')
            offset += n
            size = {29: 29, 30: 285, 31: 65821}[size] + extra
        if dtype == 2:
            return bytes(b[offset:offset + size]).decode('utf-8', 'replace'), offset + size
        if dtype == 3:
            return struct.unpack('>d', bytes(b[offset:offset + 8]))[0], offset + 8
        if dtype == 4:
            return bytes(b[offset:offset + size]), offset + size
        if dtype in (5, 6, 9, 10):
            return int.from_bytes(bytes(b[offset:offset + size]), 'big'), offset + size
        if dtype == 8:
            v = int.from_bytes(bytes(b[offset:offset + size]), 'big')
            if size == 4 and v & 0x80000000:
                v -= 1 << 32
            return v, offset + size
        if dtype == 7:
            out = {}
            for _ in range(size):
                key, offset = self._decode(offset, base, depth + 1)
                out[key], offset = self._decode(offset, base, depth + 1)
            return out, offset
        if dtype == 11:
            out = []
            for _ in range(size):
                item, offset = self._decode(offset, base, depth + 1)
                out.append(item)
            return out, offset
        if dtype == 14:
            return bool(size), offset
        if dtype == 15:
            return struct.unpack('>f', bytes(b[offset:offset + 4]))[0], offset + 4
        raise GeoError('MMDB 数据类型不支持: %d' % dtype)

    # --------------------------------------------------------------- walk
    def networks(self):
        """Yield (version, first_int, last_int, data) for every network."""
        if self.ip_version == 4:
            yield from self._walk(0, 0, 0, 32, 4)
            return
        v4 = self.ipv4_start()
        if v4 < self.node_count:
            yield from self._walk(v4, 0, 0, 32, 4)
        yield from self._walk(0, 0, 0, 128, 6, skip=v4)

    def _walk(self, node, value, depth, bits, version, skip=None):
        stack = [(node, value, depth)]
        while stack:
            node, value, depth = stack.pop()
            if node == skip and depth:
                continue
            if node > self.node_count:
                first = value << (bits - depth)
                last = first | ((1 << (bits - depth)) - 1)
                yield version, first, last, self.resolve(node)
                continue
            if node == self.node_count or depth >= bits:
                continue
            for bit in (1, 0):
                stack.append((self.record(node, bit), (value << 1) | bit, depth + 1))


def country_of(record):
    if not isinstance(record, dict):
        return ''
    for key in ('country', 'registered_country'):
        item = record.get(key)
        if isinstance(item, dict) and isinstance(item.get('iso_code'), str):
            return item['iso_code'].upper()
    if isinstance(record.get('country_code'), str):
        return record['country_code'].upper()
    return ''


def compile_ranges(reader, countries):
    """→ {'4': [[start_hex, end_hex, cc], ...], '6': [...]} for the given countries (merged)."""
    countries = set(countries)
    out = {'4': [], '6': []}
    if not countries:
        return out
    raw = {4: [], 6: []}
    for version, first, last, record in reader.networks():
        if version == 6:
            # IPv4-mapped / 6to4 / Teredo aliases point at the IPv4 subtree
            if first >> 96 == 0xFFFF or first >> 112 == 0x2002 or first >> 96 == 0x20010000:
                continue
        cc = country_of(record)
        if cc in countries:
            raw[version].append([first, last, cc])
    for version, items in raw.items():
        items.sort()
        merged = []
        for first, last, cc in items:
            if merged and merged[-1][2] == cc and merged[-1][1] + 1 >= first:
                merged[-1][1] = max(merged[-1][1], last)
            else:
                merged.append([first, last, cc])
        width = 8 if version == 4 else 32
        out[str(version)] = [['%0*x' % (width, a), '%0*x' % (width, b), cc] for a, b, cc in merged]
    return out


def db_path():
    return store.path('geo.mmdb')


def info():
    p = db_path()
    if not p.is_file():
        return {'ready': False}
    try:
        reader = Reader.open(str(p))
    except (OSError, GeoError) as e:
        return {'ready': False, 'error': str(e)}
    meta = reader.meta
    return {'ready': True, 'type': str(meta.get('database_type', ''))[:60],
            'build': int(meta.get('build_epoch', 0) or 0), 'size': p.stat().st_size,
            'ip_version': reader.ip_version}


def install(data):
    """Validate an uploaded/downloaded database and install it."""
    reader = Reader(data)
    if 'country' not in str(reader.meta.get('database_type', '')).lower():
        sample = reader.lookup('8.8.8.8')
        if not country_of(sample):
            raise GeoError('数据库中没有国家/地区信息')
    store.ensure()
    store.atomic_write(db_path(), bytes(data), 0o600)
    return info()


def build(countries):
    """Compile the blocked countries into geo.json for the Lua engine."""
    p = db_path()
    if not countries:
        store.write_json('geo.json', {'4': [], '6': []}, 0o644)
        return 0
    if not p.is_file():
        raise GeoError('请先上传或下载 IP 地区数据库')
    ranges = compile_ranges(Reader.open(str(p)), countries)
    store.write_json('geo.json', ranges, 0o644)
    return len(ranges['4']) + len(ranges['6'])
