# Wire library

The vast majority of PCBs need some form of wired connection to the environment. Unfortunately, adding cables to a board is quite clunky with current methods: KiCad places the pads and holes for them, but its 3D view shows no wire. KiLeidoscope now makes your wired life easier! It solders wires onto your footprints, through plated holes (PTH) or onto planar solder pads. The wires are stripped and tinned, with customizable jackets, bends, wire gauges and lengths. It even sets up twisted pairs for you! The wires follow their footprints live when you move them in KiCad, take reflowed solder in their holes and fade in X-ray mode, and their jackets turn see-through with Transparent jackets.

A wire comes from one of four places:

- **KiCad's wire footprints** (`Connector_Wire`: `SolderWire-…`, `SolderWirePad_…`) get a wire in each pad, sized from the footprint's name.
- **A field in KiCad**, `KiLeidoscope Wire 1` = `22 AWG red silicone 50 mm`, sets pad 1's wire, and adds it on any other footprint whose pad can take one.
- **A click** on an empty plated pad in Blender, then **Add a wire**.
- **A housing** from a wire library, plugged onto a connector: its wires start at the housing's contacts.

Wire libraries also give cables for the wires to run into, items for their ends and along their way, and looks for their jackets and conductors.

<p align="center">
  <img src="../assets/WireLib_web.png" width="680" alt="A small board with a copper toroid inductor, two capacitors and an IC opened up to show its die. Red and black wires, twisted together, are soldered into the pads at each end of the board.">
</p>
<p align="center"><sub>Twisted red and black pairs soldered into a board's input and output pads, their colours from the pads' nets.</sub></p>

## Contents

- [The wire test board](#the-wire-test-board)
- [Where wires come from](#where-wires-come-from)
  - [KiCad's wire footprints](#kicads-wire-footprints)
  - [A field in KiCad](#a-field-in-kicad)
  - [A clicked pad](#a-clicked-pad)
  - [A plugged housing](#a-plugged-housing)
- [The Wires tab](#the-wires-tab)
- [Twisted pairs](#twisted-pairs)
- [Bend by hand](#bend-by-hand)
- [Wire libraries](#wire-libraries)
  - [Roles](#roles)
- [Looks](#looks)
- [End items](#end-items)
- [Cables](#cables)
- [Along items](#along-items)
- [Housings and plugs](#housings-and-plugs)
- [A wire library from another add-on](#a-wire-library-from-another-add-on)
- [What is drawn](#what-is-drawn)
- [How it works](#how-it-works)
- [Where each value comes from](#where-each-value-comes-from)
- [Known limitations](#known-limitations)
- [Disclaimer](#disclaimer)

## The wire test board

The place to try everything is the **KiLeidoscope Wires** template in [`templates/kileidoscope-wires`](../templates/kileidoscope-wires): a small two-layer board with every kind of wire KiLeidoscope draws. [`templates/README.md`](../templates/README.md) says how to install it, or open its `.kicad_pro` straight from the folder. Show the board in Blender with KiLeidoscope and open the Wires tab: click a wire to change it, press Tab to bend it. It is a template only, not a board ready to fabricate.

| Reference | What to try |
| --- | --- |
| J1 | Two wires on BAT+ and BAT-: red and black from their nets, twisted as a pair |
| J2, J3 | Wires through one and two strain-relief holes, on VIN and GND |
| J4, J5 | Wires soldered flat onto SMD pads, on VOUT and 0V |
| J6 | A 2-pin header that is not fitted (DNP): click its empty pads to add wires |
| TP1, TP2 | Test points: TP1 is through-hole and takes a wire; TP2 is SMD and says why it takes none |
| J7, J8 | Two differential pairs (ETH_A, ETH_B), each twisted |

No footprint on the board has a `KiLeidoscope Wire` field; add one in KiCad to try them.

## Where wires come from

### KiCad's wire footprints

KiCad's `Connector_Wire` library holds footprints for wires soldered straight into a board. Their names say the wire: `SolderWire-0.5sqmm_1x02_P4.6mm_D0.9mm_OD2.1mm` is two 0.5 mm² wires 4.6 mm apart, each a 0.9 mm conductor in a 2.1 mm jacket. KiLeidoscope knows them by name and gives each plated pad a wire of that size. Nothing needs setting up: place the footprint in KiCad and its wires are there.

- **A plain wire** goes through its hole and bends towards the footprint's +Y in KiCad, the way KiCad's footprint draws it.
- **A strain relief** (`_Relief`, `_Relief2x`) runs the way the footprint's fabrication layer draws it: from the pad over the board into the first relief hole, for `_Relief2x` under the board into the second, and out on top.
- **An SMD wire pad** (`SolderWirePad_1x01_SMD_2x4mm`) gets a wire lying flat on it, hand-soldered. Its name gives no wire, so the wire is the largest of KiCad's own wire sizes whose conductor is at most half the pad's width.

### A field in KiCad

A field on the footprint, named `KiLeidoscope Wire` and a pad's number, sets that pad's wire: `KiLeidoscope Wire 1` with the value `22 AWG red silicone 50 mm`. The words can come in any order:

| Words | Set |
|---|---|
| `22 AWG`, `AWG22` | Gauge, 30 to 10 AWG (even gauges) |
| `0.5 mm2`, `0.5 mm²`, `0.5 sqmm` | Gauge: the AWG gauge nearest that area, if it is within half a gauge step of one from 30 to 10 AWG |
| `red`, `black`, `white`, `blue`, `green`, `yellow`, `orange`, `brown`, `grey`, `violet`, `#rrggbb` | Colour |
| `pvc`, `UL 1007`, `silicone` | Insulation |
| `tinned`, `bare` | Finish |
| `50 mm`, `5 cm` | Length, 1 to 5000 mm |
| `90°`, `-45 deg` | Direction |

On one of KiCad's wire footprints the field sets that pad's wire. On any other footprint it also adds the wire, where the pad can take one: a plated through-hole pad whose part is not fitted (DNP, or with no 3D model shown). Such a wire is sized from its drill and heads away from the footprint's origin, as a clicked pad's does. Set the field in the footprint library and every board using the footprint gets the wire.

What the field sets shows locked in the Wires tab, with a note naming the field; the settings it leaves out can still be changed there. KiCad wins: change a locked setting in KiCad. Words the field doesn't understand are listed under the wire, and a field that gives no wire (its pad doesn't exist, or can't take one) is listed at the top of the tab with the reason. A field sets Gauge, Colour, Insulation, Finish, Length and Direction; everything else is set in the Wires tab.

### A clicked pad

With the board connected to KiCad, click a plated through-hole pad with nothing in its hole: a DNP part's, or one on a footprint without a 3D model (a test point, a header left unfitted). The click also selects that part in KiCad. The Wires tab's first box names the pad (`Clicked: J6 pad 1 · +12V`), and **Add a wire** solders one in: the largest of KiCad's own wire sizes whose conductor is at least 0.2 mm narrower than the drill, heading away from the footprint's origin (along the footprint's way for a pad on its origin). The cross beside the wire's name, **Remove the wire**, takes it off again. A pad that can't take a wire says why instead: a KiCad wire footprint's pad has its wire, a fitted part's pin is in its hole, an SMD pad or an unplated hole takes none.

A wire added this way lives in the `.blend`, not in KiCad. To keep it with the design, give the footprint a `KiLeidoscope Wire` field instead.

### A plugged housing

A wire library can give housings: a crimp housing for a pin header, a plug for a USB or RJ45 socket. With the board connected to KiCad, click a connector one of them mates with (its part, or one of its pads). The Wires tab's first box then says **Plug onto J9:**, with a button for each housing that fits (`<housing> · <library>`). A button plugs that housing on: each pad it has a contact for gets a wire starting at the contact, and the housing sits on the footprint. The cross beside `J9: <housing>` in that box, **Unplug**, takes the housing off with its wires. A plugged housing lives in the `.blend`. See [Housings and plugs](#housings-and-plugs).

## The Wires tab

The **Wires** tab on the sidebar's left edge opens the Wires column; it is lit while the board has a wire.

- **Transparent jackets**, at the top while the board has wires, turns every wire's jacket see-through, so the conductors show, with or without X-ray mode. The slider beside it sets how far; at 1 nothing of the jackets is left. It also fades a cable's sheath and the case and cover of a wire's items (see [Roles](#roles)). It is the wires' own switch: the Parts tab's Transparent cases leaves wires as they are.
- The first box is for what you last clicked: a pad, with **Add a wire** ([A clicked pad](#a-clicked-pad)), or a part a housing plugs onto ([A plugged housing](#a-plugged-housing)). Before a click it says how to add a wire. Below it, each KiCad field that gives no wire has a box with the reason.
- Then every wire on the board has a line, `J1 pad 2 · GND` (reference, pad and net), in reference and pad order, red while something is wrong with it.

A click on a wire in the view chooses it: its objects and its path are selected in Blender, its pad in KiCad. A click on its line does the same in Blender. The chosen wire's box, headed by its line, holds its settings. A wire you added, or a housing's wire, has a cross in the heading: **Remove the wire**, or **Unplug** for the whole housing.

- **Gauge**: **Footprint** (the wire the footprint gives: from its name, its pad's width, the drill, or a housing's own size), or 30 to 10 AWG with its area in mm². A gauge too thick for its hole turns red and says so.
- **Colour**: **From net**, a standard wire colour, or **Custom** with a colour picker. From net makes ground nets and nets ending in `-` black, supplies and nets ending in `+` red, and gives the others white, blue, green, yellow, orange, brown, grey and violet in turn.
- **Cable**, and **Cable length (mm)** while the wire is a cable's core: see [Cables](#cables).
- **Direction**: turns the wire from the way the footprint gives it, counter-clockwise seen from the footprint's side. A plain wire turns about its hole; a strain relief's or a flat wire's turns on the level past its holes or pad. A twisted pair takes one Direction for both wires.
- **Twist with**, and **Twists per cm** while the wire has a pair: see [Twisted pairs](#twisted-pairs).
- **Length (mm)**: from the board's face to the wire's cut end, along the wire (a flat wire's from its pad's near end, a housing's wire's from where it leaves the housing; with an end item, to where the wire meets it). A wire shorter than its rise and bend keeps them and ends just past the bend. A new wire starts at its way up and 20 mm, rounded to 5 mm.
- **End**: **Cut**, or an end item from a wire library: see [End items](#end-items).
- **Along** and **Along at (mm)**, while a library offers along items: see [Along items](#along-items).
- **Tab to bend its path**, with **Reset bend** beside it: see [Bend by hand](#bend-by-hand).
- **More** folds out the rest:
  - **Insulation**, with an AWG gauge: **UL 1007** (PVC) or **Silicone**, round the gauge's conductor. The footprint's own wire keeps its own jacket.
  - **Finish**: **Tinned** or **Bare copper**.
  - **Look**, and **Conductor look** while a library offers one: **Plain**, or a look from a wire library (see [Looks](#looks)).
  - **Save look to My wires** saves a material as a look.

A row that can't change a wire is left out: a cable's core has no Gauge, Insulation, Twist with or End, and only its first core has Direction. Notes under the rows say what is wrong, locked or set by something else (a KiCad field, a cable, a housing's mouth).

The settings are kept in the `.blend`, by the board and KiCad's ids for the footprint and pad, so a renumbered part keeps its wires as they were.

## Twisted pairs

Two wires on nets KiCad pairs (a final `+` and `-`, or `P` and `N`, as for differential pairs) twist round each other where they leave the same side of the board and run the same way side by side, at most 15 mm apart. Each leaves the board on its own route first, then the two come together and twist, their jackets touching.

- **Twist with**: **Automatic** (the wire on the paired net), **None** (never twisted), or any other wire on the board, whatever its net.
- **Twists per cm**: full turns of the pair per cm, 1 to start with, 0.1 to 5. One setting for both wires, as is Direction. A turn stays at least π jacket outsides long: any tighter and the two wires would cut into each other.
- Each wire keeps its own Length. The twist runs as far as the shorter wire; past its end the longer one's twist eases out and it runs on straight. A pair whose shorter wire ends before the twist has set in is not twisted.

A wire with a pair that doesn't twist says why under its settings. A cable's cores never pair by net: they twist in the pairs the cable gives (see [Cables](#cables)).

## Bend by hand

Past its way up (its rise and bend, a strain relief's holes, a flat wire's ramp), every wire runs along a path: a Bezier curve hanging from its footprint. A click on the wire selects its path with it, drawn in front of the wire and active. Press **Tab** and shape it with Blender's own tools: move its points and handles, add points. The wire's box says **Tab to bend its path** while it has one.

- The path's start stays where the wire's way up ends. Moved away, the path is drawn moved back there, the correction fading out over its first 40 %.
- Until you shape it, the path is straight, from the wire's Length and Direction, and follows them. Shaped, it is kept: a Length typed moves its end on or back along the way it heads there, and a moment after each edit the path's own length becomes the wire's Length.
- A twisted pair shares one path, down its middle; each wire turns round it.
- **Reset bend**, the button beside **Tab to bend its path**, makes the path straight again from Length and Direction (a pair's, for both wires).
- A wire whose part goes in KiCad keeps its path, hidden; the part brought back finds its shape again.
- While a path is open in Edit Mode, KiLeidoscope leaves it as it is. What would move it (a Length typed, a cable's start) waits until you leave Edit Mode.
- A cable has a path of its own, and each core's way into the cable is a path too: see [Cables](#cables).
- A twisted pair with an end item on either wire has no path.

Paths and their shapes live in the `.blend`.

## Wire libraries

A wire library is a `.blend` file, or a folder of them, holding looks (materials) and items (collections): end items, cables, along items and housings. They come from two places:

- **My wires**, your own: the folder `KiLeidoscope/My wires` in your Documents folder, beside My parts. Every `.blend` in it is a library. **Save look to My wires** writes there; put a `.blend` with an index there for items of your own.
- **An add-on**, through the `kileidoscope_wires` hook (see [A wire library from another add-on](#a-wire-library-from-another-add-on)).

KiLeidoscope comes with no items of its own. The Wires tab lists what each library offers as `<name> · <library>`, My wires first.

A library names what it offers in an index: a text datablock named `kls_wire_index` in its file, holding JSON with up to five lists.

```json
{"looks":    [{"name": "PVC matte", "material": "PVC matte", "for": "jacket"}],
 "ends":     [{"name": "Ferrule 0.5 mm2", "collection": "Ferrule_0p5", "strip": 8.0, "jacket": 0.5,
               "conductor": [0.6, 1.0]}],
 "cables":   [{"name": "2-core 0.5 mm2 PVC", "collection": "Cable_2C_0p5", "cores": 2,
               "conductor": 0.9, "outside": 2.1, "length": 150.0}],
 "along":    [{"name": "Ferrite sleeve 13 mm", "collection": "Ferrite_sleeve_13", "fits": [4.5, 6.5]}],
 "housings": [{"name": "2.54 mm 3-way socket", "collection": "Housing_1x03",
               "mates": ["PinHeader_1x03_P2.54mm_Vertical"], "conductor": 0.48, "outside": 0.99,
               "jacket": 3.5, "strip": 2.5, "cable": "3-way bonded ribbon"}]}
```

Each entry's `name` is how the Wires tab lists it. An item's `collection` is the collection in the file that holds its objects; left out, it is the item's name. Lengths are in mm. An entry KiLeidoscope can't use (no such material or collection, a size that is not a number, a housing that mates with nothing) is passed over and logged. A `.blend` without an index offers each of its materials as a jacket look of its name, and nothing else. A library file saved again is read again the next time the wires are built.

An item's mesh, curve, surface, metaball and text objects are placed as copies, sharing the item's meshes and materials, which are appended into the `.blend` once. The copies are part of the wire: a click on one chooses the wire, and they move, fade and hide with it.

### Roles

Each of an item's objects can carry a custom property `kls_role`:

| Role | What KiLeidoscope does with it |
|---|---|
| `case`, `cover` | Fades with Transparent jackets |
| `jacket` | A cable's sheath: fades with Transparent jackets, as the wires' jackets do |
| any other, or none | Stays as it is with Transparent jackets |

In X-ray mode every item fades with the rest of the board, but for a plugged housing whose part is selected: see [Housings and plugs](#housings-and-plugs).

## Looks

A look is a Blender material for a wire's jacket or conductor, from a wire library. **Look** picks one for the jacket, **Conductor look** one for the conductor; **Plain** draws the wire as KiLeidoscope does.

**Save look to My wires** asks for a material (the wire's jacket material to start with; any material in the file will do), a name, and what it is **For**: **Jacket** or **Conductor**. It writes `<name>.blend` to My wires with a copy of the material as it is now, and gives this wire the look. Every wire can then take it from its list. Saving again under the same name replaces that file. To share a look, copy its file.

A Plain jacket's material is KiLeidoscope's own, shared by every wire of that colour (`KLS Wire jacket red`), and painted again each time the wires are built and the colour mode changes, so changes made to it don't last. Click the wire's jacket, give it a new material of your own in the Shader editor, then save it straight away.

A look's material can read two things from every wire:

| Name | What it holds |
|---|---|
| `kls_wire_colour` | An object attribute (Attribute node, type Object) on the wire's conductor and jacket: the jacket colour as the Wires tab sets it, linear RGBA. One jacket look then serves every colour; a material that doesn't read it keeps its own |
| `kls_wire` | The jacket's and the conductor's UV map: U round the wire (0 to 1), V along it in metres from where that piece starts. For printed text, a stripe or a lay |

A look is drawn as its library made it: the colour modes don't repaint it. KiLeidoscope adds only its own stage for X-ray and Transparent jackets. A look whose library is gone is drawn plain, with a note in the wire's box, and comes back with its library.

In the index, a look is an entry under `looks` (API 1):

| Key | Holds |
|---|---|
| `name` | The look's name in the Look lists |
| `material` | The material in the file that draws it. Optional: the look's name |
| `for` | `jacket` (without it) or `conductor` |

## End items

**End** puts an item from a wire library on the wire's far end: a ferrule, a crimp terminal, a plug. It sits where the wire's Length ends, turned with the wire, and Length then runs to where the wire meets it. The conductor runs on into it, and the jacket stops where the item's entry says. An item made for a range of conductors says so under a wire outside it. An item whose library is gone leaves the wire cut, with a note. **Cut** takes it off. A cable's cores take no end item.

In the index, an end item is an entry under `ends` (API 2):

| Key | Holds |
|---|---|
| `collection` | The item's objects, modelled with the wire coming in along -Y and meeting the item at the collection's origin, the item lying along +Y (X and Z round the wire) |
| `strip` | How far the bare conductor runs on into the item past the origin. 0 without |
| `jacket` | Where the jacket stops, along the wire from the origin; below 0, short of it. 0 without |
| `conductor` | The conductor diameters the item takes, `[smallest, largest]`. Optional |

## Cables

A cable from a wire library takes a footprint's wires as its cores. Pick it in **Cable** on any of the footprint's wires: every wire of that footprint takes it. The wires become its cores in their pads' order (a number in a pad's name counted as a number: 1, 2, …, 10; A1, A2, …, A12, B1), take the cable's core size, and each runs from its way up into its core's place at the cable's mouth, then on through the cable to just short of its far end, one tube end to end.

- **Where**: the cable starts where the first core's Length ends, on along the wires' Direction, upright, turned about its length so no wires cross on their way in. A core that crosses another on its way in bows over or under it: lifted (or lowered) just enough to clear it, level where they pass, easing in and out so its jacket never kinks. The other cores take the first core's Direction, and their own Length is locked: the first core's says where the cable starts.
- **Cable length (mm)**: the cable's length from its mouth, one for all its wires; 0 for the cable's own.
- **Colours**: each core takes the cable's colour for it, unless its Colour is set in the Wires tab or by a KiCad field. A core's colour can be striped: `white/orange` is white with an orange stripe that turns once round the wire every 12 mm.
- **Pairs**: cores the cable twists in pairs twist round each other on their way in, and on through the cable at the cable's lay.
- **Joining**: another footprint's wires can run into the same cable. On one of them, pick **Join J7's cable** in Cable: its wires are the next cores, footprint by footprint by reference, each in its pads' order.
- **Shaping**: the cable runs along a path of its own, from its mouth. A click on the cable selects it; **Tab** shapes it as a wire's (see [Bend by hand](#bend-by-hand)). Once shaped, the cable starts where its path starts: drag the path's first point to move it, and the first core's Length follows. The path's length becomes Cable length. Each core's way in, from its way up to the mouth, is a path of its own too, shaped the same way.
- **Fewer wires than cores**: the wires are its first cores. More wires than cores, a model with no attach point for a core, a footprint joining a cable its owner doesn't have, or the cable's library gone: the wires stay single wires, and their box says why.

In the index, a cable is an entry under `cables` (API 3):

| Key | Holds |
|---|---|
| `collection` | The cable model, its objects placed together: its +Y the cable's way on, away from the board, its +Z up from the board. In it, an Empty for each core with the custom property `kls_wire_attach` its number (1, 2, …): where that core's board wire comes in, along the Empty's -Y. Put the attach points at the mouth |
| `cores` | How many wires it takes. 2 without |
| `conductor`, `outside` | The board wires' conductor and insulation diameters |
| `sizes` | Each core's own `[conductor, outside]`, in core order (API 8), as a USB cable's power cores are thicker than its data pair's. A core past the list takes `conductor` and `outside`. Optional |
| `looks` | Each core's jacket look, in core order (API 11): the name of a look in the same library's `looks`, or `null` for none, as a coax's clear dielectric. A core's own Look in the Wires tab comes first. Optional |
| `finish` | Its cores' conductors: `"bare"` (bare copper) or `"tinned"` (API 12). Its board wires take it as they take its sizes; the Wires tab shows it, not to be changed. Without it, each wire's own Finish. Optional |
| `length` | The cable's length to start with. 150 without |
| `colours` | Each core's colour: a name (`white`, `orange`, …), `#rrggbb`, or two striped (`white/orange`). Optional |
| `pairs` | Cores twisted in pairs, `[{"cores": [1, 2], "lay": 15.0}, …]`, `lay` in mm a turn. Optional |

Since API 6 the board wires are the cable's cores: each runs on through the cable along its path, at its attach point's place across the cable (a twisted pair's two round their middle at their lay). Give the model no cores of its own: a sheath, a ribbon's web, print. Give a sheath the role `jacket`. KiLeidoscope turns the model about its +Y so each core's attach point lies on its wire's side, so a cable whose cores lie side by side may show upside down.

KiLeidoscope sets on the placed objects, for a material or Geometry Nodes to read:

| What | Holds |
|---|---|
| A Geometry Nodes modifier input named `Length`, on any object | The cable's length (m), so the model draws its own length |
| A Geometry Nodes modifier input named `Path`, an Object (API 4) | The cable's path: a curve from the mouth (the model's origin) on, its start heading +Y. Read it in the object's own space (Object Info, Relative). Always set |
| `kls_wire_colour` on objects with the custom property `kls_wire_core` (a core's number) | That core's wire's colour, for models that draw cores of their own, as before API 6 |

## Along items

**Along** puts an item from a wire library along a wire's or cable's path: a ferrite sleeve, a cable tie. **Along at (mm)** says how far along, from where the path starts (a cable's: its mouth). The item turns with the path and follows it as you shape it. It goes on a wire with a path of its own: a single wire, a twisted pair's first wire, or a cable's first core, for the cable. **None** takes it off.

In the index, an along item is an entry under `along` (API 4):

| Key | Holds |
|---|---|
| `collection` | The item's objects, modelled with the wire or cable running along +Y through the collection's origin, the item round it, its +Z up |
| `fits` | The outsides of the wires or cables it takes, `[smallest, largest]`. Not checked. Optional |

## Housings and plugs

A housing is a wire library's item that plugs onto a board connector: a crimp housing on a pin header, a plug in a USB or RJ45 socket. Click the connector and plug it on (see [A plugged housing](#a-plugged-housing)). Its wires start at its contacts instead of in solder, so they take no joint; a fitted connector's own joints stay.

- A plain housing's wires leave their contacts straight up, rise 1.5 mm, then bend to run along the board across the row of contacts; their Length starts at 5 mm past the bend. Gauge **Footprint** is the housing's own wire size.
- A housing may name a cable of its library: plugged on, its wires run into that cable. **Cable** can change it.
- An aimed housing's wires leave along their contacts' own way, run 1.5 mm on, then bend to run along the board where Direction heads. Direction starts as the way the contact heads along the board.
- A housing with a mouth, where its cable comes out, holds its cable there as modelled. Each wire runs straight from its contact into its core's place at the mouth: no rise, no bend, Direction and Length not used. The cable's path starts at the mouth and is put back on it when dragged off.
- A housing can run a cable's twisted pairs straight from their contacts for a stretch before they twist (the flat row of wires through an RJ45 plug's clear body). A pair whose two wires lie either side of other wires (T568B's 3 and 6 round 4 and 5) first goes over or under them, side by side, in a smooth S, and only then comes together.
- In X-ray mode, while the connector is selected, the housing opens as a selected library part does: its case and cover fade with the rest, the rest of it stays (its contacts, a paddle card), and so do its wires' conductors and what of its cable is no case, cover or sheath (a drain). Their jackets fade. Transparent jackets fades the case and cover whatever X-ray does.
- A housing whose library is gone leaves no wires; a click on its connector says it is not installed. It comes back with its library.

In the index, a housing is an entry under `housings` (API 5):

| Key | Holds |
|---|---|
| `collection` | The housing, modelled in the footprint's own frame as a part is: KiCad's footprint origin at the collection's origin, X along KiCad's X, Y against KiCad's Y, Z up from the board's face, the housing where it sits once plugged on. In it, an Empty for each contact with `kls_wire_attach` the pad's number as KiCad has it (`1`, or as text, `"A1"`, since API 7): where that pad's wire leaves the housing, straight up (along the footprint's +Z). A pad without one gets no wire |
| `mates` | The footprints it plugs onto, by name as parts match: `PinHeader_1x03_P2.54mm_Vertical` (the library nickname of KiCad's id dropped) |
| `conductor`, `outside` | Its wires' conductor and insulation diameters |
| `jacket` | How far the jacket goes on down into the housing below the attach point. 0 without |
| `strip` | How far the bare conductor goes on from there into the contact. 0 without |
| `cable` | A cable of the same library that its wires run into once plugged. Optional |
| `aimed` | `true`: each wire leaves its contact along its Empty's +Y instead of straight up, `jacket` and `strip` running back into the housing (API 7). Optional |
| `untwist` | With a cable that twists its wires in pairs, how far each pair's two run straight on from their contacts, untwisted, side by side at their contacts' spacing, before they come together and twist (API 9). 0 without |

- **The mouth** (API 7): an Empty with the custom property `kls_wire_mouth` (any value) is where the housing's cable starts, its +Y the cable's way on, its +Z up. The housing is then aimed too. With a cable, the cable's model sits on the mouth as it is (not turned); without one, the wires run as an aimed housing's.
- **Untwist** (API 9) is counted from the contacts, along each wire's way out, a rise and bend included. It ends short of where the pair joins the cable by at least the room the two need to come together there (4.4 times their outside, more when they move far) and half their lay to turn into their places; a longer one is cut back to that.
- **A split pair** (API 9), with or without `untwist`, goes under the wires between its two when its cores lie lower in the cable than theirs, else over, as deep as clears them. Its straight run is cut back further where the S needs the room.
- **X-ray** (API 8) opens a plugged housing as above: give its case and cover the roles `case` and `cover`, and its cable's sheath `jacket`.
- **A contact's own end** (API 10), for a wire that ends unlike the others (a coax among plain wires, its shield soldered further back): its attach Empty may give `kls_wire_strip` and `kls_wire_jacket` (mm), used instead of the entry's `strip` and `jacket`. On an aimed housing's it may also give `kls_wire_step`, `[down, along]` (mm): from where the jacket ends, the bare conductor steps `down` (along the Empty's -Z; negative: up) over `along` of its way in a smooth S, then runs on to its tip at that level. `strip` counts along the way, the step included.

## A wire library from another add-on

A Blender add-on can offer a wire library through one module, found by its alias (KiLeidoscope can be loaded under different module names):

```python
import sys

HOOK = "kileidoscope_wires"  # KiLeidoscope calls offer() itself when it starts

def offer():
    wires = sys.modules.get(HOOK)  # None: KiLeidoscope isn't running
    if wires is not None and wires.API_VERSION >= 6:  # 6: a cable's board wires run through it as its cores
        wires.add_library("My cables", "/path/to/my_cables.blend")
```

Check for the version your library's index needs. What each version added: 1 looks; 2 end items; 3 cables; 4 a cable's `Path`, along items; 5 housings; 6 a cable's board wires run on through it as its cores; 7 a housing's pad numbers as text, `aimed`, the mouth; 8 a plugged housing's insides kept in X-ray mode, a cable's `sizes`; 9 a housing's `untwist`, a split pair going over or under; 10 a contact's own `kls_wire_strip`, `kls_wire_jacket` and `kls_wire_step`; 11 a cable's `looks`; 12 a cable's `finish`.

| Name | What it is | API |
|---|---|---|
| `add_library(name, blend)` | Offers the `.blend` (or a folder of them) under `name`: its looks and items join the Wires tab's lists. Calling it again with the same name replaces it | 1 |
| `has_library(name)` | True while a library added under this name is offered | 1 |
| `remove_library(name)` | Takes it back: wires using its looks are drawn plain and its items left out (a housing's wires with it) until it comes back | 1 |
| `refresh_all()` | Draws every board's wires again: for a library whose file changed | 1 |
| `INDEX` | `"kls_wire_index"`: the index's text datablock | 1 |
| `COLOUR_ATTRIBUTE` | `"kls_wire_colour"`: the wire colour a look reads | 1 |
| `UV_MAP` | `"kls_wire"`: the wires' UV map | 1 |
| `ATTACH` | `"kls_wire_attach"`: on a cable model's Empty, its core's number; on a housing's (API 5), its pad's number | 3 |
| `CORE` | `"kls_wire_core"`: on a cable model's object, the core whose colour it takes | 3 |
| `MOUTH` | `"kls_wire_mouth"`: on a housing's Empty, where its cable starts | 7 |
| `STRIP`, `JACKET` | `"kls_wire_strip"`, `"kls_wire_jacket"`: on a housing's attach Empty, its wire's own `strip` and `jacket` | 10 |
| `STEP` | `"kls_wire_step"`: on an aimed housing's attach Empty, its bare conductor's step `[down, along]` | 10 |
| `API_VERSION` | 12 in this version. Counts additions: a caller needing a later one checks for its version | 1 |

These calls and constants, and the index's keys, are kept stable across KiLeidoscope versions. Versions only add: what is listed here stays. The one exception is 6, which changed what a cable model holds: before it, a model drew its own cores (its `kls_wire_core` objects) and the board wires ended at its attach points; since then the board wires are its cores, so a model has none of its own. Nothing else in the add-on is meant for other add-ons. An add-on that registers before KiLeidoscope finds `None`. With `HOOK` set at the top of the module that has `offer()`, as above, KiLeidoscope calls that `offer()` itself when it starts; a render without a window ([studio guide](studio.md#rendering-every-camera-from-a-terminal)) needs this, as Blender runs no timers there. Call `offer` again later too (a timer, checking `has_library` first), for a KiLeidoscope that starts again.

Wire libraries are separate from [part libraries](part-libraries.md): a look or item is picked in the Wires tab, per wire or per footprint, and never takes the place of a footprint's model. A housing plugs onto a footprint and leaves its model as it is.

## What is drawn

- **The conductor** is one solid round conductor of the gauge's size. It runs from 1 mm past the solder side up through the hole, then 1 mm stripped above the pad. A tinned one is tin up to where its jacket starts; on along its path, inside the jacket and at its cut far end, it is copper.
- **The jacket** rises 1.5 mm straight, bends at three times its outside diameter, and runs on along the wire's path, clear of the board. At a cut far end the conductor shows 0.1 mm past it.
- **A flat wire** on an SMD pad lies on the pad on a film of solder, from a tenth of the pad's length short of its far end, then rises over 1.5 mm to lie on the board in its jacket.
- **A housing's wire** starts with its conductor down in the contact and its jacket down in the housing, as its entry says.
- **Solder**, with **Solder paste** on: a through-hole wire takes reflowed solder in its hole as a part's pin does. A flat wire on an SMD pad takes a hand-soldered joint over the pad's copper, since KiCad's wire pads have no paste opening. A housing's wires take none.
- **X-ray** fades the wires and their items with the rest of the board; a plugged housing opens with its selected part.
- **Transparent jackets** fades the jackets, a cable's sheath and the items' cases and covers as far as its slider says; the conductors stay solid inside.
- **Cut plane**: wires have no cross-section. The cut plane leaves them whole, with their cables, housings and items, and hides a wire lying wholly on the side it removes. A wire the plane crosses shows whole.
- KiCad's wire footprints show no missing-model box while they have wires.
- A DNP part with wires in its pads shows neither its model nor its missing-model box, even with DNP components shown: the wires take its place. Taking the wires off brings the model back.

## How it works

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/wire-library-dark.svg">
  <img src="../assets/wire-library-light.svg" width="680" alt="KiCad's live API gives each footprint's name and fields and its pads' numbers and nets; the bridge reads them and sends them in its frames. In the Blender add-on, wires come from KiCad's wire footprints, KiLeidoscope Wire fields and clicked pads. The Wires tab sets each wire's gauge, colour, twist and length; building makes each wire's route, path and twisted pairs, as a conductor and a jacket on the footprint, with looks from My wires and add-on libraries through the kileidoscope_wires hook. Reflowed solder, X-ray, the cut plane and moves in KiCad then treat the wire objects.">
</picture>
</p>

The bridge sends each footprint's library id and fields, as it does for part libraries, and its pad list: each pad's id, number and net (`kileido_bridge/kicad_reader.py`, `_pad_list`, in the footprints message). A drill's size comes from the drill objects the copper frames make. A click is Blender's own: `pick.py` finds the pad's or part's id under the mouse, and `footprints.pad()` looks a pad up.

The add-on builds the wires (`blender_addon/kileido/wires.py`). A wire is two closed meshes, children of its footprint's frame, so they follow it: the conductor, with the `contacts` role, which the through-hole solder takes as the pin in its hole, and the jacket (`J1 · wire 1 conductor`, `J1 · wire 1 jacket`). They are not the footprint's model objects, so KiCad's models and library parts can come and go without touching them. After an edit in KiCad, and after a full snapshot (opening the board, a resync), a wire is built again only when something it is built from has changed, into its own mesh. An undo or redo brings back the wires with the settings they were built from, so none is built again; the board keeps its data (`blender_addon/kileido/undo.py`).

A wire's meshes hold its way up. Its path is a Bezier curve hanging from the same frame (`blender_addon/kileido/wire_paths.py`), and a Geometry Nodes modifier on each mesh draws the wire on along it, as one line; a cable's core runs on along the cable's path at its place in the cable. Along items, and the end item of a wire drawn along its path, are placed on the path by another Geometry Nodes modifier. A library item's collection is appended into the `.blend` once, kept with a fake user and read again when its file was saved again; the wire's copies of its objects share its meshes and materials.

The wires' materials, a look's included, get one stage for X-ray and Transparent jackets, and never the cut plane's (`blender_addon/kileido/focus.py`, where `plug_kept` opens a plugged housing). The looks, the library items and the `kileidoscope_wires` hook are in `blender_addon/kileido/wire_libraries.py`.

`tests/blender/run_wires.py` and the `run_wire_*.py` tests beside it check it on the wire test board: the settings, Direction, fields, clicked pads and twisted pairs (`run_wire_settings.py`, `run_wire_direction.py`, `run_wire_fields.py`, `run_wire_hand.py`, `run_wire_pairs.py`); Bend by hand (`run_wire_bend.py`); looks, end items, cables, a joined cable and along items (`run_wire_looks.py`, `run_wire_ends.py`, `run_wire_cables.py`, `run_wire_ethernet.py`, `run_wire_along.py`); housings, aimed housings and mouths, X-ray inside a plugged housing, untwist and split pairs (`run_wire_housing.py`, `run_wire_plug_mouth.py`, `run_wire_plug_inside.py`, `run_wire_untwist.py`, `run_wire_split_pair.py`); and wires kept through model exports, library parts and moves in KiCad (`run_wire_keep.py`, which needs `KILEIDO_KICAD_CLI` set to KiCad 10's `kicad-cli`). Each builds the small libraries it needs.

## Where each value comes from

| Shown | Source |
| --- | --- |
| Which pads have wires | KiCad: its wire footprints by name, and `KiLeidoscope Wire` fields. Clicked pads and plugged housings: the `.blend`. |
| Pads, nets, drills, DNP, where footprints are | KiCad, live. |
| A footprint's wire | Its name (D, OD); an SMD wire pad's, its pad's width; a clicked pad's or a field's, its drill; a housing's, its library entry; a cable's core, the cable's entry. |
| AWG conductor diameter | The AWG definition: 0.127 mm × 92^((36 − n) / 39). |
| Jacket wall | Typical values: 0.38 mm for PVC (UL 1007), 0.6 mm for silicone. |
| Bend radius | Three times the jacket's outside, the rule KiCad's wire footprints give. |
| Strip, protrusion, rise | Fixed: 1 mm stripped, 1 mm past the solder side, 1.5 mm straight before the bend. |
| Length to start with | The wire's way up and 20 mm, rounded to 5 mm; a housing's wire, its way up and 5 mm. |
| Colour | The pad's net, a field, the Wires tab, or a cable's core colours. |
| Twisted pairs | KiCad's pair naming, or Twist with; 1 turn per cm, a typical pitch. A cable's pairs and their lay: its library. |
| Stripe | A turn every 12 mm, 30 % of the way round: typical values. |
| Cables, housings, end items, along items, looks | Wire libraries: My wires, or an add-on's. |
| Every Wires tab setting, paths and their shapes | The `.blend`. |

## Known limitations

- Wires of their own (a field on another footprint, a clicked pad) go only into plated through-hole pads whose part is not fitted. An SMD pad takes a wire only as KiCad's `SolderWirePad` footprint.
- Clicking a pad to add a wire, or a connector to plug a housing on, needs the board connected to KiCad.
- A field sets Gauge, Colour, Insulation, Finish, Length and Direction only.
- A wire runs straight along its path until you shape it. It doesn't drape or bend round parts in its way by itself.
- Two wires twist only on the same side of the board, side by side within 15 mm.
- A twisted pair with an end item on either wire has no path: it can't be bent by hand and takes no along item.
- An along item's `fits` is not checked.
- The cut plane shows no cross-section of a wire, a cable or a housing.
- Wires have not been checked on folded flex boards.
- Jacket walls, the twist pitch and the stripe are typical values, not from a datasheet.

## Disclaimer

Wires are drawn from your design and the typical values above, as an illustration. They are not a wire or harness specification: check the gauge, insulation and stranding against your wire's datasheet.

The [disclaimer](../README.md#disclaimer) and [license](../LICENSE) of KiLeidoscope apply in full: the software comes without any warranty, and you use it at your own risk.
