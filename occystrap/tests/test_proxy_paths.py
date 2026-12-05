"""Tests for occystrap.proxy_paths, the proxy's V2 path parsing.

The repository and reference a request carries are the only parts
of a proxy URL a client controls, and every handler interpolates
them into a URL the proxy then requests of its own accord: the
downstream manifest and blob URLs, and the upstream freshness
probe, which carries the upstream credentials. httpx resolves dot
segments before sending, so an unvalidated path component of '..'
does not reach the registry as a literal -- it moves the request
somewhere else on that host. These tests pin the grammar that
stops it.
"""

import unittest
from unittest import mock

from occystrap.proxy import ProxyRegistryHandler, _ProxyState
from occystrap.proxy_paths import MAX_LOGGED_PATH_LEN, V2PathMixin
from occystrap.tests.test_proxy import (
    _no_proxy_session, _start_test_proxy)


DIGEST = 'sha256:' + 'a' * 64


class _FakeHandler:
    """Just enough of a handler to run the path parsers."""

    def _parse_manifest_path(self, path):
        return V2PathMixin._parse_manifest_path(
            self, path)

    def _parse_blob_path(self, path):
        return V2PathMixin._parse_blob_path(
            self, path)

    def _parse_v2_path(self, path, separator):
        return V2PathMixin._parse_v2_path(
            self, path, separator)


class TestManifestPaths(unittest.TestCase):
    def setUp(self):
        self.handler = _FakeHandler()

    def test_simple_path(self):
        self.assertEqual(
            ('myimage', 'latest'),
            self.handler._parse_manifest_path(
                '/v2/myimage/manifests/latest'))

    def test_repository_with_slashes(self):
        self.assertEqual(
            ('kolla/nova-api', '2024.1'),
            self.handler._parse_manifest_path(
                '/v2/kolla/nova-api/manifests/2024.1'))

    def test_separators_the_grammar_allows(self):
        """Underscores, doubled underscores, dots and runs of
        hyphens are all legal in a repository component, so the
        validation must not be tighter than the registry's own
        grammar."""
        for repo in ('a_b', 'a__b', 'a.b', 'a--b', 'a-b-c',
                     'org/sub.team/image_2'):
            self.assertEqual(
                (repo, 'latest'),
                self.handler._parse_manifest_path(
                    '/v2/%s/manifests/latest' % repo))

    def test_tags_the_grammar_allows(self):
        for tag in ('latest', '2024.1', 'v1_2-3', '_leading',
                    'A' * 128):
            self.assertEqual(
                ('myimage', tag),
                self.handler._parse_manifest_path(
                    '/v2/myimage/manifests/%s' % tag))

    def test_manifest_by_digest(self):
        self.assertEqual(
            ('myimage', DIGEST),
            self.handler._parse_manifest_path(
                '/v2/myimage/manifests/%s' % DIGEST))

    def test_traversal_in_the_reference_is_rejected(self):
        """'..' as a reference would move an upstream probe off
        /v2 entirely, carrying the upstream credentials."""
        self.assertEqual(
            (None, None),
            self.handler._parse_manifest_path(
                '/v2/myimage/manifests/..'))

    def test_traversal_in_the_repository_is_rejected(self):
        for path in ('/v2/../secret/manifests/latest',
                     '/v2/a/../../secret/manifests/latest',
                     '/v2/./secret/manifests/latest'):
            self.assertEqual(
                (None, None),
                self.handler._parse_manifest_path(path),
                path)

    def test_other_rejected_shapes(self):
        for path in (
                # An empty repository or reference
                '/v2//manifests/latest',
                '/v2/myimage/manifests/',
                # An empty repository component
                '/v2/a//b/manifests/latest',
                # Uppercase is not a legal repository name
                '/v2/MyImage/manifests/latest',
                # A tag may not start with a dot or a hyphen
                '/v2/myimage/manifests/.hidden',
                '/v2/myimage/manifests/-flag',
                # Nor exceed 128 characters
                '/v2/myimage/manifests/%s' % ('a' * 129),
                # Nothing smuggled through either half
                '/v2/myimage/manifests/latest?x=1',
                '/v2/my image/manifests/latest',
                '/v2/myimage/manifests/la test',
                '/v2/myimage%2f../manifests/latest',
                # A trailing newline. '$' would admit this, which
                # is why both patterns anchor with '\\Z'
                '/v2/myimage\n/manifests/latest',
                '/v2/myimage/manifests/latest\n'):
            self.assertEqual(
                (None, None),
                self.handler._parse_manifest_path(path),
                path)

    def test_a_repository_name_is_bounded_at_255(self):
        """The component pattern bounds each component's shape but
        not their total, where the registry spec bounds the whole
        name."""
        long_name = '/'.join(['abcd'] * 51) + 'x'
        self.assertEqual(255, len(long_name))
        self.assertEqual(
            (long_name, 'latest'),
            self.handler._parse_manifest_path(
                '/v2/%s/manifests/latest' % long_name))
        self.assertEqual(
            (None, None),
            self.handler._parse_manifest_path(
                '/v2/%s/manifests/latest' % (long_name + '/ab')))

    def test_a_reference_is_bounded_at_256(self):
        """The tag branch of the pattern caps a tag at 128
        characters, but the digest branch bounds neither half, so
        the length is checked separately. 256 covers sha512.

        Unbounded, a 'sha256:' followed by tens of thousands of
        characters was accepted -- limited only by http.server's
        request line -- and became a permanent key in
        _ProxyState.pull_locks, which is never pruned, as well as a
        downstream URL component and part of an auth scope.
        """
        longest = 'sha256:' + 'a' * (256 - len('sha256:'))
        self.assertEqual(256, len(longest))
        self.assertEqual(
            ('myimage', longest),
            self.handler._parse_manifest_path(
                '/v2/myimage/manifests/%s' % longest))
        self.assertEqual(
            (None, None),
            self.handler._parse_manifest_path(
                '/v2/myimage/manifests/%sa' % longest))
        self.assertEqual(
            (None, None),
            self.handler._parse_blob_path(
                '/v2/myimage/blobs/sha256:%s' % ('a' * 65000)))

    def test_both_shapes_of_rejection_are_logged(self):
        """The handlers answer a rejection with a bare status, so
        the log line is the only thing which says why."""
        for path in ('/v2/../secret/manifests/latest',
                     '/v2/a/manifests/b/manifests/c'):
            with self.assertLogs(
                    'occystrap.proxy_paths',
                    level='WARNING') as logged:
                self.handler._parse_manifest_path(path)
            self.assertIn(
                'Rejecting V2 path', '\n'.join(logged.output),
                path)

    def test_a_rejected_path_is_bounded_before_it_is_logged(self):
        """The length bound stops a 65,000-character reference
        becoming a permanent pull_locks key, but the rejection is
        still logged, and the path is client-supplied text whose
        only other bound is http.server's request line. So an
        unauthenticated client could write 65,000 characters per
        request into the operator's log."""
        path = '/v2/myimage/manifests/sha256:%s' % ('a' * 65000)
        with self.assertLogs(
                'occystrap.proxy_paths',
                level='WARNING') as logged:
            self.handler._parse_manifest_path(path)

        line = '\n'.join(logged.output)
        self.assertIn('Rejecting V2 path', line)
        self.assertIn('(%d characters)' % len(path), line)
        self.assertLess(len(line), 2 * MAX_LOGGED_PATH_LEN)

    def test_a_plausible_path_is_logged_in_full(self):
        """Truncation must not cost the diagnostic: what an
        operator actually sees rejected is a short path. Asserting
        only that the path appears is not enough -- a path cut at
        256 characters appears too -- so the line must also carry
        no truncation marker."""
        path = '/v2/../secret/manifests/latest'
        with self.assertLogs(
                'occystrap.proxy_paths',
                level='WARNING') as logged:
            self.handler._parse_manifest_path(path)

        line = '\n'.join(logged.output)
        self.assertTrue(line.endswith(path), line)
        self.assertNotIn('characters)', line)

    def test_a_path_which_does_not_split_in_two_is_rejected(self):
        """The separator may be absent, or appear more than once.
        The router dispatches on '/manifests/' appearing anywhere
        in the path, so the second shape reaches a handler."""
        for path in ('/v2/myimage',
                     '/v2/a/manifests/b/manifests/c'):
            self.assertEqual(
                (None, None),
                self.handler._parse_manifest_path(path),
                path)

    def test_the_rejection_is_not_a_repository_name(self):
        """A rejection has to be distinguishable from a real
        request, or a caller cannot answer one without answering
        the other. Every name the grammar admits is a repository
        some client may legitimately ask for, so the rejection is
        not a name at all."""
        self.assertEqual(
            ('unknown', 'unknown'),
            self.handler._parse_manifest_path(
                '/v2/unknown/manifests/unknown'))


class TestBlobPaths(unittest.TestCase):
    def setUp(self):
        self.handler = _FakeHandler()

    def test_blob_by_digest(self):
        self.assertEqual(
            ('myimage', DIGEST),
            self.handler._parse_blob_path(
                '/v2/myimage/blobs/%s' % DIGEST))

    def test_blob_repository_with_slashes(self):
        self.assertEqual(
            ('test/img', DIGEST),
            self.handler._parse_blob_path(
                '/v2/test/img/blobs/%s' % DIGEST))

    def test_traversal_in_a_blob_path_is_rejected(self):
        for path in ('/v2/../secret/blobs/%s' % DIGEST,
                     '/v2/myimage/blobs/..'):
            self.assertEqual(
                (None, None),
                self.handler._parse_blob_path(path),
                path)


class TestRejectedPathsThroughTheHandlers(unittest.TestCase):
    """What a client actually gets for a rejected path.

    The parser's return value is only half the contract: these
    assert that each handler answers a rejection itself, and that
    nothing downstream or upstream is asked first. A rejected
    manifest PUT in particular must not reach the pipeline, or the
    image would be pushed to downstream under whatever name the
    rejection carried.

    Both shapes of rejection are driven through every handler,
    because they are two separate returns in the parser: a path
    which does not split into two halves at the separator, and one
    which splits but whose halves fail the grammar. The router
    dispatches on '/manifests/' appearing anywhere in the path, so
    a second separator reaches a handler just as an uppercase
    repository name does.
    """

    BAD_MANIFESTS = (
        # Splits, but the halves fail the grammar
        '/v2/MyImage/manifests/latest',
        '/v2/a/../../secret/manifests/latest',
        # Does not split into two halves at all
        '/v2/a/manifests/b/manifests/c',
    )
    BAD_BLOBS = (
        '/v2/../secret/blobs/%s' % DIGEST,
        '/v2/a/blobs/%s/blobs/%s' % (DIGEST, DIGEST),
    )

    def setUp(self):
        self.state = _ProxyState(
            downstream_uri='downstream.example.com',
            upstream_uri='upstream.example.com')
        self.pipeline = self._patch('_build_output_pipeline')
        self.pull = self._patch('_pull_and_process')
        self.downstream = self._patch('_get_downstream_image')

        server, port = _start_test_proxy(self.state)
        self.addCleanup(server.shutdown)
        self.base = 'http://127.0.0.1:%d' % port
        self.sess = _no_proxy_session()

    def _patch(self, name):
        p = mock.patch.object(
            ProxyRegistryHandler, name, autospec=True)
        patched = p.start()
        self.addCleanup(p.stop)
        return patched

    def _assert_nothing_was_asked(self):
        self.assertEqual(0, self.pipeline.call_count)
        self.assertEqual(0, self.pull.call_count)
        self.assertEqual(0, self.downstream.call_count)
        self.assertIsNone(self.state._upstream_probe)

    def test_a_rejected_manifest_put_is_a_400(self):
        for path in self.BAD_MANIFESTS:
            r = self.sess.put(
                self.base + path, data=b'{}')
            self.assertEqual(400, r.status_code, path)
            self._assert_nothing_was_asked()
            self.assertEqual(
                {}, self.state.served_manifests, path)

    def test_a_rejected_manifest_get_is_a_404(self):
        for path in self.BAD_MANIFESTS:
            r = self.sess.get(self.base + path)
            self.assertEqual(404, r.status_code, path)
            self._assert_nothing_was_asked()

    def test_a_rejected_manifest_head_is_a_404(self):
        for path in self.BAD_MANIFESTS:
            r = self.sess.head(self.base + path)
            self.assertEqual(404, r.status_code, path)
            self._assert_nothing_was_asked()

    def test_a_rejected_blob_get_is_a_404(self):
        for path in self.BAD_BLOBS:
            r = self.sess.get(self.base + path)
            self.assertEqual(404, r.status_code, path)
            self._assert_nothing_was_asked()

    def test_a_rejected_blob_head_is_a_404(self):
        for path in self.BAD_BLOBS:
            r = self.sess.head(self.base + path)
            self.assertEqual(404, r.status_code, path)
            self._assert_nothing_was_asked()
