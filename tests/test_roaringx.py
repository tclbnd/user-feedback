import unittest

from roaringx import RoaringBitmap


class PostingListTests(unittest.TestCase):
    def test_deduplication(self):
        self.assertEqual(len(RoaringBitmap([4, 1, 4])), 2)

    def test_sparse_union(self):
        merged = RoaringBitmap([3, 1]).combine("OR", RoaringBitmap([2, 3]))
        self.assertEqual([merged.select(k) for k in range(3)], [1, 2, 3])
