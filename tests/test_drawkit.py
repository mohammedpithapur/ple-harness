"""drawkit on synthetic drawings: every PNG type it claims, shapes, lines, text chunks."""
import json
import os
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import drawkit  # noqa: E402

W, H = 120, 80
WHITE, GRAY, BLUE, RED = (255, 255, 255), (128, 128, 128), (31, 119, 180), (214, 39, 40)


def canvas():
  px = [[WHITE] * W for _ in range(H)]
  for k in range(4):  # four filled 10x20 "racks"
    for y in range(10, 30):
      for x in range(10 + k * 15, 20 + k * 15):
        px[y][x] = GRAY
  for y in (50, 51):  # a 2 px thick blue line, x 5..104
    for x in range(5, 105):
      px[y][x] = BLUE
  for x in range(80, 111):  # red outline 80..110 x 5..35
    px[5][x] = px[35][x] = RED
  for y in range(5, 36):
    px[y][80] = px[y][110] = RED
  return px


def chunk(kind, body):
  c = kind.encode() + body
  return struct.pack(">I", len(body)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)


def paeth(a, b, c):
  p = a + b - c
  pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
  return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def encode(px, ctype, filters=(0, 1, 2, 3, 4), depth=8, text=None):
  palette = None
  if ctype == 3:
    colors = sorted({c for row in px for c in row})
    palette = {c: i for i, c in enumerate(colors)}
  rows = []
  for row in px:
    if ctype == 2:
      rows.append(bytes(v for c in row for v in c))
    elif ctype == 6:
      rows.append(bytes(v for c in row for v in (*c, 255)))
    elif ctype == 0:
      rows.append(bytes((sum(c) // 3) for c in row))
    elif ctype == 3:
      idx = [palette[c] for c in row]
      bits = "".join(format(i, f"0{depth}b") for i in idx)
      bits += "0" * (-len(bits) % 8)
      rows.append(bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)))
  bpp = {2: 3, 6: 4, 0: 1, 3: 1}[ctype]
  raw, prev = bytearray(), bytes(len(rows[0]))
  for n, line in enumerate(rows):
    f = filters[n % len(filters)]
    out = bytearray()
    for i, v in enumerate(line):
      a = line[i - bpp] if i >= bpp else 0
      b = prev[i]
      c = prev[i - bpp] if i >= bpp else 0
      pred = [0, a, b, (a + b) // 2, paeth(a, b, c)][f]
      out.append((v - pred) & 255)
    raw += bytes([f]) + out
    prev = line
  png = b"\x89PNG\r\n\x1a\n" + chunk("IHDR", struct.pack(">IIBBBBB", W, H, depth, ctype, 0, 0, 0))
  if palette:
    png += chunk("PLTE", b"".join(bytes(c) for c in sorted(palette, key=palette.get)))
  if text:
    png += chunk("tEXt", text[0].encode() + b"\0" + text[1].encode())
  png += chunk("IDAT", zlib.compress(bytes(raw))) + chunk("IEND", b"")
  return png


def write(png):
  d = tempfile.mkdtemp()
  p = os.path.join(d, "sheet.png")
  open(p, "wb").write(png)
  return p


def run(*args):
  out = subprocess.run([sys.executable, os.path.join(HERE, "drawkit.py"), *args],
                       capture_output=True, text=True, check=True).stdout
  return [json.loads(l) for l in out.splitlines() if l.startswith("{")], out


def test_decodes_every_supported_type_identically():
  ref = canvas()
  for ctype, depth in ((2, 8), (6, 8), (3, 8), (3, 4), (3, 2)):
    w, h, rgb = drawkit._decode(write(encode(ref, ctype, depth=depth)))
    assert (w, h) == (W, H)
    for y, x in ((0, 0), (15, 12), (50, 60), (5, 90), (20, 95)):
      i = (y * W + x) * 3
      assert tuple(rgb[i:i + 3]) == ref[y][x], (ctype, depth, x, y)


def test_shapes_lines_info_and_ascii():
  path = write(encode(canvas(), 6, text=("Title", "LEVEL 1 PLAN scale 1:50")))
  rows, _ = run("info", path)
  assert rows[0]["width"] == W and any(r.get("value", "").startswith("LEVEL 1") for r in rows)
  rows, _ = run("shapes", path, "--color", "808080")
  assert rows[0]["shapes"] == 4 and rows[0]["kinds"] == {"filled_rect": 4}
  assert {(r["w"], r["h"]) for r in rows[1:]} == {(10, 20)}
  rows, _ = run("shapes", path, "--color", "d62728")
  assert rows[0]["kinds"] == {"outline": 1} and (rows[1]["w"], rows[1]["h"]) == (31, 31)
  rows, _ = run("lines", path, "--color", "1f77b4", "--minlen", "50")
  assert rows[1]["dir"] == "h" and rows[1]["length_px"] == 100 and rows[1]["thickness_px"] == 2
  rows, _ = run("colors", path)
  assert rows[0]["color"] == "ffffff"
  _, text = run("ascii", path, "--width", "60", "--color", "808080", "--color", "1f77b4")
  assert "A=#808080" in text and "A" in text.splitlines()[3] and "B" in text


def test_antialiased_line_shows_in_ascii_and_merges():
  px = canvas()
  for x in range(0, W):  # a 1 px dark line with lighter fringes, like matplotlib
    px[70][x] = (17, 17, 17)
    px[69][x] = (215, 215, 215)
    px[71][x] = (230, 230, 230)
  path = write(encode(px, 2))
  _, text = run("ascii", path, "--width", "30")
  art = text.splitlines()[1:]
  assert any(set(line.strip()) - {" "} and len(line.strip()) >= 25 for line in art[-6:]), text
  rows, _ = run("colors", path, "--merge", "50")
  colours = [r["color"] for r in rows]
  assert "d7d7d7" not in colours and "e6e6e6" not in colours  # pale fringes fold into white
