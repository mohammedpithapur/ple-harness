"""gpt-oss built-in tool names: apply_patch, python, container.exec."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("MODEL_NAME", "claude-opus-5-5")
import serve  # noqa: E402


def test_aliases():
  assert serve.tool_alias("container.exec", {"cmd": ["ls", "-la"]}) == ("bash", {"command": "ls -la"})
  name, args = serve.tool_alias("python", {"code": "print(1)"})
  assert name == "bash" and "print(1)" in args["command"]
  assert serve.tool_alias("functions.write_file", {"path": "a"}) == ("write_file", {"path": "a"})
  assert serve.tool_alias("mystery", {}) == ("mystery", {})


def test_patch_update_add_delete():
  patch = """*** Begin Patch
*** Update File: a.md
@@ section
 keep 1
-old line
+new line
 keep 2
*** Add File: b.csv
+x,y
+1,2
*** Delete File: c.txt
*** End Patch"""
  ops = serve.parse_patch(patch)
  assert [o["kind"] for o in ops] == ["update", "add", "delete"]
  assert ops[1]["content"] == "x,y\n1,2\n"
  body = "top\nkeep 1\nold line\nkeep 2\nend\n"
  assert serve.apply_hunks(body, ops[0]["hunks"]) == "top\nkeep 1\nnew line\nkeep 2\nend\n"


def test_patch_trailing_whitespace_and_errors():
  ops = serve.parse_patch("*** Begin Patch\n*** Update File: f\n@@\n a  \n-b\n+B\n*** End Patch")
  assert serve.apply_hunks("a\nb\n", ops[0]["hunks"]) == "a\nB\n"
  try:
    serve.apply_hunks("zzz\n", ops[0]["hunks"])
    assert False
  except ValueError as exc:
    assert "not found" in str(exc)
  try:
    serve.parse_patch("no patch here")
    assert False
  except ValueError:
    pass
