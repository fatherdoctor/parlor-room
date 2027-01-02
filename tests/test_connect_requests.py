"""A moving clock and synthetic callers for the in-memory connection table."""

import random
import secrets
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from parlor_room.connect_requests import POLL_FIELD, VALUE_FIELD, Requests


PEER = "192.0.2.7"


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.random = random.Random(7)
        self.table = Requests(lambda: self.now, self.random)

    def start(self, peer=PEER, seen=None):
        request = self.table.start(peer, seen)
        self.assertIsInstance(request, dict)
        return request

    def poll(self, request):
        return self.table.poll(request["id"], request[POLL_FIELD])

    def cancel(self, request):
        return self.table.cancel(request["id"], request[POLL_FIELD])

    def take(self, request, account="Moss"):
        return self.table.take(request["id"], request["number"], account)

    def gone(self, request):
        ident = request["id"]
        self.assertNotIn(ident, [card["id"] for card in self.table.waiting()])
        refusal = self.table.poll(secrets.token_hex(8), request[POLL_FIELD])
        self.assertIsInstance(refusal, str)
        self.assertEqual(self.poll(request), refusal)
        self.assertEqual(self.cancel(request), refusal)
        self.assertEqual(self.table.deny(ident), refusal)
        self.assertEqual(self.take(request), refusal)

    def test_start_and_owner_view(self):
        for seen in ("windows", "iphone", None, "unrecognized"):
            with self.subTest(seen=seen):
                request = self.start(seen=seen)
                self.assertEqual(set(request), {"id", POLL_FIELD, "number", "seconds"})
                self.assertEqual(len(bytes.fromhex(request["id"])), 8)
                self.assertEqual(len(bytes.fromhex(request[POLL_FIELD])), 32)
                self.assertEqual(request["seconds"], 180)
                self.now += 12.5
                card, = self.table.waiting()
                self.assertEqual(card, {
                    "id": request["id"], "seen": None if seen == "unrecognized" else seen,
                    "age_seconds": 12, "expires_in": 168, "choices": card["choices"],
                })
                card["choices"].clear()
                self.assertEqual(len(self.table.waiting()[0]["choices"]), 4)
                self.assertEqual(self.poll(request), {"status": "waiting", "seconds_left": 168})
                self.assertIsNone(self.cancel(request))

    def test_answers_and_ends(self):
        for answer in ("waiting", "deny", "wrong", "refused", "approved"):
            for end in ("cancel", "timeout", "poll"):
                if answer == "waiting" and end == "poll":
                    continue
                with self.subTest(answer=answer, end=end):
                    request = self.start()
                    ident = request["id"]
                    self.now += 179.5
                    self.assertEqual(self.poll(request), {"status": "waiting", "seconds_left": 1})
                    value = secrets.token_hex(16)
                    if answer == "deny":
                        self.assertIsNone(self.table.deny(ident))
                    elif answer == "wrong":
                        card, = self.table.waiting()
                        wrong = next(n for n in card["choices"] if n != request["number"])
                        self.assertEqual(self.table.take(ident, wrong, "Kite"), "wrong_number")
                    elif answer in ("refused", "approved"):
                        ticket = self.take(request)
                        self.assertNotIsInstance(ticket, str)
                        self.assertIsInstance(self.take(request), str)
                        self.assertIsInstance(self.table.deny(ident), str)
                        self.assertEqual(self.table.waiting(), [])
                        self.assertIsNone(self.table.finish(ticket, value if answer == "approved" else None))
                        self.assertIsInstance(self.table.finish(ticket, secrets.token_hex(16)), str)
                    if answer != "waiting":
                        self.assertIsInstance(self.table.deny(ident), str)
                        self.assertIsInstance(self.take(request), str)
                        self.assertEqual(self.table.waiting(), [])
                        self.now += (60 if answer == "approved" else 30) - 0.5
                    refusal = self.table.poll(ident, secrets.token_hex(16))
                    self.assertEqual(refusal, self.table.poll(secrets.token_hex(8), request[POLL_FIELD]))
                    self.assertEqual(self.table.cancel(ident, secrets.token_hex(16)), refusal)
                    if end == "cancel":
                        self.assertIsNone(self.cancel(request))
                    elif end == "timeout":
                        self.now += 0.5
                    elif answer == "approved":
                        self.assertEqual(self.poll(request), {"status": "approved", VALUE_FIELD: value})
                        self.now += 0.5
                    else:
                        self.assertEqual(self.poll(request), {"status": "denied"})
                    self.gone(request)
                    self.now += 3600

    def test_taken_request_can_end_during_account_checks(self):
        for end in ("cancel", "timeout"):
            with self.subTest(end=end):
                request = self.start()
                ticket = self.take(request)
                self.assertEqual(self.poll(request)["status"], "waiting")
                if end == "cancel":
                    self.assertIsNone(self.cancel(request))
                else:
                    self.now += 180
                self.assertIsInstance(self.table.finish(ticket, secrets.token_hex(16)), str)
                self.gone(request)

    def race(self, action):
        ready = threading.Barrier(2, timeout=5)

        def run(index):
            ready.wait()
            return action(index)

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, range(2)))

    def test_two_takes_and_two_polls(self):
        request = self.start()
        results = self.race(lambda i: self.take(request, ("Rivet", "Moss")[i]))
        ticket, = [result for result in results if not isinstance(result, str)]
        value = secrets.token_hex(16)
        self.assertIsNone(self.table.finish(ticket, value))
        results = self.race(lambda i: self.poll(request))
        self.assertCountEqual(results, [{"status": "approved", VALUE_FIELD: value}] * 2)
        self.assertIsNone(self.cancel(request))
        self.gone(request)

    def test_numbers_at_capacity(self):
        for cycle in range(20):
            ended = set()
            waiting = {}
            for i in range(30):
                request = self.start(f"192.0.2.{1 + i % 5}")
                number = request["number"]
                cards = {card["id"]: card["choices"] for card in self.table.waiting()}
                choices = cards.pop(request["id"])
                self.assertEqual(choices, sorted(set(choices)))
                self.assertEqual(len(choices), 4)
                self.assertTrue(all(isinstance(n, str) and str(int(n)) == n and 10 <= int(n) <= 99
                                    for n in choices))
                self.assertIn(number, choices)
                self.assertTrue(ended.isdisjoint(choices))
                self.assertTrue(set(waiting.values()).isdisjoint(choices))
                for other in cards.values():
                    # A shared choice could be the number of neither card, and the list would show that.
                    self.assertTrue(set(choices).isdisjoint(other))
                if i < 14:
                    ended.add(number)
                    if i % 2:
                        self.assertIsNone(self.cancel(request))
                    else:
                        self.assertIsNone(self.table.deny(request["id"]))
                else:
                    waiting[request["id"]] = number
            self.assertEqual(len(self.table.waiting()), 16)
            self.now += 3600

    def test_number_after_waiting_timeout(self):
        request = self.start()
        self.now = 359
        self.random.seed(7)
        other = self.start()
        self.assertNotIn(request["number"], self.table.waiting()[0]["choices"])
        self.cancel(other)
        self.now = 360
        self.random.seed(7)
        self.assertEqual(self.start()["number"], request["number"])

    def test_no_free_numbers(self):
        class FourNumbers:
            def sample(self, population, count):
                return list(population[:4])

        self.table = Requests(lambda: self.now, FourNumbers())
        request = self.start()
        self.assertEqual(self.table.start(PEER), "numbers")
        self.assertIsNone(self.cancel(request))
        self.now = 179.5
        self.assertEqual(self.table.start(PEER), "numbers")
        self.now = 180
        self.start()

    def test_last_place(self):
        for count, peer in ((4, lambda i: PEER), (16, lambda i: f"192.0.2.{i + 1}")):
            with self.subTest(count=count):
                first = self.start(peer(0))
                for i in range(1, count - 1):
                    self.start(peer(i))
                results = self.race(lambda i: self.table.start(peer(count)))
                self.assertEqual(results.count("places"), 1)
                self.assertEqual(len(self.table.waiting()), count)
                self.assertIsNone(self.cancel(first))
                self.start(peer(count))
                self.now += 3600

    def test_starts_per_hour(self):
        for count, peer in ((10, lambda i: PEER if i % 2 else "::ffff:" + PEER),
                            (30, lambda i: f"192.0.2.{i + 1}")):
            with self.subTest(count=count):
                base = self.now
                for i in range(count):
                    request = self.start(peer(i))
                    if i % 3 == 0:
                        self.cancel(request)
                    elif i % 3 == 1:
                        self.table.deny(request["id"])
                    self.now += 1
                self.now = base + 3599.5
                self.assertEqual(self.table.start(peer(count)), "hour")
                self.now += 0.5
                self.start(peer(count))
                self.assertEqual(self.table.start(peer(count)), "hour")
                self.now += 3600

    def test_account_windows(self):
        for count in (3, 6):
            with self.subTest(count=count):
                base = self.now
                for i in range(count):
                    request = self.start()
                    if count == 3:
                        wrong = "10" if request["number"] != "10" else "11"
                        self.assertEqual(self.table.take(request["id"], wrong, "Moss"), "wrong_number")
                    else:
                        self.assertIsNone(self.table.finish(self.take(request), secrets.token_hex(16)))
                    self.now += 1
                request = self.start()
                self.assertEqual(self.take(request), "closed")
                self.assertEqual(self.poll(request)["status"], "waiting")
                self.assertIsNone(self.table.finish(self.take(request, "Scout")))
                self.now = base + 3599.5
                request = self.start()
                self.assertEqual(self.take(request), "closed")
                self.now += 0.5
                self.assertIsNone(self.table.finish(self.take(request), secrets.token_hex(16)))
                self.now += 3600

    def test_pending_approval_reserves_one_place(self):
        for i in range(5):
            self.assertIsNone(self.table.finish(self.take(self.start()), secrets.token_hex(16)))
        ticket = self.take(self.start())
        request = self.start()
        self.assertEqual(self.take(request), "closed")
        self.assertIsNone(self.table.finish(ticket))
        self.assertIsNone(self.table.finish(self.take(request), secrets.token_hex(16)))
