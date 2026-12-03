"""Functional tests for the registry proxy's pull-through cache.

These tests require two local Docker registries: a populated upstream at
localhost:5000 holding library/busybox under each of the per-test tags
listed below, and an empty downstream cache at localhost:5001. The CI
workflow sets both up, and tools/push-pull-through-tags.sh pushes the tags.
Set OCCYSTRAP_CI_UPSTREAM and OCCYSTRAP_CI_DOWNSTREAM to run against
registries on other ports.
"""

import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import testtools
from unittest import mock

from click.testing import CliRunner

from occystrap import constants
from occystrap.main import cli


logging.basicConfig(
    level=logging.INFO, format='%(message)s')
LOG = logging.getLogger()


# One tag per test. The tests run concurrently against one shared downstream
# registry, so two tests using the same repo:tag would see each other's cached
# copies and their cache assertions would be racy. This tuple mirrors the tag
# list in tools/push-pull-through-tags.sh and the two must agree.
PULL_THROUGH_TAGS = (
    'pt-serves', 'pt-populates', 'pt-filter', 'pt-blob', 'pt-cachehit')

# The tests pull these rather than their own string literals, so that a test
# can only use a tag this tuple names -- and therefore one the script pushes.
# A literal in a test body would match the mirror check while naming a tag
# that was never pushed; a name that is not here is a NameError.
(TAG_SERVES, TAG_POPULATES, TAG_FILTER,
 TAG_BLOB, TAG_CACHEHIT) = PULL_THROUGH_TAGS

# The script which pushes those tags, and the loop in it which names
# them. TagListTestCase below is what makes the mirror an assertion
# instead of a comment: a tag this module names and the script does
# not is not a clean missing fixture, it is a pull which falls through
# to upstream, 404s, and looks like a proxy bug.
TAG_SCRIPT = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    '..', '..', '..', 'tools', 'push-pull-through-tags.sh')
SCRIPT_TAG_RE = re.compile(
    r'^for tag in (.+); do$', re.MULTILINE)

# The registries CI starts. The overrides exist so the suite can be run
# against registries on other ports, on a machine where these are taken.
UPSTREAM = os.environ.get('OCCYSTRAP_CI_UPSTREAM', 'localhost:5000')
DOWNSTREAM = os.environ.get('OCCYSTRAP_CI_DOWNSTREAM', 'localhost:5001')

# The proxy reports neither the port it bound nor its cache counters through
# any machine readable interface, so the harness reads both out of its log
# output. The formatter prefixes a timestamp, the level and an ANSI reset, so
# these are searched for rather than anchored.
LISTENING_RE = re.compile(
    r'Proxy registry listening on (\S+):(\d+)')
SUMMARY_RE = re.compile(
    r'Proxy stopped\. Pushed (\d+) images \((\d+) failed\)\.'
    r' Pulled (\d+) images \((\d+) cache hits, (\d+) misses,'
    r' (\d+) stale re-fetches\)\.')

# Seconds to wait for the listening line, for the server to answer, and for
# the process to exit after SIGTERM. The last is generous because the
# graceful shutdown path waits for in-flight images before printing the
# summary the counters come from, so a kill means something is wrong rather
# than merely slow.
STARTUP_TIMEOUT = 30
READY_TIMEOUT = 30
STOP_TIMEOUT = 60

# Every request here is to a loopback address, so an http_proxy inherited from
# the environment must not be consulted: it would send the request to a proxy
# which cannot reach the test's own registries. The unit suite bypasses proxy
# settings for the same reason.
#
# urllib takes an opener with proxy handling disabled. The other two HTTP
# clients in play -- the proxy subprocess, and the in-process pulls, both of
# which go through util.request_url() and therefore an httpx.Client built
# without trust_env=False -- read the environment instead, so they are given
# a no_proxy covering loopback. CI has no http_proxy set; a development
# machine may, and the suite is documented as runnable there.
NO_PROXY_HOSTS = '127.0.0.1,localhost'

OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}))


def _no_proxy(env):
    """Add a loopback no_proxy to a copy of an environment."""
    env = dict(env)
    env['NO_PROXY'] = env['no_proxy'] = NO_PROXY_HOSTS
    return env


class ProxyHarnessError(Exception):
    """The proxy subprocess did not do what the harness required of it."""


class Proxy(object):
    """A running occystrap proxy subprocess."""

    def __init__(self, proc, lines, reader):
        self.proc = proc
        self.lines = lines
        self.reader = reader
        self.port = None

    @property
    def url(self):
        return 'http://127.0.0.1:%d' % self.port

    def output(self):
        """The proxy's output so far, for failure messages."""
        return '\n'.join(self.lines)


def _kill_proxy(proxy):
    """Discard a proxy, ignoring whatever it had to say.

    Safe to call on a proxy which has already exited, so tests register it as
    a cleanup and then stop the proxy properly in the test body.
    """
    proxy.proc.kill()
    try:
        proxy.proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        LOG.warning('Proxy survived SIGKILL')
    proxy.reader.join(timeout=10)
    # Warned rather than raised: this runs as a test cleanup, where an
    # exception would replace whatever the test was actually failing
    # for. The reader is a daemon thread, so leaving it is harmless.
    if proxy.reader.is_alive():
        LOG.warning(
            'Proxy output reader did not finish; its captured output'
            ' may be incomplete')


def _start_proxy(downstream, upstream=None, filters=()):
    """Start a proxy on an ephemeral port and wait until it answers.

    Returns a Proxy carrying the port it bound, the process and the lines
    captured from its output.
    """
    # The proxy runs under this interpreter rather than through the occystrap
    # console script, so that it runs in exactly the environment the test
    # does with no dependence on PATH -- which sudo resets, and CI runs the
    # suite under sudo. occystrap.main has no module entry point, so this
    # calls the group directly instead of using -m.
    args = [sys.executable, '-c',
            'from occystrap.main import cli; cli()',
            '--insecure', 'proxy',
            '--listen', '127.0.0.1:0',
            '-d', downstream]
    if upstream:
        args += ['-u', upstream]
    for one_filter in filters:
        args += ['-f', one_filter]

    # Console logging is print() based, and print() block buffers when its
    # destination is a pipe rather than a terminal. Without unbuffered output
    # the listening line sits in the buffer and the wait below never ends.
    env = _no_proxy(os.environ)
    env['PYTHONUNBUFFERED'] = '1'

    proc = subprocess.Popen(
        args, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, env=env)

    # The reader runs in a thread because the pipe has to be drained for the
    # life of the proxy. A proxy whose output filled the pipe would block in
    # print() mid-request.
    lines = []

    def _read():
        for line in proc.stdout:
            lines.append(line.rstrip('\n'))

    reader = threading.Thread(target=_read)
    reader.daemon = True
    reader.start()

    proxy = Proxy(proc, lines, reader)

    deadline = time.time() + STARTUP_TIMEOUT
    while proxy.port is None and time.time() < deadline:
        for line in list(lines):
            match = LISTENING_RE.search(line)
            if match:
                proxy.port = int(match.group(2))
                break
        if proxy.port is None:
            if proc.poll() is not None:
                break
            time.sleep(0.1)

    if proxy.port is None:
        _kill_proxy(proxy)
        raise ProxyHarnessError(
            'Proxy did not report a listen port within'
            ' %d seconds. Output:\n%s'
            % (STARTUP_TIMEOUT, proxy.output()))

    # The listening line is logged before the server starts serving, so it
    # says the port is known, not that requests are answered. GET /v2/ says
    # the latter.
    deadline = time.time() + READY_TIMEOUT
    while time.time() < deadline:
        try:
            with OPENER.open(
                    '%s/v2/' % proxy.url, timeout=5) as resp:
                if resp.status == 200:
                    return proxy
        except (urllib.error.URLError, OSError):
            pass
        # As in the startup loop above: a proxy which printed its
        # listening line and then exited -- a downstream it cannot
        # authenticate against, an unhandled error in the serving
        # setup -- would otherwise spin here for the full timeout and
        # be reported as a probe that never answered, which points at
        # this loop rather than at the exit.
        if proc.poll() is not None:
            break
        time.sleep(0.1)

    returncode = proc.poll()
    _kill_proxy(proxy)
    if returncode is not None:
        raise ProxyHarnessError(
            'Proxy exited with status %d before answering GET /v2/.'
            ' Output:\n%s' % (returncode, proxy.output()))
    raise ProxyHarnessError(
        'Proxy did not answer GET /v2/ within %d seconds.'
        ' Output:\n%s' % (READY_TIMEOUT, proxy.output()))


def _stop_proxy(proxy):
    """Stop a proxy and return the counters from its shutdown summary.

    The summary is the proxy's only account of its own cache, so a missing
    one raises rather than returning absent counters as zeroes -- a harness
    which quietly lost the numbers would turn every cache assertion into a
    test that asserts nothing.
    """
    proxy.proc.send_signal(signal.SIGTERM)
    try:
        proxy.proc.wait(timeout=STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill_proxy(proxy)
        raise ProxyHarnessError(
            'Proxy did not exit within %d seconds of'
            ' SIGTERM and was killed. Output:\n%s'
            % (STOP_TIMEOUT, proxy.output()))
    proxy.reader.join(timeout=10)

    # The process has exited, so its pipe is at EOF and the reader
    # should have finished immediately. If it has not, the summary may
    # simply not have been appended yet, and the scan below would
    # report a proxy which printed no counters -- blaming the proxy
    # for a harness which stopped listening.
    if proxy.reader.is_alive():
        raise ProxyHarnessError(
            'Proxy output reader did not finish within 10 seconds of'
            ' the proxy exiting, so its output may be incomplete.'
            ' Output so far:\n%s' % proxy.output())

    for line in proxy.lines:
        match = SUMMARY_RE.search(line)
        if match:
            return {
                'pushed': int(match.group(1)),
                'push_failed': int(match.group(2)),
                'pulled': int(match.group(3)),
                'hits': int(match.group(4)),
                'misses': int(match.group(5)),
                'stale': int(match.group(6)),
            }

    raise ProxyHarnessError(
        'Proxy printed no shutdown summary. Output:\n%s'
        % proxy.output())


class TagListTestCase(testtools.TestCase):
    """Check the two copies of the per-test tag list agree."""

    def test_script_pushes_exactly_the_tags_the_tests_use(self):
        """The script's tag loop matches PULL_THROUGH_TAGS.

        Needs neither Docker nor a registry, so it runs wherever this
        module is collected and fails before any test has to make
        sense of a 404 from upstream.
        """
        with open(TAG_SCRIPT) as f:
            loops = SCRIPT_TAG_RE.findall(f.read())

        self.assertEqual(
            1, len(loops),
            'expected exactly one "for tag in ...; do" line in %s,'
            ' found %d -- this check cannot read the tag list'
            ' otherwise' % (TAG_SCRIPT, len(loops)))
        self.assertEqual(
            list(PULL_THROUGH_TAGS), loops[0].split(),
            'the tag list in %s and PULL_THROUGH_TAGS here must'
            ' agree: a test may only use a tag the script pushes'
            % TAG_SCRIPT)


class PullThroughTestCase(testtools.TestCase):
    """Test pull-through against a populated upstream
    and an empty downstream cache."""

    def setUp(self):
        super().setUp()
        # The in-process pulls build their httpx client from the
        # environment, so loopback is exempted from an http_proxy for the
        # life of each test. _start_proxy does the same for the child.
        patcher = mock.patch.dict(
            os.environ,
            {'NO_PROXY': NO_PROXY_HOSTS,
             'no_proxy': NO_PROXY_HOSTS})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _pull(self, runner, proxy, tag, path):
        """Pull busybox at a tag through the proxy into a tarball."""
        result = runner.invoke(cli, [
            '--insecure',
            'process',
            'registry://127.0.0.1:%d/library/busybox:%s'
            % (proxy.port, tag),
            'tar://%s' % path,
        ])
        self.assertEqual(
            0, result.exit_code,
            'pull through the proxy failed: %s\n'
            'proxy said:\n%s'
            % (result.output, proxy.output()))

    def test_pull_through_serves_image(self):
        """An image pulled through the proxy arrives
        intact and is counted as a fetch."""
        proxy = _start_proxy(DOWNSTREAM, upstream=UPSTREAM)
        self.addCleanup(_kill_proxy, proxy)
        runner = CliRunner()

        with tempfile.TemporaryDirectory() as tempdir:
            path = os.path.join(tempdir, 'busybox.tar')
            self._pull(runner, proxy, TAG_SERVES, path)

            result = runner.invoke(cli, [
                '--insecure',
                'check',
                'tar://%s' % path,
            ])
            self.assertEqual(
                0, result.exit_code,
                'check of the pulled image failed: %s'
                % result.output)

        stats = _stop_proxy(proxy)

        # One image was fetched from upstream and nothing was served from
        # cache. The fetch is counted as a miss whether the downstream was
        # empty or already held the tag: a fresh proxy has no freshness
        # record for a cached tag, which means stale, and a stale re-fetch
        # counts as a miss as well. So stale is left unasserted here, and
        # the cache hit path is tested separately.
        self.assertEqual(
            1, stats['pulled'],
            'expected one image pulled: %s' % stats)
        self.assertEqual(
            0, stats['hits'],
            'expected no cache hits: %s' % stats)
        self.assertEqual(
            1, stats['misses'],
            'expected one upstream fetch: %s' % stats)

    def test_pull_through_populates_downstream(self):
        """An image pulled through the proxy is
        written to the downstream cache."""
        proxy = _start_proxy(DOWNSTREAM, upstream=UPSTREAM)
        self.addCleanup(_kill_proxy, proxy)
        runner = CliRunner()

        with tempfile.TemporaryDirectory() as tempdir:
            self._pull(runner, proxy, TAG_POPULATES,
                       os.path.join(tempdir, 'busybox.tar'))

        _stop_proxy(proxy)

        # The downstream is read directly, with the proxy gone, so this can
        # only succeed if the proxy wrote the image into it.
        result = runner.invoke(cli, [
            '--insecure',
            'info',
            'registry://%s/library/busybox:%s'
            % (DOWNSTREAM, TAG_POPULATES),
        ])
        self.assertEqual(
            0, result.exit_code,
            'image is not in the downstream cache: %s'
            % result.output)

    def test_pull_through_with_filter(self):
        """An image pulled through a proxy running a
        filter arrives intact."""
        proxy = _start_proxy(
            DOWNSTREAM, upstream=UPSTREAM,
            filters=('normalize-timestamps',))
        self.addCleanup(_kill_proxy, proxy)
        runner = CliRunner()

        with tempfile.TemporaryDirectory() as tempdir:
            path = os.path.join(tempdir, 'busybox.tar')
            self._pull(runner, proxy, TAG_FILTER, path)

            result = runner.invoke(cli, [
                '--insecure',
                'check',
                'tar://%s' % path,
            ])
            self.assertEqual(
                0, result.exit_code,
                'check of the filtered image failed: %s'
                % result.output)

        # The counters are not asserted here, but the graceful stop is: a
        # proxy left to the SIGKILL cleanup could have wedged, or failed to
        # print its summary, and the test would not have noticed.
        _stop_proxy(proxy)

    def test_pull_through_blob_get(self):
        """A blob named by the proxy's manifest can be
        fetched from the proxy over plain HTTP."""
        proxy = _start_proxy(DOWNSTREAM, upstream=UPSTREAM)
        self.addCleanup(_kill_proxy, proxy)

        # Both single-manifest media types are accepted, because which one
        # the CI fixture is stored as is the Docker version's choice rather
        # than this test's. Neither is a manifest list, so a response that
        # is one fails the 'layers' assertion below with the type it sent.
        request = urllib.request.Request(
            '%s/v2/library/busybox/manifests/%s' % (proxy.url, TAG_BLOB),
            headers={'Accept': ','.join([
                constants.MEDIA_TYPE_DOCKER_MANIFEST_V2,
                constants.MEDIA_TYPE_OCI_MANIFEST])})
        with OPENER.open(request, timeout=60) as resp:
            self.assertEqual(200, resp.status)
            content_type = resp.headers.get('Content-Type')
            manifest = json.loads(resp.read())

        self.assertIn(
            'layers', manifest,
            'proxy answered %s with no layers, which a manifest list would'
            ' also do: %s' % (content_type, manifest))
        digest = manifest['layers'][0]['digest']
        with OPENER.open(
                '%s/v2/library/busybox/blobs/%s' % (proxy.url, digest),
                timeout=60) as resp:
            self.assertEqual(200, resp.status)
            body = resp.read()
        self.assertNotEqual(
            0, len(body),
            'blob %s came back empty. proxy said:\n%s'
            % (digest, proxy.output()))

        # As above: this is the only test which exercises the streaming
        # blob copy, so a proxy which could not shut down afterwards is
        # worth failing on rather than killing quietly.
        _stop_proxy(proxy)

    def test_cache_hit_on_second_pull(self):
        """A second pull of the same tag is served
        from the downstream cache."""
        proxy = _start_proxy(DOWNSTREAM, upstream=UPSTREAM)
        self.addCleanup(_kill_proxy, proxy)
        runner = CliRunner()

        with tempfile.TemporaryDirectory() as tempdir:
            self._pull(runner, proxy, TAG_CACHEHIT,
                       os.path.join(tempdir, 'first.tar'))
            self._pull(runner, proxy, TAG_CACHEHIT,
                       os.path.join(tempdir, 'second.tar'))

        stats = _stop_proxy(proxy)

        # The first pull is a miss however the downstream started, and the
        # second finds the upstream digest unchanged and is served from
        # cache. Stale re-fetches are not asserted: they count as misses
        # too, and whether the first pull was one depends on whether an
        # earlier run left the tag in the downstream.
        self.assertEqual(
            2, stats['pulled'], 'expected two images pulled: %s' % stats)
        self.assertEqual(
            1, stats['hits'], 'expected one cache hit: %s' % stats)
        self.assertEqual(
            1, stats['misses'], 'expected one upstream fetch: %s' % stats)
