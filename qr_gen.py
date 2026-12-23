"""Minimal pure-Python QR Code generator (Byte mode, ECC Level L, Versions 1-6).

Zero external dependencies. Produces a 2D boolean matrix (True = dark module)
suitable for rendering on Tkinter Canvas, SVG, or terminal output.
"""

# Reed-Solomon GF(256) with primitive polynomial 0x11D
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_gen_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        new_poly = [0] * (len(poly) + 1)
        factor = _EXP[i]
        for j, coeff in enumerate(poly):
            new_poly[j] ^= coeff
            new_poly[j + 1] ^= _gf_mul(coeff, factor)
        poly = new_poly
    return poly


def _rs_encode(data: list[int], ec_count: int) -> list[int]:
    gen = _rs_gen_poly(ec_count)
    msg = list(data) + [0] * ec_count
    for i in range(len(data)):
        coef = msg[i]
        if coef != 0:
            for j in range(1, len(gen)):
                msg[i + j] ^= _gf_mul(gen[j], coef)
    return msg[len(data):]


# Version specs for ECC Level L:
# version: (total_codewords, ec_per_block, num_blocks, alignment_positions)
_VERSION_SPECS = {
    1: (26, 7, 1, []),
    2: (44, 10, 1, [6, 18]),
    3: (70, 15, 1, [6, 22]),
    4: (100, 20, 1, [6, 26]),
    5: (134, 26, 1, [6, 30]),
    6: (172, 18, 2, [6, 34]),
}


def _select_version(byte_len: int) -> int:
    for v, (total, ec, blocks, _) in _VERSION_SPECS.items():
        data_cap = total - ec * blocks
        # 4 bits mode + 8 bits count + 8*byte_len bits data
        if (4 + 8 + 8 * byte_len + 7) // 8 <= data_cap:
            return v
    raise ValueError(f"Text too long for built-in QR encoder ({byte_len} bytes).")


def _encode_data(payload: bytes, version: int) -> list[int]:
    total, ec, blocks, _ = _VERSION_SPECS[version]
    data_cap = total - ec * blocks

    bits: list[int] = []

    def add_bits(val: int, length: int) -> None:
        for i in range(length - 1, -1, -1):
            bits.append((val >> i) & 1)

    add_bits(0b0100, 4)  # Byte mode
    add_bits(len(payload), 8)
    for b in payload:
        add_bits(b, 8)

    # Terminator
    rem = data_cap * 8 - len(bits)
    add_bits(0, min(4, rem))
    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    data_bytes = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i:i + 8]:
            byte = (byte << 1) | b
        data_bytes.append(byte)

    pad_cycle = [0xEC, 0x11]
    idx = 0
    while len(data_bytes) < data_cap:
        data_bytes.append(pad_cycle[idx % 2])
        idx += 1

    # Split into blocks and interleave
    block_size = data_cap // blocks
    data_blocks = [
        data_bytes[i * block_size:(i + 1) * block_size]
        for i in range(blocks)
    ]
    ec_blocks = [_rs_encode(b, ec) for b in data_blocks]

    result: list[int] = []
    for i in range(block_size):
        for b in data_blocks:
            result.append(b[i])
    for i in range(ec):
        for eb in ec_blocks:
            result.append(eb[i])
    return result


def _format_bits(mask: int) -> int:
    # ECC Level L = 01
    data = (0b01 << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ (0x537 if (rem >> 9) & 1 else 0)
    return ((data << 10) | rem) ^ 0x5412


def make_qr_matrix(text: str) -> list[list[bool]]:
    """Return a 2D boolean matrix (True=black, False=white) with a 4-module quiet zone."""
    payload = text.encode("utf-8")
    version = _select_version(len(payload))
    size = 17 + 4 * version
    _, _, _, align_pos = _VERSION_SPECS[version]

    matrix: list[list[bool | None]] = [[None] * size for _ in range(size)]
    is_func: list[list[bool]] = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            matrix[r][c] = val
            is_func[r][c] = True

    # Finder patterns + separators
    def draw_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_func(r, c, in_outer and (on_border or in_center))

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)

    # Alignment patterns
    for r in align_pos:
        for c in align_pos:
            if (r == 6 and c == 6) or (r == 6 and c == size - 7) or (r == size - 7 and c == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = max(abs(dr), abs(dc)) != 1
                    set_func(r + dr, c + dc, val)

    # Timing patterns
    for i in range(8, size - 8):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)

    # Dark module
    set_func(4 * version + 9, 8, True)

    # Reserve format info areas
    for i in range(9):
        if i != 6:
            is_func[8][i] = True
            is_func[i][8] = True
    for i in range(8):
        is_func[8][size - 1 - i] = True
        is_func[size - 1 - i][8] = True

    # Place data bits
    codewords = _encode_data(payload, version)
    data_bits = []
    for cw in codewords:
        for i in range(7, -1, -1):
            data_bits.append((cw >> i) & 1)

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    bit = bool(data_bits[bit_idx]) if bit_idx < len(data_bits) else False
                    bit_idx += 1
                    # Apply Mask 0: (r + c) % 2 == 0
                    if (r + c) % 2 == 0:
                        bit = not bit
                    matrix[r][c] = bit
        upward = not upward
        col -= 2

    # Write format info for Mask 0
    fmt = _format_bits(0)
    for i in range(15):
        bit = bool((fmt >> i) & 1)
        # Copy 1 (top-left)
        if i < 6:
            matrix[i][8] = bit
        elif i < 8:
            matrix[i + 1][8] = bit
        elif i == 8:
            matrix[8][7] = bit
        else:
            matrix[8][14 - i] = bit
        # Copy 2 (top-right & bottom-left)
        if i < 8:
            matrix[8][size - 1 - i] = bit
        else:
            matrix[size - 15 + i][8] = bit

    # Add 4-module quiet zone
    quiet = 4
    full_size = size + 2 * quiet
    out = [[False] * full_size for _ in range(full_size)]
    for r in range(size):
        for c in range(size):
            out[r + quiet][c + quiet] = bool(matrix[r][c])
    return out
