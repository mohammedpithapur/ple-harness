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


def _check(tmp_path, name, content, spec):
  import json, subprocess
  p = tmp_path / name
  if callable(content):
    content(p)
  else:
    p.write_text(content)
  out = subprocess.run([sys.executable, "-c", serve.WRITE_CHECK, str(p), json.dumps(spec)],
                       capture_output=True, text=True).stdout
  return out.split("CHECK ", 1)[1].strip()


def test_write_check(tmp_path):
  import openpyxl
  def wb(p):
    w = openpyxl.Workbook(); ws = w.active; ws.title = "front_sheet"
    ws.append(["parameter", "value"]); w.save(p)
  got = _check(tmp_path, "c.xlsx", wb, {"sheets": {"front_sheet": ["parameter", "value", "unit"], "cost_ledger": ["line"]}})
  assert "missing sheet 'cost_ledger'" in got and "lacks columns ['unit']" in got and "no data rows" in got
  assert _check(tmp_path, "a.csv", "a,b\n1,2\n", {"columns": ["a", "b"]}) == "OK"
  assert "no data rows" in _check(tmp_path, "b.csv", "a,b\n", {"columns": ["a", "b"]})
  assert "cannot be read back" in _check(tmp_path, "x.json", "{bad", {})
  assert "cannot be read back" in _check(tmp_path, "s.py", "def (:\n", {})
  assert "40 words" in _check(tmp_path, "n.md", "word " * 40, {"min_words": 200})


def test_check_reaches_the_model(tmp_path):
  import asyncio
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  agent = serve.Agent(FakeSession(str(tmp_path)))
  agent.expect = {"sched.csv": {"columns": ["id", "size"]}}
  out = asyncio.run(agent.run_tool("write_file", {"path": str(tmp_path / "sched.csv"), "content": "id\n"}))
  assert "[check sched.csv:" in out and "lacks columns ['size']" in out and "no data rows" in out
  out = asyncio.run(agent.run_tool("write_file", {"path": str(tmp_path / "other.txt"), "content": "x"}))
  assert "[check" not in out  # only deliverables are checked
  patch = f"*** Begin Patch\n*** Update File: {tmp_path / 'sched.csv'}\n@@\n-id\n+id,size\n+C1,4\n*** End Patch"
  out = asyncio.run(agent.run_tool("apply_patch", {"input": patch}))
  assert "[check sched.csv: OK]" in out


def test_placeholders_flagged(tmp_path):
  got = _check(tmp_path, "r.csv", "id,value\nH1,TBD\nH2,4.5\nH3,n/a\n", {"columns": ["id", "value"]})
  assert "2 placeholder" in got
  assert "placeholder" in _check(tmp_path, "d.md", "# Basis\nSoil resistivity: [insert value]\n", {})
  assert _check(tmp_path, "ok.md", "# Basis\nThe tabulated value governs.\n", {}) == "OK"


def test_formula_errors_flagged(tmp_path):
  import openpyxl
  def wb(p):
    w = openpyxl.Workbook(); ws = w.active; ws.title = "calc"
    ws.append(["a", "b", "ratio"]); ws.append([2, 0, "=A2/B2"]); ws.append([4, 2, "=A3/B3"]); w.save(p)
  got = _check(tmp_path, "f.xlsx", wb, {"sheets": {"calc": ["a", "b", "ratio"]}})
  assert "1 formula(s) recompute to an error" in got and "calc!C2" in got and "C3" not in got


def test_write_workbook_keeps_other_sheets(tmp_path):
  import asyncio, openpyxl
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  agent = serve.Agent(FakeSession(str(tmp_path)))
  path = str(tmp_path / "w.xlsx")
  asyncio.run(agent.run_tool("write_workbook", {"path": path, "sheets": {"Items": [["id"], [1]], "Register": [["req_id"], ["H1"]]}}))
  asyncio.run(agent.run_tool("write_workbook", {"path": path, "sheets": {"Items": [["id"], [1], [2]]}}))
  wb = openpyxl.load_workbook(path)
  assert wb.sheetnames == ["Items", "Register"] and wb["Register"]["A2"].value == "H1" and wb["Items"].max_row == 3


def test_key_pool_rotates():
  pool = serve.KeyPool(["k1", "k2", "k3"])
  seen = [pool.chat._client.api_key for _ in range(6)]
  assert sorted(set(seen)) == ["k1", "k2", "k3"] and seen[:3] == seen[3:]
  assert len(serve.KeyPool(["only"])) == 1


def test_soft_watchdog_nudges_pauses_and_resumes(tmp_path):
  import asyncio, os, sys
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  import serve
  deliv = tmp_path / "out.csv"; deliv.write_text("a\n")
  agent = serve.Agent(FakeSession(str(tmp_path)), system="s", user="u")
  agent.watch = [str(deliv)]
  async def go():
    outs = [await agent.run_tool("bash", {"command": "echo look"}) for _ in range(serve.WATCH_NUDGE)]
    assert "[watchdog]" in outs[-1] and "Reading is now paused" not in outs[-1]
    for _ in range(serve.WATCH_LOCK - serve.WATCH_NUDGE):
      last = await agent.run_tool("bash", {"command": "echo look"})
    assert agent.locked and "paused" in last
    blocked = await agent.run_tool("read_file", {"path": str(deliv)})
    assert blocked.startswith("error: reading is paused")
    # a script that writes is never blocked, and a changed deliverable resumes reading
    await agent.run_tool("bash", {"command": f"printf 'a,b\\n1,2\\n' > {deliv}"})
    for _ in range(5):
      await agent.run_tool("bash", {"command": "echo look"})
    assert not agent.locked
  asyncio.run(go())


def test_pokayoke_refuses_stray_output_files(tmp_path):
  import asyncio, os, sys
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  import serve
  out = tmp_path / "proj" / "output"; out.mkdir(parents=True)
  agent = serve.Agent(FakeSession(str(tmp_path)), system="s", user="u")
  agent.outputs = {str(out / "calc.csv")}
  async def go():
    bad = await agent.run_tool("write_file", {"path": str(out / "scratch.py"), "content": "x"})
    ok = await agent.run_tool("write_file", {"path": str(out / "calc.csv"), "content": "a\n"})
    work = await agent.run_tool("write_file", {"path": str(tmp_path / "work" / "s.py"), "content": "x"})
    return bad, ok, work
  bad, ok, work = asyncio.run(go())
  assert bad.startswith("error:") and "calc.csv" in bad
  assert not ok.startswith("error") and not work.startswith("error")
  assert not (out / "scratch.py").exists()


def test_pokayoke_allows_same_name_and_folder_deliverables(tmp_path):
  import asyncio, os, sys
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  import serve
  out = tmp_path / "output"; (out / "figs").mkdir(parents=True)
  agent = serve.Agent(FakeSession(str(tmp_path)), system="s", user="u")
  agent.outputs = {"/other/root/output/calc.csv", str(out / "figs")}
  r1 = asyncio.run(agent.run_tool("write_file", {"path": str(out / "calc.csv"), "content": "a\n"}))
  r2 = asyncio.run(agent.run_tool("write_file", {"path": str(out / "figs" / "f1.svg"), "content": "<svg/>"}))
  assert not r1.startswith("error") and not r2.startswith("error")


def test_view_image_attaches_one_image_then_placeholders(tmp_path):
  import asyncio, os, sys, shutil
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  import serve, drawkit
  os.makedirs("/tmp/ple_work", exist_ok=True)
  shutil.copy(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "drawkit.py"), "/tmp/ple_work/drawkit.py")
  w, h = 400, 300
  rgb = bytes(255 if (x // 50 + y // 50) % 2 else 0 for y in range(h) for x in range(w) for _ in range(3))
  png = tmp_path / "plan.png"; png.write_bytes(drawkit.thumb(w, h, rgb, (0, 0, w, h), 10000))
  agent = serve.Agent(FakeSession(str(tmp_path)), system="s", user="u")
  r = asyncio.run(agent.view_image(str(png), box=[0, 0, 200, 150], max_side=400))
  assert r.startswith("ok:") and len(agent.images) == 1
  agent.attach_images()
  msg = agent.messages[-1]
  assert msg["role"] == "user" and any(p.get("type") == "image_url" and p["image_url"]["url"].startswith("data:image/png;base64,iVBOR") for p in msg["content"])
  asyncio.run(agent.view_image(str(png))); agent.attach_images()
  assert isinstance(agent.messages[-2]["content"], str) and "no longer attached" in agent.messages[-2]["content"]


def test_second_empty_turn_compacts(tmp_path):
  import asyncio, os, sys
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  import serve
  agent = serve.Agent(FakeSession(str(tmp_path)), system="s", user="u")
  replies = []
  for text in ("", "", "all done"):
    r = serve.Reply(); r.text, r.finish = text, "stop"; replies.append(r)
  async def complete(*a, **k):
    return replies.pop(0)
  compacted = []
  async def compact(force=False):
    compacted.append(force); return True
  agent.complete, agent.compact = complete, compact
  out = asyncio.run(agent.run())
  assert compacted == [False] and "all done" in out


def test_output_limit_stall_recovers(tmp_path):
  import asyncio, os, sys
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  import serve
  agent = serve.Agent(FakeSession(str(tmp_path)), system="s", user="u")
  agent.effort = {"reasoning_effort": "max"}
  seen = []
  replies = []
  for i in range(3):
    r = serve.Reply(); r.text, r.finish, r.reasoning = "", "length", f"thinking {i} " * 50; replies.append(r)
  call = serve.Reply(); call.text, call.finish = "", "tool_calls"
  call.calls = {"c1": {"id": "c1", "name": "bash", "arguments": '{"command": "true"}', "extra": {},
                       "function_extra": {}}}
  done = serve.Reply(); done.text, done.finish = "all done", "stop"
  replies += [call, done]
  async def complete(*a, **k):
    seen.append(dict(agent.effort))
    return replies.pop(0)
  async def run_tool(name, args):
    return "ok"
  agent.complete, agent.run_tool = complete, run_tool
  out = asyncio.run(agent.run())
  assert "all done" in out
  assert [e["reasoning_effort"] for e in seen] == ["max", "high", "medium", "low", "max"]
  notes = [m["content"] for m in agent.messages if m["role"] == "assistant" and "reasoning so far" in str(m.get("content"))]
  assert len(notes) == 3 and "thinking 2" in notes[-1]
