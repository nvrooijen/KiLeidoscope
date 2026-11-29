"""Headless Blender checks of a split twisted pair (wires.py `_dip_up`): a pair whose two wires lie
either side of other wires (T568B's 3 and 6 round 4 and 5) comes together over or under them.

A library's housing for J11 (USB_A_Molex_67643_Horizontal: pads 1 to 4) with four contacts in a
row, aimed along J11's +X, a mouth further on that way, "untwist" 10; its cable twists cores
[1, 4] and [2, 3], so pair [1, 4] straddles pair [2, 3] in the row. Two entries: "Split under"
(the cable holds [1, 4] below [2, 3] at the mouth) and "Split over" ([1, 4] above).
- Each pair's two run straight from their contacts, side by side, for 10 mm (the split one too:
  room enough here), the pair's turn not changing.
- Pair [2, 3] (splits nothing): its path starts where its run ends, as before.
- Pair [1, 4]: its path starts below the row ("Split under") or above it ("Split over"), off it
  by at least a jacket: it went under or over [2, 3] before coming together.
- No two wires' jackets closer than their outside diameter, anywhere from the contacts through
  the cable; each wire smooth (no kink), through its core's place at the mouth.
- Both pairs still twist after the run: within half a turn of what the lay gives over their
  path (less the coming-together), one way round.

blender --background --factory-startup --python tests/blender/run_wire_split_pair.py
"""

import json
import math
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, kicad_cli, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
LIBRARY = "Test split pair"
SIDES = {"Split under": -1.0, "Split over": 1.0}  # where pair [1, 4] lies at the mouth: below or above [2, 3]
KEYS = {name: f"addon:{LIBRARY}|{name}" for name in SIDES}
NUMBERS = ("1", "2", "3", "4")
PAIRS = (("1", "4"), ("2", "3"))
LAYS = {("1", "4"): 12e-3, ("2", "3"): 15e-3}  # m a turn
UNTWIST = 10e-3
PITCH, OUT_X, HEIGHT, MOUTH_X = 1.02e-3, 1.0e-3, 3.0e-3, 31.0e-3  # the housing (m, J11's frame)
CONDUCTOR, OUTSIDE, STRIP, SUNK = 0.5e-3, 0.98e-3, 1.0e-3, 1.5e-3
AROUND, OFF = 0.5e-3, 1.1e-3  # each core off its pair's middle, each pair's middle off the cable's (up), at the mouth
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


def core_at(name, core):
    """Core `core`'s (1 to 4) (across, up) at the mouth: each pair side by side as it lies, [1, 4]
    below or above [2, 3] (`SIDES`)."""
    up = OFF * SIDES[name] * (1.0 if core in (1, 4) else -1.0)
    return (-AROUND if core in (1, 2) else AROUND), up


def attach_point(name, core):
    """Core `core`'s place at the mouth, J11's frame: the cable's X is J11's -Y, its Z up."""
    across, up = core_at(name, core)
    return mouth() + np.array((0.0, -across, up))


def make_library(path):
    """Each entry's housing (four aimed contacts, a mouth) and its cable (a sheath, an attach Empty
    for each core at its mouth, no cores of its own)."""
    made, housings, cables = [], [], []
    plastic = bpy.data.materials.new("Split pair test plastic")
    plastic.use_nodes = True
    for index, name in enumerate(SIDES):
        collection = bpy.data.collections.new(f"Housing_split_test_{index}")
        body = box(f"split test {index} body", (-1.0e-3, -3.5 * PITCH - 1.0e-3, 0.2e-3),
                   (MOUTH_X, 0.5 * PITCH + 1.0e-3, 5.8e-3))
        body["kls_role"] = "case"
        body.data.materials.append(plastic)
        collection.objects.link(body)
        for number in NUMBERS:
            collection.objects.link(empty(f"split test {index} {number}", contact(number), TURNED,
                                          **{wire_libraries.ATTACH: number}))
        collection.objects.link(empty(f"split test {index} mouth", mouth(), TURNED, **{wire_libraries.MOUTH: 1}))
        cable = bpy.data.collections.new(f"Cable_split_test_{index}")
        sheath = box(f"split test {index} sheath", (-2.4e-3, 0.0, -2.0e-3), (2.4e-3, CABLE_LENGTH, 2.0e-3))
        sheath["kls_role"] = "case"
        sheath.data.materials.append(plastic)
        cable.objects.link(sheath)
        for core in range(1, 5):
            across, up = core_at(name, core)
            cable.objects.link(empty(f"split test {index} attach {core}", (across, 0.0, up),
                                     **{wire_libraries.ATTACH: core}))
        made += [collection, cable]
        housings.append({"name": name, "collection": collection.name, "conductor": CONDUCTOR * 1e3,
                         "outside": OUTSIDE * 1e3, "strip": STRIP * 1e3, "jacket": SUNK * 1e3,
                         "mates": ["USB_A_Molex_67643_Horizontal"], "cable": f"{name} cable",
                         "untwist": UNTWIST * 1e3})
        cables.append({"name": f"{name} cable", "collection": cable.name, "cores": 4, "conductor": CONDUCTOR * 1e3,
                       "outside": OUTSIDE * 1e3, "length": CABLE_LENGTH * 1e3,
                       "colours": ["white/green", "blue", "white/blue", "green"],
                       "pairs": [{"cores": [int(one), int(two)], "lay": LAYS[(one, two)] * 1e3} for one, two in PAIRS]})
    index = bpy.data.texts.new(wire_libraries.INDEX)
    index.write(json.dumps({"housings": housings, "cables": cables}))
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


def centres(obj):
    """What a wire draws: its rings' middles, in its footprint's frame (m)."""
    held = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = held.to_mesh()
    co = np.empty(len(mesh.vertices) * 3, np.float32)
    mesh.vertices.foreach_get("co", co)
    held.to_mesh_clear()
    return co.astype(np.float64).reshape(-1, wires.SIDES, 3).mean(axis=1)


def twist_turns(one, two):
    """How far a pair has turned (turns, right-handed about J11's +X) at each of its points, from
    its first: the way from `two`'s centre line to `one`'s, in J11's YZ plane."""
    apart = one - two
    return np.unwrap(np.arctan2(apart[:, 2], apart[:, 1])) / (2.0 * math.pi)


def gap_least(lines, across=False):
    """The least centre distance between any two different wires (`lines`), all along, and where:
    each line filled in 8 times between its points. `across`: only wires of different pairs."""
    dense = {}
    for number, line in lines.items():
        s = np.linspace(0.0, 1.0, 9)[:-1, None, None]
        dense[number] = np.vstack(((line[:-1][None] * (1 - s) + line[1:][None] * s).reshape(-1, 3), line[-1:]))
    least = (1.0, None)
    for one in range(len(NUMBERS)):
        for two in range(one + 1, len(NUMBERS)):
            if across and (NUMBERS[one], NUMBERS[two]) in PAIRS:
                continue
            a, b = dense[NUMBERS[one]], dense[NUMBERS[two]]
            for start in range(0, len(a), 400):
                gaps = np.linalg.norm(a[start:start + 400, None] - b[None], axis=2)
                i, j = np.unravel_index(np.argmin(gaps), gaps.shape)
                if gaps[i, j] < least[0]:
                    least = (float(gaps[i, j]), (NUMBERS[one], NUMBERS[two], a[start + i]))
    return least


def bend_most(line, low, high):
    """The sharpest turn (degrees) between a centre line's next pieces meeting from `low` to
    `high` along +X, and where (m along +X)."""
    keep = np.linalg.norm(np.diff(line, axis=0), axis=1) > 1e-9
    starts, steps = line[:-1][keep], np.diff(line, axis=0)[keep]
    steps /= np.linalg.norm(steps, axis=1)[:, None]
    turns = np.degrees(np.arccos(np.clip(np.sum(steps[1:] * steps[:-1], axis=1), -1.0, 1.0)))
    at = starts[1:, 0]
    turns = np.where((at >= low) & (at <= high), turns, 0.0)
    return float(turns.max()), float(at[np.argmax(turns)])


def check_straight(lines, run):
    """Each pair's wires straight from their contacts along +X for `run`, at their contacts' places
    across: within 1 um of those lines. The pair's turn the same all along there."""
    for one, two in PAIRS:
        for number in (one, two):
            line, at = lines[number], contact(number)
            along = (line - at) @ WAY
            flat = (along >= -1e-9) & (along <= run + 1e-9)
            assert flat.sum() >= 2 and along.max() > run + 1e-3, (number, flat.sum(), along.max())
            off = line[flat] - at - np.outer(along[flat], WAY)
            assert np.abs(off).max() < 1e-6, (number, np.abs(off).max())
            assert abs(along[flat].max() - run) < 1e-6, (number, along[flat].max(), run)
        turns = twist_turns(lines[one], lines[two])
        flat = (lines[one] - contact(one)) @ WAY <= run + 1e-9
        assert np.abs(turns[flat] - turns[0]).max() < 1e-6, (one, two, np.abs(turns[flat] - turns[0]).max())


def check(j11, name):
    sign = SIDES[name]
    assert wires.plug(j11["kls_id"], KEYS[name]), name
    found = pieces(j11["kls_id"])
    assert all(wires.cabled(wires.setting(j11["kls_id"], obj[wires.PAD]))
               for (number, piece), objects in found.items() if piece == "jacket" for obj in objects)
    lines = {number: centres(found[(number, "jacket")][0]) for number in NUMBERS}
    for across in (False, True):
        least, where = gap_least(lines, across)
        print(f"KLS_SPLIT {name}: least centre distance between two wires{' of different pairs' if across else ''}: "
              f"{least * 1e3:.4f} mm (wires {where[0]} and {where[1]} at x {where[2][0] * 1e3:.2f} mm)")
        assert least >= OUTSIDE - 1e-6, (name, least, where)  # (no jacket into another's, anywhere)
    check_straight(lines, UNTWIST)
    starts = {}
    for one, two in PAIRS:  # each pair's path (Bend by hand): where it starts
        path = wire_paths.find(j11["kls_id"], found[(one, "jacket")][0][wires.PAD])
        start, heading = wire_paths.start_of(path)
        assert np.allclose(heading, WAY, atol=1e-6), (name, one, heading)
        starts[(one, two)] = start
    middle = 0.5 * (contact("2") + contact("3")) + WAY * UNTWIST  # [2, 3] splits nothing: as before
    assert np.allclose(starts[("2", "3")], middle, atol=1e-6), (name, starts[("2", "3")], middle)
    depth = float(starts[("1", "4")][2] - HEIGHT)  # [1, 4]: under or over [2, 3] before coming together
    print(f"KLS_SPLIT {name}: pair 1,4's path starts {depth * 1e3:+.3f} mm off the row, "
          f"{(starts[('1', '4')][0] - OUT_X - UNTWIST) * 1e3:.3f} mm past its run")
    assert sign * depth >= OUTSIDE, (name, depth)
    assert abs(starts[("1", "4")][1] - middle[1]) < 1e-6, (name, starts[("1", "4")])  # (straight under or over)
    for number in NUMBERS:  # each through its core's place at the mouth, smooth all the way there
        assert np.linalg.norm(lines[number] - attach_point(name, int(number)), axis=1).min() < 1e-6, (name, number)
        most, most_at = bend_most(lines[number], -1.0, MOUTH_X - 1e-4)
        if number in ("1", "4"):  # its S under or over: from its run's end to where its path starts
            dip, dip_at = bend_most(lines[number], OUT_X + UNTWIST - 1e-3, starts[("1", "4")][0] - 1e-5)
        else:  # (as before: no turn where the twist sets in)
            dip, dip_at = bend_most(lines[number], OUT_X + UNTWIST - 1e-3, OUT_X + UNTWIST + 2e-3)
        print(f"KLS_SPLIT {name}: wire {number}: sharpest turn between its pieces {dip:.2f} deg from its run's "
              f"end (at {dip_at * 1e3:.2f} mm), {most:.2f} deg on to the mouth (at {most_at * 1e3:.2f} mm)")
        # (the S: a smooth step over DIP_STEPS rings; on to the mouth, the sharpest are where a pair's two
        # start to come together from far apart, as any pair's (`_core_up`): a lay/TWIST_STEPS step at the
        # smooth step's start, ~10 deg for [1, 4]'s 1.53 to 0.5 mm here)
        assert dip < (5.0 if number in ("1", "4") else 1.0) and most < 12.0, (name, number, dip, most)
    for (one, two), start in starts.items():  # still twisting after the run, within half a turn of the lay's
        last = 0.5 * (attach_point(name, int(one)) + attach_point(name, int(two)))
        near = 0.5 * float(np.linalg.norm(contact(one) - contact(two)))
        far = 0.5 * float(np.linalg.norm(attach_point(name, int(one)) - attach_point(name, int(two))))
        span = float(np.linalg.norm(last - start))
        ease = min(0.45 * span, max(wires.CONVERGE_TIMES * abs(near - far), wires.CONVERGE_OD * OUTSIDE))
        turns = twist_turns(lines[one], lines[two])
        at_mouth = int(np.argmin(np.linalg.norm(lines[one] - attach_point(name, int(one)), axis=1)))
        turned, wanted = float(turns[at_mouth] - turns[0]), (span - ease) / LAYS[(one, two)]
        print(f"KLS_SPLIT {name}: pair {one},{two}: {turned:.3f} turns from the run's end to the mouth; "
              f"the lay gives {wanted:.3f}")
        assert turned > 0.25 and abs(turned - wanted) <= 0.5 + 1e-6, (name, one, two, turned, wanted)
        assert np.all(np.diff(turns[:at_mouth + 1]) > -1e-6), (name, one, two)  # (one way round)
    wires.unplug(j11["kls_id"])


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_split_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(data))))
    j11 = frame_of("J11")
    wire_libraries.add_library(LIBRARY, str(make_library(folder / "split.blend")))
    for name in SIDES:
        check(j11, name)
    print("KLS_WIRE_SPLIT_PAIR_OK")
    kileido.unregister()


if __name__ == "__main__":
    main()
