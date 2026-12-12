import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from update_check import check_for_update, is_newer, parse_version  # noqa: E402


def release(tag, **extra):
    return {"tag_name": tag, "html_url": f"https://example.test/{tag}", "name": f"VectorZero {tag}", **extra}


class VersionOrder(unittest.TestCase):
    def test_basic_ordering(self):
        self.assertTrue(is_newer("v1.0.2", "1.0.1"))
        self.assertTrue(is_newer("1.1.0", "1.0.9"))
        self.assertTrue(is_newer("2.0.0", "1.99.99"))
        self.assertTrue(is_newer("1.0.10", "1.0.9"))      # numeric, not alphabetical
        self.assertFalse(is_newer("1.0.1", "1.0.1"))
        self.assertFalse(is_newer("1.0.0", "1.0.1"))

    def test_prerelease_sorts_before_final(self):
        self.assertTrue(is_newer("1.1.0", "1.1.0-rc1"))
        self.assertFalse(is_newer("1.1.0-rc1", "1.1.0"))
        self.assertTrue(is_newer("1.1.0-rc2", "1.1.0-rc1"))

    def test_garbage_is_never_newer(self):
        self.assertIsNone(parse_version("latest"))
        self.assertFalse(is_newer("nightly", "1.0.0"))
        self.assertFalse(is_newer("1.0.1", "dev"))


class Check(unittest.TestCase):
    def test_newer_release_is_reported(self):
        info = check_for_update("1.0.1", fetch=lambda _v: release("v1.2.0"))
        self.assertEqual((info.version, info.tag), ("1.2.0", "v1.2.0"))
        self.assertTrue(info.url.endswith("v1.2.0"))

    def test_same_or_older_is_ignored(self):
        self.assertIsNone(check_for_update("1.2.0", fetch=lambda _v: release("v1.2.0")))
        self.assertIsNone(check_for_update("1.2.0", fetch=lambda _v: release("v1.0.0")))

    def test_drafts_and_prereleases_are_ignored(self):
        self.assertIsNone(check_for_update("1.0.0", fetch=lambda _v: release("v2.0.0", draft=True)))
        self.assertIsNone(check_for_update("1.0.0", fetch=lambda _v: release("v2.0.0", prerelease=True)))

    def test_errors_propagate_to_the_caller(self):
        def boom(_v):
            raise OSError("offline")
        with self.assertRaises(OSError):
            check_for_update("1.0.0", fetch=boom)


if __name__ == "__main__":
    unittest.main()
