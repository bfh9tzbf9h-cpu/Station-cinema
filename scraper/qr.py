"""Tiny QR code maker (version 3, level M, byte mode: up to 42 characters). Standard library only."""

SIZE = 29
DATA, ECC = 44, 26

EXP, LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    EXP[_i], LOG[_x] = _x, _i
    _x <<= 1
    if _x & 256:
        _x ^= 0x11D
for _i in range(255, 512):
    EXP[_i] = EXP[_i - 255]


def _mul(a, b):
    return EXP[LOG[a] + LOG[b]] if a and b else 0


def _rs(data):
    gen = [1]
    for i in range(ECC):
        gen = [a ^ _mul(b, EXP[i]) for a, b in zip(gen + [0], [0] + gen)]
    rem = [0] * ECC
    for d in data:
        f = d ^ rem.pop(0)
        rem.append(0)
        rem = [r ^ _mul(g, f) for r, g in zip(rem, gen[1:])]
    return rem


def _codewords(text):
    raw = text.encode()
    if len(raw) > 42:
        raise ValueError("Too long for this QR code")
    bits = "0100" + format(len(raw), "08b") + "".join(format(b, "08b") for b in raw) + "0000"
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    pad = 0
    while len(words) < DATA:
        words.append((0xEC, 0x11)[pad % 2])
        pad += 1
    return words + _rs(words)


def _penalty(m):
    score = 0
    lines = ["".join("1" if v else "0" for v in r) for r in m]
    lines += ["".join(c) for c in zip(*lines)]
    for ln in lines:
        run = 1
        for a, b in zip(ln, ln[1:] + "x"):
            if a == b:
                run += 1
            else:
                score += run - 2 if run >= 5 else 0
                run = 1
        score += 40 * (ln.count("10111010000") + ln.count("00001011101"))
    for y in range(SIZE - 1):
        for x in range(SIZE - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    dark = sum(map(sum, m)) * 100 / (SIZE * SIZE)
    return score + 10 * int(abs(dark - 50) // 5)


def matrix(text):
    """Return the code as SIZE rows of True/False."""
    m = [[None] * SIZE for _ in range(SIZE)]

    def put(x, y, v):
        if 0 <= x < SIZE and 0 <= y < SIZE:
            m[y][x] = bool(v)

    for cx, cy in ((3, 3), (SIZE - 4, 3), (3, SIZE - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                put(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            put(22 + dx, 22 + dy, max(abs(dx), abs(dy)) != 1)
    for i in range(8, SIZE - 8):
        put(i, 6, i % 2 == 0)
        put(6, i, i % 2 == 0)
    first = [(8, i) for i in (0, 1, 2, 3, 4, 5, 7, 8)] + [(i, 8) for i in (7, 5, 4, 3, 2, 1, 0)]
    second = [(SIZE - 1 - i, 8) for i in range(8)] + [(8, SIZE - 7 + i) for i in range(7)]
    for x, y in first + second:
        put(x, y, 0)
    put(8, SIZE - 8, 1)

    free, up, x = [], True, SIZE - 1
    while x > 0:
        if x == 6:
            x -= 1
        for y in (range(SIZE - 1, -1, -1) if up else range(SIZE)):
            for cx in (x, x - 1):
                if m[y][cx] is None:
                    free.append((cx, y))
        up, x = not up, x - 2
    bits = [(w >> (7 - i)) & 1 for w in _codewords(text) for i in range(8)]
    bits += [0] * (len(free) - len(bits))

    masks = [
        lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
        lambda x, y: (x + y) % 3 == 0, lambda x, y: (y // 2 + x // 3) % 2 == 0,
        lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
        lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
    ]
    best = None
    for n, mask in enumerate(masks):
        c = [row[:] for row in m]
        for (cx, cy), b in zip(free, bits):
            c[cy][cx] = bool(b) != mask(cx, cy)
        data = n  # level M is 00, followed by the mask number
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        fmt = ((data << 10) | rem) ^ 0x5412
        for spots in (first, second):
            for i, (fx, fy) in enumerate(spots):
                c[fy][fx] = bool((fmt >> i) & 1)
        score = _penalty(c)
        if best is None or score < best[0]:
            best = (score, c)
    return best[1]


def svg_path(text):
    """SVG path data for the dark squares, one unit per square."""
    out = []
    for y, row in enumerate(matrix(text)):
        x = 0
        while x < SIZE:
            if row[x]:
                end = x
                while end < SIZE and row[end]:
                    end += 1
                out.append(f"M{x} {y}h{end - x}v1h{x - end}z")
                x = end
            else:
                x += 1
    return "".join(out)
