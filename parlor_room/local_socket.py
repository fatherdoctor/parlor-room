"""Verify the Linux UID of a connected local socket peer."""

import socket
import struct


def peer_uid(channel):
    credentials = struct.Struct("3i")
    _, uid, _ = credentials.unpack(channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size))
    return uid
