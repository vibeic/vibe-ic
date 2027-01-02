# vibe-ic step Vibeic.GlitchVictimRepair (see glitch_repair.py).
#
# Each requested glitch victim's single driver is given the rank-th stronger
# functionally equivalent master of its own drive family (the linked Liberty's
# equivalence, the PNR exclusion policy, every linked view; ordered by area as
# bounded_drive_strength.tcl orders them). A lower holding resistance is what
# keeps a quiet net at its rail. The edit is legalized by the flow's detailed
# placement and only the nets it touched are unrouted, so the native global and
# detailed router reroute exactly those nets in the steps that follow. Whether
# the victim is repaired is decided by the glitch check itself, re-run on the
# re-extracted design; nothing here estimates noise.
source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
source $::env(SCRIPTS_DIR)/openroad/common/resizer.tcl
proc vic_say {line} { puts "GVR: $line" }
source [file join [file dirname [info script]] bounded_drive_strength.tcl]
source [file join [file dirname [info script]] scoped_unroute.tcl]
read_current_odb

proc vic_finish {changed swapped refused} {
    utl::metric_integer vibeic__glitch_repair__swapped $swapped
    utl::metric_integer vibeic__glitch_repair__refused $refused
    utl::metric_integer $::env(VIBEIC_GVR_CHANGE_METRIC) $changed
    unset_dont_touch_objects
    # With no change the step keeps its input views (glitch_repair.py).
    write_views
    exit 0
}

# Stronger masters of the instance's own drive family, smallest first.
proc vic_drive_masters {inst {stronger 1}} {
    set old_master [$inst getMaster]
    set old_name [$old_master getName]
    set old_cells [get_lib_cells -quiet */$old_name]
    if {[llength $old_cells] == 0} { return [list] }
    set seed [lindex $old_cells 0]
    sta::make_equiv_cells [$seed liberty_library]
    set family [vic_drive_family $old_name]
    set old_area [vic_master_area $old_master]
    set out [list]
    set seen [dict create]
    foreach cell [sta::find_equiv_cells $seed] {
        set name [$cell name]
        if {$name eq $old_name || [dict exists $seen $name]} { continue }
        dict set seen $name 1
        if {[llength $family] && [vic_drive_family $name] ne $family} { continue }
        if {[vic_pnr_excluded $name $cell]} { continue }
        set master [[ord::get_db] findMaster $name]
        if {$master eq "NULL" || $master eq ""} { continue }
        set area [vic_master_area $master]
        if {($stronger && $area <= $old_area) || (!$stronger && $area >= $old_area)} { continue }
        if {[llength [get_lib_cells -quiet */$name]] < [llength $old_cells]} { continue }
        lappend out [list $area $name $master]
    }
    return [lsort -integer -index 0 [lsort -index 1 $out]]
}

proc vic_stronger_masters {inst} { return [vic_drive_masters $inst] }


# The victim name comes from the glitch report, i.e. the SPEF, which escapes every
# hierarchy character (u_core\.adapter\.bsel\[1\]); OpenDB keeps the escaped Verilog
# name with only its brackets escaped (u_core.adapter.bsel\[1\]). The first form the
# database knows is the net: as written, with only bracket escapes kept, with none.
proc vic_find_net {name} {
    foreach cand [list $name [regsub -all {\\([^\[\]])} $name {\1}] [string map [list "\\" ""] $name]] {
        set net [$::block findNet $cand]
        if {$net ne "NULL" && $net ne ""} { return $net }
    }
    return "NULL"
}

# Native edits, applied after the accepted upsize ranks so a trial can be
# discarded by replaying the prior request against the same original route.
# The freed filler footprint nearest to a point (given doubled) that holds the master, clear of the request's `avoid`
# windows. Returns its lower left corner, or nothing.
proc vic_free_site {master twice_x twice_y} {
    set cell [[ord::get_db] findMaster $master]
    set width [$cell getWidth]
    set height [$cell getHeight]
    set best ""
    dict for {filler area} $::vic_sites {
        lassign $area x y w h
        if {$w < $width || $h != $height} {continue}
        set blocked 0
        foreach {x1 y1 x2 y2} $::env(VIBEIC_GVR_AVOID) {
            if {$x <= [ord::microns_to_dbu $x2] && $x + $width >= [ord::microns_to_dbu $x1] &&
                $y <= [ord::microns_to_dbu $y2] && $y + $height >= [ord::microns_to_dbu $y1]} {set blocked 1}
        }
        if {$blocked} {continue}
        set cost [expr {abs(2 * $x - $twice_x) + abs(2 * $y - $twice_y)}]
        if {$best eq "" || $cost < $least} {
            set best $filler
            set least $cost
        }
    }
    if {$best eq ""} {return [list]}
    set site [lrange [dict get $::vic_sites $best] 0 1]
    dict unset ::vic_sites $best
    return $site
}

proc vic_buffer_victim {net driver attempt serial} {
    # An attempt above ten repeats that attempt with the drive-8 cell of the buffer family, for a long trunk.
    set strong [expr {$attempt > 10}]
    if {$strong} {incr attempt -10}
    set driver_xy [$driver getLocation]
    set loads [list]
    foreach it [$net getITerms] {
        if {[[$it getMTerm] getIoType] ne "INPUT" || [[$it getInst] isDoNotTouch] || [vic_is_diode $it]} {continue}
        set instance [$it getInst]
        lassign [$instance getLocation] x y
        set distance [expr {abs($x - [lindex $driver_xy 0]) + abs($y - [lindex $driver_xy 1])}]
        lappend loads [list $distance "[$instance getName]/[[$it getMTerm] getName]" $x $y $it]
    }
    if {![llength $loads] || ![info exists ::env(SYNTH_BUFFER_CELL)]} {return 0}
    set loads [lsort -decreasing -integer -index 0 [lsort -index 1 $loads]]
    set take [expr {$attempt == 1 ? ([llength $loads] + 1) / 2 : 1}]
    set group [lmap load [lrange $loads 0 [expr {$take - 1}]] {lindex $load 1}]
    if {[catch {vic_exact_pins $group} pins]} {
        vic_say "GVR_REFUSED buffer: $pins"
        return 0
    }
    set master [lindex [split $::env(SYNTH_BUFFER_CELL) /] 0]
    if {$strong} {
        set master [join [vic_drive_family $master] 8]
        if {[[ord::get_db] findMaster $master] eq "NULL"} {
            vic_say "GVR_REFUSED buffer: no $master in this library"
            return 0
        }
    }
    set name "vic_glitch_buffer_$serial"
    if {[$::block findInst $name] ne "NULL" || [$::block findNet "${name}_net"] ne "NULL"} {
        vic_say "GVR_REFUSED buffer: $name or ${name}_net exists already, from an earlier repair of this route"
        return 0
    }
    lassign [lindex $loads 0] distance pin sink_x sink_y
    lassign $driver_xy driver_x driver_y
    set location [list [ord::dbu_to_microns [expr {($sink_x + $driver_x) / 2}]] \
                       [ord::dbu_to_microns [expr {($sink_y + $driver_y) / 2}]]]
    # A free site leaves every old cell, and so every other route, where it is.
    set site [vic_free_site $master [expr {$sink_x + $driver_x}] [expr {$sink_y + $driver_y}]]
    if {[llength $site]} {
        set location [lmap value $site {ord::dbu_to_microns $value}]
    } elseif {[llength $::env(VIBEIC_GVR_AVOID)]} {
        vic_say "GVR_REFUSED buffer: no free site outside the windows to avoid"
        return 0
    } else {
        set ::vic_keep_cells 0
    }
    insert_buffer -buffer_cell $master -net [::sta::find_net [$net getName]] \
        -load_pins $pins -buffer_name $name -net_name "${name}_net" -location $location
    # Read it back: one new cell of that master drives exactly the loads asked for. An error makes the loop refuse the pass.
    set new_net [[lindex $loads 0 4] getNet]
    set cells [list]
    set moved [list]
    foreach it [$new_net getITerms] {
        if {[[$it getMTerm] getIoType] eq "OUTPUT"} {
            lappend cells [[[$it getInst] getMaster] getName]
        } else {
            lappend moved "[[$it getInst] getName]/[[$it getMTerm] getName]"
        }
    }
    if {$cells ne [list $master] || [lsort $moved] ne [lsort $group]} {
        error "the new buffer is $cells driving $moved, asked for $master driving $group"
    }
    return 1
}

# Only a single block input driving loads can use spacing without a cell driver.
proc vic_port_source {net} {
    set inputs 0
    foreach port [$net getBTerms] {
        switch -- [$port getIoType] {
            INPUT {incr inputs}
            OUTPUT {}
            default {return invalid}
        }
    }
    if {!$inputs} {return none}
    if {$inputs != 1} {return invalid}
    foreach it [$net getITerms] {
        if {[[$it getMTerm] getIoType] ne "INPUT"} {return invalid}
    }
    return input
}

# Whether an input port or one IO pad cell holds the net: no driver to edit, but its wire can still move.
proc vic_fixed_source {source_type drivers} {
    if {$source_type eq "input"} {return 1}
    return [expr {$source_type eq "none" && [llength $drivers] == 1 &&
                  [string match "PAD*" [[[lindex $drivers 0] getMaster] getType]]}]
}

proc vic_space_victim {net attempt serial} {
    set prior [$net getNonDefaultRule]
    if {[$net getWire] eq "NULL" ||
        ($prior ne "NULL" && ![string match vic_glitch_spacing_* [$prior getName]])} {return 0}
    set spacings [list]
    foreach layer [[[ord::get_db] getTech] getLayers] {
        if {[$layer getType] ne "ROUTING" || [$layer getPitch] <= 0} {continue}
        # One more track per attempt, but not on the cell-pin layer and the one above it: pins are reached there.
        # The same 159 edits on one sky130 route stopped at 342 routing violations this way and at 1457 with every layer.
        set spacing [$layer getSpacing]
        if {[$layer getRoutingLevel] >= 3} {incr spacing [expr {$attempt * [$layer getPitch]}]}
        lappend spacings [$layer getName] [ord::dbu_to_microns $spacing]
    }
    if {![llength $spacings]} {return 0}
    set ndr "vic_glitch_spacing_$serial"
    # A route that was repaired before already holds rules of these names.
    while {[$::block findNonDefaultRule $ndr] ne "NULL"} {append ndr "r"}
    create_ndr -name $ndr -width *1 -spacing $spacings
    assign_ndr -ndr $ndr -net [$net getName]
    return 1
}

set_dont_touch_objects
# The footprints that removing the fillers frees. Old cells stay locked while every edit fits into them.
proc vic_collect_sites {} {
    set ::vic_sites [dict create]
    foreach inst [$::block getInsts] {
        if {[[$inst getMaster] getType] eq "CORE_SPACER"} {
            dict set ::vic_sites [$inst getName] \
                [list {*}[$inst getLocation] [[$inst getMaster] getWidth] [[$inst getMaster] getHeight]]
        }
    }
    remove_fillers
    foreach filler [dict keys $::vic_sites] {
        if {[$::block findInst $filler] ne "NULL"} {dict unset ::vic_sites $filler}
    }
}
vic_collect_sites
# An intermediate route may precede fill insertion. Use the configured cells to find legal gaps.
if {![dict size $::vic_sites]} {
    foreach {method net_name attempt} $::env(VIBEIC_GVR_EDITS) {
        if {$method ne "buffer"} {continue}
        set masters [list]
        foreach key {DECAP_CELLS FILL_CELLS} {
            if {[info exists ::env($key)]} {lappend masters {*}$::env($key)}
        }
        if {[llength $masters]} {
            filler_placement $masters
            vic_collect_sites
        }
        break
    }
}
vic_say "[dict size $::vic_sites] free site(s), window(s) to avoid: {$::env(VIBEIC_GVR_AVOID)} um"
set ::vic_keep_cells 1
set before [vic_sizing_state]
set swapped 0
set refused 0
foreach {net_name rank} $::env(VIBEIC_GVR_VICTIMS) {
    set net [vic_find_net $net_name]
    if {$net eq "NULL" || [$net isSpecial] || [$net getSigType] in {POWER GROUND CLOCK}
        || [$net isDoNotTouch]} {
        vic_say "GVR_REFUSED net=$net_name: not an editable signal net of this design"
        incr refused
        continue
    }
    set drivers [list]
    foreach it [$net getITerms] {
        if {[[$it getMTerm] getIoType] eq "OUTPUT"} { lappend drivers [$it getInst] }
    }
    if {[vic_port_source $net] ne "none" || [llength $drivers] != 1} {
        vic_say "GVR_REFUSED net=$net_name: [llength $drivers] cell drivers"
        incr refused
        continue
    }
    set inst [lindex $drivers 0]
    if {[$inst isDoNotTouch] || [[$inst getMaster] getType] ne "CORE"} {
        vic_say "GVR_REFUSED net=$net_name: driver [$inst getName] is protected or not a core cell"
        incr refused
        continue
    }
    set stronger [vic_stronger_masters $inst]
    if {$rank < 1 || [llength $stronger] == 0} {
        vic_say "GVR_REFUSED net=$net_name driver=[$inst getName]: no stronger master (rank $rank)"
        incr refused
        continue
    }
    # Past the strongest master the rank stays on it, so the design equals the adopted one and
    # the loop stops on "no victim improved" instead of reverting the driver.
    if {$rank > [llength $stronger]} {
        vic_say "GVR_EXHAUSTED net=$net_name driver=[$inst getName]: rank $rank of [llength $stronger]; keeping the strongest"
        set rank [llength $stronger]
    }
    lassign [lindex $stronger [expr {$rank - 1}]] area name master
    set old_name [[$inst getMaster] getName]
    if {[catch {$inst swapMaster $master} err]} {
        vic_say "GVR_REFUSED net=$net_name: $old_name -> $name: $err"
        incr refused
        continue
    }
    incr swapped
    vic_say "GVR_SWAP net=$net_name driver=[$inst getName] $old_name -> $name rank=$rank"
}

set edited 0
set edit_errors 0
set serial 0
foreach {method net_name attempt} $::env(VIBEIC_GVR_EDITS) {
    incr serial
    set net [vic_find_net $net_name]
    if {$net eq "NULL" || [$net isSpecial] || [$net isDoNotTouch] ||
        !([$net getSigType] eq "SIGNAL" || ([$net getSigType] eq "CLOCK" && $method in {size spacing}))} {
        vic_say "GVR_REFUSED $method net=$net_name: not an editable signal"
        continue
    }
    set drivers [list]
    foreach it [$net getITerms] {
        if {[[$it getMTerm] getIoType] eq "OUTPUT"} {lappend drivers [$it getInst]}
    }
    set driver [lindex $drivers 0]
    set source_type [vic_port_source $net]
    if {!( $method eq "spacing" && [vic_fixed_source $source_type $drivers] ) &&
        ($source_type ne "none" || [llength $drivers] != 1 ||
         ($method ni {spacing buffer} && [$driver isDoNotTouch]) || [[$driver getMaster] getType] ne "CORE")} {
        vic_say "GVR_REFUSED $method net=$net_name: no editable core driver"
        continue
    }
    set changed 0
    # Like the upsize swap above, a native edit command that fails is no change for this trial;
    # the loop never adopts a pass with an edit error and replays the adopted request instead.
    if {[catch {
        switch -- $method {
            buffer { set changed [vic_buffer_victim $net $driver $attempt $serial] }
            spacing { set changed [vic_space_victim $net $attempt $serial] }
            size {
                # The attempt is the drive number within the same cell family, as a request by hand chose it.
                set name [join [vic_drive_family [[$driver getMaster] getName]] $attempt]
                set master [[ord::get_db] findMaster $name]
                if {$master ne "NULL" && $name ne [[$driver getMaster] getName]} {
                    $driver swapMaster $master
                    set changed [expr {[[$driver getMaster] getName] eq $name}]
                }
            }
            weaken {
                set weaker [vic_drive_masters $driver 0]
                if {[llength $weaker]} {
                    lassign [lindex $weaker end] area name master
                    $driver swapMaster $master
                    set changed 1
                }
            }
        }
    } err]} {
        vic_say "GVR_REFUSED $method net=$net_name attempt=$attempt: $err"
        incr edit_errors
        set changed 0
    }
    if {!$changed} {vic_say "GVR_REFUSED $method net=$net_name attempt=$attempt: nothing was changed"}
    vic_say "GVR_ECO $method net=$net_name attempt=$attempt changed=$changed"
    incr edited $changed
}
utl::metric_integer vibeic__glitch_repair__fallback_edits $edited
utl::metric_integer vibeic__glitch_repair__edit_errors $edit_errors
if {!$swapped && !$edited} { vic_finish 0 0 $refused }
set locked [list]
if {$::vic_keep_cells && !$swapped} {
    foreach cell [lindex $before 0] {
        set inst [$::block findInst [lindex $cell 0]]
        if {[[$inst getMaster] getName] ne [lindex $cell 1]} {
            # A resized cell needs room: then placement may move its neighbours, as before.
            foreach other $locked {$other setPlacementStatus PLACED}
            set locked [list]
            break
        }
        if {[$inst getPlacementStatus] eq "PLACED"} {
            $inst setPlacementStatus LOCKED
            lappend locked $inst
        }
    }
}
set unplaced [catch {source $::env(SCRIPTS_DIR)/openroad/common/dpl.tcl} err]
foreach inst $locked {$inst setPlacementStatus PLACED}
if {$unplaced} {
    vic_say "GVR_REFUSED: the resized drivers have no legal placement: $err"
    vic_finish 0 0 [expr {$refused + $swapped}]
}
lassign [vic_scoped_unroute $before] touched dropped
vic_say "glitch repair touched $touched net(s); $dropped routed net(s) reopened"
utl::metric_integer vibeic__glitch_repair__reopened_nets $dropped
# A net that keeps its wires keeps the spacing an earlier repair gave it. Its pin connections were routed at the default
# spacing, which the detailed router reports as violations of the rule when it reads the wires back, and then rips up.
set kept 0
foreach net [$::block getNets] {
    set rule [$net getNonDefaultRule]
    if {[$net getWire] ne "NULL" && $rule ne "NULL" && [string match vic_glitch_spacing_* [$rule getName]]} {
        $net setNonDefaultRule NULL
        incr kept
    }
}
vic_say "$kept routed net(s) keep their wires without their earlier spacing rule"
vic_finish 1 $swapped $refused
