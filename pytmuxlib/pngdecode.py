"""Bounded PNG-to-RGBA decoding for kitty animation."""
from __future__ import annotations

import struct
import zlib

_SIG = b"\x89PNG\r\n\x1a\n"
_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
          (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
_PACKED = {
    depth: tuple(bytes((b >> shift) & ((1 << depth) - 1)
                       for shift in range(8 - depth, -1, -depth)) for b in range(256))
    for depth in (1, 2, 4)
}

# Match the server's synchronous graphics work budgets.
MAX_SIDE = 4096
MAX_PIXELS = 1 << 20
MAX_BYTES = 16 << 20
_MAX_CHUNKS = 4096
_MAX_SLOW_BYTES = 1 << 18


class PNGError(ValueError):
    pass


class PNGTooLarge(PNGError):
    pass


def _chunks(data: bytes):
    if not data.startswith(_SIG):
        raise PNGError("not a PNG")
    view = memoryview(data)
    pos = len(_SIG)
    while pos < len(data):
        if len(data) - pos < 12:
            raise PNGError("truncated PNG")
        length, kind = struct.unpack_from(">I4s", view, pos)
        end = pos + 8 + length
        if length > 0x7FFFFFFF or end + 4 > len(data):
            raise PNGError("truncated PNG")
        (crc,) = struct.unpack_from(">I", view, end)
        if zlib.crc32(view[pos + 4:end]) != crc:
            raise PNGError("bad PNG checksum")
        yield kind, view[pos + 8:end]
        pos = end + 4


def _header(chunks) -> tuple:
    kind, data = next(chunks, (None, b""))
    if kind != b"IHDR" or len(data) != 13:
        raise PNGError("PNG IHDR missing")
    w, h, depth, color, comp, filt, inter = struct.unpack(">IIBBBBB", data)
    if (not w or not h or depth not in _DEPTHS.get(color, ())
            or comp != 0 or filt != 0 or inter not in (0, 1)):
        raise PNGError("bad PNG header")
    return w, h, depth, color, inter


def size(data: bytes, *, animation: bool = False) -> tuple:
    """Validate the static passthrough envelope without inflating pixels."""
    chunks = _chunks(data)
    w, h, *_ = _header(chunks)
    if animation:
        _check_budget(data, w, h)
        return w, h
    idat = iend = False
    for kind, _ in chunks:
        if iend:
            raise PNGError("data after PNG IEND")
        idat |= kind == b"IDAT"
        iend = kind == b"IEND"
    if not idat or not iend:
        raise PNGError("truncated PNG")
    return w, h


def _passes(w: int, h: int, bits: int, inter: int) -> list:
    passes = []
    for x, y, dx, dy in _ADAM7 if inter else ((0, 0, 1, 1),):
        pw, ph = (w - x + dx - 1) // dx, (h - y + dy - 1) // dy
        if pw > 0 and ph > 0:
            passes.append((x, y, dx, dy, pw, ph, (pw * bits + 7) // 8))
    return passes


def _inflate(chunks, depth: int, color: int, expected: int) -> tuple:
    palette = transparency = None
    seen_idat = ended_idat = iend = False
    raw = bytearray()
    d = zlib.decompressobj()
    for count, (kind, chunk) in enumerate(chunks, 2):
        if count > _MAX_CHUNKS:
            raise PNGTooLarge("too many PNG chunks")
        if iend:
            raise PNGError("data after PNG IEND")
        if kind == b"IDAT":
            if ended_idat or (color == 3 and palette is None):
                raise PNGError("bad PNG IDAT order")
            seen_idat = True
            try:
                raw.extend(d.decompress(chunk, expected - len(raw) + 1))
            except zlib.error:
                raise PNGError("bad PNG zlib data") from None
            if len(raw) > expected or d.unconsumed_tail or d.unused_data:
                raise PNGError("excess PNG pixel data")
            continue
        ended_idat = seen_idat
        if kind == b"PLTE":
            entries, extra = divmod(len(chunk), 3)
            if (seen_idat or palette is not None or transparency is not None or color in (0, 4)
                    or extra or not 1 <= entries <= (1 << depth if color == 3 else 256)):
                raise PNGError("bad PNG palette")
            palette = bytes(chunk)
        elif kind == b"tRNS":
            if seen_idat or transparency is not None:
                raise PNGError("bad PNG transparency order")
            if color == 3:
                if palette is None or len(chunk) > len(palette) // 3:
                    raise PNGError("bad PNG palette transparency")
            elif color not in (0, 2) or len(chunk) != 2 * _CHANNELS[color]:
                raise PNGError("bad PNG transparency")
            transparency = bytes(chunk)
        elif kind == b"IEND":
            if chunk:
                raise PNGError("bad PNG IEND")
            iend = True
        elif not kind[0] & 32:
            raise PNGError("unexpected critical PNG chunk")
    if not iend or not d.eof or len(raw) != expected:
        raise PNGError("truncated PNG pixel data")
    return raw, palette, transparency


def _unfilter(row: bytes, prev: bytes, filt: int, bpp: int, high: int) -> bytes:
    if filt == 0:
        return row
    if filt in (1, 2):
        # Each byte adds modulo 256. Mask its high bit to stop carries between bytes.
        low = high - (high >> 7)
        value = int.from_bytes(row, "little")
        if filt == 1:
            # Parallel prefix sum of bytes in each channel.
            shift = bpp * 8
            while shift < len(row) * 8:
                other = value << shift
                value = ((value & low) + (other & low)) ^ ((value ^ other) & high)
                shift *= 2
        else:
            other = int.from_bytes(prev, "little")
            value = ((value & low) + (other & low)) ^ ((value ^ other) & high)
        return value.to_bytes(len(row), "little")
    out = bytearray(row)
    if filt == 3:
        for i in range(bpp):
            out[i] = (row[i] + prev[i] // 2) & 255
        for i in range(bpp, len(row)):
            out[i] = (row[i] + (out[i - bpp] + prev[i]) // 2) & 255
    else:
        for i in range(bpp):
            out[i] = (row[i] + prev[i]) & 255
        for i in range(bpp, len(row)):
            a, b, c = out[i - bpp], prev[i], prev[i - bpp]
            pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
            pred = a if pa <= pb and pa <= pc else b if pb <= pc else c
            out[i] = (row[i] + pred) & 255
    return bytes(out)


def _equals(byte: int) -> bytes:
    return bytes(byte) + b"\xff" + bytes(255 - byte)


def _rgba_channels(row: bytes, n: int, depth: int, color: int, palette: tuple,
                   entries: int, transparent: tuple) -> tuple:
    if depth < 8:
        row = b"".join(map(_PACKED[depth].__getitem__, row))[:n]
    if color == 3:
        if max(row) >= entries:
            raise PNGError("bad PNG palette index")
        return tuple(row.translate(table) for table in palette)
    if color == 0 and depth < 16:
        gray = row.translate(palette[0])
        alpha = row.translate(palette[1]) if palette[1] else b"\xff" * n
        return gray, gray, gray, alpha
    channels = _CHANNELS[color]
    step = 2 if depth == 16 else 1
    samples = tuple(row[i::channels * step] for i in range(0, channels * step, step))
    if transparent:
        matches = int.from_bytes(b"\xff" * n, "little")
        for i, table in enumerate(transparent):
            channel = row[i::channels * step]
            matches &= int.from_bytes(channel.translate(table), "little")
        alpha = (matches ^ int.from_bytes(b"\xff" * n, "little")).to_bytes(n, "little")
    else:
        alpha = b"\xff" * n
    if color == 0:
        return samples * 3 + (alpha,)
    if color == 4:
        return (samples[0],) * 3 + samples[1:]
    if color == 6:
        return samples
    return (*samples, alpha)


def _check_budget(data: bytes, w: int, h: int) -> None:
    if len(data) > MAX_BYTES:
        raise PNGTooLarge("PNG animation input too large")
    if max(w, h) > MAX_SIDE or w * h > MAX_PIXELS:
        raise PNGTooLarge("too many PNG animation pixels")


def decode_rgba(data: bytes) -> bytes:
    """Decode a PNG within the animation input and work limits."""
    chunks = _chunks(data)
    w, h, depth, color, inter = _header(chunks)
    _check_budget(data, w, h)
    bits = depth * _CHANNELS[color]
    passes = _passes(w, h, bits, inter)
    expected = sum(ph * (rowbytes + 1) for _, _, _, _, _, ph, rowbytes in passes)
    raw, plte, trns = _inflate(chunks, depth, color, expected)

    pos = slow = 0
    for _, _, _, _, _, ph, rowbytes in passes:
        end = pos + ph * (rowbytes + 1)
        filters = raw[pos:end:rowbytes + 1]
        if max(filters) > 4:
            raise PNGError("bad PNG row filter")
        slow += rowbytes * (filters.count(3) + filters.count(4))
        pos = end
    if slow > _MAX_SLOW_BYTES:
        raise PNGTooLarge("too much PNG filter work")

    palette = transparent = ()
    entries = 0
    if color == 3:
        entries = len(plte) // 3
        palette = tuple(plte[i::3].ljust(256, b"\x00") for i in range(3))
        palette += ((trns or b"").ljust(256, b"\xff"),)
    elif color == 0 and depth < 16:
        levels = (1 << depth) - 1
        gray = bytes(i * 255 // levels for i in range(levels + 1)).ljust(256, b"\x00")
        alpha = None
        if trns is not None:
            key = trns[1] & levels
            alpha = b"\xff" * key + b"\x00" + b"\xff" * (255 - key)
        palette = gray, alpha
    elif trns is not None:
        transparent = tuple(map(_equals, trns if depth == 16 else trns[1::2]))

    rgba = bytearray(w * h * 4)
    pos = 0
    bpp = max(1, (bits + 7) // 8)
    for x, y, dx, dy, pw, ph, rowbytes in passes:
        prev = bytes(rowbytes)
        high = int.from_bytes(b"\x80" * rowbytes, "little")
        for j in range(ph):
            end = pos + rowbytes + 1
            row = _unfilter(bytes(raw[pos + 1:end]), prev, raw[pos], bpp, high)
            pos, prev = end, row
            start = ((y + j * dy) * w + x) * 4
            if dx == 1 and color == 6 and depth == 8:
                rgba[start:start + pw * 4] = row
                continue
            channels = _rgba_channels(row, pw, depth, color, palette, entries, transparent)
            stride = dx * 4
            stop = start + pw * stride
            for c, values in enumerate(channels):
                rgba[start + c:stop + c:stride] = values
    return bytes(rgba)
