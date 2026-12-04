"""Unit tests for the multi-stage Dockerfile parser and security auditor.

Run from the repository root:

    python3 -B -m unittest discover -s tests -v
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dockerfile import audit_dockerfile, parse_dockerfile, run_operations
from dockerfile.parser import _Scope, expand_variables, parse_image_ref
import dockerfile_check

FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class TestDockerfileBasic(unittest.TestCase):
    def test_basic_parse_and_clean_audit(self):
        df = (
            'FROM python:3.11-slim\n'
            'WORKDIR /app\n'
            'USER appuser\n'
            'CMD ["python3", "app.py"]\n'
        )
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"])
        self.assertEqual(len(p["stages"]), 1)
        # JSON Exec form is distinguished and kept as a list.
        cmd = p["stages"][0]["instructions"][-1]
        self.assertEqual(cmd["cmd"], "CMD")
        self.assertTrue(cmd["exec_form"])
        self.assertEqual(cmd["args"], ["python3", "app.py"])
        a = audit_dockerfile(df)
        self.assertTrue(a["ok"])
        self.assertEqual(a["issue_count"], 0)

    def test_missing_user_flags_root(self):
        df = "FROM python:3.11-slim\nWORKDIR /app\n"
        a = audit_dockerfile(df)
        self.assertFalse(a["ok"])
        self.assertEqual(a["issues"][0]["code"], "RUN_AS_ROOT")
        self.assertEqual(a["issues"][0]["stage_index"], 0)


class TestImageReferenceParsing(unittest.TestCase):
    def test_registry_port_is_not_tag(self):
        ref = parse_image_ref("registry.local:5000/app")
        self.assertEqual(ref["host"], "registry.local:5000")
        self.assertIsNone(ref["tag"])
        self.assertIsNone(ref["digest"])

    def test_registry_port_with_tag(self):
        ref = parse_image_ref("registry.local:5000/app:v1.2")
        self.assertEqual(ref["host"], "registry.local:5000")
        self.assertEqual(ref["tag"], "v1.2")

    def test_docker_hub_tag_and_digest(self):
        self.assertEqual(parse_image_ref("python:3.11-slim")["tag"], "3.11-slim")
        digest = "sha256:" + "a" * 64
        ref = parse_image_ref("python@" + digest)
        self.assertEqual(ref["digest"], digest)
        self.assertIsNone(ref["tag"])
        ref2 = parse_image_ref("ubuntu:latest@" + digest)
        self.assertEqual(ref2["tag"], "latest")
        self.assertEqual(ref2["digest"], digest)

    def test_localhost_registry(self):
        ref = parse_image_ref("localhost:5000/img")
        self.assertEqual(ref["host"], "localhost:5000")
        self.assertIsNone(ref["tag"])


class TestParserDirectivesAndContinuation(unittest.TestCase):
    def test_default_escape_is_backslash(self):
        p = parse_dockerfile("FROM alpine:3.19\nRUN echo hi\n")
        self.assertTrue(p["ok"])
        self.assertEqual(p["escape"], "\\")

    def test_backtick_escape_directive(self):
        df = "# escape=`\nFROM alpine:3.19\nRUN echo hi\n"
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["escape"], "`")

    def test_continuation_with_embedded_comment_and_blank(self):
        df = (
            "# escape=`\n"
            "FROM alpine:3.19\n"
            "RUN echo hello `\n"
            "\n"
            "# comment inside continuation\n"
            "  world `\n"
            "# another comment\n"
            "again\n"
        )
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"], p)
        stage = p["stages"][0]
        run = [i for i in stage["instructions"] if i["cmd"] == "RUN"]
        self.assertEqual(len(run), 1)
        self.assertEqual(run[0]["args"], "echo hello world again")
        # The continuation tail must not become a phantom instruction.
        self.assertFalse(
            any(i["cmd"] in ("WORLD", "AGAIN") for i in stage["instructions"])
        )

    def test_backslash_continuation_with_comment_line(self):
        df = (
            "FROM debian:bookworm\n"
            "RUN apt-get update && \\\n"
            "# keep this comment out\n"
            "    apt-get install -y curl\n"
        )
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"], p)
        run = p["stages"][0]["instructions"][-1]
        self.assertEqual(run["cmd"], "RUN")
        self.assertEqual(
            run["args"], "apt-get update && apt-get install -y curl"
        )

    def test_trailing_whitespace_after_escape_allowed(self):
        df = "FROM alpine\nRUN echo a \\   \n    echo b\n"
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"], p)
        self.assertEqual(
            p["stages"][0]["instructions"][-1]["args"], "echo a echo b"
        )

    def test_invalid_escape_value_errors(self):
        p = parse_dockerfile("# escape=/\nFROM alpine\n")
        self.assertFalse(p["ok"])
        self.assertEqual(p["error_code"], "INVALID_ESCAPE")

    def test_duplicate_escape_directive_errors(self):
        df = "# escape=\\\n# escape=`\nFROM alpine\n"
        p = parse_dockerfile(df)
        self.assertFalse(p["ok"])
        self.assertEqual(p["error_code"], "INVALID_ESCAPE")

    def test_plain_comment_before_directive_terminates_block(self):
        # A directive is only honored in the contiguous top block; a plain
        # comment on line 1 stops directive scanning.
        df = "# just a comment\n# escape=`\nFROM alpine\n"
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["escape"], "\\")

    def test_other_directives_are_ignored(self):
        df = "# syntax=docker/dockerfile:1\n# escape=`\nFROM alpine\n"
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["escape"], "`")


class TestVariableExpansion(unittest.TestCase):
    def test_operator_forms(self):
        cases = [
            ("$A", "value"),
            ("${A}", "value"),
            ("${MISSING}", ""),
            ("${EMPTY:-default}", "default"),
            ("${EMPTY-default}", ""),
            ("${MISSING:-default}", "default"),
            ("${MISSING-default}", "default"),
            ("${A:-default}", "value"),
            ("${A-default}", "value"),
            ("${A:+alt}", "alt"),
            ("${A+alt}", "alt"),
            ("${EMPTY:+alt}", ""),
            ("${EMPTY+alt}", "alt"),
            ("${MISSING:+alt}", ""),
            ("${MISSING+alt}", ""),
        ]
        table = {"A": "value", "EMPTY": ""}
        for expr, expected in cases:
            with self.subTest(expr=expr):
                self.assertEqual(expand_variables(expr, table), expected)

    def test_escaped_dollar_with_backslash(self):
        scope = _Scope(args={"VAR": "x"}, escape="\\")
        self.assertEqual(expand_variables("\\$VAR", scope), "$VAR")
        self.assertEqual(expand_variables("$VAR\\$VAR", scope), "x$VAR")

    def test_escaped_dollar_with_backtick(self):
        scope = _Scope(args={"VAR": "x"}, escape="`")
        self.assertEqual(expand_variables("`$VAR", scope), "$VAR")

    def test_default_word_is_expanded_recursively(self):
        self.assertEqual(
            expand_variables("${MISSING:-$A}", {"A": "deep"}), "deep"
        )


class TestScopeAndMultiStageSemantics(unittest.TestCase):
    def test_global_arg_feeds_from_and_build_arg_overrides_default(self):
        df = "ARG PY_VER=3.11-slim\nFROM python:${PY_VER}\n"
        p = parse_dockerfile(df, {"PY_VER": "3.12-slim"})
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["stages"][0]["base_image"], "python:3.12-slim")

    def test_global_arg_default_used_without_build_args(self):
        df = "ARG PY_VER=3.11-slim\nFROM python:${PY_VER}\n"
        p = parse_dockerfile(df)
        self.assertEqual(p["stages"][0]["base_image"], "python:3.11-slim")

    def test_global_arg_not_visible_in_stage_until_redeclared(self):
        df = (
            "ARG PY_VER=3.11-slim\n"
            "FROM python:${PY_VER} AS base\n"
            "ENV BEFORE=${PY_VER:-unset}\n"
            "ARG PY_VER\n"
            "ENV AFTER=${PY_VER}\n"
        )
        p = parse_dockerfile(df, {"PY_VER": "3.12-slim"})
        self.assertTrue(p["ok"], p)
        env = p["stages"][0]["env"]
        self.assertEqual(env["BEFORE"], "unset")
        self.assertEqual(env["AFTER"], "3.12-slim")

    def test_stage_arg_default_can_be_overridden_by_build_arg(self):
        df = "FROM alpine\nARG PKG=curl\nRUN echo ${PKG}\n"
        p = parse_dockerfile(df, {"PKG": "wget"})
        run = p["stages"][0]["instructions"][-1]
        self.assertEqual(run["args"], "echo wget")

    def test_env_takes_precedence_over_arg_of_same_name(self):
        df = (
            "FROM alpine\n"
            "ARG NAME=arg-value\n"
            "ENV NAME=env-value\n"
            "RUN echo ${NAME}\n"
        )
        p = parse_dockerfile(df)
        self.assertEqual(
            p["stages"][0]["instructions"][-1]["args"], "echo env-value"
        )

    def test_inherit_env_and_user_from_previous_stage(self):
        df = (
            "FROM alpine AS builder\n"
            "ENV GREETING=hello\n"
            "USER builder\n"
            "FROM builder AS final\n"
            'CMD ["sh"]\n'
        )
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"], p)
        final = p["stages"][1]
        self.assertEqual(final["base_image"], "builder")
        self.assertEqual(final["env"], {"GREETING": "hello"})
        self.assertEqual(final["user"], "builder")

    def test_exec_form_cmd_is_not_expanded(self):
        df = "FROM alpine\nENV MSG=hi\n" + 'CMD ["echo", "$MSG"]\n'
        p = parse_dockerfile(df)
        cmd = p["stages"][0]["instructions"][-1]
        self.assertTrue(cmd["exec_form"])
        self.assertEqual(cmd["args"], ["echo", "$MSG"])

    def test_shell_form_is_expanded(self):
        df = "FROM alpine\nENV MSG=hi\nRUN echo $MSG\n"
        p = parse_dockerfile(df)
        run = p["stages"][0]["instructions"][-1]
        self.assertFalse(run["exec_form"])
        self.assertEqual(run["args"], "echo hi")

    def test_from_platform_flag_is_stripped(self):
        df = "FROM --platform=linux/amd64 python:3.11-slim\n"
        p = parse_dockerfile(df)
        self.assertEqual(p["stages"][0]["base_image"], "python:3.11-slim")

    def test_no_from_is_error(self):
        p = parse_dockerfile("ARG X=1\nRUN echo $X\n")
        self.assertFalse(p["ok"])
        self.assertEqual(p["error_code"], "NO_FROM")
        a = audit_dockerfile("ARG X=1\nRUN echo $X\n")
        self.assertFalse(a["ok"])
        self.assertEqual(a["error_code"], "NO_FROM")
        self.assertEqual(a["issues"], [])


class TestMultiStageValidation(unittest.TestCase):
    def test_duplicate_alias_case_insensitive(self):
        df = "FROM alpine AS Build\nFROM debian AS build\n"
        p = parse_dockerfile(df)
        self.assertFalse(p["ok"])
        self.assertEqual(p["error_code"], "DUPLICATE_STAGE_ALIAS")

    def test_copy_from_numeric_out_of_range(self):
        df = (
            "FROM alpine AS a\n"
            "FROM debian AS b\n"
            "COPY --from=5 /x /y\n"
        )
        p = parse_dockerfile(df)
        self.assertEqual(p["error_code"], "COPY_FROM_INVALID")

    def test_copy_from_numeric_self(self):
        df = "FROM alpine AS a\nCOPY --from=0 /x /y\n"
        p = parse_dockerfile(df)
        self.assertEqual(p["error_code"], "COPY_FROM_INVALID")

    def test_copy_from_numeric_later_stage(self):
        df = (
            "FROM alpine AS a\n"
            "COPY --from=1 /x /y\n"
            "FROM debian AS b\n"
        )
        p = parse_dockerfile(df)
        self.assertEqual(p["error_code"], "COPY_FROM_INVALID")

    def test_copy_from_named_later_stage(self):
        df = (
            "FROM alpine AS a\n"
            "COPY --from=b /x /y\n"
            "FROM debian AS b\n"
        )
        p = parse_dockerfile(df)
        self.assertEqual(p["error_code"], "COPY_FROM_INVALID")

    def test_copy_from_valid_prior_index_and_alias(self):
        df = (
            "FROM alpine AS builder\n"
            "RUN echo build\n"
            "FROM debian AS final\n"
            "COPY --from=0 /opt /opt\n"
            "COPY --from=builder /tmp/app /app\n"
        )
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"], p)

    def test_copy_from_external_image_allowed(self):
        df = "FROM alpine\nCOPY --from=nginx:latest /etc/nginx /etc/nginx\n"
        p = parse_dockerfile(df)
        self.assertTrue(p["ok"], p)


class TestAuditRules(unittest.TestCase):
    def codes(self, df, build_args=None):
        return audit_dockerfile(df, build_args)

    def test_latest_tag_variants(self):
        flagged = self.codes("FROM ubuntu:latest\nUSER app\n")
        self.assertEqual(
            [(i["code"], i["stage_index"]) for i in flagged["issues"]],
            [("LATEST_TAG", 0)],
        )

        port = self.codes("FROM registry.local:5000/app\nUSER app\n")
        latest = [i for i in port["issues"] if i["code"] == "LATEST_TAG"]
        self.assertEqual(len(latest), 1)
        self.assertEqual(latest[0]["stage_index"], 0)
        self.assertIn("registry.local:5000/app", latest[0]["detail"])

        for clean in (
            "FROM alpine:3.19\nUSER app\n",
            "FROM python:3.11-slim\nUSER app\n",
            "FROM image@sha256:" + "a" * 64 + "\nUSER app\n",
            "FROM scratch\n",
            "FROM alpine:3.19 AS base\nFROM base\nUSER app\n",
        ):
            with self.subTest(df=clean):
                a = self.codes(clean)
                self.assertFalse(
                    any(i["code"] == "LATEST_TAG" for i in a["issues"]),
                    a["issues"],
                )

    def test_run_as_root_variants(self):
        for df, flagged in [
            ("FROM alpine\n", True),                      # unset
            ("FROM alpine\nUSER root\n", True),
            ("FROM alpine\nUSER 0\n", True),
            ("FROM alpine\nUSER 0:0\n", True),
            ("FROM alpine\nUSER root:root\n", True),
            ("FROM alpine\nUSER appuser\n", False),
            ("FROM alpine\nUSER 1000:1000\n", False),
        ]:
            with self.subTest(df=df):
                a = self.codes(df)
                codes = [i["code"] for i in a["issues"]]
                self.assertEqual("RUN_AS_ROOT" in codes, flagged, a["issues"])

    def test_secret_detection(self):
        a = self.codes("FROM alpine\nARG API_KEY=hardcoded123\nUSER app\n")
        secrets = [i for i in a["issues"] if i["code"] == "SECRET_IN_ENV_OR_ARG"]
        self.assertEqual(len(secrets), 1)
        self.assertEqual(secrets[0]["stage_index"], 0)
        self.assertIn("API_KEY", secrets[0]["detail"])
        self.assertIn("hardcoded123", secrets[0]["detail"])

        a = self.codes(
            "FROM alpine\n"
            "ENV GITHUB_TOKEN=ghp_abcdef\n"
            "ARG db_password=p@ssw0rd\n"
            "ARG PRIVATE_KEY=-----BEGIN\n"
            "USER app\n"
        )
        secrets = [i for i in a["issues"] if i["code"] == "SECRET_IN_ENV_OR_ARG"]
        self.assertEqual(len(secrets), 3, secrets)

        # Case-insensitive key matching.
        a = self.codes("FROM alpine\narg api_key=lowercase-secret\nUSER app\n")
        self.assertTrue(
            any(i["code"] == "SECRET_IN_ENV_OR_ARG" for i in a["issues"])
        )

        # No default value / non-secret names are not flagged.
        a = self.codes(
            "FROM alpine\n"
            "ARG API_KEY\n"
            "ARG PY_VER=3.11\n"
            "ENV NORMAL=value\n"
            "USER app\n"
        )
        self.assertFalse(
            any(i["code"] == "SECRET_IN_ENV_OR_ARG" for i in a["issues"]),
            a["issues"],
        )

    def test_add_local_file_variants(self):
        bad = self.codes("FROM alpine\nADD local.txt /tmp/local.txt\nUSER app\n")
        add = [i for i in bad["issues"] if i["code"] == "ADD_FOR_LOCAL_FILE"]
        self.assertEqual(len(add), 1)
        self.assertIn("local.txt", add[0]["detail"])

        for clean_add in (
            "ADD https://example.com/file.txt /tmp/file.txt\n",
            "ADD http://example.com/app.tar.gz /tmp/app.tar.gz\n",
            "ADD app.tar /tmp/\n",
            "ADD app.tar.gz /tmp/\n",
            "ADD app.tgz /tmp/\n",
            "ADD app.tar.bz2 /tmp/\n",
            "ADD app.tar.xz /tmp/\n",
            "ADD --chown=app:app local.tar.gz /data/\n",
        ):
            df = "FROM alpine\n" + clean_add + "USER app\n"
            with self.subTest(add=clean_add):
                a = self.codes(df)
                self.assertFalse(
                    any(i["code"] == "ADD_FOR_LOCAL_FILE" for i in a["issues"]),
                    a["issues"],
                )

    def test_unused_stage_reachability(self):
        df = (
            "FROM alpine:3.19 AS unused\n"
            "RUN echo nope\n"
            "FROM ubuntu:22.04 AS builder\n"
            "RUN make\n"
            "FROM debian:bookworm AS final\n"
            "COPY --from=builder /out /app\n"
            "USER app\n"
        )
        a = self.codes(df)
        unused = [i for i in a["issues"] if i["code"] == "UNUSED_STAGE"]
        self.assertEqual(len(unused), 1)
        self.assertEqual(unused[0]["stage_index"], 0)
        self.assertIn("unused", unused[0]["detail"])

        # Referenced via FROM chain: no unused stage.
        df_chain = (
            "FROM alpine AS base\n"
            "RUN echo base\n"
            "FROM base AS builder\n"
            "RUN echo build\n"
            "FROM builder AS final\n"
            "USER app\n"
        )
        a = self.codes(df_chain)
        self.assertFalse(
            any(i["code"] == "UNUSED_STAGE" for i in a["issues"]), a["issues"]
        )

        # A chain not reachable from the final stage is all unused.
        df_transitive = (
            "FROM alpine AS a\n"
            "FROM a AS b\n"
            "FROM debian AS final\n"
            "USER app\n"
        )
        a = self.codes(df_transitive)
        unused_idx = sorted(
            i["stage_index"] for i in a["issues"] if i["code"] == "UNUSED_STAGE"
        )
        self.assertEqual(unused_idx, [0, 1])

    def test_apt_cache_rule(self):
        dirty = (
            "FROM ubuntu:22.04\n"
            "RUN apt-get update && apt-get install -y curl\n"
            "USER app\n"
        )
        a = self.codes(dirty)
        apt = [i for i in a["issues"] if i["code"] == "UNPINNED_APT_CACHE"]
        self.assertEqual(len(apt), 1)
        self.assertEqual(apt[0]["stage_index"], 0)

        clean = (
            "FROM ubuntu:22.04\n"
            "RUN apt-get update && apt-get install -y curl && "
            "rm -rf /var/lib/apt/lists/*\n"
            "USER app\n"
        )
        a = self.codes(clean)
        self.assertFalse(
            any(i["code"] == "UNPINNED_APT_CACHE" for i in a["issues"]),
            a["issues"],
        )

    def test_issue_dedup_and_sorted_order(self):
        df = (
            "FROM ubuntu:latest\n"
            "ARG API_KEY=x\n"
            "ADD a.txt /b\n"
            "RUN apt-get install -y x\n"
        )
        a = self.codes(df)
        codes = [i["code"] for i in a["issues"]]
        self.assertEqual(codes, sorted(codes))
        keys = [
            (i["code"], i["stage_index"], i["detail"]) for i in a["issues"]
        ]
        self.assertEqual(len(keys), len(set(keys)))


class TestFixturesEndToEnd(unittest.TestCase):
    def test_basic_fixture_file(self):
        payload = load_fixture("basic_dockerfile.json")
        results = run_operations(payload["operations"])
        parse_result, audit_result = results
        self.assertTrue(parse_result["ok"])
        self.assertEqual(parse_result["escape"], "\\")
        self.assertEqual(len(parse_result["stages"]), 1)
        self.assertTrue(audit_result["ok"])
        self.assertEqual(audit_result["issue_count"], 0)

    def test_strict_fixture_parse(self):
        payload = load_fixture("strict_dockerfile.json")
        parse_result = run_operations([payload["operations"][0]])[0]
        self.assertTrue(parse_result["ok"], parse_result)
        self.assertEqual(parse_result["escape"], "`")
        self.assertEqual(
            [s["alias"] for s in parse_result["stages"]], ["base", "final"]
        )

        base, final = parse_result["stages"]
        self.assertEqual(base["index"], 0)
        self.assertEqual(base["base_image"], "python:3.12-slim")
        self.assertEqual(
            base["env"], {"PRE_ARG": "unset", "POST_ARG": "3.12-slim"}
        )
        self.assertEqual(base["user"], "nonroot")

        run = [i for i in base["instructions"] if i["cmd"] == "RUN"]
        self.assertEqual(len(run), 1)
        self.assertEqual(run[0]["args"], "echo hello world")
        self.assertFalse(
            any(i["cmd"] == "WORLD" for i in base["instructions"])
        )

        # Final stage inherits ENV/USER from `base`.
        self.assertEqual(
            final["env"], {"PRE_ARG": "unset", "POST_ARG": "3.12-slim"}
        )
        self.assertEqual(final["user"], "nonroot")

        cmd = [i for i in final["instructions"] if i["cmd"] == "CMD"][0]
        self.assertTrue(cmd["exec_form"])
        self.assertEqual(cmd["args"], ["echo", "$POST_ARG"])

    def test_strict_fixture_audit(self):
        payload = load_fixture("strict_dockerfile.json")
        audit_result = run_operations([payload["operations"][1]])[0]
        self.assertFalse(audit_result["ok"])
        self.assertEqual(audit_result["error_code"], None)
        self.assertEqual(audit_result["stage_count"], 3)
        self.assertEqual(audit_result["issue_count"], 7)

        found = {
            (i["code"], i["stage_index"]): i["detail"]
            for i in audit_result["issues"]
        }
        expected = {
            ("ADD_FOR_LOCAL_FILE", 1),
            ("LATEST_TAG", 1),
            ("LATEST_TAG", 2),
            ("RUN_AS_ROOT", 2),
            ("SECRET_IN_ENV_OR_ARG", 1),
            ("UNPINNED_APT_CACHE", 1),
            ("UNUSED_STAGE", 0),
        }
        self.assertEqual(set(found), expected)
        self.assertIn("registry.local:5000/app", found[("LATEST_TAG", 2)])
        self.assertIn("ubuntu:latest", found[("LATEST_TAG", 1)])
        self.assertIn("0:0", found[("RUN_AS_ROOT", 2)])
        self.assertIn("hardcoded123", found[("SECRET_IN_ENV_OR_ARG", 1)])
        self.assertIn("local.txt", found[("ADD_FOR_LOCAL_FILE", 1)])
        self.assertIn(
            "/var/lib/apt/lists", found[("UNPINNED_APT_CACHE", 1)]
        )
        self.assertIn("unused", found[("UNUSED_STAGE", 0)])

        # Sorted by (code, stage_index, detail).
        keys = [
            (i["code"], i["stage_index"], i["detail"])
            for i in audit_result["issues"]
        ]
        self.assertEqual(keys, sorted(keys))


class TestCliContract(unittest.TestCase):
    def test_main_runs_fixtures_and_returns_zero(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = dockerfile_check.main(
                [
                    str(FIXTURES / "basic_dockerfile.json"),
                    str(FIXTURES / "strict_dockerfile.json"),
                ]
            )
        self.assertEqual(rc, 0)
        reports = json.loads(out.getvalue())
        self.assertEqual(
            [r["name"] for r in reports],
            ["basic_dockerfile", "strict_dockerfile"],
        )
        self.assertTrue(all(r["valid"] for r in reports))
        strict_audit = reports[1]["results"][1]
        self.assertEqual(strict_audit["issue_count"], 7)

    def test_main_no_args_returns_2(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = dockerfile_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("usage", err.getvalue())

    def test_main_invalid_payload_returns_1(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        ) as tmp:
            json.dump({"name": "broken"}, tmp)
            tmp_path = tmp.name
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = dockerfile_check.main([tmp_path])
            self.assertEqual(rc, 1)
            reports = json.loads(out.getvalue())
            self.assertEqual(len(reports), 1)
            self.assertFalse(reports[0]["valid"])
            self.assertIsNotNone(reports[0]["error"])
        finally:
            Path(tmp_path).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
