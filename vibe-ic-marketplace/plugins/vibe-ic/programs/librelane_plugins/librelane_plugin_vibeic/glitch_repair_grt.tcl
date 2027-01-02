# The stock global routing step with the windows of VIBEIC_GVR_AVOID (um) closed on every signal layer
# but the top one, so the reopened nets go around them.
source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
read_current_odb
source $::env(SCRIPTS_DIR)/openroad/common/dpl_cell_pad.tcl

set_propagated_clock [all_clocks]

set gvr_bottom [[$::tech findLayer $::env(RT_MIN_LAYER)] getRoutingLevel]
set gvr_top [[$::tech findLayer $::env(RT_MAX_LAYER)] getRoutingLevel]
foreach {x1 y1 x2 y2} $::env(VIBEIC_GVR_AVOID) {
    for {set level $gvr_bottom} {$level < $gvr_top} {incr level} {
        set_global_routing_region_adjustment [list $x1 $y1 $x2 $y2] \
            -layer [[$::tech findRoutingLayer $level] getName] -adjustment 1.0
    }
    puts "GVR: window \[$x1, $y1, $x2, $y2\] um closed to the reopened nets on routing levels $gvr_bottom to [expr {$gvr_top - 1}]"
}

# A net that ends inside a closed window still has to enter it.
set ::env(GRT_ALLOW_CONGESTION) 1
source $::env(SCRIPTS_DIR)/openroad/common/grt.tcl

source $::env(SCRIPTS_DIR)/openroad/common/set_rc.tcl
estimate_parasitics -global_routing

write_views
