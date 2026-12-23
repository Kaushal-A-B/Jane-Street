"""Serial unit and CRC unit: USB low-speed and 10BASE-T Ethernet on the pins."""

import bisect
import os
import zlib

import cocotb
from cocotb.triggers import ClockCycles

import sigrok_util as sr
from pwtb import Pw, step_defs, load_source  # sets up sys.path
import pwasm  # noqa: E402
import protomodel as pm  # noqa: E402

GL = os.environ.get("GATES") == "yes"
skip_gl = {"skip": GL}


async def start(dut):
    pw = Pw(dut)
    await pw.start()
    return pw


async def settle(pw, cycles):
    await ClockCycles(pw.dut.clk, int(cycles))


# ------------------------------------------------------------- CRC unit
async def crc_run(pw, poly, init, feeds):
    """feeds: list of (value, nbits). Returns the CRC state read back."""
    lines = [
        f"li r0, {poly & 0xFFFF}", "csrw r0, CRCPL",
        f"li r0, {poly >> 16}", "csrw r0, CRCPH",
        f"li r0, {init & 0xFFFF}", "csrw r0, CRCSL",
        f"li r0, {init >> 16}", "csrw r0, CRCSH",
    ]
    last = None
    for value, n in feeds:
        if n != last:
            lines += [f"ldi r0, {n}", "csrw r0, CRCN"]
            last = n
        lines += [f"li r1, {value & 0xFFFF}", "csrw r1, CRCIN"]
    lines += ["csrr r2, CRCSL", "csrr r3, CRCSH", "halt"]
    await pw.frame(0x03, 0, 0)
    await pw.frame(0x04, 0, 0xF)
    await pw.load_asm(1, "\n".join(lines))
    await pw.run(0b0010)
    await pw.wait_halt(0b0010)
    return (await pw.reg(1, 3) << 16) | await pw.reg(1, 2)


@cocotb.test()
async def test_crc_unit(dut):
    pw = await start(dut)
    msg = b"123456789"
    # published check values
    s = await crc_run(pw, 0xEDB88320, 0xFFFFFFFF, [(b, 8) for b in msg])
    assert s ^ 0xFFFFFFFF == 0xCBF43926 == zlib.crc32(msg), f"crc32 {s:08x}"
    s = await crc_run(pw, 0xA001, 0xFFFF, [(b, 8) for b in msg])
    assert s ^ 0xFFFF == 0xB4C8, f"crc16/usb {s:04x}"
    # USB CRC5 over an 11 bit field fed in one go
    s = await crc_run(pw, 0x14, 0x1F, [(0x715, 11)])
    assert s ^ 0x1F == pm.usb_crc5(0x715)
    # a good token leaves the fixed residue behind: 0b01100 in the spec's
    # register, bit-reversed (0b00110) in this reflected one
    s = await crc_run(pw, 0x14, 0x1F, [(0x715, 11), (pm.usb_crc5(0x715), 5)])
    assert s == 0x06, f"crc5 residue {s:02x}"
    # odd widths against the Python model
    feeds = [(0x1234, 16), (0x5, 3), (0x1FF, 9), (0xFFFF, 16), (0x1, 1), (0xABCD, 13)]
    ref = 0xFFFF
    for v, n in feeds:
        ref = pm.crc_feed(ref, 0xA001, v, n)
    assert await crc_run(pw, 0xA001, 0xFFFF, feeds) == ref


# ------------------------------------------------------- bus observation
def state_at(pw, c, usb=True):
    cycles = [r[0] for r in pw.log]
    i = bisect.bisect_right(cycles, c) - 1
    _, uo, uio, oe = pw.log[max(i, 0)]
    dp = (uio & 1) if (oe & 1) else 0
    dm = ((uio >> 1) & 1) if (oe & 2) else 1
    return (dp, dm)


def usb_packets(pw, period, limit=400):
    """Find every packet on D+/D-, return list of decoded dicts."""
    out, t = [], 0
    last = pw.log[-1][0]
    while True:
        t0 = None
        for rec in pw.log:
            if rec[0] >= t and state_at(pw, rec[0]) == pm.K:
                t0 = rec[0]
                break
        if t0 is None:
            return out
        samples, n = [], 0
        while n < limit:
            samples.append(state_at(pw, t0 + n * period + period // 2))
            if samples[-1] == pm.SE0:
                break
            n += 1
        data, errs, eop, tail = pm.usb_decode(samples)
        # measure SE0 length from the log
        t_se0 = t_j = None
        for rec in pw.log:
            if rec[0] <= t0:
                continue
            st = state_at(pw, rec[0])
            if t_se0 is None and st == pm.SE0:
                t_se0 = rec[0]
            elif t_se0 is not None and st != pm.SE0:
                t_j = rec[0]
                break
        out.append(dict(bytes=data, errs=errs, eop=eop, tail=tail, start=t0,
                        se0=(t_j - t_se0) if t_j else None))
        t = (t_j or t0 + n * period) + 1
        if t > last:
            return out


# --------------------------------------------------------- raw serial unit
RAW = """
.equ TXCFG_USB, 1 | 4 | 8 | (8 << 4) | (9 << 8) | (1 << 14)
        li   r0, STEP_LO
        csrw r0, STEPL
        ldi  r0, STEP_HI
        csrw r0, STEPH
        li   r0, TXCFG_USB
        csrw r0, TXCFG
        ldi  r0, T_RUN
        csrw r0, TCFG
        li   r1, {data}
        ldi  r2, {n}
        csrw r1, TXD
        csrw r2, TXN
wait:
        sync
        csrr r0, SUS
        tbit r0, 0
        bt   wait
        halt
"""


@cocotb.test(**skip_gl)
async def test_stuffing_after_the_last_bit(dut):
    """0 then six 1s: the zero that must follow the sixth 1 is sent even
    though the data has ended."""
    pw = await start(dut)
    period = 40
    await pw.load_asm(0, RAW.format(data=0x7E, n=7), step_defs(period))
    await pw.run(0b0001)
    await settle(pw, 800)
    t0 = next(r[0] for r in pw.log if state_at(pw, r[0]) == pm.K)
    got = [state_at(pw, t0 + k * period + period // 2) for k in range(10)]
    assert got == [pm.K] * 7 + [pm.J] * 3, f"{got}"


# ------------------------------------------------------------- USB transmit
@cocotb.test(**skip_gl)
async def test_usb_low_speed_transmit(dut):
    pw = await start(dut)
    period = 40  # 1.5 Mbit/s at a 60 MHz clock
    await pw.load_asm(0, load_source("usb_tx.pws"), step_defs(period))
    await pw.run(0b0001)
    await settle(pw, 300)
    await pw.mbx_send(0, 1)
    await settle(pw, period * 400)
    pw.wave("usb_ls_tx", "USB low-speed: SETUP token and DATA0 packet (NRZI, bit stuffing, SE0)",
            [("D+ (P8)", "uio", 0), ("D- (P9)", "uio", 1)], limit=7400, note="1.5 Mbit/s at a 60 MHz clock")
    pk = usb_packets(pw, period)
    assert len(pk) == 2, f"found {len(pk)} packets"
    payload = [0xFF, 0x06, 0xFF, 0x7F, 0x00, 0xFF, 0x12, 0x00]
    for got, want in zip(pk, [pm.usb_token(0xD, 0x15, 0xE), pm.usb_data(0x3, payload)]):
        assert got["bytes"] == want, f"{[hex(b) for b in got['bytes']]} vs {[hex(b) for b in want]}"
        assert got["tail"] == 0 and got["errs"] == 0 and got["eop"]
        assert got["se0"] == 2 * period, f"SE0 lasted {got['se0']} clocks"
    assert (await pw.stat()) & 0xF0 == 0, "late flag set"
    sr.check(dut, pw, "usb", [("uio", 0), ("uio", 1)], "usb_signalling:dp=0:dm=1:signalling=low-speed,usb_packet", "usb_packet", rate=60_000_000,
             expect=None, contains=["PID: SETUP", "Address: 21", "Endpoint: 14", "CRC5: 0x1D", "SETUP ADDR 21 EP 14", "PID: DATA0",
                                    "CRC16: 0xA5AB", "DATA0 [ FF 06 FF 7F 00 FF 12 00 ]"])


# --------------------------------------------------------------- USB receive
async def drive_usb(pw, packet, period, with_eop=True):
    states = pm.usb_line_states(packet, with_eop)
    pw.set_uio(0, 0)
    pw.set_uio(1, 1)
    t = 0.0
    cur = 0
    for s in states:
        pw.set_uio(0, s[0])
        pw.set_uio(1, s[1])
        t += period
        n = round(t) - cur
        cur += n
        await ClockCycles(pw.dut.clk, n)
    pw.set_uio(0, 0)
    pw.set_uio(1, 1)


async def usb_report(pw):
    words = [await pw.mbx_recv(1) for _ in range(5)]
    status, rest = words[0], words[1:]
    return dict(ok=status >> 15, bits=(status >> 8) & 0x7F, pid=status & 0xF, words=rest)


@cocotb.test(**skip_gl)
async def test_usb_low_speed_receive(dut):
    pw = await start(dut)
    period = 40
    res16 = pm.residual(0xA001, 0xFFFF, [(b, 8) for b in pm.usb_data(3, [1, 2])[1:]])
    assert res16 == 0xB001
    res5 = pm.residual(0x14, 0x1F, [(0x715, 11), (pm.usb_crc5(0x715), 5)])
    assert res5 == 0x06
    defs = step_defs(period)
    defs.update(RES16_HI=res16 >> 8, RES16_LO=res16 & 0xFF, RES5=res5)
    await pw.load_asm(1, load_source("usb_rx.pws"), defs)
    await pw.run(0b0010)
    await settle(pw, 300)

    payload = [0xFF, 0x06, 0xFF, 0x7F, 0x00, 0xFF, 0x12, 0x00]  # needs stuffing
    cases = [
        ("token", pm.usb_token(0x9, 0x15, 0xE), 40.0),
        ("data", pm.usb_data(0xB, payload), 40.0),
        ("data, bit time -1.5%", pm.usb_data(0x3, payload), 39.4),
        ("data, bit time +1.5%", pm.usb_data(0xB, payload), 40.6),
        ("short data", pm.usb_data(0x3, [0xAA, 0x55, 0x01]), 40.0),
        ("handshake", [pm.pid_byte(0x2)], 40.0),
        ("empty data", pm.usb_data(0xB, []), 40.0),
    ]
    for name, pkt, per in cases:
        await drive_usb(pw, pkt, per)
        r = await usb_report(pw)
        want_bits = 8 * (len(pkt) - 1)
        assert r["ok"] == 1, f"{name}: rejected {r}"
        assert r["pid"] == pkt[0] & 0xF, f"{name}: pid {r['pid']:x}"
        assert r["bits"] == want_bits, f"{name}: {r['bits']} bits, want {want_bits}"
        body = pkt[1:]
        for i in range(min(4, (len(body) + 1) // 2)):
            lo = body[2 * i]
            hi = body[2 * i + 1] if 2 * i + 1 < len(body) else None
            if hi is None:
                continue
            assert r["words"][i] == lo | (hi << 8), f"{name}: word {i} {r['words'][i]:04x}"

    # a flipped payload bit must fail the CRC
    bad = pm.usb_data(0x3, payload)
    bad[3] ^= 0x10
    await drive_usb(pw, bad, 40.0)
    r = await usb_report(pw)
    assert r["ok"] == 0, "corrupt packet was accepted"
    # a broken PID check field must fail
    bad = pm.usb_data(0x3, payload)
    bad[0] ^= 0x10
    await drive_usb(pw, bad, 40.0)
    r = await usb_report(pw)
    assert r["ok"] == 0, "bad PID accepted"
    # and a good one afterwards still works
    await drive_usb(pw, pm.usb_token(0x1, 0x42, 0x3), 40.0)
    r = await usb_report(pw)
    assert r["ok"] == 1 and r["pid"] == 1


# ------------------------------------------------------------ 10BASE-T frame
def level0(pw, c):
    cycles = [r[0] for r in pw.log]
    i = bisect.bisect_right(cycles, c) - 1
    return pw.log[max(i, 0)][1] & 1, (pw.log[max(i, 0)][1] >> 1) & 1


@cocotb.test(**skip_gl)
async def test_ethernet_frame_transmit(dut):
    pw = await start(dut)
    half = 3  # 10 Mbit/s Manchester at a 60 MHz clock: 3 clocks per half bit
    await pw.load_asm(0, load_source("eth_tx.pws"), step_defs(half))
    await pw.run(0b0001)
    await settle(pw, 300)
    await pw.mbx_send(0, 1)
    nbits = (8 + 64) * 8
    await settle(pw, nbits * 2 * half + 4000)

    pw.wave("eth_10baset", "10BASE-T frame: preamble and start of frame (Manchester)", [("TX+ (P0)", "uo", 0)], limit=700,
            note="3 clocks per half bit")
    edges = pw.edges(0)
    t_mid0 = edges[0][0]  # first bit is a 1: only its mid-bit edge shows
    bits = []
    for k in range(nbits):
        tm = t_mid0 + 6 * k
        before, after = level0(pw, tm - 2), level0(pw, tm + 1)
        assert before[0] != after[0], f"no mid-bit transition in bit {k}"
        assert before[1] == after[0] and after[1] == before[0], "TX- is not the complement"
        bits.append(after[0])  # 1 = low to high
    data = bytes(sum(bits[8 * i + j] << j for j in range(8)) for i in range(nbits // 8))
    assert data[:7] == b"\x55" * 7 and data[7] == 0xD5, f"preamble {data[:8].hex()}"
    want = pm.eth_frame([0xFF] * 6, [2, 0, 0, 0, 0, 1], 0x88B5, list(range(46)))
    assert data[8:] == want, f"frame\n{data[8:].hex()}\n{want.hex()}"
    assert zlib.crc32(data[8:-4]) == int.from_bytes(data[-4:], "little")
    # the line really is Manchester: no gap longer than one bit time
    gaps = [b[0] - a[0] for a, b in zip(edges, edges[1:])]
    assert max(gaps) <= 2 * half * 2 and min(gaps) >= half


# ------------------------------------------- CAN and HDLC style bit stuffing
def stuff_can(bits):
    """CAN: after five equal bits send the opposite one. The stuffed bit starts a new run."""
    out, run, last = [], 0, None
    for b in bits:
        out.append(b)
        run = run + 1 if b == last else 1
        last = b
        if run == 5:
            out.append(1 - b)
            last, run = 1 - b, 1
    return out


def stuff_hdlc(bits):
    """HDLC: after five 1s send a 0."""
    out, ones = [], 0
    for b in bits:
        out.append(b)
        ones = ones + 1 if b else 0
        if ones == 5:
            out.append(0)
            ones = 0
    return out


STUFF_CASES = [
    ("can", stuff_can, 3),            # SCFG: transmit after 5, identical bits
    ("hdlc", stuff_hdlc, 1),          # SCFG: transmit after 5, ones only
]


def stuff_streams(seed):
    import random
    rnd = random.Random(seed)
    yield [1] + [0] * 31 + [1] * 9
    yield [1] * 32
    yield [1, 0] * 20
    yield [1] + [1, 1, 1, 1, 0, 0, 0, 0, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0] * 2
    for _ in range(6):
        yield [1] + [rnd.randint(0, 1) for _ in range(rnd.choice([20, 33, 47]))]
    yield [1] + [1, 1, 1, 1]          # run of five at the very end: the stuffed bit is still sent
    yield [1] + [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]


def tx_stuff_program(bits, scfg):
    chunks = [bits[i:i + 16] for i in range(0, len(bits), 16)]
    lines = [
        "li r0, STEP_LO", "csrw r0, STEPL", "ldi r0, STEP_HI", "csrw r0, STEPH",
        "ldi r0, 0", "csrw r0, POUT",          # idle low
        "ldi r0, 4", "csrw r0, TXCFG",       # plain levels, stuffing, pin P0
        f"ldi r0, {scfg}", "csrw r0, SCFG",
    ]
    for i, ch in enumerate(chunks):
        v = sum(b << k for k, b in enumerate(ch))
        if i:
            lines += [f"room{i}:", "sync", "csrr r0, SUS", "tbit r0, 1", f"bt room{i}"]
        lines += [f"li r1, {v}", "csrw r1, TXD", f"ldi r2, {len(ch)}", "csrw r2, TXN"]
        if i == 0:
            lines += ["ldi r0, T_RUN", "csrw r0, TCFG"]
    lines += ["wait:", "sync", "csrr r0, SUS", "tbit r0, 0", "bt wait", "halt"]
    return "\n".join(lines)


@cocotb.test(**skip_gl)
async def test_stuffing_modes_transmit(dut):
    pw = await start(dut)
    period = 40
    for name, model, scfg in STUFF_CASES:
        for n, bits in enumerate(stuff_streams(7)):
            await pw.frame(0x03, 0, 0)
            await pw.frame(0x04, 0, 0xF)
            await settle(pw, 20)
            mark = len(pw.log)
            await pw.load_asm(0, tx_stuff_program(bits, scfg), step_defs(period))
            await pw.run(0b0001)
            await pw.wait_halt(0b0001, limit=600)
            await settle(pw, 30 * period)
            want = model(bits)
            log = pw.log[mark - 1:]
            # the line idles low, the stream starts with a 1: first edge is the first bit
            t0 = next(b[0] for a, b in zip(log, log[1:]) if not a[1] & 1 and b[1] & 1)
            cycles = [r[0] for r in log]
            got = []
            for k in range(len(want) + 3):
                i = bisect.bisect_right(cycles, t0 + k * period + period // 2) - 1
                got.append(log[i][1] & 1)
            assert got[:len(want)] == want, f"{name} stream {n}: {got} != {want}"
            assert got[len(want):] == [want[-1]] * 3, f"{name} stream {n}: extra bits {got[len(want):]}"
            # restore the idle level for the next stream
            await pw.frame(0x03, 0, 0)
            await pw.frame(0x04, 0, 0xF)


RX_STUFF = """
        li   r0, STEP_LO
        csrw r0, STEPL
        ldi  r0, STEP_HI
        csrw r0, STEPH
        li   r0, 0x8000
        csrw r0, INIT
        ldi  r0, {scfg}
        csrw r0, SCFG
        ldi  r0, 0 | T_FALL | T_RSRUN
        csrw r0, TCFG
        ldi  r0, 1 | 4
        csrw r0, RXCFG           ; plain levels from P0, remove stuffed bits
loop:
        csrr r0, SUS
        tbit r0, 2
        bf   loop
        csrr r1, RXD
        csrw r1, MBXO
        jmp  loop
"""


@cocotb.test(**skip_gl)
async def test_stuffing_modes_receive(dut):
    pw = await start(dut)
    period = 250
    rx_scfg = {"can": 12, "hdlc": 4}
    for name, model, _ in STUFF_CASES:
        for n, bits in enumerate([[0] + [1] * 40, [0] * 33, [0, 1] * 20,
                                  [0, 1, 1, 1, 1, 1, 0, 1, 1, 1, 1, 1, 1, 0] * 3,
                                  [0] + [(i * 7 + (i >> 2)) & 1 for i in range(47)]]):
            bits = bits[:16 * (len(bits) // 16)]
            await pw.frame(0x03, 0, 0)
            await pw.frame(0x04, 0, 0xF)
            pw.set_ui(0, 1)
            await pw.load_asm(1, RX_STUFF.format(scfg=rx_scfg[name]), step_defs(period))
            await pw.run(0b0010)
            await settle(pw, 300)
            line = model(bits)

            async def drive(line=line):
                for b in line:
                    pw.set_ui(0, b)
                    await settle(pw, period)
                pw.set_ui(0, 1)

            driver = cocotb.start_soon(drive())
            got = []
            for _ in range(len(bits) // 16):
                got.append(await pw.mbx_recv(1))
            await driver
            want = [sum(bits[16 * w + k] << k for k in range(16)) for w in range(len(bits) // 16)]
            assert got == want, f"{name} stream {n}: {[hex(g) for g in got]} != {[hex(w) for w in want]}"
            await pw.frame(0x03, 1, 0)
            await pw.frame(0x04, 0, 0xF)


@cocotb.test(**skip_gl)
async def test_can_stuff_error_is_flagged(dut):
    """Six equal bits in a row break the CAN rule and set the receiver error flag."""
    pw = await start(dut)
    period = 60
    prog = RX_STUFF.format(scfg=12).replace("loop:", "loop:\n        csrr r5, SUS\n        tbit r5, 4\n        bt   fail", 1)
    prog += "fail:\n        csrw r5, MBXO\n        halt\n"
    pw.set_ui(0, 1)
    await pw.load_asm(1, prog, step_defs(period))
    await pw.run(0b0010)
    await settle(pw, 300)
    for b in [0, 1, 0, 0, 0, 0, 0, 0, 0, 1, 1]:    # six zeros after the start bit
        pw.set_ui(0, b)
        await settle(pw, period)
    pw.set_ui(0, 1)
    flags = await pw.mbx_recv(1)
    assert flags & 0x10, f"error flag missing: {flags:#x}"


# ----------------------------------------- flags: reset values, write-1-to-clear, host reset
@cocotb.test(**skip_gl)
async def test_serial_flags_after_reset_clear_and_host_reset(dut):
    """Found by mutation testing (tools/mutate.py): nothing read the serial unit's flags straight after a reset, cleared the
    error flag by writing a 1 to it, or looked at them after a host reset of the thread."""
    pw = await start(dut)
    period = 60
    # 1. straight after the chip reset every flag of every thread is clear
    await pw.load_asm(0, "csrr r1, SUS\n csrr r2, TSTAT\n csrr r3, SMP\n halt")
    await pw.run(0b0001)
    await pw.wait_halt(0b0001)
    assert await pw.reg(0, 1) == 0, "serial unit flags are not clear after reset"
    assert await pw.reg(0, 2) & 0b111 == 0, "timer flags are not clear after reset"
    # 2. the error flag is set by a stuffing error and cleared by writing a 1 to it
    prog = RX_STUFF.format(scfg=12).replace("loop:", "loop:\n        csrr r5, SUS\n        tbit r5, 4\n        bt   fail", 1)
    prog += ("fail:\n        csrw r5, MBXO\n        ldi  r6, 16\n        csrw r6, SUS\n        csrr r5, SUS\n"
             "unread:\n        csrr r6, MBXS\n        tbit r6, 1\n        bt   unread     ; the first word has to be read first\n"
             "        csrw r5, MBXO\n        halt\nreadsus:\n        csrr r5, SUS\n        csrw r5, MBXO\n        halt\n")
    pw.set_ui(0, 1)
    syms = await pw.load_asm(1, prog, step_defs(period))
    await pw.run(0b0010)
    await settle(pw, 300)
    for b in [0, 1, 0, 0, 0, 0, 0, 0, 0, 1, 1]:
        pw.set_ui(0, b)
        await settle(pw, period)
    pw.set_ui(0, 1)
    first = await pw.mbx_recv(1)
    assert first & 0x10, f"error flag missing: {first:#x}"
    assert await pw.mbx_recv(1) & 0x10 == 0, "writing a 1 to SUS bit 4 must clear the error flag"
    await pw.wait_halt(0b0010)
    # 3. a host reset of the thread clears its serial unit state
    await pw.frame(0x04, 0, 0b0010)
    await pw.frame(0x0C, 1, syms["readsus"])
    await pw.run(0b0010)
    assert await pw.mbx_recv(1) == 0, "SUS is not clear after a host reset"


RX_PLAIN = """
        li   r0, STEP_LO
        csrw r0, STEPL
        ldi  r0, STEP_HI
        csrw r0, STEPH
        li   r0, 0x8000
        csrw r0, INIT
        ldi  r0, 0
        csrw r0, SCFG
        ldi  r0, {tcfg}
        csrw r0, TCFG
        li   r0, {rxcfg}
        csrw r0, RXCFG
        {body}
"""


@cocotb.test(**skip_gl)
async def test_reset_values_and_host_reset_of_flag_and_link_register(dut):
    """Found by the third mutation campaign (docs/mutation.md): nothing read the branch flags straight after a chip reset
    (they are read back by RDPC), and nothing checked that a host PCRST clears the link register."""
    pw = await start(dut)
    for t in range(4):
        assert await pw.pc(t) == 0, f"thread {t}: PC or branch flag is not 0 after reset"
    prog = """
        call f
        ldi  r1, 7
        csrw r1, MBXO
        halt
f:      ldi  r0, 1
        csrw r0, MBXO
spin:   jmp  spin
doret:  ret
"""
    syms = await pw.load_asm(1, prog)
    await pw.run(0b0010)
    assert await pw.mbx_recv(1) == 1
    await pw.frame(0x03, 0, 0)                      # stop the thread, as the host does before a reset
    await pw.frame(0x04, 0, 0b0010)                 # PCRST
    await pw.frame(0x0C, 1, syms["doret"])          # SETPC: start at a RET
    await pw.run(0b0010)
    # the link register is 0 after PCRST, so the RET goes to address 0 and the program calls f again; a stale link register
    # (the old call had set it to 1) would continue at address 1 and send 7
    assert await pw.mbx_recv(1) == 1, "PCRST did not clear the link register"


@cocotb.test(**skip_gl)
async def test_receiver_overrun_flag(dut):
    """Found by the third mutation campaign: two words arrive and the first is not read; SUS bit 4 must be set."""
    pw = await start(dut)
    period = 60
    body = "wait:\n        csrr r0, SUS\n        tbit r0, 4\n        bf   wait\n        csrw r0, MBXO\n        halt"
    pw.set_ui(0, 1)
    await pw.load_asm(1, RX_PLAIN.format(tcfg="0 | T_FALL | T_RSRUN", rxcfg=1, body=body), step_defs(period))
    await pw.run(0b0010)
    await settle(pw, 300)
    for b in [0, 1] * 20:
        pw.set_ui(0, b)
        await settle(pw, period)
    pw.set_ui(0, 1)
    flags = await pw.mbx_recv(1)
    assert flags & 0x10, f"overrun flag missing: {flags:#x}"
    assert flags & 0x04, "the first word must still be marked full"


@cocotb.test(**skip_gl)
async def test_receiver_idle_level_is_bit_12_of_rxcfg(dut):
    """Found by the third mutation campaign: the level assumed before the first NRZI bit comes from RXCFG bit 12, not bit 13.
    A line held high decodes as all ones when the idle level is high and as a zero followed by ones when it is low."""
    pw = await start(dut)
    period = 60
    body = "wait:\n        csrr r0, SUS\n        tbit r0, 2\n        bf   wait\n        csrr r1, RXD\n        csrw r1, MBXO\n        halt"
    for rxcfg, want in [(1 | 2 | (1 << 12), 0xFFFF), (1 | 2 | (1 << 13), 0xFFFE)]:
        await pw.frame(0x03, 0, 0)
        await pw.frame(0x04, 0, 0xF)
        pw.set_ui(0, 1)
        await pw.load_asm(1, RX_PLAIN.format(tcfg="T_RUN", rxcfg=rxcfg, body=body), step_defs(period))
        await pw.run(0b0010)
        await settle(pw, 300)
        for _ in range(20):
            await settle(pw, period)
        got = await pw.mbx_recv(1)
        assert got == want, f"RXCFG {rxcfg:#x}: {got:#06x} != {want:#06x}"


@cocotb.test(**skip_gl)
async def test_transmitter_output_enable_survives_a_timed_pin_write(dut):
    """Found by mutation testing (tools/mutate.py): the transmitter switches its pin's output enable on in both POE and TOE.
    A program that writes TOUT after the transmitter has run copies TOE into POE at the next tick, so a TOE that missed the
    bit released the pin. No test wrote TOUT after sending."""
    pw = await start(dut)
    period = 60
    prog = """
        li   r0, STEP_LO
        csrw r0, STEPL
        ldi  r0, STEP_HI
        csrw r0, STEPH
        li   r0, {txcfg}
        csrw r0, TXCFG
        ldi  r2, 0x55
        csrw r2, TXD
        ldi  r0, 8
        csrw r0, TXN
        ldi  r0, T_RUN
        csrw r0, TCFG
wait:
        csrr r1, SUS
        tbit r1, 0
        bt   wait
        ldi  r3, 0
        csrw r3, TOUT           ; another timed pin write: POE takes its value from TOE at this tick
        sync
        sync
        halt
""".format(txcfg=(8 << 4) | (1 << 14))      # plain levels, P8, enable the output while sending
    await pw.load_asm(0, prog, step_defs(period))
    await pw.run(0b0001)
    await pw.wait_halt(0b0001, limit=2000)
    await settle(pw, period * 4)
    assert int(dut.uio_oe.value) & 1, "the transmitter's pin was released by a later TOUT write"
