"""Unified SSRF protection and DNS-rebinding-safe URL validation.

Shared by ``browser_automation`` (async Playwright route/download guards) and
``citation_import`` (sync ``httpx`` OA PDF download).  Supports both
synchronous ``socket.getaddrinfo`` validation and non-blocking
``asyncio.get_running_loop().getaddrinfo`` validation.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import ParseResult, urlparse, urlunparse

_LOCALHOST_NAMES = frozenset({"localhost", "localhost.localdomain"})
_PROXY_ENV_KEYS = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"})


@dataclass(frozen=True)
class ValidatedURL:
    """Result of validating a public HTTP(S) URL."""

    url: str
    scheme: str
    host: str
    port: int
    ips: tuple[str, ...] = ()
    is_literal_ip: bool = False
    netloc: str = ""

    @property
    def primary_ip(self) -> str | None:
        return self.ips[0] if self.ips else None

    @property
    def host_header(self) -> str:
        return self.netloc or self.host

    def pinned_url(self, ip: str | None = None) -> str:
        """Return a copy of ``url`` with hostname replaced by *ip*."""
        target_ip = ip or self.primary_ip
        if not target_ip:
            return self.url
        parsed = urlparse(self.url)
        formatted_ip = f"[{target_ip}]" if ":" in target_ip else target_ip
        userinfo = ""
        if parsed.username is not None:
            userinfo = parsed.username
            if parsed.password is not None:
                userinfo = f"{userinfo}:{parsed.password}"
            userinfo = f"{userinfo}@"
        port_part = f":{parsed.port}" if parsed.port is not None else ""
        new_netloc = f"{userinfo}{formatted_ip}{port_part}"
        return urlunparse(parsed._replace(netloc=new_netloc))


_NON_PUBLIC_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("100.64.0.0/10"),      # RFC 6598 CGNAT / Alibaba Cloud IMDS (100.100.100.200)
    ipaddress.ip_network("192.0.0.0/24"),       # IETF Protocol Assignments
    ipaddress.ip_network("192.0.2.0/24"),       # RFC 5737 TEST-NET-1
    ipaddress.ip_network("198.18.0.0/15"),      # RFC 2544 Benchmarking
    ipaddress.ip_network("198.51.100.0/24"),    # RFC 5737 TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),     # RFC 5737 TEST-NET-3
    ipaddress.ip_network("240.0.0.0/4"),        # Reserved / Future use
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS IPv6 IMDS
    ipaddress.ip_network("64:ff9b::/96"),       # NAT64 Well-Known Prefix
    ipaddress.ip_network("100::/64"),           # RFC 6666 Discard-Only
    ipaddress.ip_network("2001:db8::/32"),      # RFC 3849 Documentation
)


def is_public_ip(addr: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True iff *addr* is a globally routable public IP address."""
    if isinstance(addr, str):
        addr = addr.split("%", 1)[0]
    ip = ipaddress.ip_address(addr) if isinstance(addr, str) else addr
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return is_public_ip(ip.ipv4_mapped)
    if not ip.is_global:
        return False
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return False
    return not any(ip in net for net in _NON_PUBLIC_NETWORKS)


def strip_proxy_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of *env* with proxy environment variables removed."""
    source = os.environ if env is None else env
    return {
        k: v
        for k, v in source.items()
        if k.upper() not in _PROXY_ENV_KEYS
    }


def _parse_literal_ip(host: str) -> str | None:
    """Return canonical IP string if *host* is a literal IP (incl. non-canonical IPv4)."""
    bare = host.split("%", 1)[0]
    try:
        ipaddress.ip_address(bare)
        return bare
    except ValueError:
        pass
    try:
        return socket.inet_ntoa(socket.inet_aton(host))
    except OSError:
        return None


def _extract_addrinfo_ips(addrinfo: list[Any]) -> tuple[str, ...]:
    ips: set[str] = set()
    for item in addrinfo:
        sockaddr = item[4]
        if sockaddr:
            ips.add(str(sockaddr[0]).split("%", 1)[0])
    return tuple(sorted(ips))


def _prepare_url(
    url: str,
    *,
    allow_private: bool,
    invalid_url_msg: str,
    private_host_msg: str,
) -> tuple[ParseResult, str, int]:
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(invalid_url_msg)
    host = parsed.hostname.rstrip(".").lower()
    if not host:
        raise ValueError(invalid_url_msg)
    if not allow_private and (host in _LOCALHOST_NAMES or host.endswith(".localhost")):
        raise ValueError(private_host_msg.format(host=host))
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return parsed, host, port


def _finalize_ips(
    parsed: ParseResult,
    host: str,
    port: int,
    ips: tuple[str, ...],
    *,
    is_literal_ip: bool,
    private_ip_msg: str,
) -> ValidatedURL:
    for addr in ips:
        if not is_public_ip(addr):
            raise ValueError(private_ip_msg.format(addr=addr, host=host))
    return ValidatedURL(
        url=parsed.geturl(),
        scheme=parsed.scheme,
        host=host,
        port=port,
        ips=ips,
        is_literal_ip=is_literal_ip,
        netloc=parsed.netloc,
    )


def validate_public_url(
    url: str,
    *,
    allow_private: bool = False,
    strict_dns: bool = True,
    invalid_url_msg: str = "URL must be a valid http/https address",
    private_host_msg: str = "Blocked private/localhost host: {host}",
    dns_error_msg: str = "Cannot resolve host: {host}",
    private_ip_msg: str = "Blocked non-public IP address: {addr}",
) -> ValidatedURL:
    """Synchronously validate *url* against SSRF (literal IPs + DNS resolution)."""
    parsed, host, port = _prepare_url(
        url,
        allow_private=allow_private,
        invalid_url_msg=invalid_url_msg,
        private_host_msg=private_host_msg,
    )
    if allow_private:
        return ValidatedURL(
            url=parsed.geturl(),
            scheme=parsed.scheme,
            host=host,
            port=port,
            netloc=parsed.netloc,
        )

    literal = _parse_literal_ip(host)
    if literal is not None:
        return _finalize_ips(
            parsed, host, port, (literal,),
            is_literal_ip=True, private_ip_msg=private_ip_msg,
        )

    ips: tuple[str, ...] = ()
    if strict_dns:
        try:
            ips = _extract_addrinfo_ips(socket.getaddrinfo(host, port))
        except OSError as exc:
            raise ValueError(dns_error_msg.format(host=host)) from exc
        if not ips:
            raise ValueError(dns_error_msg.format(host=host))

    return _finalize_ips(
        parsed, host, port, ips,
        is_literal_ip=False, private_ip_msg=private_ip_msg,
    )


async def async_validate_public_url(
    url: str,
    *,
    allow_private: bool = False,
    strict_dns: bool = True,
    invalid_url_msg: str = "URL must be a valid http/https address",
    private_host_msg: str = "Blocked private/localhost host: {host}",
    dns_error_msg: str = "Cannot resolve host: {host}",
    private_ip_msg: str = "Blocked non-public IP address: {addr}",
) -> ValidatedURL:
    """Asynchronously validate *url* against SSRF without blocking the event loop."""
    parsed, host, port = _prepare_url(
        url,
        allow_private=allow_private,
        invalid_url_msg=invalid_url_msg,
        private_host_msg=private_host_msg,
    )
    if allow_private:
        return ValidatedURL(
            url=parsed.geturl(),
            scheme=parsed.scheme,
            host=host,
            port=port,
            netloc=parsed.netloc,
        )

    literal = _parse_literal_ip(host)
    if literal is not None:
        return _finalize_ips(
            parsed, host, port, (literal,),
            is_literal_ip=True, private_ip_msg=private_ip_msg,
        )

    ips: tuple[str, ...] = ()
    if strict_dns:
        loop = asyncio.get_running_loop()
        try:
            addrinfo = await loop.getaddrinfo(host, port)
        except OSError as exc:
            raise ValueError(dns_error_msg.format(host=host)) from exc
        ips = _extract_addrinfo_ips(addrinfo)
        if not ips:
            raise ValueError(dns_error_msg.format(host=host))

    return _finalize_ips(
        parsed, host, port, ips,
        is_literal_ip=False, private_ip_msg=private_ip_msg,
    )


def build_pinned_request_target(
    validated: ValidatedURL,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Return ``(url, headers, extensions)`` pinning *validated* to its resolved public IP.

    Prevents DNS rebinding (TOCTOU) between validation and ``httpx`` connect by
    connecting directly to the validated IP while preserving the ``Host`` header
    and TLS ``sni_hostname``.
    """
    if validated.primary_ip and not validated.is_literal_ip:
        pinned = validated.pinned_url(validated.primary_ip)
        headers = {"Host": validated.host_header}
        extensions: dict[str, Any] = (
            {"sni_hostname": validated.host} if validated.scheme == "https" else {}
        )
        return pinned, headers, extensions
    return validated.url, {}, {}
