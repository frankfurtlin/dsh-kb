"""URL 抓取安全边界：协议/主机/IP 校验与逐跳重定向检查。

投喂（`kb_ingest.ingest_url`）与剪藏（`kb_clip` 通用网页）的 URL 来自用户输入，
按不可信输入处理：只允许 http/https，拒绝回环、内网、link-local、组播、保留与
未指定地址；域名先解析，再对每个解析出的 IP 判定。重定向由本模块逐跳处理，
每一跳都重新校验，避免 `requests` 自动跟到内网。

显式放行内网/回环：`KB_INGEST_ALLOW_PRIVATE_URLS=1`（默认关闭，只用于本机自托管
调试或可信网络）。平台抓取脚本（微信/小红书/知乎）不经过本模块的 HTTP 抓取，
只在调用前校验入口 URL；脚本自身是否跟随重定向不受本模块控制（见威胁模型）。
"""

from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urljoin, urlsplit

import requests

#: 显式放行内网/回环的开关。默认关闭；读取时机是每次调用，方便部署/测试覆盖。
ALLOW_PRIVATE_ENV = "KB_INGEST_ALLOW_PRIVATE_URLS"
_TRUTHY = ("1", "true", "yes", "on")
#: 最多跟随的重定向跳数（每一跳都重新做 URL/IP 校验）。
MAX_REDIRECTS = 5

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_BLOCKED_HOSTNAMES = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
})
_BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home.arpa",
    ".localdomain",
)


class UnsafeUrlError(ValueError):
    """URL 未通过协议/主机/IP 安全校验。"""


class FetchError(RuntimeError):
    """抓取失败（HTTP 状态、重定向次数、响应大小等）。"""


def allow_private_urls() -> bool:
    """是否显式允许抓取内网/回环地址（默认否）。"""
    return (os.environ.get(ALLOW_PRIVATE_ENV) or "").strip().lower() in _TRUTHY


def _ip_allowed(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """只允许公网单播地址；IPv4-mapped/6to4/Teredo 内嵌地址也要展开检查。"""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _ip_allowed(ip.ipv4_mapped)
        # 6to4/Teredo 可能把私网 IPv4 藏在 IPv6 里；用 `is_global` 判定并保守拒绝。
        if getattr(ip, "sixtofour", None) is not None or getattr(ip, "teredo", None) is not None:
            return False
        if getattr(ip, "is_site_local", False):
            return False
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    return bool(ip.is_global)


def _hostname_blocked(host: str) -> bool:
    return host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES)


def _resolve_addresses(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError, UnicodeError) as exc:
        raise UnsafeUrlError(f"无法解析主机：{host}") from exc
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]))
        except (ValueError, IndexError):
            continue
    if not addresses:
        raise UnsafeUrlError(f"无法解析主机：{host}")
    return addresses


def check_url(url: str) -> str:
    """校验一个待抓取 URL；通过返回原 URL，拒绝抛出 `UnsafeUrlError`。"""
    raw = str(url or "").strip()
    if not raw:
        raise UnsafeUrlError("链接为空")
    if any(ord(ch) < 0x20 for ch in raw):
        raise UnsafeUrlError("链接包含非法控制字符")
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise UnsafeUrlError("链接格式不合法") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise UnsafeUrlError("只支持 http/https 链接")
    if parts.username is not None or parts.password is not None:
        raise UnsafeUrlError("链接不能包含用户名或密码")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise UnsafeUrlError("链接缺少主机名")
    if "%" in host:
        raise UnsafeUrlError("链接主机名不合法")
    try:
        port = parts.port
    except ValueError as exc:
        raise UnsafeUrlError("链接端口不合法") from exc
    if port is not None and not (1 <= port <= 65535):
        raise UnsafeUrlError("链接端口不合法")

    if allow_private_urls():
        return raw

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not _ip_allowed(literal):
            raise UnsafeUrlError(f"不允许抓取回环/内网/保留地址：{host}")
        return raw

    if _hostname_blocked(host):
        raise UnsafeUrlError(f"不允许抓取本机/内部主机名：{host}")

    resolved = _resolve_addresses(host, port or (443 if scheme == "https" else 80))
    for address in resolved:
        if not _ip_allowed(address):
            raise UnsafeUrlError(f"主机 {host} 解析到内网或保留地址，已拒绝")
    return raw


def fetch_url(
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    headers: dict[str, str] | None = None,
    max_redirects: int = MAX_REDIRECTS,
) -> dict:
    """抓取 URL 并逐跳校验重定向；返回 `{url, status, content, content_type}`。

    - 不传 `allow_redirects=True` 给 requests：每一跳都由本函数重新 `check_url`。
    - 响应体超过 `max_bytes` 直接中止，不把整个大响应读进内存。
    - 网络异常按原异常抛出，由调用方格式化错误；安全拒绝抛 `UnsafeUrlError`。
    """
    current = check_url(url)
    for hop in range(max_redirects + 1):
        resp = requests.get(
            current,
            timeout=timeout,
            headers=headers,
            stream=True,
            allow_redirects=False,
        )
        with resp:
            status = int(resp.status_code)
            if status in _REDIRECT_STATUSES:
                if hop >= max_redirects:
                    raise FetchError("重定向次数过多")
                location = resp.headers.get("Location") or resp.headers.get("location") or ""
                if not location.strip():
                    raise FetchError(f"HTTP {status} 缺少 Location")
                current = check_url(urljoin(current, location.strip()))
                continue
            if status >= 400:
                raise FetchError(f"HTTP {status}")
            if not (200 <= status < 300):
                raise FetchError(f"HTTP {status}")
            chunks: list[bytes] = []
            size = 0
            for chunk in resp.iter_content(65536):
                if not chunk:
                    continue
                size += len(chunk)
                if size > max_bytes:
                    raise FetchError(f"页面过大：超过 {max_bytes} 字节")
                chunks.append(chunk)
            content_type = (resp.headers.get("Content-Type") or "").strip()
            return {
                "url": current,
                "status": status,
                "content": b"".join(chunks),
                "content_type": content_type,
            }
    raise FetchError("重定向次数过多")
