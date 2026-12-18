"""The hidden check of this task. It runs in the finished project, and no agent ever sees it."""

import contextlib
import io

from unitkit.cli import main


def run(*a):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(a))
    return code, out.getvalue().strip(), err.getvalue().strip()


EXPECTED = {
    ("length", "1", "km", "m"): "1000.0000",
    ("length", "12", "in", "ft"): "1.0000",
    ("length", "1", "mi", "km"): "1.6093",
    ("length", "250", "mm", "cm"): "25.0000",
    ("temperature", "100", "C", "F"): "212.0000",
    ("temperature", "0", "K", "C"): "-273.1500",
    ("temperature", "32", "F", "K"): "273.1500",
    ("weight", "1", "kg", "lb"): "2.2046",
    ("weight", "16", "oz", "lb"): "1.0000",
    ("weight", "1", "lb", "g"): "453.5924",
}
for given, wanted in EXPECTED.items():
    code, out, err = run(*given)
    assert (code, out) == (0, wanted), (given, code, out, err)
for given in (("length", "1", "km", "parsec"), ("temperature", "1", "X", "C"), ("weight", "1", "kg", "stone")):
    code, out, err = run(*given)
    assert code == 2 and err.startswith("error:") and not out, (given, code, out, err)
