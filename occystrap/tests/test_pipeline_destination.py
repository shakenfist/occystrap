"""Tests for how a pipeline's destination is named.

A `registry://` destination names the repository and tag to write in
its own URI, which is what the command line gives
(`occystrap process docker://myimage:v1
registry://myregistry.com/myimage:v1`). The proxy does not: it holds a
repository name and a reference it has already validated, and composing
them into a URI for uri.py to split apart again on its last colon turned
a digest reference into part of the repository name (GitHub issue #223).

So build_output() takes the destination name from its arguments, and
build_pipeline() resolves a command line's URI into those arguments.
These tests pin both halves of that, because either one alone would be
wrong: without the first the proxy's name is re-derived, and without the
second a renamed destination on the command line is silently ignored.
"""

import unittest
from unittest import mock

from occystrap import uri
from occystrap.outputs import registry as output_registry
from occystrap.pipeline import PipelineBuilder


class TestRegistryDestinationNaming(unittest.TestCase):
    def test_build_output_takes_the_name_from_its_arguments(self):
        """The URI supplies the host, and nothing else."""
        builder = PipelineBuilder(None)
        spec = uri.parse_uri(
            'registry://registry.example.com/from/the-uri:uri-tag')

        with mock.patch.object(
                output_registry, 'RegistryWriter',
                autospec=True) as writer:
            builder.build_output(
                spec, 'from/the-args', 'args-tag')

        self.assertEqual(
            ('registry.example.com', 'from/the-args',
             'args-tag'),
            writer.call_args.args)

    def test_a_digest_reference_survives_being_passed_on(self):
        """The shape the old composition could not carry."""
        builder = PipelineBuilder(None)
        spec = uri.parse_uri('registry://localhost:5001')
        digest = 'sha256:' + 'a' * 64

        with mock.patch.object(
                output_registry, 'RegistryWriter',
                autospec=True) as writer:
            builder.build_output(spec, 'foo', digest)

        self.assertEqual(
            ('localhost:5001', 'foo', digest),
            writer.call_args.args)

    def test_a_registry_destination_names_itself_from_its_uri(self):
        """The command line's renaming still works: a registry
        destination's own path wins over the input's name."""
        builder = PipelineBuilder(None)
        source = mock.MagicMock()
        source.image = 'input-name'
        source.tag = 'input-tag'

        with mock.patch.object(
                PipelineBuilder, 'build_input',
                return_value=source), \
            mock.patch.object(
                PipelineBuilder, 'build_output',
                autospec=True) as build_output:
            builder.build_pipeline(
                'tar://in.tar',
                'registry://registry.example.com/dest/name:v1')

        _, spec, image, tag = build_output.call_args.args
        self.assertEqual('dest/name', image)
        self.assertEqual('v1', tag)
        self.assertEqual('registry.example.com', spec.host)

    def test_other_destinations_still_use_the_input_name(self):
        """Only a registry destination names itself; a tar or dir
        output is written under the name of what came in."""
        builder = PipelineBuilder(None)
        source = mock.MagicMock()
        source.image = 'input-name'
        source.tag = 'input-tag'

        with mock.patch.object(
                PipelineBuilder, 'build_input',
                return_value=source), \
            mock.patch.object(
                PipelineBuilder, 'build_output',
                autospec=True) as build_output:
            builder.build_pipeline(
                'registry://registry.example.com/a/b:v1',
                'tar://out.tar')

        _, _, image, tag = build_output.call_args.args
        self.assertEqual('input-name', image)
        self.assertEqual('input-tag', tag)


class TestRegistryHostParsing(unittest.TestCase):
    """parse_registry_host() against parse_registry_uri()."""

    def test_the_host_is_the_same_either_way(self):
        spec = uri.parse_uri(
            'registry://registry.example.com:5001/a/b:v1')
        host, _, _ = uri.parse_registry_uri(spec)
        self.assertEqual(
            host, uri.parse_registry_host(spec))
        self.assertEqual(
            'registry.example.com:5001',
            uri.parse_registry_host(spec))

    def test_a_path_is_not_part_of_the_host(self):
        """The path is the caller's to supply as arguments, so this
        helper ignores it rather than folding any of it into the
        host. A caller which holds a registry spec that may carry a
        repository prefix -- the proxy's --downstream -- splits it
        with uri.split_registry_spec() before it gets here, because
        a prefix dropped at this point is a push to the wrong
        repository and nothing says so."""
        spec = uri.parse_uri('registry://ghcr.io/myorg')
        self.assertEqual(
            'ghcr.io', uri.parse_registry_host(spec))

    def test_a_non_registry_uri_is_refused(self):
        spec = uri.parse_uri('tar://out.tar')
        self.assertRaises(
            uri.URIParseError, uri.parse_registry_host, spec)

    def test_the_last_colon_split_is_why_the_host_helper_exists(self):
        """The trap, pinned so that it is not mistaken for a bug in
        parse_registry_uri(): for a path which really is image:tag
        this is right, and for a repository plus a digest it is
        not. That is why a caller holding the two separately must
        not compose them into a URI."""
        spec = uri.parse_uri(
            'registry://localhost:5001/foo:sha256:' + 'a' * 64)
        _, image, tag = uri.parse_registry_uri(spec)
        self.assertEqual('foo:sha256', image)
        self.assertEqual('a' * 64, tag)
