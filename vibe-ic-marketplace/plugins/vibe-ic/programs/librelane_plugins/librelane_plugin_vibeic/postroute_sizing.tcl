source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
source $::env(SCRIPTS_DIR)/openroad/common/resizer.tcl
proc vic_say {line} { puts "PRR: $line" }
source [file join [file dirname [info script]] bounded_drive_strength.tcl]
read_current_odb
source $::env(SCRIPTS_DIR)/openroad/common/set_rc.tcl
set_propagated_clock [all_clocks]
set_dont_touch_objects
remove_fillers
estimate_parasitics -detailed_routing

# OpenSTA registers the command signature used by help. The newer API
# calls LibreLane's timing corner a scene; do not retry on a SPEF read error.
set spef_args $::sta::cmd_args(read_spef)
if {[regexp {\[-scene[[:space:]]} $spef_args]} {
    set spef_selector -scene
} elseif {[regexp {\[-corner[[:space:]]} $spef_args]} {
    set spef_selector -corner
} else {
    error "read_spef has no per-corner or per-scene selector"
}
foreach corner [lln::get_corner_names] {
    set matched 0
    foreach {pattern spef} $::env(VIBEIC_ROUTED_SPEFS) {
        if {[string match $pattern $corner]} {
            read_spef $spef_selector $corner $spef
            set matched 1
            break
        }
    }
    if {!$matched} {error "No routed SPEF for corner $corner"}
}

set sizing_args [list]
append_if_exists_argument sizing_args VIBEIC_PRR_LIMIT_SIZING_AREA -limit_sizing_area
append_if_exists_argument sizing_args VIBEIC_PRR_LIMIT_SIZING_LEAKAGE -limit_sizing_leakage
if {[llength $sizing_args]} {log_cmd set_opt_config {*}$sizing_args}

# Clock edits in a closing design-rule pass can leave a routed hold violation.
# Repair that violation with the same scoped reroute as its other edits.
set rules_only [expr {[info exists ::env(VIBEIC_PRR_DESIGN_RULES_ONLY)]
    && $::env(VIBEIC_PRR_DESIGN_RULES_ONLY)}]
if {$rules_only} {
    unset -nocomplain ::env(VIBEIC_PRR_SLEW_MARGIN_PCT) ::env(VIBEIC_PRR_CAP_MARGIN_PCT)
}

set rd_args [list -verbose]
append_if_exists_argument rd_args VIBEIC_PRR_MAX_WIRE_LENGTH -max_wire_length
append_if_exists_argument rd_args VIBEIC_PRR_SLEW_MARGIN_PCT -slew_margin
append_if_exists_argument rd_args VIBEIC_PRR_CAP_MARGIN_PCT -cap_margin
append_if_exists_argument rd_args VIBEIC_PRR_MAX_UTIL_PCT -max_utilization

proc vic_sizing_state {} {
    set cells [list]
    foreach inst [$::block getInsts] {
        lappend cells [list [$inst getName] [[$inst getMaster] getName] \
            [$inst getLocation] [$inst getOrient] [$inst getPlacementStatus]]
    }
    set nets [list]
    foreach net [$::block getNets] {
        set pins [list]
        foreach pin [$net getITerms] {
            lappend pins [list [[$pin getInst] getName] [[$pin getMTerm] getName]]
        }
        set ports [list]
        foreach port [$net getBTerms] {lappend ports [$port getName]}
        lappend nets [list [$net getName] [lsort $pins] [lsort $ports]]
    }
    return [list [lsort $cells] [lsort $nets]]
}

# The ECO journal also records repeated CLOCK type assignments by repair_design.
# Compare physical cells and connectivity so analysis metadata does not reroute.
set before_sizing [vic_sizing_state]
log_cmd repair_clock_nets
log_cmd repair_design {*}$rd_args

# On routed parasitics repair_design neither resizes drivers nor buffers a net
# whose Steiner estimate looks legal, so a weak driver whose routed load
# exceeds its slew limit survives unchanged (Resized 0). The routed SPEF is
# the measurement; let the bounded linked-Liberty drive-strength pass size it.
if {[info exists ::env(VIBEIC_PRR_BOUNDED_DRIVE_STRENGTH)]
    && $::env(VIBEIC_PRR_BOUNDED_DRIVE_STRENGTH)
    && [dict size [vic_slew_violating_nets gate]] > 0} {
    vic_say "routed max slew remains after repair_design: trying bounded linked-Liberty drive strength"
    vic_bounded_drive_strength
}

if {!$rules_only} {
    if {[info exists ::env(VIBEIC_PRR_RECOVER_POWER_PCT)]} {
        set power_args [list -recover_power $::env(VIBEIC_PRR_RECOVER_POWER_PCT)]
        append_if_exists_argument power_args VIBEIC_PRR_MAX_UTIL_PCT -max_utilization
        log_cmd repair_timing {*}$power_args
    }
    set setup_args [list -setup -verbose \
        -setup_margin $::env(VIBEIC_PRR_SETUP_MARGIN) \
        -max_buffer_percent $::env(VIBEIC_PRR_SETUP_MAX_BUFFER_PCT)]
    if {$::env(VIBEIC_PRR_SETUP_SEQUENCE) ne "default"} {
        lappend setup_args -sequence $::env(VIBEIC_PRR_SETUP_SEQUENCE)
    }
    append_if_exists_argument setup_args VIBEIC_PRR_SETUP_REPAIR_TNS_PCT -repair_tns
    append_if_exists_argument setup_args VIBEIC_PRR_MAX_UTIL_PCT -max_utilization
    log_cmd repair_timing {*}$setup_args
}

if {!$rules_only || [worst_slack -min] < 0} {
    set hold_args [list -hold -verbose \
        -setup_margin $::env(VIBEIC_PRR_SETUP_MARGIN) \
        -hold_margin $::env(VIBEIC_PRR_HOLD_MARGIN) \
        -max_buffer_percent $::env(VIBEIC_PRR_HOLD_MAX_BUFFER_PCT)]
    append_if_exists_argument hold_args VIBEIC_PRR_MAX_UTIL_PCT -max_utilization
    log_cmd repair_timing {*}$hold_args
}

set changed [expr {$before_sizing ne [vic_sizing_state]}]

# The closing pass keeps the routed design: it legalizes its own edits and
# drops the wires of the nets those edits touch, so the native router routes
# those nets alone and antenna repair cannot load a net this pass did not open.
proc vic_scoped_unroute {before} {
    lassign $before cells_before nets_before
    set cell_at [dict create]
    foreach cell $cells_before {dict set cell_at [lindex $cell 0] $cell}
    set net_at [dict create]
    foreach net $nets_before {dict set net_at [lindex $net 0] $net}
    lassign [vic_sizing_state] cells_after nets_after
    set dirty [dict create]
    foreach cell $cells_after {
        set name [lindex $cell 0]
        if {[dict exists $cell_at $name] && [dict get $cell_at $name] eq $cell} {continue}
        foreach pin [[$::block findInst $name] getITerms] {
            set net [$pin getNet]
            if {$net ne "NULL"} {dict set dirty [$net getName] 1}
        }
    }
    foreach net $nets_after {
        set name [lindex $net 0]
        if {![dict exists $net_at $name] || [dict get $net_at $name] ne $net} {
            dict set dirty $name 1
        }
    }
    set dropped 0
    dict for {name _} $dirty {
        set net [$::block findNet $name]
        if {[$net isSpecial] || [$net getSigType] in {POWER GROUND}} {continue}
        set wire [$net getWire]
        if {$wire ne "NULL"} {
            odb::dbWire_destroy $wire
            incr dropped
        }
    }
    return [list [dict size $dirty] $dropped]
}

if {$changed && $rules_only} {
    if {[catch {source $::env(SCRIPTS_DIR)/openroad/common/dpl.tcl} err]} {
        vic_say "design-rule repair not adopted: its cells have no legal placement: $err"
        # The step keeps its input views when it reports no change.
        utl::metric_integer $::env(VIBEIC_PRR_CHANGE_METRIC) 0
        unset_dont_touch_objects
        write_views
        exit 0
    }
    lassign [vic_scoped_unroute $before_sizing] touched dropped
    vic_say "design-rule repair touched $touched net(s); $dropped routed net(s) reopened"
    utl::metric_integer vibeic__postroute__reopened_nets $dropped
}
utl::metric_integer $::env(VIBEIC_PRR_CHANGE_METRIC) $changed

# A full reroute lets the router move neighbors that a scoped ECO route freezes.
if {$changed && !$rules_only} {
    foreach net [$::block getNets] {
        if {![$net isSpecial] && [$net getSigType] ni {POWER GROUND}} {
            set wire [$net getWire]
            if {$wire ne "NULL"} {odb::dbWire_destroy $wire}
        }
    }
}
unset_dont_touch_objects
write_views
