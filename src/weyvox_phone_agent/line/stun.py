"""STUN (RFC 8489): asks a public server which address and port this computer's audio socket has from the outside."""

from __future__ import annotations

import os
import socket
import struct
import time

_MAGIC = 0x2112A442
_BINDING_REQUEST = 0x0001
_BINDING_RESPONSE = 0x0101
_XOR_MAPPED_ADDRESS = 0x0020
_MAPPED_ADDRESS = 0x0001


def build_request(transaction: bytes) -> bytes:
    return struct.pack("!HHI", _BINDING_REQUEST, 0, _MAGIC) + transaction


def parse_response(data: bytes, transaction: bytes) -> tuple[str, int] | None:
    """The mapped IPv4 address in a binding response, or None if this is not the answer to our request."""
    if len(data) < 20:
        return None
    kind, length, magic = struct.unpack("!HHI", data[:8])
    if kind != _BINDING_RESPONSE or magic != _MAGIC or data[8:20] != transaction:
        return None
    found = None
    position, end = 20, min(len(data), 20 + length)
    while position + 4 <= end:
        attribute, size = struct.unpack("!HH", data[position : position + 4])
        value = data[position + 4 : position + 4 + size]
        position += 4 + size + (-size % 4)
        if len(value) < 8 or value[1] != 0x01:
            continue
        port, address = struct.unpack("!HI", value[2:8])
        if attribute == _XOR_MAPPED_ADDRESS:
            return socket.inet_ntoa(struct.pack("!I", address ^ _MAGIC)), port ^ (_MAGIC >> 16)
        if attribute == _MAPPED_ADDRESS:
            found = socket.inet_ntoa(struct.pack("!I", address)), port
    return found


def discover(sock: socket.socket, server: tuple[str, int], timeout: float = 2.0) -> tuple[str, int] | None:
    """Ask `server` for the public address of `sock`. Blocking; None when nothing answers."""
    try:
        target = socket.getaddrinfo(server[0], server[1], socket.AF_INET, socket.SOCK_DGRAM)[0][4]
    except OSError:
        return None
    transaction = os.urandom(12)
    deadline = time.monotonic() + timeout
    wait = 0.25
    while (left := deadline - time.monotonic()) > 0:
        try:
            sock.sendto(build_request(transaction), target)
            sock.settimeout(min(wait, left))
            while True:
                data, _ = sock.recvfrom(2048)
                mapped = parse_response(data, transaction)
                if mapped:
                    return mapped
        except OSError:  # a timeout, or an ICMP error Windows reports on the next read: ask again
            wait *= 2
    return None
