"""Loaded only by scripts/check.py, including in its Python subprocesses."""

from ipaddress import ip_address
import socket
import sys


def local(host):
    if host is None or host in ("localhost", b"localhost"):
        return True
    try:
        return ip_address(host.decode("ascii") if isinstance(host, bytes) else host).is_loopback
    except ValueError:
        return False


def guard(event, args):
    if event in ("socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"):
        sock, address = args
        if sock.family not in (socket.AF_INET, socket.AF_INET6) or address is None:
            return
        host = address[0]
    elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
        host = args[0]
    elif event == "socket.getnameinfo":
        host = args[0][0]
    else:
        return
    if not local(host):
        raise PermissionError("egress guard: loopback only")


sys.addaudithook(guard)
