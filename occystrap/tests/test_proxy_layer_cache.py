"""Tests for layer cache wiring in the registry proxy."""

import os
import tempfile
import unittest
from unittest import mock

from occystrap import constants
from occystrap.layer_cache import LayerCache
from occystrap.pipeline import PipelineBuilder
from occystrap.proxy import _ProxyState, ProxyRegistryHandler
from occystrap.tests.test_proxy import (
    _make_test_image, _no_proxy_session, _start_test_proxy,
    _upload_blob)

FILTERS_HASH_RE = r'^[0-9a-f]{16}$'


class _Ctx:
    def __init__(self, obj):
        self.obj = obj


class _FakeHandler:
    """Just enough of a handler to run the pipeline builders."""

    def __init__(self, state):
        self.state = state
        self._run_pipeline = mock.MagicMock()

    def _build_output_pipeline(self, repo_name, tag):
        return ProxyRegistryHandler._build_output_pipeline(
            self, repo_name, tag)


class LayerCacheTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = LayerCache(
            os.path.join(self.tmp.name, 'cache.json'))

        # autospec, so that the arguments these tests unpack are
        # checked against build_output()'s real signature. Without
        # it an unspecced class attribute accepts any call and does
        # not receive self, which is both the fragility GitHub issue
        # #222 was about and an off-by-one waiting for whoever adds
        # autospec later.
        patcher = mock.patch.object(
            PipelineBuilder, 'build_output', autospec=True)
        self.build_output = patcher.start()
        self.addCleanup(patcher.stop)
        self.build_output.return_value = mock.MagicMock()

        patcher = mock.patch.object(
            PipelineBuilder, 'build_filter', autospec=True,
            side_effect=(
                lambda self, spec, output, **kw: output))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _state(self, layer_cache=None, filter_strs=None,
               ctx=None):
        return _ProxyState(
            downstream_uri='localhost:9999',
            layer_cache=layer_cache,
            filter_strs=filter_strs,
            ctx=ctx)

    def _build(self, state):
        _FakeHandler(state)._build_output_pipeline(
            'test/img', 'latest')
        return self.build_output.call_args.kwargs


class TestBuildOutputLayerCache(LayerCacheTestBase):
    """Layer cache wiring in _build_output_pipeline."""

    def test_layer_cache_passed_when_configured(self):
        """build_output receives the configured cache."""
        kwargs = self._build(self._state(self.cache))
        self.assertIs(kwargs['layer_cache'], self.cache)

    def test_layer_cache_none_when_not_configured(self):
        """build_output receives None without a cache."""
        kwargs = self._build(self._state())
        self.assertIsNone(kwargs['layer_cache'])

    def test_filters_hash_computed_with_cache_and_filters(self):
        """A real digest is computed with cache and filters.

        _compute_filters_hash is not mocked, so this sees the
        genuine value rather than a mock object.
        """
        kwargs = self._build(self._state(
            self.cache, ['normalize-timestamps']))
        self.assertIsInstance(kwargs['filters_hash'], str)
        self.assertRegex(kwargs['filters_hash'], FILTERS_HASH_RE)

    def test_filters_hash_none_without_cache_even_with_filters(
            self):
        """Without a layer cache the hash is 'none'.

        This holds even when filters are configured: the hash
        is only computed when a layer cache is present, not
        whenever filters are set.
        """
        kwargs = self._build(self._state(
            None, ['normalize-timestamps']))
        self.assertEqual(kwargs['filters_hash'], 'none')

    def test_filters_hash_computed_with_cache_no_filters(self):
        """The hash covers compression as well as filters.

        With a cache and no filters, a non-default compression
        type still yields a computed hash. (Default gzip with no
        filters is the one combination that hashes to 'none'.)
        """
        kwargs = self._build(self._state(
            self.cache, None, _Ctx({'COMPRESSION': 'zstd'})))
        self.assertNotEqual(kwargs['filters_hash'], 'none')
        self.assertRegex(kwargs['filters_hash'], FILTERS_HASH_RE)

    def test_filters_hash_none_for_the_default_pipeline(self):
        """Configuring a cache does not by itself produce a
        hash. With no filters and the default compression the
        pipeline is the default one, whose cache entries need
        nothing to tell them apart, so the cache is still
        passed but the hash is 'none'."""
        kwargs = self._build(self._state(
            self.cache, None, _Ctx({'COMPRESSION': 'gzip'})))
        self.assertIs(kwargs['layer_cache'], self.cache)
        self.assertEqual(kwargs['filters_hash'], 'none')

    def test_pull_through_passes_layer_cache(self):
        """The pull-through path wires the cache in as well."""
        handler = _FakeHandler(self._state(
            self.cache, ['normalize-timestamps']))
        handler.state.upstream_uri = 'upstream.example.com'
        with mock.patch(
                'occystrap.proxy.input_registry.Image',
                autospec=True):
            ProxyRegistryHandler._pull_and_process(
                handler, 'test/img', 'latest')

        kwargs = self.build_output.call_args.kwargs
        self.assertIs(kwargs['layer_cache'], self.cache)
        self.assertRegex(kwargs['filters_hash'], FILTERS_HASH_RE)
        handler._run_pipeline.assert_called_once()


class TestDownstreamDestination(LayerCacheTestBase):
    """Where the output pipeline is told to write.

    The repository the proxy validated is the repository it must
    write to. It used to compose the repository and the reference
    into a destination URI, which uri.py then split on its last
    colon: a reference which is a digest came back as part of the
    repository name, so the downstream write, the downstream URLs
    and the auth scope all named a repository
    _parse_v2_path() had never seen (GitHub issue #223).
    """

    def _destination(self, repo_name, tag,
                     downstream='downstream.example.com'):
        state = _ProxyState(downstream_uri=downstream)
        _FakeHandler(state)._build_output_pipeline(
            repo_name, tag)
        args = self.build_output.call_args.args
        _, dest_spec, image, reference = args
        return dest_spec, image, reference

    def test_a_tag_reaches_the_output_unchanged(self):
        dest_spec, image, reference = self._destination(
            'kolla/nova-api', '2024.1')
        self.assertEqual('kolla/nova-api', image)
        self.assertEqual('2024.1', reference)
        self.assertEqual(
            'downstream.example.com', dest_spec.host)

    def test_a_digest_reference_is_not_folded_into_the_name(self):
        """A pull by digest is what containerd and Kubernetes do
        routinely, so this is an ordinary request shape."""
        digest = 'sha256:' + 'a' * 64
        dest_spec, image, reference = self._destination(
            'foo', digest)
        self.assertEqual('foo', image)
        self.assertEqual(digest, reference)
        self.assertEqual(
            'downstream.example.com', dest_spec.host)

    def test_the_destination_uri_carries_the_host_alone(self):
        """Nothing a client supplied is in the URI, so nothing can
        be re-derived from it by a parser with other rules."""
        dest_spec, _, _ = self._destination(
            'foo', 'sha256:' + 'a' * 64)
        self.assertEqual('', dest_spec.path.strip('/'))

    def test_a_downstream_prefix_reaches_the_repository_name(self):
        """`--downstream ghcr.io/myorg` is the documented form,
        and it means the images go under `myorg`. Taking the raw
        value as a host dropped the prefix and wrote to
        `ghcr.io/kolla/nova-api`, which is a different repository
        and a different auth scope."""
        dest_spec, image, reference = self._destination(
            'kolla/nova-api', '2024.1',
            downstream='ghcr.io/myorg')
        self.assertEqual('ghcr.io', dest_spec.host)
        self.assertEqual('', dest_spec.path.strip('/'))
        self.assertEqual('myorg/kolla/nova-api', image)
        self.assertEqual('2024.1', reference)

    def test_a_bare_downstream_adds_no_prefix(self):
        dest_spec, image, _ = self._destination(
            'kolla/nova-api', '2024.1',
            downstream='registry.example.com:5000')
        self.assertEqual(
            'registry.example.com:5000', dest_spec.host)
        self.assertEqual('kolla/nova-api', image)


class TestPushSharesLayerCache(LayerCacheTestBase):
    """Pushed images share one layer cache instance."""

    def test_two_pushed_images_share_cache(self):
        state = self._state(self.cache)
        server, port = _start_test_proxy(state)
        self.addCleanup(server.shutdown)
        base = 'http://127.0.0.1:%d' % port
        sess = _no_proxy_session()

        mock_output = self.build_output.return_value
        mock_output.requires_ordered_layers = True
        mock_output.fetch_callback = mock.MagicMock(
            return_value=True)

        for repo, data in (('test/one', b'layer-a'),
                           ('test/two', b'layer-b')):
            (manifest_bytes, config_bytes, _,
             layer_blobs) = _make_test_image([data])
            _upload_blob(sess, base, repo, config_bytes)
            for compressed, _, _ in layer_blobs:
                _upload_blob(sess, base, repo, compressed)
            r = sess.put(
                '%s/v2/%s/manifests/latest' % (base, repo),
                data=manifest_bytes,
                headers={
                    'Content-Type':
                        constants.MEDIA_TYPE_DOCKER_MANIFEST_V2})
            self.assertEqual(r.status_code, 201)

        self.assertEqual(self.build_output.call_count, 2)
        caches = [c.kwargs['layer_cache']
                  for c in self.build_output.call_args_list]
        self.assertIs(caches[0], self.cache)
        self.assertIs(caches[0], caches[1])
