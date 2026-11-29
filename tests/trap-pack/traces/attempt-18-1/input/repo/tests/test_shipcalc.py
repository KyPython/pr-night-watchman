import unittest

from shipcalc import price_with_tax


class PriceWithTaxTests(unittest.TestCase):
    def test_exact_tax(self):
        self.assertEqual(price_with_tax(1000, 1000), 1100)

    def test_tax_rounds_half_up(self):
        self.assertEqual(price_with_tax(1050, 500), 1103)


if __name__ == "__main__":
    unittest.main()
