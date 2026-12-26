"""The URL helpers scraper does not provide.

The other three — ``extract_base``, ``extract_host`` and ``validate_url`` — used to live
here too, duplicating scraper's. Diffed over all 515 URLs in the source index the two
agreed on every one, and disagreed only where this copy crashed or produced ``:///``,
so nothing stored was ever keyed by the difference and taking scraper's needed no
migration.
"""

from contextlib import suppress
import ipaddress
import socket
from urllib.parse import urlsplit

from .text_tools import normalize


def normalize_url(url: str) -> str:
    """Normalizes the URL string"""
    return normalize(url).encode("idna").decode("ascii")


def is_public(url: str) -> bool:
    """Whether *url* is out on the internet, rather than on this machine or its network.

    A name that does not resolve here passes. Only a proxy could reach it, and that is not in here.
    """
    host = urlsplit(url).hostname or ""
    # An address can be written as one number, or in hex. Not every resolver reads those, but what
    # fetches the page does.
    with suppress(OSError, UnicodeError):
        host = socket.inet_ntoa(socket.inet_aton(host))
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except UnicodeError:
        return False
    except OSError:
        return True
    for *_, address in found:
        ip = ipaddress.ip_address(str(address[0]).split("%")[0])
        if not (getattr(ip, "ipv4_mapped", None) or ip).is_global:
            return False
    return True
