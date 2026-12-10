source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
source $::env(SCRIPTS_DIR)/openroad/common/resizer.tcl
read_current_odb
set_dont_touch_objects
source $::env(SCRIPTS_DIR)/openroad/common/set_rc.tcl
estimate_parasitics -placement

if {[info exists ::env(MAX_FANOUT_CONSTRAINT)] &&
    $::env(MAX_FANOUT_CONSTRAINT) > 0} {
    # repair_design skips clocks; repair_clock_nets does not check fanout.
    # The per-net Resizer owns the buffer tree and checks the loaded SDC
    # and Liberty limits. The net is repaired on placement parasitics and then
    # routed, which adds wire RC: keep the margin the stock post-global-route
    # repair keeps on every other net (measured: with none, a routed clock
    # port net overshot the slew limit by 2 ps at the slow max-RC corner).
    set clock_nets [dict create]
    foreach clock [all_clocks] {
        foreach db_net [sta::find_clk_nets $clock] {
            dict set clock_nets $db_net 1
        }
    }
    foreach db_net [dict keys $clock_nets] {
        if {[$db_net isDoNotTouch] || [$db_net isConnectedByAbutment]} { continue }
        set net [sta::db_net_to_sta $db_net]
        log_cmd rsz::repair_net_cmd $net 0 $::env(GRT_DESIGN_REPAIR_MAX_SLEW_PCT) $::env(GRT_DESIGN_REPAIR_MAX_CAP_PCT)
    }
    source $::env(SCRIPTS_DIR)/openroad/common/dpl.tcl
    estimate_parasitics -placement
}

unset_dont_touch_objects
write_views
