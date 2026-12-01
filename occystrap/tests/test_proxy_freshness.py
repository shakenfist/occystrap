"""Tests for upstream freshness checking in the proxy."""

import threading
import time
import unittest
from unittest import mock

from click.testing import CliRunner

from occystrap import constants
from occystrap.main import cli
from occystrap.proxy import ProxyRegistryHandler, _ProxyState
from occystrap.proxy_freshness import (
    FreshnessChecker, UpstreamManifestProbe)
from occystrap.tests.test_proxy import (
    _no_proxy_session, _start_test_proxy)
from occystrap.util import APIException


OLD = 'sha256:' + 'a' * 64
NEW = 'sha256:' + 'b' * 64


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


def _downstream_resp(digest):
    """Build a fake downstream manifest response."""
    resp = mock.MagicMock()
    resp.headers = {
        'Content-Type':
            constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
        'Docker-Content-Digest': digest,
        'Content-Length': '2',
    }
    resp.iter_content.return_value = [b'{}']
    return resp


class TestProxyFreshness(unittest.TestCase):
    """Freshness checking as seen through the proxy."""

    def setUp(self):
        self.state = _ProxyState(
            downstream_uri='downstream.example.com',
            upstream_uri='upstream.example.com')
        self.probe = mock.MagicMock(return_value=OLD)
        self.state.upstream_probe = self.probe

        # What downstream currently holds, or None
        self.held = {'digest': OLD}
        self.downstream = mock.MagicMock()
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
        self.base = 'http://127.0.0.1:%d' % port
        self.sess = _no_proxy_session()
        self.url = '%s/v2/myimage/manifests/latest' % self.base

    def _downstream_request(
            self, method, url, headers=None, stream=False):
        if self.held['digest'] is None:
            raise APIException('not found', method, url, 404, '', {})
        return _downstream_resp(self.held['digest'])

    def _counters(self):
        return {
            'hits': self.state.pull_cache_hits,
            'misses': self.state.pull_cache_misses,
            'stale': self.state.pull_cache_stale,
            'pulled': self.state.images_pulled,
        }

    def test_get_fresh_hit_serves_cache(self):
        self.state.freshness.record('myimage', 'latest', OLD)
        r = self.sess.get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(OLD, r.headers['Docker-Content-Digest'])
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
        self.assertEqual([('myimage', 'latest')], self.fetches)
        # The Image remembers the manifest it last read, so the
        # read-back has to be told to go and fetch again or it
        # would serve the copy the fetch just replaced.
        self.downstream.clear_manifest_cache.assert_called_once_with()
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
        self.assertEqual([], self.fetches)
        self.assertEqual(
            {'hits': 0, 'misses': 0, 'stale': 0, 'pulled': 0},
            self._counters())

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
        without the tag is a 502 which counts no pull."""
        self.held['digest'] = None

        def pull_nothing(repo, tag):
            self.fetches.append((repo, tag))

        self.pull_impl = pull_nothing

        r = self.sess.get(self.url)
        self.assertEqual(502, r.status_code)
        self.assertEqual([('myimage', 'latest')], self.fetches)
        self.assertEqual(0, self.state.images_failed)
        self.assertEqual(
            {'hits': 0, 'misses': 0, 'stale': 0, 'pulled': 0},
            self._counters())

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
        'occystrap.proxy_freshness.input_registry.Image')
    def test_multi_arch_index_digest_is_fresh(self, mock_image_cls):
        """Upstream is asked for every manifest type, so a
        multi-architecture tag answers with its index digest,
        which is what was recorded."""
        index_digest = 'sha256:' + 'c' * 64
        upstream = mock.MagicMock()
        mock_image_cls.return_value = upstream

        def head(method, url, headers=None, stream=False):
            accept = (headers or {}).get('Accept', '')
            resp = mock.MagicMock()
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
            img = mock.MagicMock()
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
                side_effect=make_image),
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
    """The probe's Image cache and request budget."""

    def setUp(self):
        self.built = []
        patch = mock.patch(
            'occystrap.proxy_freshness.input_registry.Image',
            side_effect=self._make_image)
        self.image_cls = patch.start()
        self.addCleanup(patch.stop)

    def _make_image(self, *args, **kwargs):
        img = mock.MagicMock()
        img.request_url.return_value = mock.MagicMock(
            headers={'Docker-Content-Digest': OLD})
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
        img.request_url.return_value = mock.MagicMock(headers={})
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
