# probe (not part of check): write pointer 0x00 then repeated-start read, and a config write, to see what sigrok's lm75 does
import os,sys
sys.path.insert(0,'.')
from check import *
b=Bench(); b.own_pins({}); b.load(0,open(os.path.join(ROOT,"programs","i2c_master.pws")).read(),step_defs(PERIOD)); b.start(1); b.run(400)
dev=Lm75Slave({0x48},{0x48:(0x19,0x80)})
def cmd(c,d=0):
    b.send(0,(c<<8)|d); b.run(PERIOD*4*11+600,device=dev); return b.recv(0)
cmd(1);print(cmd(2,0x90));print(cmd(2,0x00));cmd(1);print(cmd(2,0x91));cmd(3);cmd(4);cmd(5)
b.run(300,device=dev)
cmd(1);cmd(2,0x90);cmd(2,0x01);cmd(2,0x18);cmd(5)
print(dev.writes)
print("\n".join(b.decode([("bus",0),("bus",1)],"i2c:scl=0:sda=1,lm75","lm75=celsius:warnings:text",rate=RATE)))
