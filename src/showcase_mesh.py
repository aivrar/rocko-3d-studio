"""High-detail watertight multi-part procedural showcase meshes for Rocko 3D Studio.

Every sub-part is constructed as a closed, outward-wound 2-manifold solid so the
assembled mesh passes strict topology checks (zero boundary edges, zero
non-manifold edges, zero degenerate triangles, consistent outward winding).
"""
import math

# Authored PBR material palette (index matches materials.u8 per-triangle IDs)
MATERIAL_PALETTE = [
    {
        "id": 0,
        "name": "Brushed Titanium",
        "baseColorFactor": [0.73, 0.78, 0.85, 1.0],
        "metallicFactor": 0.86,
        "roughnessFactor": 0.27,
        "emissiveFactor": [0.0, 0.0, 0.0],
    },
    {
        "id": 1,
        "name": "Matte Obsidian Carbon",
        "baseColorFactor": [0.13, 0.16, 0.21, 1.0],
        "metallicFactor": 0.22,
        "roughnessFactor": 0.56,
        "emissiveFactor": [0.0, 0.0, 0.0],
    },
    {
        "id": 2,
        "name": "Anodized Cobalt Trim",
        "baseColorFactor": [0.16, 0.45, 0.86, 1.0],
        "metallicFactor": 0.88,
        "roughnessFactor": 0.23,
        "emissiveFactor": [0.01, 0.03, 0.08],
    },
    {
        "id": 3,
        "name": "Machined Gunmetal",
        "baseColorFactor": [0.29, 0.34, 0.42, 1.0],
        "metallicFactor": 0.82,
        "roughnessFactor": 0.35,
        "emissiveFactor": [0.0, 0.0, 0.0],
    },
    {
        "id": 4,
        "name": "Cyan Optical Core",
        "baseColorFactor": [0.18, 0.88, 1.0, 1.0],
        "metallicFactor": 0.08,
        "roughnessFactor": 0.12,
        "emissiveFactor": [0.22, 0.88, 1.0],
    },
]


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _rot_xyz(pt, rx, ry, rz):
    x, y, z = pt
    if rx:
        cx, sx = math.cos(rx), math.sin(rx)
        y, z = y * cx - z * sx, y * sx + z * cx
    if ry:
        cy, sy = math.cos(ry), math.sin(ry)
        x, z = x * cy + z * sy, -x * sy + z * cy
    if rz:
        cz, sz = math.cos(rz), math.sin(rz)
        x, y = x * cz - y * sz, x * sz + y * cz
    return (x, y, z)


def _xform(pts, translate=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0)):
    tx, ty, tz = translate
    rx, ry, rz = rot
    sx, sy, sz = scale
    out = []
    for x, y, z in pts:
        p = _rot_xyz((x * sx, y * sy, z * sz), rx, ry, rz)
        out.append((p[0] + tx, p[1] + ty, p[2] + tz))
    return out


def _signed_volume6(pts, faces):
    vol6 = 0.0
    for i, j, k in faces:
        vol6 += _dot(pts[i], _cross(pts[j], pts[k]))
    return vol6


class SolidBuilder:
    """Accumulates independent closed outward-wound manifold solids with material IDs."""

    def __init__(self):
        self.points = []
        self.faces = []
        self.materials = []

    def add_solid(self, pts, faces, mat_id, *, mirror_x=False):
        if not pts or not faces:
            return
        # Ensure positive signed volume (outward-facing normals)
        if _signed_volume6(pts, faces) < 0.0:
            faces = [(i, k, j) for i, j, k in faces]

        base = len(self.points)
        self.points.extend(pts)
        for i, j, k in faces:
            self.faces.append((base + i, base + j, base + k))
            self.materials.append(mat_id)

        if mirror_x:
            mbase = len(self.points)
            self.points.extend((-x, y, z) for x, y, z in pts)
            # Mirroring negates handedness, so reverse winding to preserve outward normals
            for i, j, k in faces:
                self.faces.append((mbase + i, mbase + k, mbase + j))
                self.materials.append(mat_id)

    def add_loft(self, rings, mat_id, *, mirror_x=False):
        """Build a closed manifold loft across M rings of N points each."""
        m = len(rings)
        n = len(rings[0])
        pts = []
        for ring in rings:
            pts.extend(ring)
        # Centroid caps for first and last rings (guarantees planar/star-convex clean closure)
        c0 = tuple(sum(p[axis] for p in rings[0]) / n for axis in range(3))
        c1 = tuple(sum(p[axis] for p in rings[-1]) / n for axis in range(3))
        i_c0 = len(pts)
        pts.append(c0)
        i_c1 = len(pts)
        pts.append(c1)

        faces = []
        for r in range(m - 1):
            r0 = r * n
            r1 = (r + 1) * n
            for i in range(n):
                j = (i + 1) % n
                faces.append((r0 + i, r0 + j, r1 + j))
                faces.append((r0 + i, r1 + j, r1 + i))
        # Start cap
        for i in range(n):
            j = (i + 1) % n
            faces.append((i_c0, j, i))
        # End cap
        last = (m - 1) * n
        for i in range(n):
            j = (i + 1) % n
            faces.append((i_c1, last + i, last + j))

        self.add_solid(pts, faces, mat_id, mirror_x=mirror_x)

    def add_beveled_box(self, sx, sy, sz, bevel, mat_id, *,
                        translate=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0), mirror_x=False):
        """Chamfered beveled rectangular solid along Z (clean 32-tri manifold)."""
        hx, hy, hz = sx * 0.5, sy * 0.5, sz * 0.5
        b = min(bevel, hx * 0.42, hy * 0.42, hz * 0.42)

        def quad_ring(rx, ry, z):
            return [
                (rx, ry, z),
                (rx, -ry, z),
                (-rx, -ry, z),
                (-rx, ry, z),
            ]

        rings = [
            quad_ring(hx - b, hy - b, -hz),
            quad_ring(hx, hy, -hz + b),
            quad_ring(hx, hy, hz - b),
            quad_ring(hx - b, hy - b, hz),
        ]
        xrings = [_xform(ring, translate=translate, rot=rot) for ring in rings]
        self.add_loft(xrings, mat_id, mirror_x=mirror_x)

    def add_revolve_annulus(self, profile_rz, segments, mat_id, *,
                            translate=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0),
                            mirror_x=False):
        """Revolve a closed 2D cross-section loop [(r, z), ...] around local Z into a thick-walled ring."""
        pcount = len(profile_rz)
        pts = []
        for s in range(segments):
            ang = (2.0 * math.pi * s) / segments
            ca, sa = math.cos(ang), math.sin(ang)
            for r, z in profile_rz:
                pts.append((r * ca, r * sa, z))
        pts = _xform(pts, translate=translate, rot=rot)
        faces = []
        for s in range(segments):
            s_next = (s + 1) % segments
            b0 = s * pcount
            b1 = s_next * pcount
            for p in range(pcount):
                p_next = (p + 1) % pcount
                faces.append((b0 + p, b0 + p_next, b1 + p_next))
                faces.append((b0 + p, b1 + p_next, b1 + p))
        self.add_solid(pts, faces, mat_id, mirror_x=mirror_x)

    def add_revolve_body(self, profile_rz, segments, mat_id, *,
                         translate=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0),
                         mirror_x=False):
        """Revolve an open meridian [(r, z), ...] around local Z, closed cleanly with axial end poles."""
        # profile_rz has strictly positive radii r > 0; pole caps sit at first/last z
        stations = list(profile_rz)
        pts = []
        # South pole slightly offset if flat cap, or directly on axis
        z0 = stations[0][1]
        z1 = stations[-1][1]
        rings = []
        for r, z in stations:
            ring = []
            for s in range(segments):
                ang = (2.0 * math.pi * s) / segments
                ring.append((r * math.cos(ang), r * math.sin(ang), z))
            rings.append(_xform(ring, translate=translate, rot=rot))

        i_start = len(rings) * segments
        i_end = i_start + 1
        for ring in rings:
            pts.extend(ring)
        pts.extend(_xform([(0.0, 0.0, z0), (0.0, 0.0, z1)], translate=translate, rot=rot))

        faces = []
        for r in range(len(rings) - 1):
            b0 = r * segments
            b1 = (r + 1) * segments
            for s in range(segments):
                sn = (s + 1) % segments
                faces.append((b0 + s, b0 + sn, b1 + sn))
                faces.append((b0 + s, b1 + sn, b1 + s))
        for s in range(segments):
            sn = (s + 1) % segments
            faces.append((i_start, sn, s))
        last = (len(rings) - 1) * segments
        for s in range(segments):
            sn = (s + 1) % segments
            faces.append((i_end, last + s, last + sn))
        self.add_solid(pts, faces, mat_id, mirror_x=mirror_x)

    def add_dome(self, radius, depth, seg_lon, seg_lat, mat_id, *,
                 back_flat_z=0.0, translate=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0),
                 mirror_x=False):
        """Convex hemispherical/ellipsoidal optical lens dome along +Z with closed flat rear cap."""
        profile = []
        # Rear outer lip
        profile.append((radius * 0.96, back_flat_z))
        profile.append((radius, back_flat_z + depth * 0.08))
        for i in range(1, seg_lat):
            theta = (math.pi * 0.5 * i) / seg_lat
            r = radius * math.cos(theta)
            z = back_flat_z + depth * (0.08 + 0.92 * math.sin(theta))
            profile.append((max(r, radius * 0.06), z))
        # Final small crown ring before apex pole
        profile.append((radius * 0.08, back_flat_z + depth * 0.992))
        # Build with explicit apex pole at back_flat_z + depth
        rings = []
        for r, z in profile:
            ring = []
            for s in range(seg_lon):
                ang = (2.0 * math.pi * s) / seg_lon
                ring.append((r * math.cos(ang), r * math.sin(ang), z))
            rings.append(_xform(ring, translate=translate, rot=rot))

        pts = []
        for ring in rings:
            pts.extend(ring)
        i_back = len(pts)
        i_apex = i_back + 1
        pts.extend(_xform([(0.0, 0.0, back_flat_z), (0.0, 0.0, back_flat_z + depth)],
                          translate=translate, rot=rot))
        faces = []
        for r in range(len(rings) - 1):
            b0 = r * seg_lon
            b1 = (r + 1) * seg_lon
            for s in range(seg_lon):
                sn = (s + 1) % seg_lon
                faces.append((b0 + s, b0 + sn, b1 + sn))
                faces.append((b0 + s, b1 + sn, b1 + s))
        for s in range(seg_lon):
            sn = (s + 1) % seg_lon
            faces.append((i_back, sn, s))
        last = (len(rings) - 1) * seg_lon
        for s in range(seg_lon):
            sn = (s + 1) % seg_lon
            faces.append((i_apex, last + s, last + sn))
        self.add_solid(pts, faces, mat_id, mirror_x=mirror_x)


def _hex_hull_ring(z, w_top, w_mid, w_bot, y_top, y_mid_hi, y_mid_lo, y_bot):
    """10-vertex faceted stealth fuselage cross-section ring (CCW looking from +Z)."""
    return [
        (0.0, y_top, z),
        (w_top, y_top - 0.008, z),
        (w_mid, y_mid_hi, z),
        (w_mid * 0.96, y_mid_lo, z),
        (w_bot, y_bot + 0.006, z),
        (0.0, y_bot, z),
        (-w_bot, y_bot + 0.006, z),
        (-w_mid * 0.96, y_mid_lo, z),
        (-w_mid, y_mid_hi, z),
        (-w_top, y_top - 0.008, z),
    ]


def _airfoil_ring(x, z_le, z_te, y_center, thickness, camber=0.008, twist_rad=0.0):
    """10-point beveled aerospace airfoil section in YZ plane at spanwise X."""
    chord = max(0.015, z_le - z_te)
    z_mid = (z_le + z_te) * 0.5
    # Local coordinates (dz from mid, dy from center)
    # Normalized stations: sharp beveled LE, thick forward camber, crisp beveled TE
    t = thickness * 0.5
    raw = [
        (0.50 * chord, 0.0018),
        (0.42 * chord, t * 0.72 + camber * 0.4),
        (0.18 * chord, t * 1.00 + camber),
        (-0.18 * chord, t * 0.72 + camber * 0.6),
        (-0.46 * chord, t * 0.24),
        (-0.50 * chord, -0.0018),
        (-0.46 * chord, -t * 0.20),
        (-0.18 * chord, -t * 0.58 + camber * 0.2),
        (0.18 * chord, -t * 0.78 + camber * 0.1),
        (0.42 * chord, -t * 0.54),
    ]
    ct, st = math.cos(twist_rad), math.sin(twist_rad)
    ring = []
    for dz, dy in raw:
        rz = dz * ct - dy * st
        ry = dz * st + dy * ct
        ring.append((x, y_center + ry, z_mid + rz))
    return ring


def build_valkyrie_drone(size=1):
    """Build the Valkyrie MK-IV Orbital Recon Drone (~5,600 clean watertight triangles).

    Returns (points, faces, face_materials) centered around the origin and scaled
    by `size`. At size=1, total wingspan is ~1.0 unit.
    """
    b = SolidBuilder()
    MAT_TITANIUM = 0
    MAT_OBSIDIAN = 1
    MAT_COBALT = 2
    MAT_GUNMETAL = 3
    MAT_CYAN = 4

    # =========================================================================
    # 1. CENTRAL STEALTH CHASSIS & ARMORED CARAPACE
    # =========================================================================
    # 1a. Lower obsidian stealth core chassis (10-station loft)
    belly_stations = [
        # (z, w_top, w_mid, w_bot, y_top, y_mid_hi, y_mid_lo, y_bot)
        (-0.34, 0.032, 0.044, 0.026, 0.032, 0.020, -0.008, -0.024),
        (-0.26, 0.068, 0.092, 0.056, 0.046, 0.026, -0.020, -0.046),
        (-0.15, 0.108, 0.140, 0.088, 0.056, 0.032, -0.030, -0.064),
        (-0.04, 0.128, 0.162, 0.104, 0.062, 0.036, -0.036, -0.072),
        (0.08, 0.130, 0.164, 0.106, 0.060, 0.034, -0.038, -0.074),
        (0.19, 0.108, 0.138, 0.084, 0.048, 0.024, -0.032, -0.064),
        (0.28, 0.070, 0.092, 0.054, 0.030, 0.012, -0.022, -0.044),
        (0.35, 0.034, 0.046, 0.026, 0.012, 0.002, -0.012, -0.024),
        (0.39, 0.014, 0.019, 0.011, 0.002, -0.002, -0.008, -0.013),
    ]
    b.add_loft([_hex_hull_ring(*st) for st in belly_stations], MAT_OBSIDIAN)

    # 1b. Upper brushed titanium armored carapace cowl (proud of chassis with stepped bevels)
    cowl_stations = [
        (-0.30, 0.036, 0.050, 0.044, 0.066, 0.054, 0.034, 0.028),
        (-0.20, 0.078, 0.102, 0.090, 0.088, 0.072, 0.044, 0.034),
        (-0.08, 0.104, 0.136, 0.122, 0.104, 0.084, 0.048, 0.036),
        (0.04, 0.112, 0.144, 0.128, 0.108, 0.086, 0.048, 0.036),
        (0.16, 0.094, 0.122, 0.106, 0.092, 0.072, 0.038, 0.028),
        (0.26, 0.062, 0.082, 0.068, 0.064, 0.048, 0.022, 0.014),
        (0.34, 0.030, 0.040, 0.032, 0.034, 0.024, 0.008, 0.004),
        (0.385, 0.012, 0.016, 0.012, 0.016, 0.010, 0.002, -0.001),
    ]
    b.add_loft([_hex_hull_ring(*st) for st in cowl_stations], MAT_TITANIUM)

    # 1c. Sculpted side cheek shoulder armor plates (Brushed Titanium, mirrored ±X)
    cheek_rings = [
        [(0.118, -0.024, -0.17), (0.146, -0.016, -0.17), (0.156, 0.020, -0.17),
         (0.138, 0.048, -0.17), (0.112, 0.040, -0.17), (0.110, -0.008, -0.17)],
        [(0.138, -0.032, -0.06), (0.174, -0.020, -0.06), (0.184, 0.026, -0.06),
         (0.158, 0.060, -0.06), (0.126, 0.050, -0.06), (0.126, -0.014, -0.06)],
        [(0.136, -0.032, 0.09), (0.172, -0.018, 0.09), (0.180, 0.024, 0.09),
         (0.154, 0.056, 0.09), (0.124, 0.046, 0.09), (0.124, -0.014, 0.09)],
        [(0.104, -0.022, 0.21), (0.132, -0.012, 0.21), (0.138, 0.016, 0.21),
         (0.118, 0.038, 0.21), (0.096, 0.030, 0.21), (0.096, -0.008, 0.21)],
    ]
    b.add_loft(cheek_rings, MAT_TITANIUM, mirror_x=True)

    # 1d. Anodized Cobalt Trim Spine & Chine Accent Rails (mirrored ±X)
    rail_rings = [
        [(0.068, 0.056, -0.24), (0.084, 0.062, -0.24), (0.088, 0.072, -0.24), (0.072, 0.074, -0.24)],
        [(0.104, 0.066, -0.10), (0.126, 0.074, -0.10), (0.130, 0.088, -0.10), (0.108, 0.092, -0.10)],
        [(0.110, 0.068, 0.06), (0.132, 0.076, 0.06), (0.136, 0.090, 0.06), (0.114, 0.094, 0.06)],
        [(0.084, 0.054, 0.20), (0.102, 0.060, 0.20), (0.106, 0.072, 0.20), (0.088, 0.074, 0.20)],
        [(0.040, 0.030, 0.31), (0.052, 0.034, 0.31), (0.054, 0.043, 0.31), (0.042, 0.044, 0.31)],
    ]
    b.add_loft(rail_rings, MAT_COBALT, mirror_x=True)

    # Forward prow cobalt V-crest nose trim
    b.add_beveled_box(0.044, 0.016, 0.095, 0.004, MAT_COBALT,
                      translate=(0.0, 0.042, 0.305), rot=(0.24, 0.0, 0.0))

    # =========================================================================
    # 2. DORSAL PLASMA REACTOR CORE & RECESSED COOLING LOUVER SPINE
    # =========================================================================
    # Outer machined gunmetal reactor collar (revolved closed ring, rotated +Y up)
    collar_profile = [
        (0.048, -0.010), (0.072, -0.010), (0.076, 0.000),
        (0.068, 0.016), (0.054, 0.018), (0.048, 0.010),
    ]
    b.add_revolve_annulus(collar_profile, 18, MAT_GUNMETAL,
                          translate=(0.0, 0.100, 0.035), rot=(-math.pi * 0.5, 0.0, 0.0))

    # Concentric anodized cobalt reactor bezel
    bezel_profile = [
        (0.039, 0.002), (0.051, 0.002), (0.053, 0.012),
        (0.047, 0.020), (0.041, 0.018), (0.038, 0.010),
    ]
    b.add_revolve_annulus(bezel_profile, 18, MAT_COBALT,
                          translate=(0.0, 0.101, 0.035), rot=(-math.pi * 0.5, 0.0, 0.0))

    # Emissive cyan optical/reactor core dome inside collar
    b.add_dome(0.041, 0.026, 16, 5, MAT_CYAN, back_flat_z=0.0,
               translate=(0.0, 0.102, 0.035), rot=(-math.pi * 0.5, 0.0, 0.0))

    # Recessed aft dorsal vent housing & cooling louvers (z = -0.07 to -0.25)
    b.add_beveled_box(0.092, 0.024, 0.185, 0.005, MAT_OBSIDIAN,
                      translate=(0.0, 0.090, -0.155), rot=(-0.10, 0.0, 0.0))
    # Twin side louver guard rails
    b.add_beveled_box(0.014, 0.022, 0.180, 0.003, MAT_GUNMETAL,
                      translate=(0.048, 0.098, -0.155), rot=(-0.10, 0.0, 0.0), mirror_x=True)
    # Recessed cyan thermal conduit strip glowing underneath louvers
    b.add_beveled_box(0.044, 0.009, 0.150, 0.002, MAT_CYAN,
                      translate=(0.0, 0.098, -0.155), rot=(-0.10, 0.0, 0.0))
    # 6 angled beveled cooling louver slats
    for idx in range(6):
        lz = -0.088 - idx * 0.0265
        ly = 0.107 - idx * 0.0028
        lw = 0.076 - idx * 0.0055
        b.add_beveled_box(lw, 0.008, 0.018, 0.002, MAT_GUNMETAL,
                          translate=(0.0, ly, lz), rot=(-0.42, 0.0, 0.0))

    # =========================================================================
    # 3. ARTICULATED FORWARD OPTICAL SENSOR TURRET & CHEEK LIDAR PODS
    # =========================================================================
    # Ventral turret mounting turret base + twin U-yoke gimbal arms
    b.add_beveled_box(0.118, 0.030, 0.110, 0.006, MAT_GUNMETAL,
                      translate=(0.0, -0.056, 0.220), rot=(0.10, 0.0, 0.0))
    b.add_beveled_box(0.018, 0.062, 0.058, 0.004, MAT_OBSIDIAN,
                      translate=(0.058, -0.080, 0.255), rot=(0.14, 0.0, 0.0), mirror_x=True)

    # Spherical-chamfered armored gimbal turret ball (revolved body)
    turret_profile = [
        (0.026, -0.058), (0.048, -0.046), (0.060, -0.024),
        (0.063, 0.002), (0.059, 0.026), (0.048, 0.046), (0.036, 0.054),
    ]
    b.add_revolve_body(turret_profile, 16, MAT_OBSIDIAN,
                       translate=(0.0, -0.082, 0.268), rot=(0.08, 0.0, 0.0))

    # Stepped machined gunmetal optical lens barrel shroud
    barrel_profile = [
        (0.032, -0.012), (0.048, -0.012), (0.050, 0.006),
        (0.045, 0.030), (0.041, 0.038), (0.033, 0.036), (0.031, 0.016),
    ]
    b.add_revolve_annulus(barrel_profile, 18, MAT_GUNMETAL,
                          translate=(0.0, -0.085, 0.312), rot=(0.08, 0.0, 0.0))

    # Anodized cobalt focus bezel ring around lens
    focus_ring = [
        (0.035, 0.022), (0.046, 0.022), (0.047, 0.031), (0.042, 0.038), (0.035, 0.035),
    ]
    b.add_revolve_annulus(focus_ring, 18, MAT_COBALT,
                          translate=(0.0, -0.085, 0.312), rot=(0.08, 0.0, 0.0))

    # Primary glowing cyan convex optical lens dome
    b.add_dome(0.035, 0.028, 16, 5, MAT_CYAN, back_flat_z=0.0,
               translate=(0.0, -0.087, 0.336), rot=(0.08, 0.0, 0.0))

    # Twin forward cheek LIDAR blisters with cyan optical tips (mirrored ±X)
    lidar_profile = [
        (0.010, -0.042), (0.022, -0.020), (0.024, 0.012), (0.020, 0.036), (0.014, 0.042),
    ]
    b.add_revolve_body(lidar_profile, 12, MAT_COBALT,
                       translate=(0.088, 0.006, 0.252), rot=(0.04, -0.14, 0.0), mirror_x=True)
    b.add_dome(0.014, 0.012, 10, 3, MAT_CYAN, back_flat_z=0.0,
               translate=(0.083, 0.004, 0.290), rot=(0.04, -0.14, 0.0), mirror_x=True)

    # =========================================================================
    # 4. TWIN ANGLED VECTORED TURBINE THRUSTER NACELLES (MIRRORED ±X)
    # =========================================================================
    nac_x, nac_y, nac_z = 0.242, 0.012, -0.045
    nac_rot = (0.03, 0.05, -0.08)  # subtle aggressive outward cant

    # 4a. Heavy cantilevered wing-root structural pylons joining fuselage to nacelles
    pylon_rings = [
        _airfoil_ring(0.118, 0.078, -0.145, 0.008, 0.046, camber=0.004),
        _airfoil_ring(0.168, 0.068, -0.142, 0.011, 0.040, camber=0.003),
        _airfoil_ring(0.215, 0.056, -0.136, 0.013, 0.034, camber=0.002),
    ]
    b.add_loft(pylon_rings, MAT_OBSIDIAN, mirror_x=True)
    # Structural reinforcement rib collars on pylons
    b.add_beveled_box(0.095, 0.046, 0.026, 0.005, MAT_GUNMETAL,
                      translate=(0.166, 0.011, 0.018), rot=(0.0, 0.0, 0.04), mirror_x=True)
    b.add_beveled_box(0.095, 0.042, 0.024, 0.005, MAT_GUNMETAL,
                      translate=(0.166, 0.011, -0.092), rot=(0.0, 0.0, 0.04), mirror_x=True)

    # 4b. Thick-walled annular turbine intake lip (Brushed Titanium)
    intake_profile = [
        (0.056, 0.062), (0.060, 0.112), (0.068, 0.132),
        (0.082, 0.132), (0.092, 0.112), (0.094, 0.064),
        (0.086, 0.058), (0.060, 0.058),
    ]
    b.add_revolve_annulus(intake_profile, 20, MAT_TITANIUM,
                          translate=(nac_x, nac_y, nac_z), rot=nac_rot, mirror_x=True)

    # 4c. Anodized Cobalt intake accent collar band
    cobalt_band = [
        (0.087, 0.028), (0.096, 0.032), (0.097, 0.066), (0.091, 0.070), (0.085, 0.064), (0.085, 0.032),
    ]
    b.add_revolve_annulus(cobalt_band, 20, MAT_COBALT,
                          translate=(nac_x, nac_y, nac_z), rot=nac_rot, mirror_x=True)

    # 4d. Matte Obsidian composite turbine mid-shroud barrel
    barrel_shroud = [
        (0.054, -0.105), (0.056, 0.060), (0.088, 0.060),
        (0.093, 0.028), (0.090, -0.052), (0.081, -0.108),
    ]
    b.add_revolve_annulus(barrel_shroud, 20, MAT_OBSIDIAN,
                          translate=(nac_x, nac_y, nac_z), rot=nac_rot, mirror_x=True)

    # 4e. Tapered Machined Gunmetal vectored exhaust nozzle
    nozzle_profile = [
        (0.046, -0.178), (0.055, -0.102), (0.082, -0.102),
        (0.074, -0.155), (0.060, -0.184), (0.050, -0.184),
    ]
    b.add_revolve_annulus(nozzle_profile, 18, MAT_GUNMETAL,
                          translate=(nac_x, nac_y, nac_z), rot=nac_rot, mirror_x=True)

    # 4f. Nacelle top aero-spine fairing (Brushed Titanium)
    b.add_beveled_box(0.034, 0.030, 0.195, 0.006, MAT_TITANIUM,
                      translate=(nac_x + 0.004, nac_y + 0.092, nac_z - 0.015),
                      rot=nac_rot, mirror_x=True)

    # 4g. Internal turbine center spinner cone & exhaust bullet (Brushed Titanium)
    spinner_profile = [
        (0.010, -0.168), (0.026, -0.115), (0.032, -0.030),
        (0.030, 0.055), (0.020, 0.095), (0.008, 0.118),
    ]
    b.add_revolve_body(spinner_profile, 14, MAT_TITANIUM,
                       translate=(nac_x, nac_y, nac_z), rot=nac_rot, mirror_x=True)

    # 4h. 8 twisted compressor fan blades per nacelle (16 total, Machined Gunmetal)
    for k in range(8):
        ang = (2.0 * math.pi * k) / 8.0
        # Build local blade radial along +X from hub r=0.022 to shroud inner r=0.058
        blade_rings = []
        for r, chord, thick, pitch in (
            (0.022, 0.022, 0.0055, 0.55),
            (0.042, 0.026, 0.0045, 0.44),
            (0.058, 0.022, 0.0036, 0.34),
        ):
            cp, sp = math.cos(pitch), math.sin(pitch)
            sec = [
                (r, -chord * 0.5 * cp - thick * 0.5 * sp, -chord * 0.5 * sp + thick * 0.5 * cp),
                (r, chord * 0.5 * cp - thick * 0.5 * sp, chord * 0.5 * sp + thick * 0.5 * cp),
                (r, chord * 0.5 * cp + thick * 0.5 * sp, chord * 0.5 * sp - thick * 0.5 * cp),
                (r, -chord * 0.5 * cp + thick * 0.5 * sp, -chord * 0.5 * sp - thick * 0.5 * cp),
            ]
            # Rotate blade around local Z by ang, shift to front fan plane z=+0.058
            rsec = [_rot_xyz((px, py, pz + 0.058), 0.0, 0.0, ang) for px, py, pz in sec]
            blade_rings.append(_xform(rsec, translate=(nac_x, nac_y, nac_z), rot=nac_rot))
        b.add_loft(blade_rings, MAT_GUNMETAL, mirror_x=True)

    # 4i. Glowing cyan plasma afterburner ring recessed inside exhaust throat
    ab_profile = [
        (0.032, -0.146), (0.047, -0.146), (0.049, -0.128), (0.035, -0.126),
    ]
    b.add_revolve_annulus(ab_profile, 16, MAT_CYAN,
                          translate=(nac_x, nac_y, nac_z), rot=nac_rot, mirror_x=True)

    # =========================================================================
    # 5. SWEPT COMPOSITE AERO-WINGS, WINGLETS & TWIN V-TAIL STABILIZERS
    # =========================================================================
    # 5a. Primary swept aero-wing loft (root seated cleanly inside outer nacelle wall x=0.312 -> tip x=0.498)
    wing_rings = [
        _airfoil_ring(0.305, 0.048, -0.165, 0.012, 0.036, camber=0.008, twist_rad=0.02),
        _airfoil_ring(0.375, 0.005, -0.188, 0.004, 0.028, camber=0.006, twist_rad=0.00),
        _airfoil_ring(0.445, -0.044, -0.215, -0.006, 0.020, camber=0.004, twist_rad=-0.02),
        _airfoil_ring(0.498, -0.088, -0.236, -0.014, 0.014, camber=0.002, twist_rad=-0.03),
    ]
    b.add_loft(wing_rings, MAT_TITANIUM, mirror_x=True)

    # 5b. Leading-edge anodized cobalt aero-strake along each wing
    le_rings = [
        _airfoil_ring(0.315, 0.056, 0.012, 0.012, 0.024, camber=0.004),
        _airfoil_ring(0.405, -0.008, -0.048, 0.000, 0.018, camber=0.003),
        _airfoil_ring(0.488, -0.076, -0.112, -0.012, 0.013, camber=0.002),
    ]
    b.add_loft(le_rings, MAT_COBALT, mirror_x=True)

    # 5c. Matte obsidian composite rear control flaps / aileron panels
    flap_rings = [
        _airfoil_ring(0.320, -0.132, -0.192, 0.008, 0.016, camber=0.002),
        _airfoil_ring(0.415, -0.168, -0.222, -0.004, 0.013, camber=0.001),
        _airfoil_ring(0.482, -0.196, -0.244, -0.013, 0.010, camber=0.001),
    ]
    b.add_loft(flap_rings, MAT_OBSIDIAN, mirror_x=True)

    # 5d. Under-wing machined gunmetal hardpoint sensor ribs (adds rich underside detail)
    b.add_beveled_box(0.016, 0.028, 0.130, 0.004, MAT_GUNMETAL,
                      translate=(0.382, -0.016, -0.095), rot=(0.04, 0.0, 0.0), mirror_x=True)
    b.add_beveled_box(0.012, 0.022, 0.095, 0.003, MAT_GUNMETAL,
                      translate=(0.442, -0.024, -0.135), rot=(0.04, 0.0, 0.0), mirror_x=True)

    # 5e. Swept upward-canted winglets + cyan navigation tip beacons
    def winglet_section(u):
        # u in [0, 1] along canted upward-outward winglet
        cx = 0.492 + u * 0.036
        cy = -0.016 + u * 0.112
        z_le = -0.088 - u * 0.082
        z_te = -0.236 - u * 0.024
        th = 0.014 - u * 0.006
        zc = (z_le + z_te) * 0.5
        ch = (z_le - z_te) * 0.5
        # 6-point chamfered blade cross-section in XZ plane
        return [
            (cx, cy, zc + ch),
            (cx + th * 0.55, cy, zc + ch * 0.45),
            (cx + th * 0.45, cy, zc - ch * 0.65),
            (cx, cy, zc - ch),
            (cx - th * 0.45, cy, zc - ch * 0.65),
            (cx - th * 0.55, cy, zc + ch * 0.45),
        ]

    b.add_loft([winglet_section(0.0), winglet_section(0.45), winglet_section(1.0)],
               MAT_OBSIDIAN, mirror_x=True)
    # Winglet cobalt trim accent fin
    b.add_beveled_box(0.010, 0.068, 0.028, 0.0025, MAT_COBALT,
                      translate=(0.511, 0.038, -0.132), rot=(-0.58, 0.0, -0.30), mirror_x=True)
    # Cyan wingtip navigation light emitter
    b.add_beveled_box(0.016, 0.014, 0.038, 0.003, MAT_CYAN,
                      translate=(0.500, -0.010, -0.112), rot=(0.0, -0.35, 0.0), mirror_x=True)

    # 5f. Twin canted rear V-tail stabilizers (Obsidian blade + Cobalt leading strake)
    def vtail_section(u):
        # u in [0, 1] rising from tail boom out & up at ~38 deg
        cx = 0.056 + u * 0.128
        cy = 0.042 + u * 0.150
        z_le = -0.195 - u * 0.122
        z_te = -0.330 - u * 0.088
        th = 0.016 - u * 0.007
        zc = (z_le + z_te) * 0.5
        ch = (z_le - z_te) * 0.5
        # Rotate thickness perpendicular to the canted fin normal
        nx, ny = -0.76, 0.65
        return [
            (cx, cy, zc + ch),
            (cx + nx * th * 0.55, cy + ny * th * 0.55, zc + ch * 0.42),
            (cx + nx * th * 0.45, cy + ny * th * 0.45, zc - ch * 0.65),
            (cx, cy, zc - ch),
            (cx - nx * th * 0.45, cy - ny * th * 0.45, zc - ch * 0.65),
            (cx - nx * th * 0.55, cy - ny * th * 0.55, zc + ch * 0.42),
        ]

    b.add_loft([vtail_section(0.0), vtail_section(0.5), vtail_section(1.0)],
               MAT_OBSIDIAN, mirror_x=True)
    # V-tail cobalt leading edge trim
    b.add_beveled_box(0.013, 0.145, 0.024, 0.003, MAT_COBALT,
                      translate=(0.122, 0.118, -0.255), rot=(-0.56, 0.0, -0.68), mirror_x=True)

    # 5g. Aft central tail stinger & ventral stabilizer keel
    stinger_profile = [
        (0.010, -0.075), (0.024, -0.032), (0.032, 0.028), (0.026, 0.068),
    ]
    b.add_revolve_body(stinger_profile, 14, MAT_GUNMETAL,
                       translate=(0.0, 0.016, -0.345), rot=(0.06, 0.0, 0.0))
    # Rear cyan telemetry beacon ring on tail stinger
    b.add_revolve_annulus(
        [(0.016, -0.056), (0.023, -0.056), (0.024, -0.044), (0.017, -0.044)],
        16, MAT_CYAN, translate=(0.0, 0.016, -0.345), rot=(0.06, 0.0, 0.0)
    )
    # Ventral aero-keel & landing skids (gives grounded stance on studio turntable!)
    b.add_beveled_box(0.022, 0.038, 0.210, 0.005, MAT_OBSIDIAN,
                      translate=(0.0, -0.076, -0.060), rot=(-0.05, 0.0, 0.0))
    # Twin sleek ventral landing skid rails + struts (mirrored ±X)
    b.add_beveled_box(0.018, 0.014, 0.260, 0.004, MAT_GUNMETAL,
                      translate=(0.105, -0.124, -0.035), rot=(0.0, 0.0, 0.0), mirror_x=True)
    # Front and rear angled skid struts bridging cleanly into chassis belly
    b.add_beveled_box(0.014, 0.066, 0.026, 0.003, MAT_GUNMETAL,
                      translate=(0.095, -0.092, 0.048), rot=(0.12, 0.0, -0.24), mirror_x=True)
    b.add_beveled_box(0.014, 0.068, 0.026, 0.003, MAT_GUNMETAL,
                      translate=(0.095, -0.090, -0.118), rot=(-0.14, 0.0, -0.24), mirror_x=True)

    # Center vertically around Y=0 and scale uniformly by `size`
    ys = [p[1] for p in b.points]
    zs = [p[2] for p in b.points]
    cy = (min(ys) + max(ys)) * 0.5
    cz = (min(zs) + max(zs)) * 0.5
    s = float(size)
    points = [(round(x * s, 6), round((y - cy) * s, 6), round((z - cz) * s, 6))
              for x, y, z in b.points]
    return points, b.faces, b.materials


def compute_split_normals(points, faces, crease_deg=42.0):
    """Compute crease-split smooth vertex normals for crisp hard-surface shading.

    Returns (out_positions, out_normals, out_indices) suitable for glTF/GLB export.
    """
    cos_thresh = math.cos(math.radians(crease_deg))
    # Face normals & per-vertex incident faces
    fnorms = []
    v_faces = [[] for _ in range(len(points))]
    for fi, (i, j, k) in enumerate(faces):
        a, b, c = points[i], points[j], points[k]
        nx, ny, nz = _cross(_sub(b, a), _sub(c, a))
        ln = math.hypot(nx, ny, nz) or 1.0
        fnorms.append((nx / ln, ny / ln, nz / ln))
        v_faces[i].append(fi)
        v_faces[j].append(fi)
        v_faces[k].append(fi)

    out_pos = []
    out_nrm = []
    out_idx = []
    # Cache per (orig_v, quantized_normal) to keep GLB compact while preserving sharp creases
    cache = {}
    for fi, (i, j, k) in enumerate(faces):
        fn = fnorms[fi]
        tri = []
        for vi in (i, j, k):
            sx = sy = sz = 0.0
            for ofi in v_faces[vi]:
                ofn = fnorms[ofi]
                if _dot(fn, ofn) >= cos_thresh:
                    sx += ofn[0]
                    sy += ofn[1]
                    sz += ofn[2]
            ln = math.hypot(sx, sy, sz) or 1.0
            n = (sx / ln, sy / ln, sz / ln)
            key = (vi, round(n[0], 3), round(n[1], 3), round(n[2], 3))
            idx = cache.get(key)
            if idx is None:
                idx = len(out_pos)
                cache[key] = idx
                out_pos.append(points[vi])
                out_nrm.append(n)
            tri.append(idx)
        out_idx.append(tuple(tri))
    return out_pos, out_nrm, out_idx
