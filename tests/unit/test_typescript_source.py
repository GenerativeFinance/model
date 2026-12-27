from __future__ import annotations

from gefi_model.profiles.typescript.program import Program
from gefi_model.profiles.typescript.source import SourceFile, closing, mask


def test_mask_hides_comments_and_strings_without_moving_offsets() -> None:
    text = (
        "const a = \"// no\"; // role === 'admin'\n/* x\n */ const b = /[/\"]+/.test(a) ? `t ${a + '}'} u` : 1 / 2;\n"
    )
    code, bare = mask(text)
    assert len(code) == len(bare) == len(text)
    assert code.count("\n") == bare.count("\n") == text.count("\n")
    assert "admin" not in code
    assert '"// no"' in code
    assert "// no" not in bare
    assert "a + '" in bare  # code inside a template stays visible
    assert "1 / 2" in bare


def test_unclosed_input_ends_at_the_end_of_the_text() -> None:
    for text in ("'open", "`open ${a", "/* open", "f((("):
        code, bare = mask(text)
        assert len(code) == len(bare) == len(text)
    assert closing("f(((", 1) == 4


def test_finds_functions_arrows_methods_and_routes_with_lines() -> None:
    file = SourceFile(
        "a.ts",
        """function one(a: { b: number }) { return a; }
const two = async (x: string): Promise<void> => { await x; };
const three = (x) => x.id === 1;
class Box {
  async four(x: Map<string, number>): Promise<number> { if (x) { return 1; } return 2; }
}
app.post("/things/:id", async (c) => { return c.json({}); });
map.get("/not-a-route", 1);
""",
    )
    assert [(u.name, file.line(u.start)) for u in file.functions] == [("one", 1), ("two", 2), ("three", 3), ("four", 5)]
    assert file.functions[0].bare.endswith("return a; }")
    assert [(r.method, r.route, file.line(r.start)) for r in file.routes] == [("POST", "/things/:id", 7)]
    assert file.lines(3, 3).startswith("const three")


def test_a_worker_and_a_route_file_have_routes() -> None:
    worker = SourceFile("w.ts", 'if (request.method === "POST" && url.pathname === "/pay") {\n  pay();\n}\n')
    assert [(r.method, r.route) for r in worker.routes] == [("POST", "/pay")]
    text = "export async function POST(request) {\n  pay();\n}\n"
    page = SourceFile("apps/web/app/api/refunds/[id]/route.ts", text)
    assert [(r.method, r.route) for r in page.routes] == [("POST", "/api/refunds/:id")]


def test_a_return_type_in_braces_is_not_the_body() -> None:
    file = SourceFile("a.ts", "function f(e: E): { changed: boolean } | null {\n  return work(e);\n}\n")
    assert "work(e)" in file.functions[0].bare


def test_a_call_is_followed_to_its_own_class_and_no_further() -> None:
    text = """class Table {
  insert(row) { if (this.rows.has(row.id)) throw new Error("twice"); }
}
export class Ledger {
  private postings = new Table();
  add(row) { this.postings.insert(row); this.other.insert(row); }
}
"""
    program = Program((SourceFile("a.ts", text),))
    calls = [c for unit in program.functions["add"] for c in program.calls(unit) if c.name == "insert"]
    file = program.files[0]
    assert [program.target(call, file) is not None for call in calls] == [True, False]
    assert [u.name for u in program.reach(program.functions["add"][0])] == ["add", "insert"]
