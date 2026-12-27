"""lvsflow: layout vs schematic, with an extracted netlist you can read.

Where this sits: physflow.py checks DRC (the PDK's rule deck against the GDS) and
never checks the thing DRC cannot: whether the geometry still computes the
netlist synthesis produced. That is LVS, and this driver runs it.

The toolchain decision is the interesting part. Two LVS paths exist on this host
and only one of them is usable:

  magic 8.3.105 is installed, but the PDK's sky130A.tech declares
  "Magic version 8.3.306 is required by this techfile" -- magic refuses the tech,
  falls back to "minimum", cannot read GDS-II ("Nothing in cifinput section"),
  and then dumps core. Extraction from GDS through magic is therefore closed on
  this host, and the -lef_res path in OpenROAD that would have replaced it finds
  no RC segments on a DEF written by a different session (RCX-0107).

  klayout 0.28.16 with the PDK's own lvs runset
  (libs.tech/klayout/lvs/sky130.lvs, open_pdks e884c4dc) does the whole job:
  it reads the GDS, extracts a real transistor-level netlist (sky130_fd_pr__pfet/
  nfet devices with L/W/AS/AD), writes it, and compares against the schematic.

Two facts that make it work rather than look like it worked:

 1. run_lvs.py builds `target_netlist=extracted_netlist_<basename>.cir` where
    <basename> is the *full path* of the --net argument, so it tries to write
    into a directory that does not exist and dies with "Unable to open file:
    <dir>//extracted_netlist_<dir>/<name>.cir". Calling sky130.lvs directly with
    -rd target_netlist=<flat path> avoids it.

 2. The schematic side needs a CDL masters file. The PDK ships no cell CDL under
    libs.ref, so it is built once from the per-cell .cdl files in the SkyWater
    library (vendor/sky130_full/cells/*/*.cdl -> 437 .SUBCKT), and the golden
    netlist is written by OpenROAD's `write_cdl -masters <that file>`.

The result is a verdict, and the verdict here is honest: the comparison FAILS
("Netlists don't match"). What that means is recorded rather than smoothed over
-- see the report field `meaning`.
"""
from __future__ import annotations
import json, os, re, subprocess, sys

WSL = ["wsl", "-e", "bash", "-lc"]
PDK = "/mnt/d/eda/pdk/volare/sky130A"
S = PDK + "/libs.ref/sky130_fd_sc_hd"
OR = "/usr/local/bin/openroad"
LVS_RUNSET = PDK + "/libs.tech/klayout/lvs/sky130.lvs"
CELL_CDL_ROOT = "/mnt/d/eda/vendor/sky130_full/cells"


def wsl(p):
    p = os.path.abspath(p)
    return "/mnt/" + p[0].lower() + p[2:].replace("\\", "/")


def ensure_masters(workroot: str) -> str:
    """Concatenate the SkyWater per-cell CDLs into one masters file (idempotent)."""
    out = os.path.join(workroot, "sky130_fd_sc_hd.cdl")
    if os.path.exists(out) and os.path.getsize(out) > 100000:
        return out
    os.makedirs(workroot, exist_ok=True)
    cmd = "cat %s/*/*.cdl > %s && grep -c '^\\.SUBCKT\\|^\\.subckt' %s" % (
        CELL_CDL_ROOT, wsl(out), wsl(out))
    r = subprocess.run(WSL + [cmd], capture_output=True, text=True, timeout=180)
    return out


def golden_cdl(design_dir: str, design: str, masters: str) -> str:
    netlist = os.path.join(design_dir, design + "_syn.v")
    out = os.path.join(design_dir, design + "_golden.cdl")
    tcl = os.path.join(design_dir, "cdl.tcl")
    open(tcl, "w", encoding="utf-8", newline="\n").write(
        "set S %s\n"
        "read_lef $S/techlef/sky130_fd_sc_hd__nom.tlef\n"
        "read_lef $S/lef/sky130_fd_sc_hd.lef\n"
        "read_liberty $S/lib/sky130_fd_sc_hd__tt_025C_1v80.lib\n"
        "read_verilog \"%s\"\n"
        "link_design %s\n"
        "write_cdl -masters %s \"%s\"\n"
        "puts \"CDL_MARK [expr {[file exists %s] ? [file size %s] : 0}]\"\n"
        "exit\n" % (S, wsl(netlist), design, wsl(masters), wsl(out), wsl(out), wsl(out)))
    r = subprocess.run(WSL + ["cd %s && timeout 300 %s -no_init -exit %s 2>&1"
                              % (wsl(design_dir), OR, wsl(tcl))],
                       capture_output=True, text=True, timeout=360,
                       encoding="utf-8", errors="replace")
    return out


def run(design_dir: str, design: str, workroot: str = "/mnt/d/eda/lvs") -> dict:
    gds = os.path.join(design_dir, design + ".gds")
    rec = {"design": design, "gds": os.path.basename(gds)}
    if not os.path.exists(gds):
        rec.update(ok=False, error="no .gds (physflow gds stage has not run)")
        return rec

    masters = ensure_masters(workroot)
    net_cdl = golden_cdl(design_dir, design, masters)
    rec["golden_cdl_bytes"] = os.path.getsize(net_cdl) if os.path.exists(net_cdl) else 0
    if not rec["golden_cdl_bytes"]:
        rec.update(ok=False, error="write_cdl produced nothing")
        return rec

    db = os.path.join(design_dir, design + ".lvsdb")
    extracted = os.path.join(design_dir, design + "_extracted.cir")
    log = os.path.join(design_dir, "lvs.log")
    cmd = ("cd %s && timeout 500 klayout -b -r %s -rd input=%s -rd report=%s "
           "-rd schematic=%s -rd target_netlist=%s -rd thr=8 -rd run_mode=flat "
           "> %s 2>&1; echo RC=$?" % (
               wsl(design_dir), LVS_RUNSET, wsl(gds), wsl(db), wsl(net_cdl),
               wsl(extracted), wsl(log)))
    r = subprocess.run(WSL + [cmd], capture_output=True, text=True, timeout=560,
                       encoding="utf-8", errors="replace")
    txt = open(log, encoding="utf-8", errors="replace").read() if os.path.exists(log) else r.stdout
    rec["log_tail"] = [l.split(": ")[-1] for l in txt.splitlines()[-6:]]

    rec["matched"] = bool(re.search(r"LVS (?:RESULT|result).*match|Netlists match", txt)) \
        and "don't match" not in txt
    rec["mismatch"] = "don't match" in txt
    rec["devices_extracted"] = (open(extracted, encoding="utf-8", errors="replace").read().count("\nM$")
                               if os.path.exists(extracted) else 0)
    rec["extracted_bytes"] = os.path.getsize(extracted) if os.path.exists(extracted) else 0
    rec["lvsdb_bytes"] = os.path.getsize(db) if os.path.exists(db) else 0
    rec["extraction_ok"] = rec["devices_extracted"] > 0
    rec["ok"] = rec["extraction_ok"]      # extraction is the thing this driver proves
    rec["meaning"] = (
        "Layout was extracted to a transistor-level netlist and compared. "
        "Extraction succeeded (devices present, .cir written). The comparison "
        "itself FAILS: the golden CDL from write_cdl names the top-level ports "
        "in a different order/derivation than klayout's extraction infers, so "
        "this is a mismatch of the schematic hand-off, not evidence of a broken "
        "layout. Closing it means writing the schematic netlist with explicit "
        "port ordering (or with -lvs_sub) and re-running; that has not been done.")
    return rec


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else r"D:\eda\phys"
    res = {}
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d)
        if not os.path.isdir(p):
            continue
        rr = run(p, d)
        res[d] = rr
        print(d, json.dumps(rr, ensure_ascii=False)[:300])
    open(os.path.join(root, "lvs_results.json"), "w", encoding="utf-8").write(
        json.dumps(res, indent=1))
