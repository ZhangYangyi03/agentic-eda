"""dftflow: real scan insertion, not a full-scan *assumption*.

testflow.py computes stuck-at coverage under an assumption it states out loud:
latches are treated as pseudo-inputs and pseudo-outputs, "full-scan style".
That is a claim about controllability, not a circuit. This driver replaces the
assumption with the circuit: OpenROAD rewrites each flip-flop into a scan
flip-flop, stitches a chain, and the chain is written back out as a netlist
testflow can fault-simulate.

Four facts measured on this host (OpenROAD v2.0-17598), each one costing a run:

 1. `insert_dft` with no clock in the session produces "Number of chains: 0"
    and rewrites nothing -- while still printing DFT_DONE. Silent no-op.
    `create_clock` must come first, before scan_replace.

 2. The order is scan_replace -> (set_dft_config) -> preview_dft -> insert_dft.
    scan_replace is what maps the liberty `test_cell` group; running insert_dft
    without it gives WARNING DFT-0007 "Cell '_60_' is not a scan cell. Can't use
    it for scan architect" for every flop and again zero chains.

 3. sky130_fd_sc_hd ships scan flops whose liberty cell has a `test_cell` group
    (sdfxtp/sdfrtp/sedfxtp/... 24 of them); yosys maps to plain dfxtp, so the
    replacement set exists and is found. lfsr16: 16 dfxtp -> 16 sdfxtp,
    one chain of 16 bits.

 4. A purely combinational benchmark (adder8, prio32, mult8) has no flop at all,
    so DFT is not applicable; that is recorded as such rather than as
    "0 chains, ok".

The chain written here is what makes testflow's coverage number mean something:
the same faults, on a netlist where the latch state is actually reachable from
a pin.
"""
from __future__ import annotations
import json, os, re, subprocess, sys

WSL = ["wsl", "-e", "bash", "-lc"]
PDK = "/mnt/d/eda/pdk/volare/sky130A"
S = PDK + "/libs.ref/sky130_fd_sc_hd"
OR = "/usr/local/bin/openroad"

DFT_TCL = r"""
set S %(s)s
read_lef $S/techlef/sky130_fd_sc_hd__nom.tlef
read_lef $S/lef/sky130_fd_sc_hd.lef
read_liberty $S/lib/sky130_fd_sc_hd__tt_025C_1v80.lib
read_verilog "%(netlist)s"
link_design %(design)s
create_clock -name %(clock_name)s -period %(period)s [get_ports %(clk)s]
scan_replace
puts "SCAN_REPLACE_DONE"
set_dft_config -max_length %(maxlen)d
preview_dft
insert_dft
puts "INSERT_DONE"
write_verilog "%(out)s"
puts "WROTE [expr {[file exists %(out)s] ? [file size %(out)s] : 0}]"
exit
"""


def wsl(p):
    p = os.path.abspath(p)
    return "/mnt/" + p[0].lower() + p[2:].replace("\\", "/")


def _clock_and_flops(netlist):
    txt = open(netlist, encoding="utf-8", errors="replace").read()
    m = re.search(r"module\s+\w+\s*\(([^)]*)\)", txt)
    ports = [p.strip() for p in m.group(1).split(",")] if m else []
    ck = next((p for p in ports if p in ("clk", "clock", "CLK", "CLOCK")), "")
    flops = len(re.findall(r"sky130_fd_sc_hd__(?:s?df[a-z0-9]*|dlx[a-z0-9]*)", txt))
    return ck, flops


def run(design_dir: str, design: str, period: float = 10.0, maxlen: int = 16) -> dict:
    netlist = os.path.join(design_dir, design + "_syn.v")
    rec = {"design": design, "netlist": os.path.basename(netlist)}
    if not os.path.exists(netlist):
        rec.update(ok=False, error="no _syn.v (physflow synth stage has not run)")
        return rec
    ck, flops = _clock_and_flops(netlist)
    rec["flops_in_netlist"] = flops
    rec["clock_port"] = ck
    if not flops:
        rec.update(ok=False, applicable=False,
                   note="combinational design: no flip-flop, scan insertion not applicable")
        return rec
    if not ck:
        rec.update(ok=False, applicable=False, error="flops present but no clock port")
        return rec

    out = os.path.join(design_dir, design + "_scanned.v")
    tcl = os.path.join(design_dir, "dft.tcl")
    open(tcl, "w", encoding="utf-8", newline="\n").write(DFT_TCL % {
        "s": S, "design": design, "netlist": wsl(netlist), "out": wsl(out),
        "clk": ck, "clock_name": "core_clock", "period": period, "maxlen": maxlen})
    cmd = "cd %s && timeout 400 %s -no_init -exit %s 2>&1" % (
        wsl(design_dir), OR, wsl(tcl))
    r = subprocess.run(WSL + [cmd], capture_output=True, text=True, timeout=460,
                       encoding="utf-8", errors="replace")
    log = r.stdout or ""
    open(os.path.join(design_dir, "dft.log"), "w", encoding="utf-8").write(log)

    rec["scan_replace_ok"] = "SCAN_REPLACE_DONE" in log
    m = re.search(r"Number of chains: (\d+)", log)
    rec["chains"] = int(m.group(1)) if m else None
    m = re.search(r"Scan chain '(\w+)' has (\d+) cells", log)
    if m:
        rec["chain_name"], rec["chain_cells"] = m.group(1), int(m.group(2))
    rec["not_scan_cell_warnings"] = log.count("is not a scan cell")
    rec["wrote_bytes"] = os.path.getsize(out) if os.path.exists(out) else 0
    if os.path.exists(out):
        txt = open(out, encoding="utf-8", errors="replace").read()
        rec["scan_cells_in_netlist"] = len(re.findall(r"sky130_fd_sc_hd__s[a-z]*df", txt))
        rec["plain_flops_left"] = len(re.findall(r"sky130_fd_sc_hd__dfxt?p?_\d", txt))
    # A run that printed INSERT_DONE but produced zero chains is the silent
    # no-op this whole driver exists to catch; it must not read as ok.
    rec["ok"] = bool(rec.get("chains"))
    return rec


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else r"D:\eda\phys"
    res = {}
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d)
        if not os.path.isdir(p):
            continue
        r = run(p, d)
        res[d] = r
        print(d, json.dumps(r, ensure_ascii=False)[:260])
    open(os.path.join(root, "dft_results.json"), "w", encoding="utf-8").write(
        json.dumps(res, indent=1))
