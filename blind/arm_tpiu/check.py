"""sigrok `arm_tpiu` (ARM TPIU formatter frames) stacked on `uart`, with the chip playing the SWO pin of a Cortex-M on P0.

Firmware: the existing programs/stream_tx.pws, unchanged (see NOTES.md).  The host builds a UART bit stream (5 Mbaud at 60 MHz by default)
holding TPIU frames: ITM packets from trace source 1 interleaved with other bytes from source 2, ID changes (immediate and delayed),
bytes with bit 0 set (stripped into the aux byte), ID 0 padding, full-sync words, and a frame cut after 9 bytes.  The bytes go through the
data memory and the player; sigrok decodes uart -> arm_tpiu and the check compares

  * stream=1 (the default): every data byte annotation, with its exact start/end sample, against the ITM bytes the host put in stream 1,
    and every "Stream N" annotation against the ID changes the host's framer made (texts and sample spans),
  * stream=2: the same for the other source, so the demultiplexing is proved in both directions,
  * the arm_tpiu PYTHON output that arm_itm receives is covered by blind/arm_itm/check.py,
  * the cut frame produces nothing; the sync word restarts framing; `sync_offset` (separate capture, junk bytes up front),
  * the whole thing again at 6 and 60 clocks per bit (10 Mbaud and 1 Mbaud at 60 MHz).

    python3 check.py            -> PASS
    python3 check.py --selftest -> shows the check failing on a wrong data memory word / wrong stream option
"""
import sys

from swo_common import *   # noqa: F401,F403


def decode_stream(b, start, tick, stream, extra=""):
    return sigrok(b, start, tick, "arm_tpiu:stream=%d%s" % (stream, extra), "arm_tpiu")


def run_one(tick, mutate=None, wrong_option=False):
    plays, msgs, s2 = build_scenario()
    b, start, edges = play_all(plays, tick, mutate=mutate)
    d1, d2, ann = stream_expect(plays, msgs, s2, edges, start, tick)
    ann1 = [a for a in ann if a[2] == "Stream 1"]
    ann2 = [a for a in ann if a[2] == "Stream 2"]
    for stream, dexp, aexp in ((1, d1, None), (2, d2, None)):
        out = decode_stream(b, start, tick, stream if not wrong_option else 3 - stream)
        data = pick(out, "arm_tpiu", lambda t: t.startswith("0x"))
        strm = pick(out, "arm_tpiu", lambda t: t.startswith("Stream"))
        assert data == dexp, "stream %d data differs:\n got %r\n exp %r" % (stream, data[:6], dexp[:6])
        # 'Stream N' annotations do not depend on the option: both sources are announced, in order
        assert strm == ann, "Stream annotations differ:\n got %r\n exp %r" % (strm, ann)
    return len(d1), len(d2), len(ann), plays, b, start, edges


def run_sync_offset(tick):
    """Junk bytes before any frame (a trace port that was already running): sync_offset=N drops the first N-1 bytes (bytenum is
    incremented before the comparison in pd.py, so the offset N skips N-1 bytes)."""
    junk = [0xA5, 0x3C, 0x99, 0x42, 0x17]
    p = Play()
    p.raw(junk)
    items = [(1, 0x10), (1, 0x21), (2, 0x32), (1, 0x43), (2, 0x54), (2, 0x55), (1, 0x66), (1, 0x77)]
    p.group(items)
    b, start, edges = play_all([p], tick)
    rel = edges[0] - start
    exp = {}
    for stream in (1, 2):
        ids = [(i, d) for i, (s, d) in enumerate(items) if s == stream]
        pos = {j: idx for (s, d, idx), j in zip(p.items, range(len(items)))}
        exp[stream] = [(byte_span(rel, tick, pos[i])[0], byte_span(rel, tick, pos[i])[1], "0x%02x" % d) for i, d in ids]
    for stream in (1, 2):
        out = decode_stream(b, start, tick, stream, ":sync_offset=%d" % (len(junk) + 1))
        got = pick(out, "arm_tpiu", lambda t: t.startswith("0x"))
        assert got == exp[stream], "sync_offset: stream %d\n got %r\n exp %r" % (stream, got, exp[stream])
    # control: without the offset the junk misaligns the frame and the decode must differ
    out = decode_stream(b, start, tick, 1)
    assert pick(out, "arm_tpiu", lambda t: t.startswith("0x")) != exp[1], "control: the junk did not matter?"


def main():
    if "--selftest" in sys.argv:
        for what, kw in (("a bit flipped in the data memory", dict(mutate="ram")), ("wrong stream option", dict(wrong_option=True))):
            try:
                run_one(12, **kw)
            except AssertionError as e:
                print("selftest: caught (%s): %s" % (what, str(e).splitlines()[0]))
            else:
                raise SystemExit("selftest FAILED: %s was not caught" % what)
        print("selftest OK")
        return
    for tick in (12, 6, 60):
        n1, n2, na, plays, b, start, edges = run_one(tick)
        print("tick %d (%d baud): stream 1 %d bytes, stream 2 %d bytes, %d Stream annotations; plays %s bytes; late flag 0"
              % (tick, CLOCK // tick, n1, n2, na, [len(p.bytes) for p in plays]))
    run_sync_offset(12)
    print("sync_offset ok")
    print("PASS")


if __name__ == "__main__":
    main()
