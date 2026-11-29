"""ACME operations shared by both website certificate tabs."""
import fcntl
import hashlib
import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path


ACME_SERVERS = {
    'default': 'letsencrypt',
    'let': 'letsencrypt',
    'zerossl': 'zerossl',
    'buypass': 'buypass',
}
CHALLENGE_LOCATION = '/.well-known/acme-challenge/'


def challenge_config(config, root):
    if '# PM ACME HTTP-01' in config:
        return config
    if CHALLENGE_LOCATION in config:
        raise ValueError('站点已有自定义 ACME 验证配置，请先检查验证目录。')
    # Server-level rewrites run before location selection.
    marker = r'^\s*server\s*\{'
    match = re.search(marker, config, re.M)
    if not match:
        raise ValueError('找不到站点的 server 配置。')
    token = r'^/\.well-known/acme-challenge/[A-Za-z0-9_-]+$'
    block = f"""
    # PM ACME HTTP-01
    if ($uri ~ "{token}") {{ break; }}
    location ^~ {CHALLENGE_LOCATION} {{
        root "{root}";
        default_type text/plain;
        auth_basic off;
        allow all;
        try_files $uri =404;
    }}
"""
    return config[:match.end()] + block + config[match.end():]


def reload_openresty(server_dir):
    nginx = Path(server_dir) / 'openresty/nginx'
    binary = nginx / 'sbin/nginx'
    conf = nginx / 'conf/nginx.conf'
    for flags in (['-t'], ['-s', 'reload']):
        try:
            result = subprocess.run([str(binary), *flags, '-c', str(conf)],
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, timeout=15)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError('OpenResty 配置检查或重载超时。') from error
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout).strip() or 'OpenResty 重载失败')


@contextmanager
def request_lock(home):
    lock_path = Path(home) / '.pmpanel-acme.lock'
    with os.fdopen(os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def run_acme(home, log_path, args, *, email='', dns_env=None):
    env = os.environ.copy()
    if email:
        env['ACCOUNT_EMAIL'] = email
    if dns_env:
        env.update(dns_env)
    with os.fdopen(os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), 'ab') as log:
        log.write(b'\n--- ACME ---\n')
        log.flush()
        result = subprocess.run([str(Path(home) / 'acme.sh'), '--home', str(home), *args],
                                env=env, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, timeout=420, umask=0o022)
    return result.returncode


def manual_dns_records(output):
    records = []
    domain = None
    for line in output.splitlines():
        name = re.search(r"Domain:\s*'([^']+)'", line)
        if name:
            domain = name.group(1)
        value = re.search(r"TXT value:\s*'([^']+)'", line)
        if value and domain:
            records.append({'domain': domain, 'val': value.group(1), 'type': 'TXT', 'must': True})
            domain = None
    return records


def managed_sources(home, cert_path):
    """Find the actual ACME account directory for an existing deployed link."""
    cert = Path(cert_path)
    if not cert.is_symlink():
        return None
    target = cert.resolve()
    if target.name != 'fullchain.cer' or target.parent.parent != Path(home).resolve():
        return None
    record = target.parent.name
    domain = record.removesuffix('_ecc')
    return domain, record.endswith('_ecc')


def certificate_state(server_dir, home):
    """Track installed ACME leaf certificates without reading any private keys."""
    ssl_dir = Path(server_dir) / 'web_conf/ssl'
    state = {}
    for cert in ssl_dir.glob('*/fullchain.pem'):
        if managed_sources(home, cert) is None:
            continue
        try:
            state[cert] = hashlib.sha256(cert.read_bytes()).digest()
        except FileNotFoundError:
            continue
    return state


def ensure_renewal_job(home, log_path):
    try:
        jobs = subprocess.run(['crontab', '-l'], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=10)
        if jobs.returncode == 0 and any(
            'acme.sh' in row and '--cron' in row and str(home) in row
            for row in jobs.stdout.splitlines() if not row.lstrip().startswith('#')
        ):
            return True
        return run_acme(home, log_path, ['--install-cronjob']) == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
