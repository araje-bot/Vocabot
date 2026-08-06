// ============================================================================
// Desk Companion Robot — Parametric Enclosure (v0.1, starting point)
// Units: mm. Open in OpenSCAD; Window > Customizer gives you a GUI panel
// for every parameter below instead of editing code directly.
//
// Two independently-printable parts, selected via the `part` dropdown:
//   - "base": fixed base housing the Raspberry Pi 4 + rotation servo
//   - "head": rotating head housing the display + speaker + mic
//   - "preview": both assembled, for visual inspection only (not for export)
//
// CONFIDENCE LEVELS (read before printing anything):
//   - Pi 4 mounting hole spacing/board size: confirmed, standard.
//   - Servo dimensions: standard SG90-class micro servo, confirmed.
//   - ESP32-2432S032R (3.2" CYD) board size: approximate from datasheet —
//     verify against the physical board before finalizing disp_* values.
//   - Speaker / microphone dimensions: PLACEHOLDERS. You haven't sourced
//     these parts yet — measure the real ones and update speaker_* / mic_*.
//   - Pi/servo clearance inside the base: reasoned geometrically but not
//     visually verified (I can't render OpenSCAD myself). Open this in
//     OpenSCAD and check the preview before trusting it — nudge
//     pi_offset_from_center or base_diameter if anything overlaps.
// ============================================================================

/* [Part to render] */
part = "preview"; // [preview, base, head]

/* [Global] */
wall = 2.5;
$fn = 96;

/* [Base shell] */
base_diameter = 140;
base_height = 50;
base_bottom_thickness = 3;

/* [Base ventilation] */
vent_count = 14;
vent_width = 2.5;
vent_height = 20;
vent_z_offset = 20;   // must stay within the hollow band (see base_shell)

/* [Raspberry Pi 4 mount - confirmed dimensions] */
pi_length = 85;
pi_width = 56;
pi_hole_dx = 58;               // mounting hole spacing, long axis
pi_hole_dy = 49;                // mounting hole spacing, short axis
pi_hole_d = 2.7;                // for M2.5 self-tapping into printed standoffs
pi_standoff_od = 6.5;
pi_standoff_h = 8;
pi_offset_from_center = [0, -45, 0];   // shifts the Pi off-center, clear of the servo boss

/* [Servo mount - SG90-class micro servo, confirmed dimensions] */
servo_body_l = 23;
servo_body_w = 12.2;
servo_body_h = 29;
servo_flange_span = 32.5;       // outer edge-to-edge across both mounting flanges
servo_hole_d = 2.2;
servo_shaft_hole_d = 6;         // clearance for the horn/shaft through the base top

/* [Head shell] */
head_diameter = 95;
head_height = 60;
head_tilt_deg = 12;              // forward tilt toward the user, applied at assembly

/* [Display cutout - ESP32-2432S032R 3.2" CYD - VERIFY against real part] */
disp_board_w = 92;
disp_board_h = 53;
disp_pocket_depth = 16;          // clearance for back-mounted connectors
disp_screen_w = 73;
disp_screen_h = 49;
disp_corner_r = 3;

/* [Speaker - PLACEHOLDER, update once sourced] */
speaker_diameter = 40;
speaker_depth = 10;
speaker_grille_hole_d = 2;
speaker_grille_rows = 7;

/* [Microphone - PLACEHOLDER, update once sourced] */
mic_hole_d = 6;

// ============================================================================
// Helpers
// ============================================================================

module rounded_rect(w, h, r) {
    hull() {
        for (x = [-w/2 + r, w/2 - r])
            for (y = [-h/2 + r, h/2 - r])
                translate([x, y, 0]) circle(r = r);
    }
}

module pi4_standoffs() {
    for (x = [-pi_hole_dx/2, pi_hole_dx/2])
        for (y = [-pi_hole_dy/2, pi_hole_dy/2])
            translate([x, y, 0])
                difference() {
                    cylinder(h = pi_standoff_h, d = pi_standoff_od);
                    translate([0, 0, -0.1])
                        cylinder(h = pi_standoff_h + 0.2, d = pi_hole_d);
                }
}

// Servo body + flange screw holes, centered at the origin, shaft pointing +Z.
module servo_pocket() {
    cube([servo_body_l, servo_body_w, servo_body_h], center = true);
    for (x = [-servo_flange_span/2, servo_flange_span/2])
        translate([x, 0, servo_body_h/2 - 4])
            rotate([0, 90, 0])
                cylinder(h = 6, d = servo_hole_d, center = true);
}

module vent_band() {
    for (i = [0 : vent_count - 1]) {
        angle = i * 360 / vent_count;
        rotate([0, 0, angle])
            translate([base_diameter/2 - wall - 0.1, 0, vent_z_offset])
                cube([wall + 0.2, vent_width, vent_height], center = true);
    }
}

// ============================================================================
// Base: fixed part, houses the Raspberry Pi 4 and the rotation servo
// ============================================================================

module base_shell() {
    hollow_bottom = base_bottom_thickness;
    hollow_top = base_height - wall;   // thin solid lid remains at the very top

    difference() {
        cylinder(h = base_height, d = base_diameter);

        // Hollow interior (Pi + cable routing live in here)
        translate([0, 0, hollow_bottom])
            cylinder(h = hollow_top - hollow_bottom, d = base_diameter - 2*wall);

        vent_band();

        // Shaft clearance hole through the top lid, centered
        translate([0, 0, base_height - wall - 0.1])
            cylinder(h = wall + 0.2, d = servo_shaft_hole_d + 6);
    }

    // Pi 4 standoffs on the floor, offset clear of the central servo boss
    translate(pi_offset_from_center)
        translate([0, 0, hollow_bottom])
            pi4_standoffs();

    // Servo mounting boss: local post at the center, floor to just under the
    // lid, with the servo pocket carved into its upper portion.
    servo_post_h = base_height - hollow_bottom - wall;
    translate([0, 0, hollow_bottom])
        difference() {
            cylinder(h = servo_post_h, d = servo_flange_span + 10);
            translate([0, 0, servo_post_h - servo_body_h/2 - 1])
                servo_pocket();
        }
}

// ============================================================================
// Head: rotating part — display (forward face) + speaker + mic
// ============================================================================

module head_shell() {
    dome_cyl_h = head_height - head_diameter/4;

    difference() {
        // Outer shape: cylinder base + domed top (hull with a sphere)
        hull() {
            cylinder(h = dome_cyl_h, d = head_diameter);
            translate([0, 0, dome_cyl_h])
                sphere(d = head_diameter);
        }

        // Hollow interior, same shape shrunk by wall thickness
        translate([0, 0, wall])
            hull() {
                cylinder(h = dome_cyl_h - wall, d = head_diameter - 2*wall);
                translate([0, 0, dome_cyl_h - wall])
                    sphere(d = head_diameter - 2*wall);
            }

        // Display pocket (recess for the board + connectors), front face = -Y
        translate([0, -head_diameter/2 + disp_pocket_depth/2, head_height/2])
            rotate([90, 0, 0])
                linear_extrude(height = disp_pocket_depth)
                    rounded_rect(disp_board_w + 1, disp_board_h + 1, disp_corner_r);

        // Screen opening — smaller than the pocket, leaves a bezel lip
        translate([0, -head_diameter/2 - 1, head_height/2])
            rotate([90, 0, 0])
                linear_extrude(height = wall + 2)
                    rounded_rect(disp_screen_w, disp_screen_h, disp_corner_r);

        // Speaker opening, below the display
        translate([0, -head_diameter/2 - 1, head_height/2 - disp_board_h/2 - speaker_diameter/2 - 6])
            rotate([90, 0, 0])
                cylinder(h = wall + speaker_depth, d = speaker_diameter);

        // Speaker grille — grid of small holes, circularly masked
        for (row = [0 : speaker_grille_rows - 1])
            for (col = [0 : speaker_grille_rows - 1]) {
                gx = (col - (speaker_grille_rows - 1)/2) * (speaker_diameter / speaker_grille_rows);
                gz = (row - (speaker_grille_rows - 1)/2) * (speaker_diameter / speaker_grille_rows);
                if (sqrt(gx*gx + gz*gz) < speaker_diameter/2 - 2)
                    translate([gx, -head_diameter/2 - 1,
                                head_height/2 - disp_board_h/2 - speaker_diameter/2 - 6 + gz])
                        rotate([90, 0, 0])
                            cylinder(h = wall + 2, d = speaker_grille_hole_d);
            }

        // Microphone hole, top of the head
        translate([0, 0, head_height - 5])
            cylinder(h = 10, d = mic_hole_d);
    }

    // Bottom mounting boss for the servo horn — GENERIC single-screw
    // placeholder. Replace with your actual servo horn's hole pattern.
    translate([0, 0, -3])
        difference() {
            cylinder(h = 6, d = 20);
            translate([0, 0, -1])
                cylinder(h = 8, d = 2.2);
        }
}

// ============================================================================
// Render selection
// ============================================================================

if (part == "base") {
    base_shell();
} else if (part == "head") {
    head_shell();
} else {
    // Visual check only — export base and head separately for printing.
    base_shell();
    translate([0, 0, base_height])
        rotate([head_tilt_deg, 0, 0])
            head_shell();
}
