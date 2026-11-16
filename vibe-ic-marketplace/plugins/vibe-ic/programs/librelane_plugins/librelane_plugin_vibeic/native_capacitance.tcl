source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
read_current_odb

set directory $::env(_VIBEIC_CAP_DIR)
write_cdl -include_fillers -masters $::env(_VIBEIC_CAP_SOURCES) $directory/routed.cdl
set pins [open $directory/terminals.tsv w]
foreach inst [[ord::get_db_block] getInsts] {
    foreach terminal [$inst getITerms] {
        set pin [$terminal getMTerm]
        set net [$terminal getNet]
        set connected [expr {$net eq "NULL" ? "" : [$net getName]}]
        puts $pins [join [list [$inst getName] [[$inst getMaster] getName] \
            [$pin getName] [$pin getSigType] $connected] "\t"]
    }
}
close $pins
set ports [open $directory/ports.tsv w]
foreach port [[ord::get_db_block] getBTerms] {
    puts $ports [join [list [$port getName] [$port getIoType] [$port getSigType]] "\t"]
}
close $ports

if {[info exists ::env(_VIBEIC_PG_INSTANCES)]} {
    source $::env(SCRIPTS_DIR)/openroad/common/set_rc.tcl
    read_spef $::env(CURRENT_SPEF_DEFAULT_CORNER)
    set conditions [open $directory/pin-conditions.tsv w]
    foreach name $::env(_VIBEIC_PG_INSTANCES) {
        foreach pin [get_pins -of_objects [get_cells $name]] {
            set nets [get_nets -of_objects $pin]
            set cap 0
            set intrinsic 0
            if {[llength $nets] && [lindex $nets 0] ne "NULL"} {
                set cap [[lindex $nets 0] capacitance [sta::cmd_scene] max]
                set port [$pin liberty_port]
                if {$port ne "NULL"} {
                    set intrinsic [$port capacitance [sta::cmd_scene] max]
                }
            }
            puts $conditions [join [list [get_full_name $pin] \
                [sta::time_ui_sta [get_property $pin slew_max_rise]] \
                [sta::time_ui_sta [get_property $pin slew_max_fall]] $cap $intrinsic] "\t"]
        }
    }
    close $conditions
}
