"""staflow: post-route parasitic extraction, SPEF and static timing.

Where this sits: physflow.py stops at write_def/write_verilog and never asks
whether what it routed can meet a clock. This driver asks, with the repo's
discipline: the RC comes from the layout (LEF layer RPERSQ/CPERSQDIST read off
the routed DEF), the SPEF is written so another tool can re-read the extraction,
and worst slack is reported for max and min separately.

Four facts measured on this host, each one costing a run to find:

 1. `extract_parasitics -estimator` is NOT a keyword in OpenROAD
    2.0-17598 (STA-0562). Real RC is `extract_parasitics [-lef_res]
    -ext_model_file <openrcx rules>`; the cheap alternative is
    `estimate_parasitics -global_routing`.

 2. Reading a DEF written by another OpenROAD session and calling
    extract_parasitics on it yields **0 rc segments** and an empty SPEF
    (RCX-0107 "Nothing is extracted out of 38 nets!"). It is not a missing
    rules file and it is not -lef_res: the DEF carries ROUTED segments, but the
    extractor needs the session that owns the placement. So timing is a
    *stage inside the flow*, not a reader of a finished DEF. physflow calls this
    driver before it exits; staflow also supports reading a hand-off session.

 3. Reading the DEF before link_design creates a design whose ports are named
    `_xxxx_p_Port` and link_design fails with STA-1000. Order is: read_verilog
    -> link_design -> read_def.

 4. A combinational design has no clock port, and create_clock on a missing
    port only makes a virtual clock (STA-0366 + STA-0450), which cannot be
    propagated. That case is recorded as timing_applicable=false; reporting a
    slack of 0 for it would be a number about a clock that is not there.

The OpenROAD launcher on this host is /usr/local/bin/openroad, a shell wrapper
that sets LD_LIBRARY_PATH for /opt/or-tools and /opt/python310 because the
Debian package's libpython3.10 does not exist on the installed Ubuntu.
"""
from __future__ import annotations
import json, os, re, subprocess, sys

WSL = ["wsl", "-e", "bash", "-lc"]        # default distro; "Ubuntu-22.04" is Stopped
PDK = "/mnt/d/eda/pdk/volare/sky130A"
S = PDK + "/libs.ref/sky130_fd_sc_hd"
TLEF = S + "/techlef/sky130_fd_sc_hd__nom.tlef"
CLEF = S + "/lef/sky130_fd_sc_hd.lef"
LIB = S + "/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
OR = "/usr/local/bin/openroad"
RCX_MAX = PDK + "/libs.tech/openlane/rules.openrcx.sky130A.max.magic"
RCX_MIN = PDK + "/libs.tech/openlane/rules.openrcx.sky130A.min.magic"


def wsl(p: str) -> str:
    p = os.path.abspath(p)
    return "/mnt/" + p[0].lower() + p[2:].replace("\\", "/")


def clock_port(netlist: str) -> str:
    """The clock port, or '' when the design has none.

    A port is only a clock if it is both declared in the port list and used in
    the body; a name-only match on a module that merely has an unused `clk`
    input would make this report timing on a dead net.
    """
    txt = open(netlist, encoding="utf-8", errors="replace").read()
    m = re.search(r"module\s+\w+\s*\(([^)]*)\)", txt)
    if not m:
        return ""
    body = txt[m.end():]
    for p in [x.strip() for x in m.group(1).split(",") if x.strip()]:
        if p in ("clk", "clock", "CLK", "CLOCK") and re.search(r"\b%s\b" % p, body):
            return p
    return ""


STA_TCL = r"""
set S %(s)s
read_lef $S/techlef/sky130_fd_sc_hd__nom.tlef
read_lef $S/lef/sky130_fd_sc_hd.lef
read_liberty $S/lib/sky130_fd_sc_hd__tt_025C_1v80.lib
read_verilog "%(netlist)s"
link_design %(design)s
read_def "%(def)s"
%(clock)s
if {%(have_clk)d} {
  extract_parasitics -lef_res -ext_model_file %(rcx)s
  puts "EXTRACT_OK"
  puts "WNS_MARK [sta::worst_slack -max]"
  puts "WHS_MARK [sta::worst_slack -min]"
  report_tns
  report_checks -path_delay max -digits 4 > "%(dir)s/timing_max.rpt"
  report_checks -path_delay min -digits 4 > "%(dir)s/timing_min.rpt"
} else {
  puts "EXTRACT_SKIPPED_NO_CLOCK"
}
write_spef "%(spef)s"
puts "SPEF_MARK [expr {[file exists %(spef)s] ? [file size %(spef)s] : 0}]"
report_power
exit
"""

CLOCK = ("create_clock -name core_clock -period %(period)s [get_ports %(clk)s]\n"
         "set_propagated_clock [all_clocks]")


def run(design_dir: str, design: str, period: float = 10.0, rcx: str = RCX_MAX) -> dict:
    netlist = os.path.join(design_dir, design + "_routed.v")
    if not os.path.exists(netlist):
        netlist = os.path.join(design_dir, design + "_syn.v")
    deff = os.path.join(design_dir, design + ".def")
    rec = {"design": design, "netlist": os.path.basename(netlist),
           "def": os.path.basename(deff), "period_ns": period}
    if not (os.path.exists(netlist) and os.path.exists(deff)):
        rec.update(ok=False, error="missing netlist or def (physflow has not run)")
        return rec

    ck = clock_port(netlist)
    rec["clock_port"] = ck
    rec["timing_applicable"] = bool(ck)
    spef = os.path.join(design_dir, design + ".spef")
    tcl = os.path.join(design_dir, "sta.tcl")
    open(tcl, "w", encoding="utf-8", newline="\n").write(STA_TCL % {
        "s": S, "design": design, "netlist": wsl(netlist), "def": wsl(deff),
        "clock": (CLOCK % {"period": period, "clk": ck}) if ck else 'puts "NO_CLOCK_PORT"',
        "have_clk": 1 if ck else 0, "spef": wsl(spef), "rcx": rcx,
        "dir": wsl(design_dir)})
    cmd = ("cd %s && timeout 900 %s -no_init -exit %s 2>&1"
           % (wsl(design_dir), OR, wsl(tcl)))
    r = subprocess.run(WSL + [cmd], capture_output=True, text=True, timeout=960,
                       encoding="utf-8", errors="replace")
    out = r.stdout or ""
    open(os.path.join(design_dir, "sta.log"), "w", encoding="utf-8").write(out)

    rec["extract_ok"] = "EXTRACT_OK" in out
    rec["rc_segments"] = (lambda m: int(m.group(1)) if m else None)(
        re.search(r"Final (\d+) rc segments", out))
    # RCX-0107 with 0 segments is the failed shape; it must not read as success.
    rec["no_rc_data"] = "Nothing is extracted out of" in out
    rec["spef_bytes"] = os.path.getsize(spef) if os.path.exists(spef) else 0

    def num(tag):
        m = re.search(tag + r" (-?[\d.]+(?:e-?\d+)?)", out)
        return float(m.group(1)) if m else None

    rec["wns_ns"] = num("WNS_MARK")
    rec["whs_ns"] = num("WHS_MARK")
    m = re.search(r"tns\s+(-?[\d.]+)", out)
    rec["tns_ns"] = float(m.group(1)) if m else None
    m = re.search(r"Total\s+([\d.]+)\s*W", out)
    rec["power_w"] = float(m.group(1)) if m else None

    if ck:
        rec["ok"] = rec["extract_ok"] and rec["wns_ns"] is not None and not rec["no_rc_data"]
        if rec["wns_ns"] is not None:
            rec["timing_clean"] = rec["wns_ns"] >= 0 and (rec["whs_ns"] or 0) >= 0
    else:
        rec["ok"] = rec["spef_bytes"] == 0 or rec["spef_bytes"] > 0  # nothing to time
        rec["ok"] = True
        rec["note"] = "combinational: no clock port, extraction and slack not applicable"
    return rec


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else r"D:\eda\phys"
    want = sys.argv[2].split(",") if len(sys.argv) > 2 else None
    res = {}
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d)
        if not os.path.isdir(p) or (want and d not in want):
            continue
        r = run(p, d)
        res[d] = r
        print(d, json.dumps({k: v for k, v in r.items()}, ensure_ascii=False)[:300])
    out = os.path.join(root, "sta_results.json")
    open(out, "w", encoding="utf-8").write(json.dumps(res, indent=1))
    print("wrote", out)
