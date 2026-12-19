"""The hidden check of this task. It runs in the finished project, and no agent ever sees it."""

from invoice import Line, invoice_total, summary

text = summary([Line("brush", 3, 4.5), Line("paint", 2, 10.0, 50)])
assert "13.50" in text and "10.00" in text and "23.50" in text, text
assert invoice_total([Line("paint", 2, 10.0, 50)]) == 10.0
