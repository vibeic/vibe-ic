# Clocks, routed geometry, parasitics and pin loads of every signal net, for flow_signal_em.py.
source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
read_current_odb

# One RC element per routed shape: no merging by resistance, and no coupling moved to ground.
# The extractor orders the wires for itself and puts the original order back, so an element is
# tied to the routed shapes by its end point, not by a shape number.
define_process_corner -ext_model_index 0 CURRENT_CORNER
extract_parasitics -ext_model_file $::env(RCX_RULESET) -lef_res -no_merge_via_res -max_res 0 -coupling_threshold 0
write_spef $::env(SIGNAL_EM_SPEF)
set_cmd_units -time ns -capacitance pF
# The transitions behind an RMS limit are those of the drivers on these same extracted wires.
if { $::env(SIGNAL_EM_EDGES) } { read_spef $::env(SIGNAL_EM_SPEF) }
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

# Why a cell pin may carry a DC current, "" when its Liberty and LEF describe a switching digital pin.
# An output needs a logic function, a clock gate or an arc from a register clock; an input needs a
# digital cell around it, or in a macro an arc of its own. LEF USE alone does not tell: analog pads say SIGNAL.
proc dc_reason {iterm pin port} {
    upvar #0 dc_table table
    set master [[$iterm getInst] getMaster]
    set key "[$master getName]/[[$iterm getMTerm] getName]"
    if { [info exists table($key)] } { return $table($key) }
    set table($key) "has no digital function in Liberty"
    if { [$iterm getSigType] in {ANALOG POWER GROUND} } {
        set table($key) "is an analog or supply pin"
        return $table($key)
    }
    set cell [get_property [$pin instance] liberty_cell]
    set name [$port name]
    set own [$port function]
    set gate [get_property [$pin instance] is_clock_gate]
    set clocked 0
    set timed 0
    foreach arcs [$cell timing_arc_sets] {
        set from [[$arcs from] name]
        set to [[$arcs to] name]
        if { $from eq $to || $name ni [list $from $to] } { continue }
        set timed 1
        if { $to eq $name && [get_property [$arcs from] is_register_clock] } { set clocked 1 }
    }
    if { [$pin is_driver] } {
        if { $own ne "" || $gate || $clocked } { set table($key) "" }
    } elseif { [$master getType] eq "CORE_ANTENNACELL" || $timed } {
        set table($key) ""
    } elseif { ![$master isBlock] } {
        set ports [$cell liberty_port_iterator]
        while { [$ports has_next] } {
            if { [[$ports next] function] ne "" } { set table($key) "" }
        }
        $ports finish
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
    set wire [$net getWire]
    puts $out "NET\t[$net getId]\t[$net getName]\t[llength [$net getSWires]]\t[$net getSigType]\t[expr {$wire ne "NULL"}]"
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
        set load 0
        set reason ""
        set cell ""
        if { [$pin is_top_level_port] } {
            set term [sta::sta_to_db_port [sta::sta_pin_to_port $pin]]
            set id "B[$term getId]"
            set name [$term getName]
            if { [$term getSigType] in {ANALOG POWER GROUND} } { set reason "is an analog or supply pin" }
        } else {
            set term [sta::sta_to_db_pin $pin]
            set id "I[$term getId]"
            set name "[[$term getInst] getName]/[[$term getMTerm] getName]"
            set cell "[[[$term getInst] getMaster] getName]/[[$term getMTerm] getName]"
            set port [$pin liberty_port]
            if { $port eq "NULL" } {
                set load "none"
            } else {
                set load [$port capacitance [sta::cmd_scene] max]
                set reason [dc_reason $term $pin $port]
            }
        }
        if { $::env(SIGNAL_EM_EDGES) && [$pin is_driver] } { puts $out "EDGE\t[get_property $pin slew_min]" }
        puts $out "PIN\t$id\t$name\t[$pin is_driver]\t$load\t$reason\t$cell"
    }
    $pins finish
}
puts $out "END"
close $out
