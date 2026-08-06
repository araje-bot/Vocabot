// ============================================================================
// Desk Companion Robot — Parametric Enclosure (v0.2)
// Units: mm. Open in OpenSCAD; Window > Customizer exposes every parameter
// below as a GUI panel instead of editing code.
//
// v0.2 replaces v0.1's cylindrical body with an Echo Show 5-style wedge:
// upright display face tilted back, wide stable base, Rams-minimal surfaces
// (no ornament — every opening is a real vent, port, or aperture).
//
// PARTS (set `part` below):
//   base    — houses Pi 4 + ICE Tower cooler + tilt servo
//   lid     — closes the base, carries the cooler exhaust vent
//   head    — houses display + camera, tilts on the servo axis
//   clamp   — rear retainer plate holding the display module
//   plate   — all four laid out for printing
//   preview — assembled, visual inspection only (do not export)
//
// CONFIDENCE LEVELS — read before printing:
//   CONFIRMED  Pi 4 board 85x56 and its 58x49 hole pattern (official spec;
//              the pattern really is off-center — do not "fix" it).
//   CONFIRMED  SG90-class servo envelope.
//   MEASURE    cooler_h, disp_pcb_w/h, glass_w/h — defaults are estimates.
//              base_h derives from cooler_h; if your cooler is taller,
//              raise base_h by the same amount.
//   VERIFY     The hinge/servo region is the least certain geometry here.
//              Render `preview`, sweep head_tilt through its range, and check
//              the servo pocket, cable slot, and head corners for collisions
//              before printing anything.
// ============================================================================

/* [Part to render] */
part = "preview"; // [preview, base, lid, head, clamp, plate]

/* [MEASURE THESE — everything derives from them] */
cooler_h   = 55;    // Pi board top surface -> top of ICE Tower fans
disp_pcb_w = 93.7;  // display module PCB width
disp_pcb_h = 55.9;  // display module PCB height
glass_w    = 74;    // exposed touch glass width
glass_h    = 56;    // exposed touch glass height

/* [Base] */
base_w   = 150;
base_d   = 120;
base_h   = 85;      // = 11.4 board top + cooler_h + ~15 fan intake air + lid
lid_t    = 3;
wall     = 3;
floor_t  = 4;
fillet_r = 6;

/* [Head] */
head_w    = 118;
head_d    = 34;
head_h    = 88;
head_tilt = 12;     // degrees back from vertical, neutral pose

/* [Hinge] */
pivot_y = 38;       // pivot axis, global Y
pivot_z = 88;       // pivot axis, global Z
servo_x = -55;      // servo end of the axis
idler_x = 55;       // free-pivot end

/* [Hidden] */
$fn = 48;
eps = 0.01;

base_body_h = base_h - lid_t;   // base shell stops here; lid caps it
standoff_h  = 6;
board_top_z = floor_t + standoff_h + 1.4;

// Pi 4 mounting holes: 3.5mm inset, 58 x 49 spacing. Board spans
// X -42.5..+42.5, Y -43..+13 (sits rearward so ports exit the back).
pi_holes = [[-39, -39.5], [-39, 9.5], [19, -39.5], [19, 9.5]];

// ============================================================================
// PRIMITIVES
// ============================================================================

// Box with rounded vertical edges, centered in XY, sitting on Z=0.
module rbox(w, d, h, r) {
    hull()
        for (x = [-w/2 + r, w/2 - r], y = [-d/2 + r, d/2 - r])
            translate([x, y, 0]) cylinder(r = r, h = h);
}

// Rounded rectangle, 2D, centered, overall size w x h.
module rrect(w, h, r) {
    offset(r = r) square([w - 2*r, h - 2*r], center = true);
}

// Perforation grids — one module per drilling axis. Explicit beats clever.
module perf_x(ny, nz, pitch, dia, len) {
    for (i = [0 : ny-1]) for (j = [0 : nz-1])
        translate([0, (i - (ny-1)/2)*pitch, (j - (nz-1)/2)*pitch])
            rotate([0, 90, 0]) cylinder(d = dia, h = len, center = true);
}

module perf_y(nx, nz, pitch, dia, len) {
    for (i = [0 : nx-1]) for (j = [0 : nz-1])
        translate([(i - (nx-1)/2)*pitch, 0, (j - (nz-1)/2)*pitch])
            rotate([90, 0, 0]) cylinder(d = dia, h = len, center = true);
}

module perf_z(nx, ny, pitch, dia, len) {
    for (i = [0 : nx-1]) for (j = [0 : ny-1])
        translate([(i - (nx-1)/2)*pitch, (j - (ny-1)/2)*pitch, 0])
            cylinder(d = dia, h = len, center = true);
}

// Boss with a heat-set insert bore. Every fastener here is an insert, never
// self-tapping — these joints get opened repeatedly.
//
// `embed` extends the boss embed_mm past its own local Z=0 (i.e. behind
// wherever it's placed) so it genuinely overlaps the surface it's meant to
// fuse to, rather than just touching it face-to-face. A union of two solids
// that only share a boundary plane is not a robust manifold merge -- CGAL
// can (and here, did) leave them as separate volumes in the output mesh,
// which means a floating/detached piece in the sliced print. Verified via
// actual render: before this fix, base+head reported 8 separate volumes
// each; this is not a cosmetic concern.
module boss(od, bore, h, embed_mm = 0.4) {
    difference() {
        translate([0, 0, -embed_mm]) cylinder(d = od, h = h + embed_mm);
        translate([0, 0, -embed_mm - eps])
            cylinder(d = bore, h = h + embed_mm + 2*eps);
    }
}

// ============================================================================
// BASE
// ============================================================================

module pi_standoffs() {
    for (p = pi_holes)
        translate([p[0], p[1], floor_t]) boss(7, 4.2, standoff_h);
}

// FIXED: sitting at Z=70 with nothing beneath them, these bosses were
// floating 5-7mm clear of the nearest wall and well above the floor slab
// (Z 0-4) -- confirmed by render (contributed to base's 8-volume count).
// A support pillar ties each one down to the floor, same fix pattern as
// idler_support() on the lid.
module lid_bosses() {
    for (x = [-65, 65], y = [-50, 50]) {
        translate([x, y, base_body_h - 12]) boss(8, 4.2, 12);
        translate([x, y, floor_t - 0.4])
            cylinder(d = 8, h = (base_body_h - 12) - floor_t + 0.4);
    }
}

// Single clearance windows rather than per-connector cutouts: tolerant of
// board variance, easier to print, easier to service.
module port_cutouts() {
    // Rear wall — Pi power / micro-HDMI / AV edge.
    translate([0, -base_d/2, 19])
        rotate([90, 0, 0])
            linear_extrude(height = wall*4, center = true) rrect(90, 22, 2);
    // Right wall — USB-A stacks + Ethernet.
    translate([base_w/2, -15, 19])
        rotate([0, 90, 0])
            linear_extrude(height = wall*4, center = true) rrect(22, 60, 2);
}

// Intakes low on both sides, exhaust high in the lid, so convection assists
// the fans instead of fighting them.
module base_vents() {
    translate([-base_w/2, -15, 22]) perf_x(8, 4, 7, 4, wall*4);
    translate([ base_w/2,  35, 22]) perf_x(6, 4, 7, 4, wall*4);
}

module foot_recesses() {
    for (x = [-58, 58], y = [-45, 45])
        translate([x, y, -eps]) cylinder(d = 12, h = 1.5 + eps);
}

// Servo drops in from above once the lid is off, shaft landing on the pivot
// axis. Pocket opens upward deliberately: it makes the servo the single
// easiest part to swap.
module servo_pocket() {
    translate([servo_x, pivot_y, base_body_h - 11])
        cube([23.5, 12.5, 23], center = true);
}

// FIXED: same floating-boss issue as lid_bosses -- 5-17mm clear of the
// nearest wall, well above the floor. Pillar ties each one down.
module servo_tab_bosses() {
    for (dy = [-14, 14]) {
        translate([servo_x, pivot_y + dy, base_body_h - 6]) boss(6, 1.6, 6);
        translate([servo_x, pivot_y + dy, floor_t - 0.4])
            cylinder(d = 6, h = (base_body_h - 6) - floor_t + 0.4);
    }
}

// Lives on the lid, not the base: the pivot sits 3mm above the lid's top
// face, so a post grown from the base would float unsupported above it.

// Slack channel: the camera->display and Pi->camera jumpers must never go
// taut through the tilt range. Tension on these has caused dropouts.
// FIXED: outer cube started exactly at Z=floor_t (touching the floor's top
// face with zero overlap) -- the same coincident-face defect boss() had.
// Embedding 0.4mm into the floor gives it a real fused connection.
module wire_channel() {
    difference() {
        translate([-50, base_d/2 - wall - 15, floor_t - 0.4])
            cube([100, 10, 6.4]);
        translate([-50 - eps, base_d/2 - wall - 13, floor_t + 2])
            cube([100 + 2*eps, 6, 6]);
    }
}

module base() {
    difference() {
        union() {
            difference() {
                rbox(base_w, base_d, base_body_h, fillet_r);
                translate([0, 0, floor_t])
                    rbox(base_w - 2*wall, base_d - 2*wall,
                         base_body_h, fillet_r - wall);
            }
            pi_standoffs();
            lid_bosses();
            servo_tab_bosses();
            wire_channel();
        }
        port_cutouts();
        base_vents();
        foot_recesses();
        servo_pocket();
    }
}

// ============================================================================
// LID
// ============================================================================

// Pivot axis sits at global Z=pivot_z, i.e. (pivot_z - base_body_h) above
// the lid's own origin. Pillar carries the idler end up to it. Embeds 0.4mm
// into the lid (not the old 0.01mm) for a real fused overlap -- see boss()'s
// comment for why that distinction matters.
module idler_support() {
    pz = pivot_z - base_body_h;   // pivot height in lid-local coords
    embed_mm = 0.4;
    translate([idler_x, pivot_y, lid_t - embed_mm])
        cylinder(d = 12, h = pz - lid_t + embed_mm);
    translate([idler_x, pivot_y, pz])
        rotate([0, -90, 0]) cylinder(d = 5, h = 8);
}

module lid() {
    difference() {
        union() {
            rbox(base_w, base_d, lid_t, fillet_r);
            idler_support();
            // Locating lip, 0.4mm clearance so it drops in by hand.
            translate([0, 0, -2])
                difference() {
                    rbox(base_w - 2*wall - 0.4, base_d - 2*wall - 0.4,
                         2, fillet_r - wall);
                    translate([0, 0, -eps])
                        rbox(base_w - 2*wall - 4.4, base_d - 2*wall - 4.4,
                             2 + 2*eps, max(fillet_r - wall - 2, 1));
                }
        }
        // Cooler exhaust, directly over the fans.
        translate([0, -15, 0]) perf_z(9, 9, 7, 4, lid_t*6);
        // Four identical M3 screws — the only fasteners on the base.
        for (x = [-65, 65], y = [-50, 50])
            translate([x, y, 0]) cylinder(d = 3.4, h = lid_t*6, center = true);
        // Servo access.
        translate([servo_x, pivot_y, 0])
            cube([28, 16, lid_t*6], center = true);
    }
}

// ============================================================================
// HEAD
// ============================================================================
// Head-local origin: bottom, centered in X and depth. Front face at +Y.
// Pivot passes through head-local (0, -5, 10).

// FIXED: these previously anchored 4-8mm short of the front inner wall
// (head_d/2 - wall - 4, etc.) -- floating in every axis, confirmed by
// render (8 disconnected volumes) and by direct measurement (4mm/13mm
// gaps to the nearest wall). Anchoring at the wall face itself
// (head_d/2 - wall) with boss()'s embed lets these actually fuse into the
// wall and project backward into the cavity as real standoffs. Also fixed
// bore from 3.6mm to 4.2mm to match the M2.5 heat-set insert used
// everywhere else -- the smaller bore was inconsistent with that rule.
module disp_bosses() {
    for (x = [-1, 1], z = [-1, 1])
        translate([x * (disp_pcb_w/2 - 4),
                   head_d/2 - wall,
                   32 + z * (disp_pcb_h/2 - 4)])
            rotate([90, 0, 0]) boss(7, 4.2, 8);
}

// FIXED: previously centered entirely within the hollow interior (never
// touching the wall's solid material at all), so it was a no-op cut --
// nothing to carve. Repositioned to actually straddle the wall thickness
// and extend into the cavity far enough for the camera module (~6mm
// thick) plus clearance for its connector/wires.
module cam_pocket() {
    translate([0, head_d/2 - wall - 4, 72])
        rotate([90, 0, 0]) cube([24, 21, 12], center = true);
}

// Same floating-boss fix as disp_bosses -- anchored at the wall face now.
module cam_bosses() {
    for (dx = [-8, 8])
        translate([dx, head_d/2 - wall, 72])
            rotate([90, 0, 0]) boss(5, 1.6, 8);
}

// Aperture must be >= the glass on all four sides: resistive touch needs
// finger pressure right to the panel edge, so no bezel overhang anywhere.
module disp_aperture() {
    translate([0, 0, 32])
        rotate([90, 0, 0])
            linear_extrude(height = head_d*3, center = true)
                rrect(glass_w, glass_h, 2);
}

module cam_aperture() {
    translate([0, 0, 72])
        rotate([90, 0, 0]) cylinder(d = 7, h = head_d*3, center = true);
}

module speaker_perf() {
    translate([0, -head_d/2, 32]) perf_y(6, 6, 5, 3, wall*4);
}

module cable_slot() {
    translate([0, 3, 0])
        linear_extrude(height = wall*4, center = true) rrect(20, 12, 3);
}

module pivot_bores() {
    translate([ 55, -5, 10]) rotate([0, 90, 0])
        cylinder(d = 5.2, h = 24, center = true);
    translate([-55, -5, 10]) rotate([0, 90, 0])
        cylinder(d = 8, h = 24, center = true);   // servo horn recess
}

module head() {
    difference() {
        union() {
            difference() {
                rbox(head_w, head_d, head_h, fillet_r);
                translate([0, 0, wall])
                    rbox(head_w - 2*wall, head_d - 2*wall,
                         head_h - 2*wall, fillet_r - wall);
            }
            disp_bosses();
            cam_bosses();
        }
        disp_aperture();
        cam_aperture();
        cam_pocket();
        speaker_perf();
        cable_slot();
        pivot_bores();
    }
}

// ============================================================================
// DISPLAY CLAMP PLATE
// ============================================================================
// Slotted holes absorb module-to-module dimensional variance — nominally
// identical display boards have measurably differed in this build.

module clamp() {
    difference() {
        linear_extrude(height = 2) rrect(disp_pcb_w + 8, disp_pcb_h + 8, 3);
        for (x = [-1, 1], z = [-1, 1])
            translate([x * (disp_pcb_w/2 - 4), z * (disp_pcb_h/2 - 4), 0])
                hull() for (dx = [-1, 1])
                    translate([dx, 0, 0])
                        cylinder(d = 2.8, h = 10, center = true);
        // Clear the display's own rear components.
        translate([0, 0, -eps])
            linear_extrude(height = 2 + 2*eps)
                rrect(disp_pcb_w - 16, disp_pcb_h - 16, 3);
    }
}

// ============================================================================
// ASSEMBLY / LAYOUT
// ============================================================================

module head_assembled() {
    translate([0, pivot_y, pivot_z])
        rotate([-head_tilt, 0, 0])
            translate([0, 5, -10])
                head();
}

module preview() {
    color("Gainsboro")  base();
    color("WhiteSmoke") translate([0, 0, base_body_h]) lid();
    color("Gainsboro")  head_assembled();
}

module plate() {
    base();
    translate([0, base_d + 15, 0]) lid();
    translate([base_w + 20, 0, 0]) rotate([-90, 0, 0]) head();
    translate([base_w + 20, base_d + 15, 0]) clamp();
}

if      (part == "base")  base();
else if (part == "lid")   lid();
else if (part == "head")  head();
else if (part == "clamp") clamp();
else if (part == "plate") plate();
else                      preview();
