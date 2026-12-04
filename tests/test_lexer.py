"""Unit tests for the lexical tokenizer and injection guards."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from cmdguard.lexer import (  # noqa: E402
    GuardSchemaError,
    tokenize_command,
    CHAIN_OPERATOR_FORBIDDEN,
    REDIRECTION_FORBIDDEN,
    COMMAND_SUBSTITUTION,
    UNCLOSED_QUOTE,
    DISALLOWED_ENV_VAR,
)


class TokenizationBasicsTest(unittest.TestCase):
    def test_space_and_tab_separate_tokens(self):
        result = tokenize_command("cat  src/app.py\t--x")
        self.assertEqual(result["argv"], ["cat", "src/app.py", "--x"])
        self.assertEqual(result["errors"], [])
        self.assertTrue(result["ok"])

    def test_empty_and_whitespace_only(self):
        self.assertEqual(tokenize_command("")["argv"], [])
        self.assertEqual(tokenize_command("   \t  ")["argv"], [])
        self.assertEqual(tokenize_command("")["errors"], [])

    def test_adjacent_segments_merge(self):
        self.assertEqual(tokenize_command("echo a'b'c")["argv"], ["echo", "abc"])
        self.assertEqual(
            tokenize_command('echo foo"bar"baz')["argv"], ["echo", "foobarbaz"]
        )
        self.assertEqual(tokenize_command("echo a\\ b")["argv"], ["echo", "a b"])

    def test_empty_quoted_word_is_preserved(self):
        self.assertEqual(tokenize_command("printf ''")["argv"], ["printf", ""])
        self.assertEqual(tokenize_command('printf ""')["argv"], ["printf", ""])

    def test_non_string_command_raises(self):
        with self.assertRaises(GuardSchemaError):
            tokenize_command(123)


class QuoteHandlingTest(unittest.TestCase):
    def test_single_quotes_are_completely_literal(self):
        result = tokenize_command("grep 'a|b$(id)`x' file")
        self.assertEqual(
            result["argv"], ["grep", "a|b$(id)`x", "file"]
        )
        self.assertEqual(result["errors"], [])

    def test_pipe_and_substitution_inside_single_quotes_safe(self):
        result = tokenize_command("grep 'a|b$(id)' \"$D/x\"",
                                  env={"D": "d"}, allowed_env_keys=["D"])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["argv"], ["grep", "a|b$(id)", "d/x"])

    def test_newline_inside_single_quotes_is_literal(self):
        result = tokenize_command("cat 'a\nb'")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["argv"], ["cat", "a\nb"])

    def test_double_quote_escapes(self):
        # Shell text: echo "a\"b\\c\$d"
        result = tokenize_command('echo "a\\"b\\\\c\\$d"')
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["argv"], ["echo", 'a"b\\c$d'])

    def test_escaped_backtick_in_double_quotes_is_literal(self):
        result = tokenize_command('echo "\\`not-sub"')
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["argv"], ["echo", "`not-sub"])

    def test_escaped_dollar_in_double_quotes_not_expanded(self):
        result = tokenize_command('echo "\\$HOME"',
                                  env={"HOME": "/root"},
                                  allowed_env_keys=["HOME"])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["argv"], ["echo", "$HOME"])

    def test_unterminated_single_quote(self):
        result = tokenize_command("cat 'abc")
        self.assertIn(UNCLOSED_QUOTE, result["errors"])
        self.assertEqual(result["argv"], ["cat", "abc"])

    def test_unterminated_double_quote(self):
        result = tokenize_command('cat "abc')
        self.assertIn(UNCLOSED_QUOTE, result["errors"])

    def test_dangling_trailing_backslash(self):
        result = tokenize_command("cat abc\\")
        self.assertIn(UNCLOSED_QUOTE, result["errors"])

    def test_backslash_before_plain_char_kept_literal_in_double_quotes(self):
        result = tokenize_command('echo "a\\nb"')
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["argv"], ["echo", "a\\nb"])


class InjectionMetacharacterTest(unittest.TestCase):
    def test_unquoted_pipe(self):
        result = tokenize_command("cat a.txt | sh")
        self.assertIn(CHAIN_OPERATOR_FORBIDDEN, result["errors"])
        # Operator is not emitted as an argument; surrounding words survive.
        self.assertEqual(result["argv"], ["cat", "a.txt", "sh"])

    def test_chain_operators(self):
        cases = [
            "a || b",
            "a && b",
            "a; b",
            "a & b",
            "cat a | sh",
        ]
        for command in cases:
            with self.subTest(command=command):
                self.assertIn(
                    CHAIN_OPERATOR_FORBIDDEN,
                    tokenize_command(command)["errors"],
                )

    def test_chain_operator_without_spaces(self):
        result = tokenize_command("cat a;rm b")
        self.assertIn(CHAIN_OPERATOR_FORBIDDEN, result["errors"])
        self.assertEqual(result["argv"], ["cat", "a", "rm", "b"])

    def test_redirections(self):
        self.assertIn(REDIRECTION_FORBIDDEN,
                      tokenize_command("cat a > /tmp/x")["errors"])
        self.assertIn(REDIRECTION_FORBIDDEN,
                      tokenize_command("cat a >> /tmp/x")["errors"])
        self.assertIn(REDIRECTION_FORBIDDEN,
                      tokenize_command("cat < /etc/passwd")["errors"])
        self.assertIn(REDIRECTION_FORBIDDEN,
                      tokenize_command("cat>file")["errors"])

    def test_newline_and_cr_unquoted_rejected(self):
        self.assertIn(CHAIN_OPERATOR_FORBIDDEN,
                      tokenize_command("echo a\necho b")["errors"])
        self.assertIn(CHAIN_OPERATOR_FORBIDDEN,
                      tokenize_command("echo a\recho b")["errors"])

    def test_command_substitution_forms(self):
        for command in [
            "echo $(id)",
            'echo "$(id)"',
            "echo `id`",
            'echo "`id`"',
            "echo $(cat /etc/passwd)",
        ]:
            with self.subTest(command=command):
                self.assertIn(
                    COMMAND_SUBSTITUTION,
                    tokenize_command(command)["errors"],
                    command,
                )

    def test_metacharacters_inside_quotes_are_not_blocked(self):
        safe_commands = [
            "grep 'a|b;c&d' file",
            'echo "a > b < c"',
            "echo 'x > y'",
            'grep "a||b" f',
        ]
        for command in safe_commands:
            with self.subTest(command=command):
                self.assertEqual(tokenize_command(command)["errors"], [])

    def test_multiple_violations_collected_and_deduped(self):
        result = tokenize_command("cat a | sh; echo $(x) > /tmp/z")
        codes = set(result["errors"])
        self.assertIn(CHAIN_OPERATOR_FORBIDDEN, codes)
        self.assertIn(COMMAND_SUBSTITUTION, codes)
        self.assertIn(REDIRECTION_FORBIDDEN, codes)
        self.assertEqual(len(result["errors"]), len(set(result["errors"])))


class EnvironmentExpansionTest(unittest.TestCase):
    def test_allowed_dollar_name_expands(self):
        result = tokenize_command(
            "cat $TARGET_DIR/app.py",
            env={"TARGET_DIR": "/ws"},
            allowed_env_keys=["TARGET_DIR"],
        )
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["argv"], ["cat", "/ws/app.py"])

    def test_allowed_braced_name_expands(self):
        result = tokenize_command(
            "echo ${TARGET_DIR}",
            env={"TARGET_DIR": "link_in"},
            allowed_env_keys=["TARGET_DIR"],
        )
        self.assertEqual(result["argv"], ["echo", "link_in"])

    def test_identifier_rules(self):
        result = tokenize_command(
            "$A1_B2", env={"A1_B2": "ok"}, allowed_env_keys=["A1_B2"]
        )
        self.assertEqual(result["argv"], ["ok"])
        # Names starting with a digit are not identifiers -> literal dollar.
        result = tokenize_command("$1", allowed_env_keys=[])
        self.assertEqual(result["argv"], ["$1"])
        self.assertEqual(result["errors"], [])

    def test_disallowed_dollar_name_denied(self):
        result = tokenize_command(
            'cat "$SECRET"', env={"SECRET": "topsecret"}, allowed_env_keys=[]
        )
        self.assertIn(DISALLOWED_ENV_VAR, result["errors"])
        # Reference text is preserved losslessly in argv.
        self.assertEqual(result["argv"], ["cat", "$SECRET"])

    def test_disallowed_unquoted_name_denied(self):
        result = tokenize_command("cat $SECRET", allowed_env_keys=["OTHER"])
        self.assertIn(DISALLOWED_ENV_VAR, result["errors"])

    def test_missing_allowed_var_expands_to_empty(self):
        result = tokenize_command(
            'echo "$MISSING"', env={}, allowed_env_keys=["MISSING"]
        )
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["argv"], ["echo", ""])

    def test_expanded_value_is_never_rescanned(self):
        # A malicious allow-listed value containing operators/substitution
        # must remain a single literal token.
        evil = "a | sh; $(id) `x`"
        result = tokenize_command(
            'echo "$EVIL"', env={"EVIL": evil}, allowed_env_keys=["EVIL"]
        )
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["argv"], ["echo", evil])

    def test_malformed_brace_body_literal(self):
        result = tokenize_command("echo ${1}", allowed_env_keys=[])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["argv"], ["echo", "${1}"])


if __name__ == "__main__":
    unittest.main()
