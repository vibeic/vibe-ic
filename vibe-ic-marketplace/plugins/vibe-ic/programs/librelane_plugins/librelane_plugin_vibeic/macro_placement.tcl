source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
read_current_odb

# Reuse the design core fence and macro halos; pads and standard cells retain
# their native placement status. Only hard macros are offered to Hier-RTLMP.
set block [ord::get_db_block]
set macros 0
set non_macros {}
foreach inst [$block getInsts] {
    if {[[$inst getMaster] isBlock]} {
        incr macros
        $inst setPlacementStatus UNPLACED
    } else {
        lappend non_macros [list $inst [$inst getLocation] [$inst getOrient] \
                                [$inst getPlacementStatus]]
    }
}
if {$macros > 0} {
    set core [$block getCoreArea]
    set dbu [$block getDbUnitsPerMicron]
    set channel_x [expr {2.0 * $::env(FP_MACRO_HORIZONTAL_HALO)}]
    set channel_y [expr {2.0 * $::env(FP_MACRO_VERTICAL_HALO)}]
    rtl_macro_placer \
        -fence_lx [expr {double([$core xMin]) / $dbu}] \
        -fence_ly [expr {double([$core yMin]) / $dbu}] \
        -fence_ux [expr {double([$core xMax]) / $dbu}] \
        -fence_uy [expr {double([$core yMax]) / $dbu}] \
        -min_channel_size [list $channel_x $channel_y] \
        -report_directory $::env(STEP_DIR)/rtlmp \
        -write_macro_placement $::env(STEP_DIR)/rtlmp-placement.tcl
}
# RTLMP also assigns coarse standard-cell locations to its soft clusters.
# Its macro-placement export omits those locations. Keep the same macro-only
# result here, leaving standard-cell placement to the existing flow steps.
foreach original $non_macros {
    lassign $original inst location orientation status
    $inst setOrient $orientation
    $inst setLocation {*}$location
    $inst setPlacementStatus $status
}
write_views
