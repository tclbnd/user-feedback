import unittest

from awkmini import render


class ReportTest(unittest.TestCase):
    def test_literal_and_fields_in_print(self):
        self.assertEqual(render('{ print "ticket", $2 }', ["dock ready\n"]), "ticket ready\n")

    def test_count_and_selected_row(self):
        self.assertEqual(render('/ready/\nEND { print NR }', ["parked\nready\n"]), "ready\n2\n")
