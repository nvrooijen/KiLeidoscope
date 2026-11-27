"""Headless Blender checks of the woven braid (braid.py): a round braid (a cable's shield)
and a flat strap, straight and bent, each strand a closed solid turned outward, no strand
through another, within the vertex budget, a strap as thick as asked.

blender --background --factory-startup --python tests/blender/run_braid.py
"""

import math
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils.bvhtree import BVHTree

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
from kileido import braid  # noqa: E402

BUDGET = 250_000  # vertices for a 30 mm round braid of 3 mm across


def straight(length):
    """A straight path along y (a wire's run in its footprint's frame), `length` long."""
    return np.array(((0.0, 0.0, 0.0), (0.0, length, 0.0))), np.array(((0.0, 1.0, 0.0), (0.0, 1.0, 0.0)))


def bent(rise, radius, run, steps=16):
    """Up z `rise`, a quarter bend of `radius` towards +y, then `run` along y (the YZ plane,
    as wires.py's paths)."""
    points, tangents = [(0.0, 0.0, 0.0), (0.0, 0.0, rise)], [(0.0, 0.0, 1.0)] * 2
    for step in range(1, steps + 1):
        angle = 0.5 * math.pi * step / steps
        points.append((0.0, radius - radius * math.cos(angle), rise + radius * math.sin(angle)))
        tangents.append((0.0, math.sin(angle), math.cos(angle)))
    points.append((0.0, radius + run, rise + radius))
    tangents.append((0.0, 1.0, 0.0))
    return np.array(points), np.array(tangents)


def to_object(name, built):
    vertices, faces, smooth = built
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices.tolist(), [], faces)
    mesh.polygons.foreach_set("use_smooth", smooth)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def closed(faces):
    """Every edge of the mesh shared by exactly two faces."""
    edges = np.array([(min(a, b), max(a, b)) for face in faces for a, b in zip(face, face[1:] + face[:1])])
    _, counts = np.unique(edges, axis=0, return_counts=True)
    return bool((counts == 2).all())


def islands(faces, count):
    """Each vertex's island (the lowest vertex index joined to it by edges)."""
    edges = np.array([(a, b) for face in faces for a, b in zip(face, face[1:] + face[:1])])
    labels = np.arange(count)
    while True:
        low = np.minimum(labels[edges[:, 0]], labels[edges[:, 1]])
        joined = labels.copy()
        np.minimum.at(joined, edges[:, 0], low)
        np.minimum.at(joined, edges[:, 1], low)
        joined = joined[joined]
        if np.array_equal(joined, labels):
            return labels
        labels = joined


def signed_volumes(obj):
    """Each closed piece's volume (m^3), by island: positive when its faces turn outward."""
    mesh = obj.data
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    mesh.calc_loop_triangles()
    corners = np.empty(len(mesh.loop_triangles) * 3, np.int64)
    mesh.loop_triangles.foreach_get("vertices", corners)
    corners = corners.reshape(-1, 3)
    tris = co.reshape(-1, 3)[corners]
    each = np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])) / 6
    labels = islands([tuple(polygon.vertices) for polygon in mesh.polygons], len(mesh.vertices))
    keys, which = np.unique(labels[corners[:, 0]], return_inverse=True)
    volumes = np.zeros(len(keys))
    np.add.at(volumes, which, each)
    return volumes


def crossings(vertices, faces):
    """Pairs of faces that cut through each other, not counting neighbours (faces sharing a
    vertex)."""
    tree = BVHTree.FromPolygons(vertices.tolist(), faces, all_triangles=False)
    sets = [set(face) for face in faces]
    return [(a, b) for a, b in tree.overlap(tree) if a < b and not sets[a] & sets[b]]


def check(name, built, expect_strands=None):
    vertices, faces, smooth = built
    obj = to_object(name, built)
    assert closed(faces), name
    volumes = signed_volumes(obj)
    assert (volumes > 0).all(), (name, volumes.min())
    crossed = crossings(vertices, faces)
    assert not crossed, (name, len(crossed), crossed[:5])
    print("KLS_BRAID", name, "vertices", len(vertices), "strands", len(volumes))
    if expect_strands is not None:
        assert len(volumes) == expect_strands, (name, len(volumes), expect_strands)
    return obj


def main():
    assert bpy.app.background

    # Round, 30 mm long on 3 mm across (inside): within the budget, clear of what it lies on,
    # two sets of carriers of parallel strands
    points, tangents = straight(30e-3)
    built = braid.braid(points, tangents, 1.5e-3)
    sets = braid.layout(1.5e-3)
    print("KLS_BRAID layout round 3 mm", sets)
    (count, strands, diameter, middle), = sets
    assert 5 <= strands <= 8 and count in (8, 12) and diameter == braid.STRAND_M
    check("round 3 mm", built, 2 * count * strands)
    vertices = built[0]
    assert len(vertices) < BUDGET, len(vertices)
    across = np.hypot(vertices[:, 0], vertices[:, 2])
    assert across.min() >= 1.5e-3, across.min()  # its inside on the radius
    assert across.max() < 1.5e-3 + 2 * braid.GAP_M + (2 * braid.LIFT + 1.05) * braid.STRAND_M, across.max()
    assert abs(vertices[:, 1].min()) < 0.1e-3 and abs(vertices[:, 1].max() - 30e-3) < 0.1e-3

    # Round on a 2.1 mm jacket (KiCad's 0.5 mm^2 wire), bent at 3 x its outside as wires.py's
    points, tangents = bent(5e-3, 3 * 2.1e-3, 10e-3)
    print("KLS_BRAID layout round 2.1 mm", braid.layout(1.05e-3))
    check("round bent", braid.braid(points, tangents, 1.05e-3))

    # Flat, 6 mm x 1 mm: as thick and as wide as asked (within 10 %), straight and bent
    points, tangents = straight(30e-3)
    built = braid.braid(points, tangents, 3e-3, flat=1e-3)
    print("KLS_BRAID layout flat 6 x 1 mm", braid.layout(3e-3, flat=1e-3))
    check("flat 6x1", built)
    vertices = built[0]
    thick, wide = np.ptp(vertices[:, 2]), np.ptp(vertices[:, 0])
    print("KLS_BRAID flat thickness", thick, "width", wide)
    assert abs(thick - 1e-3) < 0.1e-3, thick
    assert abs(wide - 6e-3) < 0.6e-3, wide
    points, tangents = bent(5e-3, 10e-3, 10e-3)
    check("flat bent", braid.braid(points, tangents, 3e-3, flat=1e-3))
    # A thin strap (one braid pressed flat) is as thick as asked too
    points, tangents = straight(10e-3)
    thin = braid.braid(points, tangents, 2e-3, flat=0.45e-3)
    check("flat thin", thin)
    assert abs(np.ptp(thin[0][:, 2]) - 0.45e-3) < 0.045e-3, np.ptp(thin[0][:, 2])
    print("KLS_BRAID_OK")


main()
