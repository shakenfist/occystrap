"""Tests for the proxy's parsing of registry V2 API paths.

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

from occystrap.proxy import ProxyRegistryHandler


DIGEST = 'sha256:' + 'a' * 64


class _FakeHandler:
    """Just enough of a handler to run the path parsers."""

    def _parse_manifest_path(self, path):
        return ProxyRegistryHandler._parse_manifest_path(
            self, path)

    def _parse_blob_path(self, path):
        return ProxyRegistryHandler._parse_blob_path(
            self, path)

    def _parse_v2_path(self, path, separator):
        return ProxyRegistryHandler._parse_v2_path(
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
            ('unknown', 'unknown'),
            self.handler._parse_manifest_path(
                '/v2/myimage/manifests/..'))

    def test_traversal_in_the_repository_is_rejected(self):
        for path in ('/v2/../secret/manifests/latest',
                     '/v2/a/../../secret/manifests/latest',
                     '/v2/./secret/manifests/latest'):
            self.assertEqual(
                ('unknown', 'unknown'),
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
                '/v2/myimage%2f../manifests/latest'):
            self.assertEqual(
                ('unknown', 'unknown'),
                self.handler._parse_manifest_path(path),
                path)

    def test_a_rejected_path_is_logged(self):
        with self.assertLogs(
                'occystrap.proxy', level='WARNING') as logged:
            self.handler._parse_manifest_path(
                '/v2/../secret/manifests/latest')
        self.assertIn(
            'Rejecting V2 path', '\n'.join(logged.output))

    def test_an_unmatched_path_is_still_unknown(self):
        self.assertEqual(
            ('unknown', 'unknown'),
            self.handler._parse_manifest_path('/v2/myimage'))

    def test_unknown_is_itself_a_valid_pair(self):
        """The sentinel has to be a pair the grammar admits, or
        rejecting a path would build a URL nothing else can."""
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
                ('unknown', 'unknown'),
                self.handler._parse_blob_path(path),
                path)


class TestProbeUrlIsNotSteerable(unittest.TestCase):
    """The end the validation protects.

    The freshness probe is the newest URL built from these two
    halves and the only one which carries the upstream
    credentials, so this asserts what the parser hands it rather
    than only what the parser returns.
    """

    def test_a_rejected_path_probes_the_sentinel_repository(self):
        from occystrap.proxy_freshness import UpstreamManifestProbe

        probe = UpstreamManifestProbe('upstream.example.com')
        image = mock.MagicMock()
        image.request_url.return_value = mock.MagicMock(
            headers={'Docker-Content-Digest': DIGEST})
        with mock.patch.object(
                UpstreamManifestProbe, '_image',
                return_value=image):
            handler = _FakeHandler()
            repo, tag = handler._parse_manifest_path(
                '/v2/a/../../secret/manifests/latest')
            probe(repo, tag)

        url = image.request_url.call_args[0][1]
        self.assertEqual(
            'https://upstream.example.com/v2/unknown'
            '/manifests/unknown', url)
        self.assertNotIn('..', url)
        self.assertNotIn('secret', url)
