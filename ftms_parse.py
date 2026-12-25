"""FTMS Treadmill Data (0x2ACD) parser. Pure Python, no Bluetooth - shared by
anything that reads the raw notify logs capture_all.py writes."""
import struct

FIELDS = ["speed_kmh", "distance_m", "incline_pct", "kcal", "hr", "elapsed_s"]


def parse(b):
    """FTMS Treadmill Data. The 7.0AT splits fields across packets (flags
    differ packet to packet), so every field is optional."""
    f = struct.unpack_from("<H", b, 0)[0]
    i, o = 2, {}

    def take(fmt, key=None, scale=1):
        nonlocal i
        v = struct.unpack_from(fmt, b, i)[0]
        i += struct.calcsize(fmt)
        if key:
            o[key] = round(v * scale, 2)

    if not f & 0x0001: take("<H", "speed_kmh", 0.01)   # bit0 clear = speed present
    if f & 0x0002: take("<H")                          # avg speed
    if f & 0x0004:
        o["distance_m"] = b[i] | b[i + 1] << 8 | b[i + 2] << 16
        i += 3
    if f & 0x0008: take("<h", "incline_pct", 0.1); take("<h")  # + ramp angle
    if f & 0x0010: take("<H"); take("<H")              # elevation gain/loss
    if f & 0x0020: take("<B")                          # pace (junk on this unit)
    if f & 0x0040: take("<B")                          # avg pace (junk)
    if f & 0x0080: take("<H", "kcal"); take("<H"); take("<B")
    if f & 0x0100: take("<B", "hr")
    if f & 0x0200: take("<B")                          # METs
    if f & 0x0400: take("<H", "elapsed_s")
    return o
