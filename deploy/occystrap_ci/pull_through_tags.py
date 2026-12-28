"""The per-test tags the pull-through suite uses.

Shared by the tests of the proxy's pull-through cache and by the test
which checks that tools/push-pull-through-tags.sh pushes exactly these
tags, so it sits above both rather than in either.
"""

# One tag per test. The tests run concurrently against one shared downstream
# registry, so two tests using the same repo:tag would see each other's cached
# copies and their cache assertions would be racy. This tuple mirrors the tag
# list in the push script, and the two must agree; the test under
# tests/tools/ is what makes that an assertion rather than a comment.
PULL_THROUGH_TAGS = (
    'pt-serves', 'pt-populates', 'pt-filter', 'pt-blob', 'pt-cachehit')
