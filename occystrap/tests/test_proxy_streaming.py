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
import unittest
from unittest import mock

import httpx

from occystrap import constants
from occystrap.proxy import COPY_BUFSIZE, ProxyRegistryHandler


MANIFEST_HEADERS = {
    'Content-Type':
        constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
    'Docker-Content-Digest':
        'sha256:%s' % ('a' * 64),
}


class _CapturingHandler(ProxyRegistryHandler):
    """A handler which records what it would send a client.

    The streaming helper needs only a status line, headers and a
    writable body, so the socket plumbing which
    BaseHTTPRequestHandler.__init__ sets up is skipped.
    """

    def __init__(self):
        self.wfile = io.BytesIO()
        self.status = None
        self.sent_headers = {}

    def send_response(self, code, message=None):
        self.status = code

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
        """A copy which raises mid-body still closes.

        A downstream read error or a client which hung up is
        exactly when the connection must go back to the pool,
        and it is the path a `finally` exists for.
        """
        resp = mock.create_autospec(
            httpx.Response, instance=True)
        resp.headers = dict(MANIFEST_HEADERS)
        resp.iter_bytes.side_effect = httpx.ReadError('boom')

        handler = _CapturingHandler()
        self.assertRaises(
            httpx.ReadError,
            handler._proxy_downstream_response, resp)

        resp.close.assert_called_once_with()
