// Formal properties for pw_core. Included just before `endmodule` of a copy of
// src/pw_core.v by formal/run.sh, so the proofs are about the exact RTL text that is
// built, and the chip sources are not touched.
//
// Convention: every "changed" property compares the state with its value one clock
// earlier, and the condition is evaluated on the signals of that earlier clock.

reg f_past_valid = 1'b0;
always @(posedge clk) f_past_valid <= 1'b1;

// reset is held in the first clock
always @* if (!f_past_valid) assume(!rst_n);

reg f_rst_prev = 1'b0;
always @(posedge clk) f_rst_prev <= rst_n;
wire f_ok = f_past_valid && rst_n && f_rst_prev;

// --------------------------------------------------------------- barrel
// The four pipeline stages always hold four different threads, in rotation.
always @* if (f_past_valid) begin
  assert(t1 == t0 - 2'd1);
  assert(t2 == t0 - 2'd2);
  assert(t3 == t0 - 2'd3);
end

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
          assert(($past(tu[u].tick_ev) && !$past(tu[u].edge_ev)) ||
                 ($past(tu[u].wr) && $past(csr3) == CSR_POUT));
        if (poe[u][b] != $past(poe[u][b]))
          assert(($past(tu[u].tick_ev) && !$past(tu[u].edge_ev)) ||
                 ($past(tu[u].wr) && $past(csr3) == CSR_POE));
      end
    end

    // The bit clock is a free-running accumulator: while it runs and no resync edge
    // arrives, the phase moves by exactly STEP every clock, whatever the program does.
    always @(posedge clk) if (f_ok)
      if ($past(tu[u].trun) && !$past(tu[u].edge_ev))
        assert(phase[u] == $past(phase[u]) + $past(step[u]));

    // A tick is the carry out of that addition, and only a running clock ticks.
    always @* if (f_past_valid) begin
      assert(tu[u].tick_ev == (tcfg[u][6] && (({1'b0, phase[u]} + {1'b0, step[u]}) >> 24)));
    end

    // The serial unit counters stay inside their ranges.
    always @* if (f_past_valid) begin
      assert(txones[u] <= 3'd6);
      assert(rxones[u] <= 3'd6);
      assert(rxc[u] <= 5'd15);
    end

    // The late flag is set only at a tick, when a tick was already waiting.
    always @(posedge clk) if (f_ok)
      if (late[u] && !$past(late[u]))
        assert($past(tu[u].tick_ev) && $past(tickp[u]) && !$past(tu[u].edge_ev));
  end
endgenerate

// ------------------------------------------------------------ pin ownership
// Every pin shows the output of its owner thread and of no other.
generate
  for (b = 0; b < 16; b = b + 1) begin : f_own
    always @* if (f_past_valid) begin
      assert(pin_out[b] == pout[own[b*2 +: 2]][b]);
      assert(pin_oe[b]  == poe[own[b*2 +: 2]][b]);
    end
  end
endgenerate

// ------------------------------------------------------ coverage (not vacuous)
// Reachable within a few clocks from reset with the host and program memory free.
always @(posedge clk) if (f_past_valid) begin
  cover(pc[0] != $past(pc[0]) && pc[0] > 8'd1);   // a thread executes and moves on
  cover(v3 && csrw3 && csr3 == CSR_POUT && (t3 == 2'd1));  // a thread writes a pin
end
