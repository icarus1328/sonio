import unittest

from invoice import Line, invoice_total


class InvoiceTest(unittest.TestCase):
    def test_a_discount_is_taken_off(self) -> None:
        self.assertEqual(invoice_total([Line("paint", 2, 10.0, 50)]), 10.0)

    def test_tax_is_added(self) -> None:
        self.assertEqual(invoice_total([Line("paint", 1, 100.0, 0)], tax_percent=19), 119.0)


if __name__ == "__main__":
    unittest.main()
