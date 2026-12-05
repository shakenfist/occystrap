"""Tests for the registry input's upstream manifest digest."""

import unittest
from unittest import mock

from occystrap import constants
from occystrap.inputs import registry


INDEX_DIGEST = 'sha256:%s' % ('aa' * 32)
PLATFORM_DIGEST = 'sha256:%s' % ('bb' * 32)


def _make_image(**kwargs):
    """Build a registry Image with no real HTTP client."""
    return registry.Image(
        'registry.example.com', 'myimage', 'latest',
        client=mock.MagicMock(), max_workers=1,
        **kwargs)


def _make_response(content_type, body, digest=None):
    """Build a mock registry response for a manifest fetch."""
    headers = {'Content-Type': content_type}
    if digest is not None:
        headers['Docker-Content-Digest'] = digest

    resp = mock.MagicMock()
    resp.headers = headers
    resp.json.return_value = body
    return resp


def _make_manifest():
    """Build a minimal Docker v2 manifest."""
    return {
        'schemaVersion': 2,
        'mediaType':
            constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
        'config': {
            'mediaType':
                constants.MEDIA_TYPE_DOCKER_CONFIG,
            'size': 100,
            'digest': 'sha256:%s' % ('cf' * 32),
        },
        'layers': [],
    }


def _make_manifest_list():
    """Build a manifest list with one linux/amd64 entry."""
    return {
        'schemaVersion': 2,
        'mediaType':
            constants.MEDIA_TYPE_DOCKER_MANIFEST_LIST_V2,
        'manifests': [
            {
                'mediaType':
                    constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                'size': 200,
                'digest': PLATFORM_DIGEST,
                'platform': {
                    'os': 'linux',
                    'architecture': 'amd64',
                },
            },
        ],
    }


class TestRegistryInputManifestDigest(unittest.TestCase):
    """Tests for Image.manifest_digest."""

    def test_single_arch_records_header(self):
        img = _make_image()
        self.assertIsNone(img.manifest_digest)

        img.request_url = mock.MagicMock(
            return_value=_make_response(
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                _make_manifest(), digest=INDEX_DIGEST))

        img.get_manifest()

        self.assertEqual(INDEX_DIGEST,
                         img.manifest_digest)

    def test_manifest_list_records_index_digest(self):
        """The index digest is recorded, not the platform one."""
        img = _make_image()
        img.request_url = mock.MagicMock(side_effect=[
            _make_response(
                constants
                .MEDIA_TYPE_DOCKER_MANIFEST_LIST_V2,
                _make_manifest_list(),
                digest=INDEX_DIGEST),
            _make_response(
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                _make_manifest(),
                digest=PLATFORM_DIGEST),
        ])

        manifest = img.get_manifest()

        # The platform manifest was resolved, so the second
        # response really was consumed.
        self.assertEqual(2, img.request_url.call_count)
        self.assertEqual(_make_manifest(), manifest)

        self.assertEqual(INDEX_DIGEST,
                         img.manifest_digest)
        self.assertNotEqual(PLATFORM_DIGEST,
                            img.manifest_digest)

    def test_missing_header_yields_none(self):
        img = _make_image()
        img.request_url = mock.MagicMock(
            return_value=_make_response(
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                _make_manifest()))

        img.get_manifest()

        self.assertIsNone(img.manifest_digest)

    def test_clear_manifest_cache_resets_digest(self):
        img = _make_image()
        img.request_url = mock.MagicMock(
            return_value=_make_response(
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                _make_manifest(), digest=INDEX_DIGEST))

        img.get_manifest()
        self.assertEqual(INDEX_DIGEST,
                         img.manifest_digest)

        img.clear_manifest_cache()

        self.assertIsNone(img.manifest_digest)


class TestManifestAcceptHeader(unittest.TestCase):
    """What a request for a tag offers, and that both requests
    for a tag offer the same thing.

    The freshness check compares the digest a HEAD reports now
    against the digest a GET reported when the tag was cached.
    Those two digests are comparable only while the two requests
    make the same offer: asked for fewer manifest types, a registry
    holding a multi-architecture tag answers with a platform
    manifest instead of the index. One list in constants.py is what
    holds that invariant, and these tests pin the relationship
    rather than one side of it.
    """

    def _accept_of(self, call):
        return call.kwargs['headers']['Accept']

    def test_get_manifest_offers_the_shared_list(self):
        img = _make_image()
        img.request_url = mock.MagicMock(
            return_value=_make_response(
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                _make_manifest(), digest=INDEX_DIGEST))

        img.get_manifest()

        self.assertEqual(
            constants.MANIFEST_ACCEPT_HEADER,
            self._accept_of(img.request_url.call_args))

    def test_head_offers_the_same_list_as_get(self):
        """The relationship, asserted directly: one request's offer
        is the other's, whatever the list happens to contain."""
        head_img = _make_image()
        head_img.request_url = mock.MagicMock(
            return_value=_make_response(
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                None, digest=INDEX_DIGEST))
        head_img.head_manifest_digest('latest')

        get_img = _make_image()
        get_img.request_url = mock.MagicMock(
            return_value=_make_response(
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                _make_manifest(), digest=INDEX_DIGEST))
        get_img.get_manifest()

        self.assertEqual(
            self._accept_of(get_img.request_url.call_args),
            self._accept_of(head_img.request_url.call_args))

    def test_the_shared_list_covers_every_manifest_type(self):
        """A narrower list is the defect this guards against, so
        the contents are pinned as well as the relationship."""
        self.assertEqual(
            (constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
             constants.MEDIA_TYPE_DOCKER_MANIFEST_LIST_V2,
             constants.MEDIA_TYPE_OCI_MANIFEST,
             constants.MEDIA_TYPE_OCI_INDEX),
            constants.MANIFEST_ACCEPT_TYPES)

    def test_head_requests_the_reference_it_was_given(self):
        """A HEAD is sent to the reference asked about, not to the
        tag the Image was built with: one Image serves a whole
        repository."""
        img = _make_image()
        img.request_url = mock.MagicMock(
            return_value=_make_response(
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                None, digest=INDEX_DIGEST))

        self.assertEqual(
            INDEX_DIGEST, img.head_manifest_digest('v2.3'))

        method, url = img.request_url.call_args.args
        self.assertEqual('HEAD', method)
        self.assertEqual(
            'https://registry.example.com/v2/myimage'
            '/manifests/v2.3', url)

    def test_head_without_the_digest_header_is_none(self):
        """A registry which sends no Docker-Content-Digest leaves
        the caller unable to verify anything, which is reported as
        None rather than guessed at."""
        img = _make_image()
        img.request_url = mock.MagicMock(
            return_value=_make_response(
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2, None))

        self.assertIsNone(img.head_manifest_digest('latest'))
