#!/usr/bin/env python3
"""drawkit: read raster drawings (PNG) as text, with the Python standard library only.

Generated engineering drawings use flat colours, straight lines and one font, so
most of their content can be recovered as geometry: which colours are present,
where each shape of a colour is, and which long horizontal/vertical lines exist.

  python3 drawkit.py info   FILE.png               size, type, embedded text chunks, top colours
  python3 drawkit.py colors FILE.png [--top N]     every colour with its pixel count and extent
  python3 drawkit.py shapes FILE.png --color HEX [--tol T] [--min N] [--box x0 y0 x1 y1]
                                                   connected shapes of one colour: bbox, size, kind
  python3 drawkit.py lines  FILE.png --color HEX [--tol T] [--minlen L] [--box ...]
                                                   horizontal and vertical line segments of one colour
  python3 drawkit.py ascii  FILE.png [--box x0 y0 x1 y1] [--width W] [--color HEX ...]
                                                   a small text picture of the drawing or a region
  python3 drawkit.py pixel  FILE.png X Y           the colour at one pixel

Anti-aliased drawings (matplotlib, CAD exports) have hundreds of shades: use
`colors --merge 40` to see the real palette, and a larger --tol (40-80) for dark
line work in `shapes`/`lines`; keep --tol small for pale fills next to white.

Coordinates are pixels, origin top-left, x right, y down. Convert to real units
with a known dimension or the scale bar: metres_per_px = known_m / measured_px.
From Python (faster for many shapes): sys.path.insert(0, "/tmp/ple_work"); import drawkit;
w, h, rgb = drawkit.load(path) (rgb: bytes, 3 per pixel, row-major);
px = drawkit.mask(w, h, rgb, ["111111"], tol, (x0, y0, x1, y1)) (set of y*w+x);
drawkit.components(px, w, min_px) -> [(x0, y0, x1, y1, pixels)];
drawkit.segments(px, w, minlen) -> [{"dir", "x0", "y0", "x1", "y1", "length_px", "thickness_px"}].

Output is JSON lines where useful, so other scripts can read it. Decoded images
are cached next to this file (in .drawkit_cache/) to make repeated calls fast.
"""
import argparse
import hashlib
import json
import os
import struct
import sys
import zlib
from collections import Counter, deque

CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".drawkit_cache")


# ---------------------------------------------------------------- PNG decoding

def _chunks(data):
  if data[:8] != b"\x89PNG\r\n\x1a\n":
    raise ValueError("not a PNG file")
  pos = 8
  while pos + 8 <= len(data):
    length, kind = struct.unpack(">I4s", data[pos:pos + 8])
    yield kind.decode("latin-1"), data[pos + 8:pos + 8 + length]
    pos += 12 + length


def text_chunks(path):
  """tEXt / zTXt / iTXt chunks: generators sometimes store titles or data here."""
  out = []
  for kind, body in _chunks(open(path, "rb").read()):
    try:
      if kind == "tEXt":
        k, _, v = body.partition(b"\0")
        out.append((k.decode("latin-1"), v.decode("latin-1")))
      elif kind == "zTXt":
        k, _, v = body.partition(b"\0")
        out.append((k.decode("latin-1"), zlib.decompress(v[1:]).decode("latin-1")))
      elif kind == "iTXt":
        k, _, rest = body.partition(b"\0")
        flag, _method = rest[0], rest[1]
        rest = rest[2:]
        _lang, _, rest = rest.partition(b"\0")
        _tkey, _, v = rest.partition(b"\0")
        v = zlib.decompress(v) if flag else v
        out.append((k.decode("latin-1"), v.decode("utf-8", "replace")))
    except Exception as exc:  # keep going on a damaged chunk
      out.append((kind, f"(unreadable: {exc})"))
  return out


def _unfilter(raw, width, height, bpp, stride):
  out = bytearray(height * stride)
  prev = bytearray(stride)
  pos = 0
  for y in range(height):
    ftype = raw[pos]
    line = bytearray(raw[pos + 1:pos + 1 + stride])
    pos += 1 + stride
    if ftype == 1:
      for i in range(bpp, stride):
        line[i] = (line[i] + line[i - bpp]) & 255
    elif ftype == 2:
      for i in range(stride):
        line[i] = (line[i] + prev[i]) & 255
    elif ftype == 3:
      for i in range(stride):
        left = line[i - bpp] if i >= bpp else 0
        line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
    elif ftype == 4:
      for i in range(stride):
        a = line[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        p = a + b - c
        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
        pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
        line[i] = (line[i] + pred) & 255
    elif ftype != 0:
      raise ValueError(f"bad PNG filter type {ftype}")
    out[y * stride:(y + 1) * stride] = line
    prev = line
  return out


def _decode(path):
  """Returns (width, height, rgb bytes) with 3 bytes per pixel (alpha over white)."""
  data = open(path, "rb").read()
  ihdr, palette, trns, idat = None, None, None, []
  for kind, body in _chunks(data):
    if kind == "IHDR":
      ihdr = struct.unpack(">IIBBBBB", body)
    elif kind == "PLTE":
      palette = body
    elif kind == "tRNS":
      trns = body
    elif kind == "IDAT":
      idat.append(body)
  if ihdr is None:
    raise ValueError("PNG without IHDR")
  width, height, depth, ctype, _comp, _filt, interlace = ihdr
  if interlace:
    raise ValueError("interlaced PNG is not supported")
  channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
  bits = depth * channels
  stride = (width * bits + 7) // 8
  bpp = max(1, bits // 8)
  raw = _unfilter(zlib.decompress(b"".join(idat)), width, height, bpp, stride)
  rgb = bytearray(width * height * 3)
  o = 0
  if depth == 8 and ctype in (2, 6):
    for y in range(height):
      row = raw[y * stride:(y + 1) * stride]
      if ctype == 2:
        rgb[o:o + width * 3] = row
        o += width * 3
        continue
      for x in range(width):
        r, g, b, a = row[x * 4:x * 4 + 4]
        if a < 255:  # composite over white
          r = (r * a + 255 * (255 - a)) // 255
          g = (g * a + 255 * (255 - a)) // 255
          b = (b * a + 255 * (255 - a)) // 255
        rgb[o] = r; rgb[o + 1] = g; rgb[o + 2] = b
        o += 3
    return width, height, bytes(rgb)
  # generic path: any depth, gray, gray+alpha, palette, 16-bit
  maxv = (1 << depth) - 1
  for y in range(height):
    row = raw[y * stride:(y + 1) * stride]
    for x in range(width):
      vals = []
      for c in range(channels):
        idx = x * channels + c
        if depth >= 8:
          nb = depth // 8
          v = int.from_bytes(row[idx * nb:idx * nb + nb], "big")
        else:
          bitpos = idx * depth
          v = (row[bitpos // 8] >> (8 - depth - bitpos % 8)) & maxv
        vals.append(v)
      if ctype == 3:
        i = vals[0]
        r, g, b = palette[i * 3:i * 3 + 3]
        a = trns[i] if trns and i < len(trns) else 255
      else:
        scale = lambda v: v * 255 // maxv  # noqa: E731
        if ctype in (0, 4):
          r = g = b = scale(vals[0])
          a = scale(vals[1]) if ctype == 4 else 255
        else:
          r, g, b = (scale(v) for v in vals[:3])
          a = scale(vals[3]) if ctype == 6 else 255
      if a < 255:
        r = (r * a + 255 * (255 - a)) // 255
        g = (g * a + 255 * (255 - a)) // 255
        b = (b * a + 255 * (255 - a)) // 255
      rgb[o] = r; rgb[o + 1] = g; rgb[o + 2] = b
      o += 3
  return width, height, bytes(rgb)


def load(path):
  """Decoded image (width, height, rgb), cached by file content."""
  data = open(path, "rb").read()
  key = hashlib.sha1(data).hexdigest()[:16]
  cache = os.path.join(CACHE, key + ".rgb")
  if os.path.exists(cache):
    blob = open(cache, "rb").read()
    w, h = struct.unpack(">II", blob[:8])
    return w, h, blob[8:]
  w, h, rgb = _decode(path)
  try:
    os.makedirs(CACHE, exist_ok=True)
    with open(cache, "wb") as f:
      f.write(struct.pack(">II", w, h) + rgb)
  except OSError:
    pass
  return w, h, rgb


# ---------------------------------------------------------------- analysis

def hexc(r, g, b):
  return f"{r:02x}{g:02x}{b:02x}"


def parse_hex(s):
  s = s.lstrip("#")
  return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def box_of(args, w, h):
  if args.box:
    x0, y0, x1, y1 = args.box
    return max(0, x0), max(0, y0), min(w, x1), min(h, y1)
  return 0, 0, w, h


def mask(w, h, rgb, colors, tol, box):
  """Set of pixel indexes (y*w+x) inside box whose colour is within tol of any colour."""
  x0, y0, x1, y1 = box
  targets = [parse_hex(c) for c in colors]
  out = set()
  for y in range(y0, y1):
    base = y * w
    for x in range(x0, x1):
      i = (base + x) * 3
      r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
      for tr, tg, tb in targets:
        if abs(r - tr) <= tol and abs(g - tg) <= tol and abs(b - tb) <= tol:
          out.add(base + x)
          break
  return out


def components(pixels, w, min_px):
  seen = set()
  found = []
  for start in pixels:
    if start in seen:
      continue
    seen.add(start)
    q = deque([start])
    xs, ys, n = [], [], 0
    while q:
      p = q.popleft()
      n += 1
      y, x = divmod(p, w)
      xs.append(x); ys.append(y)
      for d in (p - 1 if x > 0 else -1, p + 1 if x < w - 1 else -1, p - w, p + w):
        if d >= 0 and d in pixels and d not in seen:
          seen.add(d)
          q.append(d)
    if n >= min_px:
      found.append((min(xs), min(ys), max(xs), max(ys), n))
  return found


def kind_of(x0, y0, x1, y1, n):
  bw, bh = x1 - x0 + 1, y1 - y0 + 1
  fill = n / (bw * bh)
  if bh <= 3 and bw >= 4 * bh:
    return "hline"
  if bw <= 3 and bh >= 4 * bw:
    return "vline"
  if fill >= 0.9:
    return "filled_rect"
  if fill <= 0.35 and min(bw, bh) >= 6:
    # most pixels on the border: an outline (rectangle, frame) or a framework of lines
    return "outline"
  return "blob"


def segments(pixels, w, minlen):
  """Maximal horizontal and vertical runs of at least minlen pixels."""
  rows, cols = {}, {}
  for p in pixels:
    y, x = divmod(p, w)
    rows.setdefault(y, []).append(x)
    cols.setdefault(x, []).append(y)

  def runs(coords):
    coords.sort()
    start = prev = coords[0]
    for c in coords[1:]:
      if c != prev + 1:
        yield start, prev
        start = c
      prev = c
    yield start, prev

  out = []
  for y, xs in rows.items():
    for a, b in runs(xs):
      if b - a + 1 >= minlen:
        out.append(("h", a, y, b, y))
  for x, ys in cols.items():
    for a, b in runs(ys):
      if b - a + 1 >= minlen:
        out.append(("v", x, a, x, b))
  # merge identical runs on adjacent rows (or columns) into one thick line
  out.sort(key=lambda s: (s[0], s[2], s[1]) if s[0] == "h" else (s[0], s[1], s[2]))
  thick, open_ = [], {}
  for d, xa, ya, xb, yb in out:
    key = (d, xa, xb) if d == "h" else (d, ya, yb)
    t = open_.get(key)
    nxt = ya if d == "h" else xa
    if t is not None and nxt == (t["y1"] if d == "h" else t["x1"]) + 1:
      if d == "h":
        t["y1"] = ya
      else:
        t["x1"] = xa
      continue
    t = {"dir": d, "x0": xa, "y0": ya, "x1": xb, "y1": yb}
    open_[key] = t
    thick.append(t)
  for t in thick:
    t["length_px"] = (t["x1"] - t["x0"] + 1) if t["dir"] == "h" else (t["y1"] - t["y0"] + 1)
    t["thickness_px"] = (t["y1"] - t["y0"] + 1) if t["dir"] == "h" else (t["x1"] - t["x0"] + 1)
  return thick


# a cell's character shows how much of it is ink (darker than INK), on a scale that
# keeps thin lines visible: one line through a large cell covers only a few percent
INK = 170
SHADE_STEPS = ((0.0, " "), (0.02, "."), (0.05, ":"), (0.10, "-"), (0.18, "="),
               (0.30, "+"), (0.45, "*"), (0.65, "#"), (0.85, "%"), (1.01, "@"))


def ascii_art(w, h, rgb, box, width, colors, tol, height=None):
  x0, y0, x1, y1 = box
  bw, bh = x1 - x0, y1 - y0
  cols = max(1, min(width, bw))
  cell = bw / cols
  rows = max(1, int(bh / (cell * 2)))  # text cells are about twice as tall as wide
  if height:
    rows = max(1, min(height, bh))
  targets = [parse_hex(c) for c in colors] if colors else []
  letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
  lines = []
  for r in range(rows):
    ya, yb = y0 + int(r * bh / rows), y0 + int((r + 1) * bh / rows)
    out = []
    for c in range(cols):
      xa, xb = x0 + int(c * cell), x0 + int((c + 1) * cell)
      ink, hits, n = 0, Counter(), 0
      for y in range(ya, max(ya + 1, yb)):
        for x in range(xa, max(xa + 1, xb)):
          i = (y * w + x) * 3
          rr, gg, bb = rgb[i], rgb[i + 1], rgb[i + 2]
          n += 1
          if (rr + gg + bb) // 3 < INK:
            ink += 1
          for k, (tr, tg, tb) in enumerate(targets):
            if abs(rr - tr) <= tol and abs(gg - tg) <= tol and abs(bb - tb) <= tol:
              hits[k] += 1
      if hits:
        out.append(letters[hits.most_common(1)[0][0] % 26])
      else:
        share = ink / n
        out.append(next(ch for lim, ch in SHADE_STEPS if share <= lim))
    lines.append("".join(out).rstrip())
  legend = ", ".join(f"{letters[k]}=#{c}" for k, c in enumerate(colors or []))
  return lines, cell, legend


# ---------------------------------------------------------------- commands

def thumb(w, h, rgb, box, max_side):
  """Crop to box, box-average down so the longer side is at most max_side, return PNG bytes
  (standard library only). For handing a sheet or a region to a vision model."""
  x0, y0, x1, y1 = box
  cw, ch = x1 - x0, y1 - y0
  f = max(1, -(-max(cw, ch) // max_side))  # integer downscale factor
  ow, oh = cw // f or 1, ch // f or 1
  out = bytearray()
  for oy in range(oh):
    out.append(0)  # filter: none
    for ox in range(ow):
      r = g = b = 0
      for dy in range(f):
        row = (y0 + oy * f + dy) * w
        for dx in range(f):
          i = (row + x0 + ox * f + dx) * 3
          r += rgb[i]; g += rgb[i + 1]; b += rgb[i + 2]
      n = f * f
      out += bytes((r // n, g // n, b // n))
  def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
  return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", ow, oh, 8, 2, 0, 0, 0))
          + chunk(b"IDAT", zlib.compress(bytes(out), 9)) + chunk(b"IEND", b""))


def main(argv=None):
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  sub = ap.add_subparsers(dest="cmd", required=True)
  for name in ("info", "colors", "shapes", "lines", "ascii", "pixel", "thumb"):
    p = sub.add_parser(name)
    p.add_argument("file")
    if name == "pixel":
      p.add_argument("x", type=int)
      p.add_argument("y", type=int)
    if name == "thumb":
      p.add_argument("--max", type=int, default=1400, help="longest side of the output in pixels")
      p.add_argument("--out", required=True, help="where to write the PNG")
    if name in ("shapes", "lines", "ascii", "thumb"):
      p.add_argument("--box", type=int, nargs=4, metavar=("X0", "Y0", "X1", "Y1"))
      p.add_argument("--tol", "--merge", type=int, default=12, dest="tol",
                     help="colour tolerance per channel (anti-aliased lines: 40-80)")
    if name in ("shapes", "lines"):
      p.add_argument("--color", required=True, action="append",
                     help="hex colour, e.g. 1f77b4 (repeat to combine colours)")
    if name == "ascii":
      p.add_argument("--color", action="append", help="mark this colour with a letter")
      p.add_argument("--width", type=int, default=100)
      p.add_argument("--height", type=int, help="rows of text (default: keep the aspect ratio)")
    if name == "shapes":
      p.add_argument("--min", type=int, default=4, help="smallest shape in pixels")
      p.add_argument("--limit", type=int, default=400)
    if name == "lines":
      p.add_argument("--minlen", type=int, default=15)
      p.add_argument("--limit", type=int, default=400)
    if name == "colors":
      p.add_argument("--top", type=int, default=30)
      p.add_argument("--merge", type=int, default=0,
                     help="fold shades within this distance into one colour (anti-aliasing)")
  a = ap.parse_args(argv)
  w, h, rgb = load(a.file)

  if a.cmd == "thumb":
    data = thumb(w, h, rgb, box_of(a, w, h), a.max)
    open(a.out, "wb").write(data)
    print(json.dumps({"out": a.out, "bytes": len(data), "source": [w, h], "box": list(box_of(a, w, h))}))
    return

  if a.cmd == "pixel":
    i = (a.y * w + a.x) * 3
    print(json.dumps({"x": a.x, "y": a.y, "color": hexc(*rgb[i:i + 3])}))
    return

  if a.cmd in ("info", "colors"):
    counts, ext = Counter(), {}
    for p in range(w * h):
      c = rgb[p * 3:p * 3 + 3]
      counts[c] += 1
    if a.cmd == "info":
      print(json.dumps({"file": a.file, "width": w, "height": h,
                        "distinct_colors": len(counts)}))
      for k, v in text_chunks(a.file):
        print(json.dumps({"text_chunk": k, "value": v[:2000]}))
      for c, n in counts.most_common(12):
        print(json.dumps({"color": hexc(*c), "pixels": n, "share": round(n / (w * h), 4)}))
      return
    if a.merge:
      # anti-aliased drawings have many shades of each colour: fold every shade
      # into the most common colour within --merge of it
      groups = []
      for c, n in counts.most_common():
        for g in groups:
          if all(abs(c[i] - g[0][i]) <= a.merge for i in range(3)):
            g[1] += n
            break
        else:
          groups.append([c, n])
      merged = Counter({bytes(g[0]): g[1] for g in groups})
      counts = merged
    top = [c for c, _ in counts.most_common(a.top)]
    tops = set(top)
    for p in range(w * h):
      c = rgb[p * 3:p * 3 + 3]
      if c in tops:
        y, x = divmod(p, w)
        e = ext.get(c)
        if e is None:
          ext[c] = [x, y, x, y]
        else:
          e[0] = min(e[0], x); e[1] = min(e[1], y); e[2] = max(e[2], x); e[3] = max(e[3], y)
    for c in top:
      print(json.dumps({"color": hexc(*c), "pixels": counts[c],
                        "share": round(counts[c] / (w * h), 4), "extent": ext[c]}))
    return

  box = box_of(a, w, h)
  if a.cmd == "ascii":
    lines, cell, legend = ascii_art(w, h, rgb, box, a.width, a.color, a.tol, a.height)
    tall = (box[3] - box[1]) / max(1, len(lines))
    print(f"# region x {box[0]}-{box[2]}, y {box[1]}-{box[3]}; one character = {cell:.1f} px wide,"
          f" {tall:.1f} px tall" + (f"; {legend}" if legend else ""))
    print("\n".join(lines))
    return

  pix = mask(w, h, rgb, a.color, a.tol, box)
  if a.cmd == "shapes":
    found = components(pix, w, a.min)
    found.sort(key=lambda s: (s[1], s[0]))
    kinds = Counter(kind_of(*s) for s in found)
    print(json.dumps({"color": a.color, "shapes": len(found), "kinds": dict(kinds),
                      "shown": min(len(found), a.limit)}))
    for x0, y0, x1, y1, n in found[:a.limit]:
      print(json.dumps({"x0": x0, "y0": y0, "x1": x1, "y1": y1, "w": x1 - x0 + 1,
                        "h": y1 - y0 + 1, "cx": round((x0 + x1) / 2, 1),
                        "cy": round((y0 + y1) / 2, 1), "pixels": n,
                        "kind": kind_of(x0, y0, x1, y1, n)}))
    return
  if a.cmd == "lines":
    segs = segments(pix, w, a.minlen) if pix else []
    segs.sort(key=lambda s: -s["length_px"])
    print(json.dumps({"color": a.color, "segments": len(segs), "shown": min(len(segs), a.limit)}))
    for s in segs[:a.limit]:
      print(json.dumps(s))


if __name__ == "__main__":
  try:
    main()
  except BrokenPipeError:  # output cut short by `| head`: not an error
    os._exit(0)
  except (ValueError, OSError) as exc:
    sys.exit(f"drawkit: {exc}")
