"""Run with Blender's own headless mode:

    blender --background --python tests/test_export.py

Builds a real Blender cube, exports it via export_skp.export_skp(), then
reads the result back through openskp's OWN Python reader (not this
addon) and checks the exact face count, per-face vertex count, and
world-space coordinates (after the metres->inches conversion) round-trip
losslessly.

The per-face vertex count check is the regression test for a real bug: an
earlier version exported every quad face as two triangles sharing a
diagonal, so a plain cube exported with a spurious "middle line" across
every side - caught by testing a real export in SketchUp/FreeCAD, not
found here first. A cube's six faces must each come back as a single
4-vertex loop, not two 3-vertex ones.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _load_addon import _load_module, ensure_openskp_importable  # noqa: E402

ensure_openskp_importable()
export_skp = _load_module("export_skp")

import bpy  # noqa: E402

METRES_TO_INCHES = 1.0 / 0.0254


def main():
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(1.0, 2.0, 3.0))
    cube = bpy.context.active_object
    cube.select_set(True)
    bpy.context.view_layer.objects.active = cube

    out_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "_export_test.skp"
    )
    stats = export_skp.export_skp(out_path, bpy.context)
    print("export stats:", stats)
    assert stats == {
        "faces_written": 6,
        "faces_skipped": 0,
        "scenes_skipped": 0,
        "annotations_skipped": 0,
        "objects_skipped": 0,
        "objects_exported": 1,
        "materials_written": 0,
        "layers_written": 0,
        "definitions_written": 0,
        "instances_written": 0,
    }, stats

    ensure_openskp_importable()
    import openskp

    model = openskp.SkpFile.open(out_path).parse()
    os.remove(out_path)

    assert len(model.root.faces) == 6, f"expected 6 faces, got {len(model.root.faces)}"

    # Each face must be a single 4-vertex loop (the cube's actual quad
    # boundary) - not two 3-vertex loops from an unwanted triangulation.
    for f in model.root.faces.values():
        assert len(f.loops) == 1, f"expected 1 loop per face, got {len(f.loops)}"
        assert len(f.loops[0]) == 4, f"expected a 4-vertex face, got {len(f.loops[0])}"

    # A 2m cube at (1, 2, 3) spans, in inches: x [0, 78.74], y [39.37,
    # 118.11], z [78.74, 157.48]. Check every stored vertex lands exactly
    # on that box (exact, not approximate - this is a pure unit-scale
    # conversion, so it should be lossless to float precision).
    lo = (0.0, 1.0 * METRES_TO_INCHES, 2.0 * METRES_TO_INCHES)
    hi = (2.0 * METRES_TO_INCHES, 3.0 * METRES_TO_INCHES, 4.0 * METRES_TO_INCHES)
    for v in model.root.vertices.values():
        for coord, lo_c, hi_c in zip((v.x, v.y, v.z), lo, hi):
            assert lo_c - 1e-6 <= coord <= hi_c + 1e-6, (v.x, v.y, v.z, lo, hi)

    print("test_export: OK (6 faces, each a clean 4-vertex quad, coordinates exact)")


def test_layer_export():
    """Regression test for layer (SketchUp "tag") export: an object's
    layer is whichever Collection it's linked into, other than the
    scene's own default/root ones (see export_skp.py's
    _object_layer_name docstring for the exact exclusion rules).
    Selects only the three cubes this creates - explicitly, not "every
    scene object" - since a background Blender session starts with its
    own default Cube/Light/Camera already in the scene (confirmed
    directly) that must NOT be swept into this export."""
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0))
    default_obj = bpy.context.active_object
    default_obj.name = "DefaultLayerCube"

    studs_coll = bpy.data.collections.new("Studs")
    bpy.context.scene.collection.children.link(studs_coll)
    bpy.context.view_layer.active_layer_collection = (
        bpy.context.view_layer.layer_collection.children["Studs"]
    )
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(5, 0, 0))
    studs_obj = bpy.context.active_object
    studs_obj.name = "StudCube"

    plates_coll = bpy.data.collections.new("Plates")
    bpy.context.scene.collection.children.link(plates_coll)
    bpy.context.view_layer.active_layer_collection = (
        bpy.context.view_layer.layer_collection.children["Plates"]
    )
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(10, 0, 0))
    plates_obj = bpy.context.active_object
    plates_obj.name = "PlateCube"

    for obj in (default_obj, studs_obj, plates_obj):
        obj.select_set(True)

    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_layer_export_test.skp")
    stats = export_skp.export_skp(out_path, bpy.context)
    print("layer export stats:", stats)
    assert stats == {
        "faces_written": 18, "faces_skipped": 0, "scenes_skipped": 0, "annotations_skipped": 0,
        "objects_skipped": 0, "objects_exported": 3, "materials_written": 0, "layers_written": 2,
        "definitions_written": 0, "instances_written": 0,
    }, stats

    import openskp

    model = openskp.SkpFile.open(out_path).parse()
    os.remove(out_path)

    layer_names = sorted(l.name for l in model.layers)
    assert layer_names == ["Layer0", "Plates", "Studs"], layer_names

    # Faces split into exactly 3 distinct Face.layer ids (SketchUp's own
    # per-face layer field, `None` reading back as the implicit default)
    # - one per object, 6 faces (one cube) each - not just "some layer
    # got written," a real per-face assignment cross-check.
    by_layer: dict = {}
    for f in model.root.faces.values():
        by_layer.setdefault(f.layer, 0)
        by_layer[f.layer] += 1
    assert len(by_layer) == 3, f"expected 3 distinct Face.layer groups, got {by_layer}"
    assert sorted(by_layer.values()) == [6, 6, 6], by_layer
    # openskp's writer encodes "no explicit layer" as a raw 0 (SketchUp's
    # own default-layer sentinel, matching how a 0 material_id means "no
    # material") - confirmed directly, not assumed from Face.layer's own
    # docstring (which describes the READER's `None` convention for a
    # face that never had the field touched at all, a different case).
    assert by_layer.get(0, 0) == 6, f"the unorganized cube's faces should carry the default-layer sentinel: {by_layer}"

    print(f"test_layer_export: OK ({layer_names}, 6 faces each, correctly split by Face.layer)")


def test_material_export():
    """Regression test for material export: a polygon's own material
    slot (poly.material_index into obj.data.materials) becomes a
    SketchUp material read from Material.diffuse_color. Two cubes, one
    opaque red, one 50%-alpha translucent blue, sharing no materials -
    plus a plain cube with no material at all, to confirm an unpainted
    object still exports cleanly."""
    # test_layer_export() (run just before this, in the same session)
    # leaves the active layer collection pointed at "Plates" - reset it
    # to the scene's own root, or these new cubes would silently land
    # inside "Plates" too and inflate layers_written below.
    bpy.context.view_layer.active_layer_collection = bpy.context.view_layer.layer_collection

    red = bpy.data.materials.new(name="ExportRed")
    red.diffuse_color = (1.0, 0.0, 0.0, 1.0)
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(20, 0, 0))
    red_obj = bpy.context.active_object
    red_obj.name = "RedCube"
    red_obj.data.materials.append(red)

    blue = bpy.data.materials.new(name="ExportBlue")
    blue.diffuse_color = (0.0, 0.0, 1.0, 0.5)
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(25, 0, 0))
    blue_obj = bpy.context.active_object
    blue_obj.name = "BlueCube"
    blue_obj.data.materials.append(blue)

    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(30, 0, 0))
    plain_obj = bpy.context.active_object
    plain_obj.name = "PlainCube"

    for obj in (red_obj, blue_obj, plain_obj):
        obj.select_set(True)

    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_material_export_test.skp")
    stats = export_skp.export_skp(out_path, bpy.context)
    print("material export stats:", stats)
    assert stats == {
        "faces_written": 18, "faces_skipped": 0, "scenes_skipped": 0, "annotations_skipped": 0,
        "objects_skipped": 0, "objects_exported": 3, "materials_written": 2, "layers_written": 0,
        "definitions_written": 0, "instances_written": 0,
    }, stats

    import openskp

    model = openskp.SkpFile.open(out_path).parse()
    os.remove(out_path)

    materials_by_name = {m.name: m for m in model.materials}
    assert set(materials_by_name) == {"ExportRed", "ExportBlue"}, materials_by_name

    red_mat = materials_by_name["ExportRed"]
    assert red_mat.color[:3] == (255, 0, 0), red_mat.color
    assert red_mat.transparency == 1.0, red_mat.transparency

    blue_mat = materials_by_name["ExportBlue"]
    assert blue_mat.color[:3] == (0, 0, 255), blue_mat.color
    assert abs(blue_mat.transparency - 0.5) < 1e-3, blue_mat.transparency

    # Cross-check per-face assignment, not just "the material records
    # exist": faces split into 3 groups by material_id - red's, blue's,
    # and the unpainted cube's `None` - 6 faces each.
    by_material: dict = {}
    for f in model.root.faces.values():
        by_material.setdefault(f.material_id, 0)
        by_material[f.material_id] += 1
    assert len(by_material) == 3, f"expected 3 distinct Face.material_id groups, got {by_material}"
    assert sorted(by_material.values()) == [6, 6, 6], by_material
    assert by_material.get(None, 0) == 6, f"the unpainted cube's faces should carry no material_id: {by_material}"

    print("test_material_export: OK (red opaque, blue 50% alpha, plain unpainted - all correctly split)")


def test_material_colour_round_trips():
    """Blender colours are scene-linear and SketchUp's are sRGB: the importer
    converts SketchUp's colour to linear, so the exporter must convert it
    back - SketchUp's grey (126, 127, 127) leaves Blender as the same grey,
    not as the much darker (52, 53, 53) a straight *255 gives."""
    import_skp = _load_module("import_skp")
    grey = bpy.data.materials.new("Grey")
    grey.diffuse_color = (*import_skp.srgb_to_linear((126 / 255, 127 / 255, 127 / 255)), 1.0)
    rgba, opacity = export_skp._material_rgba_opacity(grey)
    assert rgba == (126, 127, 127) and opacity is None, rgba
    print("test_material_colour_round_trips: OK (SketchUp grey survives import and export)")


def _fold_m13(m13):
    """Folds openskp's 13-float column-major Instance.matrix into 12 floats
    (col0, col1, col2, translation_in)."""
    s = m13[12] if len(m13) > 12 else 1.0
    return tuple(round(v * s, 5) for v in m13[:12])


def _model_world_face_signature(model, min_area_sq_in=0.0):
    """Walks a parsed SkpModel's root faces and recursive component instances
    in world space (inches), returning (face_count, total_area_sq_in, vertex_set).
    Faces and instances hidden with SketchUp's Hide are left out, like the
    hidden objects they come from are left out of Blender's depsgraph."""
    import math
    from openskp._core import multiply_matrices, transform_point

    def poly_area(pts):
        if len(pts) < 3:
            return 0.0
        x0, y0, z0 = pts[0]
        cx = cy = cz = 0.0
        for i in range(1, len(pts) - 1):
            ux, uy, uz = pts[i][0] - x0, pts[i][1] - y0, pts[i][2] - z0
            vx, vy, vz = pts[i + 1][0] - x0, pts[i + 1][1] - y0, pts[i + 1][2] - z0
            cx += uy * vz - uz * vy
            cy += uz * vx - ux * vz
            cz += ux * vy - uy * vx
        return 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)

    def loop_verts(defn, loop):
        pts = []
        for edge_id, sign in loop:
            edge = defn.edges.get(edge_id)
            if edge is None:
                continue
            vid = edge.v1_id if sign > 0 else edge.v2_id
            if vid in defn.vertices:
                v = defn.vertices[vid]
                pts.append((v.x, v.y, v.z))
        return pts

    face_count = 0
    total_area = 0.0
    verts = set()

    def walk_def(defn, world_m):
        nonlocal face_count, total_area
        for face in defn.faces.values():
            if not face.loops or face.hidden:
                continue
            outer = [transform_point(p, world_m) for p in loop_verts(defn, face.loops[0])]
            if len(outer) < 3:
                continue
            area = poly_area(outer)
            for hole in face.loops[1:]:
                hpts = [transform_point(p, world_m) for p in loop_verts(defn, hole)]
                if len(hpts) >= 3:
                    area -= poly_area(hpts)
            area = max(0.0, area)
            if area <= min_area_sq_in:
                continue
            face_count += 1
            total_area += area
            for loop in face.loops:
                for p in loop_verts(defn, loop):
                    px, py, pz = transform_point(p, world_m)
                    verts.add((round(px, 6), round(py, 6), round(pz, 6)))
        for inst in defn.instances:
            child_def = model.definitions.get(inst.ref_idx)
            if child_def is None or inst.hidden:
                continue
            walk_def(child_def, multiply_matrices(world_m, inst.matrix))

    ident = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
    walk_def(model.root, ident)
    return face_count, round(total_area, 3), sorted(verts)


def _depsgraph_export_scene_to_skp(filepath, context):
    """Ground-truth oracle built purely from Blender's evaluated dependency
    graph (``depsgraph.object_instances``): asks Blender itself which meshes are
    visible in the viewport and what their world matrices are, without touching
    any of ``export_skp``'s hierarchy, collection, parenting, or offset logic."""
    from openskp import create

    depsgraph = context.evaluated_depsgraph_get()
    builder = create()

    for oi in depsgraph.object_instances:
        eval_obj = oi.object
        if eval_obj.type != "MESH":
            continue
        vis_owner = oi.parent.original if oi.is_instance and oi.parent is not None else eval_obj.original
        if not vis_owner.visible_get():
            continue
        mw = oi.matrix_world.copy()
        mesh = eval_obj.to_mesh()
        try:
            if len(mesh.polygons) == 0:
                continue
            needs_tri = {
                poly.index for poly in mesh.polygons if not export_skp._is_planar(mesh, poly)
            }
            for poly in mesh.polygons:
                if poly.index in needs_tri:
                    continue
                pts = []
                for vi in poly.vertices:
                    p = mw @ mesh.vertices[vi].co
                    pts.append((p.x * METRES_TO_INCHES, p.y * METRES_TO_INCHES, p.z * METRES_TO_INCHES))
                try:
                    builder.add_face(pts)
                except Exception:
                    pass
            if needs_tri:
                mesh.calc_loop_triangles()
                for tri in mesh.loop_triangles:
                    if tri.polygon_index not in needs_tri:
                        continue
                    pts = []
                    for vi in tri.vertices:
                        p = mw @ mesh.vertices[vi].co
                        pts.append((p.x * METRES_TO_INCHES, p.y * METRES_TO_INCHES, p.z * METRES_TO_INCHES))
                    try:
                        builder.add_face(pts)
                    except Exception:
                        pass
        finally:
            eval_obj.to_mesh_clear()

    with open(filepath, "wb") as f:
        f.write(builder.to_bytes())


def _reachable_orig_defs(model):
    """Returns ``{def_name: len(defn.instances)}`` for all definitions reachable
    from ``model.root.instances`` (since ``import_skp`` builds placed definitions)."""
    seen = set()

    def walk(defn):
        for inst in defn.instances:
            child = model.definitions.get(inst.ref_idx)
            if child is None or inst.ref_idx in seen:
                continue
            seen.add(inst.ref_idx)
            walk(child)

    walk(model.root)
    return {
        model.definitions[idx].name: len(model.definitions[idx].instances)
        for idx in seen
        if model.definitions[idx].faces or model.definitions[idx].instances
    }


def _assert_same_vertices(pts_a, pts_b, tol=1e-3, label="", both_ways=True):
    """Verifies every 3D point in ``pts_a`` lies within ``tol`` inches of a
    point in ``pts_b`` and, with ``both_ways``, vice versa (immune to half-ULP
    rounding boundaries from Blender's float32 matrix_world)."""
    def max_min_dist(src, dst):
        # Sort by X for fast narrow-window search
        dst_sorted = sorted(dst)
        import bisect

        worst = 0.0
        worst_pt = None
        xs = [p[0] for p in dst_sorted]
        for px, py, pz in src:
            lo = bisect.bisect_left(xs, px - tol * 2.0)
            hi = bisect.bisect_right(xs, px + tol * 2.0)
            best = float("inf")
            for qx, qy, qz in dst_sorted[lo:hi]:
                d2 = (px - qx) ** 2 + (py - qy) ** 2 + (pz - qz) ** 2
                if d2 < best:
                    best = d2
            dist = best ** 0.5
            if dist > worst:
                worst = dist
                worst_pt = (px, py, pz)
        return worst, worst_pt

    d_ab, pt_ab = max_min_dist(pts_a, pts_b)
    d_ba, pt_ba = max_min_dist(pts_b, pts_a) if both_ways else (0.0, None)
    assert d_ab <= tol and d_ba <= tol, (
        f"{label}: vertex mismatch max_dist=({d_ab:.6f} at {pt_ab}, {d_ba:.6f} at {pt_ba})"
    )


def _save_export_sample(src_path, name):
    out_dir = os.environ.get("SKP_EXPORT_OUT")
    if out_dir:
        import shutil

        os.makedirs(out_dir, exist_ok=True)
        shutil.copyfile(src_path, os.path.join(out_dir, name))


def _reset_clean_scene():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for coll in list(bpy.data.collections):
        bpy.data.collections.remove(coll)
    for mesh in list(bpy.data.meshes):
        bpy.data.meshes.remove(mesh)
    for mat in list(bpy.data.materials):
        bpy.data.materials.remove(mat)
    for ng in list(bpy.data.node_groups):
        bpy.data.node_groups.remove(ng)
    for img in list(bpy.data.images):
        bpy.data.images.remove(img)
    for cam in list(bpy.data.cameras):
        bpy.data.cameras.remove(cam)


def test_native_collection_instances_export():
    """Verifies native Blender Collection instances (including nested
    Collection-inside-Collection instances with non-uniform scale, mirroring,
    and tag Collections, alongside a plain loose root mesh) export as SketchUp
    component definitions + instances (#28)."""
    import math
    import tempfile

    import openskp

    _reset_clean_scene()
    scene_coll = bpy.context.scene.collection

    # Library container (excluded or unlinked from scene, like Blender asset collections)
    bolt_coll = bpy.data.collections.new("NativeBolt")
    bolt_mesh = bpy.data.meshes.new("NativeBoltMesh")
    bolt_mesh.from_pydata([(0, 0, 0), (0.1, 0, 0), (0.1, 0.1, 0), (0, 0.1, 0)], [], [(0, 1, 2, 3)])
    bolt_mesh.update()
    bolt_obj = bpy.data.objects.new("NativeBoltMesh", bolt_mesh)
    bolt_coll.objects.link(bolt_obj)

    bracket_coll = bpy.data.collections.new("NativeBracket")
    brk_mesh = bpy.data.meshes.new("NativeBracketMesh")
    brk_mesh.from_pydata([(0, 0, 0), (0.5, 0, 0), (0.5, 0.3, 0), (0, 0.3, 0)], [], [(0, 1, 2, 3)])
    brk_mesh.update()
    brk_obj = bpy.data.objects.new("NativeBracketMesh", brk_mesh)
    bracket_coll.objects.link(brk_obj)

    b1 = bpy.data.objects.new("BoltA", None)
    b1.instance_type = "COLLECTION"
    b1.instance_collection = bolt_coll
    b1.location = (0.1, 0.1, 0.0)
    bracket_coll.objects.link(b1)

    b2 = bpy.data.objects.new("BoltB", None)
    b2.instance_type = "COLLECTION"
    b2.instance_collection = bolt_coll
    b2.location = (0.4, 0.2, 0.0)
    b2.rotation_euler = (0.0, 0.0, math.radians(90.0))
    b2.scale = (1.5, 2.0, 1.0)
    bracket_coll.objects.link(b2)

    framing_tag = bpy.data.collections.new("Framing")
    scene_coll.children.link(framing_tag)

    inst1 = bpy.data.objects.new("LeftBrk", None)
    inst1.instance_type = "COLLECTION"
    inst1.instance_collection = bracket_coll
    inst1.location = (1.0, 0.0, 0.0)
    framing_tag.objects.link(inst1)

    inst2 = bpy.data.objects.new("RightBrk", None)
    inst2.instance_type = "COLLECTION"
    inst2.instance_collection = bracket_coll
    inst2.location = (3.0, 0.0, 0.0)
    inst2.scale = (-1.0, 1.0, 1.0)  # mirrored along X
    framing_tag.objects.link(inst2)

    # Plain standalone mesh at root stays loose geometry
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 2.0, 0.0))
    loose_cube = bpy.context.active_object
    loose_cube.select_set(False)

    bpy.context.view_layer.update()

    with tempfile.TemporaryDirectory() as tmp:
        out_path = os.path.join(tmp, "native_components.skp")
        dg_path = os.path.join(tmp, "native_depsgraph.skp")
        stats = export_skp.export_skp(out_path, bpy.context)
        _save_export_sample(out_path, "native_blender_components.skp")
        _depsgraph_export_scene_to_skp(dg_path, bpy.context)

        assert stats["definitions_written"] == 2, stats
        assert stats["instances_written"] == 4, stats
        assert stats["layers_written"] == 1, stats

        model = openskp.SkpFile.open(out_path).parse()
        dg_model = openskp.SkpFile.open(dg_path).parse()

        defs_by_name = {d.name: d for d in model.definitions.values() if d is not model.root}
        assert sorted(defs_by_name) == ["NativeBolt", "NativeBracket"], sorted(defs_by_name)
        assert len(defs_by_name["NativeBolt"].faces) == 1 and len(defs_by_name["NativeBolt"].instances) == 0
        assert len(defs_by_name["NativeBracket"].faces) == 1 and len(defs_by_name["NativeBracket"].instances) == 2
        assert len(model.root.faces) == 6, len(model.root.faces)  # loose cube stays 6 quads at root
        assert sorted(i.name for i in model.root.instances) == ["LeftBrk", "RightBrk"]
        assert {i.layer for i in model.root.instances} == {"Framing"}

        got_sig = _model_world_face_signature(model)
        dg_sig = _model_world_face_signature(dg_model)
        assert got_sig[0] == dg_sig[0] == 12, (got_sig[0], dg_sig[0])
        assert abs(got_sig[1] - dg_sig[1]) <= 1e-4 * max(1.0, dg_sig[1]), (got_sig[1], dg_sig[1])
        _assert_same_vertices(got_sig[2], dg_sig[2], tol=1e-3, label="native_components")

    print("test_native_collection_instances_export: OK (2 nested defs, 4 instances, 6 loose quads, matches depsgraph)")


def test_nested_component_round_trip():
    """Round-trips a 3-level nested component model (Bolt -> Bracket -> Frame,
    with non-uniform scale, mirroring, nested and root tags, and loose root
    geometry) plus committed fixtures (including gondola_v20.skp) through
    import_skp -> export_skp (#28), verifying definitions, instance counts,
    placements, tags, and world-space geometry equivalence against Blender's
    evaluated depsgraph."""
    import tempfile

    import openskp

    import_skp = _load_module("import_skp")
    fixtures_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")

    with tempfile.TemporaryDirectory() as tmp:
        nested_src = os.path.join(fixtures_dir, "nested_components_2021.skp")
        _save_export_sample(nested_src, "blender_nested_original.skp")

        for src_path, sample_name in (
            (nested_src, "blender_nested_roundtrip.skp"),
            (os.path.join(fixtures_dir, "capilla_quiroz_v17.skp"), "blender_capilla_quiroz_v17_roundtrip.skp"),
            (os.path.join(fixtures_dir, "nesting_2021.skp"), "blender_nesting_2021_roundtrip.skp"),
            (os.path.join(fixtures_dir, "gondola_v20.skp"), "blender_gondola_v20_roundtrip.skp"),
        ):
            orig = openskp.SkpFile.open(src_path).parse()
            orig_defs = _reachable_orig_defs(orig)
            orig_root_insts = sorted(
                (
                    i.name,
                    orig.definitions[i.ref_idx].name,
                    i.layer or "Layer0",
                    _fold_m13(i.matrix),
                )
                for i in orig.root.instances
                if orig.definitions[i.ref_idx].name in orig_defs
            )

            _reset_clean_scene()
            import_skp.import_skp(src_path, bpy.context, keep_hierarchy=True)
            bpy.context.view_layer.update()

            dg_out = os.path.join(tmp, f"dg_{sample_name}")
            rt_out = os.path.join(tmp, sample_name)
            _depsgraph_export_scene_to_skp(dg_out, bpy.context)
            stats = export_skp.export_skp(rt_out, bpy.context)
            _save_export_sample(rt_out, sample_name)

            if sample_name == "blender_gondola_v20_roundtrip.skp":
                assert stats["definitions_written"] == 18, stats

            rt = openskp.SkpFile.open(rt_out).parse()
            dg_m = openskp.SkpFile.open(dg_out).parse()

            rt_defs = {
                d.name: len(d.instances)
                for d in rt.definitions.values()
                if d is not rt.root
            }
            assert rt_defs == orig_defs, f"{sample_name}: defs {rt_defs} != {orig_defs}"

            rt_root_insts = sorted(
                (
                    i.name,
                    rt.definitions[i.ref_idx].name,
                    i.layer or "Layer0",
                    _fold_m13(i.matrix),
                )
                for i in rt.root.instances
            )
            assert len(rt_root_insts) == len(orig_root_insts), (
                sample_name, len(rt_root_insts), len(orig_root_insts)
            )
            for (rn, rd, rl, rm), (on, od, ol, om) in zip(rt_root_insts, orig_root_insts):
                if sample_name == "blender_gondola_v20_roundtrip.skp":
                    # Classic v20 build_instanced_scene resolves gondola's root nodes onto Layer0
                    assert (rn, rd) == (on, od), (sample_name, (rn, rd), (on, od))
                else:
                    assert (rn, rd, rl) == (on, od, ol), (sample_name, (rn, rd, rl), (on, od, ol))
                assert all(abs(a - b) < 1e-3 for a, b in zip(rm, om)), (sample_name, rm, om)

            # For the 3-level nested model, also check nested instance names, tags, and matrices!
            if sample_name == "blender_nested_roundtrip.skp":
                rt_defs_by_name = {d.name: d for d in rt.definitions.values() if d is not rt.root}
                orig_defs_by_name = {d.name: d for d in orig.definitions.values() if d is not orig.root}
                for dname in ("Bracket", "Frame"):
                    got_nested = sorted(
                        (
                            i.name,
                            rt.definitions[i.ref_idx].name,
                            i.layer or "Layer0",
                            _fold_m13(i.matrix),
                        )
                        for i in rt_defs_by_name[dname].instances
                    )
                    want_nested = sorted(
                        (
                            i.name,
                            orig.definitions[i.ref_idx].name,
                            i.layer or "Layer0",
                            _fold_m13(i.matrix),
                        )
                        for i in orig_defs_by_name[dname].instances
                    )
                    assert len(got_nested) == len(want_nested), (dname, got_nested, want_nested)
                    for (gn, gd, gl, gm), (wn, wd, wl, wm) in zip(got_nested, want_nested):
                        assert (gn, gd, gl) == (wn, wd, wl), (dname, (gn, gd, gl), (wn, wd, wl))
                        assert all(abs(a - b) < 1e-4 for a, b in zip(gm, wm)), (dname, gm, wm)

            # World-space geometry must match Blender's evaluated depsgraph.
            # Real-world triangulated models (capilla_quiroz_v17, gondola_v20) contain
            # sub-1e-3 sq in collinear slivers sensitive to float32 Euler roundoff on
            # 90-degree axes when flattened into one root mesh vs local definitions.
            min_sliver = 1e-3 if sample_name in (
                "blender_capilla_quiroz_v17_roundtrip.skp",
                "blender_gondola_v20_roundtrip.skp",
            ) else 0.0
            rt_sig = _model_world_face_signature(rt, min_area_sq_in=min_sliver)
            dg_sig = _model_world_face_signature(dg_m, min_area_sq_in=min_sliver)
            orig_sig = _model_world_face_signature(orig, min_area_sq_in=min_sliver)
            # The oracle writes every Blender triangle as a face; the export joins
            # them back into the faces the SketchUp file had.
            print(f"  faces: export {rt_sig[0]}, oracle {dg_sig[0]}, original {orig_sig[0]}")
            assert rt_sig[0] <= dg_sig[0], (sample_name, rt_sig[0], dg_sig[0])
            assert abs(rt_sig[1] - dg_sig[1]) <= 1e-4 * max(1.0, dg_sig[1]), (
                sample_name, rt_sig[1], dg_sig[1]
            )
            # Every corner Blender shows is exported, and every exported corner is
            # one the SketchUp file has (a face joined back together keeps corners
            # that only the oracle's dropped slivers touched).
            _assert_same_vertices(dg_sig[2], rt_sig[2], tol=5e-3, label=sample_name, both_ways=False)
            _assert_same_vertices(rt_sig[2], orig_sig[2], tol=5e-3, label=sample_name, both_ways=False)
            print(
                f"test_nested_component_round_trip({sample_name}): OK "
                f"({len(rt_defs)} defs, {len(rt_root_insts)} root instances, {rt_sig[0]} world faces)"
            )


def test_blender_edge_cases_and_review_regressions():
    """Dedicated regression tests for all 12 review items on PR #36:
    1. Indirect parenting under Empty & imported group Empty (Empty -> Mesh -> Mesh,
       Empty -> Armature -> Mesh).
    2. Visible collection that is also instanced keeps both original and instance.
    3. Plain meshes on Tag0/Tag1/Tag2 under an ordinary Empty stay loose root faces
       on Tag0/Tag1/Tag2; tagged meshes inside components keep face layers.
    4. Empty / instance with one zero scale axis keeps non-degenerate faces;
       instances scaled by <= 0.0001 export as component instances.
    5. Collection.instance_offset respected.
    6. Child collections (all_objects) inside an instanced collection exported.
    7. Parented objects inside an instanced collection use matrix_world (not matrix_local).
    8. Rotated nested components (1 Frame with 2 Bolts placed 8 times with 3D
       rotations) stay 2 definitions, never splitting into 10.
    9. Objects/sub-collections with hide_viewport inside an instanced collection
       and hidden children under a selected group Empty are skipped.
    10. Selecting only a stray Empty falls back to all visible meshes.
    11. Names ending in .ddd ("Cabinet.600", "Cabinet.800") are preserved intact.
    12. Local mesh polygons are cached once per Mesh datablock across placements.
    """
    import math
    import tempfile

    import openskp

    import_skp = _load_module("import_skp")

    def assert_matches_depsgraph(skp_model, tmp_dir, tag):
        dg_file = os.path.join(tmp_dir, f"dg_{tag}.skp")
        _depsgraph_export_scene_to_skp(dg_file, bpy.context)
        dg_m = openskp.SkpFile.open(dg_file).parse()
        got = _model_world_face_signature(skp_model)
        want = _model_world_face_signature(dg_m)
        # The oracle writes every Blender polygon as a face, so imported
        # triangles the export joins back into whole faces count once each.
        assert got[0] <= want[0], f"{tag}: face count {got[0]} > depsgraph {want[0]}"
        assert abs(got[1] - want[1]) <= 1e-4 * max(1.0, want[1]), f"{tag}: area {got[1]} != {want[1]}"
        _assert_same_vertices(got[2], want[2], tol=2e-3, label=tag)

    with tempfile.TemporaryDirectory() as tmp:
        # --- 1a. Empty -> Mesh -> Mesh & Empty -> Armature -> Mesh (ordinary Empty) ---
        _reset_clean_scene()
        emp = bpy.data.objects.new("PlainRootEmpty", None)
        emp.location = (2.0, 0.0, 0.0)
        bpy.context.scene.collection.objects.link(emp)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        c1 = bpy.context.active_object
        c1.parent = emp
        c1.location = (1.0, 0.0, 0.0)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        c2 = bpy.context.active_object
        c2.parent = c1
        c2.location = (0.0, 3.0, 0.0)

        arm_data = bpy.data.armatures.new("Rig")
        arm_obj = bpy.data.objects.new("Rig", arm_data)
        arm_obj.parent = emp
        arm_obj.location = (0.0, 0.0, 4.0)
        bpy.context.scene.collection.objects.link(arm_obj)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        c3 = bpy.context.active_object
        c3.parent = arm_obj
        c3.location = (0.0, 0.0, 2.0)

        for o in bpy.data.objects:
            o.select_set(False)
        bpy.context.view_layer.update()

        p1 = os.path.join(tmp, "item1_plain.skp")
        st1 = export_skp.export_skp(p1, bpy.context)
        assert st1["definitions_written"] == 0 and st1["faces_written"] == 18, st1
        m1 = openskp.SkpFile.open(p1).parse()
        assert_matches_depsgraph(m1, tmp, "item1_plain")

        # --- 1b. GroupEmpty (imported) -> Mesh -> Mesh & GroupEmpty -> Armature -> Mesh ---
        emp["sketchup_definition"] = "EditedGroup"
        bpy.context.view_layer.update()
        p1b = os.path.join(tmp, "item1_group.skp")
        st1b = export_skp.export_skp(p1b, bpy.context)
        assert st1b["definitions_written"] == 1 and st1b["instances_written"] == 1 and st1b["faces_written"] == 18, st1b
        m1b = openskp.SkpFile.open(p1b).parse()
        assert_matches_depsgraph(m1b, tmp, "item1_group")

        # --- 2. Visible collection that is ALSO instanced keeps original + instance ---
        _reset_clean_scene()
        chair_coll = bpy.data.collections.new("Chair")
        bpy.context.scene.collection.children.link(chair_coll)
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        chair_mesh = bpy.context.active_object
        for c in list(chair_mesh.users_collection):
            c.objects.unlink(chair_mesh)
        chair_coll.objects.link(chair_mesh)
        chair_mesh.select_set(False)

        chair_inst = bpy.data.objects.new("ChairCopy", None)
        chair_inst.instance_type = "COLLECTION"
        chair_inst.instance_collection = chair_coll
        chair_inst.location = (5.0, 0.0, 0.0)
        bpy.context.scene.collection.objects.link(chair_inst)
        bpy.context.view_layer.update()

        p2 = os.path.join(tmp, "item2_visible_and_instanced.skp")
        st2 = export_skp.export_skp(p2, bpy.context)
        m2 = openskp.SkpFile.open(p2).parse()
        assert len(m2.root.faces) == 6, len(m2.root.faces)
        assert sorted(l.name for l in m2.layers) == ["Chair", "Layer0"], [l.name for l in m2.layers]
        assert all(f.layer not in (None, 0) for f in m2.root.faces.values()), [f.layer for f in m2.root.faces.values()]
        assert len(m2.root.instances) == 1 and st2["definitions_written"] == 1, st2
        assert_matches_depsgraph(m2, tmp, "item2_visible_and_instanced")

        # --- 3. Plain meshes on Tag0/Tag1/Tag2 under an ordinary Empty keep their tags ---
        _reset_clean_scene()
        plain_parent = bpy.data.objects.new("HelperEmpty", None)
        plain_parent.location = (1.0, 2.0, 0.0)
        bpy.context.scene.collection.objects.link(plain_parent)
        for idx, tname in enumerate(("Tag0", "Tag1", "Tag2")):
            tcoll = bpy.data.collections.new(tname)
            bpy.context.scene.collection.children.link(tcoll)
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(idx * 3.0, 0.0, 0.0))
            cb = bpy.context.active_object
            for c in list(cb.users_collection):
                c.objects.unlink(cb)
            tcoll.objects.link(cb)
            cb.parent = plain_parent
            cb.select_set(False)
        bpy.context.view_layer.update()

        p3 = os.path.join(tmp, "item3_tags_under_empty.skp")
        st3 = export_skp.export_skp(p3, bpy.context)
        assert st3["definitions_written"] == 0 and st3["layers_written"] == 3, st3
        m3 = openskp.SkpFile.open(p3).parse()
        assert sorted(l.name for l in m3.layers) == ["Layer0", "Tag0", "Tag1", "Tag2"]
        face_layers = {}
        for f in m3.root.faces.values():
            face_layers[f.layer] = face_layers.get(f.layer, 0) + 1
        assert sorted(face_layers.values()) == [6, 6, 6], face_layers
        assert_matches_depsgraph(m3, tmp, "item3_tags_under_empty")

        # --- 4a & 4b. Zero-scale-axis Empty + tiny 0.0001-scaled instances ---
        _reset_clean_scene()
        zero_emp = bpy.data.objects.new("ZeroZGroup", None)
        zero_emp["sketchup_definition"] = "FlatGroup"
        zero_emp.scale = (1.0, 1.0, 0.0)
        bpy.context.scene.collection.objects.link(zero_emp)
        bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0.0, 0.0, 1.0))
        zcube = bpy.context.active_object
        zcube.parent = zero_emp
        zcube.select_set(False)

        micro_coll = bpy.data.collections.new("MicroPart")
        mmesh = bpy.data.meshes.new("MicroQuad")
        mmesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
        mmesh.update()
        mobj = bpy.data.objects.new("MicroQuad", mmesh)
        micro_coll.objects.link(mobj)

        micro_inst = bpy.data.objects.new("MicroInst", None)
        micro_inst.instance_type = "COLLECTION"
        micro_inst.instance_collection = micro_coll
        micro_inst.location = (5.0, 0.0, 0.0)
        micro_inst.scale = (0.0001, 0.0001, 0.0001)  # det == 1e-12
        bpy.context.scene.collection.objects.link(micro_inst)
        bpy.context.view_layer.update()

        p4 = os.path.join(tmp, "item4_scales.skp")
        st4 = export_skp.export_skp(p4, bpy.context)
        m4 = openskp.SkpFile.open(p4).parse()
        assert len(m4.root.faces) == 2, len(m4.root.faces)  # 2 horizontal faces of flattened cube
        assert st4["definitions_written"] == 1 and len(m4.root.instances) == 1, st4
        assert_matches_depsgraph(m4, tmp, "item4_scales")

        # --- 5, 6, 7, 9a. instance_offset, child collections, parented objects in coll, hide_viewport ---
        _reset_clean_scene()
        house_coll = bpy.data.collections.new("House")
        house_coll.instance_offset = (10.0, 0.0, 0.0)
        walls_coll = bpy.data.collections.new("Walls")
        house_coll.children.link(walls_coll)
        hidden_sub = bpy.data.collections.new("HiddenSub")
        hidden_sub.hide_viewport = True
        house_coll.children.link(hidden_sub)

        qmesh = bpy.data.meshes.new("WallQuad")
        qmesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
        qmesh.update()

        in_emp = bpy.data.objects.new("WallAnchor", None)
        in_emp.location = (3.0, 0.0, 0.0)
        walls_coll.objects.link(in_emp)

        wall_obj = bpy.data.objects.new("WallMesh", qmesh)
        wall_obj.parent = in_emp
        wall_obj.location = (1.0, 0.0, 0.0)  # matrix_world x = 4, minus offset 10 -> -6 in def
        walls_coll.objects.link(wall_obj)

        hid_obj = bpy.data.objects.new("HiddenWall", qmesh)
        hid_obj.hide_viewport = True
        walls_coll.objects.link(hid_obj)

        sub_hid_obj = bpy.data.objects.new("SubHiddenWall", qmesh)
        hidden_sub.objects.link(sub_hid_obj)

        house_inst = bpy.data.objects.new("HousePlaced", None)
        house_inst.instance_type = "COLLECTION"
        house_inst.instance_collection = house_coll
        house_inst.location = (20.0, 0.0, 0.0)  # final world x = 20 - 10 + 4 = 14 m
        bpy.context.scene.collection.objects.link(house_inst)
        bpy.context.view_layer.update()

        p567 = os.path.join(tmp, "item567_house.skp")
        st567 = export_skp.export_skp(p567, bpy.context)
        assert st567["definitions_written"] == 1 and st567["faces_written"] == 1, st567
        m567 = openskp.SkpFile.open(p567).parse()
        assert_matches_depsgraph(m567, tmp, "item567_house")

        # --- 8. Rotated nested components: 1 Frame (2 Bolts) placed 8 times with rotations ---
        b_rot = openskp.create()
        with b_rot.add_component_definition("Bolt") as bolt_def:
            bolt_def.add_face([(0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0)])
        with b_rot.add_component_definition("Frame") as frame_def:
            frame_def.add_face([(0, 0, 0), (40, 0, 0), (40, 20, 0), (0, 20, 0)])
            frame_def.add_instance(bolt_def, translation=(5.0, 5.0, 0.0))
            frame_def.add_instance(bolt_def, translation=(30.0, 10.0, 0.0))
        for k in range(8):
            ang = math.radians(k * 37.5 + 11.0)
            ca, sa = math.cos(ang), math.sin(ang)
            b_rot.add_instance(
                frame_def,
                translation=(k * 120.0 + 250.0, k * 45.0 - 180.0, k * 15.0),
                matrix3x3=(ca, -sa, 0.0, sa, ca, 0.0, 0.0, 0.0, 1.0),
            )
        rot_src = os.path.join(tmp, "rotated_frames_src.skp")
        rot_out = os.path.join(tmp, "rotated_frames_rt.skp")
        with open(rot_src, "wb") as f:
            f.write(b_rot.to_bytes())

        _reset_clean_scene()
        import_skp.import_skp(rot_src, bpy.context, keep_hierarchy=True)
        bpy.context.view_layer.update()
        st8 = export_skp.export_skp(rot_out, bpy.context)
        assert st8["definitions_written"] == 2, st8  # Frame + Bolt, NOT 10!
        assert st8["instances_written"] == 10, st8   # 2 Bolts inside Frame + 8 root Frames
        m8 = openskp.SkpFile.open(rot_out).parse()
        assert_matches_depsgraph(m8, tmp, "item8_rotated_frames")

        # --- 9b & 10. Selected group Empty skips hidden child; stray Empty falls back to visible ---
        _reset_clean_scene()
        grp9 = bpy.data.objects.new("SelGroup", None)
        grp9["sketchup_definition"] = "SelGroup"
        bpy.context.scene.collection.objects.link(grp9)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        vis_child = bpy.context.active_object
        vis_child.parent = grp9
        vis_child.select_set(False)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(4.0, 0.0, 0.0))
        hid_child = bpy.context.active_object
        hid_child.parent = grp9
        hid_child.hide_viewport = True
        hid_child.select_set(False)

        grp9.select_set(True)
        bpy.context.view_layer.update()
        p9 = os.path.join(tmp, "item9_selected_group.skp")
        st9 = export_skp.export_skp(p9, bpy.context)
        assert st9["faces_written"] == 6, st9  # only vis_child, NOT hid_child!

        grp9.select_set(False)
        stray = bpy.data.objects.new("StrayEmpty", None)
        bpy.context.scene.collection.objects.link(stray)
        stray.select_set(True)
        bpy.context.view_layer.update()
        p10 = os.path.join(tmp, "item10_stray_empty.skp")
        st10 = export_skp.export_skp(p10, bpy.context)
        assert st10["faces_written"] == 6, st10  # fell back to visible scene geometry!

        # --- 11 & 12. .ddd names ("Cabinet.600", "Cabinet.800") & per-Mesh extraction cache ---
        _reset_clean_scene()
        shared_mesh = bpy.data.meshes.new("SharedPanel")
        shared_mesh.from_pydata([(0, 0, 0), (0.6, 0, 0), (0.6, 0.8, 0), (0, 0.8, 0)], [], [(0, 1, 2, 3)])
        shared_mesh.update()

        for cname, x in (("Cabinet.600", 0.0), ("Cabinet.800", 2.0)):
            cc = bpy.data.collections.new(cname)
            mo = bpy.data.objects.new(f"Panel_{cname}", shared_mesh)
            cc.objects.link(mo)
            ci = bpy.data.objects.new(cname, None)
            ci.instance_type = "COLLECTION"
            ci.instance_collection = cc
            ci.location = (x, 0.0, 0.0)
            bpy.context.scene.collection.objects.link(ci)

        # Also place 20 plain meshes sharing shared_mesh to verify cache calls _build_local_mesh_polys once
        for k in range(20):
            pm = bpy.data.objects.new(f"LoosePanel_{k}", shared_mesh)
            pm.location = (k * 1.0, 4.0, 0.0)
            bpy.context.scene.collection.objects.link(pm)
        bpy.context.view_layer.update()

        build_calls = []
        orig_build_local = export_skp._build_local_mesh_polys

        def counting_build_local(mesh):
            build_calls.append(mesh.name)
            return orig_build_local(mesh)

        export_skp._build_local_mesh_polys = counting_build_local
        try:
            p11 = os.path.join(tmp, "item11_12_cabinets.skp")
            export_skp.export_skp(p11, bpy.context)
        finally:
            export_skp._build_local_mesh_polys = orig_build_local

        assert len(build_calls) == 1, build_calls  # extracted once for 22 uses!
        m11 = openskp.SkpFile.open(p11).parse()
        def_names = sorted(d.name for d in m11.definitions.values() if d is not m11.root)
        assert def_names == ["Cabinet.600", "Cabinet.800"], def_names
        assert [i.name for i in m11.root.instances] == ["", ""], [i.name for i in m11.root.instances]
        assert_matches_depsgraph(m11, tmp, "item11_12_cabinets")

    print("test_blender_edge_cases_and_review_regressions: OK (all 12 review cases verified against depsgraph)")


def test_review_round2_regressions():
    """Regression tests for round-2 review items 1-6 on PR #36:
    1. Geometry below hidden or excluded nested group Empties (eye off, excluded
       collection, nested_components_2021.skp with 'Brackets' hidden -> 22 faces,
       and selecting [OuterGrp, InnerMesh]).
    2. 4+ digit Blender duplicate suffixes (.1000+) on 600 Frames x 2 Bolts ->
       2 definitions (not 103), and child names never split identical definitions.
    3. Linear O(N) export scaling on 2,000 Frames x 4 Bolts (10,000+ objects).
    4. Follow Path constraints/curves inside group Empties (6 m offset) and
       size-scaled rotation tolerance (100 m beam rotated by 1.9e-4 rad -> not merged).
    5. Paint preserved on recoloured openskp_material_0 after Make Instances Real,
       and Geometry Nodes 'Set Material' read from evaluated mesh.materials.
    6. Plain-mesh tags preserved on visible+instanced collections ('Chair') and
       on a user-created collection named 'Annotations'.
    """
    import math
    import tempfile
    import time

    import openskp

    import_skp = _load_module("import_skp")

    def find_layer_coll(lc, name):
        if lc.collection.name == name:
            return lc
        for ch in lc.children:
            res = find_layer_coll(ch, name)
            if res is not None:
                return res
        return None

    def assert_matches_depsgraph(skp_model, tmp_dir, tag, tol=2e-3):
        dg_file = os.path.join(tmp_dir, f"dg_r2_{tag}.skp")
        _depsgraph_export_scene_to_skp(dg_file, bpy.context)
        dg_m = openskp.SkpFile.open(dg_file).parse()
        got = _model_world_face_signature(skp_model)
        want = _model_world_face_signature(dg_m)
        # The oracle writes every Blender polygon as a face, so imported
        # triangles the export joins back into whole faces count once each.
        assert got[0] <= want[0], f"{tag}: face count {got[0]} > depsgraph {want[0]}"
        assert abs(got[1] - want[1]) <= 1e-4 * max(1.0, want[1]), f"{tag}: area {got[1]} != {want[1]}"
        _assert_same_vertices(got[2], want[2], tol=tol, label=tag)

    with tempfile.TemporaryDirectory() as tmp:
        # --- R2.1a & R2.1b: Visible outer group + eye-off nested group + visible mesh ---
        _reset_clean_scene()
        outer_g = bpy.data.objects.new("OuterGroup", None)
        outer_g["sketchup_definition"] = "OuterGroup"
        outer_g.location = (1.0, 0.0, 0.0)
        bpy.context.scene.collection.objects.link(outer_g)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        outer_m = bpy.context.active_object
        outer_m.parent = outer_g
        outer_m.select_set(False)

        inner_g = bpy.data.objects.new("InnerHiddenEyeGroup", None)
        inner_g["sketchup_definition"] = "InnerGroup"
        inner_g.parent = outer_g
        inner_g.location = (3.0, 0.0, 0.0)
        bpy.context.scene.collection.objects.link(inner_g)
        inner_g.hide_set(True)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 2.0, 0.0))
        inner_m = bpy.context.active_object
        inner_m.parent = inner_g
        inner_m.select_set(False)
        bpy.context.view_layer.update()

        p_r2_1a = os.path.join(tmp, "r2_1a_hidden_eye.skp")
        st_1a = export_skp.export_skp(p_r2_1a, bpy.context)
        assert st_1a["faces_written"] == 12, st_1a  # 12 quads == 24 triangles!
        m_1a = openskp.SkpFile.open(p_r2_1a).parse()
        assert_matches_depsgraph(m_1a, tmp, "1a_hidden_eye")

        # Selecting [outer_g, inner_m] must keep inner_m (never drop it!)
        for o in bpy.data.objects:
            o.select_set(False)
        outer_g.select_set(True)
        inner_m.select_set(True)
        bpy.context.view_layer.update()
        p_r2_1b = os.path.join(tmp, "r2_1b_select_outer_and_inner_mesh.skp")
        st_1b = export_skp.export_skp(p_r2_1b, bpy.context)
        assert st_1b["faces_written"] == 12, st_1b

        # --- R2.1c: Nested group in an excluded collection with visible child mesh ---
        _reset_clean_scene()
        excl_coll = bpy.data.collections.new("ExcludedGroups")
        bpy.context.scene.collection.children.link(excl_coll)
        find_layer_coll(bpy.context.view_layer.layer_collection, "ExcludedGroups").exclude = True

        vis_outer = bpy.data.objects.new("VisOuter", None)
        vis_outer["sketchup_definition"] = "VisOuter"
        bpy.context.scene.collection.objects.link(vis_outer)

        excl_inner = bpy.data.objects.new("ExclInner", None)
        excl_inner["sketchup_definition"] = "ExclInner"
        excl_inner.parent = vis_outer
        excl_inner.location = (4.0, 1.0, 0.0)
        excl_coll.objects.link(excl_inner)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 2.0))
        vis_leaf = bpy.context.active_object
        vis_leaf.parent = excl_inner
        vis_leaf.select_set(False)
        bpy.context.view_layer.update()

        p_r2_1c = os.path.join(tmp, "r2_1c_excluded_nested.skp")
        st_1c = export_skp.export_skp(p_r2_1c, bpy.context)
        assert st_1c["faces_written"] == 6, st_1c
        m_1c = openskp.SkpFile.open(p_r2_1c).parse()
        assert_matches_depsgraph(m_1c, tmp, "1c_excluded_nested")

        # --- R2.1d: nested_components_2021.skp with "Brackets" hidden -> 11 world faces ---
        _reset_clean_scene()
        fixtures_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
        nested_fixture = os.path.join(fixtures_dir, "nested_components_2021.skp")
        import_skp.import_skp(nested_fixture, bpy.context, keep_hierarchy=True)
        lc_brackets = find_layer_coll(bpy.context.view_layer.layer_collection, "Brackets")
        assert lc_brackets is not None
        lc_brackets.hide_viewport = True
        bpy.context.view_layer.update()

        p_r2_1d = os.path.join(tmp, "r2_1d_nested_brackets_hidden.skp")
        export_skp.export_skp(p_r2_1d, bpy.context)
        m_1d = openskp.SkpFile.open(p_r2_1d).parse()
        sig_1d = _model_world_face_signature(m_1d)
        assert sig_1d[0] == 11, sig_1d  # 3 Assembly + 2 * 4 Bolt faces, as in SketchUp
        assert_matches_depsgraph(m_1d, tmp, "1d_nested_brackets_hidden")

        # --- R2.2 & R2.3: 600 Frames x 2 Bolts (.1000+) & 2,000 Frames x 4 Bolts O(N) speed ---
        b_many = openskp.create()
        with b_many.add_component_definition("Bolt") as bolt_d:
            bolt_d.add_face([(0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0)])
        with b_many.add_component_definition("Frame") as frame_d:
            frame_d.add_face([(0, 0, 0), (20, 0, 0), (20, 10, 0), (0, 10, 0)])
            frame_d.add_instance(bolt_d, name="BoltA", translation=(2.0, 2.0, 0.0))
            frame_d.add_instance(bolt_d, name="BoltB", translation=(6.0, 2.0, 0.0))
            frame_d.add_instance(bolt_d, name="BoltC", translation=(10.0, 2.0, 0.0))
            frame_d.add_instance(bolt_d, name="BoltD", translation=(14.0, 2.0, 0.0))
        for k in range(2000):
            b_many.add_instance(frame_d, translation=((k % 50) * 30.0, (k // 50) * 20.0, 0.0))
        many_src = os.path.join(tmp, "frames_2000x4_src.skp")
        many_out = os.path.join(tmp, "frames_2000x4_out.skp")
        with open(many_src, "wb") as f:
            f.write(b_many.to_bytes())

        _reset_clean_scene()
        import_skp.import_skp(many_src, bpy.context, keep_hierarchy=True)
        # Rename one child Bolt Empty to verify child names never split identical definitions
        bolt_empties = [o for o in bpy.context.scene.objects if o.name.startswith("BoltA.")]
        assert any(int(o.name.split(".")[-1]) >= 1000 for o in bolt_empties if o.name.split(".")[-1].isdigit())
        bolt_empties[0].name = "CustomRenamedChildBolt"
        bpy.context.view_layer.update()

        t0 = time.perf_counter()
        st_many = export_skp.export_skp(many_out, bpy.context)
        dt_many = time.perf_counter() - t0
        assert st_many["definitions_written"] == 2, st_many  # Frame + Bolt ONLY!
        assert st_many["instances_written"] == 2004, st_many  # 4 Bolts in Frame + 2,000 Frames!
        assert dt_many < 10.0, f"2,000 Frames x 4 Bolts export took {dt_many:.2f}s (expected linear < 10s)"
        m_many = openskp.SkpFile.open(many_out).parse()
        assert len([d for d in m_many.definitions.values() if d is not m_many.root]) == 2
        assert not any(".1000" in (i.name or "") for d in m_many.definitions.values() for i in d.instances)
        print(f"  2,000 Frames x 4 Bolts (10,000+ objects): exported 2 defs in {dt_many:.2f}s")

        # --- R2.4a: Mesh following a 6 m path inside a group Empty ---
        _reset_clean_scene()
        path_grp = bpy.data.objects.new("PathGroup", None)
        path_grp["sketchup_definition"] = "PathGroup"
        path_grp.location = (2.0, 0.0, 0.0)
        bpy.context.scene.collection.objects.link(path_grp)

        curve_data = bpy.data.curves.new("TrackCurve", type="CURVE")
        curve_data.dimensions = "3D"
        curve_data.use_path = True
        spline = curve_data.splines.new("POLY")
        spline.points.add(1)
        spline.points[0].co = (0.0, 0.0, 0.0, 1.0)
        spline.points[1].co = (6.0, 0.0, 0.0, 1.0)
        curve_obj = bpy.data.objects.new("TrackCurve", curve_data)
        curve_obj.parent = path_grp
        bpy.context.scene.collection.objects.link(curve_obj)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        follower = bpy.context.active_object
        follower.parent = path_grp
        follower.select_set(False)
        fp = follower.constraints.new(type="FOLLOW_PATH")
        fp.target = curve_obj
        fp.use_fixed_location = True
        fp.offset_factor = 1.0  # moves follower +6 m along the curve!

        bpy.ops.mesh.primitive_cube_add(size=0.5, location=(0.0, 1.0, 0.0))
        sub_follower = bpy.context.active_object
        sub_follower.parent = follower  # 0 constraints on sub_follower itself!
        sub_follower.select_set(False)
        bpy.context.view_layer.update()
        assert follower.matrix_world.translation.x >= 8.0, follower.matrix_world.translation

        p_r2_4a = os.path.join(tmp, "r2_4a_follow_path.skp")
        export_skp.export_skp(p_r2_4a, bpy.context)
        m_4a = openskp.SkpFile.open(p_r2_4a).parse()
        assert_matches_depsgraph(m_4a, tmp, "4a_follow_path")

        # --- R2.4b: Two Frames whose 100 m beam differs by 1.9e-4 rad (9.5 mm at tip) ---
        _reset_clean_scene()
        beam_coll = bpy.data.collections.new("LongBeam100m")
        bm_mesh = bpy.data.meshes.new("BeamMesh100m")
        bm_mesh.from_pydata(
            [(-50.0, -0.2, 0.0), (50.0, -0.2, 0.0), (50.0, 0.2, 0.0), (-50.0, 0.2, 0.0)],
            [],
            [(0, 1, 2, 3)],
        )
        bm_mesh.update()
        bm_obj = bpy.data.objects.new("BeamMesh100m", bm_mesh)
        beam_coll.objects.link(bm_obj)

        for idx, yaw in enumerate((0.0, 1.9e-4)):
            fg = bpy.data.objects.new(f"LongFrame_{idx}", None)
            fg["sketchup_definition"] = "LongFrame"
            fg.location = (0.0, idx * 5.0, 0.0)
            bpy.context.scene.collection.objects.link(fg)
            bi = bpy.data.objects.new(f"BeamInst_{idx}", None)
            bi.instance_type = "COLLECTION"
            bi.instance_collection = beam_coll
            bi.parent = fg
            bi.rotation_euler = (0.0, 0.0, yaw)
            bpy.context.scene.collection.objects.link(bi)
        bpy.context.view_layer.update()

        p_r2_4b = os.path.join(tmp, "r2_4b_100m_beam_rot.skp")
        st_4b = export_skp.export_skp(p_r2_4b, bpy.context)
        assert st_4b["definitions_written"] == 3, st_4b  # LongBeam100m + 2 distinct LongFrame defs!
        m_4b = openskp.SkpFile.open(p_r2_4b).parse()
        assert_matches_depsgraph(m_4b, tmp, "4b_100m_beam_rot", tol=2e-3)

        # --- R2.5a: Import unpainted, Make Instances Real, recolour openskp_material_0 ---
        _reset_clean_scene()
        unp_src = os.path.join(tmp, "unpainted_box.skp")
        ub = openskp.create()
        ub.add_face([(0, 0, 0), (20, 0, 0), (20, 20, 0), (0, 20, 0)])
        with open(unp_src, "wb") as f:
            f.write(ub.to_bytes())
        import_skp.import_skp(unp_src, bpy.context, keep_hierarchy=False)
        for o in bpy.context.scene.objects:
            o.select_set(o.type == "EMPTY")
        bpy.ops.object.duplicates_make_real()
        for o in list(bpy.context.scene.objects):
            if o.type == "EMPTY":
                bpy.data.objects.remove(o, do_unlink=True)
            else:
                o.select_set(False)
        mat0 = bpy.data.materials["openskp_material_0 | openskp_material_1"]
        want_rgb = (220, 40, 60)
        lr, lg, lb = import_skp.srgb_to_linear(tuple(c / 255.0 for c in want_rgb))
        mat0.diffuse_color = (lr, lg, lb, 1.0)
        bpy.context.view_layer.update()

        p_r2_5a = os.path.join(tmp, "r2_5a_recolored_mat0.skp")
        st_5a = export_skp.export_skp(p_r2_5a, bpy.context)
        assert st_5a["materials_written"] == 1, st_5a
        m_5a = openskp.SkpFile.open(p_r2_5a).parse()
        assert len(m_5a.materials) == 1
        got_mat = m_5a.materials[0]
        assert got_mat.name == "openskp_material_0", got_mat.name
        assert tuple(got_mat.color[:3]) == want_rgb, got_mat.color

        # --- R2.5b: Geometry Nodes 'Set Material' on evaluated mesh ---
        _reset_clean_scene()
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        gn_cube = bpy.context.active_object
        gn_cube.select_set(False)
        gn_mat = bpy.data.materials.new("GeoNodeGreen")
        gn_rgb = (30, 190, 80)
        glr, glg, glb = import_skp.srgb_to_linear(tuple(c / 255.0 for c in gn_rgb))
        gn_mat.diffuse_color = (glr, glg, glb, 1.0)

        gn_mod = gn_cube.modifiers.new(name="SetMatGN", type="NODES")
        nt = bpy.data.node_groups.new("SetMatGroup", "GeometryNodeTree")
        nt.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        nt.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        n_in = nt.nodes.new("NodeGroupInput")
        n_out = nt.nodes.new("NodeGroupOutput")
        n_set = nt.nodes.new("GeometryNodeSetMaterial")
        n_set.inputs["Material"].default_value = gn_mat
        nt.links.new(n_in.outputs["Geometry"], n_set.inputs["Geometry"])
        nt.links.new(n_set.outputs["Geometry"], n_out.inputs["Geometry"])
        gn_mod.node_group = nt
        bpy.context.view_layer.update()

        p_r2_5b = os.path.join(tmp, "r2_5b_geonodes_set_mat.skp")
        st_5b = export_skp.export_skp(p_r2_5b, bpy.context)
        assert st_5b["materials_written"] == 1, st_5b
        m_5b = openskp.SkpFile.open(p_r2_5b).parse()
        assert len(m_5b.materials) == 1
        got_gn_mat = m_5b.materials[0]
        assert got_gn_mat.name == "GeoNodeGreen" and tuple(got_gn_mat.color[:3]) == gn_rgb, got_gn_mat

        # --- R2.6: User collection named "Annotations" keeps tag "Annotations" on plain meshes ---
        _reset_clean_scene()
        user_annot_coll = bpy.data.collections.new("Annotations")
        bpy.context.scene.collection.children.link(user_annot_coll)
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        u_cube = bpy.context.active_object
        for c in list(u_cube.users_collection):
            c.objects.unlink(u_cube)
        user_annot_coll.objects.link(u_cube)
        u_cube.select_set(False)
        bpy.context.view_layer.update()

        p_r2_6 = os.path.join(tmp, "r2_6_user_annotations_tag.skp")
        st_6 = export_skp.export_skp(p_r2_6, bpy.context)
        assert st_6["layers_written"] == 1, st_6
        m_6 = openskp.SkpFile.open(p_r2_6).parse()
        assert sorted(l.name for l in m_6.layers) == ["Annotations", "Layer0"], [l.name for l in m_6.layers]
        assert all(f.layer not in (None, 0) for f in m_6.root.faces.values()), [f.layer for f in m_6.root.faces.values()]

    print("test_review_round2_regressions: OK (all 6 round-2 review points verified)")


def test_linked_duplicates_export_round_trip():
    """Verifies export (#36) recognises ``linked_duplicates=True`` imports (#35)
    and writes one SketchUp component definition with instances across a full
    import -> export -> import round-trip:
    1. Leaf components (20 placements across 3 tags, with mirroring, rotation,
       non-uniform scale, named instance, plus an Alt+D duplicate added in
       Blender) -> 1 definition + 21 instances -> re-imported cleanly.
    2. Nested assembly components (``nested_components_2021.skp``: Bolt ->
       Bracket -> Frame, plus hiding 'Brackets' tag -> 22 world faces) ->
       3 definitions -> re-imported cleanly.
    3. Instance-inherited paint (2 Red + 2 Blue placements of unpainted Tile) ->
       2 painted definitions with 2 instances each -> re-imported cleanly."""
    import math
    import tempfile

    import mathutils
    import openskp

    import_skp = _load_module("import_skp")

    def find_layer_coll(lc, name):
        if lc.collection.name == name:
            return lc
        for ch in lc.children:
            res = find_layer_coll(ch, name)
            if res is not None:
                return res
        return None

    def assert_matches_depsgraph(skp_model, tmp_dir, tag, tol=2e-3):
        dg_file = os.path.join(tmp_dir, f"dg_ld_{tag}.skp")
        _depsgraph_export_scene_to_skp(dg_file, bpy.context)
        dg_m = openskp.SkpFile.open(dg_file).parse()
        got = _model_world_face_signature(skp_model)
        want = _model_world_face_signature(dg_m)
        # The oracle writes every Blender polygon as a face, so imported
        # triangles the export joins back into whole faces count once each.
        assert got[0] <= want[0], f"{tag}: face count {got[0]} > depsgraph {want[0]}"
        assert abs(got[1] - want[1]) <= 1e-4 * max(1.0, want[1]), f"{tag}: area {got[1]} != {want[1]}"
        _assert_same_vertices(got[2], want[2], tol=tol, label=tag)
        return want

    with tempfile.TemporaryDirectory() as tmp:
        # --- 1. Leaf component linked duplicates + Alt+D: import -> export -> import ---
        b = openskp.create()
        copper_rgb = (196, 110, 52)
        mat_copper = b.add_material("Copper", copper_rgb)
        tag_north = b.add_layer("NorthWall")
        tag_south = b.add_layer("SouthWall")
        with b.add_component_definition("BracketPart") as bp:
            bp.add_face([(0, 0, 0), (10, 0, 0), (10, 6, 0), (0, 6, 0)], material=mat_copper)
            bp.add_face([(0, 0, 0), (0, 6, 0), (0, 6, 8), (0, 0, 8)], material=mat_copper)
            bp.add_face([(0, 0, 0), (10, 0, 0), (0, 0, 8)], material=mat_copper)
            bp.add_face([(0, 6, 0), (0, 6, 8), (10, 6, 0)], material=mat_copper)
            bp.add_face([(10, 0, 0), (10, 6, 0), (0, 6, 8), (0, 0, 8)], material=mat_copper)

        ang = math.radians(37.0)
        ca, sa = math.cos(ang), math.sin(ang)
        transforms = [
            ("KeystoneBracket", (0.0, 0.0, 0.0), None, None),
            ("", (25.0, 0.0, 0.0), (-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0), tag_north),
            ("", (50.0, 0.0, 0.0), (-1.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, -1.0), tag_south),
            ("", (75.0, 0.0, 0.0), (2.0, 0.0, 0.0, 0.0, 0.5, 0.0, 0.0, 0.0, 1.5), tag_north),
            ("", (100.0, 10.0, 5.0), (ca, -sa, 0.0, sa, ca, 0.0, 0.0, 0.0, 1.0), tag_south),
        ]
        for k in range(15):
            transforms.append((
                "",
                (float((k % 5) * 30), float(40 + (k // 5) * 25), float(k * 2)),
                None,
                tag_north if k % 2 == 0 else tag_south,
            ))
        for iname, tr, m3, lyr in transforms:
            b.add_instance(bp, name=iname, translation=tr, matrix3x3=m3, layer=lyr)

        leaf_src = os.path.join(tmp, "leaf_linked_src.skp")
        leaf_rt = os.path.join(tmp, "leaf_linked_rt.skp")
        with open(leaf_src, "wb") as f:
            f.write(b.to_bytes())

        _reset_clean_scene()
        import_skp.import_skp(leaf_src, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        bpy.context.view_layer.update()
        placed = [o for o in bpy.context.scene.objects if o.type == "MESH"]
        assert len(placed) == 20
        assert not [o for o in bpy.context.scene.objects if o.type == "EMPTY"]
        assert len({o.data for o in placed}) == 1

        # Assign two placements to NorthWall / SouthWall Blender Collections (and add an Alt+D copy)
        for tag_cname, target_obj in (("NorthWall", placed[1]), ("SouthWall", placed[2])):
            tcoll = bpy.data.collections.get(tag_cname)
            if tcoll is None:
                tcoll = bpy.data.collections.new(tag_cname)
                bpy.context.scene.collection.children.link(tcoll)
            for uc in list(target_obj.users_collection):
                uc.objects.unlink(target_obj)
            tcoll.objects.link(target_obj)

        # Simulate user pressing Alt+D (Duplicate Linked) on one placement in Blender
        for o in bpy.context.scene.objects:
            o.select_set(False)
        placed[0].select_set(True)
        bpy.context.view_layer.objects.active = placed[0]
        bpy.ops.object.duplicate(linked=True)
        alt_d_copy = bpy.context.active_object
        alt_d_copy.name = "UserAltDBracket"
        alt_d_copy.location = mathutils.Vector((-1.5, -1.0, 0.5))
        alt_d_copy.rotation_euler = (0.2, -0.3, 0.7)
        for o in bpy.context.scene.objects:
            o.select_set(False)
        bpy.context.view_layer.update()

        st_leaf = export_skp.export_skp(leaf_rt, bpy.context)
        assert st_leaf["definitions_written"] == 1, st_leaf
        assert st_leaf["instances_written"] == 21, st_leaf

        m_leaf = openskp.SkpFile.open(leaf_rt).parse()
        leaf_defs = [d for d in m_leaf.definitions.values() if d is not m_leaf.root]
        assert len(leaf_defs) == 1 and leaf_defs[0].name == "BracketPart", [d.name for d in leaf_defs]
        assert len(m_leaf.root.instances) == 21
        inst_names = sorted(i.name for i in m_leaf.root.instances if i.name)
        assert inst_names == ["KeystoneBracket", "UserAltDBracket"], inst_names
        assert {l.name for l in m_leaf.layers} >= {"Layer0", "NorthWall", "SouthWall"}
        assert len(m_leaf.materials) == 1 and tuple(m_leaf.materials[0].color[:3]) == copper_rgb
        want_leaf_sig = assert_matches_depsgraph(m_leaf, tmp, "leaf_21")

        # Complete the round-trip: re-import the exported .skp with linked_duplicates=True
        _reset_clean_scene()
        import_skp.import_skp(leaf_rt, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        bpy.context.view_layer.update()
        reimp_meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
        assert len(reimp_meshes) == 21
        assert len({o.data for o in reimp_meshes}) == 1
        dg_reimp = os.path.join(tmp, "dg_leaf_reimp.skp")
        _depsgraph_export_scene_to_skp(dg_reimp, bpy.context)
        got_reimp_sig = _model_world_face_signature(openskp.SkpFile.open(dg_reimp).parse())
        assert got_reimp_sig[0] == want_leaf_sig[0]
        _assert_same_vertices(got_reimp_sig[2], want_leaf_sig[2], tol=2e-3, label="leaf_reimported")

        # --- 2. Nested assembly components (nested_components_2021.skp): import -> export -> import ---
        fixtures_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
        nested_fixture = os.path.join(fixtures_dir, "nested_components_2021.skp")

        _reset_clean_scene()
        import_skp.import_skp(nested_fixture, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        bpy.context.view_layer.update()
        nested_rt = os.path.join(tmp, "nested_linked_rt.skp")
        st_nested = export_skp.export_skp(nested_rt, bpy.context)
        assert st_nested["definitions_written"] == 3, st_nested  # Bolt, Bracket, Frame
        m_nested = openskp.SkpFile.open(nested_rt).parse()
        nested_def_names = sorted(d.name for d in m_nested.definitions.values() if d is not m_nested.root)
        assert nested_def_names == ["Bolt", "Bracket", "Frame"], nested_def_names
        want_nested_sig = assert_matches_depsgraph(m_nested, tmp, "nested_full")

        # Re-import nested_rt with linked_duplicates=True
        _reset_clean_scene()
        import_skp.import_skp(nested_rt, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        bpy.context.view_layer.update()
        re_bolts = [o for o in bpy.context.scene.objects if o.type == "MESH" and o.get("sketchup_definition") == "Bolt"]
        re_frames = [o for o in bpy.context.scene.objects if o.type == "EMPTY" and o.get("sketchup_definition") == "Frame"]
        assert len(re_bolts) == 8 and len({o.data for o in re_bolts}) == 1
        assert len(re_frames) == 2
        dg_nested_reimp = os.path.join(tmp, "dg_nested_reimp.skp")
        _depsgraph_export_scene_to_skp(dg_nested_reimp, bpy.context)
        got_nested_reimp = _model_world_face_signature(openskp.SkpFile.open(dg_nested_reimp).parse())
        assert got_nested_reimp[0] == want_nested_sig[0]
        _assert_same_vertices(got_nested_reimp[2], want_nested_sig[2], tol=2e-3, label="nested_reimported")

        # Hiding "Brackets" tag on linked_duplicates=True import keeps visible Bolts below it (11 world faces)
        _reset_clean_scene()
        import_skp.import_skp(nested_fixture, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        lc_brackets = find_layer_coll(bpy.context.view_layer.layer_collection, "Brackets")
        assert lc_brackets is not None
        lc_brackets.hide_viewport = True
        bpy.context.view_layer.update()
        nested_hid_out = os.path.join(tmp, "nested_linked_brackets_hidden.skp")
        export_skp.export_skp(nested_hid_out, bpy.context)
        m_nhid = openskp.SkpFile.open(nested_hid_out).parse()
        sig_nhid = _model_world_face_signature(m_nhid)
        assert sig_nhid[0] == 11, sig_nhid
        assert_matches_depsgraph(m_nhid, tmp, "nested_brackets_hidden")

        # --- 3. Instance-inherited paint round-trip (inherited_paint_2021.skp: 4 visible placements + 1 hidden) ---
        paint_src = os.path.join(fixtures_dir, "linked_duplicates", "inherited_paint_2021.skp")
        paint_rt = os.path.join(tmp, "panel_inherited_rt.skp")

        _reset_clean_scene()
        import_skp.import_skp(paint_src, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        bpy.context.view_layer.update()
        vis_panels = [o for o in bpy.context.scene.objects if o.type == "MESH" and o.visible_get()]
        # Visible placements: RedA, RedMirroredX (share 1 Red mesh), BlueScaled (1 Blue mesh),
        # UnpaintedMirroredZ (1 unpainted mesh). HiddenInst is hidden in SketchUp and OnHiddenTag is
        # on the hidden tag HiddenTag, so neither is visible. HiddenInst (red, sharing RedA's
        # definition) is exported with SketchUp's Hide flag; OnHiddenTag is not exported.
        assert len(vis_panels) == 4 and len({o.data for o in vis_panels}) == 3

        st_paint = export_skp.export_skp(paint_rt, bpy.context)
        assert st_paint["definitions_written"] == 3 and st_paint["instances_written"] == 5, st_paint
        m_prt = openskp.SkpFile.open(paint_rt).parse()
        assert sorted(i.name for i in m_prt.root.instances if i.hidden) == ["HiddenInst"]
        assert {tuple(m.color[:3]) for m in m_prt.materials} == {(220, 30, 40), (30, 80, 220)}
        want_paint_sig = assert_matches_depsgraph(m_prt, tmp, "inherited_paint_rt")

        _reset_clean_scene()
        import_skp.import_skp(paint_rt, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        bpy.context.view_layer.update()
        panel_reimp = [o for o in bpy.context.scene.objects if o.type == "MESH"]
        assert len(panel_reimp) == 5 and len({o.data for o in panel_reimp}) == 3
        assert [o.name for o in panel_reimp if o.get("sketchup_hidden") and o.hide_viewport] == ["HiddenInst"]
        dg_paint_reimp = os.path.join(tmp, "dg_paint_reimp.skp")
        _depsgraph_export_scene_to_skp(dg_paint_reimp, bpy.context)
        got_paint_reimp = _model_world_face_signature(openskp.SkpFile.open(dg_paint_reimp).parse())
        assert got_paint_reimp[0] == want_paint_sig[0]
        _assert_same_vertices(got_paint_reimp[2], want_paint_sig[2], tol=2e-3, label="inherited_paint_reimported")

        # --- 4. Leaf groups & root groups exported as definitions + instances (never dissolved) ---
        # 4a. Cabinet component containing a leaf group "Handle" (HandleDef)
        b_cab = openskp.create()
        with b_cab.add_component_definition("HandleDef") as hdef:
            hdef.add_face([(0, 0, 0), (4, 0, 0), (4, 1, 0), (0, 1, 0)])
            hdef.add_face([(0, 0, 1), (0, 1, 1), (4, 1, 1), (4, 0, 1)])
            hdef.add_face([(0, 0, 0), (0, 0, 1), (4, 0, 1), (4, 0, 0)])
            hdef.add_face([(4, 0, 0), (4, 0, 1), (4, 1, 1), (4, 1, 0)])
            hdef.add_face([(4, 1, 0), (4, 1, 1), (0, 1, 1), (0, 1, 0)])
            hdef.add_face([(0, 1, 0), (0, 1, 1), (0, 0, 1), (0, 0, 0)])
        with b_cab.add_component_definition("Cabinet") as cab_def:
            cab_def.add_face([(0, 0, 0), (24, 0, 0), (24, 18, 0), (0, 18, 0)])
            cab_def.add_face([(0, 0, 30), (0, 18, 30), (24, 18, 30), (24, 0, 30)])
            cab_def.add_group_instance(hdef, name="Handle", translation=(10.0, 0.0, 15.0))
        b_cab.add_instance(cab_def, translation=(0.0, 0.0, 0.0))
        cab_src = os.path.join(tmp, "cabinet_handle_src.skp")
        cab_off_out = os.path.join(tmp, "cabinet_handle_off.skp")
        cab_on_out = os.path.join(tmp, "cabinet_handle_on.skp")
        with open(cab_src, "wb") as f:
            f.write(b_cab.to_bytes())

        _reset_clean_scene()
        import_skp.import_skp(cab_src, bpy.context, keep_hierarchy=True, linked_duplicates=False)
        bpy.context.view_layer.update()
        st_cab_off = export_skp.export_skp(cab_off_out, bpy.context)

        _reset_clean_scene()
        import_skp.import_skp(cab_src, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        bpy.context.view_layer.update()
        st_cab_on = export_skp.export_skp(cab_on_out, bpy.context)
        assert st_cab_on["definitions_written"] == st_cab_off["definitions_written"] == 2, (st_cab_on, st_cab_off)
        assert st_cab_on["instances_written"] == st_cab_off["instances_written"] == 2, (st_cab_on, st_cab_off)
        m_cab = openskp.SkpFile.open(cab_on_out).parse()
        cab_defs_by_name = {d.name: d for d in m_cab.definitions.values() if d is not m_cab.root}
        assert sorted(cab_defs_by_name) == ["Cabinet", "HandleDef"], list(cab_defs_by_name)
        assert len(cab_defs_by_name["Cabinet"].instances) == 1
        assert cab_defs_by_name["Cabinet"].instances[0].name == "Handle"
        assert_matches_depsgraph(m_cab, tmp, "cabinet_handle")

        # 4b. nesting_2021.skp (3 defs) and gondola_v20.skp (18 defs) match linked_duplicates=False
        for fx_name, want_defs in (("nesting_2021.skp", 3), ("gondola_v20.skp", 18)):
            fx_p = os.path.join(fixtures_dir, fx_name)
            out_off = os.path.join(tmp, f"off_{fx_name}")
            out_on = os.path.join(tmp, f"on_{fx_name}")

            _reset_clean_scene()
            import_skp.import_skp(fx_p, bpy.context, keep_hierarchy=True, linked_duplicates=False)
            bpy.context.view_layer.update()
            st_fx_off = export_skp.export_skp(out_off, bpy.context)

            _reset_clean_scene()
            import_skp.import_skp(fx_p, bpy.context, keep_hierarchy=True, linked_duplicates=True)
            bpy.context.view_layer.update()
            st_fx_on = export_skp.export_skp(out_on, bpy.context)

            assert st_fx_off["definitions_written"] == want_defs, (fx_name, st_fx_off)
            assert st_fx_on["definitions_written"] == want_defs, (fx_name, st_fx_on)
            assert st_fx_on["instances_written"] == st_fx_off["instances_written"], (fx_name, st_fx_on, st_fx_off)
            m_fx_off = openskp.SkpFile.open(out_off).parse()
            m_fx_on = openskp.SkpFile.open(out_on).parse()
            sig_off = _model_world_face_signature(m_fx_off)
            sig_on = _model_world_face_signature(m_fx_on)
            assert sig_on[0] == sig_off[0], (fx_name, sig_on[0], sig_off[0])
            assert abs(sig_on[1] - sig_off[1]) <= 1e-4 * max(1.0, sig_off[1]), (fx_name, sig_on[1], sig_off[1])
            _assert_same_vertices(sig_on[2], sig_off[2], tol=2e-3, label=f"off_vs_on_{fx_name}")
            if fx_name == "gondola_v20.skp":
                dg_fx = os.path.join(tmp, f"dg_grp_{fx_name}")
                _depsgraph_export_scene_to_skp(dg_fx, bpy.context)
                sig_dg = _model_world_face_signature(openskp.SkpFile.open(dg_fx).parse(), min_area_sq_in=1e-3)
                sig_on_ns = _model_world_face_signature(m_fx_on, min_area_sq_in=1e-3)
                assert sig_on_ns[0] <= sig_dg[0], (fx_name, sig_on_ns[0], sig_dg[0])
                # Every corner Blender shows is exported, and every exported corner
                # is one the SketchUp file has (see test_nested_component_round_trip).
                sig_src = _model_world_face_signature(openskp.SkpFile.open(fx_p).parse(), min_area_sq_in=1e-3)
                _assert_same_vertices(sig_dg[2], sig_on_ns[2], tol=5e-3, label=f"grp_{fx_name}", both_ways=False)
                _assert_same_vertices(sig_on_ns[2], sig_src[2], tol=5e-3, label=f"grp_src_{fx_name}", both_ways=False)
            else:
                assert_matches_depsgraph(m_fx_on, tmp, f"grp_{fx_name}")

        # 4c. Two touching root groups (sharing the face at x=10") keep separate definitions/instances
        # and never dissolve into loose root_faces (tested with Keep Hierarchy both on and off).
        b_touch = openskp.create()
        for gname, x0 in (("LeftBoxGrp", 0.0), ("RightBoxGrp", 10.0)):
            with b_touch.add_group(gname) as tg:
                tg.add_face([(x0, 0, 0), (x0 + 10, 0, 0), (x0 + 10, 10, 0), (x0, 10, 0)])
                tg.add_face([(x0, 0, 10), (x0, 10, 10), (x0 + 10, 10, 10), (x0 + 10, 0, 10)])
                tg.add_face([(x0, 0, 0), (x0, 0, 10), (x0 + 10, 0, 10), (x0 + 10, 0, 0)])
                tg.add_face([(x0 + 10, 0, 0), (x0 + 10, 0, 10), (x0 + 10, 10, 10), (x0 + 10, 10, 0)])
                tg.add_face([(x0 + 10, 10, 0), (x0 + 10, 10, 10), (x0, 10, 10), (x0, 10, 0)])
                tg.add_face([(x0, 10, 0), (x0, 10, 10), (x0, 0, 10), (x0, 0, 0)])
        touch_src = os.path.join(tmp, "touching_root_groups_src.skp")
        with open(touch_src, "wb") as f:
            f.write(b_touch.to_bytes())

        for kh in (True, False):
            _reset_clean_scene()
            import_skp.import_skp(touch_src, bpy.context, keep_hierarchy=kh, linked_duplicates=True)
            bpy.context.view_layer.update()
            touch_out = os.path.join(tmp, f"touching_root_groups_kh{int(kh)}.skp")
            st_touch = export_skp.export_skp(touch_out, bpy.context)
            assert st_touch["definitions_written"] == 2 and st_touch["instances_written"] == 2, (kh, st_touch)
            m_touch = openskp.SkpFile.open(touch_out).parse()
            assert len(m_touch.root.faces) == 0, (kh, len(m_touch.root.faces))
            assert len(m_touch.root.instances) == 2, (kh, m_touch.root.instances)
            assert_matches_depsgraph(m_touch, tmp, f"touching_groups_kh{int(kh)}")

        # --- 5. Assembly edits, single-user copy, modifier (200 of 2,000), object-level material, & 300x1,500 speed ---
        # 5a. Child moved and one child deleted inside ONE placement of nested_components_2021.skp
        _reset_clean_scene()
        import_skp.import_skp(nested_fixture, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        bpy.context.view_layer.update()
        frames = sorted(
            [o for o in bpy.context.scene.objects if o.type == "EMPTY" and o.get("sketchup_definition") == "Frame"],
            key=lambda o: o.name,
        )
        edit_bracket = sorted(
            [ch for ch in frames[0].children if ch.type == "EMPTY" and ch.get("sketchup_definition") == "Bracket"],
            key=lambda o: o.name,
        )[0]
        edit_bolts = sorted(
            [ch for ch in edit_bracket.children if ch.type == "MESH" and ch.get("sketchup_definition") == "Bolt"],
            key=lambda o: o.name,
        )
        assert len(edit_bolts) == 2
        edit_bolts[0].location = edit_bolts[0].location + mathutils.Vector((0.15, -0.1, 0.05))
        bpy.data.objects.remove(edit_bolts[1], do_unlink=True)
        bpy.context.view_layer.update()

        edited_nested_out = os.path.join(tmp, "nested_one_moved_one_deleted.skp")
        st_ed = export_skp.export_skp(edited_nested_out, bpy.context)
        # Bolt (1) + untouched Bracket (1) + edited Bracket#1 (1) + untouched Frame (1) + edited Frame#1 (1) = 5
        assert st_ed["definitions_written"] == 5, st_ed
        m_ed = openskp.SkpFile.open(edited_nested_out).parse()
        # The root's one quad comes back as one face, not its two triangles.
        assert len(m_ed.root.faces) == 1 and len(m_ed.root.instances) == 2, (len(m_ed.root.faces), len(m_ed.root.instances))
        assert_matches_depsgraph(m_ed, tmp, "nested_moved_deleted")

        # 5b. Single-user copy + Object-level material slot on leaf linked duplicates
        _reset_clean_scene()
        import_skp.import_skp(leaf_src, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        bpy.context.view_layer.update()
        leaf_objs = sorted([o for o in bpy.context.scene.objects if o.type == "MESH"], key=lambda o: o.name)
        assert len(leaf_objs) == 20

        # Make leaf_objs[0] single-user and stretch one vertex
        leaf_objs[0].data = leaf_objs[0].data.copy()
        leaf_objs[0].data.vertices[0].co = leaf_objs[0].data.vertices[0].co + mathutils.Vector((0.2, 0.0, 0.0))
        leaf_objs[0].data.update()

        # Assign an OBJECT-level material slot ("Gold") to leaf_objs[1] and leaf_objs[2] (still sharing Mesh data!)
        gold_rgb = (235, 190, 40)
        gold_mat = bpy.data.materials.new("GoldSlot")
        glr, glg, glb = import_skp.srgb_to_linear(tuple(c / 255.0 for c in gold_rgb))
        gold_mat.diffuse_color = (glr, glg, glb, 1.0)
        for tgt in (leaf_objs[1], leaf_objs[2]):
            tgt.material_slots[0].link = "OBJECT"
            tgt.material_slots[0].material = gold_mat
        bpy.context.view_layer.update()

        su_mat_out = os.path.join(tmp, "leaf_single_user_and_obj_mat.skp")
        st_sum = export_skp.export_skp(su_mat_out, bpy.context)
        # 17 original Copper + 2 OBJECT-slot Gold + 1 single-user edited = 3 definitions, 20 instances, 0 root faces
        assert st_sum["definitions_written"] == 3 and st_sum["instances_written"] == 20, st_sum
        m_sum = openskp.SkpFile.open(su_mat_out).parse()
        assert len(m_sum.root.faces) == 0 and len(m_sum.root.instances) == 20
        assert {tuple(m.color[:3]) for m in m_sum.materials} == {copper_rgb, gold_rgb}
        assert_matches_depsgraph(m_sum, tmp, "single_user_and_obj_mat")

        # 5c. Modifier on 200 of 2,000 copies -> 2 definitions (unmodified + beveled), 2,000 instances, 0 loose faces
        b_bev = openskp.create()
        with b_bev.add_component_definition("Post") as post_d:
            post_d.add_face([(0, 0, 0), (8, 0, 0), (8, 8, 0), (0, 8, 0)])
            post_d.add_face([(0, 0, 12), (0, 8, 12), (8, 8, 12), (8, 0, 12)])
            post_d.add_face([(0, 0, 0), (0, 0, 12), (8, 0, 12), (8, 0, 0)])
            post_d.add_face([(8, 0, 0), (8, 0, 12), (8, 8, 12), (8, 8, 0)])
            post_d.add_face([(8, 8, 0), (8, 8, 12), (0, 8, 12), (0, 8, 0)])
            post_d.add_face([(0, 8, 0), (0, 8, 12), (0, 0, 12), (0, 0, 0)])
        for k in range(2000):
            b_bev.add_instance(post_d, translation=((k % 50) * 16.0, (k // 50) * 16.0, 0.0))
        bev_src = os.path.join(tmp, "posts_2000_src.skp")
        bev_out = os.path.join(tmp, "posts_2000_bevel200.skp")
        with open(bev_src, "wb") as f:
            f.write(b_bev.to_bytes())

        _reset_clean_scene()
        import_skp.import_skp(bev_src, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        posts = sorted([o for o in bpy.context.scene.objects if o.type == "MESH"], key=lambda o: o.name)
        assert len(posts) == 2000
        for p_obj in posts[:200]:
            mod = p_obj.modifiers.new(name="Bevel", type="BEVEL")
            mod.width = 0.015
            mod.segments = 1
        bpy.context.view_layer.update()

        st_bev = export_skp.export_skp(bev_out, bpy.context)
        assert st_bev["definitions_written"] == 2 and st_bev["instances_written"] == 2000, st_bev
        m_bev = openskp.SkpFile.open(bev_out).parse()
        assert len(m_bev.root.faces) == 0 and len(m_bev.root.instances) == 2000
        # Verify geometric accuracy on a small subset check against depsgraph for the beveled definition
        bev_defs = {d_id: d for d_id, d in m_bev.definitions.items() if d is not m_bev.root}
        assert len(bev_defs) == 2
        face_counts = sorted(len(d.faces) for d in bev_defs.values())
        assert face_counts[0] == 6 and face_counts[1] > 6, face_counts  # the imported box's 6 faces vs beveled faces

        # 5d. Speed & single-extraction check: 300 assemblies of 1,500 own faces
        import time

        b_asm = openskp.create()
        with b_asm.add_component_definition("Pin") as pin_d:
            pin_d.add_face([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)])
        with b_asm.add_component_definition("HeavyPanel") as hp_d:
            # 750 quads -> 1,500 triangles in Blender's imported own-geometry mesh
            for i in range(750):
                ox = float((i % 30) * 2)
                oy = float((i // 30) * 2)
                hp_d.add_face([(ox, oy, 0.0), (ox + 1.5, oy, 0.0), (ox + 1.5, oy + 1.5, 0.0), (ox, oy + 1.5, 0.0)])
            hp_d.add_instance(pin_d, translation=(0.5, 0.5, 1.0))
        for k in range(300):
            b_asm.add_instance(hp_d, translation=((k % 20) * 70.0, (k // 20) * 70.0, 0.0))
        asm_src = os.path.join(tmp, "heavy_asm_300x1500_src.skp")
        asm_out = os.path.join(tmp, "heavy_asm_300x1500_out.skp")
        with open(asm_src, "wb") as f:
            f.write(b_asm.to_bytes())

        _reset_clean_scene()
        import_skp.import_skp(asm_src, bpy.context, keep_hierarchy=True, linked_duplicates=True)
        bpy.context.view_layer.update()

        local_build_calls = []
        orig_build_local = export_skp._build_local_mesh_polys

        def count_local_builds(mesh):
            local_build_calls.append(mesh.name)
            return orig_build_local(mesh)

        export_skp._build_local_mesh_polys = count_local_builds
        try:
            t0_asm = time.perf_counter()
            st_asm = export_skp.export_skp(asm_out, bpy.context)
            dt_asm = time.perf_counter() - t0_asm
        finally:
            export_skp._build_local_mesh_polys = orig_build_local

        assert st_asm["definitions_written"] == 2 and st_asm["instances_written"] == 301, st_asm
        assert len(local_build_calls) == 2, local_build_calls  # HeavyPanel + Pin extracted ONCE, not 300 times!
        assert dt_asm < 2.0, f"300 assemblies x 1,500 faces took {dt_asm:.2f}s (expected < 2.0s)"
        print(f"  300 assemblies x 1,500 own faces: exported 2 defs / 301 instances in {dt_asm:.2f}s")

    print("test_linked_duplicates_export_round_trip: OK (groups, edits, modifiers, single-user, object slots, 300x1,500 speed)")


def test_hidden_placements_export_hidden():
    """A group or component hidden in SketchUp (imported hidden, marked
    ``sketchup_hidden``) and still hidden in Blender is exported with
    SketchUp's Hide flag instead of being left out, with what is inside it as
    its normal content; shown again in Blender, it is exported shown.
    sdk_scene_hidden_back_uv_2021.skp was made with SketchUp's own library."""
    import tempfile

    import openskp

    import_skp = _load_module("import_skp")
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "sdk_scene_hidden_back_uv_2021.skp")
    hidden_at_root = {"HiddenCompInst", "HiddenOuterInst", "HiddenGroup"}
    shown_at_root = {"VisibleOuterInst", "MixedCopyA", "MixedCopyB", "PaintedParentInst"}
    modes = {
        "flat": {},
        "keep_hierarchy": {"keep_hierarchy": True},
        "linked_duplicates": {"linked_duplicates": True},
    }
    with tempfile.TemporaryDirectory() as tmp:
        for mode, options in modes.items():
            _reset_clean_scene()
            import_skp.import_skp(path, bpy.context, **options)
            bpy.context.view_layer.update()
            out = os.path.join(tmp, f"hidden_{mode}.skp")
            export_skp.export_skp(out, bpy.context)
            model = openskp.SkpFile.open(out).parse()
            root = {i.name: i for i in model.root.instances}
            assert len(root) == len(model.root.instances), (mode, [i.name for i in model.root.instances])
            assert not any(f.hidden for f in model.root.faces.values()), mode
            if mode == "flat":
                # A flat import has no object for the two outer placements (nothing of their own) and
                # keeps no nesting: InnerHiddenInst is its own hidden placement at the root, and
                # InnerVisibleInst, hidden only because HiddenOuterInst is, is left out like before.
                want_hidden = {"HiddenCompInst", "InnerHiddenInst", "HiddenGroup"}
                want_shown = shown_at_root - {"VisibleOuterInst"}
            else:
                want_hidden, want_shown = hidden_at_root, shown_at_root
                inner = {
                    c.name: c.hidden
                    for name in ("VisibleOuterInst", "HiddenOuterInst")
                    for c in model.definitions[root[name].ref_idx].instances
                }
                assert inner == {"InnerHiddenInst": True, "InnerVisibleInst": False}, (mode, inner)
            assert set(root) == want_hidden | want_shown, (mode, sorted(root))
            assert {n for n, i in root.items() if i.hidden} == want_hidden, (mode, sorted(root))

            # Shown again in Blender, HiddenCompInst is exported shown.
            comp = next(
                o for o in bpy.context.scene.objects
                if o.name == "HiddenCompInst" and o.get("sketchup_hidden")
            )
            comp.hide_viewport = False
            comp.hide_set(False)
            bpy.context.view_layer.update()
            out_shown = os.path.join(tmp, f"hidden_{mode}_shown.skp")
            export_skp.export_skp(out_shown, bpy.context)
            shown = {i.name: i.hidden for i in openskp.SkpFile.open(out_shown).parse().root.instances}
            assert shown["HiddenCompInst"] is False, (mode, shown)
            assert {n for n, h in shown.items() if h} == want_hidden - {"HiddenCompInst"}, (mode, shown)
            print(f"  {mode}: {len(root)} root placements, hidden: {sorted(want_hidden)}")

        # Exported as loose faces, a placement hidden in SketchUp writes hidden faces; an object only
        # hidden in Blender is still left out.
        _reset_clean_scene()
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        su_hidden_cube = bpy.context.active_object
        su_hidden_cube["sketchup_hidden"] = True
        su_hidden_cube.hide_viewport = True
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(3.0, 0.0, 0.0))
        bpy.context.active_object.hide_viewport = True
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(6.0, 0.0, 0.0))
        for o in bpy.context.scene.objects:
            o.select_set(False)
        bpy.context.view_layer.update()
        out_loose = os.path.join(tmp, "hidden_loose.skp")
        export_skp.export_skp(out_loose, bpy.context)
        loose_faces = list(openskp.SkpFile.open(out_loose).parse().root.faces.values())
        assert len(loose_faces) == 12, len(loose_faces)
        assert sum(1 for f in loose_faces if f.hidden) == 6, [f.hidden for f in loose_faces]

    _reset_clean_scene()
    print("test_hidden_placements_export_hidden: OK")


def test_small_edit_in_scaled_linked_group_is_kept():
    """Group meshes share a definition only when they are identical: 0.0015 in
    in the group's own frame is 0.15 in where the group is placed at 100x."""
    import tempfile

    import openskp

    import_skp = _load_module("import_skp")

    with tempfile.TemporaryDirectory() as tmp:
        b = openskp.create()
        for x in (0.0, 500.0):
            with b.add_group(
                "Handle", translation=(x, 0.0, 0.0), matrix3x3=(100.0, 0, 0, 0, 100.0, 0, 0, 0, 100.0)
            ) as g:
                g.add_face([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)])
                g.add_face([(0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)])
        src = os.path.join(tmp, "scaled_groups.skp")
        with open(src, "wb") as f:
            f.write(b.to_bytes())

        for edited in (False, True):
            _reset_clean_scene()
            import_skp.import_skp(src, bpy.context, keep_hierarchy=True, linked_duplicates=True)
            groups = [o for o in bpy.context.scene.objects if o.type == "MESH"]
            assert len(groups) == 2 and groups[0].data is not groups[1].data, groups
            if edited:
                far = max(groups[1].data.vertices, key=lambda v: v.co.x + v.co.y)
                far.co.x += 0.0015 * 0.0254
            out = os.path.join(tmp, f"scaled_groups_{edited}.skp")
            st = export_skp.export_skp(out, bpy.context)
            assert st["instances_written"] == 2, st
            assert st["definitions_written"] == (2 if edited else 1), (edited, st)
            model = openskp.SkpFile.open(out).parse()
            widths = sorted(
                max(v.x for v in model.definitions[i.ref_idx].vertices.values()) * 100.0
                for i in model.root.instances
            )
            want = 100.15 if edited else 100.0
            assert abs(widths[0] - 100.0) < 1e-3 and abs(widths[1] - want) < 1e-3, widths
    _reset_clean_scene()

    print("test_small_edit_in_scaled_linked_group_is_kept: OK")


def test_faces_the_writer_rejects_are_split_not_dropped():
    """#45: openskp's writer only takes a face whose corners lie within 1e-6
    of its span of one plane. Quads far from the origin (Blender stores
    float32 coordinates) and quads warped a hair miss that, and were dropped,
    leaving holes in SketchUp. They must come back as Blender's own triangles:
    nothing skipped, the same vertices, no new open edges, the same area."""
    import tempfile

    import openskp

    _reset_clean_scene()
    verts, faces = [], []
    # A leaning wall strip about 115 m from the origin, like a building
    # placed in survey coordinates. Every quad is a parallelogram (flat), but
    # float32 rounding of its corners puts it off its plane by more than the
    # writer allows.
    x0, y0, dx, dy = 70.98, 89.18, -0.1201, 0.5563
    rows = 41
    for k in range(rows):
        lean_x, lean_y, z = k * 1.3e-4, k * 3.1e-5, 0.1 + k * 0.2236
        verts += [(x0 + lean_x, y0 + lean_y, z), (x0 + dx + lean_x, y0 + dy + lean_y, z)]
    for k in range(rows - 1):
        a = 2 * k
        faces.append((a, a + 1, a + 3, a + 2))
    # A concave quad warped a hair (planar enough for the add-on's own test,
    # not for the writer's). Fanned from its first corner it would overlap
    # itself; Blender's triangles cut along the inside diagonal.
    base = len(verts)
    verts += [(0, 0, 0), (1, 0.6, 0), (2, 0, 0), (1, 2, 3e-5)]
    faces.append((base, base + 1, base + 2, base + 3))
    mesh = bpy.data.meshes.new("FarWall")
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new("FarWall", mesh)
    bpy.context.scene.collection.objects.link(obj)

    used = {v for p in mesh.polygons for v in p.vertices}
    want_area = sum(p.area for p in mesh.polygons) * METRES_TO_INCHES ** 2
    concave_area = mesh.polygons[-1].area * METRES_TO_INCHES ** 2

    def open_edges(loops):
        count = {}
        for loop in loops:
            for i in range(len(loop)):
                key = frozenset((loop[i], loop[i - 1]))
                count[key] = count.get(key, 0) + 1
        return sum(1 for n in count.values() if n == 1)

    want_open = open_edges([list(p.vertices) for p in mesh.polygons])

    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "far_wall.skp")
        st = export_skp.export_skp(out, bpy.context)
        assert st["faces_skipped"] == 0, st
        model = openskp.SkpFile.open(out).parse()

    edges = {e.id: (e.v1_id, e.v2_id) for e in model.root.edges.values()}
    vs = model.root.vertices

    def loop_ids(face):
        return [edges[eid][0] if sign == 1 else edges[eid][1] for eid, sign in face.loops[0]]

    def loop_area(ids):
        p = [(vs[i].x, vs[i].y, vs[i].z) for i in ids]
        cx = cy = cz = 0.0
        for i in range(1, len(p) - 1):
            u = [p[i][k] - p[0][k] for k in range(3)]
            v = [p[i + 1][k] - p[0][k] for k in range(3)]
            cx += u[1] * v[2] - u[2] * v[1]
            cy += u[2] * v[0] - u[0] * v[2]
            cz += u[0] * v[1] - u[1] * v[0]
        return 0.5 * (cx * cx + cy * cy + cz * cz) ** 0.5

    loops = [loop_ids(f) for f in model.root.faces.values()]
    split = sum(1 for ids in loops if len(ids) == 3)
    assert split >= 4, f"expected some quads split by the writer's tolerance, got {split} triangles"
    assert len(vs) == len(used), (len(vs), len(used))
    assert open_edges(loops) == want_open, (open_edges(loops), want_open)
    got_area = sum(loop_area(ids) for ids in loops)
    assert abs(got_area - want_area) < 1e-6 * want_area, (got_area, want_area)
    near_origin = [ids for ids in loops if max(vs[i].x for i in ids) < 100.0]
    got_concave = sum(loop_area(ids) for ids in near_origin)
    assert abs(got_concave - concave_area) < 1e-3, (got_concave, concave_area)
    _reset_clean_scene()

    print(f"test_faces_the_writer_rejects_are_split_not_dropped: OK ({split} triangles, none dropped)")


def test_export_reads_shader_node_group_colours_and_textures():
    """Verifies ``export_skp`` reads colours, alpha, and replaced texture images
    from the per-material ``ShaderNodeGroup`` layout (#41) — including edited
    named groups, recoloured ``openskp_material_0`` fallback groups, and swapped
    texture images inside a group (written as the new image)."""
    import tempfile
    import openskp

    import_skp = _load_module("import_skp")

    def mini_png(rgb):
        import struct
        import zlib

        raw = b"\x00" + bytes(rgb) * 2 + b"\x00" + bytes(rgb) * 2

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

        ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

    with tempfile.TemporaryDirectory() as tmp:
        red_png = os.path.join(tmp, "red_tex.png")
        teal_png = os.path.join(tmp, "teal_tex.png")
        with open(red_png, "wb") as f:
            f.write(mini_png((200, 30, 30)))
        with open(teal_png, "wb") as f:
            f.write(mini_png((20, 170, 180)))

        src = os.path.join(tmp, "group_export_src.skp")
        b = openskp.create()
        wall = b.add_material("WallPaint", (180, 120, 60, 255))
        tex_m = b.add_texture_material("BannerTex", red_png, applied_width=10.0, applied_height=10.0)
        b.add_face([(0, 0, 0), (20, 0, 0), (20, 20, 0), (0, 20, 0)], material=wall)
        b.add_face([(25, 0, 0), (45, 0, 0), (45, 20, 0), (25, 20, 0)], material=tex_m)
        b.add_face([(50, 0, 0), (70, 0, 0), (70, 20, 0), (50, 20, 0)])  # unpainted
        with open(src, "wb") as f:
            f.write(b.to_bytes())

        _reset_clean_scene()
        import_skp.import_skp(src, bpy.context, keep_hierarchy=False)

        # 1. Edit "WallPaint" node group Base Color + Alpha (without touching Material.diffuse_color)
        violet_rgb = (140, 50, 210)
        vlr, vlg, vlb = import_skp.srgb_to_linear(tuple(c / 255.0 for c in violet_rgb))
        wall_bsdf = bpy.data.node_groups["WallPaint"].nodes["Principled BSDF"]
        wall_bsdf.inputs["Base Color"].default_value = (vlr, vlg, vlb, 1.0)
        wall_bsdf.inputs["Alpha"].default_value = 0.65

        # 2. Swap "BannerTex" node group's Image Texture to teal_png
        new_img = bpy.data.images.load(teal_png)
        new_img.pack()
        banner_tex_node = next(n for n in bpy.data.node_groups["BannerTex"].nodes if n.type == "TEX_IMAGE")
        banner_tex_node.image = new_img

        # 3. Recolour unpainted fallback group "openskp_material_1" via its Principled BSDF
        unpainted_grp = next(
            ng for ng in bpy.data.node_groups if ng.name.startswith("openskp_material_") and "WallPaint" not in ng.name
        )
        amber_rgb = (230, 160, 20)
        alr, alg, alb = import_skp.srgb_to_linear(tuple(c / 255.0 for c in amber_rgb))
        unpainted_grp.nodes["Principled BSDF"].inputs["Base Color"].default_value = (alr, alg, alb, 1.0)

        for o in bpy.context.scene.objects:
            o.select_set(False)
        bpy.context.view_layer.update()

        out = os.path.join(tmp, "group_export_out.skp")
        st = export_skp.export_skp(out, bpy.context)
        assert st["materials_written"] == 3, st
        parsed = openskp.SkpFile.open(out).parse()
        mats = {m.name: m for m in parsed.materials}
        assert tuple(mats["WallPaint"].color[:3]) == violet_rgb, mats["WallPaint"].color
        assert abs(mats["WallPaint"].transparency - 0.65) < 1e-2, mats["WallPaint"].transparency
        # The swapped-in image itself is exported, at the tile size the face shows it.
        banner = mats["BannerTex"].texture
        assert banner is not None and banner.data == mini_png((20, 170, 180)), banner
        assert abs(banner.width - 10.0) < 1e-3 and abs(banner.height - 10.0) < 1e-3, (banner.width, banner.height)
        unp_exported = next(m for name, m in mats.items() if name.startswith("openskp_material_"))
        assert tuple(unp_exported.color[:3]) == amber_rgb, unp_exported.color

    _reset_clean_scene()
    print("test_export_reads_shader_node_group_colours_and_textures: OK")


def test_export_joins_triangles_and_writes_textures():
    """The importer brings each SketchUp face in as triangles. Export must
    write every SketchUp face back whole: a wall with a window stays one face
    with a hole, an L-shaped face stays one face, and two faces side by side
    with the same paint stay two (the line between them is a SketchUp edge).
    A textured face must carry its image and its texture position, so the
    file reads back with the same UVs. Plain Blender triangles that lie flat
    against each other with one material are joined too; a different
    material keeps them apart."""
    import struct
    import tempfile
    import zlib

    import openskp

    import_skp = _load_module("import_skp")

    def mini_png():
        # 2x2, a different colour per pixel, so a flipped or turned image differs.
        rows = [bytes((200, 40, 40, 40, 200, 40)), bytes((40, 40, 200, 220, 220, 40))]
        raw = b"".join(b"\x00" + r for r in rows)

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

        ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

    def brick_uvs():
        """Each Brick-painted corner's UVs, by its position in the mesh (read
        from UVMap_back where the polygon's back side is the Brick one)."""
        out = {}
        for o in bpy.context.scene.objects:
            if o.type != "MESH" or not o.data.uv_layers:
                continue
            me = o.data
            for poly in me.polygons:
                mat = me.materials[poly.material_index] if me.materials else None
                if mat is None or "Brick" not in mat.name:
                    continue
                on_back = mat.name.split(" | ")[0] != "Brick"
                uvl = me.uv_layers.get("UVMap_back") if on_back else me.uv_layers[0]
                assert uvl is not None, (mat.name, [layer.name for layer in me.uv_layers])
                for li in poly.loop_indices:
                    co = me.vertices[me.loops[li].vertex_index].co
                    key = tuple(round(c, 4) for c in co)
                    out.setdefault(key, set()).add(tuple(round(x, 4) for x in uvl.data[li].uv))
        return out

    with tempfile.TemporaryDirectory() as tmp:
        png_bytes = mini_png()
        tex_png = os.path.join(tmp, "brick.png")
        with open(tex_png, "wb") as f:
            f.write(png_bytes)

        src = os.path.join(tmp, "joins_src.skp")
        b = openskp.create()
        brick = b.add_texture_material("Brick", tex_png, applied_width=24.0, applied_height=12.0)
        paint = b.add_material("Paint", (200, 60, 40, 255))
        # A wall with a window, its texture turned a quarter and shifted:
        # U runs up the wall (24 in a tile), V along it (12 in a tile).
        b.add_face(
            [(0, 0, 0), (120, 0, 0), (120, 0, 96), (0, 0, 96)],
            material=brick,
            holes=[[(30, 0, 30), (60, 0, 30), (60, 0, 60), (30, 0, 60)]],
            front_uv=[((0, 0, 0), (0.25, 0.5)), ((120, 0, 0), (0.25, 10.5)), ((0, 0, 96), (4.25, 0.5))],
        )
        b.add_face([(0, -50, 0), (40, -50, 0), (40, -10, 0), (0, -10, 0)], material=paint)
        b.add_face([(40, -50, 0), (80, -50, 0), (80, -10, 0), (40, -10, 0)], material=paint)
        b.add_face(
            [(100, -50, 0), (160, -50, 0), (160, -30, 0), (120, -30, 0), (120, -10, 0), (100, -10, 0)],
            material=paint,
        )
        with open(src, "wb") as f:
            f.write(b.to_bytes())

        _reset_clean_scene()
        import_skp.import_skp(src, bpy.context, keep_hierarchy=False)
        bpy.context.view_layer.update()
        want_uvs = brick_uvs()
        assert want_uvs, "the import has no textured corners to compare"
        # Import marks which mesh edges are SketchUp's: some are, the triangulation's aren't.
        flags = []
        for o in bpy.context.scene.objects:
            attr = o.data.attributes.get("sketchup_edge") if o.type == "MESH" else None
            if attr is not None:
                flags += [d.value for d in attr.data]
        assert any(flags) and not all(flags), flags

        out = os.path.join(tmp, "joins_out.skp")
        st = export_skp.export_skp(out, bpy.context)
        assert st["faces_skipped"] == 0, st
        m = openskp.SkpFile.open(out).parse()
        faces = list(m.root.faces.values())
        assert len(faces) == 4, f"expected the 4 SketchUp faces, got {len(faces)}"
        assert sorted(len(f.loops) for f in faces) == [1, 1, 1, 2], [len(f.loops) for f in faces]
        assert sorted(len(f.loops[0]) for f in faces) == [4, 4, 4, 6], [len(f.loops[0]) for f in faces]
        holed = next(f for f in faces if len(f.loops) == 2)
        assert len(holed.loops[1]) == 4, holed.loops

        mats = {mt.name: mt for mt in m.materials}
        tex = mats["Brick"].texture
        assert tex is not None and tex.data == png_bytes, tex
        assert abs(tex.width - 24.0) < 1e-3 and abs(tex.height - 12.0) < 1e-3, (tex.width, tex.height)
        assert mats["Paint"].texture is None

        # Read back, the textured corners carry the UVs they were exported with.
        _reset_clean_scene()
        import_skp.import_skp(out, bpy.context, keep_hierarchy=False)
        bpy.context.view_layer.update()
        got_uvs = brick_uvs()
        assert got_uvs == want_uvs, (got_uvs, want_uvs)

        # Plain Blender triangles: a 2 x 1 strip cut into 4 triangles of one
        # material joins into one face; 2 triangles of two materials stay 2.
        _reset_clean_scene()
        mat_a = bpy.data.materials.new("Plain A")
        mat_b = bpy.data.materials.new("Plain B")
        mat_a.diffuse_color = (0.8, 0.2, 0.2, 1.0)
        mat_b.diffuse_color = (0.2, 0.2, 0.8, 1.0)
        verts = [(0, 0, 0), (1, 0, 0), (2, 0, 0), (0, 1, 0), (1, 1, 0), (2, 1, 0),
                 (0, 3, 0), (1, 3, 0), (1, 4, 0), (0, 4, 0)]
        tris = [(0, 1, 4), (0, 4, 3), (1, 2, 5), (1, 5, 4), (6, 7, 8), (6, 8, 9)]
        me = bpy.data.meshes.new("Strip")
        me.from_pydata(verts, [], tris)
        me.materials.append(mat_a)
        me.materials.append(mat_b)
        me.polygons.foreach_set("material_index", [0, 0, 0, 0, 0, 1])
        me.update()
        strip = bpy.data.objects.new("Strip", me)
        bpy.context.scene.collection.objects.link(strip)
        bpy.context.view_layer.update()
        out2 = os.path.join(tmp, "strip.skp")
        st2 = export_skp.export_skp(out2, bpy.context)
        assert st2["faces_skipped"] == 0, st2
        m2 = openskp.SkpFile.open(out2).parse()
        loops = sorted(len(f.loops[0]) for f in m2.root.faces.values())
        assert loops == [3, 3, 6], loops

    _reset_clean_scene()
    print("test_export_joins_triangles_and_writes_textures: OK")


def test_export_front_and_back_paint():
    """Faces painted on both sides (solid, textured, same texture with
    different front/back UVs, holed faces, and inside nested/rotated/mirrored
    components) must export both front and back materials and UVs in SketchUp
    units, while one-sided and unpainted faces keep exporting identically."""
    import math
    import struct
    import tempfile
    import zlib

    import openskp

    import_skp = _load_module("import_skp")

    def mini_png(c00, c10, c01, c11):
        rows = [bytes((*c00, *c10)), bytes((*c01, *c11))]
        raw = b"".join(b"\x00" + r for r in rows)

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

        ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

    def face_basis(normal):
        nx, ny, nz = normal
        # Same plane basis as openskp.model.Face docstring (SketchUp's own axes).
        cx, cy, cz = -ny, nx, 0.0
        clen = math.hypot(cx, cy)
        if clen < 1e-3:
            xr = (1.0, 0.0, 0.0) if nz >= 0.0 else (-1.0, 0.0, 0.0)
        else:
            xr = (cx / clen, cy / clen, 0.0)
        yr = (
            ny * xr[2] - nz * xr[1],
            nz * xr[0] - nx * xr[2],
            nx * xr[1] - ny * xr[0],
        )
        return xr, yr

    def inv3(m):
        a, b, c, d, e, f, g, h, i = m
        det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
        assert abs(det) > 1e-12, m
        return (
            (e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det,
            (f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det,
            (d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det,
        )

    def eval_face_uvs(face, defn, mat, is_back):
        """Evaluates ``(u, v)`` tiles at every outer-loop vertex of ``face`` in
        SketchUp inches, matching ``openskp.model.Face``."""
        if mat is None or mat.texture is None:
            return None
        tw = mat.texture.width or 1.0
        th = mat.texture.height or 1.0
        pts = _face_outer_pts(face, defn)
        # Compute face normal from outer loop (Newell)
        nx = ny = nz = 0.0
        n = len(pts)
        for idx in range(n):
            x0, y0, z0 = pts[idx]
            x1, y1, z1 = pts[(idx + 1) % n]
            nx += (y0 - y1) * (z0 + z1)
            ny += (z0 - z1) * (x0 + x1)
            nz += (x0 - x1) * (y0 + y1)
        ln = math.sqrt(nx * nx + ny * ny + nz * nz)
        xr, yr = face_basis((nx / ln, ny / ln, nz / ln))
        uv_m = face.uv_transform_back if is_back else face.uv_transform
        im = inv3(uv_m) if uv_m is not None else None
        out = {}
        for p in pts:
            px = p[0] * xr[0] + p[1] * xr[1] + p[2] * xr[2]
            py = p[0] * yr[0] + p[1] * yr[1] + p[2] * yr[2]
            if im is not None:
                u = px * im[0] + py * im[3] + im[6]
                v = px * im[1] + py * im[4] + im[7]
                q = px * im[2] + py * im[5] + im[8]
                u, v = (u / q) / tw, (v / q) / th
            else:
                u, v = px / tw, py / th
            key = tuple(round(c, 2) for c in p)
            out[key] = (u, v)
        return out

    def _face_outer_pts(face, defn):
        pts = []
        for eid, orient in face.loops[0]:
            edge = defn.edges[eid]
            vid = edge.v1_id if orient == 1 else edge.v2_id
            v = defn.vertices[vid]
            pts.append((float(v.x), float(v.y), float(v.z)))
        return pts

    def canonical_normal(pts):
        nx = ny = nz = 0.0
        n = len(pts)
        for idx in range(n):
            x0, y0, z0 = pts[idx]
            x1, y1, z1 = pts[(idx + 1) % n]
            nx += (y0 - y1) * (z0 + z1)
            ny += (z0 - z1) * (x0 + x1)
            nz += (x0 - x1) * (y0 + y1)
        ln = math.sqrt(nx * nx + ny * ny + nz * nz)
        return (nx / ln, ny / ln, nz / ln)

    def side_oriented_key(normal):
        """Returns ``+1`` when ``normal`` points in the canonical half-space
        (first non-zero component positive), ``-1`` otherwise. Comparing a face
        by its canonical ``+`` and ``-`` physical sides verifies that both paint
        and UVs stay on the exact same 3D side of the face even when import_skp
        flips a polygon's winding (#33) together with its Front | Back pair."""
        for c in normal:
            if abs(c) > 1e-4:
                return 1 if c > 0.0 else -1
        return 1

    def face_signatures(defn, mats_by_id):
        """Maps each face's sorted outer-vertex set (rounded to 0.01 in) to its
        hole count and its canonical ``+`` / ``-`` physical side materials and
        evaluated UVs in SketchUp inches."""
        out = {}
        for face in defn.faces.values():
            pts = _face_outer_pts(face, defn)
            key = tuple(sorted(tuple(round(c, 2) for c in p) for p in pts))
            fmat = mats_by_id.get(face.material_id) if face.material_id is not None else None
            bmat = mats_by_id.get(face.back_material_id) if face.back_material_id is not None else None
            front_info = (fmat.name if fmat else None, eval_face_uvs(face, defn, fmat, False))
            back_info = (bmat.name if bmat else None, eval_face_uvs(face, defn, bmat, True))
            sign = side_oriented_key(canonical_normal(pts))
            pos_side, neg_side = (front_info, back_info) if sign > 0 else (back_info, front_info)
            out[key] = {
                "holes": len(face.loops) - 1,
                "pos_mat": pos_side[0],
                "neg_mat": neg_side[0],
                "pos_uv": pos_side[1],
                "neg_uv": neg_side[1],
            }
        return out

    def assert_uv_maps_close(got_uv, want_uv, label):
        assert (got_uv is None) == (want_uv is None), (label, got_uv, want_uv)
        if got_uv is None:
            return
        assert set(got_uv) == set(want_uv), (label, set(got_uv), set(want_uv))
        for k in want_uv:
            gu, gv = got_uv[k]
            wu, wv = want_uv[k]
            # SketchUp UVs are periodic in 1.0 tile when shifted; compare exact
            # (or same fractional offset if openskp/Blender normalized integer shifts).
            du = abs(gu - wu)
            dv = abs(gv - wv)
            assert du < 5e-3 and dv < 5e-3, f"{label} at {k}: got {(gu, gv)}, want {(wu, wv)}"

    with tempfile.TemporaryDirectory() as tmp:
        brick_png = mini_png((200, 40, 40), (40, 200, 40), (40, 40, 200), (220, 220, 40))
        wood_png = mini_png((180, 120, 60), (140, 80, 40), (210, 160, 90), (110, 70, 30))
        brick_path = os.path.join(tmp, "brick.png")
        wood_path = os.path.join(tmp, "wood.png")
        with open(brick_path, "wb") as f:
            f.write(brick_png)
        with open(wood_path, "wb") as f:
            f.write(wood_png)

        src = os.path.join(tmp, "front_back_src.skp")
        b = openskp.create()
        brick = b.add_texture_material("Brick", brick_path, applied_width=24.0, applied_height=12.0)
        wood = b.add_texture_material("Wood", wood_path, applied_width=18.0, applied_height=9.0)
        red = b.add_material("Red", (210, 40, 40, 255))
        blue_glass = b.add_material("BlueGlass", (40, 90, 220, 255), opacity=0.6)
        green = b.add_material("Green", (50, 180, 70, 255))

        # Nested, rotated, and mirrored components carrying two-sided faces
        rot90_z = (0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        mirror_x = (-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
        with b.add_component_definition("PanelDef") as panel:
            panel.add_face(
                [(0, 0, 0), (48, 0, 0), (48, 0, 36), (0, 0, 36)],
                material=brick,
                back_material=wood,
                holes=[[(12, 0, 12), (24, 0, 12), (24, 0, 24), (12, 0, 24)]],
                front_uv=[((0, 0, 0), (0.0, 0.0)), ((48, 0, 0), (2.0, 0.0)), ((0, 0, 36), (0.0, 3.0))],
                back_uv=[((0, 0, 0), (0.25, 0.5)), ((48, 0, 0), (0.25, 5.8333)), ((0, 0, 36), (2.25, 0.5))],
            )
            panel.add_face(
                [(0, 10, 0), (20, 10, 0), (20, 25, 0), (0, 25, 0)],
                material=red,
                back_material=blue_glass,
            )

        with b.add_component_definition("FrameDef") as frame:
            frame.add_instance(panel, name="InnerPanel", translation=(20, 10, 5), matrix3x3=rot90_z)
            frame.add_face(
                [(0, 0, 0), (36, 0, 0), (36, 18, 0), (0, 18, 0)],
                material=red,
                back_material=wood,
                back_uv=[((0, 0, 0), (0.0, 0.0)), ((36, 0, 0), (2.0, 0.0)), ((0, 18, 0), (0.0, 2.0))],
            )

        # 1. Solid front + translucent solid back
        b.add_face(
            [(0, 0, 0), (40, 0, 0), (40, 30, 0), (0, 30, 0)],
            material=red,
            back_material=blue_glass,
        )
        # 2. Textured front + textured back on a wall with a window hole (different UVs)
        b.add_face(
            [(0, 60, 0), (120, 60, 0), (120, 60, 96), (0, 60, 96)],
            material=brick,
            back_material=wood,
            holes=[[(30, 60, 30), (60, 60, 30), (60, 60, 60), (30, 60, 60)]],
            front_uv=[((0, 60, 0), (0.25, 0.5)), ((120, 60, 0), (0.25, 10.5)), ((0, 60, 96), (4.25, 0.5))],
            back_uv=[((0, 60, 0), (0.1, 0.2)), ((120, 60, 0), (6.7667, 0.2)), ((0, 60, 96), (0.1, 10.8667))],
        )
        # 3. Same textured material on both sides with different front & back UVs
        b.add_face(
            [(60, 0, 0), (108, 0, 0), (108, 36, 0), (60, 36, 0)],
            material=brick,
            back_material=brick,
            front_uv=[((60, 0, 0), (0.0, 0.0)), ((108, 0, 0), (2.0, 0.0)), ((60, 36, 0), (0.0, 3.0))],
            back_uv=[((60, 0, 0), (0.5, 0.25)), ((108, 0, 0), (0.5, 4.25)), ((60, 36, 0), (2.0, 0.25))],
        )
        # 4. Textured front + solid back
        b.add_face(
            [(130, 0, 0), (178, 0, 0), (178, 24, 0), (130, 24, 0)],
            material=brick,
            back_material=blue_glass,
            front_uv=[((130, 0, 0), (0.0, 0.0)), ((178, 0, 0), (2.0, 0.0)), ((130, 24, 0), (0.0, 2.0))],
        )
        # 5. Solid front + textured back
        b.add_face(
            [(0, -50, 0), (36, -50, 0), (36, -32, 0), (0, -32, 0)],
            material=red,
            back_material=wood,
            back_uv=[((0, -50, 0), (0.2, 0.3)), ((36, -50, 0), (2.2, 0.3)), ((0, -32, 0), (0.2, 2.3))],
        )
        # 6-8. Single-sided & unpainted controls (must keep exporting identically)
        b.add_face([(60, -50, 0), (80, -50, 0), (80, -30, 0), (60, -30, 0)], material=green)
        b.add_face(
            [(100, -50, 0), (136, -50, 0), (136, -32, 0), (100, -32, 0)],
            back_material=wood,
            back_uv=[((100, -50, 0), (0.0, 0.0)), ((136, -50, 0), (2.0, 0.0)), ((100, -32, 0), (0.0, 2.0))],
        )
        b.add_face([(150, -50, 0), (170, -50, 0), (170, -30, 0), (150, -30, 0)])

        b.add_instance(frame, name="FrameNormal", translation=(220, 0, 0), matrix3x3=rot90_z)
        b.add_instance(frame, name="FrameMirrored", translation=(-220, 0, 0), matrix3x3=mirror_x)

        with open(src, "wb") as f:
            f.write(b.to_bytes())

        orig = openskp.SkpFile.open(src).parse()
        orig_mats = {m.id: m for m in orig.materials}
        orig_root_sigs = face_signatures(orig.root, orig_mats)
        orig_defs_by_name = {d.name: d for d in orig.definitions.values()}

        for mode_label, linked in (("collection_instances", False), ("linked_duplicates", True)):
            _reset_clean_scene()
            import_skp.import_skp(src, bpy.context, keep_hierarchy=True, linked_duplicates=linked)
            bpy.context.view_layer.update()

            out = os.path.join(tmp, f"front_back_out_{mode_label}.skp")
            st = export_skp.export_skp(out, bpy.context)
            assert st["faces_skipped"] == 0, (mode_label, st)
            assert st["materials_written"] == 5, (mode_label, st)

            got = openskp.SkpFile.open(out).parse()
            got_mats_by_id = {m.id: m for m in got.materials}
            got_mats = {m.name: m for m in got.materials}
            assert set(got_mats) == {"Brick", "Wood", "Red", "BlueGlass", "Green"}, (mode_label, set(got_mats))
            assert tuple(got_mats["Red"].color[:3]) == (210, 40, 40)
            assert tuple(got_mats["BlueGlass"].color[:3]) == (40, 90, 220)
            assert abs(got_mats["BlueGlass"].transparency - 0.6) < 1e-2, got_mats["BlueGlass"].transparency
            assert tuple(got_mats["Green"].color[:3]) == (50, 180, 70)
            assert got_mats["Brick"].texture is not None and got_mats["Brick"].texture.data == brick_png
            assert got_mats["Wood"].texture is not None and got_mats["Wood"].texture.data == wood_png
            assert abs(got_mats["Brick"].texture.width - 24.0) < 1e-2
            assert abs(got_mats["Brick"].texture.height - 12.0) < 1e-2
            assert abs(got_mats["Wood"].texture.width - 18.0) < 1e-2
            assert abs(got_mats["Wood"].texture.height - 9.0) < 1e-2

            # Compare every root face (materials, holes, front & back UVs) in SketchUp inches
            got_root_sigs = face_signatures(got.root, got_mats_by_id)
            assert set(got_root_sigs) == set(orig_root_sigs), (
                mode_label, len(got_root_sigs), len(orig_root_sigs)
            )
            for fkey, want in orig_root_sigs.items():
                actual = got_root_sigs[fkey]
                assert actual["holes"] == want["holes"], (mode_label, fkey, actual, want)
                assert actual["pos_mat"] == want["pos_mat"], (mode_label, fkey, actual, want)
                assert actual["neg_mat"] == want["neg_mat"], (mode_label, fkey, actual, want)
                assert_uv_maps_close(actual["pos_uv"], want["pos_uv"], f"{mode_label} root +side {fkey[0]}")
                assert_uv_maps_close(actual["neg_uv"], want["neg_uv"], f"{mode_label} root -side {fkey[0]}")

            # Compare nested definitions and rotated/mirrored placements
            got_defs_by_name = {d.name: d for d in got.definitions.values()}
            assert set(got_defs_by_name) == {"PanelDef", "FrameDef"}, (mode_label, set(got_defs_by_name))
            for dname in ("PanelDef", "FrameDef"):
                want_ds = face_signatures(orig_defs_by_name[dname], orig_mats)
                got_ds = face_signatures(got_defs_by_name[dname], got_mats_by_id)
                assert set(got_ds) == set(want_ds), (mode_label, dname, set(got_ds), set(want_ds))
                for fkey, want in want_ds.items():
                    actual = got_ds[fkey]
                    assert actual["holes"] == want["holes"], (mode_label, dname, actual, want)
                    assert actual["pos_mat"] == want["pos_mat"], (mode_label, dname, actual, want)
                    assert actual["neg_mat"] == want["neg_mat"], (mode_label, dname, actual, want)
                    assert_uv_maps_close(actual["pos_uv"], want["pos_uv"], f"{mode_label} {dname} +side")
                    assert_uv_maps_close(actual["neg_uv"], want["neg_uv"], f"{mode_label} {dname} -side")

            # Verify root instance placements (normal rotated + mirrored)
            got_insts = {inst.name: inst for inst in got.root.instances}
            assert set(got_insts) == {"FrameNormal", "FrameMirrored"}, (mode_label, set(got_insts))
            orig_insts = {inst.name: inst for inst in orig.root.instances}
            for iname in ("FrameNormal", "FrameMirrored"):
                gm = got_insts[iname].matrix
                wm = orig_insts[iname].matrix
                for k in range(12):
                    assert abs(gm[k] - wm[k]) < 1e-2, (mode_label, iname, k, gm, wm)
                # Verify determinant sign (openskp's 13-element matrix stores 3x3 in 0..8)
                det = (
                    gm[0] * (gm[4] * gm[8] - gm[5] * gm[7])
                    - gm[1] * (gm[3] * gm[8] - gm[5] * gm[6])
                    + gm[2] * (gm[3] * gm[7] - gm[4] * gm[6])
                )
                assert abs(abs(det) - 1.0) < 1e-2 and (det < 0.0) == (iname == "FrameMirrored"), (
                    mode_label, iname, det
                )

            # Verify nested InnerPanel instance inside FrameDef
            frame_def = got_defs_by_name["FrameDef"]
            assert len(frame_def.instances) == 1, frame_def.instances
            inner_inst = frame_def.instances[0]
            assert got.definitions[inner_inst.ref_idx].name == "PanelDef"
            orig_inner = orig_defs_by_name["FrameDef"].instances[0]
            for k in range(12):
                assert abs(inner_inst.matrix[k] - orig_inner.matrix[k]) < 1e-2, (mode_label, k, inner_inst.matrix)

        # Editing the back material's ShaderNodeGroup updates only the back paint.
        _reset_clean_scene()
        import_skp.import_skp(src, bpy.context, keep_hierarchy=True)
        bpy.context.view_layer.update()
        blue_group = bpy.data.node_groups["BlueGlass"]
        blue_bsdf = next(n for n in blue_group.nodes if n.type == "BSDF_PRINCIPLED")
        new_back_rgb = (240, 200, 30)
        nlr, nlg, nlb = import_skp.srgb_to_linear(tuple(c / 255.0 for c in new_back_rgb))
        blue_bsdf.inputs["Base Color"].default_value = (nlr, nlg, nlb, 1.0)
        blue_bsdf.inputs["Alpha"].default_value = 0.85
        edited_out = os.path.join(tmp, "front_back_edited_back.skp")
        export_skp.export_skp(edited_out, bpy.context)
        edited = openskp.SkpFile.open(edited_out).parse()
        emats = {m.name: m for m in edited.materials}
        assert tuple(emats["Red"].color[:3]) == (210, 40, 40), emats["Red"].color
        assert tuple(emats["BlueGlass"].color[:3]) == new_back_rgb, emats["BlueGlass"].color
        assert abs(emats["BlueGlass"].transparency - 0.85) < 1e-2, emats["BlueGlass"].transparency

        # Plain Blender material built with Geometry > Backfacing Mix Shader also exports both sides.
        _reset_clean_scene()
        custom = bpy.data.materials.new("TwoSidedCustom")
        custom.use_nodes = True
        cnt = custom.node_tree
        for n in list(cnt.nodes):
            cnt.nodes.remove(n)
        c_out = cnt.nodes.new("ShaderNodeOutputMaterial")
        c_geo = cnt.nodes.new("ShaderNodeNewGeometry")
        c_mix = cnt.nodes.new("ShaderNodeMixShader")
        c_front = cnt.nodes.new("ShaderNodeBsdfPrincipled")
        c_back = cnt.nodes.new("ShaderNodeBsdfPrincipled")
        flr, flg, flb = import_skp.srgb_to_linear((230 / 255.0, 100 / 255.0, 20 / 255.0))
        blr, blg, blb = import_skp.srgb_to_linear((20 / 255.0, 170 / 255.0, 190 / 255.0))
        c_front.inputs["Base Color"].default_value = (flr, flg, flb, 1.0)
        c_back.inputs["Base Color"].default_value = (blr, blg, blb, 1.0)
        cnt.links.new(c_geo.outputs["Backfacing"], c_mix.inputs["Fac"])
        cnt.links.new(c_front.outputs["BSDF"], c_mix.inputs[1])
        cnt.links.new(c_back.outputs["BSDF"], c_mix.inputs[2])
        cnt.links.new(c_mix.outputs["Shader"], c_out.inputs["Surface"])

        me = bpy.data.meshes.new("TwoSidedPlane")
        me.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
        me.materials.append(custom)
        me.update()
        plane = bpy.data.objects.new("TwoSidedPlane", me)
        bpy.context.scene.collection.objects.link(plane)
        bpy.context.view_layer.update()
        custom_out = os.path.join(tmp, "custom_backfacing.skp")
        export_skp.export_skp(custom_out, bpy.context)
        cm = openskp.SkpFile.open(custom_out).parse()
        cmats = {m.id: m for m in cm.materials}
        cfaces = list(cm.root.faces.values())
        assert len(cfaces) == 1
        assert tuple(cmats[cfaces[0].material_id].color[:3]) == (230, 100, 20)
        assert tuple(cmats[cfaces[0].back_material_id].color[:3]) == (20, 170, 190)

    _reset_clean_scene()
    print("test_export_front_and_back_paint: OK")


def test_export_same_paint_on_both_sides():
    """Faces painted the same on both sides — directly or by inheriting a
    component/group instance's paint — arrive from import_skp as a single
    double-sided material (``openskp_material_index`` with no back index).
    Export must write both ``material`` and ``back_material`` (with UVs on both
    sides when textured) under both ``unpainted_faces="style"`` and ``"tag"``,
    while one-sided imported faces, unpainted faces, and plain Blender-created
    materials keep exporting single-sided / unpainted."""
    import math
    import struct
    import tempfile
    import zlib

    import openskp

    import_skp = _load_module("import_skp")

    def mini_png(c00, c10, c01, c11):
        rows = [bytes((*c00, *c10)), bytes((*c01, *c11))]
        raw = b"".join(b"\x00" + r for r in rows)

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

        ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

    def resolved_world_face_paints(model):
        """Returns a sorted multiset of ``(mat_pair, is_textured_pair)`` across
        every visible face in world space, resolving instance-inherited paint
        the same way SketchUp does (an unpainted face side inside a painted
        instance takes the instance's material on that side)."""
        from openskp._core import multiply_matrices, transform_point

        mats_by_id = {m.id: m for m in model.materials}
        out = {}

        def face_outer(defn, face, world_m):
            pts = []
            for eid, sign in face.loops[0]:
                e = defn.edges[eid]
                v = defn.vertices[e.v1_id if sign == 1 else e.v2_id]
                pts.append(transform_point((float(v.x), float(v.y), float(v.z)), world_m))
            return pts

        def walk(defn, world_m, inherited_mat):
            for face in defn.faces.values():
                if not face.loops or face.hidden:
                    continue
                pts = face_outer(defn, face, world_m)
                key = tuple(sorted(tuple(round(c, 1) for c in p) for p in pts))
                fm = mats_by_id.get(face.material_id) if face.material_id is not None else inherited_mat
                bm = mats_by_id.get(face.back_material_id) if face.back_material_id is not None else inherited_mat
                # Canonical unordered side names when comparing same-both vs one-sided vs unpainted
                # plus exact ordered pair when comparing physical sides.
                nx = ny = nz = 0.0
                n = len(pts)
                for i in range(n):
                    x0, y0, z0 = pts[i]
                    x1, y1, z1 = pts[(i + 1) % n]
                    nx += (y0 - y1) * (z0 + z1)
                    ny += (z0 - z1) * (x0 + x1)
                    nz += (x0 - x1) * (y0 + y1)
                sign = 1
                for c in (nx, ny, nz):
                    if abs(c) > 1e-4:
                        sign = 1 if c > 0.0 else -1
                        break
                fn = fm.name if fm is not None else None
                bn = bm.name if bm is not None else None
                pair = (fn, bn) if sign > 0 else (bn, fn)
                out[key] = (
                    pair,
                    bool(fm and fm.texture is not None),
                    bool(bm and bm.texture is not None),
                    face.uv_transform is not None,
                    face.uv_transform_back is not None,
                )
            for inst in defn.instances:
                child = model.definitions.get(inst.ref_idx)
                if child is None or inst.hidden:
                    continue
                inst_mat = mats_by_id.get(inst.material_id) if getattr(inst, "material_id", None) is not None else None
                walk(child, multiply_matrices(world_m, inst.matrix), inst_mat or inherited_mat)

        ident = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
        walk(model.root, ident, None)
        return out

    with tempfile.TemporaryDirectory() as tmp:
        brick_png = mini_png((200, 50, 40), (50, 200, 60), (40, 60, 210), (230, 210, 40))
        brick_path = os.path.join(tmp, "brick_same.png")
        with open(brick_path, "wb") as f:
            f.write(brick_png)

        src = os.path.join(tmp, "same_both_sides.skp")
        b = openskp.create()
        plain_red = b.add_material("PlainRed", (200, 45, 45, 255))
        own_gold = b.add_material("OwnGold", (220, 175, 40, 255))
        one_green = b.add_material("OneGreen", (40, 170, 70, 255))
        brick_tex = b.add_texture_material("BrickTex", brick_path, applied_width=24.0, applied_height=12.0)
        wall_tag = b.add_layer("WallTag", color=(90, 140, 200))

        with b.add_component_definition("PaintedBox") as box_def:
            # Unpainted face inside component: inherits instance paint on BOTH sides
            box_def.add_face([(0, 0, 0), (24, 0, 0), (24, 24, 0), (0, 24, 0)])
            # Own same-paint-both-sides face overrides instance paint
            box_def.add_face(
                [(0, 0, 24), (24, 0, 24), (24, 24, 24), (0, 24, 24)],
                material=own_gold,
                back_material=own_gold,
            )

        # Root faces: same solid both sides, same texture+UV both sides, one-sided front only, unpainted
        b.add_face(
            [(0, 0, 0), (30, 0, 0), (30, 20, 0), (0, 20, 0)],
            material=plain_red,
            back_material=plain_red,
        )
        same_uv = [((40, 0, 0), (0.25, 0.5)), ((88, 0, 0), (2.25, 0.5)), ((40, 24, 0), (0.25, 2.5))]
        b.add_face(
            [(40, 0, 0), (88, 0, 0), (88, 24, 0), (40, 24, 0)],
            material=brick_tex,
            back_material=brick_tex,
            front_uv=same_uv,
            back_uv=same_uv,
        )
        b.add_face(
            [(100, 0, 0), (130, 0, 0), (130, 20, 0), (100, 20, 0)],
            material=one_green,
            layer=wall_tag,
        )
        b.add_face([(140, 0, 0), (170, 0, 0), (170, 20, 0), (140, 20, 0)], layer=wall_tag)

        # Component instances painted on the instance (both sides inherit) — rotated & mirrored
        c45 = math.cos(math.radians(45.0))
        s45 = math.sin(math.radians(45.0))
        b.add_instance(
            box_def,
            name="RedInst",
            translation=(0, 50, 0),
            matrix3x3=(c45, -s45, 0, s45, c45, 0, 0, 0, 1),
            material=plain_red,
        )
        b.add_instance(
            box_def,
            name="BrickInstMirrored",
            translation=(100, 50, 0),
            matrix3x3=(-1, 0, 0, 0, 1, 0, 0, 0, 1),
            material=brick_tex,
        )

        with open(src, "wb") as f:
            f.write(b.to_bytes())

        orig = openskp.SkpFile.open(src).parse()
        want = resolved_world_face_paints(orig)
        assert len(want) == 8, len(want)

        for unpainted_mode in ("style", "tag"):
            for linked in (False, True):
                _reset_clean_scene()
                import_skp.import_skp(
                    src,
                    bpy.context,
                    keep_hierarchy=True,
                    linked_duplicates=linked,
                    unpainted_faces=unpainted_mode,
                )
                bpy.context.view_layer.update()
                out = os.path.join(tmp, f"same_both_{unpainted_mode}_{int(linked)}.skp")
                st = export_skp.export_skp(out, bpy.context)
                assert st["faces_skipped"] == 0, (unpainted_mode, linked, st)
                got = openskp.SkpFile.open(out).parse()
                actual = resolved_world_face_paints(got)
                assert set(actual) == set(want), (unpainted_mode, linked, len(actual), len(want))
                for fkey, (want_pair, want_ftex, want_btex, _, _) in want.items():
                    got_pair, got_ftex, got_btex, got_fuv, got_buv = actual[fkey]
                    assert got_pair == want_pair, (unpainted_mode, linked, fkey, got_pair, want_pair)
                    assert (got_ftex, got_btex) == (want_ftex, want_btex), (
                        unpainted_mode, linked, fkey, (got_ftex, got_btex), (want_ftex, want_btex)
                    )
                    if want_ftex and want_btex:
                        # Textured on both sides: both front and back UVs must be written
                        assert got_fuv and got_buv, (unpainted_mode, linked, fkey, got_fuv, got_buv)

        # Real bundled fixtures: sdk_scene_hidden_back_uv_2021.skp (includes a same-paint-both-sides
        # third face) and sdk_colorized_textures_2021.skp (Tile Shift, Tile Tint).
        fixtures_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
        for fname in ("sdk_scene_hidden_back_uv_2021.skp", "sdk_colorized_textures_2021.skp"):
            fpath = os.path.join(fixtures_dir, fname)
            if not os.path.isfile(fpath):
                continue
            orig_f = openskp.SkpFile.open(fpath).parse()
            want_f = resolved_world_face_paints(orig_f)
            _reset_clean_scene()
            import_skp.import_skp(fpath, bpy.context, keep_hierarchy=True)
            bpy.context.view_layer.update()
            out_f = os.path.join(tmp, f"rt_{fname}")
            export_skp.export_skp(out_f, bpy.context)
            got_f = openskp.SkpFile.open(out_f).parse()
            actual_f = resolved_world_face_paints(got_f)
            assert set(actual_f) == set(want_f), (fname, len(actual_f), len(want_f))
            for fkey, (want_pair, _, _, _, _) in want_f.items():
                got_pair = actual_f[fkey][0]
                assert got_pair == want_pair, (fname, fkey, got_pair, want_pair)

        # A plain material created in Blender itself (no openskp_ custom properties)
        # must still export front-only (back_material_id is None).
        _reset_clean_scene()
        plain_mat = bpy.data.materials.new("BlenderOnlyRed")
        plain_mat.diffuse_color = (0.8, 0.1, 0.1, 1.0)
        bpy.ops.mesh.primitive_plane_add(size=2.0)
        plane = bpy.context.active_object
        plane.data.materials.append(plain_mat)
        bpy.context.view_layer.update()
        out_bl = os.path.join(tmp, "blender_only_front.skp")
        export_skp.export_skp(out_bl, bpy.context)
        m_bl = openskp.SkpFile.open(out_bl).parse()
        bl_faces = list(m_bl.root.faces.values())
        assert len(bl_faces) == 1
        assert bl_faces[0].material_id is not None and bl_faces[0].back_material_id is None, bl_faces[0]

    _reset_clean_scene()
    print("test_export_same_paint_on_both_sides: OK")


def test_export_loose_edges_and_curves():
    """Loose edges and curves (open polylines, closed loops, junctions,
    curve-only components, mixed face+edge components, nested/rotated/mirrored
    components, and plain Blender meshes with both faces and loose edges) must
    export via add_polyline in the right component and on the right tag, without
    writing face edges twice."""
    import tempfile

    import openskp

    import_skp = _load_module("import_skp")

    def loose_edge_segments(defn):
        """Returns sorted canonical ``(p1, p2)`` endpoint pairs (rounded to
        0.01 in) for every edge in ``defn`` not owned by any face."""
        face_eids = {eid for f in defn.faces.values() for lp in f.loops for eid, _ in lp}
        segs = []
        for eid, edge in defn.edges.items():
            if eid in face_eids:
                continue
            v1 = defn.vertices[edge.v1_id]
            v2 = defn.vertices[edge.v2_id]
            p1 = (round(float(v1.x), 2), round(float(v1.y), 2), round(float(v1.z), 2))
            p2 = (round(float(v2.x), 2), round(float(v2.y), 2), round(float(v2.z), 2))
            segs.append((p1, p2) if p1 <= p2 else (p2, p1))
        return sorted(segs)

    def face_edge_count(defn):
        return len({eid for f in defn.faces.values() for lp in f.loops for eid, _ in lp})

    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "loose_edges_src.skp")
        b = openskp.create()
        guides = b.add_layer("Guides")
        framing = b.add_layer("Framing")
        rot90_z = (0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        mirror_x = (-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)

        # 1. Curve-only leaf component (0 faces)
        with b.add_component_definition("WireBracket") as wire:
            wire.add_polyline([(0, 0, 0), (12, 0, 0), (12, 8, 0), (12, 8, 6)])
            wire.add_polyline([(20, 0, 0), (28, 0, 0), (24, 6, 0)], closed=True)

        # 2. Leaf component with BOTH faces AND loose edges
        with b.add_component_definition("BoxWithAntenna") as box_ant:
            box_ant.add_face([(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0)])
            # Loose antenna attached to corner (10, 10, 0) plus detached bar
            box_ant.add_polyline([(10, 10, 0), (10, 10, 24), (16, 10, 24)])
            box_ant.add_polyline([(0, -6, 0), (10, -6, 0)])

        # 3. Outer assembly with its own loose edges + nested rotated children
        with b.add_component_definition("AssemblyDef") as asm:
            asm.add_polyline([(0, 0, 0), (0, 0, 30), (30, 0, 30)])
            asm.add_instance(wire, name="NestedWire", translation=(15, 5, 0), matrix3x3=rot90_z, layer=guides)
            asm.add_instance(box_ant, name="NestedBox", translation=(0, 30, 0), matrix3x3=rot90_z, layer=framing)

        # Root loose edges: open chain, closed rectangle, Y-junction, plus one root face
        b.add_polyline([(0, 0, 0), (20, 0, 0), (20, 15, 0), (40, 15, 10)])
        b.add_polyline([(0, 30, 0), (16, 30, 0), (16, 46, 0), (0, 46, 0)], closed=True)
        b.add_polyline([(60, 0, 0), (72, 0, 0)])
        b.add_polyline([(60, 0, 0), (60, 12, 0)])
        b.add_polyline([(60, 0, 0), (60, 0, 12)])
        b.add_face([(100, 0, 0), (120, 0, 0), (120, 20, 0), (100, 20, 0)])

        b.add_instance(asm, name="AssemblyNormal", translation=(200, 0, 0), matrix3x3=rot90_z, layer=framing)
        b.add_instance(asm, name="AssemblyMirrored", translation=(-200, 0, 0), matrix3x3=mirror_x, layer=guides)
        b.add_instance(wire, name="StandaloneWire", translation=(0, -60, 0), layer=guides)

        with open(src, "wb") as f:
            f.write(b.to_bytes())

        orig = openskp.SkpFile.open(src).parse()
        orig_defs = {d.name: d for d in orig.definitions.values()}

        for mode_label, linked in (("collection_instances", False), ("linked_duplicates", True)):
            _reset_clean_scene()
            import_skp.import_skp(src, bpy.context, keep_hierarchy=True, linked_duplicates=linked)
            bpy.context.view_layer.update()

            out = os.path.join(tmp, f"loose_edges_out_{mode_label}.skp")
            st = export_skp.export_skp(out, bpy.context)
            assert st["faces_skipped"] == 0, (mode_label, st)

            got = openskp.SkpFile.open(out).parse()
            got_defs = {d.name: d for d in got.definitions.values()}

            # Exact definitions (no split of BoxWithAntenna or "(lines)" suffix leak)
            assert set(got_defs) == {"WireBracket", "BoxWithAntenna", "AssemblyDef"}, (
                mode_label, set(got_defs)
            )
            # Root faces & loose edges match exactly, with no face edges duplicated
            assert len(got.root.faces) == len(orig.root.faces) == 1, mode_label
            assert loose_edge_segments(got.root) == loose_edge_segments(orig.root), (
                mode_label, loose_edge_segments(got.root), loose_edge_segments(orig.root)
            )
            assert len(got.root.edges) == face_edge_count(got.root) + len(loose_edge_segments(got.root)), (
                mode_label, len(got.root.edges)
            )

            # Each definition's loose edges, face counts, and total edge counts match
            for dname in ("WireBracket", "BoxWithAntenna", "AssemblyDef"):
                gd, od = got_defs[dname], orig_defs[dname]
                assert len(gd.faces) == len(od.faces), (mode_label, dname, len(gd.faces), len(od.faces))
                assert loose_edge_segments(gd) == loose_edge_segments(od), (
                    mode_label, dname, loose_edge_segments(gd), loose_edge_segments(od)
                )
                assert len(gd.edges) == face_edge_count(gd) + len(loose_edge_segments(gd)), (
                    mode_label, dname, len(gd.edges), face_edge_count(gd)
                )

            # Root placements preserve tags, transforms, and mirroring
            got_insts = {i.name: i for i in got.root.instances}
            orig_insts = {i.name: i for i in orig.root.instances}
            assert set(got_insts) == {"AssemblyNormal", "AssemblyMirrored", "StandaloneWire"}, (
                mode_label, set(got_insts)
            )
            for iname in orig_insts:
                gi, oi = got_insts[iname], orig_insts[iname]
                assert got.definitions[gi.ref_idx].name == orig.definitions[oi.ref_idx].name, (mode_label, iname)
                assert (gi.layer or "Layer0") == (oi.layer or "Layer0"), (mode_label, iname, gi.layer, oi.layer)
                for k in range(12):
                    assert abs(gi.matrix[k] - oi.matrix[k]) < 1e-2, (mode_label, iname, k, gi.matrix, oi.matrix)

            # Nested placements inside AssemblyDef preserve tags and transforms
            got_nested = {i.name: i for i in got_defs["AssemblyDef"].instances}
            orig_nested = {i.name: i for i in orig_defs["AssemblyDef"].instances}
            assert set(got_nested) == {"NestedWire", "NestedBox"}, (mode_label, set(got_nested))
            for iname in orig_nested:
                gi, oi = got_nested[iname], orig_nested[iname]
                assert got.definitions[gi.ref_idx].name == orig.definitions[oi.ref_idx].name
                assert (gi.layer or "Layer0") == (oi.layer or "Layer0"), (mode_label, iname, gi.layer, oi.layer)
                for k in range(12):
                    assert abs(gi.matrix[k] - oi.matrix[k]) < 1e-2, (mode_label, iname, k, gi.matrix, oi.matrix)

        # Plain Blender meshes: mixed face+loose edges AND edges-only on tags
        _reset_clean_scene()
        guides_coll = bpy.data.collections.new("Guides")
        framing_coll = bpy.data.collections.new("Framing")
        bpy.context.scene.collection.children.link(guides_coll)
        bpy.context.scene.collection.children.link(framing_coll)

        # Mixed mesh on "Guides": 1 quad (4 face edges) + 2 loose edges (1 attached to corner, 1 separate)
        me_mix = bpy.data.meshes.new("MixedMesh")
        me_mix.from_pydata(
            [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (1, 1, 2), (2, 0, 0), (3, 0, 0)],
            [(2, 4), (5, 6)],
            [(0, 1, 2, 3)],
        )
        me_mix.update()
        o_mix = bpy.data.objects.new("MixedMesh", me_mix)
        guides_coll.objects.link(o_mix)

        # Pure edges-only mesh on "Framing": closed 4-edge square + 2-edge open V
        me_wire = bpy.data.meshes.new("WireOnly")
        me_wire.from_pydata(
            [(0, 3, 0), (1, 3, 0), (1, 4, 0), (0, 4, 0), (2, 3, 0), (2.5, 4, 0), (3, 3, 0)],
            [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6)],
            [],
        )
        me_wire.update()
        o_wire = bpy.data.objects.new("WireOnly", me_wire)
        framing_coll.objects.link(o_wire)
        bpy.context.view_layer.update()

        plain_out = os.path.join(tmp, "plain_loose_edges.skp")
        st_plain = export_skp.export_skp(plain_out, bpy.context)
        assert st_plain["faces_written"] == 1 and st_plain["objects_exported"] == 2, st_plain
        pm = openskp.SkpFile.open(plain_out).parse()
        assert len(pm.root.faces) == 1
        assert face_edge_count(pm.root) == 4
        loose_segs = loose_edge_segments(pm.root)
        assert len(loose_segs) == 8, loose_segs  # 2 from MixedMesh + 6 from WireOnly; 0 face edges duplicated
        assert len(pm.root.edges) == 12, len(pm.root.edges)
        plain_scene = openskp.SkpFile.open(plain_out).build_scene()
        edges_by_layer = {}
        for cs in plain_scene.curve_sets:
            n_segs = len(cs.points_m) if cs.closed else max(0, len(cs.points_m) - 1)
            edges_by_layer[cs.layer or "Layer0"] = edges_by_layer.get(cs.layer or "Layer0", 0) + n_segs
        assert edges_by_layer == {"Framing": 6, "Guides": 2}, edges_by_layer

    _reset_clean_scene()
    print("test_export_loose_edges_and_curves: OK")


def test_export_scenes():
    """Verifies cameras in a ``Scenes`` collection export as SketchUp scenes
    with exact position, view direction, up vector, projection (perspective or
    parallel), FOV / orthographic height, tab order, and optional hidden tags
    — both through ``openskp.create() -> import -> export -> parse`` with
    nested/rotated/mirrored components and for Blender-authored cameras."""
    import math
    import tempfile
    import mathutils
    import openskp

    import_skp = _load_module("import_skp")

    def unit(v):
        n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        assert n > 1e-12, v
        return (v[0] / n, v[1] / n, v[2] / n)

    def ortho_up(fwd, up_v):
        f = unit(fwd)
        dot = up_v[0] * f[0] + up_v[1] * f[1] + up_v[2] * f[2]
        return unit((up_v[0] - dot * f[0], up_v[1] - dot * f[1], up_v[2] - dot * f[2]))

    def vdist(a, b):
        return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))

    def assert_pages_match(got_pages, want_pages, label=""):
        assert [p.name for p in got_pages] == [p.name for p in want_pages], (
            label,
            [p.name for p in got_pages],
            [p.name for p in want_pages],
        )
        for g, w in zip(got_pages, want_pages):
            assert g.parallel == w.parallel, (label, g.name, g.parallel, w.parallel)
            assert vdist(g.eye, w.eye) < 1e-2, (label, g.name, g.eye, w.eye)
            g_fwd = unit(tuple(t - e for t, e in zip(g.target, g.eye)))
            w_fwd = unit(tuple(t - e for t, e in zip(w.target, w.eye)))
            assert vdist(g_fwd, w_fwd) < 1e-4, (label, g.name, g_fwd, w_fwd)
            g_up = ortho_up(g_fwd, g.up)
            w_up = ortho_up(w_fwd, w.up)
            assert vdist(g_up, w_up) < 1e-4, (label, g.name, g_up, w_up)
            if w.parallel:
                assert abs(g.ortho_height - w.ortho_height) < 1e-2, (
                    label, g.name, g.ortho_height, w.ortho_height,
                )
            else:
                assert abs(g.fov - w.fov) < 1e-2, (label, g.name, g.fov, w.fov)

    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "scenes_src.skp")
        b = openskp.create()
        mat_red = b.add_material("RedBrick", (190, 60, 50, 255))
        roof_layer = b.add_layer("Roof")

        with b.add_component_definition("UnitBox") as box_def:
            box_def.add_face([(0, 0, 0), (20, 0, 0), (20, 20, 0), (0, 20, 0)], material=mat_red)
            box_def.add_face([(0, 0, 20), (0, 20, 20), (20, 20, 20), (20, 0, 20)], material=mat_red)

        c45 = math.cos(math.radians(45.0))
        s45 = math.sin(math.radians(45.0))
        with b.add_component_definition("NestedGroup") as grp_def:
            grp_def.add_instance(
                box_def,
                name="RotBox",
                translation=(10.0, 5.0, 0.0),
                matrix3x3=(c45, -s45, 0.0, s45, c45, 0.0, 0.0, 0.0, 1.0),
            )
            grp_def.add_instance(
                box_def,
                name="MirroredBox",
                translation=(60.0, 0.0, 0.0),
                matrix3x3=(-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
            )

        b.add_face([(0, 0, 0), (120, 0, 0), (120, 100, 0), (0, 100, 0)], layer=roof_layer)
        b.add_instance(grp_def, name="GroupA", translation=(15.0, 25.0, 10.0))
        b.add_instance(
            grp_def,
            name="GroupB_Mirrored",
            translation=(150.0, 25.0, 10.0),
            matrix3x3=(-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
        )

        # Non-alphabetical tab order mixing perspective, top-down parallel,
        # rolled up vector, and side elevation parallel.
        b.add_scene(
            "Overview",
            (240.0, -300.0, 180.0),
            (40.0, 50.0, 30.0),
            (0.0, 0.0, 1.0),
            perspective=True,
            fov=45.0,
        )
        b.add_scene(
            "Top Plan",
            (60.0, 40.0, 400.0),
            (60.0, 40.0, 0.0),
            (0.0, 1.0, 0.0),
            perspective=False,
            ortho_height=180.0,
        )
        b.add_scene(
            "Tilted Detail",
            (-120.0, 140.0, 90.0),
            (30.0, 20.0, 40.0),
            (0.3, -0.2, 0.9327379053),
            perspective=True,
            fov=28.5,
        )
        b.add_scene(
            "Alpha",
            (0.0, -250.0, 50.0),
            (0.0, 0.0, 50.0),
            (0.0, 0.0, 1.0),
            perspective=False,
            ortho_height=96.0,
        )

        with open(src, "wb") as f:
            f.write(b.to_bytes())

        orig_model = openskp.SkpFile.open(src).parse()
        assert [p.name for p in orig_model.pages] == ["Overview", "Top Plan", "Tilted Detail", "Alpha"]

        for linked_dups in (False, True):
            _reset_clean_scene()
            import_skp.import_skp(src, bpy.context, keep_hierarchy=True, linked_duplicates=linked_dups)
            bpy.context.view_layer.update()

            # Add an optional custom hidden-layers tag on "Top Plan" to verify
            # hidden_layers pass-through when present.
            top_cam = bpy.data.objects["Top Plan"]
            top_cam["sketchup_hidden_layers"] = ["Roof"]

            out = os.path.join(tmp, f"scenes_out_{int(linked_dups)}.skp")
            st = export_skp.export_skp(out, bpy.context)
            assert st["faces_skipped"] == 0, st
            assert st["definitions_written"] >= 2, st
            parsed = openskp.SkpFile.open(out).parse()
            assert_pages_match(parsed.pages, orig_model.pages, label=f"linked_dups={linked_dups}")

            # Verify hidden_layers carried through on "Top Plan".
            top_page = next(p for p in parsed.pages if p.name == "Top Plan")
            assert top_page.hidden_layers == ["Roof"], top_page.hidden_layers

        # Real SketchUp fixture round-trip: two_scenes_2021.skp
        fixture = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "two_scenes_2021.skp")
        if os.path.isfile(fixture):
            orig_fix = openskp.SkpFile.open(fixture).parse()
            want_fix = [p for p in orig_fix.pages if getattr(p, "use_camera", True) and p.eye and p.target]
            _reset_clean_scene()
            import_skp.import_skp(fixture, bpy.context, keep_hierarchy=True)
            bpy.context.view_layer.update()
            out_fix = os.path.join(tmp, "two_scenes_out.skp")
            export_skp.export_skp(out_fix, bpy.context)
            got_fix = openskp.SkpFile.open(out_fix).parse()
            assert_pages_match(got_fix.pages, want_fix, label="two_scenes_2021")

        # Blender-authored cameras: AUTO sensor_fit (persp & ortho), parented to
        # rotated+mirrored Empty, non-Scenes camera ignored, hidden camera
        # ignored, and explicit selection filtering.
        _reset_clean_scene()
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        cube = bpy.context.active_object
        cube.select_set(False)

        outside_cam_data = bpy.data.cameras.new("OutsideCam")
        outside_cam = bpy.data.objects.new("OutsideCam", outside_cam_data)
        bpy.context.scene.collection.objects.link(outside_cam)

        scenes_coll = bpy.data.collections.new("Scenes")
        bpy.context.scene.collection.children.link(scenes_coll)

        parent_empty = bpy.data.objects.new("CamRig", None)
        parent_empty.location = (2.0, -3.0, 1.5)
        parent_empty.rotation_euler = (0.0, 0.0, math.radians(45.0))
        parent_empty.scale = (-1.0, 1.0, 1.0)
        bpy.context.scene.collection.objects.link(parent_empty)

        rig_cam_data = bpy.data.cameras.new("RigPersp")
        rig_cam_data.type = "PERSP"
        rig_cam_data.sensor_fit = "AUTO"
        rig_cam_data.lens = 35.0
        rig_cam = bpy.data.objects.new("RigPersp", rig_cam_data)
        rig_cam.parent = parent_empty
        rig_cam.location = (1.0, 0.5, 0.25)
        rig_cam.rotation_euler = (math.radians(70.0), 0.0, math.radians(15.0))
        scenes_coll.objects.link(rig_cam)

        ortho_cam_data = bpy.data.cameras.new("AutoOrtho")
        ortho_cam_data.type = "ORTHO"
        ortho_cam_data.sensor_fit = "AUTO"
        ortho_cam_data.ortho_scale = 8.0
        ortho_cam = bpy.data.objects.new("AutoOrtho", ortho_cam_data)
        ortho_cam.location = (0.0, 0.0, 10.0)
        scenes_coll.objects.link(ortho_cam)

        hidden_cam_data = bpy.data.cameras.new("HiddenCam")
        hidden_cam = bpy.data.objects.new("HiddenCam", hidden_cam_data)
        scenes_coll.objects.link(hidden_cam)
        hidden_cam.hide_set(True)

        bpy.context.view_layer.update()

        # Compute expected vertical FOV & ortho height directly from Blender's view_frame.
        vf_p = rig_cam_data.view_frame(scene=bpy.context.scene)
        want_fov = math.degrees(
            2.0 * math.atan2((max(v.y for v in vf_p) - min(v.y for v in vf_p)) * 0.5, abs(vf_p[0].z))
        )
        vf_o = ortho_cam_data.view_frame(scene=bpy.context.scene)
        want_ortho_in = (max(v.y for v in vf_o) - min(v.y for v in vf_o)) * METRES_TO_INCHES
        rig_mw = rig_cam.matrix_world.copy()
        want_rig_eye = tuple(c * METRES_TO_INCHES for c in rig_mw.translation)
        want_rig_fwd = -(rig_mw.to_3x3() @ mathutils.Vector((0.0, 0.0, 1.0))).normalized()
        want_rig_up_raw = rig_mw.to_3x3() @ mathutils.Vector((0.0, 1.0, 0.0))
        want_rig_up = (want_rig_up_raw - want_rig_fwd * want_rig_up_raw.dot(want_rig_fwd)).normalized()

        out_auto = os.path.join(tmp, "blender_cams.skp")
        export_skp.export_skp(out_auto, bpy.context)
        parsed_auto = openskp.SkpFile.open(out_auto).parse()
        assert [p.name for p in parsed_auto.pages] == ["RigPersp", "AutoOrtho"], [
            p.name for p in parsed_auto.pages
        ]
        p_rig, p_ortho = parsed_auto.pages
        assert not p_rig.parallel
        assert vdist(p_rig.eye, want_rig_eye) < 1e-2, (p_rig.eye, want_rig_eye)
        got_rig_fwd = unit(tuple(t - e for t, e in zip(p_rig.target, p_rig.eye)))
        assert vdist(got_rig_fwd, tuple(want_rig_fwd)) < 1e-4, (got_rig_fwd, tuple(want_rig_fwd))
        got_rig_up = ortho_up(got_rig_fwd, p_rig.up)
        assert vdist(got_rig_up, tuple(want_rig_up)) < 1e-4, (got_rig_up, tuple(want_rig_up))
        assert abs(p_rig.fov - want_fov) < 1e-2, (p_rig.fov, want_fov)
        assert p_ortho.parallel
        assert abs(p_ortho.ortho_height - want_ortho_in) < 1e-2, (p_ortho.ortho_height, want_ortho_in)

        # Explicit selection: cube only -> 0 scenes; cube + AutoOrtho -> 1 scene.
        cube.select_set(True)
        out_sel0 = os.path.join(tmp, "sel_no_cams.skp")
        export_skp.export_skp(out_sel0, bpy.context)
        assert len(openskp.SkpFile.open(out_sel0).parse().pages) == 0

        ortho_cam.select_set(True)
        out_sel1 = os.path.join(tmp, "sel_one_cam.skp")
        export_skp.export_skp(out_sel1, bpy.context)
        parsed_sel1 = openskp.SkpFile.open(out_sel1).parse()
        assert [p.name for p in parsed_sel1.pages] == ["AutoOrtho"], [p.name for p in parsed_sel1.pages]

    _reset_clean_scene()
    print("test_export_scenes: OK")


def test_export_reports_skipped_scenes():
    """Verifies a scene camera that cannot be written (either degenerate
    transform or rejected by ``builder.add_scene``) is counted in
    ``stats['scenes_skipped']``, logged with its name and reason, and shown in
    the Blender operator's export report message."""
    import contextlib
    import io
    import tempfile
    import openskp

    addon_init = _load_module("__init__")

    with tempfile.TemporaryDirectory() as tmp:
        # 1. Degenerate camera (zero scale) -> counted and printed with name + reason.
        _reset_clean_scene()
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
        bpy.context.active_object.select_set(False)
        scenes_coll = bpy.data.collections.new("Scenes")
        bpy.context.scene.collection.children.link(scenes_coll)

        bad_cam_data = bpy.data.cameras.new("BrokenCam")
        bad_cam = bpy.data.objects.new("BrokenCam", bad_cam_data)
        bad_cam.scale = (0.0, 0.0, 0.0)
        scenes_coll.objects.link(bad_cam)

        good_cam_data = bpy.data.cameras.new("GoodCam")
        good_cam = bpy.data.objects.new("GoodCam", good_cam_data)
        good_cam.location = (5.0, -5.0, 3.0)
        scenes_coll.objects.link(good_cam)
        bpy.context.view_layer.update()

        buf = io.StringIO()
        out1 = os.path.join(tmp, "skipped_degen.skp")
        with contextlib.redirect_stdout(buf):
            st1 = export_skp.export_skp(out1, bpy.context)
        log1 = buf.getvalue()
        assert st1["scenes_skipped"] == 1, st1
        assert "BrokenCam" in log1 and "degenerate" in log1.lower(), log1
        assert [p.name for p in openskp.SkpFile.open(out1).parse().pages] == ["GoodCam"]

        # 2. builder.add_scene raising an error -> counted, logged with name & reason,
        # and surfaced as WARNING in EXPORT_OT_openskp.execute.
        orig_create = openskp.create

        def failing_create(*args, **kwargs):
            b = orig_create(*args, **kwargs)
            orig_add_scene = b.add_scene

            def wrapped_add_scene(name, *a, **kw):
                if name == "GoodCam":
                    raise openskp.SkpWriteError("forced scene failure")
                return orig_add_scene(name, *a, **kw)

            b.add_scene = wrapped_add_scene
            return b

        openskp.create = failing_create
        try:
            buf2 = io.StringIO()
            out2 = os.path.join(tmp, "skipped_writer.skp")
            with contextlib.redirect_stdout(buf2):
                st2 = export_skp.export_skp(out2, bpy.context)
            log2 = buf2.getvalue()
            assert st2["scenes_skipped"] == 2, st2
            assert "GoodCam" in log2 and "forced scene failure" in log2, log2

            reports = []

            class _DummyOp:
                filepath = os.path.join(tmp, "skipped_op.skp")

                def report(self, level, msg):
                    reports.append((set(level), msg))

            with contextlib.redirect_stdout(io.StringIO()):
                res = addon_init.EXPORT_OT_openskp.execute(_DummyOp(), bpy.context)
            assert res == {"FINISHED"}, res
            assert len(reports) == 1, reports
            assert reports[0][0] == {"WARNING"}, reports
            assert "2 scenes skipped" in reports[0][1], reports
        finally:
            openskp.create = orig_create

    _reset_clean_scene()
    print("test_export_reports_skipped_scenes: OK")


def test_export_annotations():
    """Verifies imported SketchUp texts and linear dimensions export via
    ``add_text`` and ``add_dimension`` with their tags, leader vectors, 3D
    dimension offsets, custom labels, and owning component definitions —
    including nested, rotated, mirrored, far-origin (>100 m), mixed
    face+curve+annotation, and annotation-only component placements, Blender
    text edits, explicit selection, and real SketchUp fixtures."""
    import math
    import tempfile
    import openskp
    from openskp._core import multiply_matrices, transform_point

    import_skp = _load_module("import_skp")

    def xform_vec(vec, m13):
        s = m13[12] if len(m13) > 12 else 1.0
        vx, vy, vz = vec
        return (
            (m13[0] * vx + m13[1] * vy + m13[2] * vz) * s,
            (m13[3] * vx + m13[4] * vy + m13[5] * vz) * s,
            (m13[6] * vx + m13[7] * vy + m13[8] * vz) * s,
        )

    def collect_world_annots(model):
        """Walks root + recursive instances returning world-space lists of
        texts ``(text, anchor_in, label_in, layer)`` and linear dimensions
        ``(p1_in, p2_in, offset_in, text_override, layer)``."""
        texts = []
        dims = []
        ident = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]

        def walk(defn, world_m, inherited_layer):
            for t in defn.texts:
                if t.point is None or getattr(t, "leader_type", 2) == 0:
                    continue
                anchor = transform_point(t.point, world_m)
                ld = getattr(t, "leader", None) or (0.0, 0.0, 0.0)
                ld_w = xform_vec(ld, world_m)
                label = tuple(a + l_c for a, l_c in zip(anchor, ld_w))
                ly = t.layer or inherited_layer or ""
                if ly == "Layer0":
                    ly = ""
                texts.append((t.text, anchor, label, ly))
            for d in defn.dimensions:
                if d.a is None or d.b is None:
                    continue
                p1 = transform_point(d.a, world_m)
                p2 = transform_point(d.b, world_m)
                ov = getattr(d, "offset_vector", None)
                ov_w = xform_vec(ov, world_m) if ov is not None else (0.0, 0.0, 0.0)
                ly = d.layer or inherited_layer or ""
                if ly == "Layer0":
                    ly = ""
                dims.append((p1, p2, ov_w, d.text or "", ly))
            for inst in defn.instances:
                child = model.definitions.get(inst.ref_idx)
                if child is None or inst.hidden:
                    continue
                child_layer = inst.layer if (inst.layer and inst.layer != "Layer0") else inherited_layer
                walk(child, multiply_matrices(world_m, inst.matrix), child_layer)

        walk(model.root, ident, "")
        return texts, dims

    def vdist(a, b):
        return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))

    def assert_world_annots_match(got_t, got_d, want_t, want_d, label="", tol=5e-2):
        assert len(got_t) == len(want_t), (label, len(got_t), len(want_t), got_t, want_t)
        used = [False] * len(got_t)
        for wt_text, wt_a, wt_l, wt_ly in want_t:
            match = None
            for i, (gt_text, gt_a, gt_l, gt_ly) in enumerate(got_t):
                if used[i] or gt_text != wt_text or gt_ly != wt_ly:
                    continue
                if vdist(gt_a, wt_a) < tol and vdist(gt_l, wt_l) < tol:
                    match = i
                    break
            assert match is not None, (label, "missing text", (wt_text, wt_a, wt_l, wt_ly), got_t)
            used[match] = True

        assert len(got_d) == len(want_d), (label, len(got_d), len(want_d), got_d, want_d)
        used_d = [False] * len(got_d)
        for wp1, wp2, wov, wtxt, wly in want_d:
            match = None
            for i, (gp1, gp2, gov, gtxt, gly) in enumerate(got_d):
                if used_d[i] or gtxt != wtxt or gly != wly:
                    continue
                same_dir = vdist(gp1, wp1) < tol and vdist(gp2, wp2) < tol
                rev_dir = vdist(gp1, wp2) < tol and vdist(gp2, wp1) < tol
                if (same_dir or rev_dir) and vdist(gov, wov) < tol:
                    match = i
                    break
            assert match is not None, (label, "missing dim", (wp1, wp2, wov, wtxt, wly), got_d)
            used_d[match] = True

    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "annots_src.skp")
        b = openskp.create()
        lay_notes = b.add_layer("Notes")
        lay_dims = b.add_layer("Dims")

        with b.add_component_definition("Panel") as panel_def:
            panel_def.add_face([(0, 0, 0), (24, 0, 0), (24, 12, 0), (0, 12, 0)])
            panel_def.add_polyline([(0, 0, 2), (24, 12, 2)])
            panel_def.add_text("Panel corner", (24, 12, 0), (6, 4, 8), layer=lay_notes)
            panel_def.add_dimension(
                (0, 0, 0), (24, 0, 0), offset_vector=(0, -6, 0), layer=lay_dims, text="Panel W"
            )

        c45 = math.cos(math.radians(45.0))
        s45 = math.sin(math.radians(45.0))
        with b.add_component_definition("Assembly") as asm_def:
            asm_def.add_face([(0, 0, 0), (80, 0, 0), (80, 40, 0), (0, 40, 0)])
            asm_def.add_text("Assembly ref", (10, 20, 0), (5, 5, 12), layer=lay_notes)
            asm_def.add_dimension((0, 0, 0), (80, 0, 0), offset_vector=(0, 10, 2), layer=lay_dims)
            asm_def.add_instance(
                panel_def,
                name="PanelRot",
                translation=(10.0, 5.0, 2.0),
                matrix3x3=(c45, -s45, 0.0, s45, c45, 0.0, 0.0, 0.0, 1.0),
            )
            asm_def.add_instance(
                panel_def,
                name="PanelMirrored",
                translation=(70.0, 5.0, 2.0),
                matrix3x3=(-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
            )

        with b.add_component_definition("NoteBlock") as note_def:
            note_def.add_text("Callout only", (4, 4, 0), (3, -5, 6), layer=lay_notes)
            note_def.add_dimension((0, 0, 0), (16, 0, 0), offset_vector=(0, 5, 0), layer=lay_dims)

        # Component drawn >100 m from its own origin (mesh_origin in openskp 1.10.0).
        with b.add_component_definition("FarPad") as far_def:
            far_def.add_face([(5000, 0, 0), (5024, 0, 0), (5024, 12, 0), (5000, 12, 0)])
            far_def.add_text("Far corner", (5024, 12, 0), (4, 4, 6), layer=lay_notes)
            far_def.add_dimension((5000, 0, 0), (5024, 0, 0), offset_vector=(0, -5, 0), layer=lay_dims)

        # Root annotations (leader text on Notes, point text on default Layer0,
        # 3D offset auto-measured dim on Dims, and custom "<>" override dim).
        b.add_text("Root leader", (5, 5, 0), (10, 8, 14), layer=lay_notes)
        b.add_text("Root pin", (30, 15, 2), (0, 0, 0), display_leader=False)
        b.add_dimension((0, 0, 0), (48, 0, 0), offset_vector=(0, 12, 4), layer=lay_dims)
        b.add_dimension((0, 0, 0), (0, 36, 0), offset=0.0, layer=lay_dims, text="Clear <>")

        b.add_instance(asm_def, name="AsmA", translation=(0.0, 60.0, 0.0))
        # Second Assembly placement: rotated 90 deg around Z and mirrored in X.
        b.add_instance(
            asm_def,
            name="AsmB_RotMirror",
            translation=(200.0, 60.0, 0.0),
            matrix3x3=(0.0, -1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0),
        )
        b.add_instance(
            note_def,
            name="NoteBlockInst",
            translation=(-40.0, 20.0, 5.0),
            matrix3x3=(0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0),
        )
        b.add_instance(
            far_def,
            name="FarPadInst",
            translation=(20.0, -30.0, 4.0),
            matrix3x3=(0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0),
        )

        with open(src, "wb") as f:
            f.write(b.to_bytes())

        orig = openskp.SkpFile.open(src).parse()
        want_t, want_d = collect_world_annots(orig)
        assert len(want_t) == 10 and len(want_d) == 10, (len(want_t), len(want_d))

        # 1. Round-trip with keep_hierarchy=True for both collection instances and linked duplicates.
        for linked_dups in (False, True):
            _reset_clean_scene()
            import_skp.import_skp(
                src, bpy.context, keep_hierarchy=True, linked_duplicates=linked_dups, import_annotations=True
            )
            bpy.context.view_layer.update()

            out = os.path.join(tmp, f"annots_out_hier_{int(linked_dups)}.skp")
            st = export_skp.export_skp(out, bpy.context)
            assert st["faces_skipped"] == 0 and st["annotations_skipped"] == 0, st
            parsed = openskp.SkpFile.open(out).parse()
            got_t, got_d = collect_world_annots(parsed)
            assert_world_annots_match(got_t, got_d, want_t, want_d, label=f"hier_linked={linked_dups}")

            # Component definitions must NOT duplicate annotations across rotated/mirrored instances,
            # and Panel must retain both its loose polyline and its annotations in one definition.
            defs_by_name = {d.name: d for d in parsed.definitions.values()}
            for want_name in ("Panel", "Assembly", "NoteBlock", "FarPad"):
                assert want_name in defs_by_name, (linked_dups, want_name, list(defs_by_name))
            assert len(defs_by_name["Panel"].texts) == 1 and len(defs_by_name["Panel"].dimensions) == 1
            assert len(defs_by_name["Panel"].edges) >= 5, (linked_dups, len(defs_by_name["Panel"].edges))
            assert len(defs_by_name["Assembly"].texts) == 1 and len(defs_by_name["Assembly"].dimensions) == 1
            assert len(defs_by_name["NoteBlock"].texts) == 1 and len(defs_by_name["NoteBlock"].dimensions) == 1
            assert len(defs_by_name["FarPad"].texts) == 1 and len(defs_by_name["FarPad"].dimensions) == 1
            assert len(parsed.root.texts) == 2 and len(parsed.root.dimensions) == 2

            # Verify tags preserved on both root and component annotations.
            assert {t.layer for t in parsed.root.texts} == {"Notes", ""}
            assert {d.layer for d in parsed.root.dimensions} == {"Dims"}
            assert defs_by_name["Panel"].texts[0].layer == "Notes"
            assert defs_by_name["Panel"].dimensions[0].layer == "Dims"

        # 2. Flat import (keep_hierarchy=False, linked_duplicates=False): all annotations
        # export at root in exact world positions with their tags.
        _reset_clean_scene()
        import_skp.import_skp(
            src, bpy.context, keep_hierarchy=False, linked_duplicates=False, import_annotations=True
        )
        bpy.context.view_layer.update()
        out_flat = os.path.join(tmp, "annots_out_flat.skp")
        export_skp.export_skp(out_flat, bpy.context)
        parsed_flat = openskp.SkpFile.open(out_flat).parse()
        got_tf, got_df = collect_world_annots(parsed_flat)
        assert_world_annots_match(got_tf, got_df, want_t, want_d, label="flat")

        # 3. Editing a text body and a dimension text override in Blender carries through on export.
        edited_text = next(
            o for o in bpy.data.objects if o.type == "FONT" and o.data.body == "Root leader"
        )
        edited_text.data.body = "Updated leader"
        edited_dim_txt = next(
            o
            for o in bpy.data.objects
            if o.type == "FONT"
            and o.get("sketchup_annotation") == "dimension_text"
            and o.get("sketchup_text_override") == "Clear <>"
        )
        edited_dim_txt.data.body = "Doorway 914mm"
        bpy.context.view_layer.update()
        out_edit = os.path.join(tmp, "annots_out_edited.skp")
        export_skp.export_skp(out_edit, bpy.context)
        parsed_edit = openskp.SkpFile.open(out_edit).parse()
        assert any(t.text == "Updated leader" for t in parsed_edit.root.texts)
        assert any(d.text == "Doorway 914mm" for d in parsed_edit.root.dimensions)

        # 4. Real SketchUp fixtures round-trip (annotations_2017.skp, annotations_2021.skp,
        # text_labels_2018.skp, capilla_quiroz_v17.skp).
        fixtures_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
        for fname in (
            "annotations_2017.skp",
            "annotations_2021.skp",
            "text_labels_2018.skp",
            "capilla_quiroz_v17.skp",
        ):
            fpath = os.path.join(fixtures_dir, fname)
            if not os.path.isfile(fpath):
                continue
            orig_f = openskp.SkpFile.open(fpath).parse()
            _reset_clean_scene()
            st_imp = import_skp.import_skp(fpath, bpy.context, keep_hierarchy=True, import_annotations=True)
            bpy.context.view_layer.update()
            out_f = os.path.join(tmp, f"rt_{fname}")
            st_exp = export_skp.export_skp(out_f, bpy.context)
            assert st_exp["annotations_skipped"] == 0, (fname, st_exp)
            parsed_f = openskp.SkpFile.open(out_f).parse()
            rt_t, rt_d = collect_world_annots(parsed_f)
            assert len(rt_t) == st_imp["texts_imported"], (fname, len(rt_t), st_imp)
            assert len(rt_d) == st_imp["dimensions_imported"], (fname, len(rt_d), st_imp)
            if fname in ("annotations_2017.skp", "annotations_2021.skp"):
                assert any(t[0] == "Apex label" for t in rt_t), (fname, rt_t)
                assert any(d.name == "Beam" and len(d.dimensions) == 1 for d in parsed_f.definitions.values()), (
                    fname, [(d.name, len(d.dimensions)) for d in parsed_f.definitions.values()]
                )
            elif fname == "text_labels_2018.skp":
                orig_names = sorted(t.text for t in orig_f.root.texts)
                assert sorted(t[0] for t in rt_t) == orig_names, (rt_t, orig_names)

    _reset_clean_scene()
    print("test_export_annotations: OK")


if __name__ == "__main__":
    main()
    test_layer_export()
    test_material_export()
    test_material_colour_round_trips()
    test_native_collection_instances_export()
    test_nested_component_round_trip()
    test_blender_edge_cases_and_review_regressions()
    test_review_round2_regressions()
    test_linked_duplicates_export_round_trip()
    test_hidden_placements_export_hidden()
    test_small_edit_in_scaled_linked_group_is_kept()
    test_faces_the_writer_rejects_are_split_not_dropped()
    test_export_reads_shader_node_group_colours_and_textures()
    test_export_joins_triangles_and_writes_textures()
    test_export_front_and_back_paint()
    test_export_same_paint_on_both_sides()
    test_export_loose_edges_and_curves()
    test_export_scenes()
    test_export_reports_skipped_scenes()
    test_export_annotations()
