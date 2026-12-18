---
name: blender-headless
description: How to model, light, render and convert 3D scenes with the headless Blender tools (mcp_blender_*) without
  rediscovering bpy basics each time.
when_to_use: Any task that creates or edits a 3D model, scene or render in Blender, or converts 3D files
  (glb, obj, fbx, stl, usd). Load it once at the start, then follow the workflow.
enabled: true
created_by: atom
---

# Headless Blender

Tools: `mcp_blender_info`, `mcp_blender_run_python`, `mcp_blender_scene_info`, `mcp_blender_render`,
`mcp_blender_convert`, `mcp_blender_list_files`. Every call is a **fresh Blender process**: nothing survives unless it
is saved in a `.blend`. Paths are relative to the Blender workspace, which is the project folder of this chat/agent (or Atom's default working
folder when there is no project). It is the same folder `run_command` and the file tools use, so `.blend` files and renders
sit next to the project's other files. Never pass a folder yourself.

## Workflow
1. `info` once (version, engines, existing files).
2. Build in **several small scripts**, not one huge one. First script: clear the scene and start the file
   (`save_as="ship.blend"`). Later scripts: `blend_file="ship.blend", save_as="ship.blend"` to add a part.
3. After each part: `scene_info` (names, dimensions, positions) to check it, not guesses.
4. Add camera + lights + world, then `render` a quick preview (`engine="BLENDER_WORKBENCH"`, 640x360).
5. Look at the picture if you can (images are returned as files in the workspace); fix, repeat.
6. Final: `render` with `engine="CYCLES"`, `samples=64`, 1920x1080. Export with `convert` if a game/web format is wanted.

## Script rules (`bpy`, `bmesh`, `math`, `Vector`, `Matrix`, `Euler` are already imported)
- A fresh scene has a Cube, Camera and Light. Clear it first:
  `bpy.ops.object.select_all(action='SELECT'); bpy.ops.object.delete()`
- Print what you need to know; only prints come back. Errors show as `[exit 1]` plus the traceback: fix and rerun.
- Name every object (`obj.name = "hull"`) so later scripts and `scene_info` can find it: `bpy.data.objects["hull"]`.
- Prefer `bmesh` / `bpy.data.meshes.new` + `from_pydata` over `bpy.ops` for shapes (ops depend on context).
- Dimensions are metres; Z is up. Keep the model near the origin and about 1-20 units big.
- Nodes: find by type, never by name: `next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")`.
  Colour/metal/roughness go on its inputs (`inputs["Base Color"]`, `"Metallic"`, `"Roughness"`), not `diffuse_color`.
- Enum values: read them (`bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items`), don't hardcode;
  assigning a wrong engine raises TypeError listing the valid ones.
- Shading: `bpy.ops.object.shade_smooth()` for curved parts; add a Bevel modifier (`width=0.01, segments=2`) on hard-surface
  parts so edges catch light; Subdivision modifier (`levels=2`) for organic shapes. Apply with `bpy.ops.object.modifier_apply`.

## Snippets
Principled material:
```python
def mat(name, color, metal=0.0, rough=0.5, emit=None, strength=0):
    m = bpy.data.materials.new(name); m.use_nodes = True
    b = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    b.inputs["Base Color"].default_value = (*color, 1); b.inputs["Metallic"].default_value = metal
    b.inputs["Roughness"].default_value = rough
    if emit:
        b.inputs["Emission Color"].default_value = (*emit, 1); b.inputs["Emission Strength"].default_value = strength
    return m
```
Camera that looks at a point:
```python
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam")); bpy.context.collection.objects.link(cam)
cam.location = (12, -14, 6)
cam.rotation_euler = (Vector((0, 0, 0)) - cam.location).to_track_quat('-Z', 'Y').to_euler()
bpy.context.scene.camera = cam
```
Three-point lights: area light key (energy 800, above-front-left), fill (energy 200, right), rim (energy 500, behind).
`bpy.data.lights.new(name, 'AREA')`; set `.energy` and `.size`. Dark world: `w = bpy.context.scene.world or bpy.data.worlds.new("w")`,
`w.use_nodes = True`, background node `inputs[0].default_value = (0.01, 0.01, 0.02, 1)`.
Panel detail: build one small box, then copy it many times with `obj.copy()` + `data.copy()` and a seeded `random.Random(7)`.

## Detail ladder (for "highly detailed")
Primary shapes, then secondary (panels, vents, trim, recesses via Boolean difference), then tertiary (rivets, antennas,
greebles with a seeded random), then materials (varied roughness, a darker "dirt" colour on recesses), then lighting, then render.
Do not copy a protected, branded design; make an original with its own name, shapes and colours.

## Limits
Calls time out (`timeout` argument, default 120 s for scripts, 600 s for renders). Cycles final renders are slow on CPU:
preview first, keep samples low, use `denoise` (`scene.cycles.use_denoising = True`).
