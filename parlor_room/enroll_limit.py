"""Slow down a caller that guesses a sign-in key.

A try takes its place before the key is checked, so many tries at the same moment cannot all pass. The places are in
memory only: nothing goes to a file or a log, and a restart starts at zero.
"""

import ipaddress
import math
import threading
import time


WINDOW_SECONDS = 60
PEER_PLACES = 5
SITE_PLACES = 30


class Limit:
    """Two rolling windows, one for each peer and one for the site. Request threads share it."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        # Both windows as one list of (end, peer), oldest first. It never holds more than SITE_PLACES entries, and a
        # peer is gone with its last place.
        self._places = []

    def reserve(self, peer):
        """Take a place and return 0, or take none and return the whole seconds to wait."""
        peer = _one_form(peer)
        with self._lock:
            now = self._clock()  # Under the lock, so that the list stays in the order of time.
            self._places = [place for place in self._places if place[0] > now]
            own = [end for end, holder in self._places if holder == peer]
            if len(own) >= PEER_PLACES:
                # When the site is full too, its first place ends no later than this one.
                return math.ceil(own[0] - now)
            if len(self._places) >= SITE_PLACES:
                return math.ceil(self._places[0][0] - now)
            self._places.append((now + WINDOW_SECONDS, peer))
            return 0

    def give_back(self, peer):
        """After a success, free the newest place of this peer in both windows."""
        peer = _one_form(peer)
        with self._lock:
            for index in reversed(range(len(self._places))):
                if self._places[index][1] == peer:
                    del self._places[index]
                    return


def _one_form(peer):
    """The same text for an IPv4 address and its IPv6 form, `::ffff:192.0.2.7`."""
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    return str(getattr(address, "ipv4_mapped", None) or address)
