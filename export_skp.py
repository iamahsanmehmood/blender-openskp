"""Blender exporter for native SketchUp (.skp) files, built on OpenSKP.

Exports selected objects (or every visible object when nothing exportable is
selected) to a new ``.skp`` file:

- **Collection instances as SketchUp components (#28)**: each instanced
  ``Collection`` (including child collections, ``instance_offset``, and parented
  objects inside the collection) and each ``keep_hierarchy`` imported
  group/component ``Empty`` tree is written once in bottom-up order via
  ``add_component_definition``, and each placement ``Empty`` is written via
  ``add_instance`` carrying its 4x4 transform (position, rotation, non-uniform
  scale and mirroring) and SketchUp tag (Collection membership).
- **Plain mesh objects as loose root geometry**: standalone ``MESH`` objects
  (including meshes parented under ordinary Blender ``Empty``s, armatures, or
  other meshes, and visible collections that are also instanced) keep the flat
  root-face export, applying active mesh modifiers, preserving planar n-gons
  (triangulating only genuinely non-planar polygons), per-face solid material
  colors/opacity, and per-object layer/tag assignment.
"""
from __future__ import annotations

import math
import os
import re
import struct
import zlib
from collections import namedtuple

import bpy
import mathutils

# 1 inch = 0.0254 m exactly - SketchUp's native unit is inches, Blender's is metres.
METRES_TO_INCHES = 1.0 / 0.0254
INCHES_TO_METRES = 0.0254

# Relative-to-polygon-size tolerance for the planarity check - a vertex's
# distance from the polygon's own best-fit plane, divided by the polygon's
# longest edge, has to clear this before the face is triangulated instead
# of exported whole.
_PLANARITY_TOLERANCE = 1e-4

# Matches import_skp.py's glTF Y-up -> Blender Z-up conversion. Source meshes
# inside "<model> (source geometry)" have vertices in glTF Y-up metres while
# their placement Empties post-multiply _YUP_TO_ZUP into matrix_world; applying
# _YUP_TO_ZUP to source mesh vertices and _ZUP_TO_YUP on the right of placement
# matrices recovers SketchUp's local Z-up definition coordinates and transforms.
_YUP_TO_ZUP = mathutils.Matrix(
    (
        (1.0, 0.0, 0.0, 0.0),
        (0.0, 0.0, -1.0, 0.0),
        (0.0, 1.0, 0.0, 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )
)
_ZUP_TO_YUP = _YUP_TO_ZUP.transposed()

_UNPAINTED_SLOT_RE = re.compile(r"^openskp_material_\d+(?:\.\d{3,})?$")
_BLENDER_DUP_SUFFIX_RE = re.compile(r"^(.*)\.(\d{3,})$")


def _is_source_geom_name(name: str) -> bool:
    return re.sub(r"\.\d{3,}$", "", name).endswith("(source geometry)")


def _is_lines_name(name: str) -> bool:
    return re.sub(r"\.\d{3,}$", "", name).endswith(" (lines)")


def _strip_lines_suffix(name: str) -> str:
    if name.endswith(" (lines)"):
        return name[: -len(" (lines)")]
    return name


def _strip_blender_dup_suffix(name: str, existing_names) -> str:
    """Strips a trailing ``.001``..``.999``..``.1000+`` suffix only when the
    base name already exists in ``existing_names`` (meaning Blender
    auto-numbered a duplicate datablock), keeping real user names such as
    ``Cabinet.600``."""
    m = _BLENDER_DUP_SUFFIX_RE.match(name)
    if m and m.group(1) and m.group(1) in existing_names:
        return m.group(1)
    return name


def _world_point(mw, co):
    p = mw @ co
    return (p.x * METRES_TO_INCHES, p.y * METRES_TO_INCHES, p.z * METRES_TO_INCHES)


def _polygon_area_sq(pts) -> float:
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
    return 0.25 * (cx * cx + cy * cy + cz * cz)


def _writer_plane_check(pts) -> str:
    """How openskp's writer will take ``pts`` as one face: ``"ok"``,
    ``"warped"`` (rejected as not coplanar) or ``"degenerate"`` (no plane).

    Same plane fit (Newell) and tolerance (1e-6 of the face's span) as the
    writer's own check, so the verdict matches it exactly. That tolerance is
    much tighter than ``_is_planar``'s: far from the origin, Blender's float32
    coordinates alone put a flat quad that far off its plane (#45)."""
    n = len(pts)
    nx = ny = nz = 0.0
    for i in range(n):
        x0, y0, z0 = pts[i]
        x1, y1, z1 = pts[(i + 1) % n]
        nx += (y0 - y1) * (z0 + z1)
        ny += (z0 - z1) * (x0 + x1)
        nz += (x0 - x1) * (y0 + y1)
    length = (nx * nx + ny * ny + nz * nz) ** 0.5
    if length < 1e-9:
        return "degenerate"
    if n <= 3:
        return "ok"
    nx, ny, nz = nx / length, ny / length, nz / length
    cx = sum(p[0] for p in pts) / n
    cy = sum(p[1] for p in pts) / n
    cz = sum(p[2] for p in pts) / n
    d = nx * cx + ny * cy + nz * cz
    span = max(max(p[i] for p in pts) - min(p[i] for p in pts) for i in range(3))
    tol = max(span, 1.0) * 1e-6
    for p in pts:
        if abs(nx * p[0] + ny * p[1] + nz * p[2] - d) > tol:
            return "warped"
    return "ok"


def _writable_pieces(pts, tris):
    """Corner index lists into ``pts``: ``[all of them]`` when the writer
    takes ``pts`` as one face. Otherwise the polygon's own Blender triangles
    (``tris``: index triples into ``pts``), so a face the writer rejects is
    split instead of lost (#45)."""
    check = _writer_plane_check(pts)
    if check == "ok":
        return [list(range(len(pts)))]
    if check == "degenerate" or not tris:
        return []
    pieces = []
    for a, b, c in tris:
        if _writer_plane_check([pts[a], pts[b], pts[c]]) == "ok":
            pieces.append([a, b, c])
    return pieces


class _SkpFace(list):
    """One face for the writer: its outer loop (points in inches), plus the
    ``holes`` cut out of it and its texture pins ``uv`` / ``back_uv`` (the
    writer's ``front_uv`` / ``back_uv``, or ``None``). ``parts`` are the faces
    it was merged from, written instead if the writer refuses the merged face."""

    __slots__ = ("holes", "uv", "back_uv", "parts")

    def __init__(self, pts, holes=(), uv=None, back_uv=None, parts=()):
        super().__init__(pts)
        self.holes = holes
        self.uv = uv
        self.back_uv = back_uv
        self.parts = parts


# One side (front or back) of a face's SketchUp material: dedup key, SketchUp
# material name, sRGB 0..255 colour, opacity (None when opaque), and optional
# Blender image name when textured.
_SideSpec = namedtuple("_SideSpec", ("key", "name", "rgba", "opacity", "image_name"))

# Both sides of a face's SketchUp paint: each side is a _SideSpec or None
# (unpainted).
_FaceSpec = namedtuple("_FaceSpec", ("front", "back"))


def _spec_identity(spec):
    if spec is None:
        return None
    return (
        spec.front.key if spec.front is not None else None,
        spec.back.key if spec.back is not None else None,
    )


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _uv_pins(pts, uvs):
    """Three ``(point, (u, v))`` pins that fix ``pts``'s texture mapping
    (``uvs``: one per corner, in tiles), or ``None`` when there are no UVs or
    they don't span an area. Picks the corners that make the largest
    triangle, so the fit is as well-conditioned as the face allows."""
    if uvs is None or len(uvs) != len(pts) or len(pts) < 3:
        return None
    n = len(pts)
    a = 0
    b = max(range(n), key=lambda i: _dot(_sub(pts[i], pts[a]), _sub(pts[i], pts[a])))
    ab = _sub(pts[b], pts[a])

    def area2(i):
        c = _cross(ab, _sub(pts[i], pts[a]))
        return _dot(c, c)

    c = max(range(n), key=area2)
    if area2(c) <= 1e-18:
        return None
    (u0, v0), (u1, v1), (u2, v2) = uvs[a], uvs[b], uvs[c]
    if abs((u1 - u0) * (v2 - v0) - (u2 - u0) * (v1 - v0)) <= 1e-12:
        return None
    return [(tuple(pts[i]), (float(uvs[i][0]), float(uvs[i][1]))) for i in (a, b, c)]


def _uv_affine(pins):
    """The affine map ``point -> (u, v)`` that ``pins`` define on their plane."""
    (p0, t0), (p1, t1), (p2, t2) = pins
    e1, e2 = _sub(p1, p0), _sub(p2, p0)
    g11, g12, g22 = _dot(e1, e1), _dot(e1, e2), _dot(e2, e2)
    det = g11 * g22 - g12 * g12
    du1, dv1 = t1[0] - t0[0], t1[1] - t0[1]
    du2, dv2 = t2[0] - t0[0], t2[1] - t0[1]

    def uv_at(q):
        d = _sub(q, p0)
        r1, r2 = _dot(d, e1), _dot(d, e2)
        s = (r1 * g22 - r2 * g12) / det
        t = (r2 * g11 - r1 * g12) / det
        return (t0[0] + s * du1 + t * du2, t0[1] + s * dv1 + t * dv2)

    return uv_at


def _tile_size_from_pins(pins):
    """How many inches one tile of the texture covers along U and V on the
    face ``pins`` position, or ``None`` when they don't define it."""
    (p0, t0), (p1, t1), (p2, t2) = pins
    du1, dv1 = t1[0] - t0[0], t1[1] - t0[1]
    du2, dv2 = t2[0] - t0[0], t2[1] - t0[1]
    det = du1 * dv2 - du2 * dv1
    if abs(det) <= 1e-12:
        return None
    e1, e2 = _sub(p1, p0), _sub(p2, p0)
    # e1 = Pu*du1 + Pv*dv1 and e2 = Pu*du2 + Pv*dv2, solved for Pu and Pv.
    pu = tuple((e1[k] * dv2 - e2[k] * dv1) / det for k in range(3))
    pv = tuple((e2[k] * du1 - e1[k] * du2) / det for k in range(3))
    w, h = math.sqrt(_dot(pu, pu)), math.sqrt(_dot(pv, pv))
    if not (1e-6 < w < 1e9 and 1e-6 < h < 1e9):
        return None
    return w, h


def _loop_area_along(loop, normal):
    """Signed area of ``loop`` seen along ``normal`` (positive when it winds
    counter-clockwise around it)."""
    sx = sy = sz = 0.0
    n = len(loop)
    for i in range(n):
        c = _cross(loop[i], loop[(i + 1) % n])
        sx += c[0]
        sy += c[1]
        sz += c[2]
    return 0.5 * (sx * normal[0] + sy * normal[1] + sz * normal[2])


def _merge_triangle_group(tris_pts):
    """The outer loop and holes of the region a connected group of
    same-facing, coplanar triangles covers, or ``None`` when the region isn't
    one face the writer will take (it touches itself at a corner, its loops
    don't add up to the triangles' area, or it's off-plane by the writer's
    tolerance)."""
    count = {}
    for t in tris_pts:
        for i in range(3):
            a, b = t[i], t[(i + 1) % 3]
            if count.get((b, a), 0) > 0:
                count[(b, a)] -= 1
            else:
                count[(a, b)] = count.get((a, b), 0) + 1
    nxt = {}
    for (a, b), n in count.items():
        if n == 0:
            continue
        if n > 1 or a in nxt:
            return None
        nxt[a] = b
    loops = []
    while nxt:
        start = next(iter(nxt))
        loop = [start]
        cur = nxt.pop(start)
        while cur != start:
            if cur not in nxt:
                return None
            loop.append(cur)
            cur = nxt.pop(cur)
        if len(loop) < 3:
            return None
        loops.append(loop)
    p0, p1, p2 = tris_pts[0]
    normal = _cross(_sub(p1, p0), _sub(p2, p0))
    length = math.sqrt(_dot(normal, normal))
    normal = (normal[0] / length, normal[1] / length, normal[2] / length)
    areas = [_loop_area_along(loop, normal) for loop in loops]
    outer = [i for i, ar in enumerate(areas) if ar > 0.0]
    if len(outer) != 1:
        return None
    want = 0.0
    for a, b, c in tris_pts:
        cr = _cross(_sub(b, a), _sub(c, a))
        want += 0.5 * math.sqrt(_dot(cr, cr))
    if abs(sum(areas) - want) > 1e-6 * want + 1e-9:
        return None
    outer_loop = loops[outer[0]]
    holes = [loop for i, loop in enumerate(loops) if i != outer[0]]
    if _writer_plane_check(outer_loop) != "ok":
        return None
    if any(_writer_plane_check(h) != "ok" for h in holes):
        return None
    return outer_loop, holes


def _merge_coplanar_triangles(items):
    """Joins triangles back into the faces they were cut from.

    ``items`` are ``(pts, front_uvs, back_uvs, spec, blocked)`` per face, in
    order. Triangles that share an edge (with no third face on it), lie in one
    plane, face the same way, carry the same front/back materials and, when
    textured on either side, one continuous texture mapping on each textured
    side, become one face, holes included: the importer brings a SketchUp face
    in as triangles, and written back one by one they showed every triangulation
    edge in SketchUp. ``blocked`` holds a face's edges that are SketchUp edges
    (as point pairs; ``None`` for a mesh the importer didn't mark): no merge
    crosses one, so two SketchUp faces side by side stay two. Other faces pass
    through. Returns ``[(face, spec)]`` with ``face`` a :class:`_SkpFace`."""
    def front_textured(spec):
        return bool(spec) and spec.front is not None and spec.front.image_name is not None

    def back_textured(spec):
        return bool(spec) and spec.back is not None and spec.back.image_name is not None

    def uv_matches(uv_at, up, u_uvs):
        if uv_at is None or u_uvs is None:
            return False
        for p, (uu, vv) in zip(up, u_uvs):
            eu, ev = uv_at(p)
            if abs(eu - uu) > 1e-4 * max(1.0, abs(uu)) or abs(ev - vv) > 1e-4 * max(1.0, abs(vv)):
                return False
        return True

    n = len(items)
    tri_ids = [i for i, item in enumerate(items) if len(item[0]) == 3]
    normals, edge_faces = {}, {}
    for i in tri_ids:
        a, b, c = items[i][0]
        nrm = _cross(_sub(b, a), _sub(c, a))
        ln = math.sqrt(_dot(nrm, nrm))
        if ln <= 0.0:
            continue
        normals[i] = (nrm[0] / ln, nrm[1] / ln, nrm[2] / ln)
        for k in range(3):
            key = frozenset((tuple(items[i][0][k]), tuple(items[i][0][(k + 1) % 3])))
            edge_faces.setdefault(key, []).append(i)

    out = [None] * n
    group_of = {}
    for i, (pts, front_uvs, back_uvs, spec, _blocked) in enumerate(items):
        if i in group_of:
            continue
        has_front_tex = front_textured(spec)
        has_back_tex = back_textured(spec)
        pins = _uv_pins(pts, front_uvs) if has_front_tex else None
        back_pins = _uv_pins(pts, back_uvs) if has_back_tex else None
        if i not in normals:
            out[i] = (_SkpFace(pts, uv=pins, back_uv=back_pins), spec)
            continue
        # Grow a group from this triangle across shared edges.
        seed_n = normals[i]
        seed_pt = pts[0]
        front_uv_at = _uv_affine(pins) if pins else None
        back_uv_at = _uv_affine(back_pins) if back_pins else None
        need_front_uv = has_front_tex and front_uvs is not None
        need_back_uv = has_back_tex and back_uvs is not None
        seed_spec_id = _spec_identity(spec)
        group = [i]
        group_of[i] = i
        lo = [min(p[k] for p in pts) for k in range(3)]
        hi = [max(p[k] for p in pts) for k in range(3)]
        queue = [i]
        while queue:
            t = queue.pop()
            tp = items[t][0]
            for k in range(3):
                key = frozenset((tuple(tp[k]), tuple(tp[(k + 1) % 3])))
                sharing = edge_faces.get(key, ())
                if len(sharing) != 2:
                    continue
                u = sharing[0] if sharing[1] == t else sharing[1]
                if (items[t][4] is not None and key in items[t][4]) or (
                    items[u][4] is not None and key in items[u][4]
                ):
                    continue
                if u in group_of or _spec_identity(items[u][3]) != seed_spec_id:
                    continue
                if _dot(normals[u], seed_n) < 1.0 - 1e-8:
                    continue
                up = items[u][0]
                span = max(max(hi[j], *(p[j] for p in up)) - min(lo[j], *(p[j] for p in up)) for j in range(3))
                tol = 0.4e-6 * max(span, 1.0)
                if any(abs(_dot(_sub(p, seed_pt), seed_n)) > tol for p in up):
                    continue
                if need_front_uv and not uv_matches(front_uv_at, up, items[u][1]):
                    continue
                if need_back_uv and not uv_matches(back_uv_at, up, items[u][2]):
                    continue
                group_of[u] = i
                group.append(u)
                queue.append(u)
                for j in range(3):
                    lo[j] = min(lo[j], *(p[j] for p in up))
                    hi[j] = max(hi[j], *(p[j] for p in up))
        parts = [
            _SkpFace(
                items[t][0],
                uv=_uv_pins(items[t][0], items[t][1]) if has_front_tex else None,
                back_uv=_uv_pins(items[t][0], items[t][2]) if has_back_tex else None,
            )
            for t in group
        ]
        if len(group) == 1:
            out[i] = (parts[0], spec)
            continue
        merged = _merge_triangle_group([[tuple(p) for p in items[t][0]] for t in sorted(group)])
        if merged is None:
            for t, part in zip(group, parts):
                out[t] = (part, spec)
            continue
        outer, holes = merged
        out[i] = (_SkpFace(outer, holes=holes, uv=pins, back_uv=back_pins, parts=parts), spec)
    return [face for face in out if face is not None]


def _polys_to_faces(local_polys, specs, to_point):
    """Turns a mesh's local polygons into ``([(face, spec)], skipped)``:
    points through ``to_point`` (to inches, in the frame they're written
    in), faces the writer would reject split (#45), and triangles joined back
    into whole faces (see :func:`_merge_coplanar_triangles`)."""
    num_specs = len(specs)
    items = []
    skipped = 0
    for cos, mat_index, tris, uvs, back_uvs, real_edges in local_polys:
        pts = [to_point(co) for co in cos]
        if _polygon_area_sq(pts) == 0.0:
            skipped += 1
            continue
        pieces = _writable_pieces(pts, tris)
        if not pieces:
            skipped += 1
            continue
        spec = specs[mat_index] if 0 <= mat_index < num_specs else None
        front_uv_src = uvs if (spec and spec.front is not None and spec.front.image_name is not None) else None
        back_uv_src = (
            (back_uvs if back_uvs is not None else uvs)
            if (spec and spec.back is not None and spec.back.image_name is not None)
            else None
        )
        for idx in pieces:
            blocked = None
            if real_edges is not None:
                blocked = {
                    frozenset((pts[idx[j - 1]], pts[idx[j]]))
                    for j in range(len(idx))
                    if frozenset((idx[j - 1], idx[j])) in real_edges
                }
            items.append((
                [pts[k] for k in idx],
                [front_uv_src[k] for k in idx] if front_uv_src is not None else None,
                [back_uv_src[k] for k in idx] if back_uv_src is not None else None,
                spec,
                blocked,
            ))
    return _merge_coplanar_triangles(items), skipped


def _is_planar(mesh, polygon):
    verts = [mesh.vertices[vi].co for vi in polygon.vertices]
    if len(verts) <= 3:
        return True
    normal = polygon.normal
    center = polygon.center
    longest_edge = max(
        (verts[i] - verts[i - 1]).length for i in range(len(verts))
    )
    if longest_edge <= 0.0:
        return True
    for v in verts:
        dist = abs((v - center).dot(normal))
        if dist / longest_edge > _PLANARITY_TOLERANCE:
            return False
    return True


def _collect_import_collections(all_collection_names):
    """Classifies collections created by ``import_skp`` so source-geometry
    collections convert back from glTF Y-up to SketchUp Z-up, imported tag
    collections strip any Blender ``.001`` duplicate suffix, and only imported
    ``Scenes`` / ``Annotations`` metadata collections (never user collections
    named ``Annotations``) are ignored as tags."""
    imported_roots = set()
    source_roots = []
    for coll in bpy.data.collections:
        if coll.get("openskp_imported_root", False):
            imported_roots.add(coll.name)
        for child in coll.children:
            if _is_source_geom_name(child.name):
                imported_roots.add(coll.name)
                source_roots.append(child)

    source_collections = set()

    def walk_source(c):
        if c.name in source_collections:
            return
        source_collections.add(c.name)
        for ch in c.children:
            walk_source(ch)

    for sr in source_roots:
        walk_source(sr)

    imported_tag_collections = set()
    imported_meta_collections = set()

    def mark_meta_subtree(c):
        if c.name in imported_meta_collections:
            return
        imported_meta_collections.add(c.name)
        for ch in c.children:
            mark_meta_subtree(ch)

    for root_name in imported_roots:
        root_coll = bpy.data.collections.get(root_name)
        if root_coll is None:
            continue
        for child in root_coll.children:
            if _is_source_geom_name(child.name):
                continue
            base = _strip_blender_dup_suffix(child.name, all_collection_names)
            if base in ("Scenes", "Annotations"):
                mark_meta_subtree(child)
                continue
            imported_tag_collections.add(child.name)
            for sub in child.children:
                sub_base = _strip_blender_dup_suffix(sub.name, all_collection_names)
                if sub_base == "Annotations":
                    mark_meta_subtree(sub)

    return imported_roots, source_collections, imported_tag_collections, imported_meta_collections


def _object_layer_name(
    coll_names_for_obj,
    scene_collection_name: str,
    imported_roots=(),
    source_collections=(),
    imported_tag_collections=(),
    imported_meta_collections=(),
    own_container_colls=(),
    all_collection_names=(),
):
    """The Collection an object's export should be tagged with in SketchUp -
    the first Collection it is linked into other than the scene's own default
    ones ("Scene Collection", "Collection"), an imported model root, an
    imported metadata collection ("Scenes"/"Annotations"), its own enclosing
    definition collection, or a "(source geometry)" collection. Returns ``None``
    for SketchUp's default untagged layer ("Layer0")."""
    for cname in coll_names_for_obj:
        if cname in (scene_collection_name, "Collection"):
            continue
        if (
            cname in imported_roots
            or cname in source_collections
            or cname in imported_meta_collections
            or cname in own_container_colls
        ):
            continue
        if _is_source_geom_name(cname):
            continue
        if cname in imported_tag_collections:
            tag = _strip_blender_dup_suffix(cname, all_collection_names)
        else:
            tag = cname
        if tag == "Layer0":
            return None
        return tag
    return None


def _srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(c):
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def _rgba_opacity_from_linear(lin_rgba):
    r, g, b, a = lin_rgba
    rgba = tuple(round(_linear_to_srgb(min(max(c, 0.0), 1.0)) * 255) for c in (r, g, b))
    opacity = None if a >= 0.999 else float(a)
    return rgba, opacity


def _image_average_linear_rgb(image):
    """Mean scene-linear RGB of ``image``, or ``None`` when unreadable."""
    try:
        import numpy as np

        w, h = image.size
        if not w or not h or image.channels < 3:
            return None
        pixels = np.empty(w * h * image.channels, dtype=np.float32)
        image.pixels.foreach_get(pixels)
        rgb = pixels.reshape(-1, image.channels)[:, :3]
        mean = (float(c) for c in rgb.mean(axis=0))
        return tuple(mean) if image.is_float else tuple(_srgb_to_linear(c) for c in mean)
    except Exception:  # noqa: BLE001
        return None


def _find_bsdf(nt):
    if nt is None:
        return None
    return nt.nodes.get("Principled BSDF") or next(
        (n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None
    )


def _is_backfacing_mix(node) -> bool:
    """Whether ``node`` is a ``Mix Shader`` driven by ``Geometry > Backfacing``."""
    if node is None or node.type != "MIX_SHADER":
        return False
    fac = node.inputs[0]
    if not fac.is_linked:
        return False
    link = fac.links[0]
    return link.from_node.type == "NEW_GEOMETRY" and link.from_socket.name == "Backfacing"


def _active_surface_node(mat):
    if not getattr(mat, "use_nodes", False) or getattr(mat, "node_tree", None) is None:
        return None
    nt = mat.node_tree
    out = next(
        (n for n in nt.nodes if n.type == "OUTPUT_MATERIAL" and getattr(n, "is_active_output", False)),
        None,
    ) or next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
    if out is None or not out.inputs["Surface"].is_linked:
        return None
    return out.inputs["Surface"].links[0].from_node


def _surface_branch(mat, prefer_back=False):
    """Returns ``(node_tree, bsdf_node)`` for ``mat``'s front or back surface —
    either the per-material ``ShaderNodeTree`` inside a ``ShaderNodeGroup``
    (#41) or ``mat.node_tree`` with its active ``Principled BSDF``."""
    if not getattr(mat, "use_nodes", False) or getattr(mat, "node_tree", None) is None:
        return None, None
    nt = mat.node_tree
    node = _active_surface_node(mat)
    if node is not None:
        if node.type == "MIX_SHADER":
            if "openskp_back_material_index" in mat or _is_backfacing_mix(node):
                sock = node.inputs[2] if prefer_back else node.inputs[1]
                if not sock.is_linked:
                    return None, None
                node = sock.links[0].from_node
            else:
                sock = node.inputs[1] if node.inputs[1].is_linked else node.inputs[2]
                if sock.is_linked:
                    node = sock.links[0].from_node
        if node.type == "GROUP" and node.node_tree is not None:
            return node.node_tree, _find_bsdf(node.node_tree)
        if node.type == "BSDF_PRINCIPLED":
            return nt, node
    groups = [n for n in nt.nodes if n.type == "GROUP" and n.node_tree is not None]
    if groups:
        chosen = groups[1].node_tree if (prefer_back and len(groups) > 1) else groups[0].node_tree
        return chosen, _find_bsdf(chosen)
    return nt, _find_bsdf(nt)


def _surface_node_tree(mat, prefer_back=False):
    """Returns the shader ``NodeTree`` holding ``mat``'s active surface — either
    the per-material ``ShaderNodeTree`` inside ``ShaderNodeGroup`` (#41) or
    ``mat.node_tree`` itself when nodes sit directly on the material."""
    return _surface_branch(mat, prefer_back=prefer_back)[0]


def _find_upstream_tex_image(node, visited=None):
    if node is None:
        return None
    if visited is None:
        visited = set()
    ptr = node.as_pointer()
    if ptr in visited:
        return None
    visited.add(ptr)
    if node.type == "TEX_IMAGE" and node.image is not None:
        return node
    for sock in node.inputs:
        if sock.is_linked:
            found = _find_upstream_tex_image(sock.links[0].from_node, visited)
            if found is not None:
                return found
    return None


def _surface_tree_linear_rgba(nt, only_if_edited=False, bsdf=None):
    """Reads scene-linear ``(r, g, b, alpha)`` from a surface ``NodeTree``
    (either a per-material ``ShaderNodeTree`` group or a material node tree),
    supporting solid ``Principled BSDF`` colours, ``Image Texture`` nodes, and
    ``SketchUp colorize`` tint multipliers (#41). When ``only_if_edited`` is
    ``True``, returns ``None`` if ``nt`` still matches the initial state stored
    by ``import_skp``."""
    if nt is None:
        return None
    if bsdf is None:
        bsdf = _find_bsdf(nt)
    alpha = 1.0
    if bsdf is not None and "Alpha" in bsdf.inputs:
        a_in = bsdf.inputs["Alpha"]
        if not a_in.is_linked:
            alpha = float(a_in.default_value)
        elif a_in.links[0].from_node.type == "MATH" and a_in.links[0].from_node.operation == "MULTIPLY":
            alpha = float(a_in.links[0].from_node.inputs[1].default_value)

    init = nt.get("openskp_initial_rgba")
    init_tup = tuple(float(x) for x in init) if init is not None and len(init) == 4 else None

    if bsdf is not None and "Base Color" in bsdf.inputs:
        bc_in = bsdf.inputs["Base Color"]
        if not bc_in.is_linked:
            bc = bc_in.default_value
            rgba = (float(bc[0]), float(bc[1]), float(bc[2]), alpha)
            if only_if_edited:
                if (
                    init_tup is not None
                    and "openskp_initial_image" not in nt
                    and all(abs(a - b) <= 1e-4 for a, b in zip(rgba, init_tup))
                ):
                    return None
            return rgba

        src_node = bc_in.links[0].from_node
        tex_node = _find_upstream_tex_image(src_node) or next(
            (n for n in nt.nodes if n.type == "TEX_IMAGE" and n.image is not None), None
        )
        tint_node = src_node if src_node.type == "MIX" else None
        tint_scale = None
        if tint_node is not None:
            b_sock = next((s for s in tint_node.inputs if s.name == "B" and s.type == "RGBA"), None)
            if b_sock is not None:
                tint_scale = tuple(float(b_sock.default_value[i]) for i in range(3))

        if only_if_edited and init_tup is not None:
            init_img = nt.get("openskp_initial_image")
            init_tint = nt.get("openskp_initial_tint")
            same_img = tex_node is not None and init_img is not None and tex_node.image.name == init_img
            same_tint = (tint_scale is None and init_tint is None) or (
                tint_scale is not None
                and init_tint is not None
                and len(init_tint) == 3
                and all(abs(a - b) <= 1e-4 for a, b in zip(tint_scale, init_tint))
            )
            same_alpha = abs(alpha - init_tup[3]) <= 1e-4
            if same_img and same_tint and same_alpha:
                return None
            if same_img and same_tint:
                return (init_tup[0], init_tup[1], init_tup[2], alpha)

        if tex_node is not None:
            avg = _image_average_linear_rgb(tex_node.image)
            if avg is not None:
                if tint_scale is not None:
                    is_bw = any(
                        s.type == "RGBA" and s.is_linked and s.links[0].from_node.type == "RGBTOBW"
                        for s in tint_node.inputs
                    )
                    if is_bw:
                        lum = 0.2126 * avg[0] + 0.7152 * avg[1] + 0.0722 * avg[2]
                        avg = (lum, lum, lum)
                    avg = tuple(min(max(c * sc, 0.0), 1.0) for c, sc in zip(avg, tint_scale))
                return (avg[0], avg[1], avg[2], alpha)
    return None


def _material_rgba_opacity(mat, prefer_back=False, use_diffuse=True):
    """A Material's export colour and opacity as openskp's writer wants it:
    ``(r, g, b)`` ints 0-255, plus a separate 0.0-1.0 opacity (``None`` when
    fully opaque). Reads edits made inside the per-material ``ShaderNodeGroup``
    (or direct ``Principled BSDF`` / ``Image Texture``) as well as
    ``Material.diffuse_color`` (#41). Pass ``use_diffuse=False`` for the back
    side of a material painted on both sides, whose ``diffuse_color`` belongs
    to the front side."""
    dc = tuple(float(x) for x in mat.diffuse_color)
    surf_tree, bsdf = _surface_branch(mat, prefer_back=prefer_back)

    if not use_diffuse:
        if surf_tree is not None:
            init_side = surf_tree.get("openskp_initial_rgba")
            if init_side is not None and len(init_side) == 4:
                edited = _surface_tree_linear_rgba(surf_tree, only_if_edited=True, bsdf=bsdf)
                if edited is not None:
                    return _rgba_opacity_from_linear(edited)
                return _rgba_opacity_from_linear(tuple(float(x) for x in init_side))
            surf_rgba = _surface_tree_linear_rgba(surf_tree, only_if_edited=False, bsdf=bsdf)
            if surf_rgba is not None:
                return _rgba_opacity_from_linear(surf_rgba)
        return _rgba_opacity_from_linear(dc)

    init = mat.get("openskp_initial_diffuse")
    init_dc = tuple(float(x) for x in init) if init is not None and len(init) == 4 else None

    if init_dc is not None:
        if any(abs(a - b) > 1e-4 for a, b in zip(dc, init_dc)):
            return _rgba_opacity_from_linear(dc)
        edited = _surface_tree_linear_rgba(surf_tree, only_if_edited=True, bsdf=bsdf)
        if edited is not None:
            return _rgba_opacity_from_linear(edited)
        return _rgba_opacity_from_linear(dc)

    default_dc = (0.8, 0.8, 0.8, 1.0)
    if any(abs(a - b) > 1e-4 for a, b in zip(dc, default_dc)):
        return _rgba_opacity_from_linear(dc)
    surf_rgba = _surface_tree_linear_rgba(surf_tree, only_if_edited=False, bsdf=bsdf)
    if surf_rgba is not None and any(abs(a - b) > 1e-4 for a, b in zip(surf_rgba, default_dc)):
        return _rgba_opacity_from_linear(surf_rgba)
    return _rgba_opacity_from_linear(dc)


def _recolored_side_rgba_opacity(mat, prefer_back=False):
    """Checks whether one side of an unnamed ``openskp_material_N`` fallback
    material created by ``import_skp`` was recoloured via its
    ``ShaderNodeGroup`` / ``Principled BSDF`` ``Base Color``/``Alpha``."""
    dc = tuple(float(x) for x in mat.diffuse_color)
    init = mat.get("openskp_initial_diffuse")
    init_tup = tuple(float(x) for x in init) if init is not None and len(init) == 4 else None
    surf_tree, bsdf = _surface_branch(mat, prefer_back=prefer_back)
    if surf_tree is None:
        return None
    if surf_tree.get("openskp_initial_rgba") is not None:
        edited = _surface_tree_linear_rgba(surf_tree, only_if_edited=True, bsdf=bsdf)
        if edited is not None:
            return _rgba_opacity_from_linear(edited)
    else:
        bsdf_col = _surface_tree_linear_rgba(surf_tree, only_if_edited=False, bsdf=bsdf)
        if bsdf_col is not None:
            ref = init_tup if init_tup is not None else dc
            if any(abs(a - b) > 1e-4 for a, b in zip(bsdf_col, ref)):
                return _rgba_opacity_from_linear(bsdf_col if init_tup is not None else dc)
    return None


def _recolored_import_slot_rgba_opacity(mat):
    """Checks whether an unnamed ``openskp_material_N`` fallback material created
    by ``import_skp`` was recoloured by the user (via ``diffuse_color`` or via
    its ``ShaderNodeGroup`` / ``Principled BSDF`` ``Base Color``/``Alpha``).
    Returns ``(rgba, opacity)`` when recoloured, or ``None`` when still holding
    ``import_skp``'s fallback colour."""
    dc = tuple(float(x) for x in mat.diffuse_color)
    init = mat.get("openskp_initial_diffuse")
    init_tup = tuple(float(x) for x in init) if init is not None and len(init) == 4 else None

    if init_tup is not None and any(abs(a - b) > 1e-4 for a, b in zip(dc, init_tup)):
        return _rgba_opacity_from_linear(dc)

    sides = (False, True) if "openskp_back_material_index" in mat else (False,)
    for prefer_back in sides:
        recol = _recolored_side_rgba_opacity(mat, prefer_back=prefer_back)
        if recol is not None:
            return recol
    return None


def _material_texture(mat, prefer_back=False, use_diffuse=True):
    """The Blender image name ``mat``'s surface shows when its Base Color reads
    an Image Texture node directly; ``None`` for a solid colour, a recoloured
    (colorized) texture, or any other node setup, which export as one colour
    instead. An imported material whose viewport colour was changed by hand
    exports that colour on the side ``diffuse_color`` belongs to, as before."""
    if use_diffuse:
        init = mat.get("openskp_initial_diffuse")
        if init is not None and len(init) == 4:
            if any(abs(float(a) - float(b)) > 1e-4 for a, b in zip(mat.diffuse_color, init)):
                return None
    nt, bsdf = _surface_branch(mat, prefer_back=prefer_back)
    if nt is None or bsdf is None or "Base Color" not in bsdf.inputs or not bsdf.inputs["Base Color"].is_linked:
        return None
    src = bsdf.inputs["Base Color"].links[0].from_node
    if src.type != "TEX_IMAGE" or src.image is None:
        return None
    if tuple(src.image.size) == (0, 0) and src.image.packed_file is None and not src.image.filepath:
        return None
    return src.image.name


def _imported_side_spec(mat, skp_name, prefer_back=False, use_diffuse=True):
    rgba, opacity = _material_rgba_opacity(mat, prefer_back=prefer_back, use_diffuse=use_diffuse)
    img = _material_texture(mat, prefer_back=prefer_back, use_diffuse=use_diffuse)
    tex_key = f":{img}" if img else ""
    return _SideSpec(f"skp:{skp_name}:{rgba}:{opacity}{tex_key}", skp_name, rgba, opacity, img)


def _is_hidden_back_side_material(mat) -> bool:
    """Whether ``import_skp._hide_back_side`` wired a Transparent BSDF to the
    backfacing branch of a single-sided imported material."""
    mix = _active_surface_node(mat)
    if not _is_backfacing_mix(mix) or not mix.inputs[2].is_linked:
        return False
    return mix.inputs[2].links[0].from_node.type == "BSDF_TRANSPARENT"


def _imported_pair_names(mat, base):
    if base.count(" | ") == 1:
        return base.split(" | ", 1)
    front_nt = _surface_node_tree(mat, prefer_back=False)
    back_nt = _surface_node_tree(mat, prefer_back=True)
    own_nt = getattr(mat, "node_tree", None)
    if front_nt is not None and back_nt is not None and front_nt is not own_nt and back_nt is not own_nt:
        return (
            _strip_blender_dup_suffix(front_nt.name, bpy.data.node_groups),
            _strip_blender_dup_suffix(back_nt.name, bpy.data.node_groups),
        )
    if " | " in base:
        return base.split(" | ", 1)
    return base, f"{base}_back"


def _material_spec(mat, all_material_names=None):
    """Returns a :data:`_FaceSpec` ``(front, back)`` for a Blender Material, or
    ``None`` when both sides are unpainted (including untouched ``import_skp``
    unnamed fallback slots ``openskp_material_N``, while exporting them if
    recoloured). Each side is a :data:`_SideSpec` or ``None``."""
    if mat is None:
        return None
    if all_material_names is None:
        all_material_names = bpy.data.materials
    if "openskp_material_index" in mat:
        base = _strip_blender_dup_suffix(mat.name, all_material_names)
        if "openskp_back_material_index" in mat:
            front_name, back_name = _imported_pair_names(mat, base)
            front_unpainted = bool(_UNPAINTED_SLOT_RE.match(front_name))
            back_unpainted = bool(_UNPAINTED_SLOT_RE.match(back_name))
            if front_unpainted and back_unpainted:
                dc = tuple(float(x) for x in mat.diffuse_color)
                init = mat.get("openskp_initial_diffuse")
                init_tup = tuple(float(x) for x in init) if init is not None and len(init) == 4 else None
                if init_tup is not None and any(abs(a - b) > 1e-4 for a, b in zip(dc, init_tup)):
                    rgba, opacity = _rgba_opacity_from_linear(dc)
                    return _FaceSpec(
                        _SideSpec(f"skp:{front_name}:{rgba}:{opacity}", front_name, rgba, opacity, None),
                        None,
                    )
                f_recol = _recolored_side_rgba_opacity(mat, prefer_back=False)
                b_recol = _recolored_side_rgba_opacity(mat, prefer_back=True)
                if f_recol is None and b_recol is None:
                    return None
                front_side = (
                    _SideSpec(f"skp:{front_name}:{f_recol[0]}:{f_recol[1]}", front_name, f_recol[0], f_recol[1], None)
                    if f_recol is not None
                    else None
                )
                back_side = (
                    _SideSpec(f"skp:{back_name}:{b_recol[0]}:{b_recol[1]}", back_name, b_recol[0], b_recol[1], None)
                    if b_recol is not None
                    else None
                )
                return _FaceSpec(front_side, back_side)
            if front_unpainted and not back_unpainted:
                f_recol = _recolored_side_rgba_opacity(mat, prefer_back=False)
                front_side = (
                    _SideSpec(f"skp:{front_name}:{f_recol[0]}:{f_recol[1]}", front_name, f_recol[0], f_recol[1], None)
                    if f_recol is not None
                    else None
                )
                # Solid view holds the back colour when only the back is painted.
                back_side = _imported_side_spec(mat, back_name, prefer_back=True, use_diffuse=True)
                return _FaceSpec(front_side, back_side)
            if not front_unpainted and back_unpainted:
                front_side = _imported_side_spec(mat, front_name, prefer_back=False, use_diffuse=True)
                b_recol = _recolored_side_rgba_opacity(mat, prefer_back=True)
                back_side = (
                    _SideSpec(f"skp:{back_name}:{b_recol[0]}:{b_recol[1]}", back_name, b_recol[0], b_recol[1], None)
                    if b_recol is not None
                    else None
                )
                return _FaceSpec(front_side, back_side)
            front_side = _imported_side_spec(mat, front_name, prefer_back=False, use_diffuse=True)
            back_side = _imported_side_spec(mat, back_name, prefer_back=True, use_diffuse=False)
            return _FaceSpec(front_side, back_side)
        if _UNPAINTED_SLOT_RE.match(base):
            recol = _recolored_import_slot_rgba_opacity(mat)
            if recol is None:
                return None
            rgba, opacity = recol
            side = _SideSpec(f"skp:{mat.name}:{rgba}:{opacity}", mat.name, rgba, opacity, None)
            return _FaceSpec(side, None if _is_hidden_back_side_material(mat) else side)
        side = _imported_side_spec(mat, base, prefer_back=False, use_diffuse=True)
        # An imported material without a back index comes from a double-sided
        # SketchUp face painted the same on both sides (or inheriting component
        # paint on both sides); single-sided faces arrive as a Front | Back mix
        # (or with _hide_back_side).
        return _FaceSpec(side, None if _is_hidden_back_side_material(mat) else side)

    mix = _active_surface_node(mat)
    if _is_backfacing_mix(mix) and mix.inputs[1].is_linked and mix.inputs[2].is_linked:
        own_nt = mat.node_tree
        f_nt = _surface_node_tree(mat, prefer_back=False)
        b_nt = _surface_node_tree(mat, prefer_back=True)
        f_name = f_nt.name if (f_nt is not None and f_nt is not own_nt) else mat.name
        b_name = b_nt.name if (b_nt is not None and b_nt is not own_nt) else f"{mat.name}_back"
        f_rgba, f_op = _material_rgba_opacity(mat, prefer_back=False, use_diffuse=True)
        f_img = _material_texture(mat, prefer_back=False, use_diffuse=True)
        b_rgba, b_op = _material_rgba_opacity(mat, prefer_back=True, use_diffuse=False)
        b_img = _material_texture(mat, prefer_back=True, use_diffuse=False)
        f_key = f"bl:{f_name}:{f_rgba}:{f_op}:{f_img or ''}"
        b_key = f"bl:{b_name}:{b_rgba}:{b_op}:{b_img or ''}"
        return _FaceSpec(
            _SideSpec(f_key, f_name, f_rgba, f_op, f_img),
            _SideSpec(b_key, b_name, b_rgba, b_op, b_img),
        )

    rgba, opacity = _material_rgba_opacity(mat)
    return _FaceSpec(_SideSpec(mat.name, mat.name, rgba, opacity, _material_texture(mat)), None)


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

def _is_writer_image(data) -> bool:
    """Whether openskp's writer stores ``data`` as is (PNG, JPEG or TIFF)."""
    return bool(data) and (
        data.startswith(_PNG_MAGIC) or data[:3] == b"\xff\xd8\xff" or data[:4] in (b"II*\x00", b"MM\x00*")
    )


def _encode_png(image):
    """``image``'s pixels as 8-bit RGBA PNG bytes, or ``None`` when Blender
    can't give them (for images stored in a format the writer can't take)."""
    try:
        import numpy as np

        w, h = image.size
        ch = image.channels
        if not w or not h or ch < 1:
            return None
        px = np.empty(w * h * ch, dtype=np.float32)
        image.pixels.foreach_get(px)
        px = px.reshape(h, w, ch)
        if ch >= 3:
            rgb = px[:, :, :3]
        else:
            rgb = np.repeat(px[:, :, :1], 3, axis=2)
        alpha = px[:, :, 3:4] if ch >= 4 else (px[:, :, 1:2] if ch == 2 else np.ones((h, w, 1), np.float32))
        rgb = np.clip(rgb, 0.0, 1.0)
        if image.is_float:
            rgb = np.where(rgb <= 0.0031308, rgb * 12.92, 1.055 * np.power(rgb, 1 / 2.4) - 0.055)
        rgba = np.concatenate([rgb, np.clip(alpha, 0.0, 1.0)], axis=2)
        rows = (rgba * 255.0 + 0.5).astype(np.uint8)[::-1]  # Blender stores the bottom row first
        raw = b"".join(b"\x00" + row.tobytes() for row in rows)

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

        ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
        return _PNG_MAGIC + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    except Exception:  # noqa: BLE001
        return None


def _image_bytes(image):
    """The bytes to store for ``image`` in the .skp: its packed or on-disk
    file when that's PNG, JPEG or TIFF, else its pixels encoded as PNG.
    ``None`` when neither can be read."""
    data = None
    try:
        if image.packed_file is not None:
            data = bytes(image.packed_file.data)
        elif image.source == "FILE" and image.filepath:
            path = bpy.path.abspath(image.filepath, library=image.library)
            if os.path.isfile(path):
                with open(path, "rb") as f:
                    data = f.read()
    except Exception:  # noqa: BLE001
        data = None
    if _is_writer_image(data):
        return data
    return _encode_png(image)


_BACK_UV_LAYER = "UVMap_back"

# Written by import_skp on every mesh it builds: True on the edges that are
# edges in SketchUp, False on the ones its triangulation added.
_SKETCHUP_EDGE_ATTRIBUTE = "sketchup_edge"


def _corner_uv_reader(layer, num_loops):
    """``uv(loop_index) -> (u, v)`` for a UV layer, read in one go."""
    if layer is None or num_loops == 0:
        return None
    flat = [0.0] * (2 * num_loops)
    layer.data.foreach_get("uv", flat)
    return lambda li: (flat[2 * li], flat[2 * li + 1])


def _build_local_mesh_polys(mesh):
    """Extracts local-space polygons ``([Vector, ...], material_index, tris,
    uvs, back_uvs, real_edges)`` once for a ``bpy.types.Mesh``, triangulating
    only genuinely non-planar faces. ``tris`` holds a whole polygon's own
    Blender triangles as index triples into its points (``None`` for a
    triangle), for when the writer turns out to reject the polygon in its
    final coordinates (#45). ``uvs`` are the corners' UVs in the layer that
    renders (``None`` without one), ``back_uvs`` the same in ``UVMap_back``.
    ``real_edges`` holds the corner pairs ``frozenset((i, j))`` whose edge is
    a SketchUp edge, for meshes import_skp marked (``None`` otherwise)."""
    polys = []
    verts = mesh.vertices
    needs_triangulation = {
        poly.index for poly in mesh.polygons if not _is_planar(mesh, poly)
    }
    num_loops = len(mesh.loops)
    front_layer = next((layer for layer in mesh.uv_layers if layer.active_render), None) or mesh.uv_layers.active
    back_layer = mesh.uv_layers.get(_BACK_UV_LAYER)
    if back_layer is not None and front_layer is not None and back_layer.name == front_layer.name:
        back_layer = None
    front_uv = _corner_uv_reader(front_layer, num_loops)
    back_uv = _corner_uv_reader(back_layer, num_loops)

    marked = None
    attr = mesh.attributes.get(_SKETCHUP_EDGE_ATTRIBUTE)
    if attr is not None and attr.domain == "EDGE" and attr.data_type == "BOOLEAN" and len(mesh.edges):
        flags = [False] * len(mesh.edges)
        attr.data.foreach_get("value", flags)
        marked = {frozenset(e.vertices) for e, flag in zip(mesh.edges, flags) if flag}

    def real_corner_pairs(vids):
        if marked is None:
            return None
        n = len(vids)
        return {
            frozenset(((k - 1) % n, k)) for k in range(n) if frozenset((vids[k - 1], vids[k])) in marked
        }

    tris_by_poly = {}
    if any(poly.loop_total > 3 for poly in mesh.polygons):
        mesh.calc_loop_triangles()
        polygons = mesh.polygons
        for tri in mesh.loop_triangles:
            pi = tri.polygon_index
            if pi in needs_triangulation:
                continue
            start = polygons[pi].loop_start
            tris_by_poly.setdefault(pi, []).append(tuple(li - start for li in tri.loops))

    for poly in mesh.polygons:
        if poly.index in needs_triangulation:
            continue
        cos = [verts[vi].co.copy() for vi in poly.vertices]
        tris = tuple(tris_by_poly[poly.index]) if len(cos) > 3 and poly.index in tris_by_poly else None
        loops = range(poly.loop_start, poly.loop_start + poly.loop_total)
        uvs = [front_uv(li) for li in loops] if front_uv else None
        back_uvs = [back_uv(li) for li in loops] if back_uv else None
        polys.append((cos, poly.material_index, tris, uvs, back_uvs, real_corner_pairs(list(poly.vertices))))

    if needs_triangulation:
        for tri in mesh.loop_triangles:
            if tri.polygon_index not in needs_triangulation:
                continue
            cos = [verts[vi].co.copy() for vi in tri.vertices]
            uvs = [front_uv(li) for li in tri.loops] if front_uv else None
            back_uvs = [back_uv(li) for li in tri.loops] if back_uv else None
            polys.append((cos, tri.material_index, None, uvs, back_uvs, real_corner_pairs(list(tri.vertices))))

    return polys, 0


def _build_local_loose_polylines(mesh):
    """Extracts maximal ``([Vector, ...], closed)`` polylines from edges of
    ``mesh`` that belong to no polygon. Edges owned by any polygon are
    excluded so face boundaries are never written twice."""
    num_edges = len(mesh.edges)
    if num_edges == 0:
        return ()
    face_edge_indices = set()
    if len(mesh.polygons):
        num_loops = len(mesh.loops)
        if num_loops:
            loop_edges = [0] * num_loops
            mesh.loops.foreach_get("edge_index", loop_edges)
            face_edge_indices.update(loop_edges)
        if len(face_edge_indices) == num_edges:
            return ()

    verts = mesh.vertices
    edges = []
    seen = set()
    adj = {}
    for e in mesh.edges:
        if e.index in face_edge_indices:
            continue
        u, v = e.vertices[0], e.vertices[1]
        if u == v:
            continue
        if (verts[u].co - verts[v].co).length_squared <= 1e-18:
            continue
        key = (u, v) if u < v else (v, u)
        if key in seen:
            continue
        seen.add(key)
        ei = len(edges)
        edges.append((u, v))
        adj.setdefault(u, []).append((v, ei))
        adj.setdefault(v, []).append((u, ei))

    if not edges:
        return ()

    used = [False] * len(edges)
    polylines = []

    # Pass 1: open chains (and loops touching a junction) starting at vertices with degree != 2.
    for start in adj:
        if len(adj[start]) == 2:
            continue
        for nxt, ei in adj[start]:
            if used[ei]:
                continue
            used[ei] = True
            chain = [start, nxt]
            cur = nxt
            while len(adj[cur]) == 2:
                step = None
                for nn, nei in adj[cur]:
                    if not used[nei]:
                        step = (nn, nei)
                        break
                if step is None:
                    break
                nn, nei = step
                used[nei] = True
                chain.append(nn)
                cur = nn
                if cur == start:
                    break
            if chain[0] == chain[-1] and len(chain) >= 4:
                polylines.append(([verts[vi].co.copy() for vi in chain[:-1]], True))
            else:
                polylines.append(([verts[vi].co.copy() for vi in chain], False))

    # Pass 2: pure closed cycles where every vertex has degree 2.
    for ei, (u, v) in enumerate(edges):
        if used[ei]:
            continue
        used[ei] = True
        chain = [u, v]
        cur = v
        closed = False
        while True:
            step = None
            for nn, nei in adj[cur]:
                if not used[nei]:
                    step = (nn, nei)
                    break
            if step is None:
                break
            nn, nei = step
            used[nei] = True
            if nn == u:
                closed = True
                break
            chain.append(nn)
            cur = nn
        if closed and len(chain) >= 3:
            polylines.append(([verts[vi].co.copy() for vi in chain], True))
        else:
            polylines.append(([verts[vi].co.copy() for vi in chain], False))

    return tuple(polylines)


def _polylines_to_inches(local_polylines, to_point):
    """Transforms ``([Vector, ...], closed)`` local polylines through
    ``to_point`` (inches), collapsing any degenerate consecutive points."""
    out = []
    for cos, closed in local_polylines:
        pts = []
        for co in cos:
            p = to_point(co)
            if pts:
                dx = p[0] - pts[-1][0]
                dy = p[1] - pts[-1][1]
                dz = p[2] - pts[-1][2]
                if dx * dx + dy * dy + dz * dz <= 1e-12:
                    continue
            pts.append(p)
        if closed and len(pts) >= 2:
            dx = pts[-1][0] - pts[0][0]
            dy = pts[-1][1] - pts[0][1]
            dz = pts[-1][2] - pts[0][2]
            if dx * dx + dy * dy + dz * dz <= 1e-12:
                pts.pop()
        if closed and len(pts) < 3:
            closed = False
        if len(pts) >= 2:
            out.append((pts, closed))
    return out


def _get_mesh_geometry_and_materials(obj, depsgraph=None, local_mesh_cache=None):
    """Returns ``(local_polys, local_polylines, local_skipped, materials_list)``
    for ``obj``, caching per ``Mesh`` datablock when ``obj`` carries no
    modifiers and reading evaluated ``mesh.materials`` when modifiers (such as
    Geometry Nodes ``Set Material``) are present (#28)."""
    if obj.data is None:
        return (), (), 0, ()
    if not obj.modifiers:
        key = obj.data.as_pointer()
        if local_mesh_cache is not None and key in local_mesh_cache:
            local_polys, local_polylines, local_skipped = local_mesh_cache[key]
        else:
            mesh = obj.to_mesh()
            try:
                local_polys, local_skipped = _build_local_mesh_polys(mesh)
                local_polylines = _build_local_loose_polylines(mesh)
            finally:
                obj.to_mesh_clear()
            if local_mesh_cache is not None:
                local_mesh_cache[key] = (local_polys, local_polylines, local_skipped)
        mats = [slot.material for slot in obj.material_slots]
        if not mats and obj.data.materials:
            mats = list(obj.data.materials)
        return local_polys, local_polylines, local_skipped, mats

    eval_obj = obj.evaluated_get(depsgraph) if depsgraph is not None else obj
    mesh = eval_obj.to_mesh()
    try:
        local_polys, local_skipped = _build_local_mesh_polys(mesh)
        local_polylines = _build_local_loose_polylines(mesh)
        eval_slots = eval_obj.material_slots
        mats = []
        n_mats = max(len(mesh.materials), len(eval_slots))
        for idx in range(n_mats):
            if idx < len(eval_slots) and eval_slots[idx].link == "OBJECT":
                mats.append(eval_slots[idx].material)
            elif idx < len(mesh.materials):
                mats.append(mesh.materials[idx])
            elif idx < len(eval_slots):
                mats.append(eval_slots[idx].material)
        return local_polys, local_polylines, local_skipped, mats
    finally:
        eval_obj.to_mesh_clear()


def _extract_mesh_geometry(
    obj,
    transform,
    stats,
    depsgraph=None,
    local_mesh_cache=None,
    mat_spec_fn=None,
):
    """Extracts ``(faces, polylines)`` from ``obj`` transformed by 4x4 metre
    matrix ``transform`` into inches."""
    local_polys, local_polylines, local_skipped, mats = _get_mesh_geometry_and_materials(
        obj, depsgraph, local_mesh_cache
    )
    stats["faces_skipped"] += local_skipped
    to_pt = lambda co: _world_point(transform, co)  # noqa: E731
    faces = []
    if local_polys:
        resolve_mat = mat_spec_fn if mat_spec_fn is not None else _material_spec
        specs = [resolve_mat(m) for m in mats]
        faces, skipped = _polys_to_faces(local_polys, specs, to_pt)
        stats["faces_skipped"] += skipped
    polylines = _polylines_to_inches(local_polylines, to_pt) if local_polylines else []
    return faces, polylines


def _try_invert(m4):
    try:
        return m4.inverted()
    except ValueError:
        return None


def _faces_max_radius_in(faces) -> float:
    max_r_sq = 0.0
    for pts, _spec, _lay in faces:
        for px, py, pz in pts:
            r_sq = px * px + py * py + pz * pz
            if r_sq > max_r_sq:
                max_r_sq = r_sq
    return math.sqrt(max_r_sq)


def _m3_scale_bound(m3) -> float:
    if m3 is None:
        return 1.0
    r0 = m3[0] * m3[0] + m3[1] * m3[1] + m3[2] * m3[2]
    r1 = m3[3] * m3[3] + m3[4] * m3[4] + m3[5] * m3[5]
    r2 = m3[6] * m3[6] + m3[7] * m3[7] + m3[8] * m3[8]
    return math.sqrt(max(r0, r1, r2))


def _polylines_max_radius_in(polylines) -> float:
    max_r_sq = 0.0
    for pts, _closed, _lay in polylines:
        for px, py, pz in pts:
            r_sq = px * px + py * py + pz * pz
            if r_sq > max_r_sq:
                max_r_sq = r_sq
    return math.sqrt(max_r_sq)


def _compute_def_max_radius_in(faces, children, definitions, polylines=()) -> float:
    max_r = max(_faces_max_radius_in(faces), _polylines_max_radius_in(polylines))
    for child_key, _iname, m3, tr, _lay, _hidden in children:
        child_r = definitions[child_key]["max_radius_in"]
        tr_len = math.sqrt(tr[0] * tr[0] + tr[1] * tr[1] + tr[2] * tr[2])
        bound = tr_len + _m3_scale_bound(m3) * child_r
        if bound > max_r:
            max_r = bound
    return max_r


def _is_identity_matrix(m4, radius_in: float = 0.0, rot_tol=1e-4, trans_tol_m=1e-4) -> bool:
    radius_m = radius_in * INCHES_TO_METRES
    eff_rot_tol = min(rot_tol, trans_tol_m / max(1.0, radius_m))
    ident = mathutils.Matrix.Identity(4)
    for r in range(4):
        for c in range(4):
            limit = trans_tol_m if c == 3 and r < 3 else eff_rot_tol
            if abs(m4[r][c] - ident[r][c]) > limit:
                return False
    return True


def _matrix_to_skp_args(m4):
    """Converts a 4x4 SketchUp Z-up metre matrix into ``(matrix3x3, translation_in)``
    as expected by ``SkpBuilder.add_instance`` (row-major 3x3 + inch translation)."""
    m3 = (
        float(m4[0][0]), float(m4[0][1]), float(m4[0][2]),
        float(m4[1][0]), float(m4[1][1]), float(m4[1][2]),
        float(m4[2][0]), float(m4[2][1]), float(m4[2][2]),
    )
    ident3 = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    if all(abs(a - b) <= 1e-6 for a, b in zip(m3, ident3)):
        m3 = None
    tr = (
        float(m4[0][3] * METRES_TO_INCHES),
        float(m4[1][3] * METRES_TO_INCHES),
        float(m4[2][3] * METRES_TO_INCHES),
    )
    return m3, tr


def _instance_name_for(
    empty_obj,
    def_base_name: str,
    is_imported: bool = False,
    all_object_names=None,
) -> str:
    """Returns the SketchUp instance name for ``empty_obj``, or ``""`` when
    the Empty only carries its definition's name (with optional ``.001`` /
    ``.1000+`` Blender duplicate suffix) - SketchUp stores unnamed instances as
    ``""`` rather than baking the definition's name into the instance."""
    raw_name = empty_obj.name
    if not raw_name or raw_name == def_base_name:
        return ""
    m = _BLENDER_DUP_SUFFIX_RE.match(raw_name)
    if m and m.group(1) == def_base_name:
        return ""
    if all_object_names is None:
        all_object_names = bpy.data.objects
    if is_imported:
        base = _strip_blender_dup_suffix(raw_name, all_object_names)
        if _is_lines_name(raw_name):
            base = _strip_lines_suffix(base)
        if not base or base == def_base_name or re.match(r"^(?:mesh|curve|Component)_\d+$", base):
            return ""
        return base
    if m and m.group(1) and f"{m.group(1)}.001" in all_object_names and m.group(1) in all_object_names:
        return m.group(1)
    return raw_name


def _faces_approx_equal(faces_a, faces_b, pos_tol_in=2e-3) -> bool:
    if faces_a is faces_b:
        return True
    if len(faces_a) != len(faces_b):
        return False
    for fa, fb in zip(faces_a, faces_b):
        if fa is fb:
            continue
        pts_a, spec_a, lay_a = fa
        pts_b, spec_b, lay_b = fb
        if len(pts_a) != len(pts_b):
            return False
        if len(getattr(pts_a, "holes", ())) != len(getattr(pts_b, "holes", ())):
            return False
        if (getattr(pts_a, "uv", None) is None) != (getattr(pts_b, "uv", None) is None):
            return False
        if (getattr(pts_a, "back_uv", None) is None) != (getattr(pts_b, "back_uv", None) is None):
            return False
        if _spec_identity(spec_a) != _spec_identity(spec_b):
            return False
        if (lay_a or "") != (lay_b or ""):
            return False
        for pa, pb in zip(pts_a, pts_b):
            if (
                abs(pa[0] - pb[0]) > pos_tol_in
                or abs(pa[1] - pb[1]) > pos_tol_in
                or abs(pa[2] - pb[2]) > pos_tol_in
            ):
                return False
    return True


def _faces_exact_key(faces):
    """Hashable identity of a face list. Copies made by the importer have exactly
    the same coordinates, and a tolerance in the mesh's own frame would swallow an
    edit that a scaled placement makes visible (0.0015 in at 100x is 0.15 in)."""
    return tuple(
        (
            tuple(pts),
            tuple(tuple(h) for h in getattr(pts, "holes", ())),
            tuple(getattr(pts, "uv", None) or ()),
            tuple(getattr(pts, "back_uv", None) or ()),
            _spec_identity(spec),
            layer or "",
        )
        for pts, spec, layer in faces
    )


def _polylines_approx_equal(pl_a, pl_b, pos_tol_in=2e-3) -> bool:
    if pl_a is pl_b:
        return True
    if len(pl_a) != len(pl_b):
        return False
    for (pts_a, closed_a, lay_a), (pts_b, closed_b, lay_b) in zip(pl_a, pl_b):
        if len(pts_a) != len(pts_b) or bool(closed_a) != bool(closed_b):
            return False
        if (lay_a or "") != (lay_b or ""):
            return False
        for pa, pb in zip(pts_a, pts_b):
            if (
                abs(pa[0] - pb[0]) > pos_tol_in
                or abs(pa[1] - pb[1]) > pos_tol_in
                or abs(pa[2] - pb[2]) > pos_tol_in
            ):
                return False
    return True


def _polylines_exact_key(polylines):
    return tuple((tuple(pts), bool(closed), layer or "") for pts, closed, layer in polylines)


def _children_approx_equal(
    ch_a,
    ch_b,
    definitions,
    rot_tol=2e-4,
    pos_tol_in=2e-3,
) -> bool:
    """Compares two child-instance lists for definition deduplication, scaling
    the allowed 3x3 matrix tolerance with each child definition's radius so a
    100 m beam rotated by 1.9e-4 rad is never merged with an unrotated one, and
    ignoring child instance names so Blender's auto-numbered child Empties do
    not split identical definitions (#28)."""
    if len(ch_a) != len(ch_b):
        return False
    ident3 = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    for (dk_a, _in_a, m3_a, tr_a, lay_a, hid_a), (dk_b, _in_b, m3_b, tr_b, lay_b, hid_b) in zip(ch_a, ch_b):
        if dk_a != dk_b or (lay_a or "") != (lay_b or "") or hid_a != hid_b:
            return False
        child_r = definitions[dk_a]["max_radius_in"] if dk_a in definitions else 1.0
        eff_rot_tol = min(rot_tol, pos_tol_in / max(1.0, child_r))
        ra = m3_a or ident3
        rb = m3_b or ident3
        if any(abs(a - b) > eff_rot_tol for a, b in zip(ra, rb)):
            return False
        if (
            abs(tr_a[0] - tr_b[0]) > pos_tol_in
            or abs(tr_a[1] - tr_b[1]) > pos_tol_in
            or abs(tr_a[2] - tr_b[2]) > pos_tol_in
        ):
            return False
    return True


def _is_collection_empty(obj) -> bool:
    return (
        obj.type == "EMPTY"
        and obj.instance_type == "COLLECTION"
        and obj.instance_collection is not None
    )


def _is_group_empty(obj) -> bool:
    return (
        obj.type == "EMPTY"
        and not _is_collection_empty(obj)
        and "sketchup_definition" in obj
    )


def _iter_collection_objects(coll):
    """Yields unique viewport-enabled objects in ``coll`` and its
    viewport-enabled child collections (matching Blender's collection-instance
    evaluation)."""
    seen = set()

    def walk(c):
        if c.hide_viewport:
            return
        for o in c.objects:
            if o.hide_viewport:
                continue
            ptr = o.as_pointer()
            if ptr not in seen:
                seen.add(ptr)
                yield o
        for ch in c.children:
            yield from walk(ch)

    yield from walk(coll)


def _truncate_utf16(text: str, max_units: int = 240) -> str:
    """Truncates ``text`` so its UTF-16LE encoding is at most ``max_units``
    code units (SketchUp's scene name limit is 254 UTF-16 code units)."""
    if len(text.encode("utf-16-le")) // 2 <= max_units:
        return text
    out = []
    units = 0
    for ch in text:
        u = len(ch.encode("utf-16-le")) // 2
        if units + u > max_units:
            break
        out.append(ch)
        units += u
    return "".join(out)


def _is_scenes_collection_name(name: str, all_collection_names) -> bool:
    return _strip_blender_dup_suffix(name, all_collection_names) == "Scenes"


def _collect_scene_cameras(view_layer, all_collection_names, explicit_selection=False, selected_ptrs=()):
    """Returns visible Blender ``CAMERA`` objects linked inside any shown
    ``Scenes`` collection (or subcollection beneath it), preserving collection
    and object order."""
    cameras = []
    seen = set()

    def walk(lc, in_scenes=False):
        if lc.exclude or lc.hide_viewport or lc.collection.hide_viewport:
            return
        here_in_scenes = in_scenes or _is_scenes_collection_name(lc.collection.name, all_collection_names)
        if here_in_scenes:
            for obj in lc.collection.objects:
                if obj.type != "CAMERA" or obj.data is None:
                    continue
                ptr = obj.as_pointer()
                if ptr in seen:
                    continue
                if explicit_selection:
                    if ptr not in selected_ptrs:
                        continue
                elif not obj.visible_get() or obj.hide_viewport:
                    continue
                seen.add(ptr)
                cameras.append(obj)
        for ch in lc.children:
            walk(ch, here_in_scenes)

    walk(view_layer.layer_collection)
    return cameras


def _camera_to_skp_scene(cam_obj, scene, all_object_names):
    """Converts one Blender Camera object into SketchUp ``add_scene`` kwargs
    ``(name, eye_in, target_in, up, perspective, fov_deg, ortho_height_in)``,
    or ``None`` if its transform is degenerate."""
    cam_data = cam_obj.data
    if cam_data is None:
        return None
    mw = cam_obj.matrix_world
    eye_m = mw.translation
    m3 = mw.to_3x3()
    # A Blender camera looks down local -Z with local +Y as up.
    forward = -(m3 @ mathutils.Vector((0.0, 0.0, 1.0)))
    if forward.length <= 1e-12:
        return None
    forward.normalize()
    up_raw = m3 @ mathutils.Vector((0.0, 1.0, 0.0))
    up_ortho = up_raw - forward * up_raw.dot(forward)
    up_scale = up_ortho.length
    if up_scale <= 1e-9:
        fallback = (
            mathutils.Vector((0.0, 1.0, 0.0)) if abs(forward.z) > 0.9 else mathutils.Vector((0.0, 0.0, 1.0))
        )
        up_ortho = fallback - forward * fallback.dot(forward)
        up_scale = 1.0
    up = up_ortho.normalized()

    eye_in = (
        float(eye_m.x * METRES_TO_INCHES),
        float(eye_m.y * METRES_TO_INCHES),
        float(eye_m.z * METRES_TO_INCHES),
    )
    target_dist_in = 100.0
    target_in = (
        eye_in[0] + float(forward.x) * target_dist_in,
        eye_in[1] + float(forward.y) * target_dist_in,
        eye_in[2] + float(forward.z) * target_dist_in,
    )
    up_tup = (float(up.x), float(up.y), float(up.z))

    perspective = cam_data.type != "ORTHO"
    fov_deg = 35.0
    ortho_height_in = 200.0
    try:
        vf = cam_data.view_frame(scene=scene)
        v_span = max(v.y for v in vf) - min(v.y for v in vf)
        depth = abs(vf[0].z)
    except Exception:  # noqa: BLE001
        v_span = 0.0
        depth = 0.0

    if perspective:
        if cam_data.sensor_fit == "VERTICAL" and 0.0 < cam_data.angle < math.pi:
            fov_deg = math.degrees(cam_data.angle)
        elif v_span > 1e-9 and depth > 1e-9:
            fov_deg = math.degrees(2.0 * math.atan2(v_span * 0.5, depth))
        elif 0.0 < cam_data.angle_y < math.pi:
            fov_deg = math.degrees(cam_data.angle_y)
        fov_deg = min(max(float(fov_deg), 1e-3), 179.999)
    else:
        if cam_data.sensor_fit == "VERTICAL" and cam_data.ortho_scale > 0.0:
            ortho_h_m = cam_data.ortho_scale * up_scale
        elif v_span > 1e-9:
            ortho_h_m = v_span * up_scale
        elif cam_data.ortho_scale > 0.0:
            ortho_h_m = cam_data.ortho_scale * up_scale
        else:
            ortho_h_m = 200.0 * INCHES_TO_METRES
        ortho_height_in = max(float(ortho_h_m * METRES_TO_INCHES), 1e-6)

    raw_name = _strip_blender_dup_suffix(cam_obj.name, all_object_names) or cam_obj.name or "Scene"
    return raw_name, eye_in, target_in, up_tup, perspective, fov_deg, ortho_height_in


def _shown_collection_names(view_layer):
    """Names of the collections the view layer shows: not excluded, and
    neither they nor a parent collection hidden."""
    names = set()

    def walk(lc):
        if lc.exclude or lc.hide_viewport or lc.collection.hide_viewport:
            return
        names.add(lc.collection.name)
        for ch in lc.children:
            walk(ch)

    walk(view_layer.layer_collection)
    return names


def _is_sketchup_hidden(obj) -> bool:
    """A placement imported hidden with SketchUp's Hide (``sketchup_hidden``)
    and still hidden in Blender."""
    return bool(obj.get("sketchup_hidden")) and (obj.hide_viewport or obj.hide_get())


def _is_imported_text_annotation(obj) -> bool:
    return (
        obj.type == "FONT"
        and obj.data is not None
        and obj.get("sketchup_annotation") in ("leader_text", "point_text")
    )


def _is_imported_dimension_annotation(obj) -> bool:
    return (
        obj.type == "CURVE"
        and obj.data is not None
        and obj.get("sketchup_annotation") == "dimension_line"
    )


def _is_imported_annotation(obj) -> bool:
    return _is_imported_text_annotation(obj) or _is_imported_dimension_annotation(obj)


def _read_vec3_prop(raw):
    if raw is None or isinstance(raw, (str, bytes)):
        return None
    try:
        vals = tuple(float(v) for v in raw)
    except (TypeError, ValueError):
        return None
    if len(vals) != 3 or not all(math.isfinite(v) for v in vals):
        return None
    return mathutils.Vector(vals)


def _format_imported_dim_label(raw_text: str, dist_m: float) -> str:
    num = f"{dist_m:.4f}".rstrip("0").rstrip(".")
    formatted = f"{num or '0'} m"
    stripped = (raw_text or "").strip()
    if not stripped:
        return formatted
    if "<>" in raw_text:
        return raw_text.replace("<>", formatted).strip()
    return stripped


def _extract_text_annotation(obj, inv_skp_m, layer_name, hidden):
    """Converts one imported Blender text annotation into
    ``(text_str, point_in, leader_in, display_leader, layer_name, hidden)``,
    transformed into the owning definition's local SketchUp inches (or world
    inches when ``inv_skp_m`` is ``None``)."""
    if not _is_imported_text_annotation(obj):
        return None
    text_str = str(obj.data.body or "")
    kind = obj.get("sketchup_annotation")
    label_world_m = obj.matrix_world.translation.copy()
    if kind == "leader_text":
        anchor_prop = _read_vec3_prop(obj.get("sketchup_anchor_m"))
        anchor_world_m = anchor_prop if anchor_prop is not None else label_world_m
    else:
        anchor_world_m = label_world_m

    if inv_skp_m is not None:
        anchor_local_m = inv_skp_m @ anchor_world_m
        label_local_m = inv_skp_m @ label_world_m
    else:
        anchor_local_m = anchor_world_m
        label_local_m = label_world_m

    point_in = (
        float(anchor_local_m.x * METRES_TO_INCHES),
        float(anchor_local_m.y * METRES_TO_INCHES),
        float(anchor_local_m.z * METRES_TO_INCHES),
    )
    leader_vec = (label_local_m - anchor_local_m) * METRES_TO_INCHES
    display_leader = (kind == "leader_text") and (leader_vec.length > 1e-6)
    leader_in = (
        (float(leader_vec.x), float(leader_vec.y), float(leader_vec.z))
        if display_leader
        else (0.0, 0.0, 0.0)
    )
    if not all(math.isfinite(c) for c in point_in + leader_in):
        return None
    return (text_str, point_in, leader_in, display_leader, layer_name, bool(hidden))


def _extract_dimension_annotation(line_obj, children_of, inv_skp_m, layer_name, hidden):
    """Converts one imported Blender linear-dimension pair into
    ``(p1_in, p2_in, offset_in, text_override, layer_name, hidden)``,
    transformed into the owning definition's local SketchUp inches (or world
    inches when ``inv_skp_m`` is ``None``)."""
    if not _is_imported_dimension_annotation(line_obj):
        return None
    splines = list(line_obj.data.splines)
    mw = line_obj.matrix_world
    if len(splines) >= 3 and len(splines[1].points) >= 2 and len(splines[2].points) >= 2:
        p1_world_m = mw @ mathutils.Vector(splines[1].points[0].co[:3])
        d1_world_m = mw @ mathutils.Vector(splines[1].points[1].co[:3])
        p2_world_m = mw @ mathutils.Vector(splines[2].points[0].co[:3])
        offset_world_m = d1_world_m - p1_world_m
    elif len(splines) >= 1 and len(splines[0].points) >= 2:
        p1_world_m = mw @ mathutils.Vector(splines[0].points[0].co[:3])
        p2_world_m = mw @ mathutils.Vector(splines[0].points[1].co[:3])
        offset_world_m = mathutils.Vector((0.0, 0.0, 0.0))
    else:
        p1_world_m = _read_vec3_prop(line_obj.get("sketchup_start_m"))
        p2_world_m = _read_vec3_prop(line_obj.get("sketchup_end_m"))
        if p1_world_m is None or p2_world_m is None:
            return None
        offset_world_m = mathutils.Vector((0.0, 0.0, 0.0))

    if inv_skp_m is not None:
        p1_local_m = inv_skp_m @ p1_world_m
        p2_local_m = inv_skp_m @ p2_world_m
        d1_local_m = inv_skp_m @ (p1_world_m + offset_world_m)
        offset_local_m = d1_local_m - p1_local_m
    else:
        p1_local_m = p1_world_m
        p2_local_m = p2_world_m
        offset_local_m = offset_world_m

    if (p2_local_m - p1_local_m).length <= 1e-9:
        return None

    p1_in = (
        float(p1_local_m.x * METRES_TO_INCHES),
        float(p1_local_m.y * METRES_TO_INCHES),
        float(p1_local_m.z * METRES_TO_INCHES),
    )
    p2_in = (
        float(p2_local_m.x * METRES_TO_INCHES),
        float(p2_local_m.y * METRES_TO_INCHES),
        float(p2_local_m.z * METRES_TO_INCHES),
    )
    offset_in = (
        float(offset_local_m.x * METRES_TO_INCHES),
        float(offset_local_m.y * METRES_TO_INCHES),
        float(offset_local_m.z * METRES_TO_INCHES),
    )
    if not all(math.isfinite(c) for c in p1_in + p2_in + offset_in):
        return None
    if math.hypot(*offset_in) <= 1e-4:
        offset_in = (0.0, 0.0, 0.0)

    text_override = ""
    for ch in children_of(line_obj):
        if ch.type == "FONT" and ch.data is not None and ch.get("sketchup_annotation") == "dimension_text":
            raw_override = str(ch.get("sketchup_text_override", "") or "")
            try:
                orig_dist_m = float(ch.get("sketchup_distance_m", 0.0) or 0.0)
            except (TypeError, ValueError):
                orig_dist_m = 0.0
            body = str(ch.data.body or "")
            if body == _format_imported_dim_label(raw_override, orig_dist_m):
                text_override = raw_override
            else:
                text_override = body
            break

    return (p1_in, p2_in, offset_in, text_override, layer_name, bool(hidden))


def _texts_approx_equal(texts_a, texts_b, tol: float = 1e-2) -> bool:
    if len(texts_a) != len(texts_b):
        return False

    def sort_key(t):
        s, p, ld, dl, ln, hid = t
        return (s, ln or "", dl, hid, round(p[0], 1), round(p[1], 1), round(p[2], 1))

    for a, b in zip(sorted(texts_a, key=sort_key), sorted(texts_b, key=sort_key)):
        if a[0] != b[0] or a[3] != b[3] or a[4] != b[4] or a[5] != b[5]:
            return False
        if any(abs(x - y) > tol for x, y in zip(a[1] + a[2], b[1] + b[2])):
            return False
    return True


def _dims_approx_equal(dims_a, dims_b, tol: float = 1e-2) -> bool:
    if len(dims_a) != len(dims_b):
        return False

    def sort_key(d):
        p1, p2, ov, txt, ln, hid = d
        return (txt, ln or "", hid, round(p1[0], 1), round(p1[1], 1), round(p1[2], 1), round(p2[0], 1))

    for a, b in zip(sorted(dims_a, key=sort_key), sorted(dims_b, key=sort_key)):
        if a[3] != b[3] or a[4] != b[4] or a[5] != b[5]:
            return False
        if any(abs(x - y) > tol for x, y in zip(a[0] + a[1] + a[2], b[0] + b[1] + b[2])):
            return False
    return True


def _world_relative_fallback(ancestor_obj, desc_obj):
    inv = _try_invert(ancestor_obj.matrix_world)
    if inv is not None:
        return inv @ desc_obj.matrix_world
    return ancestor_obj.matrix_world.inverted_safe() @ desc_obj.matrix_world


def _parent_relative_blender_matrix(ancestor_obj, desc_obj):
    """Computes ``ancestor_obj.matrix_world^-1 @ desc_obj.matrix_world`` from
    ``matrix_parent_inverse @ matrix_basis`` along the parent chain whenever
    that chain agrees with ``desc_obj.matrix_world``, falling back to
    ``matrix_world`` whenever constraints, Follow Path curves, or drivers move
    the object (#28)."""
    steps = []
    cur = desc_obj
    while cur is not None and cur != ancestor_obj:
        if cur.parent is None or cur.parent_type != "OBJECT" or len(cur.constraints) > 0:
            return _world_relative_fallback(ancestor_obj, desc_obj)
        steps.append(cur.matrix_parent_inverse @ cur.matrix_basis)
        cur = cur.parent
    if cur != ancestor_obj:
        return _world_relative_fallback(ancestor_obj, desc_obj)
    rel = mathutils.Matrix.Identity(4)
    for step_m in reversed(steps):
        rel = rel @ step_m
    mw_desc = desc_obj.matrix_world
    pred_world = ancestor_obj.matrix_world @ rel
    for r in range(4):
        for c in range(4):
            ref_mag = max(1.0, abs(mw_desc[r][c]))
            if abs(pred_world[r][c] - mw_desc[r][c]) > 1e-4 * ref_mag:
                return _world_relative_fallback(ancestor_obj, desc_obj)
    return rel


def export_skp(filepath, context):
    """Exports selected (or all visible) objects to a new .skp file at
    ``filepath``, preserving collection instances and imported hierarchy groups
    as SketchUp component definitions and instances (#28) while exporting plain
    mesh objects as loose root geometry."""
    from openskp import create

    depsgraph = context.evaluated_depsgraph_get()
    local_mesh_cache = {}
    all_object_names = {o.name for o in bpy.data.objects}
    all_collection_names = {c.name for c in bpy.data.collections}
    all_material_names = {m.name for m in bpy.data.materials}
    all_mesh_names = {m.name for m in bpy.data.meshes}

    # Build O(1) parent -> children and object -> collection-names maps once per
    # export (Object.children and Object.users_collection scan the whole blend
    # file linearly on each access, making large scenes quadratic).
    children_by_ptr = {}
    for o in context.scene.objects:
        p = o.parent
        if p is not None:
            children_by_ptr.setdefault(p.as_pointer(), []).append(o)

    def children_of(parent_obj):
        return children_by_ptr.get(parent_obj.as_pointer(), ())

    user_colls_by_ptr = {}

    def record_coll_tree(c):
        cname = c.name
        for o in c.objects:
            lst = user_colls_by_ptr.setdefault(o.as_pointer(), [])
            if cname not in lst:
                lst.append(cname)

    record_coll_tree(context.scene.collection)
    parent_coll_by_name = {}
    for c in bpy.data.collections:
        record_coll_tree(c)
        for ch_coll in c.children:
            parent_coll_by_name.setdefault(ch_coll.name, c.name)

    shown_coll_names = _shown_collection_names(context.view_layer)

    def in_shown_collection(o) -> bool:
        # A placement hidden by SketchUp's Hide is still left out when a hidden
        # tag collection hides it too.
        return any(c in shown_coll_names for c in user_colls_by_ptr.get(o.as_pointer(), ()))

    def is_exported_hidden(o) -> bool:
        return _is_sketchup_hidden(o) and in_shown_collection(o)

    (
        imported_roots,
        source_collections,
        imported_tag_collections,
        imported_meta_collections,
    ) = _collect_import_collections(all_collection_names)
    scene_collection_name = context.scene.collection.name

    mat_spec_cache = {}

    def cached_material_spec(mat):
        if mat is None:
            return None
        mptr = mat.as_pointer()
        if mptr not in mat_spec_cache:
            mat_spec_cache[mptr] = _material_spec(mat, all_material_names)
        return mat_spec_cache[mptr]

    coll_objects_cache = {}

    def coll_objects(coll):
        if coll.name not in coll_objects_cache:
            coll_objects_cache[coll.name] = tuple(_iter_collection_objects(coll))
        return coll_objects_cache[coll.name]

    selected_candidates = [
        o for o in context.selected_objects
        if o.type == "MESH" or _is_collection_empty(o) or _is_group_empty(o)
    ]
    selected_annots = []
    seen_sel_annot_ptrs = set()
    for o in context.selected_objects:
        ann = None
        if _is_imported_annotation(o):
            ann = o
        elif (
            o.get("sketchup_annotation") == "dimension_text"
            and o.parent is not None
            and _is_imported_dimension_annotation(o.parent)
        ):
            ann = o.parent
        if ann is not None and ann.as_pointer() not in seen_sel_annot_ptrs:
            seen_sel_annot_ptrs.add(ann.as_pointer())
            selected_annots.append(ann)

    selected_ptrs = {o.as_pointer() for o in context.selected_objects}
    explicit_selection = bool(selected_candidates or selected_annots)
    if explicit_selection:
        raw_candidates = selected_candidates
        raw_annots = selected_annots
    else:
        raw_candidates = [
            o for o in context.scene.objects
            if (o.type == "MESH" or _is_collection_empty(o) or _is_group_empty(o))
            and (o.visible_get() or is_exported_hidden(o))
        ]
        raw_annots = [
            o for o in context.scene.objects
            if _is_imported_annotation(o) and (o.visible_get() or is_exported_hidden(o))
        ]

    # Expand hierarchy descendants under any included imported group Empty,
    # walking through ALL intermediate object types — including hidden or
    # excluded nested group Empties — so active descendants below an inactive
    # intermediate group are never dropped.
    expanded = list(raw_candidates)
    seen_ptrs = {o.as_pointer() for o in expanded}
    active_annots = list(raw_annots)
    seen_annot_ptrs = {o.as_pointer() for o in active_annots}

    def is_child_included(ch, under_hidden=False) -> bool:
        if explicit_selection and ch.as_pointer() in selected_ptrs:
            return True
        # Inside a placement hidden by SketchUp's Hide, its content is hidden
        # too and is exported as that placement's content.
        if (under_hidden or _is_sketchup_hidden(ch)) and in_shown_collection(ch):
            return True
        return ch.visible_get() and not ch.hide_viewport

    def add_group_descendants(parent_obj, under_hidden=False):
        under_hidden = under_hidden or is_exported_hidden(parent_obj)
        for ch in children_of(parent_obj):
            if is_child_included(ch, under_hidden):
                ptr = ch.as_pointer()
                if ch.type == "MESH" or _is_collection_empty(ch) or _is_group_empty(ch):
                    if ptr not in seen_ptrs:
                        seen_ptrs.add(ptr)
                        expanded.append(ch)
                elif _is_imported_annotation(ch):
                    if ptr not in seen_annot_ptrs:
                        seen_annot_ptrs.add(ptr)
                        active_annots.append(ch)
            add_group_descendants(ch, under_hidden)

    def add_annotation_descendants(parent_obj, under_hidden=False):
        under_hidden = under_hidden or is_exported_hidden(parent_obj)
        for ch in children_of(parent_obj):
            if is_child_included(ch, under_hidden) and _is_imported_annotation(ch):
                ptr = ch.as_pointer()
                if ptr not in seen_annot_ptrs:
                    seen_annot_ptrs.add(ptr)
                    active_annots.append(ch)
            add_annotation_descendants(ch, under_hidden)

    for obj in list(raw_candidates):
        if _is_group_empty(obj):
            add_group_descendants(obj)
        elif _is_collection_empty(obj) or obj.type == "MESH":
            add_annotation_descendants(obj)

    # Identify all Collections referenced via collection-instance Empties
    # (including nested collection-instance Empties inside child collections).
    instanced_colls = set()
    coll_skp_def_hint = {}

    def mark_instanced_collection(coll, def_hint=None):
        if coll is None:
            return
        if def_hint and coll.name not in coll_skp_def_hint:
            coll_skp_def_hint[coll.name] = def_hint
        if coll.name in instanced_colls:
            return
        instanced_colls.add(coll.name)
        for o in coll_objects(coll):
            if _is_collection_empty(o):
                mark_instanced_collection(o.instance_collection, o.get("sketchup_definition"))

    for obj in expanded:
        if _is_collection_empty(obj):
            mark_instanced_collection(obj.instance_collection, obj.get("sketchup_definition"))

    has_any_instances = bool(instanced_colls)

    def is_definition_master_mesh(obj) -> bool:
        if obj.type != "MESH" or not has_any_instances:
            return False
        # A mesh that is visible in the View Layer itself is a real scene object
        # as well as part of a collection definition - never drop the original.
        if obj.visible_get():
            return False
        ucolls = user_colls_by_ptr.get(obj.as_pointer())
        if not ucolls:
            return False
        return all(
            cname in source_collections or cname in instanced_colls
            for cname in ucolls
        )

    active_objs = [o for o in expanded if not is_definition_master_mesh(o)]
    active_ptrs = {o.as_pointer() for o in active_objs}

    def has_active_group_ancestor(obj) -> bool:
        p = obj.parent
        while p is not None:
            if p.as_pointer() in active_ptrs and _is_group_empty(p):
                return True
            p = p.parent
        return False

    top_items = [o for o in active_objs if not has_active_group_ancestor(o)]

    stats = {
        "faces_written": 0,
        "faces_skipped": 0,
        "scenes_skipped": 0,
        "annotations_skipped": 0,
        "objects_skipped": 0,
        "objects_exported": 0,
        "materials_written": 0,
        "layers_written": 0,
        "definitions_written": 0,
        "instances_written": 0,
    }

    scene_cameras = _collect_scene_cameras(
        context.view_layer,
        all_collection_names,
        explicit_selection=explicit_selection,
        selected_ptrs=selected_ptrs,
    )
    scene_specs = []
    for cam_obj in scene_cameras:
        spec = _camera_to_skp_scene(cam_obj, context.scene, all_object_names)
        if spec is None:
            stats["scenes_skipped"] += 1
            print(f"openskp export: skipped scene {cam_obj.name!r}: degenerate camera transform")
            continue
        raw_hidden = cam_obj.get("sketchup_hidden_layers")
        if raw_hidden is None or isinstance(raw_hidden, (str, bytes)):
            hidden_names = ()
        else:
            try:
                hidden_names = tuple(str(x) for x in raw_hidden if x)
            except TypeError:
                hidden_names = ()
        scene_specs.append((*spec, hidden_names))

    obj_layer_cache = {}

    def layer_of(obj, own_container_colls=()):
        cache_key = (obj.as_pointer(), own_container_colls)
        if cache_key not in obj_layer_cache:
            ucolls = user_colls_by_ptr.get(obj.as_pointer(), ())
            obj_layer_cache[cache_key] = _object_layer_name(
                ucolls,
                scene_collection_name,
                imported_roots,
                source_collections,
                imported_tag_collections,
                imported_meta_collections,
                own_container_colls,
                all_collection_names,
            )
        return obj_layer_cache[cache_key]

    def annotation_layer_of(obj):
        """Resolves an annotation's SketchUp tag: ``import_skp`` places each
        annotation inside ``<Tag>/Annotations``, so an ``Annotations``
        subcollection walks up to its parent tag collection."""
        for cname in user_colls_by_ptr.get(obj.as_pointer(), ()):
            cur = cname
            visited_c = set()
            while cur is not None and cur not in visited_c:
                visited_c.add(cur)
                is_annot_sub = (
                    cur in imported_meta_collections
                    or (
                        _strip_blender_dup_suffix(cur, all_collection_names) == "Annotations"
                        and cur in parent_coll_by_name
                    )
                )
                if is_annot_sub:
                    cur = parent_coll_by_name.get(cur)
                    continue
                break
            if cur is None or cur in (scene_collection_name, "Collection"):
                continue
            if cur in imported_roots or cur in source_collections or cur in imported_meta_collections:
                continue
            tag = (
                _strip_blender_dup_suffix(cur, all_collection_names)
                if cur in imported_tag_collections
                else cur
            )
            return None if tag == "Layer0" else tag
        return None

    has_geom_subtree_cache = {}

    def has_geometry_in_subtree(obj) -> bool:
        ptr = obj.as_pointer()
        if ptr in has_geom_subtree_cache:
            return has_geom_subtree_cache[ptr]
        for ch in children_of(obj):
            if ch.type == "MESH" or _is_collection_empty(ch) or has_geometry_in_subtree(ch):
                has_geom_subtree_cache[ptr] = True
                return True
        has_geom_subtree_cache[ptr] = False
        return False

    def uses_skp_yup_frame(obj) -> bool:
        if obj.get("openskp_zup_frame", False):
            return False
        if _is_collection_empty(obj):
            return obj.instance_collection.name in source_collections
        if _is_group_empty(obj) and not has_geometry_in_subtree(obj):
            return False
        return "sketchup_definition" in obj

    def is_imported_curve_component_mesh(obj) -> bool:
        if obj.type != "MESH" or obj.data is None:
            return False
        if obj.get("sketchup_own_geometry", False) or not obj.get("openskp_zup_frame", False):
            return False
        if len(obj.data.polygons) > 0 or len(obj.data.edges) == 0:
            return False
        dname = _strip_blender_dup_suffix(obj.data.name, all_mesh_names)
        if not dname.endswith(" (lines)"):
            return False
        base = _strip_lines_suffix(dname)
        return bool(base) and base != "ROOT_MODEL"

    def is_linked_component_mesh(obj) -> bool:
        if obj.type != "MESH" or obj.data is None or obj.get("sketchup_own_geometry", False):
            return False
        return (
            bool(obj.get("sketchup_is_component", False))
            or bool(obj.get("sketchup_is_group", False))
            or ("sketchup_component_definition" in obj.data)
            or is_imported_curve_component_mesh(obj)
        )

    def coll_coord_matrix(coll):
        return _YUP_TO_ZUP if coll.name in source_collections else mathutils.Matrix.Identity(4)

    def empty_skp_world_matrix(empty_obj):
        if uses_skp_yup_frame(empty_obj):
            return empty_obj.matrix_world @ _ZUP_TO_YUP
        return empty_obj.matrix_world.copy()

    def collection_base_name(coll) -> str:
        if coll.name in coll_skp_def_hint and coll_skp_def_hint[coll.name]:
            return coll_skp_def_hint[coll.name]
        if coll.name in source_collections:
            base = _strip_blender_dup_suffix(coll.name, all_collection_names)
            return _strip_lines_suffix(base) if _is_lines_name(coll.name) else base
        return coll.name

    # Pair leaf component/group "(lines)" placements with their matching mesh
    # placement so a SketchUp definition containing both faces and loose edges
    # exports as ONE SketchUp component definition instead of two.
    paired_curve_by_mesh_ptr = {}
    consumed_curve_ptrs = set()

    def _same_skp_world(obj_a, obj_b) -> bool:
        ma = empty_skp_world_matrix(obj_a)
        mb = empty_skp_world_matrix(obj_b)
        inv = _try_invert(ma)
        if inv is None:
            return False
        return _is_identity_matrix(inv @ mb, radius_in=1.0)

    mesh_empties_by_parent = {}
    group_meshes_by_parent = {}
    for o in active_objs:
        pptr = o.parent.as_pointer() if o.parent is not None else None
        if (
            _is_collection_empty(o)
            and o.instance_collection.name in source_collections
            and not _is_lines_name(o.instance_collection.name)
            and collection_base_name(o.instance_collection) != "ROOT_MODEL"
        ):
            mesh_empties_by_parent.setdefault(pptr, []).append(o)
        elif (
            o.type == "MESH"
            and o.data is not None
            and o.get("sketchup_is_group", False)
            and not o.get("sketchup_own_geometry", False)
            and len(o.data.polygons) > 0
        ):
            group_meshes_by_parent.setdefault(pptr, []).append(o)

    for o in active_objs:
        # (a) Collection-instance "(lines)" sibling of a leaf mesh Empty
        if (
            _is_collection_empty(o)
            and o.instance_collection.name in source_collections
            and _is_lines_name(o.instance_collection.name)
            and collection_base_name(o.instance_collection) != "ROOT_MODEL"
        ):
            c_def = o.get("sketchup_definition") or collection_base_name(o.instance_collection)
            if (
                o.parent is not None
                and o.parent.as_pointer() in active_ptrs
                and _is_group_empty(o.parent)
                and c_def == (o.parent.get("sketchup_definition") or o.parent.name or "Group")
                and layer_of(o) == layer_of(o.parent)
                and _same_skp_world(o.parent, o)
            ):
                continue
            pptr = o.parent.as_pointer() if o.parent is not None else None
            c_guid = o.get("sketchup_guid")
            c_layer = layer_of(o)
            c_hid = is_exported_hidden(o)
            for cand in mesh_empties_by_parent.get(pptr, ()):
                cptr = cand.as_pointer()
                if cptr in paired_curve_by_mesh_ptr:
                    continue
                m_def = cand.get("sketchup_definition") or collection_base_name(cand.instance_collection)
                if m_def != c_def:
                    continue
                if c_guid and cand.get("sketchup_guid") and cand.get("sketchup_guid") != c_guid:
                    continue
                if layer_of(cand) != c_layer or is_exported_hidden(cand) != c_hid:
                    continue
                if _same_skp_world(cand, o):
                    paired_curve_by_mesh_ptr[cptr] = o
                    consumed_curve_ptrs.add(o.as_pointer())
                    break
            continue

        # (b) Linked-duplicates leaf component: "(lines)" MESH parented directly under its face MESH
        if (
            o.type == "MESH"
            and o.data is not None
            and o.parent is not None
            and o.parent.as_pointer() in active_ptrs
            and is_linked_component_mesh(o.parent)
            and len(o.data.polygons) == 0
            and len(o.data.edges) > 0
            and o.get("openskp_zup_frame", False)
            and _is_lines_name(o.data.name)
        ):
            mobj = o.parent
            mptr = mobj.as_pointer()
            if (
                mptr not in paired_curve_by_mesh_ptr
                and layer_of(o) == layer_of(mobj)
                and is_exported_hidden(o) == is_exported_hidden(mobj)
                and _is_identity_matrix(_parent_relative_blender_matrix(mobj, o), radius_in=1.0)
            ):
                paired_curve_by_mesh_ptr[mptr] = o
                consumed_curve_ptrs.add(o.as_pointer())
            continue

        # (c) Linked-duplicates leaf group: "(lines)" group MESH sibling of face group MESH
        if (
            o.type == "MESH"
            and o.data is not None
            and o.get("sketchup_is_group", False)
            and not o.get("sketchup_own_geometry", False)
            and len(o.data.polygons) == 0
            and len(o.data.edges) > 0
        ):
            pptr = o.parent.as_pointer() if o.parent is not None else None
            c_def = o.get("sketchup_definition")
            c_guid = o.get("sketchup_guid")
            c_layer = layer_of(o)
            c_hid = is_exported_hidden(o)
            for cand in group_meshes_by_parent.get(pptr, ()):
                cptr = cand.as_pointer()
                if cptr in paired_curve_by_mesh_ptr:
                    continue
                if c_def and cand.get("sketchup_definition") and cand.get("sketchup_definition") != c_def:
                    continue
                if c_guid and cand.get("sketchup_guid") and cand.get("sketchup_guid") != c_guid:
                    continue
                if layer_of(cand) != c_layer or is_exported_hidden(cand) != c_hid:
                    continue
                if _same_skp_world(cand, o):
                    paired_curve_by_mesh_ptr[cptr] = o
                    consumed_curve_ptrs.add(o.as_pointer())
                    break

    top_items = [o for o in top_items if o.as_pointer() not in consumed_curve_ptrs]

    # Ordered bottom-up component definitions:
    # def_key -> {"base_name": str, "name": str, "faces": [(pts, spec, lname)],
    #             "polylines": [(pts, closed, lname)],
    #             "children": [(child_key, inst_name, m3, tr, layer_name, hidden)],
    #             "max_radius_in": float}
    definitions = {}
    def_order = []
    used_def_names = set()
    coll_def_cache = {}
    coll_geom_cache = {}
    coll_own_radius_cache = {}
    visiting_colls = set()
    linked_mesh_def_cache = {}
    mesh_def_by_geom = {}
    own_mesh_geom_cache = {}
    own_mesh_radius_cache = {}

    def alloc_def_name(base_name: str) -> str:
        clean = base_name or "Component"
        if clean not in used_def_names:
            used_def_names.add(clean)
            return clean
        idx = 1
        while f"{clean}#{idx}" in used_def_names:
            idx += 1
        candidate = f"{clean}#{idx}"
        used_def_names.add(candidate)
        return candidate

    def linked_mesh_base_name(obj) -> str:
        hint = obj.get("sketchup_definition") or obj.data.get("sketchup_component_definition")
        if hint:
            return str(hint)
        if obj.get("sketchup_is_group", False):
            base = _strip_blender_dup_suffix(obj.name, all_object_names)
            if _is_lines_name(obj.name):
                base = _strip_lines_suffix(base)
            return base or "Group"
        base = _strip_blender_dup_suffix(obj.data.name, all_mesh_names)
        if _is_lines_name(obj.data.name):
            base = _strip_lines_suffix(base)
        return base or "Component"

    def _object_unmodified_specs(obj):
        mats = [slot.material for slot in obj.material_slots]
        if not mats and obj.data.materials:
            mats = list(obj.data.materials)
        specs = [cached_material_spec(m) for m in mats]
        specs_key = tuple(s[0] if s is not None else None for s in specs)
        return specs, specs_key

    def _local_geom_to_inches(local_polys, local_polylines, specs, geom_layer=None):
        to_in = lambda co: (co.x * METRES_TO_INCHES, co.y * METRES_TO_INCHES, co.z * METRES_TO_INCHES)  # noqa: E731
        faces, skipped = _polys_to_faces(local_polys, specs, to_in) if local_polys else ([], 0)
        polylines = _polylines_to_inches(local_polylines, to_in) if local_polylines else []
        return (
            [(face, spec, geom_layer) for face, spec in faces],
            [(pts, closed, geom_layer) for pts, closed in polylines],
            skipped,
        )

    def extract_own_mesh_geometry_cached(ch, own_geom_layer):
        specs, specs_key = _object_unmodified_specs(ch)
        cache_key = (ch.data.as_pointer(), specs_key, own_geom_layer)
        if cache_key in own_mesh_geom_cache:
            return own_mesh_geom_cache[cache_key], own_mesh_radius_cache[cache_key]
        local_polys, local_polylines, local_skipped, _ = _get_mesh_geometry_and_materials(
            ch, depsgraph, local_mesh_cache
        )
        faces_list, polylines_list, area_skipped = _local_geom_to_inches(
            local_polys, local_polylines, specs, own_geom_layer
        )
        stats["faces_skipped"] += local_skipped + area_skipped
        geom_tup = (tuple(faces_list), tuple(polylines_list))
        radius_in = max(_faces_max_radius_in(geom_tup[0]), _polylines_max_radius_in(geom_tup[1]))
        own_mesh_geom_cache[cache_key] = geom_tup
        own_mesh_radius_cache[cache_key] = radius_in
        return geom_tup, radius_in

    def resolve_linked_mesh_def(obj):
        is_group_mesh = bool(obj.get("sketchup_is_group", False))
        paired_curve = paired_curve_by_mesh_ptr.get(obj.as_pointer())
        has_mods = bool(obj.modifiers) or bool(paired_curve and paired_curve.modifiers)

        if not has_mods:
            specs, specs_key = _object_unmodified_specs(obj)
            pc_ptr = paired_curve.data.as_pointer() if paired_curve is not None and paired_curve.data is not None else None
            ptr_key = (obj.data.as_pointer(), specs_key, pc_ptr)
            if ptr_key in linked_mesh_def_cache:
                return linked_mesh_def_cache[ptr_key]

            local_polys, local_polylines, local_skipped, _ = _get_mesh_geometry_and_materials(
                obj, depsgraph, local_mesh_cache
            )
            faces, polylines, area_skipped = _local_geom_to_inches(local_polys, local_polylines, specs, None)
            if paired_curve is not None:
                _pp, pc_local_pl, _ps, _pm = _get_mesh_geometry_and_materials(
                    paired_curve, depsgraph, local_mesh_cache
                )
                if pc_local_pl:
                    to_in = lambda co: (co.x * METRES_TO_INCHES, co.y * METRES_TO_INCHES, co.z * METRES_TO_INCHES)  # noqa: E731
                    for pts, closed in _polylines_to_inches(pc_local_pl, to_in):
                        polylines.append((pts, closed, None))
            if not faces and not polylines:
                stats["faces_skipped"] += local_skipped + area_skipped
                linked_mesh_def_cache[ptr_key] = None
                return None

            base_name = linked_mesh_base_name(obj)
            if is_group_mesh:
                group_key = ("group_mesh", base_name, _faces_exact_key(faces), _polylines_exact_key(polylines))
                existing_key = mesh_def_by_geom.get(group_key)
                if existing_key is not None:
                    linked_mesh_def_cache[ptr_key] = existing_key
                    return existing_key

            stats["faces_skipped"] += local_skipped + area_skipped
            def_key = ("mesh", len(definitions))
            definitions[def_key] = {
                "base_name": base_name,
                "name": alloc_def_name(base_name),
                "faces": faces,
                "polylines": polylines,
                "children": [],
                "texts": [],
                "dims": [],
                "max_radius_in": _compute_def_max_radius_in(faces, [], definitions, polylines),
            }
            def_order.append(def_key)
            linked_mesh_def_cache[ptr_key] = def_key
            if is_group_mesh:
                mesh_def_by_geom[group_key] = def_key
            return def_key

        local_polys, local_polylines, local_skipped, mats = _get_mesh_geometry_and_materials(
            obj, depsgraph, local_mesh_cache
        )
        specs = [cached_material_spec(m) for m in mats]
        specs_key = tuple(s[0] if s is not None else None for s in specs)
        faces, polylines, area_skipped = _local_geom_to_inches(local_polys, local_polylines, specs, None)
        if paired_curve is not None:
            _pp, pc_local_pl, _ps, _pm = _get_mesh_geometry_and_materials(
                paired_curve, depsgraph, local_mesh_cache
            )
            if pc_local_pl:
                to_in = lambda co: (co.x * METRES_TO_INCHES, co.y * METRES_TO_INCHES, co.z * METRES_TO_INCHES)  # noqa: E731
                for pts, closed in _polylines_to_inches(pc_local_pl, to_in):
                    polylines.append((pts, closed, None))
        if not faces and not polylines:
            stats["faces_skipped"] += local_skipped + area_skipped
            return None

        base_name = linked_mesh_base_name(obj)
        pc_ptr = paired_curve.data.as_pointer() if paired_curve is not None and paired_curve.data is not None else None
        if not is_group_mesh:
            unmod_key = linked_mesh_def_cache.get((obj.data.as_pointer(), specs_key, pc_ptr))
            if (
                unmod_key is not None
                and _faces_exact_key(faces) == _faces_exact_key(definitions[unmod_key]["faces"])
                and _polylines_exact_key(polylines) == _polylines_exact_key(definitions[unmod_key]["polylines"])
            ):
                return unmod_key

        kind = "group_mesh" if is_group_mesh else "mod_comp_mesh"
        geom_key = (kind, base_name, _faces_exact_key(faces), _polylines_exact_key(polylines))
        existing_key = mesh_def_by_geom.get(geom_key)
        if existing_key is not None:
            return existing_key

        stats["faces_skipped"] += local_skipped + area_skipped
        def_key = ("mesh", len(definitions))
        definitions[def_key] = {
            "base_name": base_name,
            "name": alloc_def_name(base_name),
            "faces": faces,
            "polylines": polylines,
            "children": [],
            "texts": [],
            "dims": [],
            "max_radius_in": _compute_def_max_radius_in(faces, [], definitions, polylines),
        }
        def_order.append(def_key)
        mesh_def_by_geom[geom_key] = def_key
        return def_key

    def flatten_collection_geometry(
        coll, world_prefix_bl, fallback_layer, out_faces, out_polylines, visited=frozenset()
    ):
        """Bakes a collection's hierarchy into ``out_faces`` / ``out_polylines``
        under ``world_prefix_bl`` (used when an instance carries a singular/
        zero-axis scale matrix that SketchUp cannot store on an instance)."""
        if coll is None or coll.name in visited:
            return 0
        next_visited = visited | {coll.name}
        offset_mat = mathutils.Matrix.Translation(-coll.instance_offset)
        own_containers = (coll.name,)
        added = 0
        for o in coll_objects(coll):
            m_obj = world_prefix_bl @ offset_mat @ o.matrix_world
            if o.type == "MESH" and o.data is not None:
                o_layer = layer_of(o, own_containers) or fallback_layer
                m_faces, m_polylines = _extract_mesh_geometry(
                    o, m_obj, stats, depsgraph, local_mesh_cache, cached_material_spec
                )
                for pts, spec in m_faces:
                    out_faces.append((pts, spec, o_layer))
                    added += 1
                for pts, closed in m_polylines:
                    out_polylines.append((pts, closed, o_layer))
                    added += 1
            elif _is_collection_empty(o):
                o_layer = layer_of(o, own_containers) or fallback_layer
                added += flatten_collection_geometry(
                    o.instance_collection, m_obj, o_layer, out_faces, out_polylines, next_visited
                )
        return added

    def extract_collection_own_geometry(coll):
        if coll.name in coll_geom_cache:
            return coll_geom_cache[coll.name]
        cmat = coll_coord_matrix(coll)
        offset_mat = mathutils.Matrix.Translation(-coll.instance_offset)
        own_containers = (coll.name,)
        faces = []
        polylines = []
        for o in coll_objects(coll):
            if o.type == "MESH" and o.data is not None:
                m_local = cmat @ offset_mat @ o.matrix_world
                g_layer = layer_of(o, own_containers)
                m_faces, m_polylines = _extract_mesh_geometry(
                    o, m_local, stats, depsgraph, local_mesh_cache, cached_material_spec
                )
                for pts, spec in m_faces:
                    faces.append((pts, spec, g_layer))
                for pts, closed in m_polylines:
                    polylines.append((pts, closed, g_layer))
        coll_geom_cache[coll.name] = (faces, polylines)
        coll_own_radius_cache[coll.name] = max(_faces_max_radius_in(faces), _polylines_max_radius_in(polylines))
        return faces, polylines

    def collection_own_radius_in(coll) -> float:
        if coll.name not in coll_own_radius_cache:
            extract_collection_own_geometry(coll)
        return coll_own_radius_cache[coll.name]

    coll_body_cache = {}

    def extract_collection_body(coll, extra_curve_coll=None):
        cache_key = (coll.name, extra_curve_coll.name if extra_curve_coll is not None else None)
        if cache_key in coll_body_cache:
            return coll_body_cache[cache_key]
        cmat = coll_coord_matrix(coll)
        offset_mat = mathutils.Matrix.Translation(-coll.instance_offset)
        own_containers = (coll.name,)
        own_faces, own_polylines = extract_collection_own_geometry(coll)
        faces = list(own_faces)
        polylines = list(own_polylines)
        if extra_curve_coll is not None:
            _ef, extra_pl = extract_collection_own_geometry(extra_curve_coll)
            polylines.extend(extra_pl)
        children = []
        for o in coll_objects(coll):
            if _is_collection_empty(o):
                child_coll = o.instance_collection
                m_bl = cmat @ offset_mat @ o.matrix_world
                child_cmat_inv = coll_coord_matrix(child_coll).inverted()
                m_local = m_bl @ child_cmat_inv
                o_layer = layer_of(o, own_containers)
                if _try_invert(m_local) is None:
                    flatten_collection_geometry(
                        child_coll, m_bl, o_layer, faces, polylines, frozenset({coll.name})
                    )
                    continue
                child_key = resolve_collection_def(child_coll)
                if child_key is None:
                    continue
                child_base = definitions[child_key]["base_name"]
                m3, tr = _matrix_to_skp_args(m_local)
                is_imp = child_coll.name in source_collections or ("sketchup_definition" in o)
                children.append((
                    child_key,
                    _instance_name_for(o, child_base, is_imported=is_imp, all_object_names=all_object_names),
                    m3,
                    tr,
                    o_layer,
                    False,
                ))
        body = (faces, polylines, children)
        coll_body_cache[cache_key] = body
        return body

    def resolve_collection_def(coll, extra_curve_coll=None):
        if coll is None:
            return None
        cache_key = (coll.name, extra_curve_coll.name if extra_curve_coll is not None else None)
        if cache_key in coll_def_cache:
            return coll_def_cache[cache_key]
        if coll.name in visiting_colls:
            return None
        visiting_colls.add(coll.name)
        try:
            faces, polylines, children = extract_collection_body(coll, extra_curve_coll=extra_curve_coll)
            if not faces and not polylines and not children:
                coll_def_cache[cache_key] = None
                return None
            base_name = collection_base_name(coll)
            def_key = ("coll", cache_key)
            definitions[def_key] = {
                "base_name": base_name,
                "name": alloc_def_name(base_name),
                "faces": list(faces),
                "polylines": list(polylines),
                "children": list(children),
                "texts": [],
                "dims": [],
                "max_radius_in": _compute_def_max_radius_in(faces, children, definitions, polylines),
            }
            def_order.append(def_key)
            coll_def_cache[cache_key] = def_key
            return def_key
        finally:
            visiting_colls.discard(coll.name)

    # Count how many top-level Empties reference each ROOT_MODEL mesh or lines
    # collection so a single unmoved ROOT_MODEL Empty from import_skp exports
    # as loose root geometry.
    root_model_top_empties = [
        o for o in top_items
        if _is_collection_empty(o)
        and o.instance_collection.name in source_collections
        and not _is_lines_name(o.instance_collection.name)
        and collection_base_name(o.instance_collection) == "ROOT_MODEL"
        and bool(extract_collection_own_geometry(o.instance_collection)[0])
    ]
    unwrapped_root_model_ptr = None
    if len(root_model_top_empties) == 1:
        rm_obj = root_model_top_empties[0]
        rm_coll = rm_obj.instance_collection
        if (
            layer_of(rm_obj) is None
            and _is_identity_matrix(empty_skp_world_matrix(rm_obj), radius_in=collection_own_radius_in(rm_coll))
        ):
            unwrapped_root_model_ptr = rm_obj.as_pointer()

    root_model_curve_empties = [
        o for o in top_items
        if _is_collection_empty(o)
        and o.instance_collection.name in source_collections
        and _is_lines_name(o.instance_collection.name)
        and collection_base_name(o.instance_collection) == "ROOT_MODEL"
        and bool(extract_collection_own_geometry(o.instance_collection)[1])
    ]
    unwrapped_root_model_curve_ptr = None
    if len(root_model_curve_empties) == 1:
        rmc_obj = root_model_curve_empties[0]
        rmc_coll = rmc_obj.instance_collection
        if _is_identity_matrix(empty_skp_world_matrix(rmc_obj), radius_in=collection_own_radius_in(rmc_coll)):
            unwrapped_root_model_curve_ptr = rmc_obj.as_pointer()

    consumed_curve_to_mesh_ptr = {
        cobj.as_pointer(): mptr for mptr, cobj in paired_curve_by_mesh_ptr.items()
    }
    active_component_ptrs = {
        o.as_pointer()
        for o in active_objs
        if (_is_group_empty(o) or _is_collection_empty(o) or is_linked_component_mesh(o))
        and o.as_pointer() not in (unwrapped_root_model_ptr, unwrapped_root_model_curve_ptr)
        and o.as_pointer() not in consumed_curve_ptrs
    }
    owned_annots_by_owner_ptr = {}
    root_annot_objs = []
    for ann in active_annots:
        owner_ptr = None
        p = ann.parent
        while p is not None:
            pptr = p.as_pointer()
            if pptr in consumed_curve_to_mesh_ptr:
                pptr = consumed_curve_to_mesh_ptr[pptr]
            if pptr in active_component_ptrs:
                owner_ptr = pptr
                break
            p = p.parent
        if owner_ptr is not None:
            owned_annots_by_owner_ptr.setdefault(owner_ptr, []).append(ann)
        else:
            root_annot_objs.append(ann)

    def extract_owned_annotations(annot_objs, inv_skp_m):
        texts = []
        dims = []
        for ann in annot_objs:
            a_layer = annotation_layer_of(ann)
            a_hidden = is_exported_hidden(ann)
            if _is_imported_text_annotation(ann):
                item = _extract_text_annotation(ann, inv_skp_m, a_layer, a_hidden)
                if item is not None:
                    texts.append(item)
            elif _is_imported_dimension_annotation(ann):
                item = _extract_dimension_annotation(ann, children_of, inv_skp_m, a_layer, a_hidden)
                if item is not None:
                    dims.append(item)
        return texts, dims

    annot_coll_defs_by_bucket = {}
    annot_mesh_defs_by_bucket = {}

    def resolve_collection_def_for_obj(obj, extra_curve_coll=None):
        coll = obj.instance_collection
        own_annots = owned_annots_by_owner_ptr.get(obj.as_pointer())
        if not own_annots:
            return resolve_collection_def(coll, extra_curve_coll=extra_curve_coll)
        m_inv = _try_invert(empty_skp_world_matrix(obj))
        if m_inv is None:
            return resolve_collection_def(coll, extra_curve_coll=extra_curve_coll)
        texts, dims = extract_owned_annotations(own_annots, m_inv)
        if not texts and not dims:
            return resolve_collection_def(coll, extra_curve_coll=extra_curve_coll)
        if coll is None or coll.name in visiting_colls:
            return None
        visiting_colls.add(coll.name)
        try:
            faces, polylines, children = extract_collection_body(coll, extra_curve_coll=extra_curve_coll)
        finally:
            visiting_colls.discard(coll.name)
        extra_name = extra_curve_coll.name if extra_curve_coll is not None else None
        bucket_key = (coll.name, extra_name, len(texts), len(dims))
        for existing_key in annot_coll_defs_by_bucket.get(bucket_key, ()):
            edef = definitions[existing_key]
            if _texts_approx_equal(texts, edef["texts"]) and _dims_approx_equal(dims, edef["dims"]):
                return existing_key
        base_name = collection_base_name(coll)
        def_key = ("coll_annot", len(definitions))
        definitions[def_key] = {
            "base_name": base_name,
            "name": alloc_def_name(base_name),
            "faces": list(faces),
            "polylines": list(polylines),
            "children": list(children),
            "texts": texts,
            "dims": dims,
            "max_radius_in": _compute_def_max_radius_in(faces, children, definitions, polylines),
        }
        def_order.append(def_key)
        annot_coll_defs_by_bucket.setdefault(bucket_key, []).append(def_key)
        return def_key

    def resolve_linked_mesh_def_for_obj(obj):
        own_annots = owned_annots_by_owner_ptr.get(obj.as_pointer())
        if not own_annots:
            return resolve_linked_mesh_def(obj)
        m_inv = _try_invert(empty_skp_world_matrix(obj))
        if m_inv is None:
            return resolve_linked_mesh_def(obj)
        texts, dims = extract_owned_annotations(own_annots, m_inv)
        if not texts and not dims:
            return resolve_linked_mesh_def(obj)
        local_polys, local_polylines, local_skipped, mats = _get_mesh_geometry_and_materials(
            obj, depsgraph, local_mesh_cache
        )
        specs = [cached_material_spec(m) for m in mats]
        faces, polylines, area_skipped = _local_geom_to_inches(local_polys, local_polylines, specs, None)
        paired_curve = paired_curve_by_mesh_ptr.get(obj.as_pointer())
        if paired_curve is not None:
            _pp, pc_local_pl, _ps, _pm = _get_mesh_geometry_and_materials(
                paired_curve, depsgraph, local_mesh_cache
            )
            if pc_local_pl:
                to_in = lambda co: (co.x * METRES_TO_INCHES, co.y * METRES_TO_INCHES, co.z * METRES_TO_INCHES)  # noqa: E731
                for pts, closed in _polylines_to_inches(pc_local_pl, to_in):
                    polylines.append((pts, closed, None))
        base_name = linked_mesh_base_name(obj)
        bucket_key = (
            base_name,
            _faces_exact_key(faces),
            _polylines_exact_key(polylines),
            len(texts),
            len(dims),
        )
        for existing_key in annot_mesh_defs_by_bucket.get(bucket_key, ()):
            edef = definitions[existing_key]
            if _texts_approx_equal(texts, edef["texts"]) and _dims_approx_equal(dims, edef["dims"]):
                return existing_key
        stats["faces_skipped"] += local_skipped + area_skipped
        def_key = ("mesh_annot", len(definitions))
        definitions[def_key] = {
            "base_name": base_name,
            "name": alloc_def_name(base_name),
            "faces": faces,
            "polylines": polylines,
            "children": [],
            "texts": texts,
            "dims": dims,
            "max_radius_in": _compute_def_max_radius_in(faces, [], definitions, polylines),
        }
        def_order.append(def_key)
        annot_mesh_defs_by_bucket.setdefault(bucket_key, []).append(def_key)
        return def_key

    group_defs_by_bucket = {}

    def relative_skp_matrix(grp_obj, desc_obj):
        rel_bl = _parent_relative_blender_matrix(grp_obj, desc_obj)
        left = _YUP_TO_ZUP if uses_skp_yup_frame(grp_obj) else mathutils.Matrix.Identity(4)
        right = _ZUP_TO_YUP if uses_skp_yup_frame(desc_obj) else mathutils.Matrix.Identity(4)
        return left @ rel_bl @ right

    def relative_mesh_matrix(grp_obj, desc_obj):
        rel_bl = _parent_relative_blender_matrix(grp_obj, desc_obj)
        left = _YUP_TO_ZUP if uses_skp_yup_frame(grp_obj) else mathutils.Matrix.Identity(4)
        return left @ rel_bl

    def is_own_geometry_child(grp_obj, ch, def_base_name: str) -> bool:
        if ch.parent != grp_obj or not _is_collection_empty(ch):
            return False
        if ch.instance_collection.name not in source_collections:
            return False
        ch_def = ch.get("sketchup_definition")
        coll_base = collection_base_name(ch.instance_collection)
        if ch_def is not None and ch_def != def_base_name:
            return False
        if ch_def is None and coll_base != def_base_name:
            return False
        if layer_of(ch) != layer_of(grp_obj):
            return False
        own_r = collection_own_radius_in(ch.instance_collection)
        return _is_identity_matrix(relative_skp_matrix(grp_obj, ch), radius_in=own_r)

    def flatten_group_subtree(
        grp_obj,
        prefix_to_grp_bl,
        fallback_layer,
        out_faces,
        out_polylines,
        out_texts=None,
        out_dims=None,
        inv_target_m=None,
    ):
        """Flattens ``grp_obj``'s active subtree into ``out_faces`` /
        ``out_polylines`` using ``prefix_to_grp_bl``, walking through inactive
        intermediate group Empties so active descendants below them are preserved."""
        added = 0

        def append_owned_annots(owner_obj):
            nonlocal added
            if out_texts is None and out_dims is None:
                return
            own_a = owned_annots_by_owner_ptr.get(owner_obj.as_pointer())
            if not own_a:
                return
            ts, ds = extract_owned_annotations(own_a, inv_target_m)
            if out_texts is not None:
                out_texts.extend(ts)
                added += len(ts)
            if out_dims is not None:
                out_dims.extend(ds)
                added += len(ds)

        append_owned_annots(grp_obj)

        def walk_sub(parent_obj):
            nonlocal added
            for ch in children_of(parent_obj):
                if _is_group_empty(ch):
                    if ch.as_pointer() not in active_ptrs:
                        walk_sub(ch)
                        continue
                    m_ch_bl = prefix_to_grp_bl @ _parent_relative_blender_matrix(grp_obj, ch)
                    added += flatten_group_subtree(
                        ch,
                        m_ch_bl,
                        layer_of(ch) or fallback_layer,
                        out_faces,
                        out_polylines,
                        out_texts,
                        out_dims,
                        inv_target_m,
                    )
                    continue
                if ch.as_pointer() in active_ptrs:
                    append_owned_annots(ch)
                    m_ch_bl = prefix_to_grp_bl @ _parent_relative_blender_matrix(grp_obj, ch)
                    ch_layer = layer_of(ch) or fallback_layer
                    if ch.type == "MESH" and ch.data is not None:
                        m_faces, m_polylines = _extract_mesh_geometry(
                            ch, m_ch_bl, stats, depsgraph, local_mesh_cache, cached_material_spec
                        )
                        for pts, spec in m_faces:
                            out_faces.append((pts, spec, ch_layer))
                            added += 1
                        for pts, closed in m_polylines:
                            out_polylines.append((pts, closed, ch_layer))
                            added += 1
                    elif _is_collection_empty(ch):
                        added += flatten_collection_geometry(
                            ch.instance_collection, m_ch_bl, ch_layer, out_faces, out_polylines
                        )
                walk_sub(ch)

        walk_sub(grp_obj)
        return added

    def resolve_group_def(grp_obj):
        m_grp = empty_skp_world_matrix(grp_obj)
        m_grp_inv = _try_invert(m_grp)
        if m_grp_inv is None:
            return None
        def_base_name = grp_obj.get("sketchup_definition") or grp_obj.name or "Group"
        grp_layer = layer_of(grp_obj)

        faces = []
        polylines = []
        children = []
        texts, dims = extract_owned_annotations(
            owned_annots_by_owner_ptr.get(grp_obj.as_pointer(), ()), m_grp_inv
        )
        claimed_own_faces = False
        claimed_own_lines = False

        def walk_group_children(parent_obj):
            nonlocal claimed_own_faces, claimed_own_lines
            for ch in children_of(parent_obj):
                if _is_group_empty(ch):
                    if ch.as_pointer() not in active_ptrs:
                        walk_group_children(ch)
                        continue
                    m_rel = relative_skp_matrix(grp_obj, ch)
                    ch_layer = layer_of(ch)
                    if _try_invert(m_rel) is None:
                        m_rel_bl = relative_mesh_matrix(grp_obj, ch)
                        flatten_group_subtree(ch, m_rel_bl, ch_layer, faces, polylines, texts, dims, m_grp_inv)
                        continue
                    child_key = resolve_group_def(ch)
                    if child_key is None:
                        continue
                    m3, tr = _matrix_to_skp_args(m_rel)
                    child_base = definitions[child_key]["base_name"]
                    children.append((
                        child_key,
                        _instance_name_for(ch, child_base, is_imported=True, all_object_names=all_object_names),
                        m3,
                        tr,
                        ch_layer,
                        is_exported_hidden(ch),
                    ))
                    continue

                if ch.as_pointer() in consumed_curve_ptrs:
                    walk_group_children(ch)
                    continue

                if ch.as_pointer() in active_ptrs:
                    if is_own_geometry_child(grp_obj, ch, def_base_name):
                        is_lines_ch = _is_lines_name(ch.instance_collection.name)
                        if (is_lines_ch and not claimed_own_lines) or (not is_lines_ch and not claimed_own_faces):
                            own_faces, own_polylines = extract_collection_own_geometry(ch.instance_collection)
                            if own_faces:
                                faces.extend(own_faces)
                                claimed_own_faces = True
                            if own_polylines:
                                polylines.extend(own_polylines)
                                claimed_own_lines = True
                            own_a = owned_annots_by_owner_ptr.get(ch.as_pointer())
                            if own_a:
                                ts, ds = extract_owned_annotations(own_a, m_grp_inv)
                                texts.extend(ts)
                                dims.extend(ds)
                            walk_group_children(ch)
                            continue
                        if is_lines_ch:
                            own_a = owned_annots_by_owner_ptr.get(ch.as_pointer())
                            if own_a:
                                ts, ds = extract_owned_annotations(own_a, m_grp_inv)
                                texts.extend(ts)
                                dims.extend(ds)
                            walk_group_children(ch)
                            continue

                    if _is_collection_empty(ch):
                        child_coll = ch.instance_collection
                        paired_c = paired_curve_by_mesh_ptr.get(ch.as_pointer())
                        m_rel = relative_skp_matrix(grp_obj, ch)
                        ch_layer = layer_of(ch)
                        if _try_invert(m_rel) is None:
                            m_rel_bl = relative_mesh_matrix(grp_obj, ch)
                            flatten_collection_geometry(child_coll, m_rel_bl, ch_layer, faces, polylines)
                            if paired_c is not None:
                                flatten_collection_geometry(
                                    paired_c.instance_collection, m_rel_bl, ch_layer, faces, polylines
                                )
                            own_a = owned_annots_by_owner_ptr.get(ch.as_pointer())
                            if own_a:
                                ts, ds = extract_owned_annotations(own_a, m_grp_inv)
                                texts.extend(ts)
                                dims.extend(ds)
                        else:
                            child_key = resolve_collection_def_for_obj(
                                ch,
                                extra_curve_coll=paired_c.instance_collection if paired_c is not None else None,
                            )
                            if child_key is not None:
                                m3, tr = _matrix_to_skp_args(m_rel)
                                child_base = definitions[child_key]["base_name"]
                                is_imp = child_coll.name in source_collections or ("sketchup_definition" in ch)
                                children.append((
                                    child_key,
                                    _instance_name_for(
                                        ch, child_base, is_imported=is_imp, all_object_names=all_object_names
                                    ),
                                    m3,
                                    tr,
                                    ch_layer,
                                    is_exported_hidden(ch),
                                ))
                    elif ch.parent == grp_obj and ch.type == "MESH" and ch.get("sketchup_own_geometry", False):
                        if ch.data is not None:
                            m_rel = relative_mesh_matrix(grp_obj, ch)
                            ch_layer = layer_of(ch)
                            own_geom_layer = None if ch_layer == grp_layer else ch_layer
                            if not ch.modifiers:
                                (own_faces_tup, own_pl_tup), own_r = extract_own_mesh_geometry_cached(
                                    ch, own_geom_layer
                                )
                                if _is_identity_matrix(m_rel, radius_in=own_r):
                                    faces.extend(own_faces_tup)
                                    polylines.extend(own_pl_tup)
                                else:
                                    m_faces, m_pl = _extract_mesh_geometry(
                                        ch, m_rel, stats, depsgraph, local_mesh_cache, cached_material_spec
                                    )
                                    for pts, spec in m_faces:
                                        faces.append((pts, spec, own_geom_layer))
                                    for pts, closed in m_pl:
                                        polylines.append((pts, closed, own_geom_layer))
                            else:
                                m_faces, m_pl = _extract_mesh_geometry(
                                    ch, m_rel, stats, depsgraph, local_mesh_cache, cached_material_spec
                                )
                                for pts, spec in m_faces:
                                    faces.append((pts, spec, own_geom_layer))
                                for pts, closed in m_pl:
                                    polylines.append((pts, closed, own_geom_layer))
                    elif is_linked_component_mesh(ch):
                        paired_c = paired_curve_by_mesh_ptr.get(ch.as_pointer())
                        m_rel = relative_skp_matrix(grp_obj, ch)
                        ch_layer = layer_of(ch)
                        if _try_invert(m_rel) is None:
                            m_rel_bl = relative_mesh_matrix(grp_obj, ch)
                            m_faces, m_pl = _extract_mesh_geometry(
                                ch, m_rel_bl, stats, depsgraph, local_mesh_cache, cached_material_spec
                            )
                            for pts, spec in m_faces:
                                faces.append((pts, spec, ch_layer))
                            for pts, closed in m_pl:
                                polylines.append((pts, closed, ch_layer))
                            if paired_c is not None:
                                _pf, pc_pl = _extract_mesh_geometry(
                                    paired_c, m_rel_bl, stats, depsgraph, local_mesh_cache, cached_material_spec
                                )
                                for pts, closed in pc_pl:
                                    polylines.append((pts, closed, ch_layer))
                            own_a = owned_annots_by_owner_ptr.get(ch.as_pointer())
                            if own_a:
                                ts, ds = extract_owned_annotations(own_a, m_grp_inv)
                                texts.extend(ts)
                                dims.extend(ds)
                        else:
                            child_key = resolve_linked_mesh_def_for_obj(ch)
                            if child_key is not None:
                                m3, tr = _matrix_to_skp_args(m_rel)
                                child_base = definitions[child_key]["base_name"]
                                children.append((
                                    child_key,
                                    _instance_name_for(
                                        ch, child_base, is_imported=True, all_object_names=all_object_names
                                    ),
                                    m3,
                                    tr,
                                    ch_layer,
                                    is_exported_hidden(ch),
                                ))
                    elif ch.type == "MESH" and ch.data is not None:
                        m_rel = relative_mesh_matrix(grp_obj, ch)
                        ch_layer = layer_of(ch)
                        m_faces, m_pl = _extract_mesh_geometry(
                            ch, m_rel, stats, depsgraph, local_mesh_cache, cached_material_spec
                        )
                        for pts, spec in m_faces:
                            faces.append((pts, spec, ch_layer))
                        for pts, closed in m_pl:
                            polylines.append((pts, closed, ch_layer))

                walk_group_children(ch)

        walk_group_children(grp_obj)

        if not faces and not polylines and not children and not texts and not dims:
            return None

        bucket_key = (def_base_name, len(faces), len(polylines), len(children), len(texts), len(dims))
        for existing_key in group_defs_by_bucket.get(bucket_key, ()):
            edef = definitions[existing_key]
            if (
                _faces_approx_equal(faces, edef["faces"])
                and _polylines_approx_equal(polylines, edef["polylines"])
                and _children_approx_equal(children, edef["children"], definitions)
                and _texts_approx_equal(texts, edef["texts"])
                and _dims_approx_equal(dims, edef["dims"])
            ):
                return existing_key

        def_key = ("group", len(definitions))
        definitions[def_key] = {
            "base_name": def_base_name,
            "name": alloc_def_name(def_base_name),
            "faces": faces,
            "polylines": polylines,
            "children": children,
            "texts": texts,
            "dims": dims,
            "max_radius_in": _compute_def_max_radius_in(faces, children, definitions, polylines),
        }
        def_order.append(def_key)
        group_defs_by_bucket.setdefault(bucket_key, []).append(def_key)
        return def_key

    root_faces = []             # [(pts, mat_spec, layer_name)]
    hidden_root_faces = []      # the same, for placements hidden by SketchUp's Hide
    root_polylines = []         # [(pts, closed, layer_name)]
    hidden_root_polylines = []  # the same, for placements hidden by SketchUp's Hide
    root_instances = []         # [(def_key, inst_name, m3, tr, layer_name, hidden)]
    root_texts, root_dims = extract_owned_annotations(root_annot_objs, None)

    for obj in top_items:
        obj_hidden = is_exported_hidden(obj)
        obj_root_faces = hidden_root_faces if obj_hidden else root_faces
        obj_root_polylines = hidden_root_polylines if obj_hidden else root_polylines
        if is_linked_component_mesh(obj):
            paired_c = paired_curve_by_mesh_ptr.get(obj.as_pointer())
            m_skp = empty_skp_world_matrix(obj)
            obj_layer = layer_of(obj)
            if _try_invert(m_skp) is None:
                obj_faces, obj_pl = _extract_mesh_geometry(
                    obj, obj.matrix_world, stats, depsgraph, local_mesh_cache, cached_material_spec
                )
                if paired_c is not None:
                    _pf, pc_pl = _extract_mesh_geometry(
                        paired_c, paired_c.matrix_world, stats, depsgraph, local_mesh_cache, cached_material_spec
                    )
                    obj_pl.extend(pc_pl)
                own_a = owned_annots_by_owner_ptr.get(obj.as_pointer())
                ts, ds = extract_owned_annotations(own_a, None) if own_a else ([], [])
                root_texts.extend(ts)
                root_dims.extend(ds)
                if obj_faces or obj_pl or ts or ds:
                    for pts, spec in obj_faces:
                        obj_root_faces.append((pts, spec, obj_layer))
                    for pts, closed in obj_pl:
                        obj_root_polylines.append((pts, closed, obj_layer))
                    stats["objects_exported"] += 1
                else:
                    stats["objects_skipped"] += 1
                continue

            def_key = resolve_linked_mesh_def_for_obj(obj)
            if def_key is None:
                stats["objects_skipped"] += 1
                continue
            m3, tr = _matrix_to_skp_args(m_skp)
            def_base = definitions[def_key]["base_name"]
            root_instances.append((
                def_key,
                _instance_name_for(obj, def_base, is_imported=True, all_object_names=all_object_names),
                m3,
                tr,
                obj_layer,
                obj_hidden,
            ))
            stats["objects_exported"] += 1
        elif obj.type == "MESH":
            if obj.data is None or (
                not obj.modifiers and len(obj.data.polygons) == 0 and len(obj.data.edges) == 0
            ):
                stats["objects_skipped"] += 1
                continue
            obj_faces, obj_pl = _extract_mesh_geometry(
                obj, obj.matrix_world, stats, depsgraph, local_mesh_cache, cached_material_spec
            )
            if not obj_faces and not obj_pl and len(obj.data.polygons) == 0:
                stats["objects_skipped"] += 1
                continue
            obj_layer = layer_of(obj)
            for pts, spec in obj_faces:
                obj_root_faces.append((pts, spec, obj_layer))
            for pts, closed in obj_pl:
                obj_root_polylines.append((pts, closed, obj_layer))
            stats["objects_exported"] += 1
        elif _is_collection_empty(obj):
            coll = obj.instance_collection
            paired_c = paired_curve_by_mesh_ptr.get(obj.as_pointer())
            m_skp = empty_skp_world_matrix(obj)
            obj_layer = layer_of(obj)
            if obj.as_pointer() == unwrapped_root_model_ptr:
                own_faces, own_pl = extract_collection_own_geometry(coll)
                if not own_faces and not own_pl:
                    stats["objects_skipped"] += 1
                    continue
                for pts, spec, f_layer in own_faces:
                    obj_root_faces.append((pts, spec, f_layer))
                for pts, closed, p_layer in own_pl:
                    obj_root_polylines.append((pts, closed, p_layer))
                stats["objects_exported"] += 1
                continue
            if obj.as_pointer() == unwrapped_root_model_curve_ptr:
                _of, own_pl = extract_collection_own_geometry(coll)
                if not own_pl:
                    stats["objects_skipped"] += 1
                    continue
                for pts, closed, p_layer in own_pl:
                    obj_root_polylines.append((pts, closed, p_layer or obj_layer))
                stats["objects_exported"] += 1
                continue

            if _try_invert(m_skp) is None:
                added = flatten_collection_geometry(
                    coll, obj.matrix_world, obj_layer, obj_root_faces, obj_root_polylines
                )
                if paired_c is not None:
                    added += flatten_collection_geometry(
                        paired_c.instance_collection,
                        paired_c.matrix_world,
                        obj_layer,
                        obj_root_faces,
                        obj_root_polylines,
                    )
                own_a = owned_annots_by_owner_ptr.get(obj.as_pointer())
                if own_a:
                    ts, ds = extract_owned_annotations(own_a, None)
                    root_texts.extend(ts)
                    root_dims.extend(ds)
                    added += len(ts) + len(ds)
                if added > 0:
                    stats["objects_exported"] += 1
                else:
                    stats["objects_skipped"] += 1
                continue

            def_key = resolve_collection_def_for_obj(
                obj,
                extra_curve_coll=paired_c.instance_collection if paired_c is not None else None,
            )
            if def_key is None:
                stats["objects_skipped"] += 1
                continue
            m3, tr = _matrix_to_skp_args(m_skp)
            def_base = definitions[def_key]["base_name"]
            is_imp = coll.name in source_collections or ("sketchup_definition" in obj)
            root_instances.append((
                def_key,
                _instance_name_for(obj, def_base, is_imported=is_imp, all_object_names=all_object_names),
                m3,
                tr,
                obj_layer,
                obj_hidden,
            ))
            stats["objects_exported"] += 1
        elif _is_group_empty(obj):
            m_skp = empty_skp_world_matrix(obj)
            obj_layer = layer_of(obj)
            if _try_invert(m_skp) is None:
                added = flatten_group_subtree(
                    obj, obj.matrix_world, obj_layer, obj_root_faces, obj_root_polylines, root_texts, root_dims, None
                )
                if added > 0:
                    stats["objects_exported"] += 1
                else:
                    stats["objects_skipped"] += 1
                continue

            def_key = resolve_group_def(obj)
            if def_key is None:
                if explicit_selection:
                    stats["objects_skipped"] += 1
                continue
            m3, tr = _matrix_to_skp_args(m_skp)
            def_base = definitions[def_key]["base_name"]
            root_instances.append((
                def_key,
                _instance_name_for(obj, def_base, is_imported=True, all_object_names=all_object_names),
                m3,
                tr,
                obj_layer,
                obj_hidden,
            ))
            stats["objects_exported"] += 1

    # Prune any definition not reachable from root_instances (e.g. if only
    # ROOT_MODEL was present and exported as loose root faces).
    reachable_defs = set()

    def mark_reachable(dk):
        if dk in reachable_defs:
            return
        reachable_defs.add(dk)
        for child_key, *_ in definitions[dk]["children"]:
            mark_reachable(child_key)

    for dk, *_ in root_instances:
        mark_reachable(dk)

    ordered_defs = [dk for dk in def_order if dk in reachable_defs]

    # openskp's writer requires strict ordering:
    # 1. Materials  2. Layers  3. Component definitions (bottom-up)  4. Root geometry & instances
    builder = create()
    material_handle_by_key = {}
    used_mat_names = set()

    textured_keys = set()
    image_bytes_cache = {}

    # A texture's applied size (inches per tile) comes from the first face
    # that positions it, so painting it on new faces in SketchUp matches.
    tile_size_by_key = {}
    for faces in [definitions[dk]["faces"] for dk in ordered_defs] + [root_faces, hidden_root_faces]:
        for face, spec, _lname in faces:
            if spec is None:
                continue
            for side, pins in (
                (spec.front, getattr(face, "uv", None)),
                (spec.back, getattr(face, "back_uv", None)),
            ):
                if side is not None and side.image_name is not None and side.key not in tile_size_by_key and pins:
                    size = _tile_size_from_pins(pins)
                    if size:
                        tile_size_by_key[side.key] = size

    def texture_bytes(image_name):
        if image_name not in image_bytes_cache:
            image = bpy.data.images.get(image_name)
            image_bytes_cache[image_name] = _image_bytes(image) if image is not None else None
        return image_bytes_cache[image_name]

    def ensure_material(side):
        if side is None:
            return None
        mkey, mname, rgba, opacity, image_name = side
        if mkey not in material_handle_by_key:
            unique_mname = mname or "Material"
            if unique_mname in used_mat_names:
                idx = 1
                while f"{unique_mname}_{idx}" in used_mat_names:
                    idx += 1
                unique_mname = f"{unique_mname}_{idx}"
            used_mat_names.add(unique_mname)
            handle = None
            data = texture_bytes(image_name) if image_name is not None else None
            if data:
                size = tile_size_by_key.get(mkey) or (None, None)
                try:
                    handle = builder.add_texture_material_bytes(
                        unique_mname, data, applied_width=size[0], applied_height=size[1], opacity=opacity
                    )
                    textured_keys.add(mkey)
                except Exception:  # noqa: BLE001
                    handle = None
            if handle is None:
                handle = builder.add_material(unique_mname, rgba, opacity=opacity)
            material_handle_by_key[mkey] = handle
        return material_handle_by_key[mkey]

    for dk in ordered_defs:
        for _pts, spec, _lname in definitions[dk]["faces"]:
            if spec is not None:
                ensure_material(spec.front)
                ensure_material(spec.back)
    for _pts, spec, _layer_name in root_faces + hidden_root_faces:
        if spec is not None:
            ensure_material(spec.front)
            ensure_material(spec.back)

    def write_face(target, face, spec, layer, hidden=False):
        """Writes ``face``; when the writer refuses it, the faces it was
        merged from, so a merge never costs geometry."""
        front = spec.front if spec is not None else None
        back = spec.back if spec is not None else None
        front_handle = material_handle_by_key.get(front.key) if front is not None else None
        back_handle = material_handle_by_key.get(back.key) if back is not None else None
        front_uv = getattr(face, "uv", None) if (front is not None and front.key in textured_keys) else None
        back_uv = getattr(face, "back_uv", None) if (back is not None and back.key in textured_keys) else None
        try:
            target.add_face(
                list(face),
                material=front_handle,
                back_material=back_handle,
                layer=layer,
                hidden=hidden,
                front_uv=front_uv,
                back_uv=back_uv,
                holes=[list(h) for h in getattr(face, "holes", ())],
            )
            stats["faces_written"] += 1
            return
        except Exception:  # noqa: BLE001
            pass
        parts = getattr(face, "parts", ())
        if parts:
            for part in parts:
                write_face(target, part, spec, layer, hidden)
            return
        if front_uv is not None or back_uv is not None:
            write_face(target, _SkpFace(face), spec, layer, hidden)
            return
        stats["faces_skipped"] += 1

    def write_polyline(target, pts, closed, layer, hidden=False):
        if len(pts) < 2:
            return
        try:
            target.add_polyline(pts, closed=closed, hidden_edges=hidden, layer=layer)
        except Exception:  # noqa: BLE001
            pass

    layer_handle_by_name = {}

    def ensure_layer(lname):
        if not lname or lname == "Layer0":
            return None
        if lname not in layer_handle_by_name:
            layer_handle_by_name[lname] = builder.add_layer(lname)
        return layer_handle_by_name[lname]

    for dk in ordered_defs:
        for _pts, _spec, lname in definitions[dk]["faces"]:
            ensure_layer(lname)
        for _pts, _closed, lname in definitions[dk]["polylines"]:
            ensure_layer(lname)
        for _ck, _iname, _m3, _tr, lname, _hidden in definitions[dk]["children"]:
            ensure_layer(lname)
        for _txt, _pt, _ld, _dl, lname, _hid in definitions[dk].get("texts", ()):
            ensure_layer(lname)
        for _p1, _p2, _ov, _txt, lname, _hid in definitions[dk].get("dims", ()):
            ensure_layer(lname)
    for _pts, _spec, lname in root_faces + hidden_root_faces:
        ensure_layer(lname)
    for _pts, _closed, lname in root_polylines + hidden_root_polylines:
        ensure_layer(lname)
    for _dk, _iname, _m3, _tr, lname, _hidden in root_instances:
        ensure_layer(lname)
    for _txt, _pt, _ld, _dl, lname, _hid in root_texts:
        ensure_layer(lname)
    for _p1, _p2, _ov, _txt, lname, _hid in root_dims:
        ensure_layer(lname)
    for *_scene_fields, hidden_names in scene_specs:
        for lname in hidden_names:
            ensure_layer(lname)

    def write_text_item(target, item):
        text_str, point_in, leader_in, display_leader, lname, hidden = item
        try:
            target.add_text(
                text_str,
                point_in,
                leader_in,
                layer=layer_handle_by_name.get(lname) if lname else None,
                hidden=hidden,
                leader_type=2,
                arrow_type=3 if display_leader else 0,
                display_leader=display_leader,
            )
        except Exception as exc:  # noqa: BLE001
            stats["annotations_skipped"] += 1
            print(f"openskp export: skipped text {text_str!r}: {exc}")

    def write_dim_item(target, item):
        p1_in, p2_in, offset_in, text_override, lname, hidden = item
        layer_h = layer_handle_by_name.get(lname) if lname else None
        try:
            if math.hypot(*offset_in) > 1e-4:
                target.add_dimension(
                    p1_in,
                    p2_in,
                    offset_vector=offset_in,
                    layer=layer_h,
                    hidden=hidden,
                    text=text_override,
                )
            else:
                target.add_dimension(
                    p1_in,
                    p2_in,
                    offset=0.0,
                    layer=layer_h,
                    hidden=hidden,
                    text=text_override,
                )
        except Exception as exc:  # noqa: BLE001
            stats["annotations_skipped"] += 1
            print(f"openskp export: skipped dimension {text_override!r}: {exc}")

    def_handles = {}
    for dk in ordered_defs:
        dinfo = definitions[dk]
        with builder.add_component_definition(dinfo["name"]) as comp:
            for face, spec, lname in dinfo["faces"]:
                write_face(comp, face, spec, layer_handle_by_name.get(lname) if lname else None)
            for pts, closed, lname in dinfo["polylines"]:
                write_polyline(comp, pts, closed, layer_handle_by_name.get(lname) if lname else None)
            for item in dinfo.get("texts", ()):
                write_text_item(comp, item)
            for item in dinfo.get("dims", ()):
                write_dim_item(comp, item)
            for child_key, inst_name, m3, tr, lname, hidden in dinfo["children"]:
                comp.add_instance(
                    def_handles[child_key],
                    name=inst_name,
                    translation=tr,
                    matrix3x3=m3,
                    layer=layer_handle_by_name.get(lname) if lname else None,
                    hidden=hidden,
                )
                stats["instances_written"] += 1
        def_handles[dk] = comp
        stats["definitions_written"] += 1

    for faces, hidden in ((root_faces, False), (hidden_root_faces, True)):
        for face, spec, lname in faces:
            write_face(builder, face, spec, layer_handle_by_name.get(lname) if lname else None, hidden)

    for polylines, hidden in ((root_polylines, False), (hidden_root_polylines, True)):
        for pts, closed, lname in polylines:
            write_polyline(builder, pts, closed, layer_handle_by_name.get(lname) if lname else None, hidden)

    for item in root_texts:
        write_text_item(builder, item)
    for item in root_dims:
        write_dim_item(builder, item)

    for dk, inst_name, m3, tr, lname, hidden in root_instances:
        builder.add_instance(
            def_handles[dk],
            name=inst_name,
            translation=tr,
            matrix3x3=m3,
            layer=layer_handle_by_name.get(lname) if lname else None,
            hidden=hidden,
        )
        stats["instances_written"] += 1

    used_scene_names = set()
    for raw_name, eye_in, target_in, up_tup, perspective, fov_deg, ortho_h_in, hidden_names in scene_specs:
        base_sname = _truncate_utf16(raw_name, 240) or "Scene"
        sname = base_sname
        if sname in used_scene_names:
            idx = 1
            while f"{base_sname}_{idx}" in used_scene_names:
                idx += 1
            sname = f"{base_sname}_{idx}"
        used_scene_names.add(sname)
        hidden_handles = [
            layer_handle_by_name[ln] for ln in hidden_names if ln in layer_handle_by_name
        ]
        try:
            builder.add_scene(
                sname,
                eye_in,
                target_in,
                up_tup,
                perspective=perspective,
                fov=fov_deg,
                ortho_height=ortho_h_in,
                hidden_layers=hidden_handles,
            )
        except Exception as exc:  # noqa: BLE001
            stats["scenes_skipped"] += 1
            print(f"openskp export: skipped scene {sname!r}: {exc}")

    stats["materials_written"] = len(material_handle_by_key)
    stats["layers_written"] = len(layer_handle_by_name)

    with open(filepath, "wb") as f:
        f.write(builder.to_bytes())

    extra_skipped = []
    if stats["scenes_skipped"]:
        extra_skipped.append(f"{stats['scenes_skipped']} scenes skipped")
    if stats["annotations_skipped"]:
        extra_skipped.append(f"{stats['annotations_skipped']} annotations skipped")
    extra_note = f", {', '.join(extra_skipped)}" if extra_skipped else ""
    print(
        f"openskp export: {stats['objects_exported']} objects, "
        f"{stats['definitions_written']} definitions, {stats['instances_written']} instances, "
        f"{stats['faces_written']} faces written, {stats['faces_skipped']} skipped{extra_note}, "
        f"{stats['materials_written']} materials, {stats['layers_written']} layers"
    )
    return stats
