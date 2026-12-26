import playbook
from test_package_review import pipeline


def test_title_brief_formats():
  assert playbook.select("Route to all destinations", ["out.ifc"], "MEP routing") == ["routing", "geometry"]
  assert playbook.select("Wind design\nUse a workbook", ["a.xlsx"])[0] == "structural"
  assert playbook.select("Read the request.") == []
  assert playbook.render([]) == ""


def test_optional_short_and_read_only(tmp_path, monkeypatch):
  p = pipeline(tmp_path, monkeypatch)
  p.session.task = {"title": "Cable sizing"}
  p.session.instruction = "Produce a spreadsheet, memo and thermal report."
  monkeypatch.setenv("PLE_PLAYBOOK", "0")
  assert not p.playbook_cards()
  monkeypatch.setenv("PLE_PLAYBOOK", "1")
  cards = p.playbook_cards()
  assert cards[0] == "electrical" and len(cards) == 2
  assert "Do not build" in playbook.render(cards, reader=True)
  assert len(playbook.render(cards)) < 650
