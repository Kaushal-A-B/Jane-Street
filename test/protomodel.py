"""Reference encoders and decoders for the USB low-speed and Ethernet tests.
They are independent of the RTL: plain Python on bit lists."""

import zlib

J, K, SE0 = (0, 1), (1, 0), (0, 0)  # (D+, D-)


def crc_feed(state, poly, value, nbits):
    """Reflected CRC, LSB first, same order as the hardware."""
    for j in range(nbits):
        fb = (state ^ (value >> j)) & 1
        state >>= 1
        if fb:
            state ^= poly
    return state


def usb_crc5(data11):
    return crc_feed(0x1F, 0x14, data11, 11) ^ 0x1F


def usb_crc16(data):
    s = 0xFFFF
    for b in data:
        s = crc_feed(s, 0xA001, b, 8)
    return s ^ 0xFFFF


def residual(poly, init, data_bits_list):
    s = init
    for value, n in data_bits_list:
        s = crc_feed(s, poly, value, n)
    return s


def pid_byte(pid):
    return (pid & 0xF) | ((~pid & 0xF) << 4)


def usb_token(pid, addr, endp):
    d = addr | (endp << 7)
    v = d | (usb_crc5(d) << 11)
    return [pid_byte(pid), v & 0xFF, v >> 8]


def usb_data(pid, payload):
    c = usb_crc16(payload)
    return [pid_byte(pid)] + list(payload) + [c & 0xFF, c >> 8]


def bytes_to_bits(bs):
    return [(b >> i) & 1 for b in bs for i in range(8)]


def usb_line_states(packet_bytes, with_eop=True):
    """Bus state per bit time for SYNC + packet, with stuffing and NRZI."""
    bits = [0] * 7 + [1] + bytes_to_bits(packet_bytes)
    out, state, ones = [], J, 0
    for b in bits:
        if b:
            ones += 1
        else:
            ones = 0
            state = K if state == J else J
        out.append(state)
        if ones == 6:  # stuff a zero
            state = K if state == J else J
            out.append(state)
            ones = 0
    if with_eop:
        out += [SE0, SE0, J]
    return out


def usb_decode(samples):
    """samples: bus state at each bit centre, starting with the first K.
    Returns (bytes after SYNC, stuffing_errors, saw_eop)."""
    prev, ones, bits, errs, eop = J, 0, [], 0, False
    for s in samples:
        if s == SE0:
            eop = True
            break
        bit = 1 if s == prev else 0
        prev = s
        if ones == 6:
            if bit:
                errs += 1
            ones = 0
            continue
        ones = ones + 1 if bit else 0
        bits.append(bit)
    sync, rest = bits[:8], bits[8:]
    assert sync == [0] * 7 + [1], f"bad SYNC {sync}"
    n = len(rest) // 8
    out = [sum(rest[8 * i + k] << k for k in range(8)) for i in range(n)]
    return out, errs, eop, len(rest) % 8


def eth_frame(dst, src, ethertype, payload):
    body = bytes(dst) + bytes(src) + ethertype.to_bytes(2, "big") + bytes(payload)
    return body + zlib.crc32(body).to_bytes(4, "little")
