# vibe-ic step Vibeic.RedundantVias (see redundant_vias.py).
source $::env(SCRIPTS_DIR)/openroad/common/io.tcl
read_current_odb
source [file join [file dirname [info script]] redundant_vias.tcl]
rv_run
write_views
