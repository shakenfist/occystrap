"""Tests for streaming downstream registry responses to a client.

The responses the proxy copies downstream come from httpx, which
offers iter_bytes() and no iter_content(). These tests therefore use
real or autospecced httpx.Response objects rather than a bare
MagicMock: a MagicMock answers any attribute it is asked for, so it
would serve a response API that does not exist just as happily as the
one that does, and the truncated body a client actually receives would
go unnoticed.
"""

import io
import re
import unittest
from unittest import mock

import httpx

from occystrap import constants
from occystrap.proxy import (
    COPY_BUFSIZE, ProxyRegistryHandler, _ProxyState)


MANIFEST_HEADERS = {
    'Content-Type':
        constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
    'Docker-Content-Digest':
        'sha256:%s' % ('a' * 64),
}

BLOB_DIGEST = 'sha256:%s' % ('b' * 64)
BLOB_PATH = '/v2/library/busybox/blobs/%s' % BLOB_DIGEST

STATUS_LINE_RE = re.compile(br'HTTP/1\.[01] \d{3} [^\r\n]*')


class _CapturingHandler(ProxyRegistryHandler):
    """A handler which records what it would send a client.

    The streaming helper needs only a status line, headers and a
    writable body, so the socket plumbing which
    BaseHTTPRequestHandler.__init__ sets up is skipped.
    """

    def __init__(self):
        self.wfile = io.BytesIO()
        self.statuses = []
        self.sent_headers = {}
        self.close_connection = False

    @property
    def status(self):
        """The last status sent, or None."""
        return self.statuses[-1] if self.statuses else None

    def send_response(self, code, message=None):
        self.statuses.append(code)

    def send_header(self, keyword, value):
        self.sent_headers[keyword] = value

    def end_headers(self):
        pass


class ProxyDownstreamResponseTestCase(unittest.TestCase):
    def test_httpx_response_has_no_iter_content(self):
        """The API the proxy must not reach for is really absent."""
        resp = httpx.Response(200, content=b'body')
        self.assertFalse(hasattr(resp, 'iter_content'))

    def test_read_response_is_copied_whole(self):
        """A response whose body is already read copies in full."""
        body = b'{"schemaVersion": 2}'
        resp = httpx.Response(
            200, headers=MANIFEST_HEADERS, content=body)

        handler = _CapturingHandler()
        handler._proxy_downstream_response(resp)

        self.assertEqual(200, handler.status)
        self.assertEqual(body, handler.wfile.getvalue())
        self.assertEqual(
            constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
            handler.sent_headers['Content-Type'])
        self.assertEqual(
            MANIFEST_HEADERS['Docker-Content-Digest'],
            handler.sent_headers['Docker-Content-Digest'])
        self.assertEqual(
            str(len(body)),
            handler.sent_headers['Content-Length'])

    def test_streamed_response_is_copied_whole(self):
        """A streamed blob response copies every chunk."""
        chunks = [b'layer-', b'data-', b'chunks']
        resp = httpx.Response(
            200,
            headers={'Content-Type': 'application/octet-stream'},
            content=iter(chunks))

        handler = _CapturingHandler()
        handler._proxy_downstream_response(resp)

        self.assertEqual(200, handler.status)
        self.assertEqual(
            b''.join(chunks), handler.wfile.getvalue())

    def test_body_is_iterated_with_the_httpx_api(self):
        """The copy asks an httpx response for iter_bytes().

        An autospec of httpx.Response raises AttributeError for any
        method httpx does not define, so a response API borrowed from
        another HTTP library fails here instead of in production.
        """
        body = b'autospecced body'
        resp = mock.create_autospec(
            httpx.Response, instance=True)
        resp.headers = dict(MANIFEST_HEADERS)
        resp.iter_bytes.return_value = [body]

        handler = _CapturingHandler()
        handler._proxy_downstream_response(resp)

        self.assertEqual(body, handler.wfile.getvalue())
        resp.iter_bytes.assert_called_once_with(COPY_BUFSIZE)
        self.assertRaises(
            AttributeError, getattr, resp, 'iter_content')

    def test_streamed_response_is_closed(self):
        """The copy returns the pooled connection.

        A streaming response holds a connection out of the
        per-thread httpx pool until it is closed, so a proxy
        which copied a blob and never closed would exhaust the
        pool rather than fail cleanly.
        """
        resp = mock.create_autospec(
            httpx.Response, instance=True)
        resp.headers = dict(MANIFEST_HEADERS)
        resp.iter_bytes.return_value = [b'blob']

        handler = _CapturingHandler()
        handler._proxy_downstream_response(resp)

        resp.close.assert_called_once_with()

    def test_response_is_closed_when_the_copy_fails(self):
        """A copy whose first read raises still closes.

        A downstream read error or a client which hung up is
        exactly when the connection must go back to the pool,
        and it is the path a `finally` exists for. The companion
        test below covers a failure after a chunk has been
        written, which is where the response can no longer be
        taken back.
        """
        resp = mock.create_autospec(
            httpx.Response, instance=True)
        resp.headers = dict(MANIFEST_HEADERS)
        resp.iter_bytes.side_effect = httpx.ReadError('boom')

        handler = _CapturingHandler()
        handler._proxy_downstream_response(resp)

        resp.close.assert_called_once_with()

    def test_failed_copy_is_absorbed_and_closes(self):
        """A failure mid-body ends the response, not the handler.

        The status line and the headers are already on the wire by
        then, so there is nothing left to report a failure in. The
        copy therefore keeps the exception, writes what it had, and
        marks the connection for closing so the short body is not
        read as the start of the next response.
        """
        resp = mock.create_autospec(
            httpx.Response, instance=True)
        resp.headers = dict(MANIFEST_HEADERS)

        def _fails_after_a_chunk(*args):
            yield b'first-chunk'
            raise httpx.ReadError('boom')

        resp.iter_bytes.side_effect = _fails_after_a_chunk

        handler = _CapturingHandler()
        handler._proxy_downstream_response(resp)

        self.assertEqual([200], handler.statuses)
        self.assertEqual(b'first-chunk', handler.wfile.getvalue())
        self.assertTrue(handler.close_connection)


class _WireHandler(ProxyRegistryHandler):
    """A handler which writes a real response to a BytesIO.

    Unlike _CapturingHandler this keeps
    BaseHTTPRequestHandler's own status line and header
    machinery, so what the test reads is the bytes a client
    would. That is the only way to see a second status line
    arriving in the middle of a body, because send_response()
    and send_header() append to a buffer which end_headers()
    flushes: both responses would reach the client, and
    recording the status code alone would not show it.
    """

    def __init__(self, state, request_url):
        self.wfile = io.BytesIO()
        self.request_version = 'HTTP/1.1'
        self.requestline = 'GET %s HTTP/1.1' % BLOB_PATH
        self.close_connection = False
        self.server = mock.Mock()
        self.server.proxy_state = state
        self._request_url = request_url

    def _get_downstream_image(self, repo_name):
        img = mock.Mock()
        img.request_url = self._request_url
        return img

    def status_lines(self):
        """Every status line in what was written.

        Searched for anywhere in the bytes rather than at the
        start of a CRLF-delimited line, because the defect this
        is here to catch writes a status line straight onto the
        end of a body with no CRLF before it -- which is what
        makes a client read it as content.
        """
        return STATUS_LINE_RE.findall(self.wfile.getvalue())


class ProxyBlobResponseTestCase(unittest.TestCase):
    """Tests for what reaches a client on the blob paths."""

    def setUp(self):
        self.state = _ProxyState(
            downstream_uri='downstream.example.com',
            upstream_uri='upstream.example.com')

    def test_blob_get_sends_one_status_when_copy_fails(self):
        """A mid-copy failure does not add a 404 to the body.

        `_handle_pull_blob` answers a failed fetch with a 404, and
        the streaming copy used to sit inside the same `try`: a
        downstream read error part way through a blob appended a
        second status line to bytes the client was reading as blob
        content.
        """
        resp = mock.create_autospec(
            httpx.Response, instance=True)
        resp.headers = {
            'Content-Type': 'application/octet-stream',
            'Content-Length': '427',
        }

        def _fails_after_a_chunk(*args):
            yield b'layer-bytes'
            raise httpx.ReadError('boom')

        resp.iter_bytes.side_effect = _fails_after_a_chunk

        handler = _WireHandler(
            self.state, mock.Mock(return_value=resp))
        handler._handle_pull_blob(BLOB_PATH)

        self.assertEqual(
            [b'HTTP/1.0 200 OK'], handler.status_lines())
        self.assertTrue(
            handler.wfile.getvalue().endswith(b'layer-bytes'))
        self.assertTrue(handler.close_connection)
        resp.close.assert_called_once_with()

    def test_blob_get_answers_404_when_the_fetch_fails(self):
        """A fetch which never produced a response is a 404.

        Narrowing the `try` must not lose the answer the broader
        one gave: a downstream which refuses the blob is still a
        404, and the only one.
        """
        handler = _WireHandler(
            self.state,
            mock.Mock(side_effect=httpx.ConnectError('nope')))
        handler._handle_pull_blob(BLOB_PATH)

        self.assertEqual(
            [b'HTTP/1.0 404 Not Found'],
            handler.status_lines())

    def test_blob_head_answers_404_when_the_fetch_fails(self):
        """The HEAD path keeps its 404 under the same narrowing."""
        handler = _WireHandler(
            self.state,
            mock.Mock(side_effect=httpx.ConnectError('nope')))
        handler._handle_head_blob(BLOB_PATH)

        self.assertEqual(
            [b'HTTP/1.0 404 Not Found'],
            handler.status_lines())

    def test_blob_head_sends_one_status_on_a_bad_header(self):
        """A failure while emitting headers sends one status.

        The HEAD path has no body, but its status line and headers
        share one buffer which end_headers() flushes, so a failure
        between them answered with a 404 would put two status lines
        in front of the client.
        """
        resp = mock.Mock()
        resp.headers = mock.Mock()
        resp.headers.get.side_effect = RuntimeError('boom')

        handler = _WireHandler(
            self.state, mock.Mock(return_value=resp))
        self.assertRaises(
            RuntimeError, handler._handle_head_blob, BLOB_PATH)

        self.assertEqual([], handler.status_lines())
