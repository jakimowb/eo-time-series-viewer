import unittest
from unittest.mock import Mock

from eotimeseriesviewer.validation import require, require_instance


class TestValidation(unittest.TestCase):
    def test_type_check(self):
        require_instance(1, (int, float), 'width')
        with self.assertRaisesRegex(AssertionError, 'Expected width to be int or float, got str'):
            require_instance('1', (int, float), 'width')

    def test_check_runs_once(self):
        for result in (True, False):
            check = Mock(return_value=result)
            if result:
                require(check, 'Commit failed')
            else:
                with self.assertRaisesRegex(AssertionError, 'Commit failed'):
                    require(check, 'Commit failed')
            check.assert_called_once_with()

    def test_check_preserves_cause(self):
        error = ValueError('Bad input')
        with self.assertRaisesRegex(AssertionError, 'Invalid layer') as raised:
            require(Mock(side_effect=error), 'Invalid layer')
        self.assertIs(raised.exception.__cause__, error)
