"""Manage the panel's dedicated Docker Mailserver instance."""
from collections import Counter
from email import policy
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from email.parser import BytesParser
import fcntl
import hashlib
import heapq
import ipaddress
import imaplib
import json
import os
import shutil
import smtplib
import ssl
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

VERSION = "17.0.0"
IMAGE = "ghcr.io/docker-mailserver/docker-mailserver@sha256:95c253916e477c3dcd5caadf182978489f40cfdb29d694ca2bc6a0b51915bbe2"
NAME = "pmpanel-mailserver"
ROOT = Path(__file__).resolve().parents[3] / "mailserver"
DOMAIN = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
LOCAL = re.compile(r"[a-z0-9][a-z0-9_.+-]{0,63}")
MAIL_PORTS = (25, 465, 587, 993)
TEST_PORTS = {25: 2525, 465: 1465, 587: 1587, 993: 1993}
STATUS = re.compile(r"\bstatus=(sent|deferred|bounced|expired)\b")


def run(*args, stdin=None, timeout=25, check=True):
    result = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        error = result.stderr.strip()
        if args[0] == "docker" and "iptables failed" in error and "No chain/target/match" in error:
            raise ValueError("Docker 的端口转发表未就绪，请检查 Docker 与主机防火墙服务")
        raise ValueError(error[-800:] or f"{args[0]} 执行失败")
    return result


def docker(*args, **options):
    return run("docker", *args, **options)


def locked():
    # Keep the lock inode across uninstall/reinstall.
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (ROOT / ".lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise ValueError("邮件服务正在处理另一项操作，请稍候") from None
    return lock


def store(path, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        try:
            temp.write(value)
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def lines(path):
    return path.read_text(encoding="utf-8").splitlines() if path.is_file() else []


def domain(value):
    value = value.strip().rstrip(".").encode("idna").decode("ascii").lower()
    if not DOMAIN.fullmatch(value):
        raise ValueError("请输入完整域名，例如 example.com")
    return value


def address(value):
    local, sep, host = value.strip().lower().partition("@")
    if not sep or not LOCAL.fullmatch(local) or ".." in local or local.endswith("."):
        raise ValueError("邮箱地址格式不正确")
    return local + "@" + domain(host)


def container():
    result = docker("ps", "-a", "--filter", f"name=^/{NAME}$", "--format", "{{.Names}}", check=True)
    if NAME not in result.stdout.splitlines():
        return None
    row = json.loads(docker("inspect", NAME).stdout)[0]
    if (row["Config"].get("Labels") or {}).get("org.pmpanel.mailserver") != str(ROOT):
        raise ValueError("已有同名容器，请检查 Docker 配置")
    return row


def active():
    row = container()
    return bool(row and row["State"]["Running"])


def install():
    with locked():
        if not shutil.which("openssl") or not shutil.which("docker"):
            raise ValueError("请先安装 Docker 和 OpenSSL")
        docker("info", "--format", "{{.ServerVersion}}")
        docker("pull", IMAGE, timeout=1800)
        for folder in ("config", "mail", "state", "logs"):
            (ROOT / folder).mkdir(mode=0o700, exist_ok=True)
        store(ROOT / "version.pl", VERSION + "\n")


def uninstall():
    with locked():
        if container():
            docker("rm", "-f", NAME, timeout=60)
        (ROOT / "version.pl").unlink(missing_ok=True)


def require_installed():
    if not (ROOT / "version.pl").is_file():
        raise ValueError("请先在软件管理安装邮件服务器插件")


def settings():
    path = ROOT / "settings.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def configure(args):
    host = domain(args.get("host", ""))
    local = args.get("local") == "1"
    previous = settings()
    if container() and previous != {"host": host, "local": local}:
        raise ValueError("已启用的服务不能在此更换主机名或监听模式")
    if not local:
        check_certificate(host)
    store(ROOT / "settings.json", json.dumps({"host": host, "local": local}))


def validate_certificate(certificate, host=None):
    run("openssl", "x509", "-in", str(certificate), "-noout", "-checkend", "0")
    if host:
        result = run("openssl", "x509", "-in", str(certificate), "-noout", "-checkhost", host)
        if "does match" not in result.stdout:
            raise ValueError("证书与邮件主机名不匹配")


def check_certificate(host):
    certificate = ROOT / "config" / "pmpanel-tls" / "certificate.pem"
    if not certificate.is_file():
        raise ValueError("对外开放前请先为邮件主机名配置 TLS 证书")
    validate_certificate(certificate, host)


def install_certificate(cert, key, host=None):
    if len(cert) > 50000 or len(key) > 20000 or "PRIVATE KEY-----" not in key:
        raise ValueError("请输入 PEM 证书链与未加密私钥")
    root = ROOT / "config"
    with tempfile.TemporaryDirectory(dir=root) as temp:
        path = Path(temp)
        store(path / "cert", cert.strip() + "\n")
        store(path / "key", key.strip() + "\n")
        validate_certificate(path / "cert", host)
        public_key = run("openssl", "pkey", "-in", str(path / "key"), "-passin", "pass:", "-pubout").stdout
        certificate_key = run("openssl", "x509", "-in", str(path / "cert"), "-pubkey", "-noout").stdout
        if public_key.strip() != certificate_key.strip():
            raise ValueError("证书私钥不匹配")
        target = root / "pmpanel-tls"
        target.mkdir(mode=0o700, exist_ok=True)
        store(target / "certificate.pem", cert.strip() + "\n")
        store(target / "key.pem", key.strip() + "\n")


def tls(args):
    if active():
        raise ValueError("请先停止邮件服务，再手动导入证书")
    current = settings()
    host = current.get("host") if current and not current["local"] else None
    install_certificate(args.get("certificate", ""), args.get("key", ""), host)


def certificate_info():
    certificate = ROOT / "config" / "pmpanel-tls" / "certificate.pem"
    if not certificate.is_file():
        return ""
    return run("openssl", "x509", "-in", str(certificate), "-noout", "-enddate", "-ext",
               "subjectAltName", check=False).stdout.strip()


def mail_acme(args, renew):
    # Reuse the panel's ACME executable and challenge configuration, with a
    # separate certificate/account directory to avoid replacing site certificates.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "web"))
    from core import mw
    from utils import site_acme
    import thisdb

    host = domain(args.get("host", ""))
    current = settings()
    if current and not current["local"] and current["host"] != host:
        raise ValueError("证书主机名必须与当前对外服务的邮件主机名一致")
    home = Path(mw.getAcmeDir())
    if not (home / "acme.sh").is_file():
        raise ValueError("找不到面板的 acme.sh，请先安装 ACME 客户端")
    state = ROOT / "acme"
    state.mkdir(mode=0o700, exist_ok=True)
    source = state / (host + "_ecc")
    command = ["--config-home", str(state), "--cert-home", str(state),
               "--server", "letsencrypt", "-d", host]
    with site_acme.request_lock(home):
        if renew:
            if not (source / (host + ".conf")).is_file():
                raise ValueError("没有该主机名的 ACME 记录，请先点击申请证书")
            command += ["--renew", "--ecc"]
        else:
            command += ["--issue", "--keylength", "ec-256"]
            bindings = mw.M("domain").where("name=? AND port=?", (host, 80)).field("pid").select()
            if bindings:
                from utils.site import sites
                site = thisdb.getSitesById(bindings[0]["pid"])
                if not site:
                    raise ValueError("找不到绑定邮件主机名的网站")
                command += ["--webroot", sites.instance().prepareAcmeChallenge(site["name"])]
            else:
                if not shutil.which("socat"):
                    raise ValueError("独立 HTTP 验证需要 socat，或将邮件主机名绑定到面板的 HTTP 网站")
                command += ["--standalone"]
        code = site_acme.run_acme(home, ROOT / "acme.log", command)
    if code not in (0, 2) or not (source / "fullchain.cer").is_file() or not (source / (host + ".key")).is_file():
        raise ValueError("ACME 验证失败，请检查公网 DNS 与 TCP 80。日志位于 " + str(ROOT / "acme.log"))
    cert = (source / "fullchain.cer").read_text(encoding="ascii")
    key = (source / (host + ".key")).read_text(encoding="ascii")
    destination = ROOT / "config" / "pmpanel-tls" / "certificate.pem"
    if not destination.is_file() or destination.read_text(encoding="ascii") != cert.strip() + "\n":
        install_certificate(cert, key, host)
        if current and not current["local"] and active():
            docker("restart", NAME, timeout=60)
    return {"skipped": code == 2, "certificate": certificate_info()}


def domains():
    return sorted(lines(ROOT / "domains"))


def add_domain(args):
    value = domain(args.get("domain", ""))
    store(ROOT / "domains", "\n".join(sorted(set(domains()) | {value})) + "\n")


def delete_domain(args):
    value = domain(args.get("domain", ""))
    if any(key.endswith("@" + value) for key in (*accounts(), *aliases())):
        raise ValueError("请先移除此域名下的邮箱与转发")
    remaining = set(domains()) - {value}
    store(ROOT / "domains", "".join(f"{name}\n" for name in sorted(remaining)))


def accounts():
    return dict(row.split("|", 1) for row in lines(ROOT / "config" / "postfix-accounts.cf") if "|" in row)


def aliases():
    return dict(row.split(None, 1) for row in lines(ROOT / "config" / "postfix-virtual.cf") if row and not row.startswith("#"))


def list_accounts():
    return [{"address": email, "disabled": password == "{SHA512-CRYPT}!"} for email, password in sorted(accounts().items())]


def change_account(args):
    email = address(args.get("address", ""))
    if email.split("@")[1] not in domains():
        raise ValueError("请先在邮件域名中添加此域名")
    values = accounts()
    operation = args.get("operation")
    if operation == "delete":
        if email not in values or len(values) == 1 or email in aliases().values():
            raise ValueError("请保留至少一个邮箱，删除前请先移除相关转发")
        del values[email]
    elif operation == "disable":
        if email not in values:
            raise ValueError("邮箱不存在")
        values[email] = "{SHA512-CRYPT}!"
    elif operation in ("add", "password"):
        if (operation == "add") == (email in values) or email in aliases():
            raise ValueError("邮箱或转发地址状态不符，请刷新列表")
        password = args.get("password", "")
        if not 12 <= len(password) <= 128 or any(ord(c) < 32 for c in password):
            raise ValueError("密码需为 12–128 个字符，不含换行或控制字符")
        encoded = run("openssl", "passwd", "-6", "-stdin", stdin=password + "\n").stdout.strip()
        values[email] = "{SHA512-CRYPT}" + encoded
    else:
        raise ValueError("无效的邮箱操作")
    store(ROOT / "config" / "postfix-accounts.cf", "".join(f"{key}|{value}\n" for key, value in sorted(values.items())))


def quota(args):
    email = address(args.get("address", ""))
    if email not in accounts() or not active():
        raise ValueError("请确认邮箱存在且邮件服务正在运行")
    if "limit" in args:
        limit = int(args["limit"])
        if not 0 <= limit <= 1048576:
            raise ValueError("请输入 0 到 1,048,576 MiB")
        docker("exec", NAME, "setup", "quota", "set", email, f"{limit}M")
        return None
    result = docker("exec", NAME, "doveadm", "-f", "tab", "quota", "get", "-u", email)
    for line in result.stdout.splitlines():
        columns = line.split("\t")
        if len(columns) >= 4 and columns[1] == "STORAGE":
            return {"used": columns[2], "limit": columns[3]}
    raise ValueError("邮箱配额暂不可用，请等待配置生效")

def change_alias(args):
    raw = args.get("source", "")
    source = "@" + domain(raw[1:]) if raw.startswith("@") else address(raw)
    if source.split("@")[1] not in domains():
        raise ValueError("请先添加域名")
    values = aliases()
    if args.get("operation") == "delete":
        values.pop(source, None)
    else:
        target = address(args.get("target", ""))
        if source in accounts() or target not in accounts():
            raise ValueError("转发源须未被占用，目标须是本机邮箱")
        values[source] = target
    store(ROOT / "config" / "postfix-virtual.cf", "".join(f"{key} {value}\n" for key, value in sorted(values.items())))


def start():
    config = settings()
    if not config or not accounts():
        raise ValueError("请先设置邮件主机并创建邮箱")
    if not config["local"]:
        check_certificate(config["host"])
    if container():
        docker("start", NAME, timeout=60)
        return
    env = {"ENABLE_RSPAMD": "1", "ENABLE_OPENDKIM": "0", "ENABLE_OPENDMARC": "0",
           "ENABLE_POLICYD_SPF": "0", "ENABLE_AMAVIS": "0", "ENABLE_CLAMAV": "0",
           "SPOOF_PROTECTION": "1", "PERMIT_DOCKER": "none",
           "ENABLE_UPDATE_CHECK": "0", "LOG_LEVEL": "info"}
    ssl = ROOT / "config" / "ssl"
    if config["local"]:
        ssl.mkdir(mode=0o700, exist_ok=True)
        host = config["host"]
        if lines(ssl / "host") != [host] or not (ssl / "key.pem").is_file() or not (ssl / "certificate.pem").is_file():
            run("openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "30",
                "-subj", f"/CN={host}", "-addext", f"subjectAltName=DNS:{host}",
                "-keyout", str(ssl / "key.pem"), "-out", str(ssl / "certificate.pem"))
            store(ssl / "host", host + "\n")
        tls_folder = "ssl"
    else:
        tls_folder = "pmpanel-tls"
    env.update(SSL_TYPE="manual", SSL_CERT_PATH=f"/tmp/docker-mailserver/{tls_folder}/certificate.pem",
               SSL_KEY_PATH=f"/tmp/docker-mailserver/{tls_folder}/key.pem")
    command = ["run", "-d", "--name", NAME, "--hostname", config["host"], "--restart", "unless-stopped",
               "--label", f"org.pmpanel.mailserver={ROOT}", "--log-opt", "max-size=10m", "--log-opt", "max-file=3"]
    for port in MAIL_PORTS:
        binding = f"127.0.0.1:{TEST_PORTS[port]}" if config["local"] else str(port)
        command += ["-p", f"{binding}:{port}"]
    for folder, target in {"config": "/tmp/docker-mailserver", "mail": "/var/mail",
                           "state": "/var/mail-state", "logs": "/var/log/mail"}.items():
        command += ["--mount", f"type=bind,source={ROOT / folder},target={target}"]
    for key, value in env.items():
        command += ["-e", f"{key}={value}"]
    docker(*command, IMAGE, timeout=90)


def stop():
    if container():
        docker("stop", NAME, timeout=60)


def remove():
    if active():
        raise ValueError("请先停止邮件服务")
    if container():
        docker("rm", NAME)


def domain_records(args):
    value = domain(args.get("domain", ""))
    if value not in domains() or not settings():
        raise ValueError("请先添加邮件域名和主机名")
    host = settings()["host"]
    entries = [(host, "A / AAAA", "服务器实际公网 IPv4 / IPv6"),
               (value, "MX", f"10 {host}."),
               (value, "TXT (SPF)", "v=spf1 mx ~all"),
               (f"_dmarc.{value}", "TXT (DMARC)", "v=DMARC1; p=none"),
               ("公网 IP", "PTR", f"{host}.")]
    folder = ROOT / "config" / "rspamd" / "dkim"
    public = folder / f"{value}-mail.public.dns.txt"
    if public.is_file():
        entries.append((f"mail._domainkey.{value}", "TXT (DKIM)", public.read_text(encoding="utf-8").strip()))
    return entries


def dkim(args):
    value = domain(args.get("domain", ""))
    if value not in domains() or not any(email.endswith("@" + value) for email in accounts()):
        raise ValueError("请先为此域名创建邮箱")
    public = ROOT / "config" / "rspamd" / "dkim" / f"{value}-mail.public.dns.txt"
    if not public.exists():
        docker("exec", NAME, "rspamd-dkim", "domain", value, timeout=45)
    return domain_records(args)


def log_data(args):
    days = "168h" if args.get("days") == "7" else "24h"
    result = docker("logs", "--timestamps", "--since", days, "--tail", "10000", NAME)
    recent = sorted((result.stdout + result.stderr).splitlines())
    counts, daily = Counter(), {}
    for line in recent:
        match = STATUS.search(line)
        if match and "postfix/" in line:
            state = match[1]
            if state == "sent":
                state = "remote" if "postfix/smtp[" in line else "local"
            counts[state] += 1
            daily.setdefault(line[:10], Counter())[state] += 1
    query = args.get("query", "").strip().casefold()[:200]
    events = [line[:3000] for line in reversed(recent) if not query or query in line.casefold()]
    return {"events": events[:500], "counts": counts, "daily": daily}


def queue():
    output = docker("exec", NAME, "postqueue", "-j").stdout
    return [json.loads(row) for row in output.splitlines()[:250]]


def ip_reputation(args):
    ip = args.get("ip", "").strip()
    if not ip:
        try:
            ip = run("curl", "--fail", "--silent", "--show-error", "--noproxy", "*",
                     "--max-time", "6", "--max-filesize", "128", "https://ifconfig.me/ip", timeout=8).stdout.strip()
        except (ValueError, OSError, subprocess.TimeoutExpired):
            raise ValueError("无法识别本机公网 IP，请手动填写邮件的出站 IP") from None
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        raise ValueError("请输入有效的公网 IPv4 或 IPv6 地址") from None
    if not address.is_global or address.is_multicast or getattr(address, "scope_id", None):
        raise ValueError("请输入有效的公网 IPv4 或 IPv6 地址")
    return {"ip": str(address)}


def diagnostic(args):
    value = domain(args.get("domain", ""))
    config = settings()
    if not config or value not in domains():
        raise ValueError("请先添加域名和主机名")
    prefix = ("dig",) if shutil.which("dig") else (
        ("docker", "exec", NAME, "dig") if active() else
        ("docker", "run", "--rm", "--entrypoint", "dig", IMAGE)
    )
    def lookup(*query):
        return run(*prefix, "+time=2", "+tries=1", "+short", *query, timeout=8).stdout.strip()

    host = config["host"]
    addresses = (lookup("A", host) + "\n" + lookup("AAAA", host)).splitlines()
    dns = []
    for label, dns_type in ((host, "A"), (host, "AAAA"), (value, "MX"), (value, "TXT"),
                            (f"_dmarc.{value}", "TXT"), (f"mail._domainkey.{value}", "TXT")):
        dns.append((label, dns_type, lookup(dns_type, label) or "暂无解析"))
    for candidate in addresses[:8]:
        try:
            ip = str(ipaddress.ip_address(candidate))
        except ValueError:
            continue
        dns.append((ip, "PTR", lookup("-x", ip) or "暂无解析"))
    return dns

def send_message(args):
    sender = address(args.get("sender", ""))
    recipient = address(args.get("recipient", ""))
    if sender not in accounts():
        raise ValueError("请选择本机邮箱作为发件人")
    password = args.get("password", "")
    subject = args.get("subject", "")
    body = args.get("body", "")
    if not 1 <= len(password) <= 128 or not 1 <= len(subject) <= 250 or not 1 <= len(body) <= 10000:
        raise ValueError("请输入邮箱密码、邮件主题和正文（正文最多 10,000 字符）")
    config = settings()
    if not config or not active():
        raise ValueError("请先启动邮件服务")
    certdir = "ssl" if config["local"] else "pmpanel-tls"
    pem = (ROOT / "config" / certdir / "certificate.pem").read_text(encoding="ascii")
    leaf = re.search(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", pem, re.S)
    if not leaf:
        raise ValueError("邮件服务证书格式错误")
    expected = ssl.PEM_cert_to_DER_cert(leaf[0])
    # Direct loopback connections pin the exact leaf before sending credentials.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message["Date"] = formatdate(usegmt=True)
    message["Message-ID"] = make_msgid(domain=config["host"])
    message.set_content(body)
    smtp_port = TEST_PORTS[587] if config["local"] else 587
    imap_port = TEST_PORTS[993] if config["local"] else 993
    with smtplib.SMTP("127.0.0.1", smtp_port, timeout=12) as smtp:
        smtp.starttls(context=context)
        if smtp.sock.getpeercert(binary_form=True) != expected:
            raise ValueError("本机 SMTP 服务证书与配置不一致")
        smtp.login(sender, password)
        smtp.send_message(message)

    try:
        with imaplib.IMAP4_SSL("127.0.0.1", imap_port, ssl_context=context, timeout=10) as imap:
            if imap.sock.getpeercert(binary_form=True) != expected:
                return {"saved": False}
            imap.login(sender, password)
            result, _ = imap.append("Sent", None, None, message.as_bytes(policy=policy.SMTP))
            return {"saved": result == "OK"}
    except (imaplib.IMAP4.error, OSError):
        return {"saved": False}

def messages(args):
    email = address(args.get("address", ""))
    if email not in accounts():
        raise ValueError("邮箱不存在")
    local, host = email.split("@")
    root = ROOT / "mail" / host / local
    folder = { "INBOX": root, "Sent": root / ".Sent" }.get(args.get("folder", "INBOX"))
    if folder is None:
        raise ValueError("未知文件夹")
    if ROOT.resolve() not in folder.resolve().parents:
        raise ValueError("邮箱存储路径无效")
    candidates = []
    for directory in [folder / "cur", folder / "new"]:
        if directory.is_dir():
            for path in directory.iterdir():
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    candidates.append((info.st_mtime, path))
    if args.get("id"):
        for timestamp, path in candidates:
            if hashlib.sha256(path.name.encode()).hexdigest() == args["id"]:
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
                    message = BytesParser(policy=policy.default).parsebytes(file.read(512 * 1024))
                part = message.get_body(preferencelist=("plain",))
                return {"subject": str(message.get("Subject", ""))[:500],
                        "body": (part.get_content(errors="replace")[:30000] if part is not None else
                                 "此邮件没有纯文本正文，请使用邮件客户端查看 HTML 或附件。")}
        raise ValueError("邮件已移动或删除，请刷新列表")
    page = max(1, min(500, int(args.get("page", "1"))))
    rows = []
    for timestamp, path in heapq.nlargest(page * 30, candidates)[(page - 1) * 30:]:
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
                message = BytesParser(policy=policy.default).parsebytes(file.read(65536), headersonly=True)
        except OSError:
            continue
        rows.append({"id": hashlib.sha256(path.name.encode()).hexdigest(), "time": timestamp, "from": str(message.get("From", ""))[:500],
                     "to": str(message.get("To", ""))[:500], "subject": str(message.get("Subject", ""))[:500]})
    return {"rows": rows, "total": len(candidates), "page": page}


def overview():
    row = container()
    state = row["State"] if row else {}
    return {"settings": settings(), "certificate": certificate_info(), "running": state.get("Running", False),
            "health": (state.get("Health") or {}).get("Status"), "exists": bool(row),
            "smtp_ports": TEST_PORTS if settings().get("local", True) else {port: port for port in MAIL_PORTS},
            "domains": domains(), "accounts": list_accounts(), "aliases": aliases()}


ACTIONS = {
    "overview": lambda _args: overview(),
    "configure": configure, "tls": tls,
    "tls_issue": lambda args: mail_acme(args, False), "tls_renew": lambda args: mail_acme(args, True), "domain_add": add_domain, "domain_delete": delete_domain,
    "account": change_account, "quota": quota,
    "alias": change_alias, "records": domain_records, "dkim": dkim, "diagnostic": diagnostic,
    "ip_reputation": ip_reputation,
    "start": lambda _args: start(), "stop": lambda _args: stop(), "remove": lambda _args: remove(),
    "logs": log_data, "queue": lambda _args: queue(), "messages": messages, "send": send_message,
}


def dispatch(request):
    action = request.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        raise ValueError("未知邮件操作")
    args = request.get("args", {})
    if not all(type(value) in (str, int) for value in args.values()):
        raise ValueError("参数格式不正确")
    with locked():
        require_installed()
        return ACTIONS[action]({key: str(value) for key, value in args.items()})


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["install"]:
            install()
        elif sys.argv[1:] == ["uninstall"]:
            uninstall()
        elif sys.argv[1:2] == ["status"]:
            print("start" if active() else "stop")
        elif sys.argv[1:] == ["panel"]:
            request = json.load(sys.stdin)
            if not isinstance(request, dict) or not isinstance(request.get("args", {}), dict):
                raise ValueError("参数格式不正确")
            print(json.dumps({"status": True, "data": dispatch(request)}, ensure_ascii=False))
        else:
            sys.exit(2)
    except (ValueError, OSError, TypeError, RuntimeError, subprocess.TimeoutExpired) as error:
        if sys.argv[1:] == ["panel"]:
            print(json.dumps({"status": False, "msg": str(error)[:1000]}, ensure_ascii=False))
        else:
            print(str(error), file=sys.stderr)
            sys.exit(1)
