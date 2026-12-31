import unittest

from core import mathkit


class MathkitTests(unittest.TestCase):
    def test_basic_arithmetic(self) -> None:
        self.assertEqual(mathkit.evaluate("2 + 3 * 4"), "2 + 3 * 4 = 14")
        self.assertEqual(mathkit.evaluate("(2 + 3) * 4"), "(2 + 3) * 4 = 20")
        self.assertEqual(mathkit.evaluate("2^10"), "2^10 = 1,024")

    def test_human_notation_and_percentages(self) -> None:
        self.assertEqual(mathkit.evaluate("15% of 240"), "15% of 240 = 36")
        self.assertEqual(mathkit.evaluate("5!"), "5! = 120")
        self.assertEqual(mathkit.evaluate("2(3+4)"), "2(3+4) = 14")
        self.assertEqual(mathkit.evaluate("√81"), "√81 = 9")

    def test_route_expression_distinguishes_math_from_prose(self) -> None:
        self.assertIsNotNone(mathkit.route_expression("what is 15% of 240?"))
        self.assertIsNotNone(mathkit.route_expression("2 + 2"))
        self.assertIsNone(mathkit.route_expression("hello there"))
        self.assertIsNone(mathkit.route_expression("solve my problem"))
        self.assertIsNone(mathkit.route_expression("42"))

    def test_blocks_code_injection_and_dos(self) -> None:
        res_import = mathkit.evaluate("__import__('os').system('echo pwned')")
        self.assertTrue(res_import.startswith("Can't calculate"))

        res_tower = mathkit.evaluate("9**9**9")
        self.assertTrue(res_tower.startswith("Can't calculate"))


if __name__ == "__main__":
    unittest.main()
