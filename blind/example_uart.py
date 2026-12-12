"""Example: send 0x55 and 0xA3 on UART with the existing program and decode them with sigrok."""
from harness import Bench, step_defs, ROOT
import os

b = Bench()
src = open(os.path.join(ROOT, "programs", "uart_tx.pws")).read()
b.load(0, src, step_defs(64))                  # one bit = 64 clocks
b.start(0b0001)
b.run(300)
for byte in (0x55, 0xA3):
    b.send(0, byte)
    b.run(1000)
print(b.decode([("uo", 0)], "uart:rx=0:baudrate=781250", "uart=rx-data", rate=50_000_000))
