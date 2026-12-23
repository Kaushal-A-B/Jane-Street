// Formal properties for pw_core. Included just before the last `endmodule` of a copy of
// src/pw_core.v by formal/run.sh. The copy differs from src/pw_core.v only by this include
// and two memory-size constants (docs/formal.md lists every transformation, and each log
// carries the diff); the chip sources are not touched.
//
// Convention: every "changed" property compares the state with its value one clock
// earlier, and the condition is evaluated on the signals of that earlier clock.

reg f_past_valid = 1'b0;
always @(posedge clk) f_past_valid <= 1'b1;

// reset is held in the first clock
always @* if (!f_past_valid) assume(!rst_n);

reg f_rst_prev = 1'b0;
always @(posedge clk) f_rst_prev <= rst_n;
reg f_rst_prev2 = 1'b0;      // rst_n two clocks ago (meaningful from the third clock)
reg f_past_valid2 = 1'b0;
always @(posedge clk) begin f_rst_prev2 <= f_rst_prev; f_past_valid2 <= f_past_valid; end
wire f_ok = f_past_valid && rst_n && f_rst_prev;

// --------------------------------------------------------------- barrel
// The four pipeline stages always hold four different threads, in rotation.
always @* if (f_past_valid) begin
  assert(t1 == t0 - 2'd1);
  assert(t2 == t0 - 2'd2);
  assert(t3 == t0 - 2'd3);
  // The four copies of the stage-1 counter that feed the CSR read multiplexer (stored
  // in different encodings, so that synthesis keeps them apart) all name the thread of
  // stage 1. This is what makes the CSR read select the right thread's register.
  assert(t1q == t1);
  assert(t1a == t1);
  assert(t1b == t1);
  assert(t1c == t1);
end

// Per-thread signals of the generate block `tu` of the RTL, taken with constant indices (a reference such as tu[u].x with a
// genvar of this file is rejected by newer Yosys releases, and accepted by 0.33 and 0.55).
wire [3:0] f_edge_ev = {tu[3].edge_ev, tu[2].edge_ev, tu[1].edge_ev, tu[0].edge_ev};
wire [3:0] f_tick_ev = {tu[3].tick_ev, tu[2].tick_ev, tu[1].tick_ev, tu[0].tick_ev};
wire [3:0] f_wr      = {tu[3].wr,      tu[2].wr,      tu[1].wr,      tu[0].wr};

genvar u, r, b;
generate
  for (u = 0; u < 4; u = u + 1) begin : f_thr
    // ----------------------------------------------------- isolation
    // The program counter of a thread changes only when that thread commits an
    // instruction, or when the host sets it.
    always @(posedge clk) if (f_ok)
      if (pc[u] != $past(pc[u]))
        assert(($past(v3) && $past(t3) == u) ||
               ($past(h_pcrst) && $past(cmd_wdata[u])) ||
               ($past(h_setpc) && $past(cmd_addr[1:0]) == u));

    // Same for the link register and the flag.
    always @(posedge clk) if (f_ok) begin
      if (lr[u] != $past(lr[u]))
        assert(($past(v3) && $past(t3) == u) || ($past(h_pcrst) && $past(cmd_wdata[u])));
      if (flag[u] != $past(flag[u]))
        assert(($past(v3) && $past(t3) == u) || ($past(h_pcrst) && $past(cmd_wdata[u])));
    end

    // A register of a thread is written only by that thread's own instruction.
    for (r = 0; r < 8; r = r + 1) begin : f_reg
      always @(posedge clk) if (f_ok)
        if (regs[u*8 + r] != $past(regs[u*8 + r]))
          assert($past(v3) && $past(we3) && $past(t3) == u && $past(rd3) == r);
    end

    // ---------------------------------------------- hardware timing
    // The output pins of a thread change on a tick of that thread, or when that
    // thread itself writes POUT. A timed write (TOUT) never moves a pin by itself,
    // and no other thread or the host can move it.
    for (b = 0; b < 16; b = b + 1) begin : f_pin
      always @(posedge clk) if (f_ok) begin
        if (pout[u][b] != $past(pout[u][b]))
          assert(($past(f_tick_ev[u]) && !$past(f_edge_ev[u])) ||
                 ($past(f_wr[u]) && $past(csr3) == CSR_POUT));
        if (poe[u][b] != $past(poe[u][b]))
          assert(($past(f_tick_ev[u]) && !$past(f_edge_ev[u])) ||
                 ($past(f_wr[u]) && $past(csr3) == CSR_POE));
      end
    end

    // The bit clock is a free-running accumulator: while it runs and no resync edge
    // arrives, the phase moves by exactly STEP every clock, whatever the program does.
    always @(posedge clk) if (f_ok)
      if ($past(tcfg[u][6]) && !$past(f_edge_ev[u]))
        assert(phase[u] == $past(phase[u]) + $past(step[u]));

    // A tick is the carry out of that addition. This is stated on the registered phase,
    // not on the combinational carry (an assertion on the carry would only restate the
    // assign in the RTL): a tick happened in a clock exactly when the phase, as seen
    // one clock later, wrapped below its earlier value. With STEP = 0 the phase does
    // not move and there is no tick.
    always @(posedge clk) if (f_ok)
      if ($past(tcfg[u][6]) && !$past(f_edge_ev[u]))
        assert($past(f_tick_ev[u]) == (phase[u] < $past(phase[u])));

    // A tick is pending only after a tick: the pending flag rises only in a clock with a
    // tick and no resync edge (a write to TCFG or TSTAT, a resync edge, a consumed tick
    // or a host reset can only clear it).
    always @(posedge clk) if (f_ok)
      if (tickp[u] && !$past(tickp[u]))
        assert($past(f_tick_ev[u]) && !$past(f_edge_ev[u]));

    // The serial unit counters stay inside their ranges.
    always @* if (f_past_valid) begin
      assert(txones[u] <= 3'd6);
      assert(rxones[u] <= 3'd6);
      assert(rxc[u] <= 5'd15);
    end

    // The late flag is set only at a tick, when a tick was already waiting.
    always @(posedge clk) if (f_ok)
      if (late[u] && !$past(late[u]))
        assert($past(f_tick_ev[u]) && $past(tickp[u]) && !$past(f_edge_ev[u]));
  end
endgenerate

// ------------------------------------------------------------ pin ownership
// Ownership changes only by the host command PINOWN. No thread can take a pin.
always @(posedge clk) if (f_ok) begin
  if (own_lo != $past(own_lo)) assert($past(cmd_pulse) && $past(cmd) == H_PINOWN && !$past(cmd_addr[0]));
  if (own_hi != $past(own_hi)) assert($past(cmd_pulse) && $past(cmd) == H_PINOWN &&  $past(cmd_addr[0]));
end

// The pin_out = pout[owner] assigns themselves are the definition of the pin muxes and
// are not asserted (that would restate the RTL). What is asserted is the consequence
// that matters: a chip pin whose owner is the same thread in two consecutive clocks
// changes only for the reasons that move that thread's own pout/poe (a tick of that
// thread, or that thread writing POUT/POE). Another thread, a thread that does not own
// the pin, and the host (other than by PINOWN above) cannot move it.
generate
  for (u = 0; u < 4; u = u + 1) begin : f_own
    for (b = 0; b < 16; b = b + 1) begin : f_pin
      always @(posedge clk) if (f_ok)
        if (own[b*2 +: 2] == u && $past(own[b*2 +: 2]) == u) begin
          if (pin_out[b] != $past(pin_out[b]))
            assert(($past(f_tick_ev[u]) && !$past(f_edge_ev[u])) ||
                   ($past(f_wr[u]) && $past(csr3) == CSR_POUT));
          if (pin_oe[b] != $past(pin_oe[b]))
            assert(($past(f_tick_ev[u]) && !$past(f_edge_ev[u])) ||
                   ($past(f_wr[u]) && $past(csr3) == CSR_POE));
        end
    end
  end
endgenerate

// ---------------------------------------------------------------- reset
// One clock with rst_n low returns the state to its reset values. f_ok skips such
// clocks in the properties above, so this is where reset is checked: in the clock after
// one with rst_n low, every register that has a reset branch holds its reset value,
// whatever it held and whatever the host and the program memory presented. The
// registers listed here are all that have a reset branch in src/pw_core.v. Not listed,
// because reset does not touch them: ir1, ir2, opd2, ops2, csrq2 and the stage-3
// datapath registers (res3, npc3, rd3, csr3, we3, setf3, fval3, setlr3, halt3, csrw3),
// which only matter while v1/v2/v3 mark them valid and those are reset; crc_t4, crc_d4,
// crc_r4, crc_t5, crc_d5, crc_r5 (valid only with crc_v4/crc_v5, reset); hq (host RAM
// read data); the program and data memory contents. iw_d is reset only as a delayed
// copy of iw_go, so it is 0 only after two clocks of reset; it is checked that way.
always @(posedge clk) if (f_past_valid && !f_rst_prev) begin
  assert(ph == 2'd0 && t1 == 2'd3 && t2 == 2'd2 && t3 == 2'd1);
  assert(t1q == 2'd3 && t1a == 2'd3 && t1b == 2'd3 && t1c == 2'd3);
  assert(pins_a == 16'h0 && pins_s == 16'h0 && pins_d == 16'h0);
  assert(run == 4'h0 && flag == 4'h0);
  assert(v1 == 1'b0 && v2 == 1'b0 && v3 == 1'b0 && crc_v4 == 1'b0 && crc_v5 == 1'b0);
  assert(iw_go == 1'b0);
  assert(hpage == 2'd0 && hr_go == 1'b0 && hr_we == 1'b0 && hr_rd1 == 1'b0 &&
         hr_rd2 == 1'b0 && hr_rd3 == 1'b0);
  assert(own_lo == 16'h0 && own_hi == 16'h0);
  assert(tickp == 4'h0 && late == 4'h0 && pend == 4'h0 && mbi_v == 4'h0 && mbo_v == 4'h0);
  assert(tx_act == 4'h0 && nxt_v == 4'h0 && tx_lvl == 4'h0 && tx_half == 4'h0);
  assert(rx_prev == 4'h0 && rx_full == 4'h0 && rx_eop == 4'h0 && rx_err == 4'h0);
  assert(txlast == 4'h0 && rxlast == 4'h0);
  // and so the pins are released and low
  assert(pin_out == 16'h0 && pin_oe == 16'h0);
end
always @(posedge clk) if (f_past_valid2 && !f_rst_prev && !f_rst_prev2) assert(iw_d == 1'b0);

generate
  for (u = 0; u < 4; u = u + 1) begin : f_rst
    always @(posedge clk) if (f_past_valid && !f_rst_prev) begin
      assert(pc[u] == 8'h0 && lr[u] == 8'h0 && daddr[u] == 8'h0);
      assert(phase[u] == 24'h0 && step[u] == 24'h0 && init_r[u] == 16'h0 && tcfg[u] == 8'h0);
      assert(smp[u] == 16'h0 && pout[u] == 16'h0 && poe[u] == 16'h0 &&
             sout[u] == 16'h0 && soe[u] == 16'h0);
      assert(mbi[u] == 16'h0 && mbo[u] == 16'h0);
      assert(txd[u] == 16'h0 && txdn[u] == 16'h0 && txc[u] == 5'd0 && txcn[u] == 5'd0 &&
             txcfg[u] == 16'h0 && txones[u] == 3'd0);
      assert(rxd[u] == 16'h0 && rxc[u] == 5'd0 && rxcfg[u] == 16'h0 && rxones[u] == 3'd0);
      assert(crcs[u] == 32'h0 && crcp[u] == 32'h0 && crcn[u] == 5'd8 && scfg[u] == 4'h0);
    end
    for (r = 0; r < 8; r = r + 1) begin : f_reg
      always @(posedge clk) if (f_past_valid && !f_rst_prev)
        assert(regs[u*8 + r] == 16'h0);
    end
  end
endgenerate

// ------------------------------------------------- directed program (COVER_STEER)
// Only the task cover_prog defines COVER_STEER (see core.sby). With free program memory
// and free host commands the search for the pin-timing cover points does not finish: a
// program must load a value, set STEP, start the bit clock and queue a timed write (four
// instructions of four clocks each, so about 22 clocks). In cover_prog the run is
// therefore fully directed:
//   - rst_n stays high after the first clock, and the input pins are low;
//   - the host sends one command, RUN of thread 0 only, in the second clock (the other
//     three threads stay halted, which keeps the search small);
//   - the program memory is a ROM holding, from address 0:
//       LDI r0,0xC0 / CSRW STEPH,r0 / CSRW TCFG,r0 / CSRW TOUT,r0 / (then all zero words)
//     (the word read in a clock is the one selected by the fetch address of the clock before).
// These constraints exist only in cover_prog; prove, bmc, cover and the mutant runs do not
// have them, so no proof is weakened. They mean cover_prog shows only that the premises of
// the timing assertions are reachable from reset by this program.
`ifdef COVER_STEER
always @* if (f_past_valid) assume(rst_n);
always @* assume(pins_raw == 16'h0);
always @* if (f_past_valid && !f_past_valid2) assume(cmd_pulse && cmd == H_RUN && cmd_wdata[3:0] == 4'h1);
always @* if (f_past_valid2) assume(!cmd_pulse);
reg [3:0] f_fa = 4'd0;
always @(posedge clk) f_fa <= fpc[3:0];
always @* if (f_past_valid) begin
  assume(!iw_go);
  case (f_fa)
    4'd0:    assume(imem_q == {OP_LDI, 3'd0, 8'hC0});
    4'd1:    assume(imem_q == {OP_CSRW, 3'd0, 3'd0, CSR_STEPH});
    4'd2:    assume(imem_q == {OP_CSRW, 3'd0, 3'd0, CSR_TCFG});
    4'd3:    assume(imem_q == {OP_CSRW, 3'd0, 3'd0, CSR_TOUT});
    default: assume(imem_q == 16'h0);
  endcase
end
`endif

// ------------------------------------------------------ coverage (not vacuous)
// Each point is reachable from reset, and each one is the left-hand side (the antecedent)
// of an assertion above, so a proof that passes is not passing because its premise can
// never happen. Task cover: free host and free program memory, shallow points. Task
// cover_prog: the directed program above, the points that need a running bit clock.
`ifndef COVER_STEER
always @(posedge clk) if (f_past_valid) begin
  cover(pc[0] != $past(pc[0]) && pc[0] > 8'd1);   // a thread executes and moves on
  cover(v3 && csrw3 && csr3 == CSR_POUT && (t3 == 2'd1));  // a thread writes a pin
end
generate
  for (u = 0; u < 4; u = u + 1) begin : f_cov
    // The host moves the program counter of thread u (premise of the pc assertion)
    always @(posedge clk) if (f_ok)
      cover($past(h_setpc) && $past(cmd_addr[1:0]) == u && pc[u] != $past(pc[u]));
  end
endgenerate
`else
// Only thread 0 runs in cover_prog; the four timing units are four instances of one
// generate block, so thread 0 stands for them (an earlier run with all four threads
// started reached the pin-change point of threads 1, 2 and 3 at clocks 21 to 23).
generate
  for (u = 0; u < 1; u = u + 1) begin : f_cov
    wire [15:0] f_mine;                       // pins owned by thread u
    for (b = 0; b < 16; b = b + 1) begin : f_m
      assign f_mine[b] = (own[b*2 +: 2] == u);
    end
    // A thread's pins move at a tick of its bit clock, and not because it wrote POUT
    // (premise of the pin-timing assertion, first alternative).
    always @(posedge clk) if (f_ok)
      cover($past(f_tick_ev[u]) && !$past(f_edge_ev[u]) &&
            !($past(f_wr[u]) && $past(csr3) == CSR_POUT) &&
            pout[u] != $past(pout[u]));
    // The same, seen on a chip pin that the thread owns (premise of the pin assertion).
    always @(posedge clk) if (f_ok)
      cover($past(f_tick_ev[u]) && !$past(f_edge_ev[u]) &&
            !($past(f_wr[u]) && $past(csr3) == CSR_POUT) &&
            ((pin_out ^ $past(pin_out)) & f_mine & $past(f_mine)) != 16'h0);
    // The missed-deadline flag becomes set (premise of the `late` assertion).
    always @(posedge clk) if (f_ok)
      cover(late[u] && !$past(late[u]));
    // A tick becomes pending (premise of the `tickp` assertion).
    always @(posedge clk) if (f_ok)
      cover(tickp[u] && !$past(tickp[u]));
  end
endgenerate
`endif
