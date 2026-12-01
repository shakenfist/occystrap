"""Tests for the registry input's upstream manifest digest."""

from unittest import mock

import testtools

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


class TestRegistryInputManifestDigest(testtools.TestCase):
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
