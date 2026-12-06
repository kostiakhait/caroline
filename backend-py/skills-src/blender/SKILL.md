---
name: blender
description: Use for any work with Blender -- making or changing 3D models, rigs, materials, renders, exports (glTF/FBX), batch conversion. Blender is installed by itself when it is missing.
---

# Blender

1. `blender_ensure` (tool group dev-tools) gives the path of Blender, installing it first if the computer has none.
   Never say Blender is unavailable before calling it, and never replace a model with a stand-in built from
   primitives in game code.
2. Work headless with a Python script: `"<blender>" --background [file.blend] --python script.py -- <args>`.
   Start a new file with `bpy.ops.wm.read_factory_settings(use_empty=True)`; save with
   `bpy.ops.wm.save_as_mainfile`; export with `bpy.ops.export_scene.gltf` or `bpy.ops.export_scene.fbx`.
3. A script error does not always change the exit code: add `--python-exit-code 1` before `--python`, and read the output.
4. Render and look at the result before saying it is done.
5. Use at most 8 CPU cores (`--threads 8`) for renders and bakes.

For a Ferret game, also open the `ferret` skill: it names the skill for models, humans, clothing and the rest.
