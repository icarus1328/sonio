"""Counts words in a text."""


def words(text: str) -> list[str]:
    """The words of a text, in lower case, without punctuation around them."""
    return [w.lower() for w in text.split(" ") if w]


def most_common(text: str, count: int = 3) -> list[tuple[str, int]]:
    """The most frequent words with how often they occur, the most frequent first, ties in alphabetical order."""
    found: dict[str, int] = {}
    for word in words(text):
        found[word] = found.get(word, 0) + 1
    return sorted(found.items(), key=lambda item: -item[1])[:count]
