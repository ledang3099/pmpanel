"""Strict validation and compilation of OP WAF policies."""
import ipaddress
import re

RULES = frozenset(("ip_deny", "method", "rate", "sqli", "xss", "body_size"))
METHOD = re.compile(r"[A-Z][A-Z0-9_-]{0,19}")
DEFAULT = {
    "mode": "observe", "allow": [], "deny": [], "methods": [],
    "rate": 0, "burst": 0, "body_limit": 0, "inspect_body": False,
    "sqli": True, "xss": True, "content_block": False, "exceptions": [],
}


def integer(value, maximum):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"请输入 0 到 {maximum} 的整数")
    return value


def values(value, maximum):
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError(f"请输入列表，最多 {maximum} 项")
    return value


def strings(value, maximum, size):
    result = values(value, maximum)
    if not all(isinstance(item, str) and 0 < len(item) <= size and not any(ord(c) < 32 for c in item)
               for item in result):
        raise ValueError("列表包含空项、控制字符或内容过长")
    return list(dict.fromkeys(result))


def normalize(raw):
    if not isinstance(raw, dict) or raw.keys() - DEFAULT.keys():
        raise ValueError("规则参数无效")
    data = {**DEFAULT, **raw}
    if data["mode"] not in ("off", "observe", "block"):
        raise ValueError("规则模式无效")
    for key in ("inspect_body", "sqli", "xss", "content_block"):
        if type(data[key]) is not bool:
            raise ValueError("检测开关必须为布尔值")
    for key, maximum in (("rate", 10000), ("burst", 10000), ("body_limit", 104857600)):
        data[key] = integer(data[key], maximum)
    for key in ("allow", "deny"):
        networks = strings(data[key], 256, 80)
        if any("%" in item for item in networks):
            raise ValueError("请使用普通 IP 地址或 CIDR")
        data[key] = list(dict.fromkeys(str(ipaddress.ip_network(item, strict=False)) for item in networks))
    data["methods"] = strings(data["methods"], 32, 20)
    if not all(METHOD.fullmatch(method) for method in data["methods"]):
        raise ValueError("请求方法格式无效")
    exceptions = []
    for row in values(data["exceptions"], 128):
        if not isinstance(row, dict) or row.keys() != {"path", "rule", "field"}:
            raise ValueError("例外须包含路径、规则和字段")
        path, rule, field = row["path"], row["rule"], row["field"]
        if (not isinstance(path, str) or not path.startswith("/") or "?" in path or
                "#" in path or not isinstance(rule, str) or rule not in RULES or not isinstance(field, str)):
            raise ValueError("请填写精确 URL 路径和有效规则")
        strings([path], 1, 800)
        if field:
            strings([field], 1, 128)
            if rule not in ("sqli", "xss"):
                raise ValueError("只有内容检测规则支持字段例外")
        exceptions.append({"path": path, "rule": rule, "field": field})
    data["exceptions"] = exceptions
    return data


def compile_policy(data):
    data = normalize(data)
    for key in ("allow", "deny"):
        networks = [ipaddress.ip_network(value) for value in data[key]]
        data[key] = [{"family": net.version, "address": net.network_address.packed.hex(),
                      "prefix": net.prefixlen} for net in networks]
    return data
