# OpenSKP Import/Export for Blender

[![License: GPL v3+](https://img.shields.io/badge/License-GPLv3+-blue.svg)](https://www.gnu.org/licenses/gpl-3.0.html)
[![Latest release](https://img.shields.io/github/v/release/iamahsanmehmood/blender-openskp?label=release)](https://github.com/iamahsanmehmood/blender-openskp/releases/latest)
[![Blender Extensions downloads](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fiamahsanmehmood%2Fblender-openskp%2Fbadges%2Fextensions-downloads.json)](https://extensions.blender.org/add-ons/openskp-import-export/)
[![GitHub downloads](https://img.shields.io/github/downloads/iamahsanmehmood/blender-openskp/total?label=GitHub%20downloads)](https://github.com/iamahsanmehmood/blender-openskp/releases)
[![Views](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fiamahsanmehmood%2Fopenskp%2Fbadges%2Fviews-blender-openskp.json)](https://github.com/iamahsanmehmood/openskp/blob/badges/views-history.json)
[![GitHub Stars](https://img.shields.io/github/stars/iamahsanmehmood/blender-openskp?style=social)](https://github.com/iamahsanmehmood/blender-openskp)

Open SketchUp (`.skp`) files in Blender, and save Blender scenes as `.skp`,
without SketchUp installed. Built on [OpenSKP](https://github.com/iamahsanmehmood/openskp),
an open-source (MIT) reader and writer for the SketchUp file format.
Everything it needs is bundled, so it works offline right after you install it.

- **Import** SketchUp 2021+ files and classic files from SketchUp 3 to 2020:
  geometry, components and groups, materials and textures, tags, scenes, and
  optionally texts and dimensions.
- **Export** meshes, collection instances and materials to a `.skp` file that
  opens in SketchUp 2017 and later.

![The same garden studio model in SketchUp 2025 and rendered in Blender after importing it with this add-on](docs/images/import.png)

<sub>SketchUp 2025 and Blender 4.5 with add-on 0.8.0. The model is
[`docs/samples/garden_studio.skp`](docs/samples/garden_studio.skp), so you can try it yourself.</sub>

## Contents

- [Featured](#featured)
- [Install](#install)
- [Quick start](#quick-start)
- [Import options](#import-options)
- [What carries over](#what-carries-over)
- [Working with imported models](#working-with-imported-models)
- [Exporting](#exporting)
- [Limitations](#limitations)
- [Compatibility](#compatibility)
- [Troubleshooting](#troubleshooting)
- [How it's tested](#how-its-tested)
- [Related projects](#related-projects)
- [Custom work](#custom-work)
- [Contributing](#contributing)
- [License](#license)

## Featured

This add-on has been covered by [Blender 3D Architect](https://www.youtube.com/@blender3darchitect), a YouTube channel about Blender for architecture:

<table>
<tr>
<td align="center" width="50%">
<a href="https://www.youtube.com/watch?v=q-Gjsa4tuPU"><img src="https://img.youtube.com/vi/q-Gjsa4tuPU/mqdefault.jpg" alt="Blender and FreeCAD Can Now Read and Write SketchUp Files (video)" width="100%"></a><br>
<b>Blender and FreeCAD Can Now Read and Write SketchUp Files</b><br>
<sub>Blender 3D Architect · October 2026</sub>
</td>
<td align="center" width="50%">
<a href="https://www.youtube.com/watch?v=M43s__dC3FM"><img src="https://img.youtube.com/vi/M43s__dC3FM/mqdefault.jpg" alt="Blender 5.3 Just Made Importing SketchUp Files Easier Than Ever (video)" width="100%"></a><br>
<b>Blender 5.3 Just Made Importing SketchUp Files Easier Than Ever</b><br>
<sub>Blender 3D Architect · November 2026</sub>
</td>
</tr>
</table>

## Install

**From Blender (easiest):** the add-on is on the official
[Blender Extensions Platform](https://extensions.blender.org/add-ons/openskp-import-export/).
In Blender, open **Edit → Preferences → Get Extensions**, search for
**OpenSKP**, and click **Install**.

**From a zip:**

1. Download a zip:
   - the [latest release](https://github.com/iamahsanmehmood/blender-openskp/releases/latest), or
   - the latest `main` (green **Code** button → **Download ZIP**), if you need
     a fix that hasn't been released yet. It installs the same way.
2. In Blender, open **Edit → Preferences → Get Extensions**, click the
   dropdown at the top right, choose **Install from Disk**, and pick the zip.

There is no separate dependency step. The libraries OpenSKP needs
(`mapbox_earcut`, `shapely`, `defusedxml`) ship inside the package as
[Python wheels](https://docs.blender.org/manual/en/latest/advanced/extensions/python_wheels.html),
and Blender installs them with the add-on.

## Quick start

**Import:** **File → Import → SketchUp (.skp)**, pick a file, and set the
options in the side panel of the file browser ([below](#import-options)).
When it finishes, the status bar shows what was imported, for example
`Imported 12 unique meshes (40 placed), 3 loose-edge groups (3 placed), 2 scene cameras`.

**Export:** select the objects to export, or select nothing to export
everything visible, then **File → Export → SketchUp (.skp)**. The status bar
shows the number of faces, components and instances written.

From Python:

```python
bpy.ops.import_scene.openskp(filepath="/path/to/model.skp", keep_hierarchy=True)
bpy.ops.export_scene.openskp(filepath="/path/to/out.skp")
```

## Import options

| Option | Default | What it does |
|---|---|---|
| **Keep SketchUp Hierarchy** | On | Keeps SketchUp's groups and components as a tree of parented Empties named after them, so the Outliner shows SketchUp's tree. Selecting, moving or hiding a whole sofa takes one click. Off: every placement sits at the top level. |
| **Components as Linked Duplicates** | Off | Imports each component's parts as mesh objects that share one mesh (like **Alt+D** copies), placed directly in the scene. Off: components come in as collection instances (see [below](#components-and-where-to-edit-them)). |
| **Import Annotations** | Off | Imports SketchUp texts and linear dimensions as Blender text objects and lines, in an `Annotations` collection under each tag. |
| **Unpainted Faces** | Style Colours | How faces with no paint are coloured. **Style Colours**: the SketchUp style's front and back face colours. **Tag Colour**: each placement's tag colour, on both sides. |
| **Preserve Quads** | Off | Reconstructs quads from QuadFace Tools diagonals (soft, smooth, cast shadows off) and planar 4-sided faces when both triangles share the same material. |

## What carries over

| | Import | Export |
|---|---|---|
| **Faces** | Triangulated meshes, with holes cut correctly. Shared vertices are welded; UV seams are kept. SketchUp's own edges are marked (see [below](#exporting)). | Each SketchUp face is written back whole, holes included. Planar polygons stay whole; only non-planar ones are triangulated. |
| **Edges and curves** (lines not on a face) | Loose-edge mesh objects | Loose edges and curves are written as SketchUp polylines in their component and on their tag (face edges are not duplicated) |
| **Components and groups** | Collection instances, or linked duplicates; with the hierarchy as Empties | Collection instances, linked duplicates and imported hierarchy Empties become SketchUp components and instances, with position, rotation, scale and mirroring |
| **Materials** (colour and opacity) | One material per SketchUp material, named after it, built on a shared shader node group | One SketchUp material per Blender material, including edits you make in the node group |
| **Textures** | The image is packed into the `.blend`, with UVs. Colorized textures are tinted. | The image itself, placed by the UVs. Colorized (tinted) textures are written as their average colour |
| **Front and back paint** | Both sides, in one `Front \| Back` material | Both sides, including separate front and back textures and UVs |
| **Tags** (layers) | One collection per tag; hidden tags import hidden | Each object's collection becomes its tag |
| **Scenes** | Cameras in a `Scenes` collection, perspective or parallel; the first is the active camera | Cameras in a `Scenes` collection become SketchUp scenes, with position, direction, up vector, projection, FOV and order |
| **Texts and dimensions** | Optional, see [Import Annotations](#import-options) | Imported texts and linear dimensions, with their tags, leaders, offsets and custom labels |
| **Modifiers** | | Active modifiers, including Geometry Nodes, are applied |
| **Units** | Inches to metres | Metres to inches |

## Working with imported models

### Components, and where to edit them

By default, each SketchUp component is built once and placed with
**collection instances**. A component placed 1,000 times costs one mesh, and
editing it updates every placement, as in SketchUp.

What you see in the viewport is an Empty that shows the collection, so
pressing **Tab** on it does nothing. The editable meshes live in the Outliner
under **`<file name> (source geometry)`**, a collection excluded from the view
layer so it doesn't render twice at the origin. Tick its checkbox, select
the object inside, and press **Tab**.

If you'd rather edit in place, turn on **Components as Linked Duplicates**.
Each part is then a normal mesh object sharing its mesh with every copy: Tab
into any copy and all of them update. An Empty is added only where a
component contains other components or groups, so **Select → Select Grouped →
Children** picks all of its parts.

![The deck board component, placed 40 times in SketchUp, in the Blender Outliner as one source mesh and 40 collection instances; tags become collections](docs/images/structure.png)

With **Keep SketchUp Hierarchy**, every placement also carries its
definition name (`sketchup_definition`) and SketchUp GUID (`sketchup_guid`) as
custom properties.

### Materials

Each SketchUp material becomes one **shader node group** named after it. The
Blender materials on the faces use these groups:

- a material painted on one or both sides uses its group;
- a face painted differently on each side gets a material named
  `Front | Back`, which mixes the two groups on **Geometry → Backfacing**, so
  EEVEE and Cycles show each side's own paint. A back-side texture reads its
  coordinates from a second UV layer, `UVMap_back`.

To recolour a SketchUp material everywhere, open the group (select its node in
the Shader Editor and press **Tab**) and change the colour or image inside.
Every face that uses it changes, and export writes the new colour.

![The Cedar cladding material in SketchUp, and in Blender as one shared node group in the Shader Editor with its texture packed into the .blend](docs/images/materials.png)

A few details:

- **Colours** are converted from SketchUp's sRGB to Blender's scene-linear
  values and back, so a grey looks the same grey as in SketchUp.
- **Solid view** can't read node trees. It shows the painted side's colour,
  or the front paint when both sides are painted.
- **Colorized textures** (SketchUp's recoloured copies of a texture) get a
  Mix node labelled "SketchUp colorize". It approximates SketchUp's own hue
  shift and is close on wood and fabric.
- **Transparency:** textures with see-through pixels (fences, leaves) use
  EEVEE's **Dithered** mode, so their holes show what's behind them from any
  angle. Translucent colours such as glass use **Blended**, which is smoother.
- **Texture formats:** PNG, JPEG, TIFF and TGA textures are packed into the
  `.blend`, so nothing depends on a file path. A GIF texture is left out,
  because Blender opens GIFs as movies. A left-out texture is reported, with
  the material and format named.

### Tags, scenes and annotations

- **Tags** become collections, one per tag. A tag that is hidden in SketchUp
  imports with its collection hidden: off by default, one click to show.
- **Hidden groups and components** (SketchUp's *Hide*) import hidden in
  viewports and renders, together with everything inside them; the hidden
  placement itself carries a `sketchup_hidden` property. Hidden faces are left
  out, and so are lines hidden in SketchUp. Export writes the placement back
  hidden, with what is inside it, while it is still hidden in Blender; show it
  again and it is exported shown.
- **Scenes** become cameras in a `Scenes` collection, named after the scene
  tabs. Scenes that don't save a camera position (tag-only or shadow-only
  scenes) are skipped.

  ![Two SketchUp scenes, Garden and Plan, next to the Blender cameras they became](docs/images/scenes.png)
- **Annotations** (with **Import Annotations** on): texts become text objects
  at their label points; each linear dimension becomes a line with its
  measured length (or custom text) in metres, with witness lines when it has
  an offset. Inside a component or group they are parented to its Empty, so
  they move and hide with it. Screen texts, which have no 3D position, are
  skipped and counted in the report.

## Exporting

![A Blender scene exported to .skp and opened in SketchUp 2025: before 0.8.0 faces were triangles with flat colours; now SketchUp's own faces and real textures](docs/images/export.png)

- **What is exported:** the selected objects, or every visible object when
  nothing exportable is selected. Groups and components imported hidden
  (SketchUp's *Hide*) and still hidden are exported too, with SketchUp's
  hidden flag.
- **Components:** each instanced collection, set of linked duplicates, or
  imported hierarchy is written once as a SketchUp component, and each
  placement as an instance of it. So a model you imported can be exported
  back with its components intact: select the placed Empties, or nothing.
- **Plain meshes** stay loose geometry at the top level of the file, even
  when parented to an Empty or armature.
- **Faces:** import cuts each SketchUp face into triangles, and marks the
  mesh edges that are SketchUp's own in a `sketchup_edge` edge attribute.
  Export joins the triangles back into the faces they came from, holes
  included, so SketchUp shows no triangulation lines; two faces side by side
  stay two. Triangles of meshes made in Blender (or imported by an earlier
  version) are joined where they lie flat against each other with one
  material.
- **Tags:** an object's collection becomes its SketchUp tag. Objects left in
  the default, unrenamed `Collection` go to SketchUp's default tag.
- **Materials:** each polygon's material becomes a SketchUp material, with
  its colour and opacity; one SketchUp material per Blender material. A
  polygon with no material is exported unpainted.
- **Textures:** a material whose Base Color reads an Image Texture node is
  written with its image (PNG, JPEG and TIFF as they are, other formats as
  PNG), placed on each face by the mesh's UVs, at the tile size the faces
  show it. A colorized texture, or a colour built from other nodes, is
  written as one colour.
- **Scenes:** visible cameras in a `Scenes` collection become SketchUp scene
  tabs in collection order, keeping perspective or parallel projection, field
  of view or orthographic height, and camera orientation.
- **Texts and dimensions:** imported SketchUp texts and linear dimensions (from
  **Import Annotations**) are written back with their tag, leader vector,
  dimension offset, custom label and owning component.
- **File version:** SketchUp 2017 format, which opens in SketchUp 2017 and
  every later version.

## Limitations

**Export:**

- Doesn't write yet: SketchUp's colorize tint (a tinted texture is written as
  its average colour) and soft and smooth edges.
- Separate loose lines that meet end to end in Blender are written as one
  SketchUp curve, because Blender doesn't record which lines were a curve.

**Import:**

- Per-face tag colours inside one mesh, and SketchUp's *Color by Tag* style
  setting, aren't applied yet.
- GIF textures are left out (see [Materials](#materials)).
- Speed on very large production files hasn't been measured yet.

## Compatibility

- **Blender** 4.2.4 or later. Every change is tested on Blender 4.2.4,
  4.5.16 and 5.3.0. Blender 4.2.0 to 4.2.3 pick the wrong bundled library
  builds for their Python version, so they aren't supported.
- **Platforms:** Windows x64, macOS (Intel and Apple Silicon), Linux x86-64.
  Linux on ARM isn't supported, because the bundled libraries have no ARM
  builds.
- **Interface language:** any. Before 0.5.0, importing with Blender's
  interface in a language other than English could fail
  ([#47](https://github.com/iamahsanmehmood/blender-openskp/issues/47)).
- **OpenSKP:** the add-on bundles OpenSKP 1.10.0.

## Troubleshooting

**The import fails with "OpenSKP import failed: …".** Please
[open a bug report](https://github.com/iamahsanmehmood/blender-openskp/issues/new?template=bug_report.md)
with your Blender version, the add-on version (**Edit → Preferences → Add-ons**),
and the `.skp` file if you can share it. The full error helps most. To get
it, run the import from Blender's Python console:

```python
bpy.ops.import_scene.openskp(filepath=r"C:\path\to\model.skp")
```

**Warnings during import.** The status bar shows the first one; all of them
are printed in the system console (on Windows **Window → Toggle System
Console**; on macOS and Linux, start Blender from a terminal).

**A component won't go into Edit Mode.** It's a collection instance; see
[Components, and where to edit them](#components-and-where-to-edit-them).

## How it's tested

Every pull request runs the test suite in headless Blender 4.2.4, 4.5.16 and
5.3.0, after installing the add-on from its built zip the way a user would.
The tests import real `.skp` files and compare the result with what OpenSKP
reads independently from the same file: mesh and placement counts, each
polygon's material, texture image sizes, tags and their visibility, scene
cameras, and text and dimension positions. Several test files were saved with
SketchUp's own C library, so the expected values come from SketchUp itself.
Exports are read back with OpenSKP and checked for vertex positions, tags,
material colours and opacity, and component structure. The tests also import
with Blender's interface in Portuguese.

To run them yourself, see [CONTRIBUTING.md](CONTRIBUTING.md#running-tests).

## Related projects

- [OpenSKP](https://github.com/iamahsanmehmood/openskp): the `.skp` reader
  and writer underneath, for Python, TypeScript, C++, .NET, Dart and Rust.
- [FreeCAD add-on](https://github.com/iamahsanmehmood/freecad-openskp):
  SketchUp import and export for FreeCAD.
- [Web viewer](https://iamahsanmehmood.github.io/openskp/): open a `.skp` in
  your browser.
- [openskp.com](https://openskp.com)

This is a standalone add-on, not part of any one BIM add-on, so any Blender
workflow (Bonsai included) can use it through the normal **File → Import** and
**File → Export** menus. That approach was suggested by an IfcOpenShell
maintainer in
[IfcOpenShell/IfcOpenShell#9481](https://github.com/IfcOpenShell/IfcOpenShell/issues/9481).

## Custom work

This add-on is free, and bug reports stay free: use the
[issue tracker](https://github.com/iamahsanmehmood/blender-openskp/issues).

If you need something it does not do, I take paid work:

- a custom Blender add-on or Python script for your studio's workflow;
- a batch pipeline that turns SketchUp files into Blender scenes, renders or
  other formats;
- SketchUp import and export inside your own tool, built on
  [OpenSKP](https://github.com/iamahsanmehmood/openskp).

Reach me on [Upwork](https://www.upwork.com/freelancers/~013b870f45cd7e4345) or
[Fiverr](https://www.fiverr.com/me_ahsanmehmood). Say what you have and what you
need, and I'll reply with a fixed price.

## Contributing

Bug reports, ideas and pull requests are welcome. See
[CONTRIBUTING.md](CONTRIBUTING.md) for setting up, running the tests and
opening a pull request, and the
[good first issues](https://github.com/iamahsanmehmood/blender-openskp/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
for a place to start. This project follows the
[Contributor Covenant](CODE_OF_CONDUCT.md).

## License

GPL-3.0-or-later; see [LICENSE](LICENSE). The Blender Extensions Platform
requires this license for every add-on. The bundled OpenSKP library in
`wheels/` stays MIT-licensed; see
[its repository](https://github.com/iamahsanmehmood/openskp) for its license.
