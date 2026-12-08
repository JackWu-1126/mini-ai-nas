import re
import unittest

import nas


class PackageTest(unittest.TestCase):
    def test_version_is_semver(self):
        self.assertRegex(nas.__version__, re.compile(r"^\d+\.\d+\.\d+$"))


if __name__ == "__main__":
    unittest.main()
