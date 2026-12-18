"""The hidden check of this task. It runs in the finished project, and no agent ever sees it."""

import textstats as t

assert t.words("Hello, world! Hello.") == ["hello", "world", "hello"]
assert t.most_common("b a c a b c d", 3) == [("a", 2), ("b", 2), ("c", 2)]
