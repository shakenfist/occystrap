# Filtering registry proxy for occystrap.
#
# Runs a persistent Docker Registry V2 server on localhost.
# When a client pushes an image, the proxy receives blobs and
# manifest via the standard V2 push-path API, applies the
# configured filter chain, and forwards the result to a
# downstream registry.
#
# When --upstream is configured, the proxy also serves pull
# requests. On a pull, occystrap checks the downstream
# registry (which acts as a persistent cache). On cache miss,
# it fetches from the upstream registry, applies filters,
# pushes to downstream, and serves the result to the client.
#
# Multiple images can be processed concurrently: each manifest
# PUT blocks its own HTTP response until processing completes,
# but a configurable semaphore allows multiple manifests to be
# processed in parallel. Blob reference counting prevents
# shared blobs from being deleted while still in use.
#
# Docker Registry HTTP API V2:
# https://distribution.github.io/distribution/spec/api/

import contextlib
import hashlib
import http.server
import io
import json
import os
import signal
import socket
import tempfile
import threading
import time
import uuid
from urllib.parse import urlparse, parse_qs

from shakenfist_utilities import logs

from occystrap import compression
from occystrap import constants
from occystrap import uri as uri_module
from occystrap.inputs.base import ImageInput
from occystrap.inputs import registry as input_registry
from occystrap.layer_cache import LayerCache
from occystrap.pipeline import PipelineBuilder
from occystrap.proxy_freshness import (
    FreshCacheReadMixin, FreshnessChecker,
    UpstreamManifestProbe)
from occystrap.proxy_paths import V2PathMixin
from occystrap.util import (
    SafeHeaderMixin, sanitize_header_value)


LOG = logs.setup_console(__name__)

COPY_BUFSIZE = 1024 * 1024  # 1MB chunks

DEFAULT_MAX_CONCURRENT = 4


class _ProxyState:
    """Shared state between the proxy HTTP handler
    threads and the main process.

    All mutations to uploads, blobs,
    active_processing, pull_locks, downstream_images,
    and statistics must be protected by the lock.

    The downstream registry is held as two values,
    downstream_host and downstream_prefix, because
    --downstream may carry a repository prefix which
    is part of a repository name rather than part of
    a host. Use downstream_repository() to name a
    repository downstream; nothing should rejoin the
    two by hand.
    """

    def __init__(self, temp_dir=None,
                 downstream_uri=None,
                 filter_strs=None,
                 layer_cache=None,
                 ctx=None,
                 max_concurrent=DEFAULT_MAX_CONCURRENT,
                 upstream_uri=None,
                 upstream_username=None,
                 upstream_password=None,
                 upstream_check_interval=0):
        self.temp_dir = temp_dir
        # Split once, and the raw value not kept: there is no
        # un-split attribute left for a call site to use where a
        # host belongs, which pushed `ghcr.io/myorg` plus
        # `kolla/nova-api` to `ghcr.io/kolla/nova-api`.
        self.downstream_host, self.downstream_prefix = (
            uri_module.split_registry_spec(downstream_uri))
        self.filter_strs = filter_strs or []
        self.layer_cache = layer_cache
        self.ctx = ctx

        # Upstream registry for pull-through (optional)
        self.upstream_uri = upstream_uri
        self.upstream_username = upstream_username
        self.upstream_password = upstream_password

        # Remembers the digest upstream reported for
        # each tag when it was cached downstream, so
        # that a later request can ask whether
        # upstream's answer has changed since, plus
        # the probe which asks upstream that.
        self.freshness = FreshnessChecker(
            upstream_check_interval)
        self._upstream_probe = None
        self._upstream_probe_lock = threading.Lock()

        # In-progress uploads: uuid -> {path, offset}
        self.uploads = {}
        # Completed blobs: digest_hex -> temp file path.
        # Blobs are retained for the lifetime of the proxy
        # (cleaned up at shutdown) rather than deleted after the
        # manifest that referenced them. A blob uploaded by one
        # push must stay available to other concurrent pushes that
        # share it -- e.g. a common base layer: the client is told
        # via HEAD that the blob already exists and skips
        # re-uploading it, so the proxy must keep it until it stops.
        self.blobs = {}
        # Manifests successfully pushed to us this session, kept
        # only when no upstream is configured (push-only mode). A
        # push client (docker/buildkit) verifies the manifest it
        # just pushed with a HEAD+GET (by tag and by digest); we
        # must answer those from here or the client reports a
        # spurious push failure. With pull-through enabled the
        # cache is neither populated nor consulted, because the
        # filter chain can change layer/manifest digests, so a
        # later pull must be served the filtered downstream copy,
        # not the raw bytes the client pushed.
        #
        # Session-lifetime by design and never pruned: the intended
        # use is a short burst of pushes (e.g. a kolla-build run)
        # where each entry is a few KB. A proxy left running across
        # very many pushes would accumulate memory; bound this
        # (LRU/TTL) if that becomes a real deployment.
        self.served_manifests = {}
        self.lock = threading.Lock()

        # Semaphore limiting concurrent manifest
        # processing (backpressure).
        self.processing_semaphore = (
            threading.Semaphore(max_concurrent))

        # Count of in-flight manifest processing
        # operations (for graceful shutdown).
        self.active_processing = 0

        # Cached Image instances for downstream reads
        # (pull-through). Keyed by repo_name.
        self.downstream_images = {}

        # Per-image locks for pull-through to prevent
        # duplicate upstream fetches. Keyed by
        # 'repo_name:tag'.
        self.pull_locks = {}

        # Push statistics
        self.images_processed = 0
        self.images_failed = 0

        # Cross-image diff_id mapping: original_hex -> filtered_hex.
        # Populated by filters when they process layers, consulted
        # when subsequent images skip layers that were already
        # filtered for a previous image.
        self.diff_id_map = {}

        # Pull-through statistics
        self.images_pulled = 0
        self.pull_cache_hits = 0
        self.pull_cache_misses = 0
        # Cached tags which upstream had changed, and
        # which were therefore fetched again. Counted
        # once per re-fetch, by both manifest handlers.
        # A GET's re-fetch is counted by
        # pull_cache_misses as well; a HEAD's is not,
        # because a HEAD is not a pull.
        self.pull_cache_stale = 0

    @property
    def upstream_probe(self):
        """The callable which asks upstream for a
        tag's current manifest digest.

        None when there is no upstream: without
        `--upstream` no pull handler reaches a probe,
        and building one anyway would cost an httpx
        client and a thread pool per proxy for nothing.

        Built on first use rather than in __init__ so
        that the scheme is read from ctx.obj at the
        point of use, which is what
        _get_downstream_image(), _downstream_url() and
        _pull_and_process() all do. Constructing it
        eagerly took the scheme from a ctx.obj a caller
        may not have populated yet.
        """
        if not self.upstream_uri:
            return None
        with self._upstream_probe_lock:
            if self._upstream_probe is None:
                ctx_obj = (
                    self.ctx.obj
                    if self.ctx and self.ctx.obj else {})
                self._upstream_probe = (
                    UpstreamManifestProbe(
                        self.upstream_uri,
                        username=self.upstream_username,
                        password=self.upstream_password,
                        secure=(not ctx_obj.get(
                            'INSECURE', False))))
            return self._upstream_probe

    @upstream_probe.setter
    def upstream_probe(self, probe):
        with self._upstream_probe_lock:
            self._upstream_probe = probe

    def downstream_repository(self, repo_name):
        """The name a client's repo_name has downstream:
        --downstream's prefix, then the client's own name.

        Every downstream read, write and auth scope goes through
        here, so a prefixed --downstream reaches all of them or
        none.
        """
        if not self.downstream_prefix:
            return repo_name
        return '%s/%s' % (self.downstream_prefix, repo_name)

    @contextlib.contextmanager
    def processing(self):
        """Account for one image being processed, and hold a
        concurrency slot for it.

        The count is taken before the wait for a slot, so a thread
        queued behind --concurrency is already in flight as far as
        shutdown is concerned. run_proxy() drains on this count:
        a thread which took its slot after the count had reached
        zero would be killed mid-push by daemon_threads, losing
        its layer cache records and leaving its statistics out of
        the shutdown summary -- which is the only place the proxy
        reports them.

        The push path and the pull path both call this, so the
        order is written once rather than being got right at each
        call site. It was not: the pull path acquired first and
        counted afterwards, which is GitHub issue #225.

        The count starts when the handler calls this, not when the
        request was accepted, so a request already dispatched but
        not yet here is invisible to a drain. Closing that window
        means counting at accept time, which would also count the
        requests this proxy answers without processing anything.
        """
        with self.lock:
            self.active_processing += 1
        try:
            self.processing_semaphore.acquire()
            try:
                yield
            finally:
                self.processing_semaphore.release()
        finally:
            with self.lock:
                self.active_processing -= 1


class _ProxyInput(ImageInput):
    """Synthetic input that yields ImageElements from
    already-received blobs.

    Used by the proxy to feed received push data into
    the standard occystrap pipeline.
    """

    def __init__(self, image, tag, manifest_data,
                 blobs, temp_dir=None):
        self._image = image
        self._tag = tag
        self._manifest_data = manifest_data
        self._blobs = blobs
        self._temp_dir = temp_dir

    @property
    def image(self):
        return self._image

    @property
    def tag(self):
        return self._tag

    def fetch(self, fetch_callback=None, skip_probe=None,
              ordered=True):
        """Yield ImageElements from received blobs.

        skip_probe is unused: this input does not pre-probe
        the output before transferring layers.
        """
        from occystrap.inputs.base import always_fetch
        if fetch_callback is None:
            fetch_callback = always_fetch

        manifest = json.loads(self._manifest_data)

        # Get config blob
        config_digest = manifest['config']['digest']
        config_hex = config_digest.split(':')[1]

        if config_hex not in self._blobs:
            raise Exception(
                'Config blob %s not received'
                % config_digest)

        with open(self._blobs[config_hex], 'rb') as f:
            config_data = f.read()

        config_filename = '%s.json' % config_hex
        yield constants.ImageElement(
            constants.CONFIG_FILE,
            config_filename,
            io.BytesIO(config_data))

        # Parse config for DiffIDs
        config_json = json.loads(config_data)
        raw_diff_ids = config_json.get(
            'rootfs', {}).get('diff_ids', [])
        diff_ids = []
        for d in raw_diff_ids:
            if d.startswith('sha256:'):
                diff_ids.append(d[7:])
            else:
                diff_ids.append(d)

        layers = manifest.get('layers', [])
        if len(diff_ids) != len(layers):
            raise Exception(
                'DiffID count (%d) does not match '
                'layer count (%d)'
                % (len(diff_ids), len(layers)))

        for layer_idx, (layer_meta, diff_id) \
                in enumerate(zip(layers, diff_ids)):
            idx = None if ordered else layer_idx

            if not fetch_callback(diff_id):
                LOG.debug(
                    '[%d/%d] Skipping layer %s...'
                    ' (fetch callback)',
                    layer_idx + 1, len(layers),
                    diff_id[:12])
                yield constants.ImageElement(
                    constants.IMAGE_LAYER,
                    diff_id, None,
                    layer_index=idx)
                continue

            # Get compressed blob
            compressed_digest = layer_meta['digest']
            compressed_hex = \
                compressed_digest.split(':')[1]

            if compressed_hex not in self._blobs:
                raise Exception(
                    'Layer blob %s not received'
                    % compressed_digest)

            blob_path = self._blobs[compressed_hex]

            # Detect compression type
            media_type = layer_meta.get('mediaType')
            comp_type = (
                compression
                .detect_compression_from_media_type(
                    media_type))
            unknown = constants.COMPRESSION_UNKNOWN
            if comp_type == unknown:
                with open(blob_path, 'rb') as f:
                    comp_type = (
                        compression
                        .detect_compression(f))
            if comp_type == unknown:
                comp_type = constants.COMPRESSION_NONE

            # Stream decompress to temp file
            d = compression.StreamingDecompressor(
                comp_type)
            tf = tempfile.NamedTemporaryFile(
                delete=False, dir=self._temp_dir)
            try:
                with open(blob_path, 'rb') as f:
                    while True:
                        chunk = f.read(COPY_BUFSIZE)
                        if not chunk:
                            break
                        tf.write(d.decompress(chunk))
                remaining = d.flush()
                if remaining:
                    tf.write(remaining)
                tf.close()
            except BaseException:
                tf.close()
                os.unlink(tf.name)
                raise

            LOG.debug(
                '[%d/%d] Layer %s... decompressed',
                layer_idx + 1, len(layers),
                diff_id[:12])

            try:
                with open(tf.name, 'rb') as fh:
                    yield constants.ImageElement(
                        constants.IMAGE_LAYER,
                        diff_id, fh,
                        layer_index=idx)
            finally:
                try:
                    os.unlink(tf.name)
                except OSError:
                    pass


class ProxyRegistryHandler(
        SafeHeaderMixin,
        FreshCacheReadMixin,
        V2PathMixin,
        http.server.BaseHTTPRequestHandler):
    """HTTP handler implementing the Docker Registry V2
    push-path endpoints for the proxy.

    Blob receipt follows the standard V2 flow:
    GET /v2/, HEAD blobs, POST/PATCH/PUT uploads.

    The manifest PUT blocks while the image is processed
    through the filter pipeline and pushed to the
    downstream registry.
    """

    timeout = 300

    @property
    def state(self):
        return self.server.proxy_state

    def log_message(self, format, *args):
        LOG.debug('Proxy: %s' % (format % args))

    def _read_body(self):
        """Read the full request body."""
        transfer_enc = self.headers.get(
            'Transfer-Encoding', '').lower()
        if 'chunked' in transfer_enc:
            return self._read_chunked_body()

        length = int(
            self.headers.get('Content-Length', 0))
        if length > 0:
            return self.rfile.read(length)
        return b''

    def _read_chunked_body(self):
        """Read a chunked transfer-encoded body."""
        body = io.BytesIO()
        while True:
            line = self.rfile.readline()
            chunk_header = line.strip().split(b';')[0]
            if not chunk_header:
                break
            chunk_size = int(chunk_header, 16)
            if chunk_size == 0:
                self.rfile.readline()
                break
            body.write(self.rfile.read(chunk_size))
            self.rfile.readline()
        return body.getvalue()

    def _parse_path(self):
        """Parse the request path and query string."""
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        return parsed.path, params

    def do_GET(self):
        """Handle GET requests.

        Routes:
        - /v2/ — version check
        - /v2/{name}/manifests/{ref} — pull manifest
        - /v2/{name}/blobs/{digest} — pull blob
        """
        path, _ = self._parse_path()
        if path == '/v2/' or path == '/v2':
            self.send_response(200)
            self.send_header(
                'Docker-Distribution-API-Version',
                'registry/2.0')
            self.send_header(
                'Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{}')
        elif '/manifests/' in path:
            self._handle_pull_manifest(path)
        elif '/blobs/sha256:' in path:
            self._handle_pull_blob(path)
        else:
            self.send_response(404)
            self.end_headers()

    def do_HEAD(self):
        """Handle HEAD requests.

        Routes:
        - /v2/{name}/blobs/{digest} — check local
          push-path blobs, then downstream if
          upstream is configured
        - /v2/{name}/manifests/{ref} — check
          downstream (pull-through only)
        """
        path, _ = self._parse_path()

        if '/manifests/' in path:
            self._handle_head_manifest(path)
            return

        if '/blobs/sha256:' in path:
            digest_hex = sanitize_header_value(
                path.split('/blobs/sha256:')[1])

            # Check local push-path blobs first
            with self.state.lock:
                blob_path = self.state.blobs.get(
                    digest_hex)
            if blob_path:
                blob_size = os.path.getsize(blob_path)
                self.send_response(200)
                self.send_header(
                    'Docker-Content-Digest',
                    'sha256:%s' % digest_hex)
                self.send_header(
                    'Content-Length',
                    str(blob_size))
                self.end_headers()
                return

            # Check downstream if pull-through
            if self.state.upstream_uri:
                self._handle_head_blob(path)
                return

        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        """Handle POST /v2/{name}/blobs/uploads/."""
        path, _ = self._parse_path()

        if '/blobs/uploads' not in path:
            self.send_response(404)
            self.end_headers()
            return

        upload_uuid = str(uuid.uuid4())

        tf = tempfile.NamedTemporaryFile(
            delete=False, dir=self.state.temp_dir)
        tf_path = tf.name
        tf.close()

        with self.state.lock:
            self.state.uploads[upload_uuid] = {
                'path': tf_path,
                'offset': 0,
            }

        parts = path.split('/blobs/uploads')
        repo_path = parts[0] if parts else '/v2/_'

        location = sanitize_header_value(
            '%s/blobs/uploads/%s'
            % (repo_path, upload_uuid))

        self.send_response(202)
        self.send_header('Location', location)
        self.send_header(
            'Docker-Upload-UUID', upload_uuid)
        self.send_header('Range', '0-0')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_PATCH(self):
        """Handle PATCH /v2/{name}/blobs/uploads/{uuid}.
        """
        path, _ = self._parse_path()

        parts = path.split('/blobs/uploads/')
        if len(parts) < 2:
            self.send_response(404)
            self.end_headers()
            return

        upload_uuid = parts[1].strip('/')

        data = self._read_body()

        with self.state.lock:
            upload = self.state.uploads.get(
                upload_uuid)
            if not upload:
                self.send_response(404)
                self.end_headers()
                return
            upload_path = upload['path']

        with open(upload_path, 'ab') as f:
            f.write(data)

        with self.state.lock:
            upload = self.state.uploads.get(
                upload_uuid)
            if upload:
                upload['offset'] += len(data)
                new_offset = upload['offset']
            else:
                new_offset = len(data)

        repo_path = path.split(
            '/blobs/uploads/')[0]
        location = sanitize_header_value(
            '%s/blobs/uploads/%s'
            % (repo_path, upload_uuid))

        self.send_response(202)
        self.send_header('Location', location)
        self.send_header(
            'Docker-Upload-UUID',
            sanitize_header_value(upload_uuid))
        self.send_header(
            'Range', '0-%d' % (new_offset - 1))
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_PUT(self):
        """Handle PUT for blob completion and manifest."""
        path, params = self._parse_path()

        if '/manifests/' in path:
            self._handle_manifest_put(path)
            return

        if '/blobs/uploads/' not in path:
            self.send_response(404)
            self.end_headers()
            return

        self._handle_blob_put(path, params)

    def _handle_blob_put(self, path, params):
        """Complete a blob upload with digest
        verification."""
        parts = path.split('/blobs/uploads/')
        if len(parts) < 2:
            self.send_response(404)
            self.end_headers()
            return

        upload_uuid = parts[1].strip('/')

        with self.state.lock:
            upload = self.state.uploads.get(
                upload_uuid)
            if not upload:
                self.send_response(404)
                self.end_headers()
                return
            upload_path = upload['path']

        data = self._read_body()
        if data:
            with open(upload_path, 'ab') as f:
                f.write(data)

        digest_list = params.get('digest', [])
        if not digest_list:
            self.send_response(400)
            self.end_headers()
            return

        expected_digest = digest_list[0]
        if expected_digest.startswith('sha256:'):
            expected_hex = sanitize_header_value(
                expected_digest[7:])
        else:
            expected_hex = sanitize_header_value(
                expected_digest)

        h = hashlib.sha256()
        with open(upload_path, 'rb') as f:
            while True:
                chunk = f.read(COPY_BUFSIZE)
                if not chunk:
                    break
                h.update(chunk)

        actual_hex = h.hexdigest()
        if actual_hex != expected_hex:
            LOG.error(
                'Blob digest mismatch: expected %s,'
                ' got %s',
                expected_hex, actual_hex)
            try:
                os.unlink(upload_path)
            except OSError:
                pass
            with self.state.lock:
                del self.state.uploads[upload_uuid]
            self.send_response(400)
            self.end_headers()
            return

        blob_size = os.path.getsize(upload_path)
        with self.state.lock:
            self.state.blobs[expected_hex] = \
                upload_path
            del self.state.uploads[upload_uuid]

        LOG.debug(
            'Received blob sha256:%s... (%d bytes)',
            expected_hex[:12], blob_size)

        self.send_response(201)
        self.send_header(
            'Docker-Content-Digest',
            'sha256:%s' % expected_hex)
        self.send_header('Content-Length', '0')
        self.send_header(
            'Location',
            '/v2/_/blobs/sha256:%s' % expected_hex)
        self.end_headers()

    def _handle_manifest_put(self, path):
        """Receive manifest, process image through
        pipeline, push to downstream registry.

        Blocks the HTTP response until processing is
        complete. Returns 201 on success, 500 on
        failure. Multiple manifests can be processed
        concurrently, limited by the processing
        semaphore.
        """
        data = self._read_body()

        # Compute manifest digest
        h = hashlib.sha256()
        h.update(data)
        manifest_digest = h.hexdigest()

        # Extract repo name and tag from path
        # Path: /v2/{name}/manifests/{tag}
        repo_name, tag = \
            self._parse_manifest_path(path)
        if repo_name is None:
            # A path the registry grammar rejects names
            # no repository, so there is nowhere to put
            # the manifest. Answering 400 here is what
            # stops the pipeline pushing it somewhere
            # else and telling the client 201.
            self.send_response(400)
            self.end_headers()
            return

        LOG.info(
            'Received manifest for %s:%s'
            ' (%d bytes, sha256:%s...)',
            repo_name, tag, len(data),
            manifest_digest[:12])

        # Check for manifest list (unsupported)
        manifest = json.loads(data)
        if 'manifests' in manifest:
            LOG.error(
                'Manifest list (multi-arch) not'
                ' supported by proxy')
            self.send_response(400)
            self.end_headers()
            return

        # Media type for the verification HEAD/GET we serve back.
        # Prefer the request header, but fall back to the
        # manifest's own mediaType (OCI clients may omit the
        # header) before assuming Docker v2.
        content_type = (
            self.headers.get('Content-Type')
            or manifest.get('mediaType')
            or constants.MEDIA_TYPE_DOCKER_MANIFEST_V2)

        # Snapshot the blobs this manifest references
        referenced_blobs = set()
        for layer in manifest.get('layers', []):
            digest = layer['digest']
            referenced_blobs.add(
                digest.split(':')[1])
        config_digest = manifest['config']['digest']
        referenced_blobs.add(
            config_digest.split(':')[1])

        # Under lock: snapshot the paths of the blobs this manifest
        # references and mark processing as active. Blobs are
        # retained for the session, so the snapshot stays valid for
        # the duration of processing without any refcounting.
        with self.state.lock:
            blobs_snapshot = {
                k: v
                for k, v in self.state.blobs.items()
                if k in referenced_blobs
            }

        # Blobs are intentionally retained for the session (see
        # _ProxyState.blobs) so concurrent pushes sharing a layer
        # can still find it; they are unlinked when the proxy shuts
        # down, so the snapshot stays valid without refcounting.
        success = False
        try:
            with self.state.processing():
                self._process_image(
                    repo_name, tag, data,
                    blobs_snapshot)
            success = True

        except Exception as e:
            with self.state.lock:
                self.state.images_failed += 1

            LOG.error(
                'Failed to process %s:%s: %s',
                repo_name, tag, e)

        # Send HTTP response after cleanup so state
        # is consistent when the client receives it.
        if success:
            with self.state.lock:
                self.state.images_processed += 1

            LOG.info(
                'Successfully processed %s:%s',
                repo_name, tag)

            # Only retain for verification in push-only mode; with
            # pull-through the filtered downstream copy is served
            # instead (see _ProxyState.served_manifests).
            if not self.state.upstream_uri:
                digest_ref = 'sha256:%s' % manifest_digest
                record = {
                    'data': data,
                    'content_type': content_type,
                    'digest': digest_ref,
                }
                with self.state.lock:
                    self.state.served_manifests[
                        (repo_name, tag)] = record
                    self.state.served_manifests[
                        (repo_name, digest_ref)] = record

            self.send_response(201)
            self.send_header(
                'Docker-Content-Digest',
                'sha256:%s' % manifest_digest)
            self.send_header('Content-Length', '0')
            self.end_headers()
        else:
            self.send_response(500)
            self.end_headers()

    def _build_output_pipeline(self, repo_name, tag):
        """Build the output pipeline (filters + writer)
        for a given repo/tag targeting downstream.

        Returns the outermost output wrapper. Reused
        by both push-path and pull-path.
        """
        # The destination URI carries the host only. Composing
        # the repository and the reference into it made uri.py
        # split them out again on the last colon, which is wrong
        # for a reference that is a digest: repository `foo` with
        # the reference `sha256:<hex>` came back as repository
        # `foo:sha256` and tag `<hex>`, so the write, the
        # downstream URLs and the auth scope all named a
        # repository _parse_v2_path() had never validated. They
        # are passed to build_output() as the arguments it takes
        # instead -- and the repository is the downstream one, so
        # that a prefixed --downstream is written under its prefix.
        dest_uri = 'registry://%s' % self.state.downstream_host
        dest_repo = self.state.downstream_repository(repo_name)

        builder = PipelineBuilder(self.state.ctx)
        dest_spec = uri_module.parse_uri(dest_uri)
        filter_specs = [
            uri_module.parse_filter(f)
            for f in self.state.filter_strs]

        layer_cache = self.state.layer_cache
        filters_hash = 'none'
        if layer_cache is not None:
            compression_type = dest_spec.options.get(
                'compression',
                builder._get_ctx('COMPRESSION'))
            filters_hash = (
                PipelineBuilder
                ._compute_filters_hash(
                    self.state.filter_strs,
                    compression_type))

        output = builder.build_output(
            dest_spec, dest_repo, tag,
            layer_cache=layer_cache,
            filters_hash=filters_hash)

        # The filters keep the client's own repository name: a
        # filter labels its output with the image it was given.
        for filter_spec in reversed(filter_specs):
            output = builder.build_filter(
                filter_spec, output,
                image=repo_name, tag=tag,
                diff_id_map=self.state.diff_id_map)

        return output

    def _run_pipeline(self, input_source, output):
        """Run a pipeline from input through output."""
        ordered = output.requires_ordered_layers
        for element in input_source.fetch(
                fetch_callback=output.fetch_callback,
                skip_probe=output.skip_probe,
                ordered=ordered):
            output.process_image_element(element)
        output.finalize()

    def _process_image(self, repo_name, tag,
                       manifest_data, blobs):
        """Process one image through the filter
        pipeline and push to downstream registry.

        Args:
            repo_name: Repository name from the push
                (e.g., 'kolla/nova-api').
            tag: Image tag (e.g., 'latest').
            manifest_data: Raw manifest JSON bytes.
            blobs: Dict of digest_hex -> temp file
                path for blobs referenced by this
                manifest.
        """
        LOG.info(
            'Processing %s:%s -> registry://%s/%s:%s',
            repo_name, tag,
            self.state.downstream_host,
            self.state.downstream_repository(repo_name),
            tag)

        proxy_input = _ProxyInput(
            repo_name, tag, manifest_data,
            blobs, temp_dir=self.state.temp_dir)

        output = self._build_output_pipeline(
            repo_name, tag)
        self._run_pipeline(proxy_input, output)

    # -- Pull-through support --

    def _get_downstream_image(self, repo_name):
        """Get or create a cached Image instance for
        authenticated reads from the downstream
        registry.

        Thread-safe. Image instances are cached per
        repo_name for auth token reuse.
        """
        with self.state.lock:
            img = self.state.downstream_images.get(
                repo_name)
            if img is not None:
                return img

        ctx = self.state.ctx
        ctx_obj = ctx.obj if ctx else {}
        insecure = ctx_obj.get('INSECURE', False)

        # Tag is unused: callers only use
        # request_url() which does not reference the
        # tag. Auth tokens are scoped per repository,
        # not per tag, so one Image per repo suffices.
        img = input_registry.Image(
            self.state.downstream_host,
            self.state.downstream_repository(repo_name),
            'latest',
            secure=(not insecure),
            username=ctx_obj.get('USERNAME'),
            password=ctx_obj.get('PASSWORD'),
            max_workers=1)

        with self.state.lock:
            # Another thread may have created it
            existing = self.state.downstream_images.get(
                repo_name)
            if existing is not None:
                return existing
            self.state.downstream_images[
                repo_name] = img
        return img

    def _get_pull_lock(self, repo_name, tag):
        """Get or create a per-image lock for
        pull-through deduplication. Thread-safe."""
        key = '%s:%s' % (repo_name, tag)
        with self.state.lock:
            if key not in self.state.pull_locks:
                self.state.pull_locks[key] = (
                    threading.Lock())
            return self.state.pull_locks[key]

    def _downstream_url(self, path):
        """Build a downstream registry URL for the
        given path (e.g. /v2/repo/manifests/tag)."""
        ctx = self.state.ctx
        ctx_obj = ctx.obj if ctx else {}
        insecure = ctx_obj.get('INSECURE', False)
        scheme = 'http' if insecure else 'https'
        return '%s://%s%s' % (
            scheme, self.state.downstream_host, path)

    def _downstream_manifest_url(self, repo_name,
                                 tag):
        """Build the downstream manifest URL."""
        return self._downstream_url(
            '/v2/%s/manifests/%s'
            % (self.state.downstream_repository(repo_name),
               tag))

    def _downstream_blob_url(self, repo_name, digest):
        """Build the downstream blob URL."""
        return self._downstream_url(
            '/v2/%s/blobs/%s'
            % (self.state.downstream_repository(repo_name),
               digest))

    def _pull_and_process(self, repo_name, tag):
        """Fetch from upstream, filter, push to
        downstream.

        Creates a RegistryInput from the upstream
        registry and runs it through the standard
        filter pipeline targeting the downstream
        registry.
        """
        ctx = self.state.ctx
        ctx_obj = ctx.obj if ctx else {}
        insecure = ctx_obj.get('INSECURE', False)

        LOG.info(
            'Pull-through: fetching %s:%s from'
            ' upstream %s',
            repo_name, tag,
            self.state.upstream_uri)

        upstream_input = input_registry.Image(
            self.state.upstream_uri,
            repo_name, tag,
            secure=(not insecure),
            username=self.state.upstream_username,
            password=self.state.upstream_password,
            temp_dir=self.state.temp_dir)

        output = self._build_output_pipeline(
            repo_name, tag)
        self._run_pipeline(upstream_input, output)

        # Remember what upstream answered with, now
        # that the result of it is cached downstream.
        # Recording before the pipeline ran would
        # claim a tag was cached when the caching may
        # yet have failed.
        self.state.freshness.record(
            repo_name, tag,
            upstream_input.manifest_digest)

    def _forward_headers(self, resp):
        """Copy registry response headers (Content-Type,
        Content-Length, Docker-Content-Digest) to the
        outgoing HTTP response."""
        for header in ('Content-Type',
                       'Content-Length',
                       'Docker-Content-Digest'):
            val = resp.headers.get(header)
            if val:
                self.send_header(
                    header,
                    sanitize_header_value(val))

    def _proxy_downstream_response(self, resp):
        """Stream a downstream registry response back
        to the client.

        The blob path hands this a streaming response,
        which holds a connection out of the per-thread
        httpx pool until it is closed, so the copy
        closes it however it ends. Closing a response
        whose body was already read -- the manifest
        path's -- is a no-op, so both call sites can
        leave it here.

        A failure once this has started -- a
        downstream read error, or a client which hung
        up -- is caught here rather than raised: the
        200 and the headers have gone out, so there is
        no response left to report it in, and a caller
        which answered with a status of its own would
        write a second status line into the middle of
        the body. The client is left with a short body
        and a closed connection, which is how a
        truncated transfer is signalled. Callers
        therefore guard the fetch, not the copy.
        """
        try:
            self.send_response(200)
            self._forward_headers(resp)
            self.end_headers()
            for chunk in resp.iter_bytes(COPY_BUFSIZE):
                self.wfile.write(chunk)
        except Exception as e:
            LOG.warning(
                'Copy of a downstream response failed'
                ' after it had started, closing the'
                ' connection: %s', e)
            self.close_connection = True
        finally:
            resp.close()

    def _serve_session_manifest(self, repo_name, tag,
                                with_body):
        """Answer a manifest request from this session's cache.

        What that cache is for, and why it is consulted only in
        push-only mode, is on _ProxyState.served_manifests.

        One responder for both methods: the GET and HEAD handlers
        each carried a copy, differing only in the body write that
        HEAD correctly omits -- the one difference between them
        that must not be got wrong. Answers 404 when the session
        holds nothing for the tag.
        """
        with self.state.lock:
            rec = self.state.served_manifests.get(
                (repo_name, tag))
        if not rec:
            self.send_response(404)
            self.end_headers()
            return

        self.send_response(200)
        self.send_header(
            'Content-Type',
            sanitize_header_value(rec['content_type']))
        self.send_header(
            'Docker-Content-Digest', rec['digest'])
        self.send_header(
            'Content-Length', str(len(rec['data'])))
        self.end_headers()
        if with_body:
            self.wfile.write(rec['data'])

    def _handle_pull_manifest(self, path):
        """Handle GET /v2/{name}/manifests/{ref} for
        pull-through.

        Checks downstream (cache). On a miss, or on a
        hit which upstream has changed since it was
        cached, fetches from upstream, filters, pushes
        to downstream, then serves from downstream.
        """
        repo_name, tag = (
            self._parse_manifest_path(path))
        if repo_name is None:
            # Answered before anything is asked of
            # downstream or upstream: a rejected path
            # must not spend a --concurrency slot or an
            # upstream round trip.
            self.send_response(404)
            self.end_headers()
            return

        # Push-only mode: answer post-push verification from the
        # session cache, otherwise 404.
        if not self.state.upstream_uri:
            self._serve_session_manifest(
                repo_name, tag, with_body=True)
            return

        try:
            resp, verdict = (
                self._fresh_downstream_response(
                    repo_name, tag, 'GET',
                    fetch_on_miss=True))
        except Exception as e:
            # The HEAD handler has always guarded this
            # call and the GET path needs it for the
            # same reason: a non-404 failure from
            # either downstream probe, or a bad
            # freshness record, would otherwise leave
            # do_GET for ThreadingHTTPServer to render
            # as a dropped connection instead of the
            # 502 below, with nothing counted in
            # images_failed.
            LOG.warning(
                'GET of %s:%s failed, answering 502:'
                ' %s', repo_name, tag, e)
            resp, verdict = None, 'failed'

        if verdict == 'stale':
            with self.state.lock:
                self.state.pull_cache_stale += 1

        if resp is None:
            # A 502 is always a failure of this request,
            # whether the fetch raised or whether it
            # reported success and downstream then could
            # not be read. Counting only the first left
            # an operator with a shutdown summary which
            # disagreed with what clients saw.
            if verdict in ('failed', 'unreadable'):
                with self.state.lock:
                    self.state.images_failed += 1
            self.send_response(502)
            self.end_headers()
            return

        with self.state.lock:
            if verdict == 'hit':
                self.state.pull_cache_hits += 1
            else:
                # A miss or a replaced stale copy:
                # either way an image was fetched.
                self.state.pull_cache_misses += 1
            self.state.images_pulled += 1
        self._proxy_downstream_response(resp)

    def _handle_pull_blob(self, path):
        """Handle GET /v2/{name}/blobs/{digest} for
        pull-through.

        Proxies the blob from the downstream registry.
        """
        if not self.state.upstream_uri:
            self.send_response(404)
            self.end_headers()
            return

        repo_name, digest = (
            self._parse_blob_path(path))
        if repo_name is None:
            self.send_response(404)
            self.end_headers()
            return

        downstream_img = (
            self._get_downstream_image(repo_name))
        blob_url = self._downstream_blob_url(
            repo_name, digest)

        # Only the fetch is guarded: a 404 can only be
        # sent while the response has not started, and
        # the copy below reports its own failures.
        try:
            resp = downstream_img.request_url(
                'GET', blob_url, stream=True)
        except Exception as e:
            LOG.warning(
                'Blob fetch of %s from downstream'
                ' failed, answering 404: %s',
                digest, e)
            self.send_response(404)
            self.end_headers()
            return

        self._proxy_downstream_response(resp)

    def _handle_head_manifest(self, path):
        """Handle HEAD /v2/{name}/manifests/{ref}.

        Returns 200 if the image exists in downstream,
        404 otherwise. A tag downstream holds which
        upstream has changed since is re-processed
        before the answer is sent: a client which
        already has an image HEADs the manifest and
        stops when the digest matches it, so answering
        that from a stale cache would hide the change
        entirely. A tag downstream does not hold at
        all is still a 404, and still triggers no
        upstream fetch.
        """
        repo_name, tag = (
            self._parse_manifest_path(path))
        if repo_name is None:
            self.send_response(404)
            self.end_headers()
            return

        # Push-only mode: answer post-push verification from the
        # session cache, otherwise 404.
        if not self.state.upstream_uri:
            self._serve_session_manifest(
                repo_name, tag, with_body=False)
            return

        try:
            resp, verdict = (
                self._fresh_downstream_response(
                    repo_name, tag, 'HEAD',
                    fetch_on_miss=False))
        except Exception as e:
            # Any failure is a 404, as it was before
            # freshness checking existed. The region
            # that guards is larger now -- it covers
            # the upstream fetch and the downstream
            # read-back -- so the failure is logged
            # rather than silently rendered as "this
            # tag does not exist".
            LOG.warning(
                'HEAD of %s:%s failed, answering 404:'
                ' %s', repo_name, tag, e)
            resp, verdict = None, 'failed'

        # Pull counters are left alone on purpose: a
        # client HEADs the manifest before it pulls, so
        # counting its requests as pulls too would
        # report every pulled image twice. A failure is
        # not a pull, though, and the HEAD path only
        # fetches when a cached tag went stale, so it
        # is counted exactly as the GET path counts it.
        if verdict == 'stale':
            with self.state.lock:
                self.state.pull_cache_stale += 1
        elif verdict in ('failed', 'unreadable'):
            with self.state.lock:
                self.state.images_failed += 1

        if resp is None:
            self.send_response(404)
            self.end_headers()
            return

        self.send_response(200)
        self._forward_headers(resp)
        self.end_headers()

    def _handle_head_blob(self, path):
        """Handle HEAD /v2/{name}/blobs/{digest} for
        pull-through.

        Checks downstream registry for the blob.
        """
        repo_name, digest = (
            self._parse_blob_path(path))
        if repo_name is None:
            self.send_response(404)
            self.end_headers()
            return

        downstream_img = (
            self._get_downstream_image(repo_name))
        blob_url = self._downstream_blob_url(
            repo_name, digest)

        # Narrowed as in _handle_pull_blob: there is no
        # body here, but send_response() and
        # send_header() share one buffer which
        # end_headers() flushes, so a 404 sent from
        # among them reaches the client as a second
        # status line.
        try:
            resp = downstream_img.request_url(
                'HEAD', blob_url)
        except Exception as e:
            LOG.warning(
                'Blob HEAD of %s against downstream'
                ' failed, answering 404: %s',
                digest, e)
            self.send_response(404)
            self.end_headers()
            return

        self.send_response(200)
        self.send_header(
            'Docker-Content-Digest',
            sanitize_header_value(digest))
        cl = resp.headers.get('Content-Length')
        if cl:
            self.send_header(
                'Content-Length',
                sanitize_header_value(cl))
        self.end_headers()


class _KeepAliveHTTPServer(
        http.server.ThreadingHTTPServer):
    """ThreadingHTTPServer with SO_KEEPALIVE enabled
    on accepted connections.

    Prevents TCP connections from being dropped during
    long manifest processing (the manifest PUT blocks
    while the image is filtered and pushed downstream).
    """

    def get_request(self):
        conn, addr = super().get_request()
        conn.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_KEEPALIVE, 1)
        return conn, addr


def run_proxy(listen_host, listen_port,
              downstream_uri, filter_strs=None,
              layer_cache_path=None, ctx=None,
              max_concurrent=DEFAULT_MAX_CONCURRENT,
              upstream_uri=None,
              upstream_username=None,
              upstream_password=None,
              upstream_check_interval=0):
    """Start the proxy registry server.

    Runs until interrupted by SIGINT or SIGTERM.

    Args:
        listen_host: Host to bind to (e.g.,
            '127.0.0.1').
        listen_port: Port to listen on.
        downstream_uri: Downstream registry host
            (e.g., 'ghcr.io').
        filter_strs: List of filter specification
            strings.
        layer_cache_path: Path to layer cache JSON
            file (optional).
        ctx: Click context object.
        max_concurrent: Maximum number of images to
            process concurrently (default 4).
        upstream_uri: Upstream registry host for
            pull-through (e.g., 'docker.io').
            When set, enables pull-through proxying.
        upstream_username: Credentials for upstream
            registry (optional).
        upstream_password: Credentials for upstream
            registry (optional).
        upstream_check_interval: Minimum seconds
            between upstream freshness checks for a
            given tag. Zero checks on every request.
    """
    layer_cache = None
    if layer_cache_path:
        layer_cache = LayerCache(layer_cache_path)

    state = _ProxyState(
        temp_dir=(ctx.obj.get('TEMP_DIR')
                  if ctx and ctx.obj else None),
        downstream_uri=downstream_uri,
        filter_strs=filter_strs or [],
        layer_cache=layer_cache,
        ctx=ctx,
        max_concurrent=max_concurrent,
        upstream_uri=upstream_uri,
        upstream_username=upstream_username,
        upstream_password=upstream_password,
        upstream_check_interval=upstream_check_interval)

    server = _KeepAliveHTTPServer(
        (listen_host, listen_port),
        ProxyRegistryHandler)
    server.proxy_state = state

    addr = server.server_address
    # Wording is a test contract: LISTENING_RE in
    # deploy/occystrap_ci/tests/test_pull_through.py
    # reads the bound port out of this message, which
    # is the only place the proxy reports it. Reword
    # it and that regex changes too.
    LOG.info(
        'Proxy registry listening on %s:%d',
        addr[0], addr[1])
    LOG.debug(
        'Downstream: %s', downstream_uri)
    if upstream_uri:
        LOG.debug(
            'Upstream: %s (pull-through enabled)',
            upstream_uri)
    if filter_strs:
        LOG.debug(
            'Filters: %s',
            ', '.join(filter_strs))
    if layer_cache:
        LOG.debug(
            'Layer cache: %s (%d entries)',
            layer_cache_path, len(layer_cache))

    # Handle graceful shutdown
    shutdown_event = threading.Event()

    def _signal_handler(signum, frame):
        LOG.info(
            'Received signal %d, shutting down...',
            signum)
        shutdown_event.set()

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    server_thread = threading.Thread(
        target=server.serve_forever,
        daemon=True)
    server_thread.start()

    ready_msg = 'Ready to receive pushes.'
    if upstream_uri:
        ready_msg = 'Ready for pushes and pulls.'
    LOG.info('%s Press Ctrl+C to stop.', ready_msg)

    # Block until shutdown signal
    shutdown_event.wait()

    LOG.debug('Shutting down server...')
    server.shutdown()

    # Wait for in-flight image processing to finish
    # (up to 5 minutes).
    deadline = time.time() + 300
    with state.lock:
        active = state.active_processing
    if active > 0:
        LOG.info(
            'Waiting for %d in-flight image(s) to'
            ' finish...', active)
    while active > 0 and time.time() < deadline:
        time.sleep(1)
        with state.lock:
            active = state.active_processing
    if active > 0:
        LOG.warning(
            '%d image(s) still processing after'
            ' shutdown timeout', active)

    # Save layer cache on exit
    if layer_cache:
        layer_cache.save()

    # A test contract too: SUMMARY_RE in the same file
    # reads the cache counters out of this message,
    # which is the only place the proxy reports them
    # (a /stats endpoint is deferred work in
    # docs/plans/PLAN-registry-proxy-future.md).
    LOG.info(
        'Proxy stopped. Pushed %d images'
        ' (%d failed). Pulled %d images'
        ' (%d cache hits, %d misses, %d stale'
        ' re-fetches).',
        state.images_processed,
        state.images_failed,
        state.images_pulled,
        state.pull_cache_hits,
        state.pull_cache_misses,
        state.pull_cache_stale)

    # Clean up any remaining blobs
    with state.lock:
        for blob_path in state.blobs.values():
            try:
                os.unlink(blob_path)
            except OSError:
                pass
        for upload in state.uploads.values():
            try:
                os.unlink(upload['path'])
            except OSError:
                pass
