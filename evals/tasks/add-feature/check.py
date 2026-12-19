"""The hidden check of this task. It runs in the finished project, and no agent ever sees it."""

import contextlib
import io
import os
import tempfile

from inventory.cli import main

f = os.path.join(tempfile.mkdtemp(), "s.json")


def run(*a):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(["--file", f, *a])
    return code, out.getvalue().strip(), err.getvalue().strip()


assert run("add", "nails", "5")[0] == 0 and run("add", "glue", "2")[0] == 0
assert run("remove", "nails", "3")[0] == 0
assert run("list")[1].splitlines() == ["glue: 2", "nails: 2", "TOTAL: 4"], run("list")
code, out, err = run("remove", "nails", "9")
assert code == 2 and err == "error: only 2 nails in stock", (code, err)
assert run("remove", "screws", "1")[2] == "error: only 0 screws in stock"
assert run("remove", "nails", "2")[0] == 0 and "nails" not in run("list")[1]
assert run("remove", "glue", "2")[0] == 0 and run("list")[1].splitlines()[-1] == "TOTAL: 0"
