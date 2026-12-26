"""Exercise the native IFC collision path independently of box fallback."""

import json
import os
import subprocess
import sys

import ifcopenshell
import ifcopenshell.api as api
import numpy as np

os.environ.setdefault("MODEL_NAME", "claude-opus-5-5")
import harness
from test_pipeline import _ifc_with_boxes


def test_native_clash_returns_unique_global_ids(tmp_path):
  path = str(tmp_path / "crossing.ifc")
  _ifc_with_boxes(path, [
      ("IfcWall", "W", 0, 0, 0, 5, .2, 3),
      ("IfcCableCarrierSegment", "T", 2, -.5, 1, .3, 1.2, .1),
  ])
  ids = sorted(e.GlobalId for e in ifcopenshell.open(path).by_type("IfcElement"))
  ns = {"__name__": "test_clash"}
  exec(harness.CLASH, ns)
  result = tmp_path / "pairs.json"
  ns["bvh"](path, str(result))
  assert json.loads(result.read_text()) == [ids]


def test_native_clash_distinguishes_parallel_diagonals(tmp_path):
  # All three world bounding boxes overlap. Only A and C share material.
  path = str(tmp_path / "diagonals.ifc")
  _ifc_with_boxes(path, [("IfcWall", name, 0, 0, 0, 5, .2, 3) for name in "ABC"])
  model = ifcopenshell.open(path)
  s = np.sqrt(.5)
  for wall in model.by_type("IfcWall"):
    d = {"A": 0, "B": 1, "C": .1}[wall.Name]
    matrix = np.array([[s, -s, 0, -d*s], [s, s, 0, d*s], [0, 0, 1, 0], [0, 0, 0, 1]])
    if wall.Name == "C":
      matrix[:3, 3] += [.2, .2, .1]  # Avoid coplanar end and top faces.
    api.run("geometry.edit_object_placement", model, product=wall, matrix=matrix)
  model.write(path)
  script = tmp_path / "clash.py"
  script.write_text(harness.CLASH)
  proc = subprocess.run([sys.executable, str(script), str(tmp_path), "30"],
                        capture_output=True, text=True, check=True, timeout=50)
  assert "CLASHNOTE" not in proc.stdout, proc.stderr
  assert "1 hard clashes" in proc.stdout and "A x C" in proc.stdout, proc.stdout
