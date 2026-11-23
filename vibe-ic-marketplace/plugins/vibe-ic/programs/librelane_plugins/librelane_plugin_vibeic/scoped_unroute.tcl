# Shared by Vibeic.PostRouteSizing / RoutedDesignRuleRepair (postroute_sizing.tcl)
# and Vibeic.GlitchVictimRepair (glitch_repair.tcl): a cell/connectivity snapshot
# and the scoped unroute of exactly the nets an edit touched.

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
        set rule [$net getNonDefaultRule]
        set spacing_rule [expr {$rule eq "NULL" ? "" : [$rule getName]}]
        lappend nets [list [$net getName] [lsort $pins] [lsort $ports] $spacing_rule]
    }
    return [list [lsort $cells] [lsort $nets]]
}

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
