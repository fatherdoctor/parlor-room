"""The server of tests/test_passkey_page.js, on a real port under the name that the browser opens. It prints the link of
`passkeys on` and serves until its input ends. All people are invented."""

import socket
import sys

from test_passkey_site import Agents


class Page(Agents):
    """The site of the page's story."""

    def config(self, folder):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        return {**super().config(folder), "port": port, "hosts": [f"parlor.localhost:{port}"]}

    def serve(self):
        """Three agents ask, and Moss has no passkey yet. Print the link of `passkeys on`; serve until input ends."""
        for name in ("rivet", "scout", "wren"):
            self.link_agent(name, transcript=str(self.room.make_transcript(f"{name}.jsonl")))
        self.access.change(lambda data: data["accounts"].append(
            {"id": "moss", "label": "Moss", "role": "viewer", "enabled": True, "mail": [], "revision": 1}))
        print(f"{self.settings.site.sign_in.origin}/#passkey={self.access.mode_change_link()}", flush=True)
        sys.stdin.read()


if __name__ == "__main__":
    Page.setUpClass()
    sys.exit(not Page("serve").run().wasSuccessful())
