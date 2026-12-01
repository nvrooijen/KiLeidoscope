# Studio

The Studio column is about the picture, not the board: the light on it, what
reflects in it, what the camera sees behind it, and the cameras that frame it.
Nothing here changes the board or reaches KiCad; the settings are saved with
the Blender file, and the cameras can also be kept beside the board.

Open it with the **Studio** tab on the left edge of the KiLeidoscope sidebar,
above IMS and Flex.

## Contents

- [Light and reflections](#light-and-reflections)
- [Background](#background)
- [Cameras](#cameras)
- [Frame camera](#frame-camera)
- [Camera and lights by hand](#camera-and-lights-by-hand)
- [Keeping the cameras with the board](#keeping-the-cameras-with-the-board)
- [Rendering every camera from a terminal](#rendering-every-camera-from-a-terminal)
- [Other add-ons](#other-add-ons)

## Light and reflections

**Light** is the power of the two softboxes, one above the board and one below
it. They are fitted to the boards shown, growing with a larger board or an
assembly, and dimmed on their own for light solder masks, which would
otherwise wash out. The colour swatch beside it is the fill: what shadows and
diffuse bounces see around the board.

**Reflections** picks what glossy surfaces (the solder mask, metal finishes,
parts) reflect: one of the studio environments bundled with Blender, seen by
reflections only, or None for the fill colour. Neither the softboxes nor the
background change with it.

## Background

What the camera sees behind the board; lights and reflections do not see it.

- **Color:** one colour. Black by default.
- **Gradient:** from the bottom colour at the bottom of the frame to the top
  colour at its top.
- **None:** no background at all. Renders come out transparent; save them as
  PNG to keep that, for a slide or a web page. In the 3D view the background
  still shows.

## Cameras

**Cameras** lists every camera in the scene. Click one to make it the scene
camera: F12 renders it, and a 3D view looking through the scene camera shows
it. **Add** puts a new camera where it sees every board from the direction the
3D view looks from, and looks through it; **−** deletes the camera picked in
the list. Double-click a name to rename it.

The camera icon at the end of a row leaves that camera out of renders
(Blender's own *Disable in Renders*): the
[terminal render](#rendering-every-camera-from-a-terminal) skips it.

A camera stays where it is put. Move it like any object (G, R), or look
through it and turn on Blender's **Lock Camera to View** (the sidebar's View
tab) to steer it with the 3D view.

## Frame camera

**Frame camera** puts the camera picked in the Cameras list where it sees
every board shown, the parts on it included, from the direction the 3D view
looks from, makes it the scene camera and looks through it. With no camera
yet, it makes the KiLeidoscope camera ("KLS Camera"). F12 then renders what
the view showed. Turn the view to another angle and press it again for a new
framing.

The camera is placed only when the button is pressed. Between presses it is
yours: move it, change its lens, animate it. Its lens, sensor and perspective
or orthographic type are kept from one framing to the next. The other cameras
stay where they are.

## Camera and lights by hand

**Show camera and lights** draws the softboxes and the camera in the 3D view as
the objects they are, so you can select and move them (G, R). Off, they still
light and render; Blender only stops drawing them.

A softbox you moved stays where you put it, through edits in KiCad and other
boards being added, until **Reset lights** (the button beside the switch) fits
both softboxes to the boards again.

## Keeping the cameras with the board

**Save with board** writes the cameras, the light and background settings, the
solder paste (Thickness (3D): on or off, reflowed, stencil thickness) and the
render size, engine and samples to `kileidoscope-studio.json`, in the
folder of the board's KiCad file. When the board opens in Blender with that
file beside it, they load by themselves: each camera comes back where it was
over the board, wherever the board stands in the scene. A camera with the
same name is moved back; cameras the file doesn't name stay as they are. A file
that turns up beside the board later in the session (a `git pull`) loads at the
next change from KiCad, once.

One folder keeps one `kileidoscope-studio.json`. With two boards in one folder,
the file is the board's it was saved for: the other board leaves it alone (the
Studio column says whose it is, and **Save with board** will not overwrite it), so
keep that board's cameras with **Export…**, or give it a folder of its own.

That makes it part of a KiCad template. Set up the cameras on the template's
board, save them with it, and keep the file in the template's folder: KiCad
copies it into every project made from the template, so a new board opens in
Blender with its cameras ready to render.

The file loads once per Blender scene, also through a saved `.blend`. To take
in changes made to it after that, use Import.

**Export…** and **Import…** do the same with a file of any name, anywhere: to
take a camera setup to another board, or to keep several. Import places the
cameras over the picked board (the Boards list), as Save with board keeps
them.

## Rendering every camera from a terminal

A board renders with no KiCad and no Blender window open: from a terminal, a
script, or a KiCad jobset next to the fab outputs. It takes the cameras, light,
background, solder paste and render settings from the `kileidoscope-studio.json`
beside the board, renders every camera except those left out of renders, and
writes one PNG per camera, named after it, to a `renders` folder beside the
board.

It needs Blender 5.1 or newer, and KiCad 10 with KiLeidoscope installed from
its Plugin and Content Manager and used once (Open in Blender), so that KiCad
has made KiLeidoscope's Python, which reads the board file.

### From a terminal

Each line is one command. Put in your own board file; the Blender path is where
it usually is.

Windows (PowerShell):

```
& "C:\Program Files\Blender Foundation\Blender 5.2\blender.exe" --background --python-exit-code 5 --python "$([Environment]::GetFolderPath('MyDocuments'))\KiCad\10.0\3rdparty\plugins\com_github_nvrooijen_kileidoscope\blender_addon\start.py" -- --studio "C:\path\to\board.kicad_pcb"
```

macOS:

```
/Applications/Blender.app/Contents/MacOS/Blender --background --python-exit-code 5 --python ~/Documents/KiCad/10.0/3rdparty/plugins/com_github_nvrooijen_kileidoscope/blender_addon/start.py -- --studio ~/path/to/board.kicad_pcb
```

Linux (`blender` as found on your PATH; from a downloaded Blender, its full path):

```
blender --background --python-exit-code 5 --python ~/.local/share/kicad/10.0/3rdparty/plugins/com_github_nvrooijen_kileidoscope/blender_addon/start.py -- --studio ~/path/to/board.kicad_pcb
```

On Windows the line asks Windows where your Documents folder is, which is also
right when OneDrive keeps it. The KiLeidoscope folder in these lines is KiCad's 3rd-party folder
(`KICAD10_3RD_PARTY` under **Preferences → Configure Paths**) followed by
`plugins/com_github_nvrooijen_kileidoscope`.

### In a KiCad jobset

The same line can run as a job in a KiCad jobset, so the renders come out with
the fab files every time they are generated. The steps, KiCad's variables for
the line and where the PNGs land are in [Renders in a KiCad jobset](jobsets.md).

### Options

Anything left out comes from the setup:

| Option | What it does |
| --- | --- |
| `--engine eevee` or `--engine cycles` | the render engine (Eevee is much faster, Cycles more lifelike) |
| `--samples 64` | render samples |
| `--resolution 1920x1080` | the image size in pixels |
| `--solder on` or `--solder off` | solder paste on the pads |
| `--components on` or `--components off` | the parts' 3D models |
| `--camera "Top"` | render only this camera; give it again for more |
| `--transparent` | no background: PNGs with transparency |
| `--parts "My parts"` | take every part from this part library where it has one, for this render only (`--parts kicad`: KiCad's models throughout); the Parts tab's choices stay as they are |
| `--output FOLDER` | where the PNGs go |

For example, `--engine eevee --samples 32 --camera "Top"` at the end of the
line is a quick preview of one camera.

### What it reads, and when it fails

The board is read as it is saved: KiCad's own Python opens the file, and
kicad-cli exports its 3D models, silkscreen and mask, as for Open in Blender.
Edits not yet saved in an open KiCad are not in it. A zone saved without a fill
(never filled) is filled for the render; the others keep the fill they were
saved with. Without a `kileidoscope-studio.json`, the KiLeidoscope camera frames
the board from the front right. `--studio board.blend` renders a saved Blender
file instead, with the cameras and render settings saved in it.

A setup that came with someone else's template is checked before anything is
loaded: at most 64 cameras, an image of at most 16384 pixels a side and 16384
samples, and every value of the kind it should be. Anything else stops with a
message naming the file and the value; in Blender the Studio column shows it.
**Save with board** and **Export…** check the same, so they never write a setup
that would not load again. Every camera gets its own PNG: two whose names make the
same file name (`Top` and `top`) get `top (2).png`.

The exit code tells a script or a jobset what happened: 0 every camera
rendered; 1 no camera to render (or none of a `--camera` name, or a render engine
this Blender lacks); 2 no such file, a file that is not a board (`.kicad_pcb`), a
project (`.kicad_pro`, whose board is rendered) or a `.blend`, or an option given
wrongly, an unknown `--parts` library included; 3 the board or its setup could not
be read; 4 the render failed: a board's models or overlays could not be exported,
the PNGs could not be written, or Blender is older than 5.1; 5 Blender could not
run KiLeidoscope at all, most often a wrong path to `start.py` in the line. Keep
`--python-exit-code 5` in the line: without it Blender gives 0 for that too.

If KiLeidoscope's Python is not found (a KiCad that has never loaded the
plugin, such as a build server running only kicad-cli), set
`KILEIDO_KICAD_PYTHON` to the full path of a Python that has KiCad's pcbnew and numpy. A KiCad
installed as a Flatpak keeps its Python inside the Flatpak, where Blender cannot
start it; render a saved `.blend` there instead. Reading a board without KiCad
uses KiCad's older Python API (pcbnew), which KiCad has marked as going away in
a later version.

## Other add-ons

Add-ons that build on KiLeidoscope (turntables, camera rigs, lighting setups)
use its studio hook, `kileido.studio`: the board's size, when edits from KiCad
have settled, the same camera framing as Frame camera, and a way to take the
lighting over. While one has, the Studio column names it and disables the light
settings; Frame camera still works. See [docs/studio-hook.md](studio-hook.md).
