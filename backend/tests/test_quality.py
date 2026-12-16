import pytest

from aep.orchestration.quality import careless_edits, unused_offers

BEFORE = '"""Stock."""\n\n\nclass Box:\n    def add(self, n):\n        """Add n."""\n        return n\n'


def test_a_lost_docstring_is_named():
    after = "class Box:\n    def add(self, n):\n        return n\n"
    assert careless_edits("app/x.py", BEFORE, after) == ["the docstring of the module, Box.add was removed; restore it"]


def test_removed_public_code_is_named():
    message = "{} was removed; restore it unless your task asks for its removal"
    assert careless_edits("app/x.py", BEFORE, '"""Stock."""\n') == [message.format("Box")]
    assert careless_edits("app/x.py", BEFORE, '"""Stock."""\n\n\nclass Box:\n    pass\n') == [message.format("Box.add")]
    assert careless_edits("app/x.py", "def _helper():\n    pass\n", "") == []


def test_debug_output_in_a_library_is_named():
    after = BEFORE.replace("        return n", "        print(n)\n        return n")
    assert careless_edits("app/x.py", BEFORE, after) == [
        "line 7 prints to the console; remove that unless the specification asks for it"
    ]
    assert careless_edits("app/x.py", None, after) != []
    assert careless_edits("app/x.py", after, after) == []  # it already printed before the edit


def test_command_line_programs_may_print():
    assert careless_edits("app/x.py", None, "def main():\n    print(1)\n") == []
    assert careless_edits("app/x.py", None, "print(1)\nif __name__ == '__main__':\n    pass\n") == []
    assert careless_edits("app/x.py", None, "not python") == []
    for program in ["from argparse import ArgumentParser\nprint(1)\n", "async def main():\n    print(1)\n"]:
        assert careless_edits("app/x.py", None, program) == []
    assert careless_edits("app/__main__.py", None, "print(run())\n") == []


CLI = "import argparse\n\n\ndef main():\n    argparse.ArgumentParser().parse_args()\n"


def test_what_one_part_offers_and_nobody_uses_is_found():
    """A store once offered init_db, the command line never called it, and no table existed."""
    store = "def init_db(): ...\n\n\ndef add(): ...\n\n\ndef _private(): ...\n\n\nclass Row: ...\n"
    cli = "import click\nfrom app import store\n\n\n@click.command()\ndef go():\n    store.add()\n\n\ndef main(): ...\n"
    assert unused_offers({"app/store.py": store, "app/cli.py": cli}) == [
        "app/store.py offers init_db",
        "app/store.py offers Row",
    ]
    assert unused_offers({"app/store.py": store, "app/cli.py": cli + "store.init_db()\nstore.Row\n"}) == []
    assert unused_offers({"app/store.py": "def (:"}) == []


def test_a_command_line_program_has_to_start():
    """A build once passed its unit tests although starting the program did nothing."""
    assert "nothing happens" in careless_edits("app/cli.py", None, CLI)[0]
    assert careless_edits("app/cli.py", None, CLI + '\n\nif __name__ == "__main__":\n    main()\n') == []
    assert careless_edits("app/x.py", None, "def main():\n    return 1\n") == []


DOCUMENTED = 'class B:\n    @property\n    def size(self):\n        """Size."""\n        return 1\n'
SETTER = "\n    @size.setter\n    def size(self, v): ...\n"


@pytest.mark.parametrize(
    ("before", "after", "lost"),
    [
        ("def total(): ...\n", "def other():\n    total = 1\n", "total was removed"),
        ("def add(): ...\n", "class A:\n    def add(self): ...\n", "add was removed"),
        (DOCUMENTED + SETTER, DOCUMENTED.replace('"""Size."""', "pass") + SETTER, "docstring of B.size"),
    ],
)
def test_losses_are_found_even_if_the_name_occurs_elsewhere(before, after, lost):
    assert lost in careless_edits("app/x.py", before, after)[0]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("class _H:\n    def run(self): ...\n", ""),  # private
        ("def deco(f):\n    def inner(): ...\n    return inner\n", "def deco(f):\n    return f\n"),  # not at the top
        ("def add(): ...\n", "from app.ops import add\n"),
        ("def add(): ...\n", "add = other\n"),
        ("def add(): ...\n", "try:\n    def add(): ...\nexcept E: ...\n"),
        ("class A:\n    def f(self): ...\n", "class A(Base):\n    pass\n"),  # now inherited
        ("class A:\n    def f(self): ...\n", "class A:\n    f = other\n"),
        ("class A:\n    def f(self): ...\n", "class A:\n    f: str = ''\n"),
        (DOCUMENTED, DOCUMENTED + SETTER),
        ("", "import click\n\n\n@click.command()\ndef go():\n    print(1)\n"),
        ("", "def save(f):\n    print('x', file=f)\n"),
    ],
)
def test_names_that_can_still_be_used_are_not_removed(before, after):
    assert careless_edits("app/x.py", before, after) == []
