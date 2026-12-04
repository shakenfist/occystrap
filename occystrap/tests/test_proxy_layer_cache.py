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

        patcher = mock.patch.object(
            PipelineBuilder, 'build_output')
        self.build_output = patcher.start()
        self.addCleanup(patcher.stop)
        self.build_output.return_value = mock.MagicMock()

        patcher = mock.patch.object(
            PipelineBuilder, 'build_filter',
            side_effect=lambda spec, output, **kw: output)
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
