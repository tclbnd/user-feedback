import unittest

from awkmini import render


class ReportTest(unittest.TestCase):
    def test_literal_and_fields_in_print(self):
        self.assertEqual(render('{ print "ticket", $2 }', ["dock ready\n"]), "ticket ready\n")

    def test_count_and_selected_row(self):
        self.assertEqual(render('/ready/\nEND { print NR }', ["parked\nready\n"]), "ready\n2\n")

    def test_default_fs_collapses_blanks_and_resets_fnr(self):
        program = 'BEGIN { OFS=" | " }\n{ print NR,FNR,NF,$1,$2 }'
        self.assertEqual(
            render(program, ["  a\tb  \n", "c d\n"]),
            "1 | 1 | 2 | a | b\n2 | 1 | 2 | c | d\n",
        )

    def test_single_char_fs_is_literal(self):
        program = 'BEGIN { FS="|" }\n{ print NF,$1,$2 }'
        self.assertEqual(render(program, ["a|b|c\n"]), "3 a b\n")

    def test_range_ends_on_start_record(self):
        program = 'BEGIN { FS="|" }\n/OPEN/,/CLEAR/ { print NR,$1 }\nEND { print NR }'
        inputs = ["A|OPEN\nB|x\n", "C|CLEAR\nD|y\nE|OPEN+CLEAR\nF|z\n"]
        self.assertEqual(render(program, inputs), "1 A\n2 B\n3 C\n5 E\n6\n")

    def test_paragraph_records_and_fields(self):
        program = 'BEGIN { RS=""; FS="[:,]+" }\n{ print NR,NF }'
        self.assertEqual(render(program, ["\nfan:slow\nroom:2\n\n\npump,ready\n"]), "1 4\n2 2\n")

    def test_field_assignment_updates_raw_and_nf(self):
        program = 'BEGIN { FS="|"; OFS=";" }\n{ $3="ok"; print NF,$0,$3 }'
        self.assertEqual(render(program, ["a|b\n"]), "3;a;b;ok;ok\n")

    def test_zero_assignment_resplits(self):
        self.assertEqual(render('{ $0="x y"; print NF,$2 }', ["a\n"]), "2 y\n")

    def test_begin_and_end_run_without_input(self):
        program = 'BEGIN { print "head" }\nEND { print "tail",NR }'
        self.assertEqual(render(program, []), "head\ntail 0\n")
