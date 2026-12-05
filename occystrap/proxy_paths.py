"""Registry V2 API path parsing for the proxy.

The repository name and the reference a request carries are the only
parts of a proxy URL a client controls, and every handler
interpolates them into a URL the proxy then requests of its own
accord: the downstream manifest and blob URLs, and the credentialed
upstream freshness probe. httpx resolves dot segments before
sending, so an unvalidated '..' component in either half does not
reach the registry as a literal -- it moves that request, with its
credentials, to an unrelated path on that host.

Validating where the two halves are first extracted is what keeps
every caller safe, rather than each URL builder having to remember
to. V2PathMixin is the proxy handler's parser, and it lives here
rather than in the handler so that one module holds the whole answer
to "is this a path this proxy will act on?".
"""

import re

from shakenfist_utilities import logs


LOG = logs.setup_console(__name__)


# \A and \Z rather than ^ and $: in Python '$' also matches
# immediately before a trailing newline, so '^name$' admits
# 'name\n'. Nothing reaches these patterns with one today, but the
# grammar is the security boundary and should not depend on an
# unrelated property of the request parser.
_REPO_COMPONENT = r'[a-z0-9]+(?:(?:[._]|__|[-]+)[a-z0-9]+)*'
REPO_NAME_RE = re.compile(
    r'\A%s(?:/%s)*\Z' % (_REPO_COMPONENT, _REPO_COMPONENT))
# A reference is a tag or a digest, because the same parser serves
# /manifests/{tag-or-digest} and /blobs/{digest}.
REFERENCE_RE = re.compile(
    r'\A(?:[a-zA-Z0-9_][a-zA-Z0-9._-]{0,127}'
    r'|[a-z0-9]+(?:[.+_-][a-z0-9]+)*:[a-zA-Z0-9=_-]+)\Z')
# The registry spec bounds a whole repository name at 255
# characters. REPO_NAME_RE bounds each component's shape but not
# their total length, so that is checked separately.
MAX_REPO_NAME_LEN = 255
# The tag branch of REFERENCE_RE is capped at 128 characters, but the
# digest branch bounds neither half, so a reference is length checked
# here too. 256 covers sha512. Unbounded, a `sha256:` followed by
# tens of thousands of characters was accepted -- limited only by
# http.server's request line -- and became a permanent key in
# _ProxyState.pull_locks, which is never pruned, as well as a
# downstream URL component and part of an auth scope.
MAX_REFERENCE_LEN = 256
# A rejected path is logged so that an operator can see what was
# refused, but the path is client-supplied and only bounded by
# http.server's request line, so the log line is bounded here
# instead. Enough to read a plausible path in full.
MAX_LOGGED_PATH_LEN = 256


def _truncate_for_log(path):
    """Bound a client-supplied path before it reaches the log."""
    if len(path) <= MAX_LOGGED_PATH_LEN:
        return path
    return '%s... (%d characters)' % (
        path[:MAX_LOGGED_PATH_LEN], len(path))


class V2PathMixin:
    """Extracts the repository and reference from a V2 API path."""

    def _parse_v2_path(self, path, separator):
        """Extract repository name and reference from
        a V2 API path.

        Strips /v2/ prefix and splits on separator
        (e.g. '/manifests/' or '/blobs/'). Returns
        (repo_name, reference), or (None, None) when
        the path does not split into two halves or
        either half fails the registry API's grammar.

        Both halves are checked because every caller
        interpolates them into a URL the proxy then
        requests of its own accord. The rejection is
        (None, None) rather than a placeholder
        repository name: every name the grammar admits
        is also a repository a client may legitimately
        ask for, so a placeholder would leave the
        callers unable to tell a rejection from a real
        request for that name -- and a manifest PUT
        would then push the image into it. Each caller
        answers a rejection itself, before any
        downstream or upstream request is made.
        """
        rest = path
        if rest.startswith('/v2/'):
            rest = rest[4:]

        parts = rest.split(separator)
        if len(parts) != 2:
            # Reachable: the router dispatches on the
            # separator appearing anywhere in the path,
            # so a second one gets here. Logged for the
            # same reason the grammar rejection is --
            # the handlers answer both with a bare
            # status, which tells an operator nothing.
            LOG.warning(
                'Rejecting V2 path which does not split into '
                'a repository and a reference: %s',
                _truncate_for_log(path))
            return (None, None)

        repo_name, reference = parts
        if len(repo_name) > MAX_REPO_NAME_LEN or \
                len(reference) > MAX_REFERENCE_LEN or \
                not REPO_NAME_RE.match(repo_name) or \
                not REFERENCE_RE.match(reference):
            LOG.warning(
                'Rejecting V2 path which is not a valid '
                'repository and reference: %s',
                _truncate_for_log(path))
            return (None, None)

        return (repo_name, reference)

    def _parse_manifest_path(self, path):
        """Extract repository name and tag from
        manifest path.

        Path format: /v2/{name}/manifests/{tag}
        where {name} can contain slashes.
        """
        return self._parse_v2_path(
            path, '/manifests/')

    def _parse_blob_path(self, path):
        """Extract repository name and digest from
        blob path.

        Path format: /v2/{name}/blobs/{digest}
        where {name} can contain slashes.
        """
        return self._parse_v2_path(
            path, '/blobs/')
