// An executable specification of the Rotor instruction set, written from docs/isa.md and not
// from src/pw_core.v. One instruction of one thread goes in, together with the state it can
// see; what it does to the state comes out. formal/isa_props.vh instantiates it next to the
// core and proves that the core's execute stage agrees with it for every instruction word and
// every state, so a mistake in either shows up as a failed assertion.
//
// What the specification is: for the instruction `ir` of a thread whose PC is `pc`, link
// register `lr` and flag `flag_i`, with `rd_v` and `rs_v` the contents of the registers the
// instruction names (bits 10:8 and 7:5), `tick_pend` the thread's tick-pending flag, `pins`
// the synchronised input pins and `csr_v` the value of the system register the instruction names
// (the system registers themselves are specified in isa_props.vh, one by one):
//   reg_we   the instruction writes register rd (bits 10:8) with reg_val
//   flag_we  it sets the flag to flag_val
//   lr_we    it sets the link register to pc + 1
//   halt     it stops the thread
//   csr_we   it writes the system register in bits 4:0 with rd_v
//   tick_cons / mbi_cons / rxd_cons   it consumes the tick, the host mailbox word, the received word
//   pc_next  the PC of the next instruction
module isa_spec (
    input  wire [15:0] ir,
    input  wire [15:0] rd_v,
    input  wire [15:0] rs_v,
    input  wire        flag_i,
    input  wire [7:0]  pc,
    input  wire [7:0]  lr,
    input  wire        tick_pend,
    input  wire [15:0] pins,
    input  wire [15:0] csr_v,
    output reg         reg_we,
    output reg  [15:0] reg_val,
    output reg         flag_we,
    output reg         flag_val,
    output reg         lr_we,
    output reg         halt,
    output reg         csr_we,
    output reg         tick_cons,
    output reg         mbi_cons,
    output reg         rxd_cons,
    output reg  [7:0]  pc_next
);
  wire [4:0]  opcode = ir[15:11];
  wire [7:0]  imm8   = ir[7:0];
  wire [3:0]  n      = ir[3:0];            // shift amount, bit number, pin number
  wire        lvl    = ir[4];              // pin level of tpin and wpin
  wire [4:0]  csrn   = ir[4:0];
  wire [7:0]  next   = pc + 8'd1;
  wire        pin_at_level = (pins[n] == lvl);
  wire [15:0] sext   = {{8{imm8[7]}}, imm8};

  always @* begin
    reg_we = 1'b0; reg_val = 16'h0; flag_we = 1'b0; flag_val = 1'b0; lr_we = 1'b0;
    halt = 1'b0; csr_we = 1'b0; tick_cons = 1'b0; mbi_cons = 1'b0; rxd_cons = 1'b0;
    pc_next = next;
    case (opcode)
      5'd0:  ;                                                                 // nop
      5'd1:  halt = 1'b1;                                                      // halt
      5'd2:  pc_next = lr;                                                     // ret
      5'd3:  if (tick_pend) tick_cons = 1'b1; else pc_next = pc;               // sync
      5'd4:  begin reg_we = 1'b1; reg_val = {8'h00, imm8}; end                 // ldi
      5'd5:  begin reg_we = 1'b1; reg_val = {imm8, rd_v[7:0]}; end             // ldh
      5'd6:  begin reg_we = 1'b1; reg_val = rd_v + sext; end                   // addi
      5'd7:  begin reg_we = 1'b1; reg_val = {8'h00, rd_v[7:0] & imm8}; end     // andi
      5'd8:  begin reg_we = 1'b1; reg_val = rd_v | {8'h00, imm8}; end          // ori
      5'd9:  begin reg_we = 1'b1; reg_val = rd_v ^ {8'h00, imm8}; end          // xori
      5'd10: begin reg_we = 1'b1; reg_val = rs_v; end                          // mov
      5'd11: begin reg_we = 1'b1; reg_val = rd_v + rs_v; end                   // add
      5'd12: begin reg_we = 1'b1; reg_val = rd_v - rs_v; end                   // sub
      5'd13: begin reg_we = 1'b1; reg_val = rd_v & rs_v; end                   // and
      5'd14: begin reg_we = 1'b1; reg_val = rd_v | rs_v; end                   // or
      5'd15: begin reg_we = 1'b1; reg_val = rd_v ^ rs_v; end                   // xor
      5'd16: begin reg_we = 1'b1; reg_val = rd_v << n; end                     // shli
      5'd17: begin reg_we = 1'b1; reg_val = rd_v >> n; end                     // shri
      5'd18: begin flag_we = 1'b1; flag_val = (rd_v == 16'h0000); end          // tz
      5'd19: begin flag_we = 1'b1; flag_val = rd_v[n]; end                     // tbit
      5'd20: begin flag_we = 1'b1; flag_val = (rd_v == rs_v); end              // teq
      5'd21: begin flag_we = 1'b1; flag_val = (rd_v < rs_v); end               // tltu
      5'd22: begin flag_we = 1'b1; flag_val = (rd_v == {8'h00, imm8}); end     // teqi
      5'd23: begin flag_we = 1'b1; flag_val = pin_at_level; end                // tpin
      5'd24: pc_next = imm8;                                                   // jmp
      5'd25: if (flag_i)  pc_next = imm8;                                      // bt
      5'd26: if (!flag_i) pc_next = imm8;                                      // bf
      5'd27: begin lr_we = 1'b1; pc_next = imm8; end                           // call
      5'd28: begin                                                             // djnz
        reg_we = 1'b1; reg_val = rd_v - 16'd1;
        if ((rd_v - 16'd1) != 16'h0000) pc_next = imm8;
      end
      5'd29: if (!pin_at_level) pc_next = pc;                                  // wpin
      5'd30: begin                                                             // csrr
        reg_we = 1'b1; reg_val = csr_v;
        mbi_cons = (csrn == 5'd6);
        rxd_cons = (csrn == 5'd19);
      end
      5'd31: csr_we = 1'b1;                                                    // csrw
    endcase
  end
endmodule
