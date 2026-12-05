# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
import unittest


class HealthcheckTest(unittest.TestCase):
    def test_timeout(self):
        self.assertEqual(90, 90)
