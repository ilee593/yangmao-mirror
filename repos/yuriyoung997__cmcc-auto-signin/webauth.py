"""Authentication primitives for an opt-in remote console.

Callers must validate Host and Origin against configured trusted authorities,
then validate a bearer token on every request, including reads.
"""
import hmac
import ipaddress
import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit


def bind_policy(host, token):
    try:
        local = ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        local = host.lower() == "localhost"
    if not local and not token:
        raise ValueError("Remote binding requires a token")
    return True


def verify_token(expected, provided):
    if not isinstance(expected, str) or not isinstance(provided, str) or not expected or not provided:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))


def create_token(path):
    """Create a token exclusively; never overwrite an existing credential."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        f = os.fdopen(fd, "w", encoding="utf-8")
    except BaseException:
        os.close(fd)  # fdopen 失败时 fd 仍属于我们；Windows 下不关就删不掉文件
        path.unlink(missing_ok=True)
        raise
    try:
        with f:
            f.write(token)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return token


def valid_host_origin(host, origin, allowed_authorities):
    """Require exact trusted authority; origins must be HTTP(S) and pathless."""
    allowed = {x.lower() for x in allowed_authorities}
    if not host or host.lower() not in allowed:
        return False
    if not origin:
        return True
    try:
        parsed = urlsplit(origin)
        return (parsed.scheme in ("http", "https") and parsed.netloc.lower() in allowed
                and not parsed.username and not parsed.password
                and parsed.path in ("", "/") and not parsed.query and not parsed.fragment)
    except ValueError:
        return False
