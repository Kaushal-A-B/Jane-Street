/* Instruction set data (from docs/isa.md and tools/pwasm.py), a disassembler,
   and the token classes the editor uses for syntax colouring. */
(function () {
  var OPS = [
    [0, "nop", "", "no operation"],
    [1, "halt", "", "stop this thread (the PC moves on, RUN resumes it)"],
    [2, "ret", "", "PC = link register"],
    [3, "sync", "", "wait until the thread's tick, then consume it"],
    [4, "ldi", "rd, imm8", "rd = imm8"],
    [5, "ldh", "rd, imm8", "rd = {imm8, rd[7:0]}"],
    [6, "addi", "rd, imm", "rd += sign-extended imm8"],
    [7, "andi", "rd, imm8", "rd &= imm8 (upper byte cleared)"],
    [8, "ori", "rd, imm8", "rd |= imm8"],
    [9, "xori", "rd, imm8", "rd ^= imm8"],
    [10, "mov", "rd, rs", "rd = rs"],
    [11, "add", "rd, rs", "rd += rs"],
    [12, "sub", "rd, rs", "rd -= rs"],
    [13, "and", "rd, rs", "rd &= rs"],
    [14, "or", "rd, rs", "rd |= rs"],
    [15, "xor", "rd, rs", "rd ^= rs"],
    [16, "shli", "rd, n", "rd <<= n, n = 0..15"],
    [17, "shri", "rd, n", "rd >>= n, logical"],
    [18, "tz", "rd", "F = (rd == 0)"],
    [19, "tbit", "rd, n", "F = rd[n]"],
    [20, "teq", "rd, rs", "F = (rd == rs)"],
    [21, "tltu", "rd, rs", "F = (rd < rs), unsigned"],
    [22, "teqi", "rd, imm8", "F = (rd == imm8)"],
    [23, "tpin", "pin, lvl", "F = (synchronised input pin == lvl)"],
    [24, "jmp", "addr", "jump"],
    [25, "bt", "addr", "branch if F"],
    [26, "bf", "addr", "branch if not F"],
    [27, "call", "addr", "link = PC + 1, one level only"],
    [28, "djnz", "rd, addr", "rd -= 1, branch if the result is not 0"],
    [29, "wpin", "pin, lvl", "wait until the pin has this level"],
    [30, "csrr", "rd, csr", "rd = csr"],
    [31, "csrw", "rs, csr", "csr = rs"]
  ];
  var CSRS = [
    [0, "STEPL", "rw", "bit-clock step, bits 15:0"],
    [1, "STEPH", "rw", "bit-clock step, bits 23:16"],
    [2, "INIT", "rw", "phase loaded by a resync edge or by starting the clock (upper 16 bits of the 24-bit phase)"],
    [3, "TCFG", "rw", "[3:0] resync pin, [4] rising (T_RISE), [5] falling (T_FALL), [6] clock runs (T_RUN), [7] edge also starts the clock (T_RSRUN)"],
    [4, "TSTAT", "r/w", "read {timed write pending, late, tick pending}; write bit 0 clears tick pending, bit 1 clears late"],
    [5, "TID", "r", "thread number"],
    [6, "MBXI", "r", "mailbox from the host, reading consumes it"],
    [7, "MBXO", "w", "mailbox to the host"],
    [8, "MBXS", "r", "bit 0 = input waiting, bit 1 = output not yet read"],
    [9, "PINS", "r", "all 16 input pins, synchronised"],
    [10, "SMP", "r", "the pins as they were at the last tick"],
    [11, "POUT", "rw", "output pin values, effective immediately"],
    [12, "POE", "rw", "output enables, effective immediately (only P8..P15 can tri-state)"],
    [13, "TOUT", "rw", "output values that take effect on the next tick"],
    [14, "TOE", "rw", "output enables that take effect on the next tick"],
    [15, "TXD", "rw", "next transmit chunk, up to 16 data bits"],
    [16, "TXN", "rw", "bit count of the next chunk, 1 to 16; writing nonzero queues the chunk"],
    [17, "TXCFG", "rw", "transmitter configuration"],
    [18, "RXCFG", "rw", "receiver configuration; writing it resets the receiver"],
    [19, "RXD", "r", "received 16-bit word, reading clears rx_full"],
    [20, "SUS", "r/w", "serial unit status; write 1s to bits 2, 3, 4 to clear those flags"],
    [21, "CRCPL", "rw", "CRC polynomial, bits 15:0 (reflected)"],
    [22, "CRCPH", "rw", "CRC polynomial, bits 31:16"],
    [23, "CRCSL", "rw", "CRC state, bits 15:0"],
    [24, "CRCSH", "rw", "CRC state, bits 31:16"],
    [25, "CRCN", "rw", "bits fed per CRCIN write, 1 to 16 (reset value 8)"],
    [26, "CRCIN", "w", "feed the low CRCN bits into the CRC, LSB first"],
    [27, "SCFG", "rw", "bit stuffing options: [0] transmit after 5, [1] transmit identical-bit (CAN), [2] receive after 5, [3] receive identical-bit"],
    [28, "DADDR", "rw", "data pointer, 7 bits, one per thread"],
    [29, "DATA", "rw", "data memory word at the pointer; the pointer goes up by one after each access"],
    [30, "DATAN", "rw", "the same word, the pointer stays"]
  ];
  var OPNAME = {}, OPFORM = {};
  OPS.forEach(function (o) { OPNAME[o[0]] = o[1]; OPFORM[o[1]] = o[2]; });
  var CSRNAME = {};
  CSRS.forEach(function (c) { CSRNAME[c[0]] = c[1]; });

  var RRR = { mov: 1, add: 1, sub: 1, and: 1, or: 1, xor: 1, teq: 1, tltu: 1 };
  var RI8 = { ldi: 1, ldh: 1, andi: 1, ori: 1, xori: 1, teqi: 1 };
  var RI4 = { shli: 1, shri: 1, tbit: 1 };
  var BR = { jmp: 1, bt: 1, bf: 1, call: 1 };

  function disasm(w) {
    var op = (w >> 11) & 31, mn = OPNAME[op], rd = "r" + ((w >> 8) & 7), rs = "r" + ((w >> 5) & 7), imm = w & 255;
    if (op <= 3) return mn;
    if (RRR[mn]) return mn + " " + rd + ", " + rs;
    if (mn === "addi") return "addi " + rd + ", " + (imm & 128 ? imm - 256 : imm);
    if (RI8[mn]) return mn + " " + rd + ", 0x" + imm.toString(16).toUpperCase();
    if (RI4[mn]) return mn + " " + rd + ", " + (imm & 15);
    if (mn === "tz") return "tz " + rd;
    if (BR[mn]) return mn + " " + imm;
    if (mn === "djnz") return "djnz " + rd + ", " + imm;
    if (mn === "tpin" || mn === "wpin") return mn + " " + (w & 15) + ", " + ((w >> 4) & 1);
    if (mn === "csrr" || mn === "csrw") { var c = w & 31; return mn + " " + rd + ", " + (CSRNAME[c] || c); }
    return "?";
  }

  // names the editor colours; li is the assembler's two-word shortcut
  var MNEMONICS = {};
  OPS.forEach(function (o) { MNEMONICS[o[1]] = 1; });
  MNEMONICS.li = 1;
  var CSRSET = {};
  CSRS.forEach(function (c) { CSRSET[c[1]] = 1; });
  ["T_RISE", "T_FALL", "T_RUN", "T_RSRUN"].forEach(function (n) { CSRSET[n] = 1; });

  function esc(s) { return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }

  // Colour one source line. Mirrors the assembler's own lexing: ';' or '#' starts a comment.
  function highlightLine(line) {
    var ci = line.search(/[;#]/), code = ci < 0 ? line : line.slice(0, ci), com = ci < 0 ? "" : line.slice(ci);
    var out = "", m, rest = code;
    var lm;
    while ((lm = /^(\s*)([A-Za-z_]\w*)(\s*:)/.exec(rest))) {
      out += esc(lm[1]) + '<span class="tk-l">' + esc(lm[2] + lm[3].trim()) + "</span>" + esc(lm[3].slice(lm[3].trim().length));
      rest = rest.slice(lm[0].length);
    }
    m = /^(\s*)(\.equ)\b(.*)$/.exec(rest);
    if (m) {
      out += esc(m[1]) + '<span class="tk-d">.equ</span>' + exprs(m[3]);
    } else if ((m = /^(\s*)([A-Za-z_]\w*)(.*)$/.exec(rest))) {
      var isOp = MNEMONICS[m[2].toLowerCase()];
      out += esc(m[1]) + (isOp ? '<span class="tk-o">' + esc(m[2]) + "</span>" : esc(m[2])) + exprs(m[3]);
    } else {
      out += esc(rest);
    }
    if (com) out += '<span class="tk-c">' + esc(com) + "</span>";
    return out;
  }
  function exprs(s) {
    return s.replace(/(0x[0-9a-fA-F]+|0b[01]+|\b\d+\b)|(\b[rR][0-7]\b)|([A-Za-z_]\w*)|([^\w]+)/g, function (all, num, reg, id, other) {
      if (num) return '<span class="tk-n">' + esc(num) + "</span>";
      if (reg) return '<span class="tk-r">' + esc(reg) + "</span>";
      if (id) return CSRSET[id] ? '<span class="tk-s">' + esc(id) + "</span>" : esc(id);
      return esc(other);
    });
  }

  window.PW_ISA = { OPS: OPS, CSRS: CSRS, disasm: disasm, highlightLine: highlightLine, esc: esc };
})();
