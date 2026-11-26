import unittest

from app.greet import greet


class GreetTests(unittest.TestCase):
    def test_greets_by_name(self):
        self.assertEqual(greet("CI"), "Hello, CI!")
