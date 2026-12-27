"""Small case-sensitive SI unit algebra for replay in both harness and task container."""
from fractions import Fraction
import re

# Dimensions in order: mass, length, time, electric current.
BASE_UNITS = {
    "1": ("1", (0,0,0,0)), "%": ("0.01", (0,0,0,0)),
    "kg": ("1", (1,0,0,0)), "g": ("0.001", (1,0,0,0)),
    "m": ("1", (0,1,0,0)), "ft": ("0.3048", (0,1,0,0)), "in": ("0.0254", (0,1,0,0)),
    "L": ("0.001", (0,3,0,0)), "s": ("1", (0,0,1,0)), "min": ("60", (0,0,1,0)),
    "h": ("3600", (0,0,1,0)), "Hz": ("1", (0,0,-1,0)), "A": ("1", (0,0,0,1)),
    "N": ("1", (1,1,-2,0)), "Pa": ("1", (1,-1,-2,0)), "bar": ("100000", (1,-1,-2,0)),
    "J": ("1", (1,2,-2,0)), "W": ("1", (1,2,-3,0)), "Wh": ("3600", (1,2,-2,0)),
    "V": ("1", (1,2,-3,-1)), "ohm": ("1", (1,2,-3,-2)),
}
PREFIXES = {"k":"1000", "M":"1000000", "G":"1000000000", "c":"0.01", "m":"0.001", "u":"0.000001"}


def number(value):
    if not isinstance(value,str) or len(value)>48 or not re.fullmatch(
            r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,2})?", value):
        raise ValueError("expected a bounded decimal")
    return Fraction(value)


def unit_spec(label):
    if not isinstance(label,str) or not 1 <= len(label)<=48:
        raise ValueError("missing or oversized unit")
    label = label.replace("²","^2").replace("³","^3").replace("·","*").replace("Ω","ohm")
    scale, dims, sign = Fraction(1), (0,0,0,0), 1
    for i, part in enumerate(re.split(r"([*/])",label)):
        if i%2:
            sign = -1 if part=="/" else 1
            continue
        m = re.fullmatch(r"([A-Za-z]+|1|%)(?:\^([123]))?",part)
        if not m:
            raise ValueError("use explicit units such as kN/m^2")
        name, power = m[1], sign*int(m[2] or "1")
        factor = Fraction(1)
        if name not in BASE_UNITS and name[0] in PREFIXES and name[1:] in (
                "m","s","A","N","Pa","V","W","Wh","J","L","Hz","ohm"):
            factor, name = Fraction(PREFIXES[name[0]]), name[1:]
        if name not in BASE_UNITS:
            raise ValueError("unsupported unit: "+name)
        size, dimensions = BASE_UNITS[name]
        scale *= (factor*Fraction(size))**power
        dims = tuple(a+power*b for a,b in zip(dims,dimensions))
    return scale, dims


def convert_amount(value, source, target):
    a, da = unit_spec(source)
    b, db = unit_spec(target)
    if da!=db:
        raise ValueError("incompatible dimensions")
    return value*a/b


def calculate(op, a, b, output):
    x, ux = a
    y, uy = b
    if op in ("add","subtract"):
        return convert_amount(x,ux,output) + convert_amount(y if op=="add" else -y,uy,output)
    if op not in ("multiply","divide"):
        raise ValueError("unsupported operation")
    sx, dx = unit_spec(ux)
    sy, dy = unit_spec(uy)
    so, expected = unit_spec(output)
    sign = 1 if op=="multiply" else -1
    if tuple(l+sign*r for l,r in zip(dx,dy)) != expected:
        raise ValueError("wrong result dimensions")
    if sign == -1 and not y:
        raise ValueError("division by zero")
    return (x*sx)*(y*sy)**sign/so
