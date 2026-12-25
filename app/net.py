"""Abrufe fremder Adressen (Rezept-Import): nur öffentliche Ziele, auch nach Weiterleitungen."""
import ipaddress
import socket
from contextlib import contextmanager

import httpx

MAX_REDIRECTS = 5


def check_public(request: httpx.Request) -> None:
    """Lehnt Adressen im Heimnetz, auf dem Server selbst usw. ab (läuft vor jeder Anfrage)."""
    host = request.url.host
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError) as e:
        raise httpx.ConnectError(f"Adresse nicht gefunden: {host}", request=request) from e
    for info in infos:
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise httpx.ConnectError("Adressen im Heimnetz sind nicht erlaubt", request=request)


@contextmanager
def public_stream(url: str, headers: dict, timeout: float = 20):
    with httpx.Client(follow_redirects=True, max_redirects=MAX_REDIRECTS, timeout=timeout,
                      event_hooks={"request": [check_public]}) as client:
        with client.stream("GET", url, headers=headers) as response:
            yield response
