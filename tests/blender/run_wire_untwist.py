"""Headless Blender checks of wire_libraries API 9: a plugged housing's "untwist".

A library's housing for J11 (USB_A_Molex_67643_Horizontal: pads 1 to 4) with four contacts in a
row, aimed along J11's +X, and a mouth further on that way; its own cable has four cores twisted
in pairs [1, 2] and [3, 4], each pair's cores stacked at the mouth (as a round cable holds them).
Four entries of it: no "untwist", "untwist" 0, 10 and 40 (beyond the mouth).
- 0, and none: the wires drawn bit for bit the same (as before API 9: "untwist" 0 changes
  nothing). Compared within the run, never with a digest kept from another machine: Blender's
  float32 vertices differ in their last bits between builds and platforms.
- 10: each pair's two wires run straight from their contacts, side by side at their contacts'
  spacing, for 10 mm, the pair's turn not changing; then they twist, right-handed, within half a
  turn of what the lay gives over the way left to the mouth (less the coming-together), no kink,
  no jacket into another's, each still through its core's place at the mouth; its pair's path
  starts there (Bend by hand), the cable's at the mouth; still no solder joints.
- 40: each pair's straight run stops short of the mouth, by the room to come together and half
  its lay to turn; still smooth, no jacket into another's.
Then 0 again: as before, bit for bit.

blender --background --factory-startup --python tests/blender/run_wire_untwist.py
"""

import json
import math
import os
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, kicad_cli, solder, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
LIBRARY = "Test untwist"
UNTWISTS = {"Plug": None, "Plug untwist 0": 0.0, "Plug untwist 10": 10.0, "Plug untwist 40": 40.0}  # mm
KEYS = {name: f"addon:{LIBRARY}|{name}" for name in UNTWISTS}
CABLE_NAME = "4-core 2-pair untwist test"
CABLE = f"addon:{LIBRARY}|{CABLE_NAME}"
NUMBERS = ("1", "2", "3", "4")
PITCH, OUT_X, HEIGHT, MOUTH_X = 1.02e-3, 1.0e-3, 3.0e-3, 31.0e-3  # the housing (m, J11's frame)
CONDUCTOR, OUTSIDE, STRIP, SUNK = 0.5e-3, 0.98e-3, 1.0e-3, 1.5e-3
LAYS = (12e-3, 15e-3)  # pairs [1, 2] and [3, 4]: m a turn
CORE_AT = ((-1.1e-3, 0.5e-3), (-1.1e-3, -0.5e-3), (1.1e-3, 0.5e-3), (1.1e-3, -0.5e-3))  # (across, up) at the mouth
CABLE_LENGTH = 40e-3
WAY = np.array((1.0, 0.0, 0.0))  # the Empties' +Y in J11's frame
TURNED = (0.0, 0.0, -0.5 * math.pi)  # an Empty turned so: its +Y along J11's +X, its +Z up


def box(name, low, high):
    """A closed box from corner `low` to `high` (m)."""
    (x0, y0, z0), (x1, y1, z1) = low, high
    vertices = [(x, y, z) for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]
    faces = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    return bpy.data.objects.new(name, mesh)


def empty(name, location, rotation=(0.0, 0.0, 0.0), **properties):
    obj = bpy.data.objects.new(name, None)
    obj.location, obj.rotation_euler = location, rotation
    for key, value in properties.items():
        obj[key] = value
    return obj


def contact(number):
    """Where pad `number`'s wire leaves the housing (J11's frame, m): in a row along -Y."""
    return np.array((OUT_X, -(int(number) - 1) * PITCH, HEIGHT))


def mouth():
    return np.array((MOUTH_X, -1.5 * PITCH, HEIGHT))


def attach_point(core):
    """Core `core`'s (1 to 4) place at the mouth, J11's frame: the cable's X is J11's -Y, its Z up."""
    across, up = CORE_AT[core - 1]
    return mouth() + np.array((0.0, -across, up))


def make_library(path):
    """The housing, once for each entry (UNTWISTS), and the cable (a sheath, an attach Empty for
    each core at its mouth, no cores of its own)."""
    made = []
    plastic = bpy.data.materials.new("Untwist test plastic")  # (a material: Transparent jackets fades it)
    plastic.use_nodes = True
    for index, name in enumerate(UNTWISTS):
        collection = bpy.data.collections.new(f"Housing_untwist_test_{index}")
        body = box(f"untwist test {index} body", (-1.0e-3, -3.5 * PITCH - 1.0e-3, 0.8e-3),
                   (MOUTH_X, 0.5 * PITCH + 1.0e-3, 5.5e-3))
        body["kls_role"] = "case"
        body.data.materials.append(plastic)
        collection.objects.link(body)
        for number in NUMBERS:
            collection.objects.link(empty(f"untwist test {index} {number}", contact(number), TURNED,
                                          **{wire_libraries.ATTACH: number}))
        collection.objects.link(empty(f"untwist test {index} mouth", mouth(), TURNED, **{wire_libraries.MOUTH: 1}))
        made.append(collection)
    cable = bpy.data.collections.new("Cable_untwist_test")
    sheath = box("untwist test sheath", (-2.4e-3, 0.0, -1.4e-3), (2.4e-3, CABLE_LENGTH, 1.4e-3))
    sheath["kls_role"] = "case"
    sheath.data.materials.append(plastic)
    cable.objects.link(sheath)
    for core, (across, up) in enumerate(CORE_AT, start=1):
        cable.objects.link(empty(f"untwist test attach {core}", (across, 0.0, up), **{wire_libraries.ATTACH: core}))
    made.append(cable)
    index = bpy.data.texts.new(wire_libraries.INDEX)
    wire = {"conductor": CONDUCTOR * 1e3, "outside": OUTSIDE * 1e3, "strip": STRIP * 1e3, "jacket": SUNK * 1e3,
            "mates": ["USB_A_Molex_67643_Horizontal"], "cable": CABLE_NAME}
    index.write(json.dumps({
        "housings": [{"name": name, "collection": made[number].name, **wire,
                      **({} if untwist is None else {"untwist": untwist})}
                     for number, (name, untwist) in enumerate(UNTWISTS.items())],
        "cables": [{"name": CABLE_NAME, "collection": cable.name, "cores": 4, "conductor": CONDUCTOR * 1e3,
                    "outside": OUTSIDE * 1e3, "length": CABLE_LENGTH * 1e3,
                    "colours": ["white/orange", "orange", "white/green", "green"],
                    "pairs": [{"cores": [1, 2], "lay": LAYS[0] * 1e3}, {"cores": [3, 4], "lay": LAYS[1] * 1e3}]}]}))
    bpy.data.libraries.write(str(path), {*made, index}, fake_user=True)
    bpy.data.texts.remove(index)
    for collection in made:
        for obj in tuple(collection.objects):
            data = obj.data
            bpy.data.objects.remove(obj)
            if data is not None:
                bpy.data.meshes.remove(data)
        bpy.data.collections.remove(collection)
    bpy.data.materials.remove(plastic)
    return path


def frame_of(reference):
    return next(obj for obj in state.board.collection.all_objects
                if obj.get("kls_footprint") == 1 and obj.get("kls_reference") == reference)


def pieces(footprint_id):
    """J11's wires' objects: {(pad number, piece): [objects]}."""
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) == footprint_id and obj[wires.PIECE] not in (wire_paths.PATH, wire_paths.ROUTE):
            found.setdefault((obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE]), []).append(obj)
    return found


def vertices(obj, evaluated=True):
    """A wire's mesh's vertices as Blender keeps them (float32), drawn (evaluated) or its own."""
    if not evaluated:
        co = np.empty(len(obj.data.vertices) * 3, np.float32)
        obj.data.vertices.foreach_get("co", co)
        return co.reshape(-1, 3)
    held = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = held.to_mesh()
    co = np.empty(len(mesh.vertices) * 3, np.float32)
    mesh.vertices.foreach_get("co", co)
    held.to_mesh_clear()
    return co.reshape(-1, 3)


def centres(obj):
    """What a wire draws: its rings' middles, in its footprint's frame (m)."""
    return vertices(obj).astype(np.float64).reshape(-1, wires.SIDES, 3).mean(axis=1)


def drawn(footprint_id):
    """The four wires' conductors and jackets, their own meshes and what they draw (float32):
    {(pad number, piece, "own" | "drawn"): vertices}."""
    found = pieces(footprint_id)
    return {(number, piece, kind): vertices(found[(number, piece)][0], evaluated=kind == "drawn")
            for number in NUMBERS for piece in ("conductor", "jacket") for kind in ("own", "drawn")}


def same_drawn(one, two):
    """`one` and `two` (`drawn`) bit for bit; else the assertion names the first that differs
    and by how much (m)."""
    assert one.keys() == two.keys(), sorted(set(one) ^ set(two))
    for key in one:
        if one[key].shape != two[key].shape:
            raise AssertionError((key, one[key].shape, two[key].shape))
        if not np.array_equal(one[key], two[key]):
            raise AssertionError((key, float(np.abs(one[key].astype(np.float64) - two[key]).max())))


def twist_turns(one, two):
    """How far a pair has turned (turns, right-handed about J11's +X) at each of its points, from
    its first: the way from `two`'s centre line to `one`'s, in J11's YZ plane."""
    apart = one - two
    return np.unwrap(np.arctan2(apart[:, 2], apart[:, 1])) / (2.0 * math.pi)


def gap_least(lines, until):
    """The least centre distance between any two of the wires (`lines`), each up to `until` along +X."""
    dense = {}
    for number, line in lines.items():
        line = line[line[:, 0] <= until]
        s = np.linspace(0.0, 1.0, 9)[:-1, None, None]
        dense[number] = np.vstack(((line[:-1][None] * (1 - s) + line[1:][None] * s).reshape(-1, 3), line[-1:]))
    least = (1.0, None)
    for one in range(len(NUMBERS)):
        for two in range(one + 1, len(NUMBERS)):
            a, b = dense[NUMBERS[one]], dense[NUMBERS[two]]
            for start in range(0, len(a), 400):
                gaps = np.linalg.norm(a[start:start + 400, None] - b[None], axis=2)
                i, j = np.unravel_index(np.argmin(gaps), gaps.shape)
                if gaps[i, j] < least[0]:
                    least = (float(gaps[i, j]), (NUMBERS[one], NUMBERS[two], a[start + i], b[j]))
    if os.environ.get("KLS_UNTWIST_TRACE"):
        print("KLS_UNTWIST_TRACE least", least)
    return least[0]


def bend_most(line, low, high):
    """The sharpest turn (degrees) between a centre line's next pieces meeting from `low` to
    `high` along +X, and where (m along +X)."""
    keep = np.linalg.norm(np.diff(line, axis=0), axis=1) > 1e-9
    starts, steps = line[:-1][keep], np.diff(line, axis=0)[keep]
    steps /= np.linalg.norm(steps, axis=1)[:, None]
    turns = np.degrees(np.arccos(np.clip(np.sum(steps[1:] * steps[:-1], axis=1), -1.0, 1.0)))
    at = starts[1:, 0]  # (where the two pieces meet)
    turns = np.where((at >= low) & (at <= high), turns, 0.0)
    return float(turns.max()), float(at[np.argmax(turns)])


def plugged_lines(j11, key):
    assert wires.plug(j11["kls_id"], key), key
    found = pieces(j11["kls_id"])
    assert all(wires.cabled(wires.setting(j11["kls_id"], obj[wires.PAD]))
               for (number, piece), objects in found.items() if piece == "jacket" for obj in objects)
    return found, {number: centres(found[(number, "jacket")][0]) for number in NUMBERS}


def check_straight(lines, runs):
    """Each pair's wires (`runs`: each pair's run, m) straight from their contacts along +X that
    far, at their contacts' places across: within 1 um of those lines. The pair's turn the same
    all along there."""
    for (one, two), run in zip((("1", "2"), ("3", "4")), runs):
        for number in (one, two):
            line, at = lines[number], contact(number)
            along = (line - at) @ WAY
            flat = (along >= -1e-9) & (along <= run + 1e-9)
            assert flat.sum() >= 2 and along.max() > run + 1e-3, (number, flat.sum(), along.max())
            off = line[flat] - at - np.outer(along[flat], WAY)
            assert np.abs(off).max() < 1e-6, (number, np.abs(off).max())
            assert abs(along[flat].max() - run) < 1e-6, (number, along[flat].max(), run)  # (straight up to there)
        turns = twist_turns(lines[one], lines[two])
        flat = (lines[one] - contact(one)) @ WAY <= run + 1e-9
        assert np.abs(turns[flat] - turns[0]).max() < 1e-6, (one, two, np.abs(turns[flat] - turns[0]).max())


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_untwist_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(data))))
    joints = solder.last_build("THT")["joints"]
    j11 = frame_of("J11")
    wire_libraries.add_library(LIBRARY, str(make_library(folder / "untwist.blend")))

    # "untwist" 0 and none: drawn bit for bit the same
    assert wire_libraries.API_VERSION >= 9
    plain = {}
    for name in ("Plug", "Plug untwist 0"):
        _, lines = plugged_lines(j11, KEYS[name])
        plain[name] = drawn(j11["kls_id"])
        print(f"KLS_UNTWIST {name}: into the cable wire 1 turns "
              f"{bend_most(lines['1'], MOUTH_X - 1e-4, MOUTH_X + 1e-4)[0]:.2f} deg")
        wires.unplug(j11["kls_id"])
    same_drawn(plain["Plug"], plain["Plug untwist 0"])

    housings = {key: entry for key, _, _, entry in wire_libraries.housings(j11["kls_library_id"])}
    assert list(housings) == list(KEYS.values()), list(housings)
    for name, untwist in UNTWISTS.items():
        assert math.isclose(housings[KEYS[name]]["untwist"], (untwist or 0.0) * 1e-3, abs_tol=1e-12), name

    # "untwist" 10: straight from the contacts for 10 mm, then twisting as the lay says
    found, lines = plugged_lines(j11, KEYS["Plug untwist 10"])
    run = UNTWISTS["Plug untwist 10"] * 1e-3
    check_straight(lines, (run, run))
    # each pair's way from there: its middle from the run's end to its attach points' middle, less
    # the coming-together (`wires._core_up`'s ease); the twist within half a turn of the lay's
    for (one, two), lay in zip((("1", "2"), ("3", "4")), LAYS):
        first = 0.5 * (contact(one) + contact(two)) + WAY * run
        last = 0.5 * (attach_point(int(one)) + attach_point(int(two)))
        near, far = 0.5 * PITCH, 0.5 * float(np.linalg.norm(attach_point(int(one)) - attach_point(int(two))))
        span = float(np.linalg.norm(last - first))
        ease = min(0.45 * span, max(wires.CONVERGE_TIMES * abs(near - far), wires.CONVERGE_OD * OUTSIDE))
        turns = twist_turns(lines[one], lines[two])
        at_mouth = int(np.argmin(np.linalg.norm(lines[one] - attach_point(int(one)), axis=1)))
        assert np.linalg.norm(lines[one][at_mouth] - attach_point(int(one))) < 1e-6
        assert np.linalg.norm(lines[two][at_mouth] - attach_point(int(two))) < 1e-6  # (both there together)
        turned, wanted = float(turns[at_mouth] - turns[0]), (span - ease) / lay
        print(f"KLS_UNTWIST pair {one},{two}: {turned:.3f} turns from {run * 1e3:.0f} mm to the mouth; "
              f"the lay gives {wanted:.3f}")
        assert turned > 0.0 and abs(turned - wanted) <= 0.5 + 1e-6, (one, two, turned, wanted)
        assert np.all(np.diff(turns[:at_mouth + 1]) > -1e-6), (one, two)  # (one way round: no back and forth)
    for number in NUMBERS:  # each through its core's place at the mouth, and smooth all the way there
        assert np.linalg.norm(lines[number] - attach_point(NUMBERS.index(number) + 1), axis=1).min() < 1e-6, number
        join, join_at = bend_most(lines[number], OUT_X + run - 1e-3, OUT_X + run + 2e-3)
        most, most_at = bend_most(lines[number], -1.0, MOUTH_X - 1e-4)
        mouth_turn, _ = bend_most(lines[number], MOUTH_X - 1e-4, MOUTH_X + 1e-4)  # (into the cable: as before API 9)
        print(f"KLS_UNTWIST wire {number}: sharpest turn between its pieces {join:.2f} deg where the twist sets in "
              f"(at {join_at * 1e3:.2f} mm), {most:.2f} deg on to the mouth (at {most_at * 1e3:.2f} mm), "
              f"{mouth_turn:.2f} deg into the cable")
        # (on to the mouth, the sharpest are the twist's own steps where it turns fastest, mid-way: a
        # lay/TWIST_STEPS step at up to 1.875 times the lay's rate, ~8 deg here; into the cable, the
        # cable's own twist starting at its full rate: as before API 9, untwist 0 the same)
        assert join < 1.0 and most < 10.0, (number, join, most)
    least = gap_least(lines, MOUTH_X)
    print(f"KLS_UNTWIST least centre distance between wires up to the mouth: {least * 1e3:.4f} mm")
    assert least >= OUTSIDE - 1e-6, least  # (no jacket into another's)
    for one, two in (("1", "2"), ("3", "4")):  # Bend by hand: the pair's path from the run's end on
        path = wire_paths.find(j11["kls_id"], found[(one, "jacket")][0][wires.PAD])
        start, heading = wire_paths.start_of(path)
        middle = 0.5 * (contact(one) + contact(two)) + WAY * run
        assert np.allclose(start, middle, atol=1e-6) and np.allclose(heading, WAY, atol=1e-6), (one, start, heading)
    route = wire_paths.find(j11["kls_id"], found[("1", "jacket")][0][wires.PAD], wire_paths.ROUTE)
    start, heading = wire_paths.start_of(route)
    assert np.allclose(start, mouth(), atol=1e-6) and np.allclose(heading, WAY, atol=1e-6), (start, heading)
    assert solder.last_build("THT")["joints"] == joints  # (plugged: no joints)
    wires.unplug(j11["kls_id"])

    # "untwist" 40, past the mouth: straight until the room to come together and half a lay to turn
    # short of it, each pair its own
    found, lines = plugged_lines(j11, KEYS["Plug untwist 40"])
    near, far = 0.5 * PITCH, 0.5 * float(np.linalg.norm(attach_point(1) - attach_point(2)))
    rooms = [max(wires.CONVERGE_TIMES * abs(near - far), wires.CONVERGE_OD * OUTSIDE) / 0.45 + 0.5 * lay
             for lay in LAYS]
    runs = [MOUTH_X - OUT_X - room for room in rooms]
    print(f"KLS_UNTWIST untwist 40: straight for {runs[0] * 1e3:.3f} and {runs[1] * 1e3:.3f} mm "
          f"({rooms[0] * 1e3:.3f} and {rooms[1] * 1e3:.3f} mm short of the mouth)")
    check_straight(lines, runs)
    for number in NUMBERS:
        assert np.linalg.norm(lines[number] - attach_point(NUMBERS.index(number) + 1), axis=1).min() < 1e-6, number
        mine = runs[NUMBERS.index(number) // 2]  # (its pair's run)
        join, _ = bend_most(lines[number], OUT_X + mine - 1e-3, OUT_X + mine + 2e-3)
        most, _ = bend_most(lines[number], -1.0, MOUTH_X - 1e-4)
        assert join < 1.0 and most < 10.0, (number, join, most)
    least = gap_least(lines, MOUTH_X)
    print(f"KLS_UNTWIST untwist 40: least centre distance between wires up to the mouth: {least * 1e3:.4f} mm")
    assert least >= OUTSIDE - 1e-6, least
    wires.unplug(j11["kls_id"])

    # and 0 again, after them: as before
    plugged_lines(j11, KEYS["Plug untwist 0"])
    same_drawn(drawn(j11["kls_id"]), plain["Plug untwist 0"])
    wires.unplug(j11["kls_id"])
    print("KLS_WIRE_UNTWIST_OK")
    kileido.unregister()


if __name__ == "__main__":
    main()
