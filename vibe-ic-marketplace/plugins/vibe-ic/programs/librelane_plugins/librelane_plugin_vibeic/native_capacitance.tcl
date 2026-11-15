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
