"""The webhook transport: one total deadline for a request, with synthetic loopback receivers."""

import os
import socket
import threading
import time
import unittest
from unittest.mock import patch

import hooks
from test_hooks import URL


class Plain:
    """Stands in for TLS, so that a synthetic receiver can trickle plain bytes at the real socket."""

    def wrap_socket(self, sock, server_hostname=None):
        return sock


def dialer(address):
    """socket.create_connection that reaches the loopback receiver whatever was looked up."""
    def connect(_, timeout=None):
        peer = socket.socket()
        peer.settimeout(timeout)
        try:
            peer.connect(address)
        except OSError:
            peer.close()
            raise
        return peer
    return connect


def wait_until(check):
    end = time.monotonic() + 3
    while not check() and time.monotonic() < end:
        time.sleep(.01)
    return check()


class Deadline(unittest.TestCase):
    LIMIT = .4

    def setUp(self):
        patcher = patch.object(hooks, "POST_LIMIT", self.LIMIT)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.threads = threading.active_count()

    def post(self, ident="evt_test"):
        began = time.monotonic()
        try:
            return hooks.post(URL, b"{}", {"webhook-id": ident})
        finally:
            self.took = time.monotonic() - began

    def receiver(self, answer):
        """A loopback receiver. Every callback address leads to it; `closed` counts connections the sender gave up."""
        server = socket.create_server(("127.0.0.1", 0))
        address = server.getsockname()
        self.closed = []

        def serve(peer):
            with peer:
                try:
                    answer(peer)
                except OSError:
                    pass
                self.closed.append(1)

        server.settimeout(.05)
        over = threading.Event()

        def accept():
            while not over.is_set():
                try:
                    peer = server.accept()[0]
                except TimeoutError:
                    continue
                threading.Thread(target=serve, args=(peer,), daemon=True).start()

        acceptor = threading.Thread(target=accept, daemon=True)
        acceptor.start()

        def stop():
            over.set()
            acceptor.join(2)
            server.close()

        self.addCleanup(stop)
        for target, name, value in (
                (hooks, "public", lambda address: True),
                (socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]),
                (socket, "create_connection", dialer(address))):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.threads = threading.active_count()

    def settled(self, connections):
        self.assertLess(self.took, self.LIMIT + .6)
        self.assertTrue(wait_until(lambda: len(self.closed) == connections), "the connection stayed open")
        self.assertTrue(wait_until(lambda: threading.active_count() <= self.threads), "a thread stayed")

    def test_a_tls_start_that_stalls(self):
        def silent(peer):
            while peer.recv(4096):
                pass

        self.receiver(silent)
        fds = len(os.listdir("/dev/fd"))
        for i in range(3):
            with self.assertRaises(TimeoutError):
                self.post()
            self.settled(i + 1)
        self.assertTrue(wait_until(lambda: len(os.listdir("/dev/fd")) <= fds), "a file descriptor stayed")

    def test_an_answer_that_trickles_in(self):
        heads = {"head": b"HTTP/1.1 200 OK\r\nX-Slow: ", "body": b"HTTP/1.1 200 OK\r\nContent-Length: 4096\r\n\r\n"}
        stage = []

        def trickle(peer):
            peer.recv(4096)
            peer.sendall(heads[stage[-1]])
            for _ in range(200):  # each byte well inside any per-read timeout
                peer.sendall(b"a")
                time.sleep(.03)

        self.receiver(trickle)
        fds = len(os.listdir("/dev/fd"))
        with patch.object(hooks.ssl, "create_default_context", Plain):
            for i, part in enumerate(heads):
                stage.append(part)
                with self.subTest(part=part):
                    with self.assertRaises(TimeoutError):
                        self.post("msg_verification_x")
                    self.settled(i + 1)
        self.assertTrue(wait_until(lambda: len(os.listdir("/dev/fd")) <= fds), "a file descriptor stayed")

    def test_an_answer_in_time_is_returned(self):
        def quick(peer):
            peer.recv(4096)
            peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

        self.receiver(quick)
        with patch.object(hooks.ssl, "create_default_context", Plain):
            self.assertEqual(self.post("msg_verification_x"), (200, b"ok"))
        self.settled(1)

    def test_a_refused_connection_keeps_its_own_error(self):
        closed = socket.create_server(("127.0.0.1", 0))
        address = closed.getsockname()
        closed.close()
        with patch.object(hooks, "public", lambda a: True), \
                patch.object(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 443))]), \
                patch.object(socket, "create_connection", dialer(address)), \
                self.assertRaises(ConnectionRefusedError):
            self.post()

    def test_a_slow_answer_keeps_the_whole_limit_with_many_addresses(self):
        def slow(peer):
            peer.recv(4096)
            time.sleep(self.LIMIT / 2)  # longer than one address's share of the connect time
            peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")

        self.receiver(slow)
        found = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))] * 8
        with patch.object(socket, "getaddrinfo", lambda *a, **k: found), patch.object(hooks.ssl, "create_default_context", Plain):
            self.assertEqual(self.post(), (200, b""))
        self.settled(1)

    def test_a_dead_first_address_leaves_time_for_the_next(self):
        tried = []

        def connect(address, timeout=None):
            tried.append((address[0], timeout))
            if len(tried) == 1:
                time.sleep(timeout)  # as a blackholed address does
                raise TimeoutError()
            raise ConnectionRefusedError()

        found = [(2, 1, 6, "", (address, 443)) for address in ("1.1.1.1", "8.8.8.8")]
        with patch.object(socket, "getaddrinfo", lambda *a, **k: found), patch.object(socket, "create_connection", connect), \
                self.assertRaises(ConnectionRefusedError):
            self.post()
        self.assertEqual([address for address, _ in tried], ["1.1.1.1", "8.8.8.8"])
        self.assertLessEqual(tried[0][1], self.LIMIT / 2)

    def stalled_names(self):
        release, asked, connected = threading.Event(), [], []

        def resolve(*args, **kwargs):
            asked.append(1)
            release.wait(5)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]

        def connect(*args, **kwargs):
            connected.append(1)
            raise ConnectionRefusedError()

        for name, value in (("getaddrinfo", resolve), ("create_connection", connect)):
            patcher = patch.object(socket, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(release.set)
        return release, asked, connected

    def test_a_name_lookup_that_stalls_sends_nothing_later(self):
        release, asked, connected = self.stalled_names()
        with self.assertRaises(TimeoutError):
            self.post()
        self.assertLess(self.took, self.LIMIT + .6)
        release.set()
        self.assertTrue(wait_until(lambda: threading.active_count() <= self.threads), "a thread stayed")
        self.assertEqual(connected, [])

    def test_abandoned_requests_do_not_pile_up(self):
        release, asked, connected = self.stalled_names()
        def held():
            return sum(t.is_alive() for t in hooks._strays)

        with patch.object(hooks, "STRAYS", 2):
            for _ in range(2):
                with self.assertRaises(TimeoutError):
                    self.post()
            with self.assertRaises(hooks.Crowded):
                self.post()
            self.assertLess(self.took, self.LIMIT / 2)
            self.assertEqual((len(asked), held()), (2, 2))
            release.set()
            self.assertTrue(wait_until(lambda: not held()))
            with self.assertRaises(ConnectionRefusedError):
                self.post()
