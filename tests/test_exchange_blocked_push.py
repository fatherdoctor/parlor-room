"""What frees a link that stopped because the carrier blocked a push (docs/designs/v05-exchange-room.md, section 3.10).

Two real sites, the real loop of the carrier and the real git carrier with its secret check, over one bare repository in
a temporary folder. The sites are those of test_exchange_join.py, and the repository is that of
test_exchange_carrier_git.py. Every message is invented, and the value that looks like a secret is made at run time.
"""

import unittest

import test_exchange_carrier_git as git_tests
import test_exchange_join as join
from parlor_room.exchange import api, carrier, records
from parlor_room.room import store


# The words that both checks look for behind "BEGIN". The check of the room reads at most 40 characters between them, and
# the one of the carrier reads any number, so a longer stretch passes the first and stops at the second.
KIND = " ".join(("PRIVATE", "KEY"))
STRETCH = 41
STOPPED, GOES_ON = ("stopped", "secret_blocked"), ("current", None)


class BlockedPushTests(join.JoinTests, git_tests.GitCase):
    test_two_sites_pair_talk_ask_change_keys_and_cut = None

    def setUp(self):
        git_tests.GitCase.setUp(self)
        join.JoinTests.setUp(self)
        self.ticks, self.loops = 0, {}

    def loop(self, name):
        """The carrier of one site. The sites name no address that git takes, so the carrier gets the one of the test."""
        if name not in self.loops:
            self.loops[name] = carrier.Loop(
                self.sites[name].room.exchange.carrier_socket, self.top / f"state-{name}",
                lambda _repository, folder, pair: git_tests.GitCarrier(git_tests.URL, folder, pair),
                clock=lambda: store.CLOCK(), ticks=lambda: self.ticks)
        return self.loops[name]

    def state(self, name):
        return self.terminal(name).peek(), self.outbox(name), self.rows(name, "SELECT * FROM exchange_seen")

    def carrier_pass(self, name):
        """One pass of the real loop, with a fetch and a push each time. True when another pass can bring more."""
        self.ticks += records.FETCH_QUIET_SECONDS
        before = self.state(name)
        word = self.loop(name).once()
        # After a refused rewrite the next pass sends the same lines as a step forward.
        return word == "force_refused" or self.state(name) != before

    def new_carrier(self):
        self.loops.pop("north").carrier.close()

    def remove(self, seq):
        answer = self.call("north", api.delete, role="operator", seq=seq)
        self.assertEqual((answer.code, answer.data), (200, {"removed": True, "partner": "asked"}))

    def test_the_removal_of_the_message_frees_the_link_and_a_later_pass_does_not(self):
        self.start()
        self.invite()
        self.accept()
        self.settle()
        for name in join.SITES:
            self.confirm(name)
            self.settle()
        self.admitted()
        value = " ".join(("-----BEGIN", "A" * STRETCH, KIND))
        for repository, rule in (("takes a rewrite", None), ("refuses a rewrite", git_tests.ONLY_FORWARD)):
            if rule:
                self.script(self.remote / "hooks/pre-receive", rule)
            behind = f"A line behind it, where the repository {repository}."
            self.say("north", value)
            self.say("north", behind)
            blocked = self.said[value]
            for step, act, link in (
                ("the push", lambda: None, STOPPED),
                ("a later pass by itself", lambda: None, STOPPED),
                ("a new start of the carrier", self.new_carrier, STOPPED),
                ("Remove", lambda: self.remove(blocked), GOES_ON),
                ("a pass after it", lambda: None, GOES_ON),
            ):
                with self.subTest(repository=repository, step=step):
                    act()
                    self.settle()
                    shown = self.page("north")["exchange"]
                    self.assertEqual((shown["link"], shown["link_reason"]), link)
                    # The room's check let the line pass: it has a number and waits, and so does the line behind it.
                    state = {"state": "queued" if link == STOPPED else "taken"}
                    self.assertEqual(shown["outbound"][str(self.said[behind])], state)
                    if link == STOPPED:
                        self.assertEqual(shown["outbound"][str(blocked)], state)
                    arrived = [row["body"] for row in self.messages("south")]
                    self.assertEqual(behind in arrived, link == GOES_ON)
                    self.assertNotIn(value, arrived)


if __name__ == "__main__":
    unittest.main()
