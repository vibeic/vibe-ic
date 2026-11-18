# vibe-ic OpenROAD.VibeicTransientIR: the vibeic/OpenROAD fork's transient PSM
# solve on IRDropReport's basis (the step's ODB, SDC, SPEF and resistance),
# every power and ground net at its voltage.
source $::env(SCRIPTS_DIR)/openroad/common/io.tcl

read_current_odb

source $::env(SCRIPTS_DIR)/openroad/common/set_power_nets.tcl
source $::env(SCRIPTS_DIR)/openroad/common/set_rc.tcl

read_spef $::env(CURRENT_SPEF_DEFAULT_CORNER)

set vsrc_files [dict create]
if { [info exists ::env(VSRC_LOC_FILES)] } {
    set vsrc_files $::env(VSRC_LOC_FILES)
}

# Vectorless bound, solved before any trace is read: OpenSTA's global activity
# makes every non-clock pin toggle once per clock cycle (clock pins keep their
# two edges), and PSM's vectorless profile puts each instance's whole cycle
# charge into one time step, every instance in the same step.
if { [info exists ::env(_VIBEIC_BOUND_PERIOD)] } {
    set_power_activity -global -activity 1
    puts "%OL_CREATE_REPORT transient_ir_bound.rpt"
    foreach {nets voltage} [list $::env(VDD_NETS) $::env(LIB_VOLTAGE) $::env(GND_NETS) 0] {
        foreach net $nets {
            set_pdnsim_net_voltage -net $net -voltage $voltage
            set arg_list [list -net $net -transient -period $::env(_VIBEIC_BOUND_PERIOD) \
                -steps $::env(_VIBEIC_BOUND_STEPS) -num_periods $::env(_VIBEIC_BOUND_PERIODS) \
                -current_duty [expr {2.0 / $::env(_VIBEIC_BOUND_STEPS)}]]
            if { [dict exists $vsrc_files $net] } {
                lappend arg_list -vsrc [dict get $vsrc_files $net]
            }
            if { [info exists ::env(VIBEIC_DECAP_CAP)] } {
                lappend arg_list -decap_cap \
                    [expr {$::env(VIBEIC_DECAP_CAP) / [sta::capacitance_ui_sta 1.0]}]
            }
            puts "=== VIBEIC_TRANSIENT_BOUND $net"
            log_cmd analyze_power_grid {*}$arg_list
        }
    }
    puts "%OL_END_REPORT"
    unset_power_activity -global
}

set window_settings [list ""]
if { [info exists ::env(_VIBEIC_ACTIVITY_WINDOW_SETTINGS)] } {
    set window_settings $::env(_VIBEIC_ACTIVITY_WINDOW_SETTINGS)
}
puts "%OL_CREATE_REPORT transient_ir.rpt"
set window_index 0
foreach settings $window_settings {
    if {$settings ne ""} {
        source $settings
        puts "=== VIBEIC_TRANSIENT_WINDOW $window_index $::env(_VIBEIC_PERIOD)"
        utl::push_metrics_stage "{}__window:$window_index"
    }
    if { [info exists ::env(_VIBEIC_ACTIVITY_CURRENT_TCL)] } {
        source $::env(_VIBEIC_ACTIVITY_CURRENT_TCL)
    }
    if { [info exists ::env(_VIBEIC_FULL_TRACE_MEAN_POWER)] } {
        source $::env(_VIBEIC_FULL_TRACE_MEAN_POWER)
    } elseif { [info exists ::env(_VIBEIC_ACTIVITY_MEAN_POWER)] } {
        source $::env(_VIBEIC_ACTIVITY_MEAN_POWER)
    }
if { ![info exists ::env(_VIBEIC_BOUND_ONLY)] } {
foreach {nets voltage} [list $::env(VDD_NETS) $::env(LIB_VOLTAGE) $::env(GND_NETS) 0] {
    foreach net $nets {
        set arg_list [list -net $net -transient -period $::env(_VIBEIC_PERIOD)]
        if { [info exists ::env(VIBEIC_TRANSIENT_STEPS)] } {
            lappend arg_list -steps $::env(VIBEIC_TRANSIENT_STEPS)
        }
        if { [info exists ::env(_VIBEIC_ACTIVITY_CURRENT_FILE)] } {
            set current_file $::env(_VIBEIC_ACTIVITY_CURRENT_FILE)
            if {[info exists ::env(_VIBEIC_NET_CURRENT_FILES)]} {
                set current_file [dict get $::env(_VIBEIC_NET_CURRENT_FILES) $net]
                source [dict get $::env(_VIBEIC_NET_MEAN_POWER) $net]
            }
            # One analysis period covers the entire VCD, at the sampled step count.
            set arg_list [list -net $net -transient -period $::env(_VIBEIC_ACTIVITY_PERIOD) \
                -steps $::env(_VIBEIC_ACTIVITY_STEPS) \
                -instance_current_file $current_file]
        }
        if { [dict exists $vsrc_files $net] } {
            lappend arg_list -vsrc [dict get $vsrc_files $net]
        }
        set_pdnsim_net_voltage -net $net -voltage $voltage
        if { [info exists ::env(_VIBEIC_ACTIVITY_CURRENT_FILE)] } {
            puts "=== VIBEIC_ACTIVITY_STATIC $net"
            set static_args [list -net $net]
            if { [dict exists $vsrc_files $net] } {
                lappend static_args -vsrc [dict get $vsrc_files $net]
            }
            log_cmd analyze_power_grid {*}$static_args
        }
        if { [info exists ::env(VIBEIC_DECAP_CAP)] } {
            # The quasi-static reference the decap's effect is measured against.
            puts "=== VIBEIC_TRANSIENT_REF $net"
            log_cmd analyze_power_grid {*}$arg_list
            # VIBEIC_DECAP_CAP is in farads; the fork reads -decap_cap in the
            # session's capacitance unit (the first liberty's), so it is
            # divided by what one of those units is, as the session says.
            lappend arg_list -decap_cap \
                [expr {$::env(VIBEIC_DECAP_CAP) / [sta::capacitance_ui_sta 1.0]}]
        }
        puts "=== VIBEIC_TRANSIENT_NET $net"
        log_cmd analyze_power_grid {*}$arg_list
    }
}
}
if {$settings ne ""} {
    utl::pop_metrics_stage
    puts "=== VIBEIC_TRANSIENT_WINDOW_DONE $window_index"
    incr window_index
}
}
puts "%OL_END_REPORT"
