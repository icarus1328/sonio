import contextlib
import io
import unittest

from unitkit.cli import main


class CommandLine(unittest.TestCase):
    def test_an_unknown_kind_is_an_error(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main(["colour", "1", "red", "blue"])
        self.assertEqual(code, 2)
        self.assertTrue(err.getvalue().startswith("error:"))


if __name__ == "__main__":
    unittest.main()
