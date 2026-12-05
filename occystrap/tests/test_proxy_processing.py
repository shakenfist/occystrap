"""Tests for in-flight accounting of image processing.

Every thread started here is a daemon. These tests make a thread wait
for a concurrency slot on purpose, so a regression which never
releases one leaves it waiting for ever -- and a non-daemon thread
then holds the interpreter open at exit, hanging the run rather than
failing it.

The proxy's graceful shutdown drains on _ProxyState's
active_processing count, so a request which is not yet in that count
is one a shutdown will not wait for: daemon_threads is True, so it is
killed wherever it had got to, losing its layer cache records and
leaving its statistics out of the shutdown summary.

A thread blocked waiting for a --concurrency slot is in flight. These
tests pin that, and that both the push and the pull path account for
it the same way, which they did not: the pull path acquired the
semaphore and counted afterwards (GitHub issue #225).
"""

import os
import threading
import time
import unittest
from unittest import mock

from occystrap import constants
from occystrap.proxy import ProxyRegistryHandler, _ProxyState
from occystrap.proxy_freshness import FreshnessChecker
from occystrap.tests.test_proxy import (
    _make_test_image, _no_proxy_session, _start_test_proxy,
    _upload_blob)


def _unlink(path):
    """Remove a retained blob, if it is still there."""
    try:
        os.unlink(path)
    except OSError:
        pass


def _await(predicate, timeout=30):
    """Wait for a predicate, returning whether it came true."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class TestProcessingAccounting(unittest.TestCase):
    """_ProxyState.processing() counts before it waits."""

    def test_a_thread_waiting_for_a_slot_is_in_flight(self):
        """The ordering, directly.

        With the count taken after the wait instead, the queued
        thread is invisible: the drain loop sees the count reach
        zero as the holder finishes and returns, while the queued
        thread is just starting a full fetch, filter and push.
        """
        state = _ProxyState(max_concurrent=1)
        holding = threading.Event()
        release = threading.Event()

        def hold():
            with state.processing():
                holding.set()
                release.wait(30)

        def queue():
            with state.processing():
                pass

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.addCleanup(release.set)
        self.assertTrue(holding.wait(30))
        self.assertEqual(1, state.active_processing)

        queued = threading.Thread(target=queue, daemon=True)
        queued.start()

        self.assertTrue(
            _await(lambda: state.active_processing == 2),
            'a thread queued behind the concurrency limit was'
            ' never counted as in flight')

        release.set()
        holder.join(30)
        queued.join(30)
        self.assertEqual(0, state.active_processing)

    def test_the_slot_is_held_for_the_work_and_then_released(self):
        """The semaphore is still a concurrency limit: the queued
        thread runs only once the holder is done, and the slot
        comes back afterwards."""
        state = _ProxyState(max_concurrent=1)
        holding = threading.Event()
        release = threading.Event()
        ran = []

        def hold():
            with state.processing():
                holding.set()
                release.wait(30)
                ran.append('holder')

        def queue():
            with state.processing():
                ran.append('queued')

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.addCleanup(release.set)
        self.assertTrue(holding.wait(30))

        queued = threading.Thread(target=queue, daemon=True)
        queued.start()
        self.assertTrue(
            _await(lambda: state.active_processing == 2))
        self.assertEqual([], ran)

        release.set()
        holder.join(30)
        queued.join(30)
        self.assertEqual(['holder', 'queued'], ran)
        # Both slots returned, so a third pass does not block
        self.assertTrue(
            state.processing_semaphore.acquire(timeout=30))

    def test_the_count_comes_back_down_when_the_work_raises(self):
        state = _ProxyState(max_concurrent=1)

        def boom():
            with state.processing():
                raise RuntimeError('processing exploded')

        self.assertRaises(RuntimeError, boom)
        self.assertEqual(0, state.active_processing)
        self.assertTrue(
            state.processing_semaphore.acquire(timeout=30))


class _FakeHandler(ProxyRegistryHandler):
    """A handler with just the state the read path needs.

    The real handler reads its state off the server it is serving
    for, so the property is overridden rather than assigned.
    """

    def __init__(self, state):
        self._state = state

    @property
    def state(self):
        return self._state


class TestBothPathsAccountTheSameWay(unittest.TestCase):
    """The push path and the pull path use the one helper."""

    def test_the_pull_path_counts_a_queued_fetch(self):
        """A pull-through fetch waiting for a slot is in flight.

        Driven through _fresh_downstream_response() rather than
        through _ProxyState, so that it is the pull path's own
        accounting being tested and not the helper's.
        """
        state = _ProxyState(
            downstream_uri='downstream.example.com',
            upstream_uri='upstream.example.com',
            max_concurrent=1)
        state.freshness = FreshnessChecker(0)
        holding = threading.Event()
        release = threading.Event()

        def hold():
            with state.processing():
                holding.set()
                release.wait(30)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.addCleanup(release.set)
        self.assertTrue(holding.wait(30))

        handler = _FakeHandler(state)
        fetched = threading.Event()

        with mock.patch.object(
                ProxyRegistryHandler,
                '_get_downstream_image',
                return_value=mock.MagicMock()), \
            mock.patch.object(
                ProxyRegistryHandler, '_probe_downstream',
                return_value=None), \
            mock.patch.object(
                ProxyRegistryHandler, '_pull_and_process',
                side_effect=lambda *a: fetched.set()):

            puller = threading.Thread(
                daemon=True,
                target=handler._fresh_downstream_response,
                args=('myimage', 'latest', 'GET'),
                kwargs={'fetch_on_miss': True})
            puller.start()

            self.assertTrue(
                _await(lambda: state.active_processing == 2),
                'a pull-through fetch waiting for a concurrency'
                ' slot was not counted as in flight')
            self.assertFalse(fetched.is_set())

            release.set()
            holder.join(30)
            puller.join(30)

        self.assertTrue(fetched.is_set())
        self.assertEqual(0, state.active_processing)

    def test_the_push_path_counts_a_queued_push(self):
        """The same for the push path, driven over HTTP.

        The push path has always counted before it waited, so this
        is here to pin that the shared helper did not change it --
        and that both paths now reach the same accounting.
        """
        state = _ProxyState(
            downstream_uri='downstream.example.com',
            max_concurrent=1)
        server, port = _start_test_proxy(state)
        self.addCleanup(server.shutdown)
        base = 'http://127.0.0.1:%d' % port
        sess = _no_proxy_session()

        holding = threading.Event()
        release = threading.Event()

        def hold():
            with state.processing():
                holding.set()
                release.wait(30)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.addCleanup(release.set)
        self.assertTrue(holding.wait(30))

        (manifest_bytes, config_bytes,
         _, layer_blobs) = _make_test_image()
        _upload_blob(sess, base, 'test/img', config_bytes)
        for compressed, _, _ in layer_blobs:
            _upload_blob(sess, base, 'test/img', compressed)
        for path in state.blobs.values():
            self.addCleanup(_unlink, path)

        built = threading.Event()
        codes = []

        with mock.patch(
                'occystrap.proxy.PipelineBuilder') as builder_cls:
            builder = builder_cls.return_value
            output = builder.build_output.return_value
            output.requires_ordered_layers = True
            output.fetch_callback = mock.MagicMock(
                return_value=True)

            def _built_output(*a, **k):
                built.set()
                return output

            builder.build_output.side_effect = _built_output

            def push():
                r = sess.put(
                    '%s/v2/test/img/manifests/latest' % base,
                    data=manifest_bytes,
                    headers={
                        'Content-Type':
                            constants
                            .MEDIA_TYPE_DOCKER_MANIFEST_V2})
                codes.append(r.status_code)

            pusher = threading.Thread(
                target=push, daemon=True)
            pusher.start()

            self.assertTrue(
                _await(lambda: state.active_processing == 2),
                'a push waiting for a concurrency slot was not'
                ' counted as in flight')
            self.assertFalse(built.is_set())

            release.set()
            holder.join(30)
            pusher.join(60)

        self.assertEqual([201], codes)
        self.assertTrue(built.is_set())
        self.assertEqual(0, state.active_processing)
