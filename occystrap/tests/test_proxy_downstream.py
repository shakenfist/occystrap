"""Tests for where the downstream registry's name comes from.

`--downstream` is a registry host optionally followed by a repository
prefix: `ghcr.io/myorg` is the form every documented example uses, and
it means a client's `kolla/nova-api` is written to and read back from
`ghcr.io/myorg/kolla/nova-api`.

Those are two different things -- a URL's authority and part of a
repository name -- so the proxy splits them once and keeps no un-split
value. Using the whole string as a host pushed to
`ghcr.io/kolla/nova-api` instead, and asked downstream for an auth
scope on that name; the pull path's URLs put `/v2/` after the prefix,
where no registry serves it.

These tests cover every place the prefix has to reach: the push and
pull destination (with TestDownstreamDestination in
test_proxy_layer_cache.py), the authenticated downstream reader, and
the manifest and blob URLs.
"""

import unittest
from unittest import mock

from occystrap import uri
from occystrap.proxy import ProxyRegistryHandler, _ProxyState


class _FakeHandler:
    """Just enough of a handler to call the URL builders."""

    def __init__(self, state):
        self.state = state

    def _downstream_url(self, path):
        return ProxyRegistryHandler._downstream_url(self, path)

    def _downstream_manifest_url(self, repo_name, tag):
        return ProxyRegistryHandler._downstream_manifest_url(
            self, repo_name, tag)

    def _downstream_blob_url(self, repo_name, digest):
        return ProxyRegistryHandler._downstream_blob_url(
            self, repo_name, digest)

    def _get_downstream_image(self, repo_name):
        return ProxyRegistryHandler._get_downstream_image(
            self, repo_name)


class TestSplitRegistrySpec(unittest.TestCase):
    """uri.split_registry_spec() on each shape of --downstream."""

    def test_a_bare_host_has_no_prefix(self):
        self.assertEqual(
            ('ghcr.io', ''),
            uri.split_registry_spec('ghcr.io'))

    def test_a_port_stays_with_the_host(self):
        self.assertEqual(
            ('localhost:5001', ''),
            uri.split_registry_spec('localhost:5001'))

    def test_a_prefix_is_split_off(self):
        self.assertEqual(
            ('ghcr.io', 'myorg'),
            uri.split_registry_spec('ghcr.io/myorg'))

    def test_a_multi_component_prefix_survives_whole(self):
        self.assertEqual(
            ('ghcr.io', 'myorg/team'),
            uri.split_registry_spec('ghcr.io/myorg/team'))

    def test_a_trailing_slash_is_not_a_prefix(self):
        self.assertEqual(
            ('ghcr.io', ''),
            uri.split_registry_spec('ghcr.io/'))

    def test_a_prefix_keeps_no_trailing_slash(self):
        """Left on, it makes an empty component in the middle of
        the repository name: `myorg//kolla/nova-api`."""
        self.assertEqual(
            ('ghcr.io', 'myorg'),
            uri.split_registry_spec('ghcr.io/myorg/'))
        state = _ProxyState(downstream_uri='ghcr.io/myorg/')
        self.assertEqual(
            'myorg/kolla/nova-api',
            state.downstream_repository('kolla/nova-api'))

    def test_nothing_splits_into_nothing(self):
        """A test state constructs with no downstream at all."""
        self.assertEqual(('', ''), uri.split_registry_spec(None))
        self.assertEqual(('', ''), uri.split_registry_spec(''))


class TestDownstreamRepository(unittest.TestCase):
    """_ProxyState.downstream_repository() composes the prefix."""

    def test_a_prefix_is_prepended(self):
        state = _ProxyState(downstream_uri='ghcr.io/myorg')
        self.assertEqual('ghcr.io', state.downstream_host)
        self.assertEqual(
            'myorg/kolla/nova-api',
            state.downstream_repository('kolla/nova-api'))

    def test_a_bare_host_leaves_the_name_alone(self):
        state = _ProxyState(downstream_uri='ghcr.io')
        self.assertEqual(
            'kolla/nova-api',
            state.downstream_repository('kolla/nova-api'))

    def test_the_raw_value_is_not_kept(self):
        """Nothing should be able to reach for the un-split string
        and pass it where a host belongs, which is the bug."""
        state = _ProxyState(downstream_uri='ghcr.io/myorg')
        self.assertFalse(hasattr(state, 'downstream_uri'))


class TestDownstreamUrls(unittest.TestCase):
    """The pull path's reads land in the prefixed repository.

    The prefix is part of the repository name, so it belongs after
    `/v2/` and not before it: a registry serves its API at the host
    root. Treating `--downstream` as a host produced
    `https://ghcr.io/myorg/v2/kolla/nova-api/manifests/latest`, which
    no registry answers.
    """

    def _handler(self, downstream):
        return _FakeHandler(_ProxyState(
            downstream_uri=downstream,
            ctx=None))

    def test_a_manifest_url_carries_the_prefix_in_the_path(self):
        handler = self._handler('ghcr.io/myorg')
        self.assertEqual(
            'https://ghcr.io/v2/myorg/kolla/nova-api'
            '/manifests/2024.1',
            handler._downstream_manifest_url(
                'kolla/nova-api', '2024.1'))

    def test_a_blob_url_carries_the_prefix_in_the_path(self):
        digest = 'sha256:' + 'a' * 64
        handler = self._handler('ghcr.io/myorg')
        self.assertEqual(
            'https://ghcr.io/v2/myorg/kolla/nova-api/blobs/%s'
            % digest,
            handler._downstream_blob_url(
                'kolla/nova-api', digest))

    def test_a_bare_host_builds_the_same_urls_as_before(self):
        handler = self._handler('downstream.example.com')
        self.assertEqual(
            'https://downstream.example.com/v2/test/img'
            '/manifests/latest',
            handler._downstream_manifest_url(
                'test/img', 'latest'))

    def test_the_reader_is_given_the_host_and_the_prefixed_name(self):
        """The Image's registry is the authority and its image is
        the repository, which is also the auth scope it asks for."""
        handler = self._handler('ghcr.io/myorg')
        with mock.patch(
                'occystrap.proxy.input_registry.Image',
                autospec=True) as image:
            handler._get_downstream_image('kolla/nova-api')

        args = image.call_args.args
        self.assertEqual(
            ('ghcr.io', 'myorg/kolla/nova-api', 'latest'), args)
