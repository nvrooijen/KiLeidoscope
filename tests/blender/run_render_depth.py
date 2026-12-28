"""Headless Blender check of render_depth: a perspective camera close up gets a near limit that resolves thin sheets.

blender --background --factory-startup --python-exit-code 1 --python tests/blender/run_render_depth.py
"""

import math
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
from kileido import render_depth  # noqa: E402

DISTANCE, SIZE = 0.15, 0.03


def sheet(name, z, color, collection, cells=1):
    mesh = bpy.data.meshes.new(name)
    at = [-SIZE + 2 * SIZE * k / cells for k in range(cells + 1)]
    n = cells + 1
    mesh.from_pydata([(x, y, z) for y in at for x in at], [],
                     [(j * n + i, j * n + i + 1, (j + 1) * n + i + 1, (j + 1) * n + i)
                      for j in range(cells) for i in range(cells)])
    material = bpy.data.materials.new(name)
    tree = material.node_tree
    tree.nodes.clear()
    glow, out = tree.nodes.new("ShaderNodeEmission"), tree.nodes.new("ShaderNodeOutputMaterial")
    glow.inputs["Color"].default_value = (*color, 1)
    tree.links.new(glow.outputs[0], out.inputs["Surface"])
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    return obj


def red_share(scene):
    """How much of the picture shows the sheet that lies underneath."""
    path = Path(tempfile.gettempdir()) / "kileido_render_depth.png"
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(str(path), check_existing=False)
    rgb = np.array(image.pixels[:], np.float32).reshape(-1, 4)[:, :3]
    bpy.data.images.remove(image)
    return float((rgb[:, 0] > rgb[:, 1]).mean())


def animated(scene):
    """The animation rendered: per frame, the shares of the picture that show the sheet on top and the one under it."""
    stem = Path(tempfile.gettempdir()) / "kileido_render_depth_"
    scene.render.filepath = str(stem)
    bpy.ops.render.render(animation=True)
    shares = []
    for frame in range(scene.frame_start, scene.frame_end + 1):
        image = bpy.data.images.load(f"{stem}{frame:04d}.png", check_existing=False)
        rgb = np.array(image.pixels[:], np.float32).reshape(-1, 4)[:, :3]
        bpy.data.images.remove(image)
        shares.append((float((rgb[:, 1] > 0.5).mean()), float((rgb[:, 0] > 0.5).mean())))
    return shares


def main():
    scene = bpy.context.scene
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    sheet("over", 5e-7, (0, 1, 0), scene.collection)  # 0.5 um over the other: a film capacitor's metal coat
    sheet("under", 0.0, (1, 0, 0), scene.collection, cells=7).rotation_euler.z = 0.4  # its faces lie otherwise
    data = bpy.data.cameras.new("camera")
    camera = bpy.data.objects.new("camera", data)
    scene.collection.objects.link(camera)
    camera.location, camera.rotation_euler = (0.0, -DISTANCE * math.sin(0.5), DISTANCE * math.cos(0.5)), (0.5, 0, 0)
    data.clip_start, data.clip_end, data.lens = 1e-4, 20.0, 150.0
    scene.camera, scene.render.engine = camera, "BLENDER_EEVEE"
    scene.eevee.taa_render_samples = 1
    scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = 200, 150, 100
    bpy.context.view_layer.update()

    # Without the fit the sheet underneath shows through; with it, nowhere, and the user's limit is back afterwards.
    render_depth.uninstall()
    before = red_share(scene)
    render_depth.install()
    after = red_share(scene)
    print("under sheet showing: %.3f without the fit, %.3f with it" % (before, after))
    assert before > 0.1 and after == 0.0, (before, after)
    assert math.isclose(data.clip_start, 1e-4, rel_tol=1e-5) and math.isclose(data.clip_end, 20.0)

    # A camera flying in, and out again: each frame by where the camera is in it, not where the frame before had it.
    here = camera.location.copy()
    for frame, far in ((1, 10.0), (2, 1.0), (3, 10.0), (4, 1.0)):
        camera.location = here * far
        camera.keyframe_insert("location", frame=frame)
    scene.frame_start, scene.frame_end = 1, 4
    scene.frame_set(1)
    for blur in (False, True):
        scene.render.use_motion_blur, scene.render.motion_blur_shutter = blur, 0.01
        shown = animated(scene)
        print("fly-in, motion blur %s: (over, under) per frame %s" % (blur, shown))
        assert all(over > 0.99 and under == 0.0 for over, under in (shown[1], shown[3])), shown  # close up
        assert all(over + under > 0.02 for over, under in (shown[0], shown[2])), shown  # far off: there, small
        assert math.isclose(data.clip_start, 1e-4, rel_tol=1e-5) and math.isclose(data.clip_end, 20.0)
    scene.render.use_motion_blur = False
    camera.animation_data_clear()
    camera.location = here
    bpy.context.view_layer.update()

    # Half the nearest thing that renders; a collection that does not render does not count.
    hidden = bpy.data.collections.new("hidden")
    scene.collection.children.link(hidden)
    sheet("in the way", 0.0, (1, 1, 1), hidden).location = camera.location * (1 - 0.005 / DISTANCE)  # 5 mm in front
    bpy.context.view_layer.update()
    near_it = render_depth.depth_range(scene, camera)[0]
    hidden.hide_render = True
    nearest = render_depth.depth_range(scene, camera)[0]
    assert near_it < 0.01 < 0.1 < nearest < DISTANCE, (near_it, nearest)

    # A wall that runs on behind the camera counts where it shows: 0.3 m to the side, in view metres away.
    wall = sheet("wall", 0.0, (1, 1, 1), scene.collection)
    wall.scale, wall.rotation_euler, wall.location = (100, 100, 1), (0, math.pi / 2, 0), (0.3, 0, 0)
    bpy.context.view_layer.update()
    corner = min(-(camera.matrix_world.inverted() @ (wall.matrix_world @ Vector(c))).z for c in wall.bound_box)
    assert corner < 0 and math.isclose(render_depth.depth_range(scene, camera)[0], nearest), corner
    wall.location.x = 0.0  # through the camera's own middle: its box touches the eye
    bpy.context.view_layer.update()
    assert render_depth.depth_range(scene, camera)[0] < 0.01
    bpy.data.objects.remove(wall)
    render_depth.fit(scene)
    assert math.isclose(data.clip_start, nearest / 2, rel_tol=1e-5), (data.clip_start, nearest)
    render_depth.restore()

    # An orthographic camera keeps the margin alone (its depth steps are even).
    data.type = "ORTHO"
    render_depth.fit(scene)
    assert math.isclose(data.clip_start, 1e-4, rel_tol=1e-5), data.clip_start
    render_depth.restore()
    render_depth.uninstall()
    print("render_depth: all checks passed")


main()
