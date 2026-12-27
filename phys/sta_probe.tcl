
read_lef /mnt/d/eda/pdk/volare/sky130A/libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef
read_lef /mnt/d/eda/pdk/volare/sky130A/libs.ref/sky130_fd_sc_hd/lef/sky130_fd_sc_hd.lef
read_liberty /mnt/d/eda/pdk/volare/sky130A/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib
read_def /mnt/d/eda/phys/mult8/mult8.def
puts "PORTS=[get_ports *]"
link_design mult8
puts "LINKED"
create_clock -name core_clock -period 10.0 [get_ports clk]
set_propagated_clock [all_clocks]
extract_parasitics
puts "EXTRACT_OK"
puts "WNS=[sta::worst_slack -max] WHS=[sta::worst_slack -min]"
report_tns
write_spef /tmp/mult8.spef
report_checks -path_delay max -digits 3
puts "DONE"
exit
