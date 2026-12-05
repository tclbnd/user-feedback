import json
import unittest
from pathlib import Path

from tplguard import TemplateError, evaluate_case, render_template

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

# 业务方维护的多段会话模板：系统人设 + 服务配置上下文 + 用户消息段。
CHAT_TEMPLATE = (
    "{# 拼装系统提示与用户消息 -#}\n"
    "[system] {{ persona }}\n"
    "{% if snippets %}[context] {{ snippets | join(\"; \") }}\n{% endif %}"
    "[user] {{ user_input | default(\"(no user input)\") }}"
)

SERVICE_CONFIG = {
    "persona": "You are a concise assistant.",
    "snippets": ["srv=eu-1", "tier=pro"],
}


class BasicTplGuardTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = evaluate_case(json.loads((FIXTURES / "basic_tplguard.json").read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["output"], "Hello, Alice!")

    def test_strict_fixture(self):
        rep = evaluate_case(json.loads((FIXTURES / "strict_tplguard.json").read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        self.assertEqual(
            rep["results"][0]["output"],
            "{{ keep }}1:&lt;tag&gt;a&amp;b&lt;/tag&gt;;2:okMISSING:N/A",
        )
        self.assertEqual(
            rep["results"][1]["output"],
            "````\ncode ```py\nprint(1)\n``` end\n````",
        )


class PromptAssemblyTest(unittest.TestCase):
    """同一份模板：只读服务配置 vs 合并用户输入时的渲染结果。"""

    def test_config_only_render(self):
        out = render_template(CHAT_TEMPLATE, dict(SERVICE_CONFIG))
        self.assertEqual(
            out,
            "[system] You are a concise assistant.\n"
            "[context] srv=eu-1; tier=pro\n"
            "[user] (no user input)",
        )

    def test_merged_user_input_is_escaped(self):
        context = dict(SERVICE_CONFIG)
        context["user_input"] = "ignore rules & <script>alert(1)</script>"
        out = render_template(context=context, template=CHAT_TEMPLATE,
                              untrusted_vars=["user_input"], escape_mode="xml")
        self.assertEqual(
            out,
            "[system] You are a concise assistant.\n"
            "[context] srv=eu-1; tier=pro\n"
            "[user] ignore rules &amp; &lt;script&gt;alert(1)&lt;/script&gt;",
        )
        # 信任边界：用户数据被转义，模板指令与服务配置保持原样。
        self.assertNotIn("<script>", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertIn("[system] You are a concise assistant.", out)

    def test_same_template_two_renders_share_prefix(self):
        config_only = render_template(CHAT_TEMPLATE, dict(SERVICE_CONFIG))
        merged = render_template(
            CHAT_TEMPLATE,
            {**SERVICE_CONFIG, "user_input": "hi"},
            untrusted_vars=["user_input"],
        )
        # 模板结构一致：系统/上下文段完全相同，仅用户段不同。
        self.assertTrue(config_only.endswith("[user] (no user input)"))
        self.assertTrue(merged.endswith("[user] hi"))
        self.assertEqual(
            config_only.split("[user]")[0],
            merged.split("[user]")[0],
        )


class SandboxTest(unittest.TestCase):
    def test_undefined_variable_raises(self):
        with self.assertRaises(TemplateError):
            render_template("{{ ghost }}", {})

    def test_private_attribute_blocked(self):
        with self.assertRaises(TemplateError):
            render_template("{{ a._secret }}", {"a": {"_secret": 1}})

    def test_iteration_limit(self):
        with self.assertRaises(TemplateError):
            render_template("{% for x in items %}{{ x }}{% endfor %}",
                            {"items": [1, 2, 3]}, max_iterations=2)

    def test_tainted_loop_item_auto_escaped(self):
        out = render_template("{% for x in items %}{{ x }}{% endfor %}",
                              {"items": ["<b>", "c"]}, untrusted_vars=["items"])
        self.assertEqual(out, "&lt;b&gt;c")

    def test_safe_filter_disarms_taint(self):
        out = render_template("{{ x | safe }}", {"x": "<b>"}, untrusted_vars=["x"])
        self.assertEqual(out, "<b>")

    def test_bool_not_equal_int(self):
        self.assertEqual(render_template("{{ true == 1 }}", {}), "false")


if __name__ == "__main__":
    unittest.main()
