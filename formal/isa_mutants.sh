#!/bin/sh
# The instruction-set proof must fail on deliberately wrong RTL. Each line below replaces one exact text of
# src/pw_core.v (in the built copy only; the chip sources are not touched) and formal/isa.sh must then
# NOT prove. Writes formal/isa_mutants.log.
#   formal/isa_mutants.sh [name ...]
set -u
here=$(cd "$(dirname "$0")" && pwd)
log=$here/isa_mutants.log
only="$*"
n=0; caught=0
{ echo "# isa proof mutants: each wrong RTL must make formal/isa.sh fail"
  echo "# date:       $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "# git HEAD:   $(git -C "$here/.." rev-parse HEAD 2>/dev/null || echo unknown)"
  echo; } > "$log"
while IFS='|' read -r name from to; do
  case "$name" in ''|'#'*) continue ;; esac
  if [ -n "$only" ] && ! echo " $only " | grep -q " $name "; then continue; fi
  n=$((n + 1))
  rc=0
  ISA_LOG= ISA_WORK="$here/build_isa_$name" ISA_MUTANT_FROM="$from" ISA_MUTANT_TO="$to" "$here/isa.sh" > "$here/build_isa_$name.out" 2>&1 || rc=$?
  if [ "$rc" = 0 ]; then
    echo "NOT CAUGHT  $name   ('$from' -> '$to')" | tee -a "$log"
  elif [ "$rc" = 3 ]; then
    echo "BAD SITE    $name   (the text to replace is not in src/pw_core.v exactly once)" | tee -a "$log"
  else
    caught=$((caught + 1))
    echo "caught      $name" | tee -a "$log"
  fi
  rm -rf "$here/build_isa_$name" "$here/build_isa_$name.out"
done <<'EOF'
sub_swapped|res = opd - ops;|res = ops - opd;
ldh_wrong_half|res = {imm8, opd[7:0]};|res = {imm8, opd[15:8]};
andi_keeps_upper|res = opd & {8'h0, imm8};|res = opd & {8'hFF, imm8};
shli_amount|res = opd << imm8[3:0];|res = opd << imm8[2:0];
shri_amount|res = opd >> imm8[3:0];|res = opd >> imm8[4:1];
tltu_or_equal|fval = (opd < ops);|fval = (opd <= ops);
tbit_index|fval = opd[imm8[3:0]];|fval = opd[imm8[2:0]];
bt_inverted|OP_BT:   if (flag[t2])  npc = imm8;|OP_BT:   if (!flag[t2]) npc = imm8;
djnz_compare|if (res != 16'h0) npc = imm8;|if (res == 16'h0) npc = imm8;
call_target|OP_CALL: begin setlr = 1'b1; npc = imm8; end|OP_CALL: begin setlr = 1'b1; npc = pc2n; end
wpin_inverted|OP_WPIN: if (!phit) npc = pc2;|OP_WPIN: if (phit) npc = pc2;
sync_no_wait|else npc = pc2;|else npc = pc2n;
link_value|if (setlr3) lr[t3] <= pc[t3] + 8'd1;|if (setlr3) lr[t3] <= pc[t3] + 8'd2;
ret_target|OP_RET:  npc = lr[t2];|OP_RET:  npc = pc2n;
addi_zero_extended|res = opd + {{8{imm8[7]}}, imm8};|res = opd + {8'h0, imm8};
teqi_low_byte|fval = (opd == {8'h0, imm8});|fval = (opd[7:0] == imm8);
read_wrong_register|opd2 <= regs[{t1, ir1[10:8]}];|opd2 <= regs[{t1, ir1[7:5]}];
read_wrong_source|ops2 <= regs[{t1, ir1[7:5]}];|ops2 <= regs[{t1, ir1[4:2]}];
halt_does_not_stop|if (halt3)  run[t3] <= 1'b0;|if (halt3)  run[t3] <= 1'b1;
tid_wrong|CSR_TID:   csr_s1 = {14'h0, t1};|CSR_TID:   csr_s1 = {14'h0, t0};
poe_reads_pout|CSR_POE:   csr_s1 = poe[t1b];|CSR_POE:   csr_s1 = pout[t1b];
tz_low_byte|fval = (opd == 16'h0); end|fval = (opd[7:0] == 8'h0); end
xor_is_or|OP_XOR:  begin res = opd ^ ops;|OP_XOR:  begin res = opd | ops;
fetch_address|wire [7:0]  fpc = v3 ? npc3 : pc[t3];|wire [7:0]  fpc = v3 ? npc3 : pc[t3] + 8'd1;
csrw_wrong_source|OP_CSRW: begin res = opd; csrw = 1'b1; end|OP_CSRW: begin res = ops; csrw = 1'b1; end
ldi_shifted|OP_LDI:  begin res = {8'h0, imm8};|OP_LDI:  begin res = {7'h0, imm8, 1'b0};
mov_wrong_operand|OP_MOV:  begin res = ops;|OP_MOV:  begin res = opd;
flag_not_written|if (setf3)  flag[t3] <= fval3;|if (setf3)  flag[t3] <= flag[t3];
pc_not_written|pc[t3] <= npc3;|pc[t3] <= pc[t3];
register_wrong_thread|regs[{t3, rd3}] <= res3;|regs[{t2, rd3}] <= res3;
crc_state_low_word|CSR_CRCSL) ? crcs[t2][15:0] : crcs[t2][31:16];|CSR_CRCSL) ? crcs[t2][31:16] : crcs[t2][15:0];
steph_keeps_wrong_bits|CSR_STEPH: step[g] <= {res3[7:0], step[g][15:0]};|CSR_STEPH: step[g] <= {res3[7:0], step[g][23:8]};
tcfg_loses_bit7|tcfg[g]  <= res3[7:0];|tcfg[g]  <= res3[6:0];
mbxo_not_marked_full|mbo_v[g] <= 1'b1;|mbo_v[g] <= 1'b0;
pout_gets_old_value|CSR_POUT: begin pout[g] <= res3; sout[g] <= res3; end|CSR_POUT: begin pout[g] <= pout[g]; sout[g] <= res3; end
txn_width|txcn[g] <= res3[4:0];|txcn[g] <= res3[3:0];
scfg_bits|CSR_SCFG:  scfg[g] <= res3[3:0];|CSR_SCFG:  scfg[g] <= res3[2:0];
crcph_overwrites_low|CSR_CRCPH: crcp[g] <= {res3, crcp[g][15:0]};|CSR_CRCPH: crcp[g] <= {res3, res3};
EOF
echo "# $caught of $n wrong RTL variants made the proof fail" | tee -a "$log"
[ "$caught" = "$n" ]
