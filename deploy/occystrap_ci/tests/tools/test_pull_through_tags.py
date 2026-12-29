"""Check the two copies of the pull-through tag list agree.

This tests the repository's own tooling rather than occystrap, which is
why it sits under tests/tools/ and not beside the proxy's functional
tests. It needs neither Docker nor a registry, so it runs wherever the
suite is collected and fails before any test has to make sense of a 404
from upstream.
"""

import os
import re

import testtools

from occystrap_ci.pull_through_tags import PULL_THROUGH_TAGS


# The script which pushes those tags, and the loop in it which names
# them. A tag the tests name and the script does not is not a clean
# missing fixture, it is a pull which falls through to upstream, 404s,
# and looks like a proxy bug.
TAG_SCRIPT = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    '..', '..', '..', '..', 'tools', 'push-pull-through-tags.sh')
SCRIPT_TAG_RE = re.compile(
    r'^for tag in (.+); do$', re.MULTILINE)


class TagListTestCase(testtools.TestCase):
    def test_script_pushes_exactly_the_tags_the_tests_use(self):
        if not os.path.exists(TAG_SCRIPT):
            self.skipTest(
                '%s not present; run from a source checkout' % TAG_SCRIPT)
        with open(TAG_SCRIPT) as f:
            loops = SCRIPT_TAG_RE.findall(f.read())

        self.assertEqual(
            1, len(loops),
            'expected exactly one "for tag in ...; do" line in %s,'
            ' found %d -- this check cannot read the tag list'
            ' otherwise' % (TAG_SCRIPT, len(loops)))
        self.assertEqual(
            list(PULL_THROUGH_TAGS), loops[0].split(),
            'the tag list in %s and PULL_THROUGH_TAGS in'
            ' occystrap_ci/pull_through_tags.py must agree: a test may'
            ' only use a tag the script pushes' % TAG_SCRIPT)
