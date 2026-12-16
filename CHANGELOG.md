# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

- chore: bundle openskp 1.10.0 instead of 1.8.0
- fix(import): lines hidden in SketchUp are left out, as they are on faces; they used to import as loose edges
- fix(import): parts drawn more than 100 m from their own origin keep full precision; their faces, loose edges and nested components stay together, and their SketchUp edges stay marked for export
- fix(import): SketchUp 2025 materials that share one picture show it, where some showed a bump map as their colour
- fix(import): more files open: SketchUp 3, 4 and 5 files with component thumbnails, and older files with images from before 2014
- fix(import): dimensions of 2020 and earlier files that are attached to something inside a component are imported instead of being skipped
- feat(export): export cameras in a `Scenes` collection as SketchUp scenes, keeping perspective or parallel projection, field of view or orthographic height, orientation and tab order
- feat(export): export loose edges and curves as SketchUp polylines (`add_polyline`) in their owning component definition and on their tag, pairing imported `(lines)` objects with their mesh components and skipping edges owned by faces
- feat(export): write both front and back materials and UVs for faces painted on both sides (`Front | Back` materials and `Geometry → Backfacing` Mix Shaders), including separate front/back textures, holed faces, and nested/rotated/mirrored components; single-sided faces export unchanged

## [0.8.0] - 2026-12-05

- fix(export): write each SketchUp face back whole, holes included, instead of the triangles import cut it into, which showed every triangulation line in SketchUp; import marks SketchUp's own edges (`sketchup_edge` edge attribute) so faces side by side stay apart, and flat same-material triangles of other meshes are joined too
- feat(export): write texture images, placed on each face by its UVs at the tile size the faces show, instead of the image's average colour
- fix(export): a face painted only on its back keeps the paint on its back, where it used to move to the front

## [0.7.0] - 2026-12-04

- feat(export): write SketchUp's Hide flag for groups and components imported hidden and still hidden in Blender (#55)
- fix(export): faces SketchUp's file format can't store as one flat polygon (quads far from the origin, where Blender's coordinates round off their plane, or warped a hair) are written as Blender's own triangles instead of being left out, which left holes in SketchUp (#45, #56)
- fix(export): the export message says how many faces were skipped (#56)

## [0.6.0] - 2026-12-04

- chore: bundle openskp 1.8.0 (#52)
- fix(import): place text labels at their anchor plus the leader, which SketchUp stores as a vector (pushpin leaders in the owner's space, view-based leaders in the saved view's frame); labels of files made in SketchUp were in the wrong place (#52)
- fix(import): join the two sides of a face that has one textured material placed differently on each side into one polygon whose back reads `UVMap_back`, instead of two polygons lying in each other (#52)
- fix(import): don't show the library's advice to install Pillow for recoloured textures; the add-on tints them itself (#52)
- feat(import): groups and components hidden in SketchUp import hidden in viewports and renders, with everything inside them (`sketchup_hidden` on the hidden placement) (#53)

## [0.5.0] - 2026-12-04

- feat(import,export): build one shared shader node group per SketchUp material across single-sided and `Front | Back` materials, and read colours and textures from it on export (#41)
- fix(import): remove Blender's default Principled BSDF from imported materials when Blender's interface isn't in English (#47)
- docs: rewrite the README around installing, the import options, what carries over on import and export, limitations and troubleshooting (#50)

## [0.4.0] - 2026-11-26

- fix(import): show the painted side in Solid view when the other side is unpainted (#25)
- feat(import): report partial classic .skp reads ahead of other warnings (#30)
- ci: test on Blender 4.2.4, 4.5.16 and 5.3.0, installing the release zip (#31)
- fix(import): keep one orientation across a painted surface (#34)
- feat(import): import SketchUp scenes as Blender cameras (#32)
- feat(export): export collection instances as SketchUp components (#36)
- feat(import): import SketchUp texts and dimensions (#37)
- feat(import,export): option to import components as linked duplicates and round-trip them as SketchUp components (#39)
- chore: bundle openskp 1.7.0, enabling scene cameras, 2021+ component annotations, dimension offsets with witness lines, style front/back unpainted face colours (#16), classic instance tags/paint, and canonical component GUIDs
- fix(import): add tag-colour option for unpainted faces, weld loose-edge curve vertices, keep stacked coplanar faces valid, preserve front paint on flat multi-material surfaces, and ignore all-opaque 32-bit texture alpha (#16)
