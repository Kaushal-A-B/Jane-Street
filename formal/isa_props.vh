// Instruction-set proof for pw_core. Included just before the last `endmodule` of a copy of
// src/pw_core.v by formal/isa.sh (the same copy, apart from this include, as formal/run.sh
// builds; docs/formal.md and docs/isa-proof.md list what is proved and what is assumed).
//
// The specification, formal/isa_spec.v, was written from docs/isa.md and shares no text with the
// core. Part 1 compares it with the core's execute stage for every instruction word. Parts 2
// and 3 prove that what the execute stage decides is what reaches the thread's state, and that
// the operands it reads are the thread's registers. Part 4 does the same for the system
// registers that are plain storage. The properties read the signals of the core and
// of the spec; they add no state of their own except the one-clock history flags.

reg f_pv = 1'b0;                      // a clock has passed
always @(posedge clk) f_pv <= 1'b1;
reg f_rp = 1'b0;                      // rst_n was high in the clock before
always @(posedge clk) f_rp <= rst_n;
wire f_ok = f_pv && rst_n && f_rp;
always @* if (!f_pv) assume(!rst_n);   // the first clock is a reset

// The four pipeline stages hold four different threads in rotation (also proved in props.vh; repeated here so that
// this proof stands alone). The stage-1 copies that feed the system-register read name the thread of stage 1.
always @* if (f_pv) begin
  assert(t1 == t0 - 2'd1);
  assert(t2 == t0 - 2'd2);
  assert(t3 == t0 - 2'd3);
  assert(t1q == t1 && t1a == t1 && t1b == t1 && t1c == t1);
end

// ----------------------------------------------------------- part 1: the execute stage
// The instruction of stage 2 against the specification, whatever the instruction word, the
// operands, the flag, the PC, the link register, the tick flag, the pins and the system register.
wire [15:0] sp_val;
wire        sp_reg_we, sp_flag_we, sp_flag_val, sp_lr_we, sp_halt, sp_csr_we;
wire        sp_tick, sp_mbi, sp_rxd;
wire [7:0]  sp_pc;
isa_spec spec (
    .ir(ir2), .rd_v(opd2), .rs_v(ops2), .flag_i(flag[t2]), .pc(pc[t2]), .lr(lr[t2]),
    .tick_pend(tickp[t2]), .pins(pins_s), .csr_v(csr_q),
    .reg_we(sp_reg_we), .reg_val(sp_val), .flag_we(sp_flag_we), .flag_val(sp_flag_val),
    .lr_we(sp_lr_we), .halt(sp_halt), .csr_we(sp_csr_we),
    .tick_cons(sp_tick), .mbi_cons(sp_mbi), .rxd_cons(sp_rxd), .pc_next(sp_pc));

always @* if (f_pv) begin
  assert(we == sp_reg_we);
  if (sp_reg_we) assert(res == sp_val);
  assert(setf == sp_flag_we);
  if (sp_flag_we) assert(fval == sp_flag_val);
  assert(setlr == sp_lr_we);
  assert(halt == sp_halt);
  assert(csrw == sp_csr_we);
  if (sp_csr_we) assert(res == opd2);             // csrw hands the register to the system register
  assert(tick_cons == sp_tick);
  assert(mbi_cons == sp_mbi);
  assert(rxd_cons == sp_rxd);
  assert(npc == sp_pc);
end

// ---------------------------------------------------- part 2: operands and the decode
// The operands of stage 2 are the thread's registers named by the instruction in stage 2
// (a register is written only at the commit of the same thread, three clocks later, so
// nothing can have changed between the read in stage 1 and the use in stage 2), and the
// instruction is passed on unchanged from stage 1.
always @(posedge clk) if (f_ok) begin
  assert(opd2 == regs[{t2, ir2[10:8]}]);
  assert(ops2 == regs[{t2, ir2[7:5]}]);
  assert(ir2 == $past(ir1));
  assert(v2 == ($past(v1) && !$past(d_repl1)));
end
// ----------------------------------------------------- part 3: the commit
// What stage 2 decided reaches stage 3 unchanged, and stage 3 changes the thread's state as
// the specification says, unless the host sets the PC or resets the thread in the same clock.
always @(posedge clk) if (f_ok) begin
  assert(v3 == $past(v2));
  assert(we3 == $past(we) && setf3 == $past(setf) && setlr3 == $past(setlr) &&
         halt3 == $past(halt) && csrw3 == $past(csrw));
  assert(rd3 == $past(ir2[10:8]) && csr3 == $past(ir2[4:0]));
  assert(res3 == $past(res) && npc3 == $past(npc));
  assert(fval3 == $past(fval));
end
always @(posedge clk) if (f_ok && $past(v3) && !$past(h_pcrst) && !$past(h_setpc)) begin
  assert(pc[$past(t3)] == $past(npc3));
  if ($past(setf3))  assert(flag[$past(t3)] == $past(fval3));
  if (!$past(setf3)) assert(flag[$past(t3)] == $past(flag[t3]));
  if ($past(setlr3)) assert(lr[$past(t3)] == $past(pc[t3]) + 8'd1);
  if (!$past(setlr3)) assert(lr[$past(t3)] == $past(lr[t3]));
  if ($past(we3))    assert(regs[{$past(t3), $past(rd3)}] == $past(res3));
  if ($past(halt3) && !$past(h_run)) assert(!run[$past(t3)]);
end
// With no valid instruction at the commit stage nothing of the thread changes either, apart
// from what the host did.
always @(posedge clk) if (f_ok && !$past(v3) && !$past(h_pcrst) && !$past(h_setpc)) begin
  assert(pc[$past(t3)] == $past(pc[t3]));
  assert(flag[$past(t3)] == $past(flag[t3]));
  assert(lr[$past(t3)] == $past(lr[t3]));
end
// The address fetched for a thread in the clock of its commit is the PC the thread then has.
always @(posedge clk) if (f_ok && !$past(h_pcrst) && !$past(h_setpc))
  assert(pc[$past(t3)] == $past(fpc));

// ----------------------------------------------- part 4: the system registers that are storage
// Numbers and fields as in docs/isa.md; the read of stage 1 for the thread of stage 1.
// (DATA, DATAN, CRCSL and CRCSH are answered in stage 2 and checked below.)
always @* if (f_pv) begin
  case (ir1[4:0])
    5'd0:  assert(csr_s1 == step[t1][15:0]);
    5'd1:  assert(csr_s1 == {8'h00, step[t1][23:16]});
    5'd2:  assert(csr_s1 == init_r[t1]);
    5'd3:  assert(csr_s1 == {8'h00, tcfg[t1]});
    5'd4:  assert(csr_s1 == {13'h0, pend[t1], late[t1], tickp[t1]});
    5'd5:  assert(csr_s1 == {14'h0, t1});
    5'd6:  assert(csr_s1 == mbi[t1]);
    5'd7:  assert(csr_s1 == mbo[t1]);
    5'd8:  assert(csr_s1 == {14'h0, mbo_v[t1], mbi_v[t1]});
    5'd9:  assert(csr_s1 == pins_s);
    5'd10: assert(csr_s1 == smp[t1]);
    5'd11: assert(csr_s1 == pout[t1]);
    5'd12: assert(csr_s1 == poe[t1]);
    5'd13: assert(csr_s1 == sout[t1]);
    5'd14: assert(csr_s1 == soe[t1]);
    5'd15: assert(csr_s1 == txdn[t1]);
    5'd16: assert(csr_s1 == {11'h0, txcn[t1]});
    5'd17: assert(csr_s1 == txcfg[t1]);
    5'd18: assert(csr_s1 == rxcfg[t1]);
    5'd19: assert(csr_s1 == rxd[t1]);
    5'd20: assert(csr_s1 == {3'h0, rxc[t1], 3'h0, rx_err[t1], rx_eop[t1], rx_full[t1], nxt_v[t1], tx_busy[t1]});
    5'd21: assert(csr_s1 == crcp[t1][15:0]);
    5'd22: assert(csr_s1 == crcp[t1][31:16]);
    5'd25: assert(csr_s1 == {11'h0, crcn[t1]});
    5'd27: assert(csr_s1 == {12'h0, scfg[t1]});
    5'd28: assert(csr_s1 == {6'h0, daddr[t1]});
    default: ;
  endcase
end
// The value a csrr of stage 2 hands on: the CRC state and the data memory are answered in stage 2.
always @* if (f_pv) begin
  case (ir2[4:0])
    5'd23: assert(csr_q == crcs[t2][15:0]);
    5'd24: assert(csr_q == crcs[t2][31:16]);
    5'd29: assert(csr_q == dram_q);
    5'd30: assert(csr_q == dram_q);
    default: assert(csr_q == csrq2);
  endcase
end

// ------------------------------------------- part 5: writing the system registers that are storage
// A csrw that commits to one of these registers leaves the thread's register holding the value, in the width
// docs/isa.md gives, and the other fields of a register split in two unchanged. Together with part 4 this means that
// a value written reads back (masked to the register's width). Clocks in which the host issued a command are left out,
// because host commands also write some of these registers.
wire        f_csrw_now = v3 && csrw3;
always @(posedge clk) if (f_ok && !$past(cmd_pulse) && $past(f_csrw_now)) begin
  case ($past(csr3))
    5'd0:  begin assert(step[$past(t3)][15:0]  == $past(res3));
                 assert(step[$past(t3)][23:16] == $past(step[t3][23:16])); end
    5'd1:  begin assert(step[$past(t3)][23:16] == $past(res3[7:0]));
                 assert(step[$past(t3)][15:0]  == $past(step[t3][15:0])); end
    5'd2:  assert(init_r[$past(t3)] == $past(res3));
    5'd3:  begin assert(tcfg[$past(t3)] == $past(res3[7:0]));
                 assert(tickp[$past(t3)] == 1'b0); end                        // "Writing TCFG clears tick pending"
    5'd7:  begin assert(mbo[$past(t3)] == $past(res3));
                 assert(mbo_v[$past(t3)] == 1'b1); end
    5'd11: assert(pout[$past(t3)] == $past(res3));
    5'd12: assert(poe[$past(t3)]  == $past(res3));
    5'd13: assert(sout[$past(t3)] == $past(res3));
    5'd14: assert(soe[$past(t3)]  == $past(res3));
    5'd15: assert(txdn[$past(t3)] == $past(res3));
    5'd16: assert(txcn[$past(t3)] == $past(res3[4:0]));
    5'd17: assert(txcfg[$past(t3)] == $past(res3));
    5'd18: assert(rxcfg[$past(t3)] == $past(res3));
    5'd21: begin assert(crcp[$past(t3)][15:0]  == $past(res3));
                 assert(crcp[$past(t3)][31:16] == $past(crcp[t3][31:16])); end
    5'd22: begin assert(crcp[$past(t3)][31:16] == $past(res3));
                 assert(crcp[$past(t3)][15:0]  == $past(crcp[t3][15:0])); end
    5'd25: assert(crcn[$past(t3)] == $past(res3[4:0]));
    5'd27: assert(scfg[$past(t3)] == $past(res3[3:0]));
    default: ;
  endcase
end
