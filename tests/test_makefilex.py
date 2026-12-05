import unittest

from makefilex import plan_build


class TestMakefileXBasic(unittest.TestCase):
    def test_basic_rebuild_chain(self):
        mf = "CC := gcc\napp: main.o\n\t$(CC) $^ -o $@\nmain.o: main.c\n\t$(CC) -c $< -o $@\n"
        res = plan_build(mf, ["app"], {"main.c": 200, "main.o": 100, "app": 150})
        self.assertTrue(res["ok"])
        self.assertEqual([s["target"] for s in res["steps"]], ["main.o", "app"])

    def test_up_to_date(self):
        mf = "app: main.c\n\tgcc $< -o $@\n"
        res = plan_build(mf, ["app"], {"main.c": 100, "app": 200})
        self.assertTrue(res["ok"])
        self.assertTrue(res["up_to_date"])


if __name__ == "__main__":
    unittest.main()
