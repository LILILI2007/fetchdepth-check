import unittest

from tests.helpers import SRC  # noqa: F401  (ensures src/ is importable)
from fetchdepth_check.yaml_lite import YamlError, is_false_literal, parse


class TestMappings(unittest.TestCase):
    def test_nested_mapping_and_line_numbers(self):
        doc = parse("name: CI\non:\n  push:\n    branches: [main]\njobs:\n  build:\n    runs-on: ubuntu-latest\n")
        self.assertEqual(doc.kind, "map")
        self.assertEqual(doc.get_str("name"), "CI")
        self.assertEqual(doc.line_of("name"), 1)
        self.assertEqual(doc.line_of("jobs"), 5)
        push = doc.get("on").get("push")
        self.assertEqual(push.kind, "map")
        self.assertEqual(push.line_of("branches"), 4)
        self.assertEqual([n.as_str() for n in push.get("branches").seq()], ["main"])
        jobs = doc.get("jobs")
        self.assertEqual(jobs.line_of("build"), 6)
        self.assertEqual(jobs.get("build").get_str("runs-on"), "ubuntu-latest")

    def test_empty_value_is_null(self):
        doc = parse("a:\nb: 1\n")
        self.assertTrue(doc.get("a").is_null())
        self.assertEqual(doc.get_str("b"), "1")

    def test_blank_and_comment_lines_are_skipped(self):
        doc = parse("# header\n\na: 1 # trailing\n# middle\nb: 2\n")
        self.assertEqual(doc.get_str("a"), "1")
        self.assertEqual(doc.get_str("b"), "2")
        self.assertEqual(doc.line_of("b"), 5)

    def test_plain_scalar_with_colon_inside(self):
        doc = parse("run: echo a:b\nurl: https://example.com/x\nmsg: 'x: y'\n")
        self.assertEqual(doc.get_str("run"), "echo a:b")
        self.assertEqual(doc.get_str("url"), "https://example.com/x")
        self.assertEqual(doc.get_str("msg"), "x: y")

    def test_plain_scalar_with_hash_without_space_is_kept(self):
        doc = parse("a: foo#bar\nb: foo # comment\n")
        self.assertEqual(doc.get_str("a"), "foo#bar")
        self.assertEqual(doc.get_str("b"), "foo")

    def test_document_markers(self):
        doc = parse("---\na: 1\n...\n")
        self.assertEqual(doc.get_str("a"), "1")

    def test_crlf_input(self):
        doc = parse("a: 1\r\nb:\r\n  c: 2\r\n")
        self.assertEqual(doc.get("b").get_str("c"), "2")

    def test_empty_document(self):
        doc = parse("")
        self.assertEqual(doc.kind, "map")
        self.assertEqual(doc.keys(), [])


class TestSequences(unittest.TestCase):
    WORKFLOW = (
        "jobs:\n"
        "  build:\n"
        "    steps:\n"
        "      - uses: actions/checkout@v7\n"
        "        with:\n"
        "          fetch-depth: 0\n"
        "      - name: Describe\n"
        "        run: git describe --tags\n"
        "      - run: echo done\n"
    )

    def test_sequence_of_maps_with_inline_first_key(self):
        doc = parse(self.WORKFLOW)
        steps = doc.get("jobs").get("build").get("steps").seq()
        self.assertEqual(len(steps), 3)
        self.assertEqual(steps[0].line, 4)
        self.assertEqual(steps[0].get_str("uses"), "actions/checkout@v7")
        self.assertEqual(steps[0].get("with").get_str("fetch-depth"), "0")
        self.assertEqual(steps[0].get("with").line_of("fetch-depth"), 6)
        self.assertEqual(steps[1].line, 7)
        self.assertEqual(steps[1].get_str("name"), "Describe")
        self.assertEqual(steps[1].get_str("run"), "git describe --tags")
        self.assertEqual(steps[2].line, 9)
        self.assertEqual(steps[2].get_str("run"), "echo done")

    def test_sequence_at_same_indent_as_key(self):
        doc = parse("steps:\n- uses: actions/checkout@v7\n  with:\n    fetch-depth: 0\n- run: echo hi\n")
        steps = doc.get("steps").seq()
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0].get_str("uses"), "actions/checkout@v7")
        self.assertEqual(steps[0].get("with").get_str("fetch-depth"), "0")
        self.assertEqual(steps[1].get_str("run"), "echo hi")
        self.assertEqual(steps[1].line, 5)

    def test_scalar_sequence_items(self):
        doc = parse("branches:\n  - main\n  - 'release/*'\n  - \"v1\"\n")
        vals = [n.as_str() for n in doc.get("branches").seq()]
        self.assertEqual(vals, ["main", "release/*", "v1"])

    def test_nested_sequence_of_sequences(self):
        doc = parse("m:\n  - [a, b]\n  - [c]\n")
        items = doc.get("m").seq()
        self.assertEqual([[x.as_str() for x in i.seq()] for i in items], [["a", "b"], ["c"]])

    def test_sequence_with_nested_block_under_dash(self):
        doc = parse("matrix:\n  - name: a\n    v: 1\n  -\n    name: b\n")
        items = doc.get("matrix").seq()
        self.assertEqual(items[0].get_str("name"), "a")
        self.assertEqual(items[1].get_str("name"), "b")


class TestBlockScalars(unittest.TestCase):
    def test_literal_block_keeps_lines_and_hashes(self):
        doc = parse("run: |\n  # not a yaml comment\n  git describe --tags\n\n  echo done\nnext: 1\n")
        self.assertEqual(doc.get_str("run"), "# not a yaml comment\ngit describe --tags\n\necho done\n")
        self.assertEqual(doc.get_str("next"), "1")

    def test_literal_strip_chomping(self):
        doc = parse("run: |-\n  a\n  b\n\nnext: 2\n")
        self.assertEqual(doc.get_str("run"), "a\nb")
        self.assertEqual(doc.get_str("next"), "2")

    def test_literal_keep_chomping(self):
        doc = parse("run: |+\n  a\n\n\nnext: 2\n")
        self.assertEqual(doc.get_str("run"), "a\n\n\n")

    def test_folded_block_joins_lines(self):
        doc = parse("run: >\n  git log --oneline\n  | wc -l\n\n  echo done\nnext: 1\n")
        self.assertEqual(doc.get_str("run"), "git log --oneline | wc -l\necho done\n")

    def test_folded_strip(self):
        doc = parse("run: >-\n  a\n  b\nnext: 1\n")
        self.assertEqual(doc.get_str("run"), "a b")

    def test_block_scalar_as_sequence_item(self):
        doc = parse("steps:\n  - run: |\n      git describe\n      git log -1\n  - run: echo ok\n")
        steps = doc.get("steps").seq()
        self.assertEqual(steps[0].get_str("run"), "git describe\ngit log -1\n")
        self.assertEqual(steps[1].get_str("run"), "echo ok")

    def test_block_scalar_with_explicit_indent(self):
        doc = parse("run: |2\n    indented\n  base\nnext: 1\n")
        self.assertEqual(doc.get_str("run"), "  indented\nbase\n")
        self.assertEqual(doc.get_str("next"), "1")


class TestQuotedAndFlow(unittest.TestCase):
    def test_single_quoted_with_escaped_quote(self):
        doc = parse("a: 'it''s ok' # comment\n")
        self.assertEqual(doc.get_str("a"), "it's ok")

    def test_double_quoted_escapes(self):
        doc = parse('a: "line1\\nline2 \\"q\\" \\$HOME \\\\"\n')
        self.assertEqual(doc.get_str("a"), 'line1\nline2 "q" \\$HOME \\')

    def test_double_quoted_unicode_escape(self):
        doc = parse('a: "\\u00e9\\x41"\n')
        self.assertEqual(doc.get_str("a"), "éA")

    def test_quoted_value_followed_by_comment(self):
        doc = parse('a: "x" # note\nb: \'y\' # note\n')
        self.assertEqual(doc.get_str("a"), "x")
        self.assertEqual(doc.get_str("b"), "y")

    def test_quoted_key(self):
        doc = parse('"on": push\n\'a b\': 1\n')
        self.assertEqual(doc.keys(), ["on", "a b"])

    def test_flow_sequence(self):
        doc = parse('on: [push, pull_request, "a, b"]\n')
        self.assertEqual([n.as_str() for n in doc.get("on").seq()], ["push", "pull_request", "a, b"])

    def test_flow_mapping(self):
        doc = parse("with: {fetch-depth: 0, fetch-tags: true}\n")
        w = doc.get("with")
        self.assertEqual(w.get_str("fetch-depth"), "0")
        self.assertEqual(w.get_str("fetch-tags"), "true")

    def test_empty_flow_collections(self):
        doc = parse("a: []\nb: {}\n")
        self.assertEqual(doc.get("a").seq(), [])
        self.assertEqual(doc.get("b").keys(), [])

    def test_quoted_scalar_sequence_item(self):
        doc = parse('x:\n  - "quoted: item"\n  - plain item\n')
        self.assertEqual([n.as_str() for n in doc.get("x").seq()], ["quoted: item", "plain item"])


class TestMultilinePlain(unittest.TestCase):
    def test_condition_folded_over_two_lines(self):
        doc = parse(
            "steps:\n"
            "  - name: Multi\n"
            "    if: github.event_name == 'push' &&\n"
            "      github.ref == 'refs/heads/main'\n"
            "    run: echo hi\n"
        )
        step = doc.get("steps").seq()[0]
        self.assertEqual(step.get_str("if"), "github.event_name == 'push' && github.ref == 'refs/heads/main'")
        self.assertEqual(step.get_str("run"), "echo hi")

    def test_plain_sequence_item_continuation(self):
        doc = parse("x:\n  - long item\n    continues here\n  - second\n")
        self.assertEqual([n.as_str() for n in doc.get("x").seq()], ["long item continues here", "second"])


class TestErrors(unittest.TestCase):
    def test_anchor_value_rejected(self):
        with self.assertRaises(YamlError) as ctx:
            parse("x-common: &common\n  runs-on: ubuntu-latest\n")
        self.assertIn("anchors", ctx.exception.message)
        self.assertEqual(ctx.exception.line, 1)

    def test_alias_value_rejected(self):
        with self.assertRaises(YamlError) as ctx:
            parse("a: 1\nb: *a\n")
        self.assertEqual(ctx.exception.line, 2)

    def test_alias_sequence_item_rejected(self):
        with self.assertRaises(YamlError) as ctx:
            parse("x:\n  - *a\n")
        self.assertEqual(ctx.exception.line, 2)

    def test_tag_rejected(self):
        with self.assertRaises(YamlError):
            parse("a: !!str 1\n")

    def test_tab_indentation_rejected(self):
        with self.assertRaises(YamlError) as ctx:
            parse("a:\n\tb: 1\n")
        self.assertEqual(ctx.exception.line, 2)

    def test_duplicate_key_rejected(self):
        with self.assertRaises(YamlError) as ctx:
            parse("a: 1\na: 2\n")
        self.assertIn("duplicate key", ctx.exception.message)
        self.assertEqual(ctx.exception.line, 2)

    def test_unterminated_quoted_scalar_rejected(self):
        with self.assertRaises(YamlError):
            parse('a: "open\n')

    def test_multiline_quoted_rejected(self):
        with self.assertRaises(YamlError) as ctx:
            parse('a: "open\n  close"\n')
        self.assertEqual(ctx.exception.line, 1)

    def test_bad_indentation_rejected(self):
        with self.assertRaises(YamlError):
            parse("a:\n    b: 1\n  c: 2\n")

    def test_line_without_colon_rejected(self):
        with self.assertRaises(YamlError):
            parse("a: 1\njust text\n")

    def test_unterminated_flow_rejected(self):
        with self.assertRaises(YamlError):
            parse("a: [1, 2\n")


class TestFalseLiteral(unittest.TestCase):
    def test_literals(self):
        self.assertTrue(is_false_literal("false"))
        self.assertTrue(is_false_literal("False"))
        self.assertTrue(is_false_literal("${{ false }}"))
        self.assertTrue(is_false_literal("0"))
        self.assertFalse(is_false_literal("true"))
        self.assertFalse(is_false_literal("github.event_name == 'push'"))
        self.assertFalse(is_false_literal("false == true"))
        self.assertFalse(is_false_literal(""))


if __name__ == "__main__":
    unittest.main()
