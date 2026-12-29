"""The posts of one runner turn: steps 6 and 7 of `runner.Runner`, moved whole out of `runner.py`.

`runner.py` joins `Posts` into its `Runner`, which holds the journal, the configuration, the member command and
`acknowledge` that these steps use. Names used by the moved methods are taken from `runner.py` at call time, so
replacements there reach this code."""

import os

from ..messages import MAX_MESSAGE
from .runner_parts import CUT_LINE, MAX_SECRETS, POST_LIFE, POST_WAITS, _read_private, _secret_parts


class Posts:
    """Steps 6 and 7 of `runner.Runner`: post the answer of a call, or decline the triggers it left."""

    def deliver_answer(self, member, entry, feed=None):
        """Post the replies that the journal holds, then close the entry."""
        bodies = {}
        for reply in entry["replies"]:
            bodies.setdefault(reply["trigger"], reply["body"])
        jobs = {}
        for trigger in entry["triggers"]:
            if trigger not in entry["posted"]:
                jobs[trigger] = self.job(member, bodies[trigger]) if trigger in bodies else (
                    "decline", "declined", None)

        def settled(trigger):
            nonlocal entry
            entry = {**entry, "posted": [*entry["posted"], trigger]}
            self.journal.note(entry)

        self.deliver(member, jobs, entry["at"], settled)
        if feed is not None:
            # After a restart the feed is not known any more; its messages then come once more.
            self.acknowledge(member, feed)
        self.journal.note({"id": entry["id"], "state": "done", "at": runner.CLOCK(), "triggers": entry["triggers"]})

    def deliver_declines(self, member, triggers, reason):
        # With the owner's flags the call may have acted outside the room before it ended.
        uncertain = self.config.access == "owner"
        jobs = {trigger: ("decline", reason, self.cli.action_key(trigger) if uncertain else None)
                for trigger in triggers}
        self.deliver(member, jobs, runner.CLOCK(), lambda trigger: None)

    def deliver(self, member, jobs, since, settled):
        """Send each job until the room stored or refused it, for at most 12 hours after `since`."""
        deadline = runner.MONOTONIC() + runner.POST_LIFE - max(0, runner.CLOCK() - since)
        due = {trigger: (0.0, runner.POST_WAITS[0]) for trigger in jobs}
        while due:
            trigger = min(due, key=lambda name: due[name][0])
            at, pause = due[trigger]
            now = runner.MONOTONIC()
            if max(at, now) >= deadline:
                runner.audit("runner_post", "too_late", count=len(due))
                for late in due:
                    settled(late)
                return
            if at > now:
                runner.SLEEP(at - now)
            wait = self.send(member, trigger, jobs[trigger])
            if wait == "invalid" and jobs[trigger][0] == "post":
                jobs[trigger] = ("decline", "failed", None)
                due[trigger] = (0.0, runner.POST_WAITS[0])
            elif wait is None or wait == "invalid":
                del due[trigger]
                settled(trigger)
            elif wait == "again":
                due[trigger] = (runner.MONOTONIC() + pause, min(pause * 2, runner.POST_WAITS[1]))
            else:
                due[trigger] = (runner.MONOTONIC() + wait, pause)

    def send(self, member, trigger, job):
        """One `post` or `decline`. None when it is settled, seconds to wait, "again" or "invalid"."""
        verb, text, key = job
        if verb == "post":
            request = {"client_msg_id": self.cli.reply_id(trigger), "body": text}
        else:
            request = {"reason": text}
            if key is not None:
                request.update(outcome="uncertain", outcome_key=key)
        try:
            self.cli.call(member, verb, trigger=trigger, **request)
        except self.cli.Refused as refusal:
            runner.audit(f"runner_{verb}", "refused", code=refusal.code)
            if refusal.code == 422:
                return "invalid"
            if refusal.code == 429 and refusal.retry_after is not None:
                return refusal.retry_after
            # The other refusals are final: the trigger is used, over or cancelled, or the member may not speak.
            # A failed check of the caller is not one of them: a roster that is being changed can cause it.
            if refusal.code == 429 or refusal.code >= 500 or refusal.error == "member_auth_refused":
                return "again"
            return None
        except (self.cli.NoAnswer, OSError, ValueError):
            return "again"  # The derived `client_msg_id` makes the repeat safe.
        runner.audit(f"runner_{verb}", "stored")
        return None

    def job(self, member, body):
        """The post of one reply, or the decline that takes its place."""
        body = self.cli.clean_body(body).rstrip()
        if not body.strip():
            return "decline", "failed", None
        # Before the cut: a cut could leave most of a secret and hide it from the check.
        if self.holds_secret(member, body):
            runner.audit("secret_refused", "refused")
            return "decline", "failed", None
        if len(body) > runner.MAX_MESSAGE:
            body = body[:runner.MAX_MESSAGE - len(runner.CUT_LINE)].rstrip() + runner.CUT_LINE
        return "post", body, None

    def holds_secret(self, member, body):
        """Whether the text holds the member token, or a line or a value of a secret file (`_secret_parts`). A net,
        not a wall."""
        try:
            secrets = [runner._read_private(member.token_file, runner.MAX_SECRETS).decode("utf-8").strip()]
            for path in self.config.secret_files:
                # The CLI's own file: its mode is the CLI's business, and it may be a link.
                descriptor = runner.os.open(path, runner.os.O_RDONLY | runner.os.O_NONBLOCK)
                with runner.os.fdopen(descriptor, "rb") as source:
                    data = source.read(runner.MAX_SECRETS + 1)
                if len(data) > runner.MAX_SECRETS:
                    raise ValueError("The secret file is too large")
                secrets += runner._secret_parts(data.decode("utf-8", "replace"))
        except (OSError, ValueError, RecursionError):
            return True  # What cannot be checked is not posted.
        return any(secret and secret in body for secret in secrets)


# At the end: runner.py imports the name above, so this module can also be the first of the two to be imported.
from . import runner  # noqa: E402
