# redundant_vias.tcl - post-route redundant-via insertion on the routed database.
#
# Every single-cut via of a signal net is offered the PDK's own multi-cut tech
# vias between the same three layers (2 cuts, from the tech LEF, never built
# here). A swap is kept only when OpenROAD's detailed-router checker
# (`check_drc`) reports nothing new on the edited database; every via a new
# marker touches goes back to the next candidate or to its original. The kept
# swaps are written to one file, the only record of the change.
#
# Method reference: the KLayout redundant-via insertion of
# laurentc2/SKY130_for_KLayout (BSD-2): a second cut beside the first, kept
# only where clean. Here the candidates are the PDK's declared vias and the
# check is the router's own, on the database the rest of the flow signs off.
#
# Inputs (environment): VIBEIC_RV_REPORT (swap record and counts),
# VIBEIC_RV_MODE (survey: list the sites and the candidate via geometry for the
# signoff-deck characterization and change nothing | insert | identity:
# re-encode every wire unchanged, a control), VIBEIC_RV_ALLOWED (insert: the
# candidates the characterization accepted per site; a site absent from it is
# not offered), VIBEIC_RV_ROUNDS (checker rounds, default 4).

proc rv_cuts {via} {
    set n 0
    foreach box [$via getBoxes] {
        if {[[$box getTechLayer] getType] eq "CUT"} { incr n }
    }
    return $n
}

proc rv_layers {via} {
    set cut ""
    foreach box [$via getBoxes] {
        if {[[$box getTechLayer] getType] eq "CUT"} { set cut [[$box getTechLayer] getName] }
    }
    return [list [[$via getBottomLayer] getName] $cut [[$via getTopLayer] getName]]
}

# Candidates per single-cut tech via: the tech vias with the same layers and
# exactly two cuts, in name order (deterministic).
proc rv_candidates {tech} {
    set multi {}
    foreach via [$tech getVias] {
        if {[rv_cuts $via] == 2} { dict lappend multi [rv_layers $via] $via }
    }
    set out {}
    foreach via [$tech getVias] {
        if {[rv_cuts $via] != 1} continue
        set key [rv_layers $via]
        if {[dict exists $multi $key]} {
            dict set out [$via getName] [lsort -command rv_by_name [dict get $multi $key]]
        }
    }
    return $out
}

proc rv_by_name {a b} { string compare [$a getName] [$b getName] }

proc rv_xy {decoder} {
    set point [$decoder getPoint]
    return [lrange $point 0 1]
}

# The wire as a list of operations, enough to encode it again unchanged.
# The patch rectangles of every wire, in wire order, from OpenROAD's own DEF
# writer: the Tcl binding of dbWireDecoder::getRect returns its offsets through
# output arguments it cannot pass. Keyed by net name without DEF escapes.
proc rv_def_rects {path} {
    set stream [open $path]
    set text [read $stream]
    close $stream
    set start [string first "\nNETS " $text]
    set rects {}
    if {$start < 0} { return $rects }
    set body [string range $text $start [string first "\nEND NETS" $text $start]]
    regsub -all {\n\s*- } $body "\x01" body
    foreach entry [lrange [split $body "\x01"] 1 end] {
        set name [string map {"\\" ""} [lindex [split [string trim $entry] " "] 0]]
        set list {}
        foreach {- a b c d} [regexp -all -inline {RECT \( (-?\d+) (-?\d+) (-?\d+) (-?\d+) \)} $entry] {
            lappend list [list $a $b $c $d]
        }
        if {[llength $list]} { dict set rects $name $list }
    }
    return $rects
}

proc rv_decode {wire {rects {}}} {
    set ops {}
    set dec [odb::dbWireDecoder]
    $dec begin $wire
    set last {0 0}
    while {1} {
        set op [$dec next]
        if {$op == $::odb::dbWireDecoder_END_DECODE} break
        if {[info exists ::rv_trace]} { puts "rv op $op"; flush stdout }
        switch -- $op {
            0 { lappend ops [list PATH [$dec getLayer] [$dec getWireType] NULL] }
            1 { lappend ops [list JUNCTION [$dec getJunctionValue] [$dec getWireType] NULL] }
            2 { lappend ops [list SHORT [$dec getJunctionValue] [$dec getLayer] [$dec getWireType] NULL] }
            3 { lappend ops [list VWIRE [$dec getJunctionValue] [$dec getLayer] [$dec getWireType] NULL] }
            4 { set last [rv_xy $dec]; lappend ops [list POINT [$dec getPoint] [$dec getJunctionId]] }
            5 { set last [rv_xy $dec]; lappend ops [list POINT_EXT [$dec getPoint_ext] [$dec getJunctionId]] }
            6 { lappend ops [list VIA [$dec getVia] [$dec getJunctionId]] }
            7 { lappend ops [list TECH_VIA [$dec getTechVia] [$dec getJunctionId] $last] }
            8 {
                if {![llength $rects]} { error "redundant_vias: a patch rectangle with no DEF record" }
                set rects [lassign $rects rect]
                lappend ops [list RECT $rect]
            }
            9 { lappend ops [list ITERM [$dec getITerm]] }
            10 { lappend ops [list BTERM [$dec getBTerm]] }
            11 {
                # The non-default rule of the path just started.
                set path [lindex $ops end]
                lset ops end [lreplace $path end end [$dec getRule]]
            }
            default { error "redundant_vias: unknown wire op $op" }
        }
    }
    return $ops
}

proc rv_path_args {wtype rule} {
    if {$rule eq "NULL" || $rule eq ""} { return [list $wtype] }
    return [list $wtype $rule]
}

# Encode the decoded wire again; `swaps` maps an old via junction id to the
# tech via that replaces it.
proc rv_encode {wire ops swaps} {
    set enc [odb::dbWireEncoder]
    $enc begin $wire
    set ids {}
    foreach op $ops {
        switch -- [lindex $op 0] {
            PATH { lassign $op - layer wtype rule; $enc newPath $layer {*}[rv_path_args $wtype $rule] }
            JUNCTION { lassign $op - jv wtype rule; $enc newPath [dict get $ids $jv] {*}[rv_path_args $wtype $rule] }
            SHORT { lassign $op - jv layer wtype rule; $enc newPathShort [dict get $ids $jv] $layer {*}[rv_path_args $wtype $rule] }
            VWIRE { lassign $op - jv layer wtype rule; $enc newPathVirtualWire [dict get $ids $jv] $layer {*}[rv_path_args $wtype $rule] }
            POINT { lassign $op - pt jid; dict set ids $jid [$enc addPoint {*}[lrange $pt 0 1]] }
            POINT_EXT { lassign $op - pt jid; dict set ids $jid [$enc addPoint {*}[lrange $pt 0 2]] }
            VIA { lassign $op - via jid; dict set ids $jid [$enc addVia $via] }
            TECH_VIA {
                lassign $op - via jid
                if {[dict exists $swaps $jid]} { set via [dict get $swaps $jid] }
                dict set ids $jid [$enc addTechVia $via]
            }
            RECT { $enc addRect {*}[lindex $op 1] }
            ITERM { $enc addITerm [lindex $op 1] }
            BTERM { $enc addBTerm [lindex $op 1] }
        }
    }
    $enc end
}

proc rv_markers {path} {
    set boxes {}
    if {![file exists $path]} { return $boxes }
    set stream [open $path]
    foreach line [split [read $stream] \n] {
        if {[regexp {bbox = \(\s*([-0-9.]+),\s*([-0-9.]+)\s*\)\s*-\s*\(\s*([-0-9.]+),\s*([-0-9.]+)\s*\)} $line - x1 y1 x2 y2]} {
            set layer ""
            regexp {on Layer (\S+)} $line - layer
            lappend boxes [list $x1 $y1 $x2 $y2 $layer]
        }
    }
    close $stream
    set stream [open $path]
    set violations [regexp -all {violation type:} [read $stream]]
    close $stream
    if {$violations != [llength $boxes]} {
        error "redundant_vias: $path names $violations violations but [llength $boxes] marker boxes were read"
    }
    return $boxes
}

proc rv_new {markers baseline} {
    set new {}
    foreach box $markers { if {$box ni $baseline} { lappend new $box } }
    return $new
}

# The router's checker in a fresh OpenROAD on the database as it is now: the
# detailed router keeps the design it read at its first check, so a check in
# this process would not see a later edit.
proc rv_check {path} {
    file delete -force $path
    set odb "[file rootname $path].odb"
    set script "[file rootname $path].tcl"
    write_db $odb
    set stream [open $script w]
    puts $stream "read_db {$odb}"
    puts $stream "drt::check_drc -output_file {$path}"
    close $stream
    exec [info nameofexecutable] -no_init -exit $script >@ stdout 2>@ stderr
    file delete -force $odb
    return [rv_markers $path]
}

proc rv_touches {box via x y dbu margin} {
    lassign $box mx1 my1 mx2 my2 layer
    if {$layer ne ""} {
        set on_layer 0
        foreach shape [$via getBoxes] {
            if {[[$shape getTechLayer] getName] eq $layer} { set on_layer 1; break }
        }
        if {!$on_layer} { return 0 }
    }
    set bb [$via getBBox]
    set vx1 [expr {($x + [$bb xMin]) / double($dbu) - $margin}]
    set vy1 [expr {($y + [$bb yMin]) / double($dbu) - $margin}]
    set vx2 [expr {($x + [$bb xMax]) / double($dbu) + $margin}]
    set vy2 [expr {($y + [$bb yMax]) / double($dbu) + $margin}]
    return [expr {$mx1 <= $vx2 && $mx2 >= $vx1 && $my1 <= $vy2 && $my2 >= $vy1}]
}

proc rv_net_rects {rects net} {
    set name [string map {"\\" ""} [$net getName]]
    return [expr {[dict exists $rects $name] ? [dict get $rects $name] : {}}]
}

# What the characterization needs: the database unit, every via's layers (to
# follow the routed DEF), the default width of every routing layer, each
# candidate's own shapes, and every offered site with its candidates.
proc rv_write_survey {path tech block def survey candidates} {
    set out [open $path w]
    puts $out "dbu [$tech getDbUnitsPerMicron]"
    puts $out "def $def"
    foreach via [concat [$tech getVias] [$block getVias]] {
        if {[catch {rv_layers $via} layers]} continue
        puts $out "vialayers [$via getName] [join $layers " "]"
    }
    foreach layer [$tech getLayers] {
        if {[$layer getType] eq "ROUTING"} { puts $out "width [$layer getName] [$layer getWidth]" }
    }
    set seen {}
    dict for {name cands} $candidates {
        foreach via $cands {
            if {[$via getName] in $seen} continue
            lappend seen [$via getName]
            foreach box [$via getBoxes] {
                puts $out "viabox [$via getName] [[$box getTechLayer] getName] [$box xMin] [$box yMin] [$box xMax] [$box yMax]"
            }
        }
    }
    foreach site $survey { puts $out "site [join $site " "]" }
    close $out
}

proc rv_run {} {
    set db [ord::get_db]
    set block [[$db getChip] getBlock]
    set tech [$db getTech]
    set dbu [$tech getDbUnitsPerMicron]
    set mode [expr {[info exists ::env(VIBEIC_RV_MODE)] ? $::env(VIBEIC_RV_MODE) : "insert"}]
    set rounds [expr {[info exists ::env(VIBEIC_RV_ROUNDS)] ? $::env(VIBEIC_RV_ROUNDS) : 4}]
    set report $::env(VIBEIC_RV_REPORT)
    set work [file dirname $report]
    set candidates [rv_candidates $tech]
    set allowed {}
    if {$mode eq "insert" && [info exists ::env(VIBEIC_RV_ALLOWED)]} {
        set stream [open $::env(VIBEIC_RV_ALLOWED)]
        foreach line [split [read $stream] \n] {
            if {[lindex $line 0] eq "allow"} { dict set allowed [lindex $line 1] [lrange $line 2 end] }
        }
        close $stream
    }
    set margin 0.0
    foreach layer [$tech getLayers] {
        if {[$layer getType] eq "ROUTING" || [$layer getType] eq "CUT"} {
            set margin [expr {max($margin, [$layer getSpacing] / double($dbu))}]
        }
    }

    write_def "$work/redundant_vias_input.def"
    set rects [rv_def_rects "$work/redundant_vias_input.def"]
    # Decode every signal wire once; list the single-cut vias that have a
    # multi-cut candidate.
    set wires {}
    set sites {}
    set survey {}
    set before {}
    foreach net [$block getNets] {
        if {[$net getSigType] ne "SIGNAL" && [$net getSigType] ne "CLOCK"} continue
        set wire [$net getWire]
        if {$wire eq "NULL" || $wire eq ""} continue
        set ops [rv_decode $wire [rv_net_rects $rects $net]]
        dict set wires $net $ops
        set rule NULL
        foreach op $ops {
            if {[lindex $op 0] in {PATH JUNCTION SHORT VWIRE}} { set rule [lindex $op end] }
            if {[lindex $op 0] ne "TECH_VIA"} continue
            lassign $op - via jid xy
            set name [$via getName]
            if {[rv_cuts $via] == 1} { dict incr before [lindex [rv_layers $via] 1] }
            if {![dict exists $candidates $name]} continue
            # A wire on a non-default rule is wider than the characterized one.
            if {$rule ne "NULL" && $rule ne ""} continue
            set cands [dict get $candidates $name]
            if {$mode eq "insert" && [info exists ::env(VIBEIC_RV_ALLOWED)]} {
                set index [llength $survey]
                lappend survey $index
                set keep {}
                if {[dict exists $allowed $index]} {
                    lassign [dict get $allowed $index] ax ay aname
                    if {$ax != [lindex $xy 0] || $ay != [lindex $xy 1] || $aname ne $name} {
                        error "redundant_vias: characterization site $index is $aname at $ax $ay, the database has $name at $xy"
                    }
                    foreach cand $cands {
                        if {[$cand getName] in [lrange [dict get $allowed $index] 3 end]} { lappend keep $cand }
                    }
                }
                if {![llength $keep]} continue
                set cands $keep
            } elseif {$mode eq "survey"} {
                lappend survey [list [llength $survey] {*}$xy $name [string map {"\\" ""} [$net getName]] {*}[lmap c $cands {$c getName}]]
            }
            lappend sites [list $net $jid $xy $via $cands]
        }
    }
    if {$mode eq "survey"} {
        rv_write_survey $report $tech $block "$work/redundant_vias_input.def" $survey $candidates
        return
    }

    set baseline [rv_check "$work/redundant_vias_drc_before.rpt"]
    set choice {}
    if {$mode eq "insert"} {
        for {set i 0} {$i < [llength $sites]} {incr i} { dict set choice $i 0 }
    }
    # Encode, check, and send every via a new marker touches to its next
    # candidate (or back to its original); the last round's check is final.
    set reverted 0
    for {set round 1} {1} {incr round} {
        set swaps {}
        dict for {i k} $choice {
            lassign [lindex $sites $i] net jid xy via cands
            dict set swaps $net $jid [lindex $cands $k]
        }
        foreach net [dict keys $wires] {
            set s [expr {[dict exists $swaps $net] ? [dict get $swaps $net] : {}}]
            rv_encode [$net getWire] [dict get $wires $net] $s
        }
        set final [rv_check "$work/redundant_vias_drc_round$round.rpt"]
        set new [rv_new $final $baseline]
        puts "redundant_vias: round $round swaps=[dict size $choice] new_markers=[llength $new]"
        if {[llength $new] == 0} break
        if {$round > $rounds} {
            # Out of rounds with markers left: nothing is kept.
            foreach net [dict keys $wires] { rv_encode [$net getWire] [dict get $wires $net] {} }
            set choice {}
            set reverted 1
            set final [rv_check "$work/redundant_vias_drc_reverted.rpt"]
            set new [rv_new $final $baseline]
            break
        }
        dict for {i k} $choice {
            lassign [lindex $sites $i] net jid xy via cands
            set hit 0
            foreach box $new {
                if {[rv_touches $box [lindex $cands $k] {*}$xy $dbu $margin]} { set hit 1; break }
            }
            if {!$hit} continue
            if {$k + 1 < [llength $cands]} { dict set choice $i [expr {$k + 1}] } else { dict unset choice $i }
        }
    }

    set after $before
    set out [open $report w]
    puts $out "mode $mode"
    puts $out "baseline_markers [llength $baseline]"
    puts $out "final_markers [llength $final]"
    puts $out "reverted_all $reverted"
    puts $out "candidates [llength $sites]"
    puts $out "kept [dict size $choice]"
    dict for {i k} $choice {
        lassign [lindex $sites $i] net jid xy via cands
        set to [lindex $cands $k]
        set cut [lindex [rv_layers $via] 1]
        dict incr after $cut -1
        puts $out "swap [$net getName] [lindex $xy 0] [lindex $xy 1] [$via getName] [$to getName]"
    }
    dict for {cut n} $before {
        puts $out "single_cut $cut [dict get $before $cut] [dict get $after $cut]"
        utl::metric_int "route__vias__singlecut__${cut}__before" [dict get $before $cut]
        utl::metric_int "route__vias__singlecut__${cut}__after" [dict get $after $cut]
    }
    utl::metric_int "route__vias__redundant__kept" [dict size $choice]
    utl::metric_int "route__vias__redundant__new_markers" [llength $new]
    close $out
}
