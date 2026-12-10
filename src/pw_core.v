/*
 * Pinwheel core: four hardware threads share one pipeline in strict
 * rotation (barrel). Each thread issues one instruction every 4 clocks, so
 * a thread's speed never depends on what the others are doing.
 *
 * Pipeline, one thread per stage per clock:
 *   S0 fetch   S1 register read   S2 execute   S3 commit
 *
 * Each thread owns a timing unit (TU): a 24-bit phase accumulator whose
 * carry is the thread's "tick". Timed writes take effect on a tick and
 * timed samples are taken on a tick, in hardware, so pin edges do not
 * depend on instruction timing. An optional pin edge reloads the phase
 * (hard resync) for clock recovery.
 */

`default_nettype none

module pw_core (
    input  wire        clk,
    input  wire        rst_n,
    input  wire [15:0] pins_raw,
    output wire [15:0] pin_out,
    output wire [15:0] pin_oe,
    input  wire        cmd_pulse,
    input  wire [7:0]  cmd,
    input  wire [7:0]  cmd_addr,
    input  wire [15:0] cmd_wdata,
    output reg  [15:0] cmd_rdata,
    output reg         cmd_rd,
    output wire        cmd_rdl
);

  // ---------------------------------------------------------------- opcodes
  localparam [4:0] OP_HALT = 5'd1,  OP_RET  = 5'd2,  OP_SYNC = 5'd3,
                   OP_LDI  = 5'd4,  OP_LDH  = 5'd5,  OP_ADDI = 5'd6,  OP_ANDI = 5'd7,
                   OP_ORI  = 5'd8,  OP_XORI = 5'd9,  OP_MOV  = 5'd10, OP_ADD  = 5'd11,
                   OP_SUB  = 5'd12, OP_AND  = 5'd13, OP_OR   = 5'd14, OP_XOR  = 5'd15,
                   OP_SHLI = 5'd16, OP_SHRI = 5'd17, OP_TZ   = 5'd18, OP_TBIT = 5'd19,
                   OP_TEQ  = 5'd20, OP_TLTU = 5'd21, OP_TEQI = 5'd22, OP_TPIN = 5'd23,
                   OP_JMP  = 5'd24, OP_BT   = 5'd25, OP_BF   = 5'd26, OP_CALL = 5'd27,
                   OP_DJNZ = 5'd28, OP_WPIN = 5'd29, OP_CSRR = 5'd30, OP_CSRW = 5'd31;

  localparam [4:0] CSR_STEPL = 5'd0,  CSR_STEPH = 5'd1,  CSR_INIT = 5'd2,  CSR_TCFG = 5'd3,
                   CSR_TSTAT = 5'd4,  CSR_TID   = 5'd5,  CSR_MBXI = 5'd6,  CSR_MBXO = 5'd7,
                   CSR_MBXS  = 5'd8,  CSR_PINS  = 5'd9,  CSR_SMP  = 5'd10, CSR_POUT = 5'd11,
                   CSR_POE   = 5'd12, CSR_TOUT  = 5'd13, CSR_TOE  = 5'd14,
                   CSR_TXD   = 5'd15, CSR_TXN   = 5'd16, CSR_TXCFG = 5'd17, CSR_RXCFG = 5'd18,
                   CSR_RXD   = 5'd19, CSR_SUS   = 5'd20, CSR_CRCPL = 5'd21, CSR_CRCPH = 5'd22,
                   CSR_CRCSL = 5'd23, CSR_CRCSH = 5'd24, CSR_CRCN  = 5'd25, CSR_CRCIN = 5'd26,
                   CSR_SCFG  = 5'd27, CSR_DADDR = 5'd28, CSR_DATA  = 5'd29, CSR_DATAN = 5'd30;

  localparam [7:0] H_WRI = 8'h01, H_RUN = 8'h03, H_PCRST = 8'h04, H_PINOWN = 8'h05,
                   H_MBXW = 8'h06, H_MBXR = 8'h07, H_STAT = 8'h08, H_RDREG = 8'h09,
                   H_RDPC = 8'h0A, H_CLRLATE = 8'h0B, H_SETPC = 8'h0C,
                   H_RAMW = 8'h0D, H_RAMR = 8'h0E, H_RAMP = 8'h0F;

  // ----------------------------------------------------------- pin synchroniser
  reg [15:0] pins_a, pins_s, pins_d;
  always @(posedge clk) begin
    if (!rst_n) begin
      pins_a <= 16'h0;
      pins_s <= 16'h0;
      pins_d <= 16'h0;
    end else begin
      pins_a <= pins_raw;
      pins_s <= pins_a;
      pins_d <= pins_s;
    end
  end

  // ------------------------------------------------------------------ state
  localparam IMEM_WORDS = 160;         // program memory: latch array, 160 x 16
  localparam RAM_WORDS = 256;          // data memory: one SRAM macro, 256 x 16
  localparam RAM_AW = 8;
  reg [RAM_AW-1:0] daddr [0:3];        // data pointer of each thread
  wire        d_repl1;                 // a host access takes the data port from a thread's data access
  wire [15:0] dram_q;                  // data memory output, one clock after the access
  reg [15:0] regs [0:31];
  reg [7:0]  pc   [0:3];
  reg [7:0]  lr   [0:3];
  reg [3:0]  flag;
  reg [3:0]  run;

  reg [23:0] phase  [0:3];
  reg [23:0] step   [0:3];
  reg [15:0] init_r [0:3];
  reg [7:0]  tcfg   [0:3];
  reg [3:0]  tickp;
  reg [3:0]  late;
  reg [3:0]  pend;
  reg [15:0] smp  [0:3];
  reg [15:0] pout [0:3];
  reg [15:0] poe  [0:3];
  reg [15:0] sout [0:3];
  reg [15:0] soe  [0:3];
  reg [15:0] mbi  [0:3];
  reg [15:0] mbo  [0:3];
  reg [3:0]  mbi_v;
  reg [3:0]  mbo_v;
  reg [15:0] own_lo, own_hi;

  // serial unit (one transmitter and one receiver per thread) and CRC
  reg [15:0] txd    [0:3];
  reg [15:0] txdn   [0:3];
  reg [4:0]  txc    [0:3];
  reg [4:0]  txcn   [0:3];
  reg [15:0] txcfg  [0:3];
  reg [2:0]  txones [0:3];
  reg [3:0]  tx_act, nxt_v, tx_lvl, tx_half;
  wire [3:0] tx_busy;
  reg [15:0] rxd    [0:3];
  reg [4:0]  rxc    [0:3];
  reg [15:0] rxcfg  [0:3];
  reg [2:0]  rxones [0:3];
  reg [3:0]  rx_prev, rx_full, rx_eop, rx_err;
  reg [31:0] crcs   [0:3];
  reg [31:0] crcp   [0:3];
  reg [4:0]  crcn   [0:3];
  reg [3:0]  scfg   [0:3];  // stuffing: 0 tx after 5, 1 tx identical bits, 2 rx after 5, 3 rx identical
  reg [3:0]  txlast, rxlast;

  // Register file: cleared by the asynchronous reset pin of the flops, so every thread
  // starts from zero and nothing depends on whatever the pipeline held before reset.
  integer k;
  /* verilator lint_off SYNCASYNCNET */
  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      for (k = 0; k < 32; k = k + 1) regs[k] <= 16'h0;
    end else if (v3 && we3) begin
      regs[{t3, rd3}] <= res3;
    end
  end
  /* verilator lint_on SYNCASYNCNET */

  // ---------------------------------------------------------- barrel counter
  reg [1:0] ph;
  always @(posedge clk) begin
    if (!rst_n) ph <= 2'd0;
    else ph <= ph + 2'd1;
  end
  // The thread of each pipeline stage is its own counter, started at the right offset,
  // rather than ph minus a constant: a single ph net would otherwise drive every
  // thread-indexed multiplexer in the design through one long chain of buffers.
  reg [1:0] c1, c2, c3;
  always @(posedge clk) begin
    if (!rst_n) begin
      c1 <= 2'd3;
      c2 <= 2'd2;
      c3 <= 2'd1;
    end else begin
      c1 <= c1 + 2'd1;
      c2 <= c2 + 2'd1;
      c3 <= c3 + 2'd1;
    end
  end
  wire [1:0] t0 = ph;
  wire [1:0] t1 = c1;
  wire [1:0] t2 = c2;
  wire [1:0] t3 = c3;
  // The CSR read multiplexer has twenty-odd inputs of 16 bits, all selected by the thread of
  // stage 1, where it is read. One counter driving all of them would send its select over
  // the whole die through a chain of buffers, so the multiplexer is split in four groups and
  // each gets its own copy of the counter. The copies are stored in different encodings
  // (bit inversions M, a Gray code), so that synthesis cannot merge them with each other or
  // with c1.
  reg [1:0] c1q_n;                     // M = 2'b11
  reg [1:0] c1q_a, c1q_b, c1q_c;       // M = 2'b01, 2'b10, and the Gray code
  wire [1:0] t1c   = {c1q_c[1], c1q_c[1] ^ c1q_c[0]};   // Gray code decoded
  wire [1:0] t1c_n = t1c + 2'd1;
  always @(posedge clk) begin
    if (!rst_n) begin
      c1q_n <= 2'd0;                   // t = 3
      c1q_a <= 2'd3 ^ 2'b01;
      c1q_b <= 2'd3 ^ 2'b10;
      c1q_c <= 2'b10;                  // Gray code of 3
    end else begin
      c1q_n <= c1q_n - 2'd1;
      c1q_a <= ((c1q_a ^ 2'b01) + 2'd1) ^ 2'b01;
      c1q_b <= ((c1q_b ^ 2'b10) + 2'd1) ^ 2'b10;
      c1q_c <= {t1c_n[1], t1c_n[1] ^ t1c_n[0]};
    end
  end
  wire [1:0] t1q = ~c1q_n;
  wire [1:0] t1a = c1q_a ^ 2'b01;
  wire [1:0] t1b = c1q_b ^ 2'b10;

  // ------------------------------------------------------------- S0: fetch
  // The program memory is a macro with a registered address. The thread that fetches in a
  // cycle is the one that commits in the cycle before, so its next pc, npc3 or the unchanged
  // pc, is the address for the edge that starts the fetch cycle. See "Program memory" below.
  reg [15:0] ir1;
  reg        v1;

  // ------------------------------------------------------ S1: register read
  reg [15:0] ir2;
  reg [15:0] csr_s1;   // the value of the CSR named by the instruction in stage 1
  reg        v2;
  reg [15:0] opd2, ops2, csrq2;
  always @(posedge clk) begin
    ir2  <= ir1;
    opd2 <= regs[{t1, ir1[10:8]}];
    ops2 <= regs[{t1, ir1[7:5]}];
    csrq2 <= csr_s1;
    if (!rst_n) v2 <= 1'b0;
    else v2 <= v1 & ~d_repl1;
  end

  // -------------------------------------------------------------- S2: execute
  wire [4:0]  op   = ir2[15:11];
  wire [2:0]  fd   = ir2[10:8];
  wire [7:0]  imm8 = ir2[7:0];
  wire [4:0]  csr  = ir2[4:0];
  wire [15:0] opd  = opd2;
  wire [15:0] ops  = ops2;
  wire [7:0]  pc2  = pc[t2];
  wire [7:0]  pc2n = pc2 + 8'd1;
  wire [3:0]  psel = imm8[3:0];
  wire        plvl = imm8[4];
  wire        phit = (pins_s[psel] == plvl);

  always @* begin
    case (ir1[4:0])
      CSR_STEPL: csr_s1 = step[t1q][15:0];
      CSR_STEPH: csr_s1 = {8'h0, step[t1a][23:16]};
      CSR_INIT:  csr_s1 = init_r[t1b];
      CSR_TCFG:  csr_s1 = {8'h0, tcfg[t1c]};
      CSR_TSTAT: csr_s1 = {13'h0, pend[t1q], late[t1q], tickp[t1q]};
      CSR_TID:   csr_s1 = {14'h0, t1};
      CSR_MBXI:  csr_s1 = mbi[t1a];
      CSR_MBXO:  csr_s1 = mbo[t1b];
      CSR_MBXS:  csr_s1 = {14'h0, mbo_v[t1c], mbi_v[t1c]};
      CSR_PINS:  csr_s1 = pins_s;
      CSR_SMP:   csr_s1 = smp[t1q];
      CSR_POUT:  csr_s1 = pout[t1a];
      CSR_POE:   csr_s1 = poe[t1b];
      CSR_TOUT:  csr_s1 = sout[t1c];
      CSR_TOE:   csr_s1 = soe[t1q];
      CSR_TXD:   csr_s1 = txdn[t1a];
      CSR_TXN:   csr_s1 = {11'h0, txcn[t1b]};
      CSR_TXCFG: csr_s1 = txcfg[t1c];
      CSR_RXCFG: csr_s1 = rxcfg[t1q];
      CSR_RXD:   csr_s1 = rxd[t1a];
      CSR_SUS:   csr_s1 = {3'h0, rxc[t1b], 3'h0, rx_err[t1b], rx_eop[t1b], rx_full[t1b],
                          nxt_v[t1b], tx_busy[t1b]};
      CSR_CRCPL: csr_s1 = crcp[t1c][15:0];
      CSR_CRCPH: csr_s1 = crcp[t1q][31:16];
      CSR_CRCN:  csr_s1 = {11'h0, crcn[t1a]};
      CSR_SCFG:  csr_s1 = {12'h0, scfg[t1b]};
      CSR_DADDR: csr_s1 = {6'h0, daddr[t1c]};
      default:   csr_s1 = 16'h0;
    endcase
  end

  // CRC state is read in stage 2, because the last piece of a CRCIN is stored just before.
  wire        crc_rd   = (csr == CSR_CRCSL) | (csr == CSR_CRCSH);
  wire [15:0] crc_word = (csr == CSR_CRCSL) ? crcs[t2][15:0] : crcs[t2][31:16];
  // The data memory answers in stage 2 for a read issued in stage 1.
  wire        dat_rd   = (csr == CSR_DATA) | (csr == CSR_DATAN);
  wire [15:0] csr_q    = dat_rd ? dram_q : crc_rd ? crc_word : csrq2;

  reg [15:0] res;
  reg        we, setf, fval, setlr, halt, csrw;
  reg        tick_cons, mbi_cons, rxd_cons;
  reg [7:0]  npc;
  always @* begin
    res = 16'h0; we = 1'b0; setf = 1'b0; fval = 1'b0; setlr = 1'b0;
    halt = 1'b0; csrw = 1'b0; tick_cons = 1'b0; mbi_cons = 1'b0; rxd_cons = 1'b0;
    npc = pc2n;
    case (op)
      OP_HALT: halt = 1'b1;
      OP_RET:  npc = lr[t2];
      OP_SYNC: begin
        if (tickp[t2]) tick_cons = 1'b1;
        else npc = pc2;
      end
      OP_LDI:  begin res = {8'h0, imm8};                    we = 1'b1; end
      OP_LDH:  begin res = {imm8, opd[7:0]};                we = 1'b1; end
      OP_ADDI: begin res = opd + {{8{imm8[7]}}, imm8};      we = 1'b1; end
      OP_ANDI: begin res = opd & {8'h0, imm8};              we = 1'b1; end
      OP_ORI:  begin res = opd | {8'h0, imm8};              we = 1'b1; end
      OP_XORI: begin res = opd ^ {8'h0, imm8};              we = 1'b1; end
      OP_MOV:  begin res = ops;                             we = 1'b1; end
      OP_ADD:  begin res = opd + ops;                       we = 1'b1; end
      OP_SUB:  begin res = opd - ops;                       we = 1'b1; end
      OP_AND:  begin res = opd & ops;                       we = 1'b1; end
      OP_OR:   begin res = opd | ops;                       we = 1'b1; end
      OP_XOR:  begin res = opd ^ ops;                       we = 1'b1; end
      OP_SHLI: begin res = opd << imm8[3:0];                we = 1'b1; end
      OP_SHRI: begin res = opd >> imm8[3:0];                we = 1'b1; end
      OP_TZ:   begin setf = 1'b1; fval = (opd == 16'h0); end
      OP_TBIT: begin setf = 1'b1; fval = opd[imm8[3:0]]; end
      OP_TEQ:  begin setf = 1'b1; fval = (opd == ops); end
      OP_TLTU: begin setf = 1'b1; fval = (opd < ops); end
      OP_TEQI: begin setf = 1'b1; fval = (opd == {8'h0, imm8}); end
      OP_TPIN: begin setf = 1'b1; fval = phit; end
      OP_JMP:  npc = imm8;
      OP_BT:   if (flag[t2])  npc = imm8;
      OP_BF:   if (!flag[t2]) npc = imm8;
      OP_CALL: begin setlr = 1'b1; npc = imm8; end
      OP_DJNZ: begin
        res = opd - 16'd1; we = 1'b1;
        if (res != 16'h0) npc = imm8;
      end
      OP_WPIN: if (!phit) npc = pc2;
      OP_CSRR: begin
        res = csr_q; we = 1'b1;
        if (csr == CSR_MBXI) mbi_cons = 1'b1;
        if (csr == CSR_RXD)  rxd_cons = 1'b1;
      end
      OP_CSRW: begin res = opd; csrw = 1'b1; end
      default: ;
    endcase
  end

  // ------------------------------------------------------------ S3 registers
  reg        v3, we3, setf3, fval3, setlr3, halt3, csrw3;
  reg [2:0]  rd3;
  reg [4:0]  csr3;
  reg [15:0] res3;
  reg [7:0]  npc3;
  always @(posedge clk) begin
    if (!rst_n) v3 <= 1'b0;
    else v3 <= v2;
    we3 <= we; setf3 <= setf; fval3 <= fval; setlr3 <= setlr;
    halt3 <= halt; csrw3 <= csrw;
    rd3 <= fd; csr3 <= csr; res3 <= res; npc3 <= npc;
  end

  // CRC step, shared by the threads: reflected (LSB first), width set by the
  // polynomial. A CRCIN write feeds up to 16 bits, in three pieces of at most 6, 5 and
  // 5 bits, one per clock, so that no path holds sixteen chained steps. The next
  // instruction of the same thread reads the state four clocks after the write,
  // when the third piece has just been stored.
  function [31:0] crc_chunk(input [31:0] st, input [31:0] poly, input [5:0] d, input [4:0] n);
    integer q;
    begin
      crc_chunk = st;
      for (q = 0; q < 6; q = q + 1)
        if (q < n) crc_chunk = (crc_chunk >> 1) ^ ((crc_chunk[0] ^ d[q]) ? poly : 32'h0);
    end
  endfunction

  wire        crcin_c = v3 & csrw3 & (csr3 == CSR_CRCIN);
  wire [4:0]  crc_n3  = crcn[t3];
  wire [31:0] crc_s1  = crc_chunk(crcs[t3], crcp[t3], res3[5:0], (crc_n3 > 5'd6) ? 5'd6 : crc_n3);
  reg         crc_v4, crc_v5;
  reg  [1:0]  crc_t4, crc_t5;
  reg  [9:0]  crc_d4;
  reg  [4:0]  crc_r4, crc_d5, crc_r5;
  wire [31:0] crc_s2  = crc_chunk(crcs[crc_t4], crcp[crc_t4], {1'b0, crc_d4[4:0]},
                                  (crc_r4 > 5'd5) ? 5'd5 : crc_r4);
  wire [31:0] crc_s3  = crc_chunk(crcs[crc_t5], crcp[crc_t5], {1'b0, crc_d5},
                                  (crc_r5 > 5'd5) ? 5'd5 : crc_r5);
  always @(posedge clk) begin
    if (!rst_n) begin
      crc_v4 <= 1'b0;
      crc_v5 <= 1'b0;
    end else begin
      crc_v4 <= crcin_c;
      crc_v5 <= crc_v4;
    end
    crc_t4 <= t3;
    crc_d4 <= res3[15:6];
    crc_r4 <= (crc_n3 > 5'd6) ? crc_n3 - 5'd6 : 5'd0;
    crc_t5 <= crc_t4;
    crc_d5 <= crc_d4[9:5];
    crc_r5 <= (crc_r4 > 5'd5) ? crc_r4 - 5'd5 : 5'd0;
  end

  // --------------------------------------------- S3: architectural commit
  wire h_run    = cmd_pulse && cmd == H_RUN;
  wire h_pcrst  = cmd_pulse && cmd == H_PCRST;
  wire h_setpc  = cmd_pulse && cmd == H_SETPC;

  integer i;
  always @(posedge clk) begin
    if (!rst_n) begin
      run  <= 4'h0;
      flag <= 4'h0;
      for (i = 0; i < 4; i = i + 1) begin
        pc[i] <= 8'h0;
        lr[i] <= 8'h0;
      end
    end else begin
      if (v3) begin
        pc[t3] <= npc3;
        if (setf3)  flag[t3] <= fval3;
        if (setlr3) lr[t3] <= pc[t3] + 8'd1;
        if (halt3)  run[t3] <= 1'b0;
      end
      if (h_run) run <= cmd_wdata[3:0];
      for (i = 0; i < 4; i = i + 1) begin
        if (h_pcrst && cmd_wdata[i]) begin
          pc[i] <= 8'h0;
          lr[i] <= 8'h0;
          flag[i] <= 1'b0;
        end
      end
      if (h_setpc) pc[cmd_addr[1:0]] <= cmd_wdata[7:0];
    end
  end

  // ------------------------------------------------------- host commands
  // ---------------------------------------------------------------- memories
  // Program memory (SRAM macro, 256 words). It has one port, so a host write (WRI) takes
  // the port for one clock and the fetch of that clock is dropped: the thread whose slot it
  // was does not issue, and fetches the same word again in its next slot, so nothing is
  // lost and only that thread is delayed by 4 clocks. Hardware-timed pin edges are not
  // affected.
  wire h_wri = cmd_pulse && cmd == H_WRI;
  reg  iw_go, iw_d;
  always @(posedge clk) begin
    iw_go <= rst_n && h_wri;
    iw_d  <= iw_go;
  end
  wire [7:0]  fpc = v3 ? npc3 : pc[t3];
  wire [15:0] imem_q;
  pw_imem #(.WORDS(IMEM_WORDS)) imem (
      .clk(clk), .we(iw_go), .addr(iw_go ? cmd_addr : fpc), .din(cmd_wdata), .dout(imem_q)
  );
  always @(posedge clk) begin
    ir1 <= iw_d ? 16'h0 : imem_q;
    if (!rst_n) v1 <= 1'b0;
    else v1 <= run[t0] & ~iw_d;
  end

  // Data memory (SRAM macro, 256 words). A data access of a thread is issued in stage 1,
  // where the instruction, the pointer and (for a write) the register are all at hand, and
  // a read is answered in stage 2. Stage 1 holds one instruction per clock, so the threads
  // never collide. A host access (RAMW, RAMR) takes the port for a clock: a thread data
  // access in that stage 1 is dropped and the thread issues it again in its next slot.
  reg  [1:0] hpage;                      // upper address bits of host RAM accesses
  reg        hr_go, hr_we, hr_rd1, hr_rd2, hr_rd3;
  reg  [15:0] hq;
  wire       d_op1   = v1 && (ir1[15:11] == OP_CSRR || ir1[15:11] == OP_CSRW) &&
                       (ir1[4:0] == CSR_DATA || ir1[4:0] == CSR_DATAN);
  wire       d_wr1   = v1 && ir1[15:11] == OP_CSRW;
  wire       d_inc1  = ir1[4:0] == CSR_DATA;
  assign d_repl1 = hr_go & d_op1;

  wire h_ramw = cmd_pulse && cmd == H_RAMW;
  wire h_ramr = cmd_pulse && cmd == H_RAMR;
  always @(posedge clk) begin
    if (!rst_n) begin
      hpage <= 2'd0;
      hr_go <= 1'b0; hr_we <= 1'b0; hr_rd1 <= 1'b0; hr_rd2 <= 1'b0; hr_rd3 <= 1'b0;
    end else begin
      if (cmd_pulse && cmd == H_RAMP) hpage <= cmd_wdata[1:0];
      hr_go  <= h_ramw | h_ramr;
      hr_we  <= h_ramw;
      hr_rd1 <= h_ramr;                  // hr_go: the read is issued ...
      hr_rd2 <= hr_rd1;                  // ... answered one clock later (captured) ...
      hr_rd3 <= hr_rd2;                  // ... and handed to the host link after that
    end
    if (hr_rd2) hq <= dram_q;
  end
  assign cmd_rdl = hr_rd3;

  wire [RAM_AW-1:0] d_addr = hr_go ? cmd_addr[RAM_AW-1:0] : daddr[t1];
  wire d_we = hr_go ? hr_we : d_wr1;
  wire d_en = hr_go | d_op1;
  pw_dram #(.WORDS(RAM_WORDS)) dram (
      .clk(clk), .en(d_en), .we(d_we), .addr(d_addr),
      .din(hr_go ? cmd_wdata : regs[{t1, ir1[10:8]}]), .dout(dram_q)
  );

  always @(posedge clk) begin
    if (!rst_n) begin
      own_lo <= 16'h0;
      own_hi <= 16'h0;
    end else if (cmd_pulse && cmd == H_PINOWN) begin
      if (cmd_addr[0]) own_hi <= cmd_wdata;
      else             own_lo <= cmd_wdata;
    end
  end

  always @* begin
    cmd_rd    = 1'b1;
    cmd_rdata = 16'h0;
    case (cmd)
      H_MBXR:  cmd_rdata = mbo[cmd_addr[1:0]];
      H_STAT:  cmd_rdata = {mbo_v, mbi_v, late, run};
      H_RDREG: cmd_rdata = regs[cmd_addr[4:0]];
      H_RAMR:  begin cmd_rdata = hq; cmd_rd = 1'b0; end
      H_RDPC:  cmd_rdata = {7'h0, flag[cmd_addr[1:0]], pc[cmd_addr[1:0]]};
      default: cmd_rd = 1'b0;
    endcase
  end

  // ------------------------------------------------------ timing units
  genvar g;
  generate
    for (g = 0; g < 4; g = g + 1) begin : tu
      wire [24:0] sum     = {1'b0, phase[g]} + {1'b0, step[g]};
      wire        trun    = tcfg[g][6];
      wire        tick_ev = trun & sum[24];
      wire        rpin    = pins_s[tcfg[g][3:0]];
      wire        rpin_d  = pins_d[tcfg[g][3:0]];
      wire        edge_ev = (tcfg[g][4] & rpin & ~rpin_d) | (tcfg[g][5] & ~rpin & rpin_d);
      wire        wr      = v3 & csrw3 & (t3 == g);
      wire        cons    = v2 & tick_cons & (t2 == g);
      wire        mcons   = v2 & mbi_cons & (t2 == g);
      wire        h_mbxw  = cmd_pulse & (cmd == H_MBXW) & (cmd_addr[1:0] == g);
      wire        h_mbxr  = cmd_pulse & (cmd == H_MBXR) & (cmd_addr[1:0] == g);
      wire        h_rst   = h_pcrst & cmd_wdata[g];
      wire        h_late  = cmd_pulse & (cmd == H_CLRLATE) & cmd_wdata[g];
      wire        rcons   = v2 & rxd_cons & (t2 == g);

      // transmitter
      wire [1:0]  t_mode  = txcfg[g][1:0];
      wire        t_stuff = txcfg[g][2];
      wire        t_diff  = txcfg[g][3];
      wire [3:0]  t_pa    = txcfg[g][7:4];
      wire [3:0]  t_pb    = txcfg[g][11:8];
      wire        t_init  = txcfg[g][12];
      wire        t_minv  = txcfg[g][13];
      wire        t_oe    = txcfg[g][14];
      wire        man     = (t_mode == 2'd2);
      wire        have_cur  = (txc[g] != 5'd0);
      wire        start_new = ~have_cur & nxt_v[g];
      wire        have_data = have_cur | nxt_v[g];
      wire [15:0] d_src   = have_cur ? txd[g] : txdn[g];
      wire [4:0]  c_src   = have_cur ? txc[g] : txcn[g];
      wire        t_five  = scfg[g][0];
      wire        t_ident = scfg[g][1];
      wire [2:0]  t_n     = t_five ? 3'd5 : 3'd6;
      wire [2:0]  ones_e  = tx_act[g] ? txones[g] : 3'd0;
      wire [2:0]  ones_sat = (ones_e == 3'd6) ? 3'd6 : ones_e + 3'd1;
      wire        lvl_e   = tx_act[g] ? tx_lvl[g] : t_init;
      wire        stuff_now = t_stuff & tx_act[g] & ~man & (ones_e >= t_n);
      wire        t_go    = stuff_now | have_data;
      wire        t_bit   = stuff_now ? (t_ident ? ~txlast[g] : 1'b0) : d_src[0];
      wire        t_consume = t_go & (~man | tx_half[g]);
      reg         lvl_n;
      always @* begin
        case (t_mode)
          2'd0:    lvl_n = t_bit;
          2'd1:    lvl_n = t_bit ? lvl_e : ~lvl_e;
          default: lvl_n = t_bit ^ t_minv ^ tx_half[g] ^ 1'b1;
        endcase
      end
      assign tx_busy[g] = have_data | (t_stuff & tx_act[g] & ~man & (txones[g] >= t_n));

      // receiver
      wire        r_en    = rxcfg[g][0];
      wire        r_nrzi  = rxcfg[g][1];
      wire        r_dest  = rxcfg[g][2];
      wire        r_diff  = rxcfg[g][3];
      wire [3:0]  r_pa    = rxcfg[g][7:4];
      wire [3:0]  r_pb    = rxcfg[g][11:8];
      wire        rl      = pins_s[r_pa];
      wire        se0     = r_diff & ~pins_s[r_pa] & ~pins_s[r_pb];
      wire        rbit    = r_nrzi ? (rl == rx_prev[g]) : rl;
      wire        r_five  = scfg[g][2];
      wire        r_ident = scfg[g][3];
      wire [2:0]  r_n     = r_five ? 3'd5 : 3'd6;
      wire        stuffed = r_dest & (rxones[g] >= r_n);

      always @(posedge clk) begin
        if (!rst_n) begin
          phase[g]  <= 24'h0;
          step[g]   <= 24'h0;
          init_r[g] <= 16'h0;
          tcfg[g]   <= 8'h0;
          tickp[g]  <= 1'b0;
          late[g]   <= 1'b0;
          pend[g]   <= 1'b0;
          smp[g]    <= 16'h0;
          pout[g]   <= 16'h0;
          poe[g]    <= 16'h0;
          sout[g]   <= 16'h0;
          soe[g]    <= 16'h0;
          mbi[g]    <= 16'h0;
          mbo[g]    <= 16'h0;
          mbi_v[g]  <= 1'b0;
          mbo_v[g]  <= 1'b0;
          txd[g] <= 16'h0; txdn[g] <= 16'h0; txc[g] <= 5'd0; txcn[g] <= 5'd0;
          txcfg[g] <= 16'h0; txones[g] <= 3'd0;
          tx_act[g] <= 1'b0; nxt_v[g] <= 1'b0; tx_lvl[g] <= 1'b0; tx_half[g] <= 1'b0;
          rxd[g] <= 16'h0; rxc[g] <= 5'd0; rxcfg[g] <= 16'h0; rxones[g] <= 3'd0;
          rx_prev[g] <= 1'b0; rx_full[g] <= 1'b0; rx_eop[g] <= 1'b0; rx_err[g] <= 1'b0;
          crcs[g] <= 32'h0; crcp[g] <= 32'h0; crcn[g] <= 5'd8;
          scfg[g] <= 4'h0; txlast[g] <= 1'b0; rxlast[g] <= 1'b0; daddr[g] <= {RAM_AW{1'b0}};
        end else begin
          if (rcons) rx_full[g] <= 1'b0;

          // free-running phase accumulator
          if (edge_ev) begin
            phase[g] <= {init_r[g], 8'h00};
            tickp[g] <= 1'b0;
            if (tcfg[g][7]) tcfg[g][6] <= 1'b1;
          end else if (trun) begin
            phase[g] <= sum[23:0];
          end

          if (tick_ev && !edge_ev) begin
            smp[g] <= pins_s;
            if (pend[g]) begin
              pout[g] <= sout[g];
              poe[g]  <= soe[g];
              pend[g] <= 1'b0;
            end
            if (tickp[g] && !cons && !(tx_act[g] | nxt_v[g] | r_en)) late[g] <= 1'b1;
            tickp[g] <= 1'b1;

            // serial transmitter
            if (t_go) begin
              tx_act[g] <= 1'b1;
              tx_lvl[g] <= lvl_n;
              pout[g][t_pa] <= lvl_n;
              sout[g][t_pa] <= lvl_n;
              if (t_diff) begin
                pout[g][t_pb] <= ~lvl_n;
                sout[g][t_pb] <= ~lvl_n;
              end
              if (t_oe) begin
                poe[g][t_pa] <= 1'b1;
                soe[g][t_pa] <= 1'b1;
                if (t_diff) begin
                  poe[g][t_pb] <= 1'b1;
                  soe[g][t_pb] <= 1'b1;
                end
              end
              if (man) tx_half[g] <= ~tx_half[g];
              if (t_consume) begin
                if (stuff_now) begin
                  txones[g] <= t_ident ? 3'd1 : 3'd0;
                  txlast[g] <= t_bit;
                end else begin
                  txlast[g] <= t_bit;
                  txd[g] <= d_src >> 1;
                  txc[g] <= c_src - 5'd1;
                  if (start_new) nxt_v[g] <= 1'b0;
                  if (!t_stuff)      txones[g] <= 3'd0;
                  else if (t_ident)  txones[g] <= (tx_act[g] && t_bit == txlast[g]) ? ones_sat : 3'd1;
                  else               txones[g] <= t_bit ? ones_sat : 3'd0;
                end
              end
            end else if (tx_act[g]) begin
              tx_act[g] <= 1'b0;
            end

            // serial receiver
            if (r_en & ~rx_eop[g]) begin
              if (se0) begin
                rx_eop[g] <= 1'b1;
              end else begin
                rx_prev[g] <= rl;
                if (stuffed) begin
                  rxones[g] <= r_ident ? 3'd1 : 3'd0;
                  rxlast[g] <= rbit;
                  if (r_ident ? (rbit == rxlast[g]) : rbit) rx_err[g] <= 1'b1;
                end else begin
                  rxd[g] <= {rbit, rxd[g][15:1]};
                  rxlast[g] <= rbit;
                  if (!r_dest)       rxones[g] <= 3'd0;
                  else if (r_ident)  rxones[g] <= (rxones[g] != 3'd0 && rbit == rxlast[g]) ? rxones[g] + 3'd1 : 3'd1;
                  else               rxones[g] <= rbit ? rxones[g] + 3'd1 : 3'd0;
                  if (rxc[g] == 5'd15) begin
                    rxc[g] <= 5'd0;
                    rx_full[g] <= 1'b1;
                    if (rx_full[g]) rx_err[g] <= 1'b1;
                  end else begin
                    rxc[g] <= rxc[g] + 5'd1;
                  end
                end
              end
            end
          end else if (cons && !edge_ev) begin
            tickp[g] <= 1'b0;
          end

          // mailbox
          if (mcons) mbi_v[g] <= 1'b0;
          if (h_mbxr) mbo_v[g] <= 1'b0;
          if (h_mbxw) begin
            mbi[g]   <= cmd_wdata;
            mbi_v[g] <= 1'b1;
          end
          if (h_late) late[g] <= 1'b0;

          // CSR writes from the commit stage
          if (wr) begin
            case (csr3)
              CSR_STEPL: step[g] <= {step[g][23:16], res3};
              CSR_STEPH: step[g] <= {res3[7:0], step[g][15:0]};
              CSR_INIT:  init_r[g] <= res3;
              CSR_TCFG: begin
                tcfg[g]  <= res3[7:0];
                tickp[g] <= 1'b0;
                if (res3[6] && !tcfg[g][6]) phase[g] <= {init_r[g], 8'h00};
              end
              CSR_TSTAT: begin
                if (res3[0]) tickp[g] <= 1'b0;
                if (res3[1]) late[g]  <= 1'b0;
              end
              CSR_MBXO: begin
                mbo[g]   <= res3;
                mbo_v[g] <= 1'b1;
              end
              CSR_POUT: begin pout[g] <= res3; sout[g] <= res3; end
              CSR_POE:  begin poe[g]  <= res3; soe[g]  <= res3; end
              CSR_TOUT: begin sout[g] <= res3; pend[g] <= 1'b1; end
              CSR_TOE:  begin soe[g]  <= res3; pend[g] <= 1'b1; end
              CSR_TXD:  txdn[g] <= res3;
              CSR_TXN: begin
                txcn[g] <= res3[4:0];
                if (res3[4:0] != 5'd0) nxt_v[g] <= 1'b1;
              end
              CSR_TXCFG: txcfg[g] <= res3;
              CSR_RXCFG: begin
                rxcfg[g]   <= res3;
                rx_prev[g] <= res3[12];
                rxones[g]  <= 3'd0;
                rxc[g]     <= 5'd0;
                rx_full[g] <= 1'b0;
                rx_eop[g]  <= 1'b0;
                rx_err[g]  <= 1'b0;
              end
              CSR_SUS: begin
                if (res3[2]) rx_full[g] <= 1'b0;
                if (res3[3]) rx_eop[g]  <= 1'b0;
                if (res3[4]) rx_err[g]  <= 1'b0;
              end
              CSR_CRCPL: crcp[g] <= {crcp[g][31:16], res3};
              CSR_CRCPH: crcp[g] <= {res3, crcp[g][15:0]};
              CSR_CRCSL: crcs[g] <= {crcs[g][31:16], res3};
              CSR_CRCSH: crcs[g] <= {res3, crcs[g][15:0]};
              CSR_CRCN:  crcn[g] <= res3[4:0];
              CSR_CRCIN: crcs[g] <= crc_s1;
              CSR_SCFG:  scfg[g] <= res3[3:0];
              CSR_DADDR: daddr[g] <= res3[RAM_AW-1:0];
              default: ;
            endcase
          end

          if (t1 == g && d_op1 && d_inc1 && !hr_go) daddr[g] <= daddr[g] + 1'b1;
          if (crc_v4 && crc_t4 == g) crcs[g] <= crc_s2;
          if (crc_v5 && crc_t5 == g) crcs[g] <= crc_s3;

          // host reset of this thread's timing state
          if (h_rst) begin
            tcfg[g]  <= 8'h0;
            tickp[g] <= 1'b0;
            late[g]  <= 1'b0;
            pend[g]  <= 1'b0;
            txc[g] <= 5'd0; txcn[g] <= 5'd0; txcfg[g] <= 16'h0;
            tx_act[g] <= 1'b0; nxt_v[g] <= 1'b0; tx_half[g] <= 1'b0;
            rxcfg[g] <= 16'h0; rxc[g] <= 5'd0;
            rx_full[g] <= 1'b0; rx_eop[g] <= 1'b0; rx_err[g] <= 1'b0;
          end
        end
      end
    end
  endgenerate

  // ------------------------------------------------------ pin ownership
  wire [31:0] own = {own_hi, own_lo};
  genvar p;
  generate
    for (p = 0; p < 16; p = p + 1) begin : pin
      wire [1:0] o = own[p*2 +: 2];
      assign pin_out[p] = pout[o][p];
      assign pin_oe[p]  = poe[o][p];
    end
  endgenerate

endmodule
