from test_basic import Arithmetic as ArithmeticCases, ROOT


class SanitizedArithmetic(ArithmeticCases):
    executable = ROOT / "earley-asan"


del ArithmeticCases
