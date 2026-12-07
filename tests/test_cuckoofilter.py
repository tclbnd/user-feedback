import unittest

from cuckoofilter import CuckooFilter


class CacheTests(unittest.TestCase):
    def test_insert_and_lookup(self):
        table = CuckooFilter()
        self.assertTrue(table.insert("page:green"))
        self.assertTrue(table.lookup("page:green"))

    def test_delete_missing(self):
        self.assertFalse(CuckooFilter().delete("page:absent"))
