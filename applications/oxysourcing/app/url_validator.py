from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


_ALLOWED_SCHEMES = {"http", "https"}

_BLOCKED_PORTS = {22, 25, 445, 3389}


def _is_private_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
    )


def validate_url_ssrf(url: str) -> None:
    """Validate a URL against SSRF attacks.

    Raises ValueError if the URL targets a private/internal network,
    uses a disallowed scheme, or contains CRLF injection characters.
    """
    if not url or not isinstance(url, str):
        raise ValueError("URL must be a non-empty string")

    if "\r" in url or "\n" in url:
        raise ValueError("URL contains CRLF characters")

    parsed = urlparse(url)

    if parsed.scheme not in _ALLOWED_SCHEMES:
        raise ValueError(
            f"URL scheme '{parsed.scheme}' is not allowed. "
            f"Allowed: {', '.join(sorted(_ALLOWED_SCHEMES))}"
        )

    hostname = parsed.hostname
    if not hostname:
        raise ValueError("URL must contain a valid hostname")

    if parsed.port and parsed.port in _BLOCKED_PORTS:
        raise ValueError(f"Port {parsed.port} is not allowed")

    try:
        resolved = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError(f"Cannot resolve hostname '{hostname}'")

    for _, _, _, _, sockaddr in resolved:
        ip_str = sockaddr[0]
        if _is_private_ip(ip_str):
            raise ValueError(
                f"URL resolves to private/internal IP ({ip_str}). "
                "Embedding service URLs must point to public addresses."
            )
