"""The sign-in steps of the HTTP handler: the enrollment and the passkey ceremonies, which have no cookie.

`server.py` joins `SignIn` into its `Handler`, which has the checks, the body and the answers that these steps use."""

# The actor of a sign-in that failed: nobody is known yet.
ANONYMOUS = "anonymous"


class SignIn:
    """The part of `server.Handler` that serves a request without a cookie."""

    def place_taken(self, peer):
        """Take the place of a sign-in try in the two throttles, of the peer and of the site. False: the answer 429
        is sent. The peer is the address of the connection: no header names it."""
        wait = self.server.enroll_limit.reserve(peer)
        if wait:
            self.json_response(429, {"error": "Too many sign-in attempts", "retry_after": wait}, retry_after=wait,
                               result="throttled")
        return not wait

    def browser(self):
        """For the time of a sign-in: the access file names the new passkey and session after the kind of device that
        this browser reports. The header goes to `access.browser` and nowhere else: it is not stored and not logged."""
        named = getattr(self.settings.access, "browser", None)
        return named(self.headers.get("User-Agent")) if callable(named) else server.nullcontext()

    def ceremony(self, url, route):
        """One step of a passkey ceremony, without a cookie. As for the enrollment, a try takes its place before the
        key or the passkey is looked at, and a refusal (401) keeps it: guesses at the same moment cannot all pass."""
        self.actor = {"actor_id": server.ANONYMOUS}
        body = self.body(route.max_bytes)
        peer = self.client_address[0]
        if not self.place_taken(peer):
            return
        with self.browser():
            response = route.handler(self.checked_request(url, body, peer=peer))
            if response.code == 200 and response.data.get("purpose") == "prove":
                # A new passkey now waits for its proof, which is another request: this browser is the one that made it.
                made, = response.data["publicKey"]["allowCredentials"]
                self.settings.access.registered(body["key"], made["id"])
        if response.code != 401:
            self.server.enroll_limit.give_back(peer)
        if response.token:
            # The person who signed in, by the IDs of the access file.
            self.name_actor(self.settings.access.principal(response.token))
        self.json_response(response.code, response.data, token=response.token, fields=response.audit,
                           result="throttled" if response.code == 429 else None)

    def enroll(self):
        """Redeem a sign-in key. A try takes its place before the key is looked at, and only a success gives it back,
        so guesses at the same moment cannot all pass."""
        self.actor = {"actor_id": server.ANONYMOUS}
        offered = self.body().get("key")
        peer = self.client_address[0]
        if not self.place_taken(peer):
            return
        # The cookie of this browser goes too: a link for another account ends the old session in the same write.
        with self.browser():
            token = self.settings.access.redeem(offered, previous=self.session_token())
        if not token:
            # One body for a key that is unknown, used, expired or of a disabled account: a guess learns nothing.
            self.json_response(401, {"error": "Enrollment link expired or was already used"})
            return
        self.server.enroll_limit.give_back(peer)
        # The new device made no request yet: the record of a success names no actor.
        self.actor = {}
        self.json_response(200, {"ok": True}, token)


# At the end: server.py imports the names above, so this module can also be the first of the two to be imported.
from . import server  # noqa: E402
