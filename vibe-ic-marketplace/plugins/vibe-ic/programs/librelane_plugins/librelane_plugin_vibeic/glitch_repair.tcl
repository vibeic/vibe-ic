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
proc vic_stronger_masters {inst} {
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
        if {$area <= $old_area} { continue }
        if {[llength [get_lib_cells -quiet */$name]] < [llength $old_cells]} { continue }
        lappend out [list $area $name $master]
    }
    return [lsort -integer -index 0 [lsort -index 1 $out]]
}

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

set_dont_touch_objects
remove_fillers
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
    if {[llength $drivers] != 1} {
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

if {!$swapped} { vic_finish 0 0 $refused }
if {[catch {source $::env(SCRIPTS_DIR)/openroad/common/dpl.tcl} err]} {
    vic_say "GVR_REFUSED: the resized drivers have no legal placement: $err"
    vic_finish 0 0 [expr {$refused + $swapped}]
}
lassign [vic_scoped_unroute $before] touched dropped
vic_say "glitch repair touched $touched net(s); $dropped routed net(s) reopened"
utl::metric_integer vibeic__glitch_repair__reopened_nets $dropped
vic_finish 1 $swapped $refused
