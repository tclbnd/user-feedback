import json
import unittest
from pathlib import Path

from ddlaudit import DdlAuditError, audit_migration, evaluate_case, split_statements


SCHEMA = {
    "users": {
        "columns": {
            "id": {"type": "INT", "nullable": False},
            "bio": {"type": "VARCHAR(50)", "nullable": True},
            "email": {"type": "TEXT", "nullable": True},
        },
        "validated_not_null_checks": ["email"],
        "indexes": ["idx_users_email"],
    },
    "orders": {
        "columns": {
            "id": {"type": "BIGINT", "nullable": False},
            "user_id": {"type": "INT", "nullable": True},
        },
    },
}


def audit(sql, schema=None):
    return audit_migration(sql, SCHEMA if schema is None else schema)


class SplitStatementsTest(unittest.TestCase):
    def test_semicolon_inside_line_comment_does_not_split(self):
        stmts = split_statements("-- comment; not a split\nCREATE TABLE t (id INT);")
        self.assertEqual(stmts, ["CREATE TABLE t (id INT)"])

    def test_semicolon_inside_block_comment_does_not_split(self):
        stmts = split_statements("/* a;b */ CREATE TABLE t (id INT); DROP TABLE t;")
        self.assertEqual(len(stmts), 2)
        self.assertTrue(stmts[0].startswith("CREATE TABLE"))

    def test_semicolon_inside_string_literal_does_not_split(self):
        stmts = split_statements(
            "ALTER TABLE users ADD COLUMN tag VARCHAR(20) DEFAULT 'a;b' NOT NULL;"
        )
        self.assertEqual(len(stmts), 1)
        self.assertIn("'a;b'", stmts[0])

    def test_escaped_quote_in_literal(self):
        stmts = split_statements("ALTER TABLE users ADD COLUMN c TEXT DEFAULT 'it''s;ok';")
        self.assertEqual(len(stmts), 1)

    def test_semicolon_inside_quoted_identifier_does_not_split(self):
        stmts = split_statements('CREATE TABLE "we;ird" (id INT);')
        self.assertEqual(stmts, ['CREATE TABLE "we;ird" (id INT)'])

    def test_trailing_semicolon_optional_and_empty_ignored(self):
        self.assertEqual(split_statements(";;;"), [])
        self.assertEqual(len(split_statements("CREATE TABLE t (id INT)")), 1)

    def test_unterminated_literal_raises(self):
        with self.assertRaises(DdlAuditError):
            split_statements("CREATE TABLE t (c TEXT DEFAULT 'oops);")

    def test_unterminated_quoted_identifier_raises(self):
        with self.assertRaises(DdlAuditError):
            split_statements('CREATE TABLE "oops (id INT);')

    def test_unterminated_block_comment_raises(self):
        with self.assertRaises(DdlAuditError):
            split_statements("/* never ends CREATE TABLE t (id INT);")


class LockMatrixTest(unittest.TestCase):
    def test_create_index_concurrently_lock(self):
        r = audit("CREATE INDEX CONCURRENTLY idx ON users (bio);")
        self.assertEqual(r["statements"][0]["locks"], {"users": "SHARE UPDATE EXCLUSIVE"})
        self.assertEqual(r["statements"][0]["risks"], [])
        self.assertTrue(r["safe_for_zero_downtime"])

    def test_create_index_non_concurrent_blocks_writes_on_existing(self):
        r = audit("CREATE INDEX idx ON users (bio);")
        s = r["statements"][0]
        self.assertEqual(s["locks"], {"users": "SHARE"})
        self.assertEqual(s["risks"], ["BLOCKS_WRITES"])

    def test_create_index_on_new_table_is_safe(self):
        r = audit("CREATE TABLE t (id INT); CREATE INDEX idx_t ON t (id);", schema={})
        self.assertEqual(r["all_risks"], [])
        self.assertEqual(r["statements"][1]["locks"], {"t": "SHARE"})

    def test_drop_index_non_concurrent_on_existing(self):
        r = audit("DROP INDEX idx_users_email;")
        s = r["statements"][0]
        # resolved to the owning table declared in existing_schema
        self.assertEqual(s["locks"], {"users": "ACCESS EXCLUSIVE"})
        self.assertEqual(s["risks"], ["BLOCKS_READS_AND_WRITES"])

    def test_drop_index_unknown_uses_index_name_as_key(self):
        r = audit("DROP INDEX idx_unknown;")
        s = r["statements"][0]
        self.assertEqual(s["locks"], {"idx_unknown": "ACCESS EXCLUSIVE"})
        self.assertEqual(s["risks"], [])

    def test_drop_index_concurrently_in_transaction(self):
        r = audit("BEGIN; DROP INDEX CONCURRENTLY idx_users_email; COMMIT;")
        s = r["statements"][1]
        self.assertEqual(s["locks"], {"users": "SHARE UPDATE EXCLUSIVE"})
        self.assertEqual(s["risks"], ["CONCURRENT_IN_TX"])

    def test_drop_table_existing(self):
        r = audit("DROP TABLE orders;")
        s = r["statements"][0]
        self.assertEqual(s["locks"], {"orders": "ACCESS EXCLUSIVE"})
        self.assertEqual(s["risks"], ["BLOCKS_READS_AND_WRITES"])

    def test_drop_new_table_is_safe(self):
        r = audit("CREATE TABLE tmp (id INT); DROP TABLE tmp;", schema={})
        self.assertEqual(r["all_risks"], [])

    def test_foreign_key_locks_both_tables(self):
        r = audit(
            "ALTER TABLE orders ADD CONSTRAINT fk_u FOREIGN KEY (user_id)"
            " REFERENCES users (id) NOT VALID;"
        )
        s = r["statements"][0]
        self.assertEqual(
            s["locks"],
            {"orders": "SHARE ROW EXCLUSIVE", "users": "SHARE ROW EXCLUSIVE"},
        )
        self.assertEqual(s["risks"], [])

    def test_foreign_key_without_not_valid_scans(self):
        r = audit(
            "ALTER TABLE orders ADD CONSTRAINT fk_u FOREIGN KEY (user_id)"
            " REFERENCES users (id);"
        )
        self.assertEqual(r["statements"][0]["risks"], ["UNVALIDATED_FK_SCAN"])

    def test_validate_constraint_lock(self):
        r = audit("ALTER TABLE orders VALIDATE CONSTRAINT fk_u;")
        s = r["statements"][0]
        self.assertEqual(s["locks"], {"orders": "SHARE UPDATE EXCLUSIVE"})
        self.assertEqual(s["risks"], [])

    def test_check_constraint_without_not_valid_scans(self):
        r = audit("ALTER TABLE orders ADD CONSTRAINT c CHECK (id > 0);")
        self.assertEqual(r["statements"][0]["risks"], ["FULL_TABLE_SCAN_LOCK"])

    def test_check_constraint_not_valid_is_safe(self):
        r = audit("ALTER TABLE orders ADD CONSTRAINT c CHECK (id > 0) NOT VALID;")
        self.assertEqual(r["statements"][0]["risks"], [])


class RewriteRiskTest(unittest.TestCase):
    def test_volatile_default_now_rewrites(self):
        r = audit("ALTER TABLE users ADD COLUMN c TIMESTAMP DEFAULT NOW() NOT NULL;")
        s = r["statements"][0]
        self.assertTrue(s["table_rewrite"])
        self.assertEqual(s["risks"], ["TABLE_REWRITE"])

    def test_volatile_defaults_detected(self):
        for fn in ("NOW()", "CURRENT_TIMESTAMP", "CLOCK_TIMESTAMP()", "RANDOM()",
                   "GEN_RANDOM_UUID()", "UUID_GENERATE_V4()"):
            r = audit(f"ALTER TABLE users ADD COLUMN c TEXT DEFAULT {fn};")
            self.assertEqual(r["statements"][0]["risks"], ["TABLE_REWRITE"], fn)

    def test_constant_default_not_null_is_safe(self):
        r = audit("ALTER TABLE users ADD COLUMN tag VARCHAR(20) DEFAULT 'a;b' NOT NULL;")
        s = r["statements"][0]
        self.assertFalse(s["table_rewrite"])
        self.assertEqual(s["risks"], [])

    def test_not_null_without_default(self):
        r = audit("ALTER TABLE users ADD COLUMN c INT NOT NULL;")
        self.assertEqual(r["statements"][0]["risks"], ["NOT_NULL_WITHOUT_DEFAULT"])

    def test_int_to_bigint_rewrites(self):
        r = audit("ALTER TABLE orders ALTER COLUMN user_id TYPE BIGINT;")
        s = r["statements"][0]
        self.assertTrue(s["table_rewrite"])
        self.assertEqual(s["risks"], ["TABLE_REWRITE"])

    def test_varchar_to_text_does_not_rewrite(self):
        r = audit("ALTER TABLE users ALTER COLUMN bio TYPE TEXT;")
        s = r["statements"][0]
        self.assertFalse(s["table_rewrite"])
        self.assertEqual(s["risks"], [])

    def test_varchar_widening_does_not_rewrite(self):
        r = audit("ALTER TABLE users ALTER COLUMN bio TYPE VARCHAR(200);")
        self.assertEqual(r["statements"][0]["risks"], [])

    def test_varchar_narrowing_rewrites(self):
        r = audit("ALTER TABLE users ALTER COLUMN bio TYPE VARCHAR(10);")
        self.assertEqual(r["statements"][0]["risks"], ["TABLE_REWRITE"])

    def test_set_not_null_scan_without_validated_check(self):
        r = audit("ALTER TABLE users ALTER COLUMN bio SET NOT NULL;")
        self.assertEqual(r["statements"][0]["risks"], ["FULL_TABLE_SCAN_LOCK"])

    def test_set_not_null_skips_scan_with_validated_check(self):
        r = audit("ALTER TABLE users ALTER COLUMN email SET NOT NULL;")
        self.assertEqual(r["statements"][0]["risks"], [])

    def test_rename_existing_table_breaks(self):
        r = audit("ALTER TABLE users RENAME TO app_users;")
        self.assertEqual(r["statements"][0]["risks"], ["BREAKING_RENAME"])

    def test_rename_column_existing_breaks(self):
        r = audit("ALTER TABLE users RENAME COLUMN bio TO bio_text;")
        self.assertEqual(r["statements"][0]["risks"], ["BREAKING_RENAME"])

    def test_new_table_operations_are_safe(self):
        r = audit(
            "CREATE TABLE t (id INT);"
            "ALTER TABLE t ADD COLUMN c TIMESTAMP DEFAULT NOW() NOT NULL;"
            "ALTER TABLE t ALTER COLUMN c TYPE TEXT;"
            "ALTER TABLE t RENAME TO t2;",
            schema={},
        )
        self.assertEqual(r["all_risks"], [])
        self.assertTrue(r["safe_for_zero_downtime"])

    def test_multi_action_alter_merges_locks_and_risks(self):
        r = audit(
            "ALTER TABLE users ALTER COLUMN bio TYPE TEXT,"
            " ADD COLUMN tag VARCHAR(20) DEFAULT 'a;b' NOT NULL;"
        )
        s = r["statements"][0]
        self.assertEqual(s["locks"], {"users": "ACCESS EXCLUSIVE"})
        self.assertEqual(s["risks"], [])


class TransactionTest(unittest.TestCase):
    def test_concurrently_in_transaction(self):
        r = audit("BEGIN; CREATE INDEX CONCURRENTLY i ON orders (id); COMMIT;")
        s = r["statements"][1]
        self.assertTrue(s["in_transaction"])
        self.assertEqual(s["risks"], ["CONCURRENT_IN_TX"])
        self.assertFalse(r["safe_for_zero_downtime"])

    def test_locks_accumulate_until_commit(self):
        r = audit(
            "BEGIN;"
            "ALTER TABLE orders ADD CONSTRAINT fk FOREIGN KEY (user_id)"
            " REFERENCES users (id) NOT VALID;"
            "ALTER TABLE users ADD COLUMN c TIMESTAMP DEFAULT NOW() NOT NULL;"
            "COMMIT;"
        )
        self.assertEqual(len(r["transactions"]), 1)
        tx = r["transactions"][0]
        self.assertEqual(tx["tx_index"], 1)
        self.assertEqual(
            tx["held_locks"],
            {"orders": "SHARE ROW EXCLUSIVE", "users": "ACCESS EXCLUSIVE"},
        )
        self.assertEqual(tx["risks"], ["TABLE_REWRITE"])
        self.assertEqual(r["all_risks"], ["TABLE_REWRITE"])

    def test_begin_commit_have_no_locks_or_risks(self):
        r = audit("BEGIN TRANSACTION; COMMIT TRANSACTION;")
        for s in r["statements"]:
            self.assertEqual(s["locks"], {})
            self.assertEqual(s["risks"], [])

    def test_nested_begin_raises(self):
        with self.assertRaises(DdlAuditError):
            audit("BEGIN; BEGIN; COMMIT;")

    def test_commit_outside_transaction_raises(self):
        with self.assertRaises(DdlAuditError):
            audit("COMMIT;")

    def test_uncommitted_transaction_raises(self):
        with self.assertRaises(DdlAuditError):
            audit("BEGIN; CREATE INDEX i ON orders (id);")

    def test_unsupported_statement_raises(self):
        with self.assertRaises(DdlAuditError):
            audit("SELECT 1;")

    def test_unsupported_alter_action_raises(self):
        with self.assertRaises(DdlAuditError):
            audit("ALTER TABLE users ENABLE TRIGGER trg;")


class FixtureTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_ddl.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        r = rep["results"][0]
        self.assertTrue(r["safe_for_zero_downtime"])
        self.assertEqual(r["statements"][0]["locks"], {"users": "SHARE UPDATE EXCLUSIVE"})

    def test_strict_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/strict_ddl.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        first, second = rep["results"]

        # Comment and 'a;b' literal must not split statement 1.
        self.assertEqual(len(first["statements"]), 6)
        s1 = first["statements"][0]
        self.assertEqual(s1["kind"], "ALTER_TABLE")
        self.assertFalse(s1["table_rewrite"])
        self.assertEqual(s1["risks"], [])

        # FK NOT VALID locks parent and child, no scan risk.
        s3 = first["statements"][2]
        self.assertEqual(
            s3["locks"],
            {"orders": "SHARE ROW EXCLUSIVE", "users": "SHARE ROW EXCLUSIVE"},
        )

        # Volatile default forces a rewrite on the existing table.
        s4 = first["statements"][3]
        self.assertTrue(s4["table_rewrite"])
        self.assertEqual(s4["risks"], ["TABLE_REWRITE"])

        self.assertEqual(first["all_risks"], ["TABLE_REWRITE"])
        self.assertFalse(first["safe_for_zero_downtime"])
        self.assertEqual(
            first["transactions"][0]["held_locks"],
            {"orders": "SHARE ROW EXCLUSIVE", "users": "ACCESS EXCLUSIVE"},
        )

        # CREATE INDEX CONCURRENTLY inside a transaction is illegal.
        self.assertEqual(second["all_risks"], ["CONCURRENT_IN_TX"])
        self.assertFalse(second["safe_for_zero_downtime"])


class EvaluateCaseTest(unittest.TestCase):
    def test_invalid_name(self):
        with self.assertRaises(DdlAuditError):
            evaluate_case({"name": "  ", "operations": [{"op": "audit", "sql": "SELECT 1"}]})

    def test_empty_operations(self):
        with self.assertRaises(DdlAuditError):
            evaluate_case({"name": "x", "operations": []})

    def test_unsupported_op(self):
        with self.assertRaises(DdlAuditError):
            evaluate_case({"name": "x", "operations": [{"op": "migrate", "sql": ""}]})

    def test_invalid_schema_raises(self):
        with self.assertRaises(DdlAuditError):
            evaluate_case({
                "name": "x",
                "operations": [{"op": "audit", "sql": "SELECT 1", "existing_schema": []}],
            })


if __name__ == "__main__":
    unittest.main()
