# Native power ranks candidate intervals; the subsequent PSM solves measure drop.
source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
read_current_odb
source $::env(SCRIPTS_DIR)/openroad/common/set_rc.tcl
read_spef $::env(CURRENT_SPEF_DEFAULT_CORNER)
# A single full-trace native power calculation supplies a stable DC/cap basis.
read_vcd -scope $::env(_VIBEIC_RANK_SCOPE) $::env(_VIBEIC_RANK_VCD)
set means [open "$::env(_VIBEIC_RANK_DIRECTORY)/full-mean-power.tcl" w]
foreach inst [sta::network_leaf_instances] {
    puts $means [list set_pdnsim_inst_power -inst [get_full_name $inst] -power [lindex [sta::instance_power $inst [sta::cmd_scene]] 3]]
}
close $means
set candidates [list [list 0 $::env(_VIBEIC_RANK_PERIODS)]]
set probes [open "$::env(_VIBEIC_RANK_DIRECTORY)/probes.tsv" w]
puts $probes "begin_tick\tend_tick\ttotal_w"
set scene [sta::cmd_scene]
set cache {}
while {1} {
    set scored {}
    set divided 0
    foreach candidate $candidates {
        lassign $candidate first last
        if {$last - $first > 1} {
            set middle [expr {($first + $last) / 2}]
            set children [list [list $first $middle] [list $middle $last]]
            set divided 1
        } else {
            set children [list $candidate]
        }
        foreach child $children {
            lassign $child first last
            set begin [expr {round($first * $::env(_VIBEIC_RANK_PERIOD_TICKS))}]
            set end [expr {min($::env(_VIBEIC_RANK_END_TICK), round($last * $::env(_VIBEIC_RANK_PERIOD_TICKS)))}]
            set key [list $first $last]
            if {[dict exists $cache $key]} {
                set power [dict get $cache $key]
            } else {
                read_vcd -scope $::env(_VIBEIC_RANK_SCOPE) -begin_time $begin -end_time $end $::env(_VIBEIC_RANK_VCD)
                set power [lindex [sta::design_power $scene] 3]
                dict set cache $key $power
                puts $probes "$begin\t$end\t$power"
            }
            lappend scored [list $power $first $last]
        }
    }
    set candidates {}
    foreach row [lrange [lsort -real -decreasing -index 0 $scored] 0 2] {
        lassign $row power first last
        lappend candidates [list $first $last]
    }
    if {!$divided} {break}
}
puts $probes "# complete [dict size $cache]"
close $probes
set selected [open "$::env(_VIBEIC_RANK_DIRECTORY)/selected.tsv" w]
foreach interval $candidates {puts $selected [join $interval "\t"]}
close $selected
