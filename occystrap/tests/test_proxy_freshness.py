"""Tests for upstream freshness checking in the proxy."""

import socket
import threading
import time
import unittest
from unittest import mock

import httpx
from click.testing import CliRunner

from occystrap import constants
from occystrap.inputs import registry as input_registry
from occystrap.main import cli
from occystrap.proxy import ProxyRegistryHandler, _ProxyState
from occystrap.proxy_freshness import (
    FreshnessChecker, UpstreamManifestProbe)
from occystrap.tests.test_proxy import (
    _no_proxy_session, _start_test_proxy)
from occystrap.util import APIException


OLD = 'sha256:' + 'a' * 64
NEW = 'sha256:' + 'b' * 64

# The real Image class, captured at import. These tests patch
# occystrap.proxy_freshness.input_registry.Image, which is an
# attribute of the same module object this file imported, so inside a
# patched test input_registry.Image is the mock -- and
# mock.create_autospec() refuses to spec a mock.
_IMAGE_SPEC = input_registry.Image


class TestFreshnessChecker(unittest.TestCase):
    """Direct tests of the freshness rules."""

    def setUp(self):
        self.head = mock.MagicMock(return_value=OLD)

    def test_no_record_is_stale_without_asking(self):
        checker = FreshnessChecker()
        self.assertFalse(
            checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(0, self.head.call_count)

    def test_matching_digest_is_fresh(self):
        checker = FreshnessChecker()
        checker.record('repo', 'tag', OLD)
        self.assertTrue(
            checker.is_fresh('repo', 'tag', self.head))
        self.head.assert_called_once_with('repo', 'tag')

    def test_differing_digest_is_stale(self):
        checker = FreshnessChecker()
        checker.record('repo', 'tag', NEW)
        self.assertFalse(
            checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(1, self.head.call_count)

    def test_records_are_per_tag(self):
        checker = FreshnessChecker()
        checker.record('repo', 'one', OLD)
        self.assertFalse(
            checker.is_fresh('repo', 'two', self.head))
        self.assertEqual(0, self.head.call_count)

    def test_interval_skips_upstream(self):
        checker = FreshnessChecker(interval=60)
        checker.record('repo', 'tag', OLD)
        with mock.patch(
                'occystrap.proxy_freshness.time.monotonic',
                return_value=checker._records[
                    'repo:tag']['checked'] + 10):
            self.assertTrue(
                checker.is_fresh('repo', 'tag', self.head))
            self.assertTrue(
                checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(0, self.head.call_count)

    def test_interval_expiry_asks_upstream_again(self):
        checker = FreshnessChecker(interval=60)
        checker.record('repo', 'tag', OLD)
        checked = checker._records['repo:tag']['checked']
        with mock.patch(
                'occystrap.proxy_freshness.time.monotonic',
                return_value=checked + 61):
            self.assertTrue(
                checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(1, self.head.call_count)

    def test_mismatch_still_counts_as_a_check(self):
        checker = FreshnessChecker(interval=60)
        checker.record('repo', 'tag', NEW)
        checked = checker._records['repo:tag']['checked']
        with mock.patch(
                'occystrap.proxy_freshness.time.monotonic',
                return_value=checked + 61):
            self.assertFalse(
                checker.is_fresh('repo', 'tag', self.head))
        self.assertGreater(
            checker._records['repo:tag']['checked'], checked)

    def test_raising_upstream_is_fresh(self):
        checker = FreshnessChecker()
        checker.record('repo', 'tag', OLD)
        self.head.side_effect = RuntimeError('down')
        self.assertTrue(
            checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(1, self.head.call_count)

    def test_failed_check_still_counts_as_a_check(self):
        """A check which could not be completed is itself a
        check, so the interval rate limits it like any other.
        Without that an upstream outage would mean a probe --
        and a warning -- on every single request for as long
        as the outage lasted."""
        checker = FreshnessChecker(interval=60)
        checker.record('repo', 'tag', OLD)
        checked = checker._records['repo:tag']['checked']
        self.head.side_effect = RuntimeError('down')
        with mock.patch(
                'occystrap.proxy_freshness.time.monotonic',
                return_value=checked + 61):
            self.assertTrue(
                checker.is_fresh('repo', 'tag', self.head))
            # The check time moved on, so the next request is
            # inside the interval and upstream is not asked
            # again.
            self.assertTrue(
                checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(1, self.head.call_count)
        self.assertGreater(
            checker._records['repo:tag']['checked'], checked)

    def test_recorded_none_is_stale_without_asking(self):
        checker = FreshnessChecker()
        checker.record('repo', 'tag', None)
        self.assertFalse(
            checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(0, self.head.call_count)

    def test_recorded_none_inside_interval_is_fresh(self):
        """The interval is checked before the digest, so a
        registry which sends no digest header is not
        re-fetched on every request."""
        checker = FreshnessChecker(interval=60)
        checker.record('repo', 'tag', None)
        checked = checker._records['repo:tag']['checked']
        with mock.patch(
                'occystrap.proxy_freshness.time.monotonic',
                return_value=checked + 10):
            self.assertTrue(
                checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(0, self.head.call_count)

    def test_recorded_none_outside_interval_is_stale(self):
        checker = FreshnessChecker(interval=60)
        checker.record('repo', 'tag', None)
        checked = checker._records['repo:tag']['checked']
        with mock.patch(
                'occystrap.proxy_freshness.time.monotonic',
                return_value=checked + 61):
            self.assertFalse(
                checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(0, self.head.call_count)

    def test_recorded_none_still_counts_as_a_check(self):
        """Finding no digest to compare against is itself a
        check, so the interval rate limits it like any other.
        Without that, a registry which sends no digest header
        would be re-fetched on every single request."""
        checker = FreshnessChecker(interval=60)
        checker.record('repo', 'tag', None)
        checked = checker._records['repo:tag']['checked']
        with mock.patch(
                'occystrap.proxy_freshness.time.monotonic',
                return_value=checked + 61):
            self.assertFalse(
                checker.is_fresh('repo', 'tag', self.head))
            # The check time moved on, so the next request is
            # inside the interval and is not re-fetched again.
            self.assertTrue(
                checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(0, self.head.call_count)

    def test_revision_is_none_without_a_record(self):
        checker = FreshnessChecker()
        self.assertIsNone(checker.revision('repo', 'tag'))

    def test_revision_changes_only_when_recorded(self):
        """The property the proxy's read path relies on.

        The read path decides staleness once, before taking the
        per-tag lock, and under the lock asks only whether
        another thread re-fetched the tag meanwhile. A check
        must therefore leave the revision alone however it
        turned out, and record() must always change it -- for a
        tag whose digest is unchanged as much as for one which
        moved, because a herd waiting on the lock has to be able
        to tell that the work was done.
        """
        checker = FreshnessChecker()
        checker.record('repo', 'tag', OLD)
        first = checker.revision('repo', 'tag')
        self.assertIsNotNone(first)

        # A check which finds the tag stale does not touch it
        self.head.return_value = NEW
        self.assertFalse(
            checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(first, checker.revision('repo', 'tag'))

        # Nor does one which finds it fresh, or one which could
        # not reach upstream at all
        self.head.return_value = OLD
        self.assertTrue(
            checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(first, checker.revision('repo', 'tag'))
        self.head.side_effect = RuntimeError('upstream down')
        self.assertTrue(
            checker.is_fresh('repo', 'tag', self.head))
        self.assertEqual(first, checker.revision('repo', 'tag'))

        # Re-recording does, even with the same digest
        checker.record('repo', 'tag', OLD)
        self.assertNotEqual(
            first, checker.revision('repo', 'tag'))

    def test_revisions_are_per_tag(self):
        checker = FreshnessChecker()
        checker.record('repo', 'one', OLD)
        checker.record('repo', 'two', OLD)
        self.assertNotEqual(
            checker.revision('repo', 'one'),
            checker.revision('repo', 'two'))

    def test_no_upstream_callable_is_a_programming_error(self):
        """A missing probe must not look like an outage.

        The failed-check path serves the cache and logs a
        warning, so a None probe reaching it would be reported
        as an unreachable upstream and the proxy would look
        healthy while checking nothing.
        """
        checker = FreshnessChecker()
        checker.record('repo', 'tag', OLD)
        self.assertRaises(
            ValueError, checker.is_fresh, 'repo', 'tag', None)


def _manifest_body(digest):
    """The manifest body downstream holds for a digest.

    Derived from the digest so that a test can tell the content a
    re-fetch left downstream holding from the content it replaced.
    Asserting on Docker-Content-Digest alone cannot: the header is
    forwarded from the response the handler chose, so a handler
    which sent the right header and the wrong body, or no body,
    would pass.
    """
    return ('{"schemaVersion": 2, "content": "%s"}' % digest).encode()


def _head_resp(digest):
    """Build a fake upstream HEAD response."""
    resp = mock.create_autospec(httpx.Response, instance=True)
    resp.headers = (
        {} if digest is None
        else {'Docker-Content-Digest': digest})
    return resp


def _downstream_resp(digest, body=None):
    """Build a fake downstream manifest response.

    Autospecced against httpx.Response rather than a bare
    MagicMock: the proxy copies the body with the httpx API, and a
    MagicMock answers an API from any other HTTP library just as
    happily, so the response the client actually receives would be
    whatever the handler asked for. See the module docstring of
    occystrap/tests/test_proxy_streaming.py.
    """
    if body is None:
        body = _manifest_body(digest)
    resp = mock.create_autospec(httpx.Response, instance=True)
    resp.headers = {
        'Content-Type':
            constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
        'Docker-Content-Digest': digest,
        'Content-Length': str(len(body)),
    }
    resp.iter_bytes.return_value = [body]
    return resp


class _FreshnessProxyFixture:
    """A running proxy with a fake downstream and a fake probe.

    `interval` is what --upstream-check-interval is set to, so
    the rate limited mode can be exercised against this same
    fixture rather than a second copy of it.
    """

    interval = 0

    def setUp(self):
        self.state = _ProxyState(
            downstream_uri='downstream.example.com',
            upstream_uri='upstream.example.com',
            upstream_check_interval=self.interval)
        self.probe = mock.MagicMock(return_value=OLD)
        self.state.upstream_probe = self.probe

        # What downstream currently holds, or None
        self.held = {'digest': OLD}
        self.downstream = mock.create_autospec(
            _IMAGE_SPEC, instance=True)
        self.downstream.request_url.side_effect = (
            self._downstream_request)

        self.fetches = []

        def refetch(repo, tag):
            # A re-fetch leaves downstream holding the
            # new content and records what upstream said
            self.fetches.append((repo, tag))
            self.held['digest'] = NEW
            self.state.freshness.record(repo, tag, NEW)

        # What a fetch does, so a test can replace it
        self.pull_impl = refetch

        def fake_pull(handler, repo, tag):
            return self.pull_impl(repo, tag)

        patches = [
            mock.patch.object(
                ProxyRegistryHandler,
                '_get_downstream_image',
                return_value=self.downstream),
            mock.patch.object(
                ProxyRegistryHandler, '_pull_and_process',
                autospec=True, side_effect=fake_pull),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        self.server, port = _start_test_proxy(self.state)
        self.addCleanup(self.server.shutdown)
        self.addr = ('127.0.0.1', port)
        self.base = 'http://127.0.0.1:%d' % port
        self.sess = _no_proxy_session()
        self.url = '%s/v2/myimage/manifests/latest' % self.base

    def _downstream_request(
            self, method, url, headers=None, stream=False):
        if self.held['digest'] is None:
            raise APIException('not found', method, url, 404, '', {})
        return _downstream_resp(self.held['digest'])

    def _raw_bytes(self, method, reference='latest'):
        """Every byte the proxy answers one request with.

        A client discards whatever a HEAD answers with, so nothing
        asserted on a response object can tell a HEAD which sent a
        body from one which did not. Reading the socket can.
        """
        request = (
            '%s /v2/myimage/manifests/%s HTTP/1.1\r\n'
            'Host: %s:%d\r\n'
            'Connection: close\r\n\r\n'
            % ((method, reference) + self.addr)).encode()
        chunks = []
        with socket.create_connection(
                self.addr, timeout=60) as sock:
            sock.sendall(request)
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        head, _, body = b''.join(chunks).partition(b'\r\n\r\n')
        return head, body

    def _counters(self):
        return {
            'hits': self.state.pull_cache_hits,
            'misses': self.state.pull_cache_misses,
            'stale': self.state.pull_cache_stale,
            'pulled': self.state.images_pulled,
        }


class TestProxyFreshness(
        _FreshnessProxyFixture, unittest.TestCase):
    """Freshness checking as seen through the proxy, checking
    upstream on every request."""

    def test_get_fresh_hit_serves_cache(self):
        self.state.freshness.record('myimage', 'latest', OLD)
        r = self.sess.get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(OLD, r.headers['Docker-Content-Digest'])
        self.assertEqual(_manifest_body(OLD), r.content)
        self.assertEqual([], self.fetches)
        self.assertEqual(
            {'hits': 1, 'misses': 0, 'stale': 0, 'pulled': 1},
            self._counters())

    def test_get_stale_hit_refetches(self):
        self.state.freshness.record('myimage', 'latest', OLD)
        self.probe.return_value = NEW
        r = self.sess.get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(NEW, r.headers['Docker-Content-Digest'])
        self.assertEqual(_manifest_body(NEW), r.content)
        self.assertEqual([('myimage', 'latest')], self.fetches)
        # NEW above is what the read-back returned, where the
        # probe before the fetch returned OLD: the read-back
        # really went to downstream. It needs no cache
        # invalidation to do so, because it issues a raw
        # request_url() and the Image's cached manifest is only
        # consulted by get_manifest(), which the proxy never
        # calls on a downstream Image.
        self.assertEqual(
            0, self.downstream.clear_manifest_cache.call_count)
        self.assertEqual(
            {'hits': 0, 'misses': 1, 'stale': 1, 'pulled': 1},
            self._counters())

    def test_head_stale_does_not_serve_stale_answer(self):
        self.state.freshness.record('myimage', 'latest', OLD)
        self.probe.return_value = NEW
        r = self.sess.head(self.url)
        self.assertEqual(200, r.status_code)
        # Downstream held OLD; the answer must be the
        # re-fetched content, not the stale copy.
        self.assertEqual(NEW, r.headers['Docker-Content-Digest'])
        self.assertEqual([('myimage', 'latest')], self.fetches)
        self.assertEqual(
            {'hits': 0, 'misses': 0, 'stale': 1, 'pulled': 0},
            self._counters())

    def test_head_fresh_serves_cache_without_fetch(self):
        self.state.freshness.record('myimage', 'latest', OLD)
        r = self.sess.head(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(OLD, r.headers['Docker-Content-Digest'])
        # A HEAD carries the length of the body it would have
        # sent, and none of the body itself.
        self.assertEqual(
            str(len(_manifest_body(OLD))),
            r.headers['Content-Length'])
        self.assertEqual(b'', r.content)
        self.assertEqual([], self.fetches)
        self.assertEqual(
            {'hits': 0, 'misses': 0, 'stale': 0, 'pulled': 0},
            self._counters())

    def test_head_sends_no_body_where_a_get_sends_one(self):
        """A HEAD answers with headers and nothing else.

        The GET half is the control: it proves this test can see a
        body at all, so the HEAD assertion is not vacuously true.
        A stray body after a HEAD's headers is read as the start of
        the next response on a kept-alive connection.
        """
        self.state.freshness.record('myimage', 'latest', OLD)

        head, body = self._raw_bytes('GET')
        self.assertIn(b' 200 ', head.split(b'\r\n')[0])
        self.assertEqual(_manifest_body(OLD), body)

        head, body = self._raw_bytes('HEAD')
        self.assertIn(b' 200 ', head.split(b'\r\n')[0])
        self.assertIn(
            b'Content-Length: %d' % len(_manifest_body(OLD)), head)
        self.assertEqual(b'', body)

    def test_head_miss_is_404_without_fetch(self):
        self.held['digest'] = None
        r = self.sess.head(self.url)
        self.assertEqual(404, r.status_code)
        self.assertEqual([], self.fetches)
        self.assertEqual(0, self.probe.call_count)
        self.assertEqual(
            {'hits': 0, 'misses': 0, 'stale': 0, 'pulled': 0},
            self._counters())

    def test_concurrent_stale_gets_fetch_once(self):
        """A herd of clients on one stale tag is one fetch.

        The per-tag lock and the re-probe taken under it are
        what make that true: without the re-probe every thread
        which got past the unlocked probe would fetch again,
        and the rest of the suite would not notice.
        """
        self.state.freshness.record('myimage', 'latest', OLD)
        self.probe.return_value = NEW
        clients = 4
        ready = threading.Barrier(clients)

        def slow_pull(repo, tag):
            # Slow enough that the other clients are waiting
            # on the pull lock rather than arriving after it
            time.sleep(0.2)
            self.fetches.append((repo, tag))
            self.held['digest'] = NEW
            self.state.freshness.record(repo, tag, NEW)

        self.pull_impl = slow_pull

        codes = []
        codes_lock = threading.Lock()

        def request():
            ready.wait()
            r = _no_proxy_session().get(self.url)
            with codes_lock:
                codes.append(r.status_code)

        threads = [threading.Thread(target=request)
                   for _ in range(clients)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)

        self.assertEqual([200] * clients, codes)
        self.assertEqual(1, len(self.fetches))
        self.assertEqual(1, self.state.pull_cache_stale)
        self.assertEqual(
            clients - 1, self.state.pull_cache_hits)

    def test_get_failed_fetch_is_502(self):
        """An upstream fetch which raises is a 502 and a
        counted failure, not a served stale copy."""
        self.state.freshness.record('myimage', 'latest', OLD)
        self.probe.return_value = NEW

        def boom(repo, tag):
            raise RuntimeError('upstream exploded')

        self.pull_impl = boom

        r = self.sess.get(self.url)
        self.assertEqual(502, r.status_code)
        self.assertEqual(1, self.state.images_failed)
        self.assertEqual(
            {'hits': 0, 'misses': 0, 'stale': 0, 'pulled': 0},
            self._counters())

    def test_get_downstream_still_missing_is_502(self):
        """A fetch which reports success but leaves downstream
        without the tag is a 502 which counts no pull.

        It does count a failure. A 502 no statistic accounts for
        makes the shutdown summary disagree with what clients
        saw, which is the one thing an operator reads it for.
        """
        self.held['digest'] = None

        def pull_nothing(repo, tag):
            self.fetches.append((repo, tag))

        self.pull_impl = pull_nothing

        r = self.sess.get(self.url)
        self.assertEqual(502, r.status_code)
        self.assertEqual([('myimage', 'latest')], self.fetches)
        self.assertEqual(1, self.state.images_failed)
        self.assertEqual(
            {'hits': 0, 'misses': 0, 'stale': 0, 'pulled': 0},
            self._counters())

    def test_get_downstream_error_after_fetch_is_counted(self):
        """The read-back raising rather than coming up empty.

        Same verdict and same count: the fetch worked and the
        proxy still cannot answer, which is a failure of this
        request however downstream expressed it.
        """
        self.held['digest'] = None
        fetched = []

        def pull_then_break(repo, tag):
            self.fetches.append((repo, tag))
            fetched.append((repo, tag))

        self.pull_impl = pull_then_break
        before_fetch = self._downstream_request

        def downstream(method, url, headers=None, stream=False):
            if fetched:
                raise APIException(
                    'downstream exploded', method, url,
                    500, '', {})
            return before_fetch(
                method, url, headers=headers, stream=stream)

        self.downstream.request_url.side_effect = downstream

        r = self.sess.get(self.url)
        self.assertEqual(502, r.status_code)
        self.assertEqual([('myimage', 'latest')], self.fetches)
        self.assertEqual(1, self.state.images_failed)
        self.assertEqual(
            {'hits': 0, 'misses': 0, 'stale': 0, 'pulled': 0},
            self._counters())

    def test_head_downstream_lost_a_stale_tag_is_counted(self):
        """The same unreadable read-back on the HEAD path.

        A HEAD can only reach the read-back by way of a stale
        re-fetch, so this is the stale case rather than the miss
        case: the answer is a 404, and it is counted as a
        failure rather than as a stale re-fetch which worked.
        """
        self.state.freshness.record('myimage', 'latest', OLD)
        self.probe.return_value = NEW

        def pull_and_lose_it(repo, tag):
            self.fetches.append((repo, tag))
            self.held['digest'] = None

        self.pull_impl = pull_and_lose_it

        r = self.sess.head(self.url)
        self.assertEqual(404, r.status_code)
        self.assertEqual([('myimage', 'latest')], self.fetches)
        self.assertEqual(1, self.state.images_failed)
        self.assertEqual(0, self.state.pull_cache_stale)

    def test_head_failure_is_404_and_counted(self):
        """The region HEAD renders as a 404 now covers the
        upstream fetch and the downstream read-back, so a
        failure there is counted rather than left invisible."""
        self.state.freshness.record('myimage', 'latest', OLD)
        self.probe.return_value = NEW

        def boom(repo, tag):
            raise RuntimeError('upstream exploded')

        self.pull_impl = boom

        r = self.sess.head(self.url)
        self.assertEqual(404, r.status_code)
        self.assertEqual(1, self.state.images_failed)
        self.assertEqual(0, self.state.pull_cache_stale)

    def test_head_downstream_error_is_404_and_logged(self):
        """A failure the read path does not handle is still
        answered as a 404, as it was before freshness checking
        existed, but the region that covers is now the whole
        read path -- so the failure is logged and counted
        rather than being indistinguishable from a tag which
        does not exist."""
        self.downstream.request_url.side_effect = APIException(
            'downstream exploded', 'HEAD', self.url, 500, '', {})
        with self.assertLogs(
                'occystrap.proxy', level='WARNING') as logged:
            r = self.sess.head(self.url)
        self.assertEqual(404, r.status_code)
        self.assertEqual(1, self.state.images_failed)
        self.assertIn(
            'answering 404', '\n'.join(logged.output))
        self.assertEqual([], self.fetches)

    def test_get_downstream_error_is_502_and_counted(self):
        """The GET path has to guard the read path for the same
        reason the HEAD path does. Unguarded, a non-404 failure
        from either downstream probe left do_GET for
        ThreadingHTTPServer to render as a dropped connection
        rather than the 502 the handler intends, and nothing was
        counted in images_failed -- which docs/internals.md says
        a failed re-fetch is."""
        self.downstream.request_url.side_effect = APIException(
            'downstream exploded', 'GET', self.url, 500, '', {})
        with self.assertLogs(
                'occystrap.proxy', level='WARNING') as logged:
            r = self.sess.get(self.url)
        self.assertEqual(502, r.status_code)
        self.assertEqual(1, self.state.images_failed)
        self.assertIn(
            'answering 502', '\n'.join(logged.output))
        self.assertEqual([], self.fetches)

    def test_a_digest_reference_is_never_checked(self):
        """A digest names immutable content, so upstream cannot
        answer it with anything other than what downstream holds.
        Checking it would spend an upstream HEAD which can never
        report a change, and the first request for each digest --
        which has no freshness record -- would be unverifiable and
        re-fetch the whole image for nothing."""
        url = '%s/v2/myimage/manifests/%s' % (self.base, OLD)
        for method in (self.sess.get, self.sess.head):
            r = method(url)
            self.assertEqual(200, r.status_code)
        self.assertEqual(0, self.probe.call_count)
        self.assertEqual([], self.fetches)
        # One hit and one pull from the GET; the HEAD leaves the
        # pull counters alone as it does for any other verdict.
        self.assertEqual(
            {'hits': 1, 'misses': 0, 'stale': 0, 'pulled': 1},
            self._counters())

    def test_a_digest_reference_downstream_lacks_is_fetched(self):
        """The short circuit is for a hit only: a digest
        downstream does not hold still has to be fetched."""
        self.held['digest'] = None
        url = '%s/v2/myimage/manifests/%s' % (self.base, OLD)
        r = self.sess.get(url)
        self.assertEqual(200, r.status_code)
        self.assertEqual([('myimage', OLD)], self.fetches)

    def test_upstream_check_failure_serves_cache(self):
        self.state.freshness.record('myimage', 'latest', OLD)
        self.probe.side_effect = RuntimeError('upstream down')
        for method in (self.sess.get, self.sess.head):
            r = method(self.url)
            self.assertEqual(200, r.status_code)
            self.assertEqual(
                OLD, r.headers['Docker-Content-Digest'])
        self.assertEqual([], self.fetches)
        self.assertEqual(0, self.state.pull_cache_stale)

    @mock.patch(
        'occystrap.proxy_freshness.input_registry.Image',
        autospec=True)
    def test_multi_arch_index_digest_is_fresh(self, mock_image_cls):
        """Upstream is asked for every manifest type, so a
        multi-architecture tag answers with its index digest,
        which is what was recorded."""
        index_digest = 'sha256:' + 'c' * 64
        upstream = mock_image_cls.return_value

        def head(method, url, headers=None, stream=False):
            accept = (headers or {}).get('Accept', '')
            resp = mock.create_autospec(
                httpx.Response, instance=True)
            # A registry offered a narrower set answers with
            # a platform manifest instead of the index
            if constants.MEDIA_TYPE_OCI_INDEX in accept and (
                    constants.MEDIA_TYPE_DOCKER_MANIFEST_LIST_V2
                    in accept):
                resp.headers = {'Docker-Content-Digest': index_digest}
            else:
                resp.headers = {'Docker-Content-Digest': NEW}
            return resp

        upstream.request_url.side_effect = head
        self.state.upstream_probe = UpstreamManifestProbe(
            'upstream.example.com')
        self.held['digest'] = OLD
        self.state.freshness.record('myimage', 'latest', index_digest)

        r = self.sess.get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual([], self.fetches)
        self.assertEqual(1, self.state.pull_cache_hits)
        self.assertEqual(0, self.state.pull_cache_stale)

        self.assertEqual(1, upstream.request_url.call_count)
        args, kwargs = upstream.request_url.call_args
        self.assertEqual('HEAD', args[0])
        accept = kwargs['headers']['Accept'].split(',')
        for media_type in (
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                constants.MEDIA_TYPE_DOCKER_MANIFEST_LIST_V2,
                constants.MEDIA_TYPE_OCI_MANIFEST,
                constants.MEDIA_TYPE_OCI_INDEX):
            self.assertIn(media_type, accept)

    def test_unverifiable_tag_is_refetched_end_to_end(self):
        """A registry which sends no Docker-Content-Digest.

        The cache then holds a tag whose freshness cannot be
        verified, which the checker reports stale. This is the
        handler's half of that: the tag is re-fetched and
        counted, rather than the recording of None being covered
        only in isolation.
        """
        self.state.freshness.record('myimage', 'latest', None)
        r = self.sess.get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual([('myimage', 'latest')], self.fetches)
        # Nothing to compare against means upstream is never
        # asked for a digest it has already said it has not got.
        self.assertEqual(0, self.probe.call_count)
        self.assertEqual(
            {'hits': 0, 'misses': 1, 'stale': 1, 'pulled': 1},
            self._counters())


class TestProxyFreshnessRateLimited(
        _FreshnessProxyFixture, unittest.TestCase):
    """Freshness checking with --upstream-check-interval set.

    The interval rate limits how often upstream is consulted
    about a tag. It must not change what the proxy does with the
    answer: a check which happens and finds the tag stale has to
    produce a re-fetch, whatever the interval is. Deciding
    staleness by asking the checker a second time under the pull
    lock did not do that -- the second call landed inside the
    interval the first had just refreshed and reported the tag
    fresh -- so every tag which went stale was served stale for
    ever, in the mode the documentation recommends.
    """

    interval = 60

    def _record_an_interval_ago(self, digest):
        """Record a digest as though the interval had expired."""
        with mock.patch(
                'occystrap.proxy_freshness.time.monotonic',
                return_value=time.monotonic() - 3600):
            self.state.freshness.record(
                'myimage', 'latest', digest)

    def test_get_stale_hit_refetches(self):
        self._record_an_interval_ago(OLD)
        self.probe.return_value = NEW
        r = self.sess.get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(NEW, r.headers['Docker-Content-Digest'])
        self.assertEqual([('myimage', 'latest')], self.fetches)
        self.assertEqual(
            {'hits': 0, 'misses': 1, 'stale': 1, 'pulled': 1},
            self._counters())

    def test_head_stale_does_not_serve_stale_answer(self):
        self._record_an_interval_ago(OLD)
        self.probe.return_value = NEW
        r = self.sess.head(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(NEW, r.headers['Docker-Content-Digest'])
        self.assertEqual([('myimage', 'latest')], self.fetches)
        self.assertEqual(1, self.state.pull_cache_stale)

    def test_inside_the_interval_upstream_is_not_asked(self):
        """What the interval is for, from the other side.

        record() stamps the record with the current time, so a
        request arriving straight afterwards is inside the
        interval: upstream is not consulted and the cache is
        served even though the probe would have said the tag had
        changed.
        """
        self.state.freshness.record('myimage', 'latest', OLD)
        self.probe.return_value = NEW
        r = self.sess.get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(OLD, r.headers['Docker-Content-Digest'])
        self.assertEqual(0, self.probe.call_count)
        self.assertEqual([], self.fetches)
        self.assertEqual(
            {'hits': 1, 'misses': 0, 'stale': 0, 'pulled': 1},
            self._counters())

    def test_upstream_is_asked_once_per_stale_request(self):
        """One probe per request, not two.

        Staleness is decided before the lock and not revisited
        under it, so a stale request costs exactly one upstream
        HEAD however the interval is set.
        """
        self._record_an_interval_ago(OLD)
        self.probe.return_value = NEW
        self.sess.get(self.url)
        self.assertEqual(1, self.probe.call_count)

    def test_concurrent_stale_gets_fetch_once(self):
        """The herd still collapses to one fetch.

        With the interval set, the threads waiting on the lock
        cannot ask the checker again to find out that the work
        was done, so they compare the record's revision instead.
        """
        self._record_an_interval_ago(OLD)
        self.probe.return_value = NEW
        clients = 4
        ready = threading.Barrier(clients)

        def slow_pull(repo, tag):
            time.sleep(0.2)
            self.fetches.append((repo, tag))
            self.held['digest'] = NEW
            self.state.freshness.record(repo, tag, NEW)

        self.pull_impl = slow_pull

        codes = []
        codes_lock = threading.Lock()

        def request():
            ready.wait()
            r = _no_proxy_session().get(self.url)
            with codes_lock:
                codes.append(r.status_code)

        threads = [threading.Thread(target=request)
                   for _ in range(clients)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)

        self.assertEqual([200] * clients, codes)
        self.assertEqual(1, len(self.fetches))
        self.assertEqual(1, self.state.pull_cache_stale)
        self.assertEqual(
            clients - 1, self.state.pull_cache_hits)


class TestPushOnlyIgnoresTheInterval(unittest.TestCase):
    """--upstream-check-interval has no effect without
    --upstream, which is what the option's documentation
    claims. A push-only proxy has no freshness checking to rate
    limit: it answers a manifest GET from the session cache of
    what it served, or with a 404, and never builds a probe."""

    def test_push_only_pull_is_404_and_asks_nothing(self):
        state = _ProxyState(
            downstream_uri='downstream.example.com',
            upstream_check_interval=60)
        with mock.patch.object(
                ProxyRegistryHandler,
                '_fresh_downstream_response') as read:
            server, port = _start_test_proxy(state)
            self.addCleanup(server.shutdown)
            r = _no_proxy_session().get(
                'http://127.0.0.1:%d'
                '/v2/myimage/manifests/latest' % port)
        self.assertEqual(404, r.status_code)
        self.assertEqual(0, read.call_count)
        self.assertIsNone(state.upstream_probe)


class TestRecordingAfterPull(unittest.TestCase):
    """The real pull path records what upstream answered."""

    def setUp(self):
        self.state = _ProxyState(
            downstream_uri='downstream.example.com',
            upstream_uri='upstream.example.com')
        self.probe = mock.MagicMock(return_value=OLD)
        self.state.upstream_probe = self.probe
        self.cached = {'yes': False}
        self.pipelines = []

        def run_pipeline(handler, source, output):
            self.pipelines.append(source)
            self.cached['yes'] = True

        def make_image(registry, *args, **kwargs):
            img = mock.create_autospec(_IMAGE_SPEC, instance=True)
            if registry == 'upstream.example.com':
                img.manifest_digest = OLD
                return img

            def request_url(method, url, headers=None, stream=False):
                if not self.cached['yes']:
                    raise APIException(
                        'not found', method, url, 404, '', {})
                return _downstream_resp(OLD)

            img.request_url.side_effect = request_url
            return img

        patches = [
            mock.patch(
                'occystrap.proxy.input_registry.Image',
                autospec=True, side_effect=make_image),
            mock.patch('occystrap.proxy.PipelineBuilder'),
            mock.patch.object(
                ProxyRegistryHandler, '_run_pipeline',
                autospec=True, side_effect=run_pipeline),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        self.server, port = _start_test_proxy(self.state)
        self.addCleanup(self.server.shutdown)
        self.url = (
            'http://127.0.0.1:%d/v2/myimage/manifests/latest' % port)
        self.sess = _no_proxy_session()

    def test_pull_records_upstream_digest(self):
        r = self.sess.get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(1, len(self.pipelines))
        self.assertEqual(1, self.state.pull_cache_misses)

        # The recorded digest is what makes the next request a
        # verified hit rather than another fetch.
        r = self.sess.get(self.url)
        self.assertEqual(200, r.status_code)
        self.probe.assert_called_once_with('myimage', 'latest')
        self.assertEqual(1, len(self.pipelines))
        self.assertEqual(1, self.state.pull_cache_hits)
        self.assertEqual(0, self.state.pull_cache_stale)


class TestUpstreamManifestProbe(unittest.TestCase):
    """The probe's Image cache and request budget.

    Every patch of the Image class here is autospecced, and every
    instance it hands out is specced too. Without that the probe
    can be wholly dead with this file green: a MagicMock accepts
    any constructor signature, so a renamed Image parameter leaves
    proxy_freshness building it with a keyword it no longer takes.
    The TypeError surfaces inside the probe, where
    FreshnessChecker treats a check it could not complete as an
    upstream outage and reports fresh -- so freshness checking
    switches off for ever and the proxy looks like a perfect
    cache. See GitHub issue #222.
    """

    def setUp(self):
        self.built = []
        patch = mock.patch(
            'occystrap.proxy_freshness.input_registry.Image',
            autospec=True, side_effect=self._make_image)
        self.image_cls = patch.start()
        self.addCleanup(patch.stop)

    def _make_image(self, *args, **kwargs):
        img = mock.create_autospec(_IMAGE_SPEC, instance=True)
        img.request_url.return_value = _head_resp(OLD)
        self.built.append((args, kwargs, img))
        return img

    def test_one_image_per_repository(self):
        """A registry's token is scoped to a repository, so
        the Image is reused across tags but not across
        repositories."""
        probe = UpstreamManifestProbe('upstream.example.com')
        self.assertEqual(OLD, probe('one', 'latest'))
        self.assertEqual(OLD, probe('one', 'other'))
        self.assertEqual(1, self.image_cls.call_count)
        self.assertEqual(OLD, probe('two', 'latest'))
        self.assertEqual(2, self.image_cls.call_count)
        self.assertEqual(
            ['one', 'two'],
            [args[1] for args, _, _ in self.built])

    def test_image_is_built_once_under_contention(self):
        """Two threads arriving together build one Image.

        Building outside the lock and discarding the loser leaks
        the loser's thread pool and its per-thread httpx
        clients, which nothing closes, for the life of the
        process -- so the construction has to happen under the
        lock rather than be raced for and thrown away.
        """
        probe = UpstreamManifestProbe('upstream.example.com')
        ready = threading.Barrier(2)

        # The autospecced patch from setUp is reused with a slower
        # side effect rather than stacked with a second patch of the
        # same attribute: mock refuses to autospec an attribute which
        # is already mocked out, and dropping the autospec to stack
        # them is what this file's docstring says not to do.
        self.image_cls.side_effect = self._slow_image

        def go():
            ready.wait()
            probe._image('repo')

        threads = [threading.Thread(target=go)
                   for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)

        self.assertEqual(1, len(self.built))

    def _slow_image(self, *args, **kwargs):
        # Long enough that a second thread arriving at the same
        # moment is inside the construction, not after it
        time.sleep(0.1)
        return self._make_image(*args, **kwargs)

    def test_probe_does_not_retry(self):
        """A failed check is non-fatal by design, so it must
        not spend the default retry budget's backoff sleeps
        inside a handler thread while upstream is down."""
        probe = UpstreamManifestProbe('upstream.example.com')
        probe('one', 'latest')
        _, kwargs, _ = self.built[0]
        self.assertEqual(0, kwargs['retries'])

    def test_missing_digest_header_is_none(self):
        probe = UpstreamManifestProbe('upstream.example.com')
        probe('one', 'latest')
        _, _, img = self.built[0]
        img.request_url.return_value = _head_resp(None)
        self.assertIsNone(probe('one', 'latest'))


class TestProxyStateProbe(unittest.TestCase):
    """How the proxy state builds the probe."""

    def test_no_probe_without_an_upstream(self):
        """Without --upstream no pull handler reaches a probe,
        and building one would cost an httpx client and a
        thread pool for nothing."""
        self.assertIsNone(_ProxyState().upstream_probe)

    def test_scheme_is_read_at_use_not_at_construction(self):
        """Every other ctx.obj read in the proxy is lazy, so
        a caller which populates ctx.obj after building the
        state still gets the right scheme."""
        ctx = mock.MagicMock()
        ctx.obj = None
        state = _ProxyState(
            upstream_uri='upstream.example.com', ctx=ctx)
        ctx.obj = {'INSECURE': True}
        probe = state.upstream_probe
        self.assertFalse(probe._secure)
        # And it is built once and kept
        self.assertIs(probe, state.upstream_probe)


class TestUpstreamCheckIntervalOption(unittest.TestCase):
    """The CLI option reaches the proxy, and is bounded."""

    @mock.patch('occystrap.main.proxy_module.run_proxy')
    def test_interval_reaches_run_proxy(self, mock_run):
        result = CliRunner().invoke(cli, [
            'proxy', '--downstream', 'downstream.example.com',
            '--upstream', 'upstream.example.com',
            '--upstream-check-interval', '900'])
        self.assertEqual(0, result.exit_code, result.output)
        self.assertEqual(
            900,
            mock_run.call_args.kwargs['upstream_check_interval'])

    @mock.patch('occystrap.main.proxy_module.run_proxy')
    def test_negative_interval_is_rejected(self, mock_run):
        result = CliRunner().invoke(cli, [
            'proxy', '--downstream', 'downstream.example.com',
            '--upstream-check-interval', '-1'])
        self.assertNotEqual(0, result.exit_code)
        self.assertEqual(0, mock_run.call_count)
