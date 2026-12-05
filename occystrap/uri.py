"""URI parsing for occystrap pipeline specification.

This module provides URI-style parsing for input sources, output destinations,
and filter specifications.

URI formats:
    Input:
        registry://[user:pass@]host/image:tag[?arch=X&os=Y&variant=Z]
        quay://org/glob:tag[?token=TOKEN]  (multi-image, quay.io only)
        docker://image:tag[?socket=/path/to/socket]
        tar:///path/to/file.tar
        file:///path/to/file.tar  (alias for tar)

    Output:
        tar:///path/to/output.tar
        dir:///path/to/directory[?unique_names=true&expand=true]
        directory:///path/...  (alias for dir)
        oci:///path/to/bundle
        mounts:///path/to/directory
        docker://image:tag[?socket=/path/to/socket]
        registry://host/image:tag[?insecure=true]

    Filter specs:
        filter-name
        filter-name:option=value
        filter-name:opt1=val1,opt2=val2
"""

from collections import namedtuple
from urllib.parse import urlparse, parse_qs, unquote


# Named tuples for parsed specifications
URISpec = namedtuple('URISpec', ['scheme', 'host', 'path', 'options'])
FilterSpec = namedtuple('FilterSpec', ['name', 'options'])


# Scheme classifications
INPUT_SCHEMES = {
    'registry', 'quay', 'docker', 'dockerpush', 'tar', 'file'
}
OUTPUT_SCHEMES = {'tar', 'dir', 'directory', 'oci', 'mounts', 'docker', 'registry'}

# Scheme aliases
SCHEME_ALIASES = {
    'file': 'tar',
    'directory': 'dir',
}


class URIParseError(Exception):
    """Raised when a URI cannot be parsed."""
    pass


def parse_uri(uri_string):
    """Parse a URI string into components.

    Args:
        uri_string: A URI like 'registry://docker.io/library/busybox:latest'

    Returns:
        URISpec(scheme, host, path, options)

    Raises:
        URIParseError: If the URI is malformed.
    """
    # Handle URIs without :// (e.g., 'tar:foo.tar' -> 'tar://foo.tar')
    if '://' not in uri_string and ':' in uri_string:
        scheme, rest = uri_string.split(':', 1)
        if not rest.startswith('//'):
            uri_string = '%s://%s' % (scheme, rest)

    parsed = urlparse(uri_string)

    if not parsed.scheme:
        raise URIParseError('Missing scheme in URI: %s' % uri_string)

    scheme = parsed.scheme.lower()
    scheme = SCHEME_ALIASES.get(scheme, scheme)

    # Parse query string into options dict
    options = {}
    if parsed.query:
        qs = parse_qs(parsed.query)
        for key, values in qs.items():
            # Convert single-value lists to scalars
            if len(values) == 1:
                value = values[0]
                # Convert string booleans
                if value.lower() in ('true', 'yes', '1'):
                    options[key] = True
                elif value.lower() in ('false', 'no', '0'):
                    options[key] = False
                else:
                    # Try to convert to int
                    try:
                        options[key] = int(value)
                    except ValueError:
                        options[key] = value
            else:
                options[key] = values

    # Build the path, handling different schemes
    host = parsed.netloc
    path = unquote(parsed.path)

    # For file-based schemes, the host might be part of the path
    if scheme in ('tar', 'dir', 'oci', 'mounts'):
        if host and not path:
            # tar://foo.tar -> host='foo.tar', path=''
            path = host
            host = ''
        elif host:
            # tar://localhost/path/to/file -> path='/path/to/file'
            # But we want to preserve absolute paths
            if host != 'localhost':
                path = host + path
            host = ''

    return URISpec(scheme=scheme, host=host, path=path, options=options)


def parse_filter(filter_string):
    """Parse a filter specification string.

    Args:
        filter_string: A filter spec like 'normalize-timestamps:timestamp=0'

    Returns:
        FilterSpec(name, options)

    Raises:
        URIParseError: If the filter spec is malformed.
    """
    if not filter_string:
        raise URIParseError('Empty filter specification')

    # Split on first colon
    if ':' in filter_string:
        name, opts_string = filter_string.split(':', 1)
        options = {}

        # Parse comma-separated key=value pairs
        for pair in opts_string.split(','):
            pair = pair.strip()
            if not pair:
                continue
            if '=' not in pair:
                raise URIParseError(
                    'Invalid filter option (missing =): %s' % pair)
            key, value = pair.split('=', 1)
            key = key.strip()
            value = value.strip()

            # Convert string booleans
            if value.lower() in ('true', 'yes', '1'):
                options[key] = True
            elif value.lower() in ('false', 'no', '0'):
                options[key] = False
            else:
                # Try to convert to int
                try:
                    options[key] = int(value)
                except ValueError:
                    options[key] = value
    else:
        name = filter_string
        options = {}

    return FilterSpec(name=name.strip(), options=options)


def split_registry_spec(spec):
    """Split a bare registry spec into host and repository prefix.

    For `--downstream`, which is not a URI: a registry host,
    optionally followed by a repository prefix every repository
    pushed or fetched sits under. `ghcr.io/myorg` with the
    repository `kolla/nova-api` means
    `ghcr.io/myorg/kolla/nova-api`, so the prefix is part of a
    repository name and the host is not. Keeping them in one string
    and using it where a host belongs drops the prefix.

    Returns:
        Tuple of (host, prefix), each '' when absent.
    """
    if not spec:
        return '', ''

    host, _, prefix = spec.partition('/')
    return host, prefix.strip('/')


def parse_registry_host(uri_spec):
    """Return the registry host from a registry:// URI.

    For a caller which already holds the repository and the reference
    as separate, validated values and must not have them re-derived
    from a URI. parse_registry_uri() below splits the path on its last
    colon, which is right for a command line's `image:tag` and wrong
    for a reference that is a digest: `foo` plus `sha256:<hex>`
    composed into one URI parses back as repository `foo:sha256`.

    Returns:
        The registry host, including any port.
    """
    if uri_spec.scheme != 'registry':
        raise URIParseError('Expected registry:// URI, got %s' % uri_spec.scheme)

    return uri_spec.host


def parse_registry_uri(uri_spec):
    """Parse registry URI into (registry, image, tag) tuple.

    Handles formats like:
        registry://docker.io/library/busybox:latest
        registry://ghcr.io/owner/repo:v1.0

    The path is split on its last colon, so this is for a URI whose
    path really is `image:tag` -- which is what a command line gives.
    A caller holding a repository and a reference separately wants
    parse_registry_host() and should pass the two on rather than
    composing a URI for this to take apart again.

    Returns:
        Tuple of (registry_host, image_path, tag)
    """
    host = parse_registry_host(uri_spec)
    path = uri_spec.path.lstrip('/')

    # Split off tag
    if ':' in path:
        # Find the last colon that's part of the tag (not in the image name)
        # e.g., 'library/busybox:latest' or 'my-image:v1.0'
        last_colon = path.rfind(':')
        image = path[:last_colon]
        tag = path[last_colon + 1:]
    else:
        image = path
        tag = 'latest'

    return (host, image, tag)


def _parse_docker_style_uri(uri_spec, expected_scheme):
    """Parse a docker-style URI into (image, tag, socket) tuple.

    Shared logic for docker:// and dockerpush:// URIs.

    Args:
        uri_spec: Parsed URISpec.
        expected_scheme: Expected URI scheme name.

    Returns:
        Tuple of (image, tag, socket_path)
    """
    if uri_spec.scheme != expected_scheme:
        raise URIParseError(
            'Expected %s:// URI, got %s'
            % (expected_scheme, uri_spec.scheme))

    # The image:tag is in the host+path
    image_tag = uri_spec.host
    if uri_spec.path:
        image_tag += uri_spec.path

    # Split off tag
    if ':' in image_tag:
        last_colon = image_tag.rfind(':')
        image = image_tag[:last_colon]
        tag = image_tag[last_colon + 1:]
    else:
        image = image_tag
        tag = 'latest'

    socket = uri_spec.options.get(
        'socket', '/var/run/docker.sock')

    return (image, tag, socket)


def parse_docker_uri(uri_spec):
    """Parse docker URI into (image, tag, socket) tuple.

    Handles formats like:
        docker://busybox:latest
        docker://busybox:latest?socket=/run/podman/podman.sock
        docker://library/busybox:v1

    Returns:
        Tuple of (image, tag, socket_path)
    """
    return _parse_docker_style_uri(uri_spec, 'docker')


def parse_dockerpush_uri(uri_spec):
    """Parse dockerpush URI into (image, tag, socket) tuple.

    Handles formats like:
        dockerpush://busybox:latest
        dockerpush://busybox:latest?socket=/run/podman/podman.sock
        dockerpush://library/busybox:v1

    Returns:
        Tuple of (image, tag, socket_path)
    """
    return _parse_docker_style_uri(
        uri_spec, 'dockerpush')


def parse_quay_uri(uri_spec):
    """Parse quay URI into (namespace, repo_glob, tag, options).

    Handles formats like:
        quay://kolla/*:latest
        quay://kolla/centos-*:2025.1-debian
        quay://myorg/*:latest?token=abc
        quay://kolla             (defaults to glob=*, tag=latest)

    Returns:
        Tuple of (namespace, repo_glob, tag, options_dict)
    """
    if uri_spec.scheme != 'quay':
        raise URIParseError(
            'Expected quay:// URI, got %s' % uri_spec.scheme)

    namespace = uri_spec.host
    if not namespace:
        raise URIParseError(
            'quay:// URI requires a namespace/organization')

    path = uri_spec.path.lstrip('/')

    if not path:
        # quay://kolla — default to all repos, latest tag
        return (namespace, '*', 'latest', uri_spec.options)

    # Split off tag at last colon
    if ':' in path:
        last_colon = path.rfind(':')
        repo_glob = path[:last_colon]
        tag = path[last_colon + 1:]
    else:
        repo_glob = path
        tag = 'latest'

    if not repo_glob:
        repo_glob = '*'
    if not tag:
        tag = 'latest'

    return (namespace, repo_glob, tag, uri_spec.options)
