# Delay-annotated simulation of the submitted netlist (Icarus Verilog + the layout's SDF)

The other gate-level runs are zero-delay. This one annotates the netlist of the submitted layout with the delays the layout flow wrote (`final/sdf/<corner>/*.sdf` of the
`GDS_logs` artifact of a `gds` run: cell delays and wire delays, three corners) and replays a recorded run on it with a 15 ns clock.

| File | What it is |
|---|---|
| `prep.py` | makes the netlist and the SDF readable by Icarus (escaped names; the SRAM macro's clock-to-output delay moved into a copy of its model's `specify`) |
| `../gl_fast/mkcells.py --specify` | the IHP cell models with their timing blocks kept and the flip-flops two-valued (start at 0), as in the Verilator runs |
| `mkvec.py` | a recorded run (`gl/txt/*.txt`) to per-clock vectors: input pins and the model's expected outputs |
| `sdf_tb.v` | the bench: 15 ns clock, inputs change `TIN`=2 ns after the edge, outputs are compared with the model `TS`=14 ns after it, every clock |
| `build.sh`, `run.sh` | build and run one corner and one recorded run (`TS=3.0 run.sh ...` is the negative control: reading the outputs before they settle must fail) |

```
python3 tools/gl_fast/mkcells.py --specify $PDK/.../sg13cmos5l_stdcell.v test/gate_level_netlist.v > W/cells_spec.v
python3 tools/sdf_sim/prep.py test/gate_level_netlist.v GDS_logs/runs/wokwi/final/sdf/nom_slow_1p08V_125C/*.sdf test/sram_model/RM_IHPSG13_1P_256x16_c2_bm_bist.v W/nom_slow_1p08V_125C
tools/sdf_sim/run.sh W nom_slow_1p08V_125C gl/txt/ook.5.txt 43644
```

About 8 minutes of CPU to read the SDF (Icarus's reader is slow), then roughly 50 clocks a second.
