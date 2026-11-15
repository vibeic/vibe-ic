drc off
puts "CONVERT_BODY [info body sg13g2::mos_convert]"
puts "SPICE_BODY [info body magic::spice2float]"
puts "ROUND_BODY [info body magic::3digitpastdecimal]"
box 0um 0um 1um 1um
set scale [lindex [box values] 2]
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.309499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 0 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.3095u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 1 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.309501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 2 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.310u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 3 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.310499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 4 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.3105u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 5 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.310501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 6 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.349499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 7 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.3495u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 8 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.349501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 9 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.350u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 10 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.350499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 11 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.3505u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 12 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.350501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 13 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.489499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 14 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.4895u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 15 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.489501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 16 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.490u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 17 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.490499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 18 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.4905u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 19 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.490501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 20 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.949499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 21 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.9495u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 22 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.949501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 23 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.950u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 24 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.950499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 25 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.9505u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 26 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.950501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 27 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.469499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 28 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.4695u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 29 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.469501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 30 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.470u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 31 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.470499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 32 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.4705u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 33 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.470501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 34 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.369499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 35 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.3695u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 36 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.369501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 37 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.370u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 38 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.370499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 39 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.3705u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 40 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.370501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 41 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 19.689499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 42 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 19.6895u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 43 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 19.689501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 44 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 19.690u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 45 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 19.690499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 46 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 19.6905u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 47 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 19.690501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 48 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.464499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 49 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.4645u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 50 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.464501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 51 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.465u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 52 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.465499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 53 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.4655u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 54 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.465501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 55 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.524499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 56 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.5245u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 57 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.524501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 58 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.525u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 59 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.525499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 60 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.5255u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 61 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.525501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 62 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.734499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 63 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.7345u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 64 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.734501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 65 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.735u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 66 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.735499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 67 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.7355u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 68 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.735501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 69 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.424499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 70 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.4245u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 71 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.424501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 72 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.425u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 73 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.425499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 74 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.4255u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 75 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.425501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 76 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.704499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 77 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.7045u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 78 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.704501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 79 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.705u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 80 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.705499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 81 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.7055u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 82 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.705501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 83 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 14.054499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 84 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 14.0545u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 85 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 14.054501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 86 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 14.055u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 87 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 14.055499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 88 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 14.0555u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 89 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 14.055501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 90 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 29.534499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 91 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 29.5345u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 92 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 29.534501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 93 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 29.535u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 94 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 29.535499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 95 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 29.5355u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 96 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 29.535501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 97 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.774499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 98 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.7745u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 99 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.774501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 100 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.775u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 101 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.775499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 102 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.7755u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 103 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.775501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 104 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.874499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 105 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.8745u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 106 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.874501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 107 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.875u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 108 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.875499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 109 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.8755u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 110 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 0.875501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 111 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.224499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 112 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.2245u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 113 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.224501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 114 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.225u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 115 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.225499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 116 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.2255u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 117 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.225501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 118 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.374499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 119 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.3745u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 120 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.374501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 121 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.375u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 122 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.375499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 123 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.3755u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 124 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.375501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 125 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 6.174499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 126 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 6.1745u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 127 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 6.174501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 128 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 6.175u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 129 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 6.175499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 130 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 6.1755u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 131 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 6.175501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 132 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.424499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 133 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.4245u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 134 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.424501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 135 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.425u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 136 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.425499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 137 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.4255u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 138 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.425501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 139 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 49.224499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 140 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 49.2245u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 141 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 49.224501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 142 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 49.225u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 143 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 49.225499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 144 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 49.2255u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 145 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 49.225501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 146 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.084499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 147 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.0845u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 148 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.084501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 149 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.085u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 150 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.085499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 151 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.0855u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 152 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.085501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 153 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.224499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 154 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.2245u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 155 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.224501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 156 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.225u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 157 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.225499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 158 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.2255u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 159 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.225501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 160 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.714499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 161 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.7145u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 162 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.714501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 163 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.715u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 164 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.715499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 165 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.7155u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 166 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.715501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 167 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.324499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 168 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.3245u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 169 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.324501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 170 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.325u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 171 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.325499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 172 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.3255u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 173 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.325501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 174 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.644499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 175 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.6445u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 176 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.644501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 177 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.645u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 178 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.645499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 179 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.6455u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 180 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.645501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 181 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 32.794499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 182 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 32.7945u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 183 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 32.794501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 184 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 32.795u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 185 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 32.795499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 186 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 32.7955u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 187 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 32.795501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 188 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 68.914499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 189 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 68.9145u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 190 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 68.914501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 191 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 68.915u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 192 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 68.915499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 193 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 68.9155u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 194 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 68.915501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 195 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.704499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 196 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.7045u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 197 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.704501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 198 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.705u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 199 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.705499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 200 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.7055u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 201 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.705501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 202 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.924499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 203 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.9245u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 204 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.924501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 205 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.925u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 206 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.925499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 207 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.9255u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 208 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 1.925501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 209 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.694499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 210 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.6945u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 211 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.694501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 212 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.695u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 213 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.695499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 214 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.6955u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 215 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.695501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 216 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 5.224499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 217 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 5.2245u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 218 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 5.224501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 219 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 5.225u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 220 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 5.225499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 221 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 5.2255u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 222 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 5.225501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 223 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 13.584499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 224 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 13.5845u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 225 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 13.584501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 226 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 13.585u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 227 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 13.585499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 228 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 13.5855u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 229 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 13.585501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 230 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 51.534499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 231 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 51.5345u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 232 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 51.534501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 233 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 51.535u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 234 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 51.535499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 235 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 51.5355u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 236 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 51.535501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 237 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 108.294499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 238 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 108.2945u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 239 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 108.294501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 240 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 108.295u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 241 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 108.295499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 242 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 108.2955u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 243 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 108.295501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 244 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.944499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 245 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.9445u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 246 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.944501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 247 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.945u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 248 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.945499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 249 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.9455u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 250 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 2.945501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 251 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.324499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 252 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.3245u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 253 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.324501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 254 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.325u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 255 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.325499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 256 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.3255u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 257 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 3.325501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 258 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 4.654499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 259 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 4.6545u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 260 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 4.654501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 261 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 4.655u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 262 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 4.655499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 263 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 4.6555u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 264 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 4.655501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 265 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.024499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 266 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.0245u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 267 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.024501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 268 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.025u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 269 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.025499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 270 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.0255u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 271 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.025501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 272 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.464499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 273 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.4645u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 274 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.464501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 275 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.465u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 276 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.465499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 277 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.4655u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 278 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 23.465501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 279 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 89.014499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 280 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 89.0145u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 281 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 89.014501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 282 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 89.015u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 283 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 89.015499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 284 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 89.0155u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 285 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 89.015501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 286 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 187.054499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 287 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 187.0545u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 288 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 187.054501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 289 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 187.055u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 290 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 187.055499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 291 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 187.0555u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 292 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 187.055501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 293 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.059499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 294 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.0595u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 295 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.059501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 296 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.060u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 297 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.060499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 298 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.0605u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 299 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 8.060501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 300 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.099499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 301 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.0995u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 302 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.099501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 303 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.100u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 304 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.100499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 305 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.1005u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 306 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 9.100501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 307 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 12.739499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 308 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 12.7395u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 309 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 12.739501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 310 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 12.740u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 311 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 12.740499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 312 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 12.7405u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 313 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 12.740501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 314 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 24.699499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 315 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 24.6995u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 316 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 24.699501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 317 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 24.700u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 318 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 24.700499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 319 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 24.7005u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 320 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 24.700501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 321 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 64.219499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 322 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 64.2195u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 323 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 64.219501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 324 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 64.220u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 325 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 64.220499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 326 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 64.2205u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 327 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 64.220501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 328 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 243.619499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 329 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 243.6195u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 330 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 243.619501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 331 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 243.620u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 332 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 243.620499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 333 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 243.6205u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 334 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 243.620501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 335 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 511.939499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 336 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 511.9395u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 337 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 511.939501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 338 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 511.940u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 339 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 511.940499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 340 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 511.9405u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 341 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 511.940501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 342 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.309499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 343 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.3095u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 344 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.309501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 345 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.310u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 346 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.310499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 347 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.3105u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 348 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.310501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 349 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.349499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 350 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.3495u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 351 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.349501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 352 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.350u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 353 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.350499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 354 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.3505u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 355 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.350501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 356 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.489499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 357 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.4895u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 358 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.489501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 359 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.490u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 360 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.490499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 361 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.4905u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 362 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.490501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 363 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.949499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 364 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.9495u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 365 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.949501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 366 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.950u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 367 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.950499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 368 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.9505u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 369 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.950501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 370 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.469499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 371 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.4695u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 372 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.469501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 373 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.470u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 374 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.470499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 375 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.4705u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 376 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.470501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 377 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.369499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 378 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.3695u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 379 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.369501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 380 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.370u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 381 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.370499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 382 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.3705u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 383 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.370501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 384 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 19.689499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 385 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 19.6895u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 386 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 19.689501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 387 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 19.690u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 388 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 19.690499u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 389 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 19.6905u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 390 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 19.690501u l 1u ng 2]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 391 [expr ([lindex $coords 3]-[lindex $coords 1])*2] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.464499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 392 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.4645u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 393 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.464501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 394 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.465u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 395 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.465499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 396 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.4655u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 397 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.465501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 398 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.524499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 399 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.5245u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 400 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.524501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 401 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.525u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 402 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.525499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 403 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.5255u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 404 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.525501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 405 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.734499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 406 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.7345u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 407 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.734501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 408 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.735u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 409 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.735499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 410 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.7355u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 411 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.735501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 412 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.424499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 413 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.4245u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 414 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.424501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 415 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.425u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 416 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.425499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 417 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.4255u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 418 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.425501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 419 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.704499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 420 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.7045u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 421 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.704501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 422 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.705u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 423 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.705499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 424 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.7055u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 425 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.705501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 426 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 14.054499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 427 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 14.0545u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 428 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 14.054501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 429 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 14.055u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 430 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 14.055499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 431 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 14.0555u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 432 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 14.055501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 433 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 29.534499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 434 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 29.5345u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 435 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 29.534501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 436 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 29.535u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 437 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 29.535499u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 438 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 29.5355u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 439 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 29.535501u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 440 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.774499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 441 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.7745u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 442 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.774501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 443 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.775u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 444 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.775499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 445 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.7755u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 446 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.775501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 447 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.874499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 448 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.8745u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 449 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.874501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 450 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.875u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 451 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.875499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 452 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.8755u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 453 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 0.875501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 454 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.224499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 455 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.2245u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 456 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.224501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 457 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.225u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 458 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.225499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 459 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.2255u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 460 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.225501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 461 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.374499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 462 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.3745u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 463 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.374501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 464 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.375u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 465 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.375499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 466 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.3755u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 467 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.375501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 468 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 6.174499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 469 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 6.1745u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 470 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 6.174501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 471 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 6.175u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 472 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 6.175499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 473 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 6.1755u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 474 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 6.175501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 475 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.424499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 476 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.4245u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 477 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.424501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 478 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.425u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 479 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.425499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 480 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.4255u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 481 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.425501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 482 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 49.224499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 483 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 49.2245u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 484 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 49.224501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 485 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 49.225u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 486 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 49.225499u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 487 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 49.2255u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 488 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 49.225501u l 1u ng 5]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 489 [expr ([lindex $coords 3]-[lindex $coords 1])*5] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.084499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 490 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.0845u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 491 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.084501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 492 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.085u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 493 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.085499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 494 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.0855u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 495 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.085501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 496 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.224499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 497 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.2245u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 498 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.224501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 499 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.225u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 500 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.225499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 501 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.2255u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 502 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.225501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 503 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.714499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 504 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.7145u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 505 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.714501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 506 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.715u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 507 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.715499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 508 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.7155u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 509 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.715501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 510 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.324499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 511 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.3245u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 512 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.324501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 513 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.325u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 514 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.325499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 515 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.3255u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 516 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.325501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 517 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.644499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 518 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.6445u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 519 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.644501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 520 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.645u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 521 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.645499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 522 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.6455u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 523 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.645501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 524 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 32.794499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 525 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 32.7945u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 526 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 32.794501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 527 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 32.795u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 528 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 32.795499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 529 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 32.7955u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 530 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 32.795501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 531 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 68.914499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 532 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 68.9145u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 533 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 68.914501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 534 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 68.915u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 535 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 68.915499u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 536 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 68.9155u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 537 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 68.915501u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 538 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.704499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 539 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.7045u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 540 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.704501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 541 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.705u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 542 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.705499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 543 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.7055u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 544 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.705501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 545 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.924499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 546 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.9245u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 547 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.924501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 548 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.925u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 549 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.925499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 550 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.9255u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 551 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 1.925501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 552 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.694499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 553 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.6945u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 554 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.694501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 555 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.695u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 556 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.695499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 557 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.6955u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 558 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.695501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 559 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 5.224499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 560 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 5.2245u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 561 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 5.224501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 562 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 5.225u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 563 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 5.225499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 564 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 5.2255u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 565 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 5.225501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 566 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 13.584499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 567 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 13.5845u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 568 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 13.584501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 569 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 13.585u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 570 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 13.585499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 571 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 13.5855u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 572 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 13.585501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 573 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 51.534499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 574 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 51.5345u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 575 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 51.534501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 576 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 51.535u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 577 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 51.535499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 578 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 51.5355u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 579 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 51.535501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 580 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 108.294499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 581 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 108.2945u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 582 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 108.294501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 583 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 108.295u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 584 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 108.295499u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 585 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 108.2955u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 586 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 108.295501u l 1u ng 11]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 587 [expr ([lindex $coords 3]-[lindex $coords 1])*11] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.944499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 588 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.9445u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 589 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.944501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 590 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.945u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 591 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.945499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 592 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.9455u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 593 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 2.945501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 594 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.324499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 595 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.3245u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 596 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.324501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 597 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.325u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 598 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.325499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 599 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.3255u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 600 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 3.325501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 601 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 4.654499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 602 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 4.6545u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 603 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 4.654501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 604 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 4.655u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 605 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 4.655499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 606 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 4.6555u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 607 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 4.655501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 608 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.024499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 609 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.0245u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 610 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.024501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 611 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.025u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 612 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.025499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 613 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.0255u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 614 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.025501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 615 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.464499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 616 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.4645u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 617 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.464501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 618 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.465u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 619 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.465499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 620 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.4655u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 621 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 23.465501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 622 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 89.014499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 623 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 89.0145u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 624 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 89.014501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 625 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 89.015u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 626 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 89.015499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 627 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 89.0155u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 628 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 89.015501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 629 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 187.054499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 630 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 187.0545u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 631 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 187.054501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 632 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 187.055u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 633 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 187.055499u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 634 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 187.0555u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 635 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 187.055501u l 1u ng 19]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 636 [expr ([lindex $coords 3]-[lindex $coords 1])*19] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.059499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 637 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.0595u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 638 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.059501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 639 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.060u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 640 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.060499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 641 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.0605u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 642 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 8.060501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 643 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.099499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 644 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.0995u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 645 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.099501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 646 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.100u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 647 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.100499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 648 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.1005u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 649 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 9.100501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 650 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 12.739499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 651 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 12.7395u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 652 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 12.739501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 653 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 12.740u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 654 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 12.740499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 655 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 12.7405u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 656 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 12.740501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 657 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 24.699499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 658 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 24.6995u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 659 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 24.699501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 660 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 24.700u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 661 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 24.700499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 662 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 24.7005u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 663 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 24.700501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 664 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 64.219499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 665 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 64.2195u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 666 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 64.219501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 667 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 64.220u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 668 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 64.220499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 669 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 64.2205u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 670 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 64.220501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 671 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 243.619499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 672 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 243.6195u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 673 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 243.619501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 674 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 243.620u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 675 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 243.620499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 676 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 243.6205u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 677 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 243.620501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 678 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 511.939499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 679 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 511.9395u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 680 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 511.939501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 681 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 511.940u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 682 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 511.940499u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 683 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 511.9405u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 684 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 511.940501u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 685 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 28u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 686 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w 67.8235u l 1u ng 7]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 687 [expr ([lindex $coords 3]-[lindex $coords 1])*7] $scale $w"
set cv [sg13g2::sg13_lv_pmos_convert [list w 512u l 1u ng 52]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 688 [expr ([lindex $coords 3]-[lindex $coords 1])*52] $scale $w"
set cv [sg13g2::sg13_lv_nmos_convert [list w .4649u l 1u ng 3]]
set w [dict get $cv w]
set hw [::tcl::mathop::/ $w 2.0]
box 0um 0um 0um 0um
box grow n ${hw}um
box grow s ${hw}um
set coords [box values]
puts "ROW 689 [expr ([lindex $coords 3]-[lindex $coords 1])*3] $scale $w"
puts OWN_SWEEP_DONE
quit -noprompt
