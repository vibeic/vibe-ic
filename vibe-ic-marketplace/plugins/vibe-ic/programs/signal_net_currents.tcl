# Routed geometry, parasitics, pin loads and clock rates of every signal net, for flow_signal_em.py.
source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
read_current_odb

# One RC element per routed shape: no merging by resistance, and no coupling moved to ground.
# The extractor orders the wires for itself and puts the original order back, so an element is
# tied to the routed shapes by its end point, not by a shape number.
define_process_corner -ext_model_index 0 CURRENT_CORNER
extract_parasitics -ext_model_file $::env(RCX_RULESET) -lef_res -no_merge_via_res -max_res 0 -coupling_threshold 0
write_spef $::env(SIGNAL_EM_SPEF)
set_cmd_units -time ns -capacitance pF
write_sdc -no_timestamp $::env(SIGNAL_EM_SDC)

set block [ord::get_db_block]
set dbu [expr {double([$block getDbUnitsPerMicron])}]
set out [open $::env(SIGNAL_EM_NETS) w]

proc rc_node {node} {
    if { [$node isITerm] } { return "I[$node getNode]" }
    if { [$node isBTerm] } { return "B[$node getNode]" }
    return "J[$node getNode]"
}

# {cut layer, number of cuts, total cut area in um^2}
proc via_cuts {via} {
    upvar #0 via_table table dbu dbu
    set key "[$via getName]/[$via getObjectType]"
    if { ![info exists table($key)] } {
        set layer ""; set count 0; set area 0.0
        foreach box [$via getBoxes] {
            if { [[$box getTechLayer] getType] ne "CUT" } { continue }
            set layer [[$box getTechLayer] getName]
            incr count
            set area [expr {$area + [$box getDX] / $dbu * [$box getDY] / $dbu}]
        }
        set table($key) [list $layer $count $area]
    }
    return $table($key)
}

foreach clock [all_clocks] {
    puts $out "CLOCK\t[get_property $clock full_name]\t[$clock period]"
}
set path [odb::dbWirePath]
set step [odb::dbWirePathShape]
foreach net [$block getNets] {
    if { [$net getSigType] in {POWER GROUND} } { continue }
    puts $out "NET\t[$net getId]\t[$net getName]\t[llength [$net getSWires]]"
    set wire [$net getWire]
    if { $wire ne "NULL" } {
        set walk [odb::dbWirePathItr]
        $walk begin $wire
        while { [$walk getNextPath $path] } {
            while { [$walk getNextShape $step] } {
                set shape [$step cget -shape]
                set box "[$shape xMin]\t[$shape yMin]\t[$shape xMax]\t[$shape yMax]"
                if { [$shape isVia] } {
                    set via [$shape getTechVia]
                    if { $via eq "NULL" } { set via [$shape getVia] }
                    puts $out "VIA\t[join [via_cuts $via] \t]\t$box"
                } else {
                    set width [expr {min([$shape getDX], [$shape getDY]) / $dbu}]
                    puts $out "WIRE\t[[$shape getTechLayer] getName]\t0\t$width\t$box"
                }
            }
        }
        rename $walk ""
    }
    foreach element [$net getRSegs] {
        lassign [$element getCoords] x y
        puts $out "RC\t[rc_node [$element getSourceCapNode]]\t[rc_node [$element getTargetCapNode]]\t$x\t$y"
    }
    set pins [[sta::db_net_to_sta $net] connected_pin_iterator]
    while { [$pins has_next] } {
        set pin [$pins next]
        if { [$pin is_hierarchical] } { continue }
        set periods {}
        foreach clock [get_property $pin clock_domains] { lappend periods [$clock period] }
        set load 0
        if { [$pin is_top_level_port] } {
            set term [sta::sta_to_db_port [sta::sta_pin_to_port $pin]]
            set id "B[$term getId]"
            set name [$term getName]
        } else {
            set term [sta::sta_to_db_pin $pin]
            set id "I[$term getId]"
            set name "[[$term getInst] getName]/[[$term getMTerm] getName]"
            set port [$pin liberty_port]
            set load [expr {$port eq "NULL" ? "none" : [$port capacitance [sta::cmd_scene] max]}]
        }
        puts $out "PIN\t$id\t$name\t[$pin is_driver]\t$load\t[join $periods ,]"
    }
    $pins finish
}
puts $out "END"
close $out
