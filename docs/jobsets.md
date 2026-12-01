# Renders in a KiCad jobset

A KiCad jobset (KiCad 9 and newer) is a list of output jobs, such as Gerbers,
drill files, PDFs and a BOM, kept in the project as a `.kicad_jobset` file and
run with one click. KiLeidoscope's render can be one of its jobs: each time you
generate the fab outputs, you also get a PNG from every camera of the board's
studio setup. Blender renders them in the background; no Blender window and no
PCB editor open.

## Contents

- [Before you start](#before-you-start)
- [Setting up the job](#setting-up-the-job)
- [Changing the options](#changing-the-options)
- [Where the renders go](#where-the-renders-go)
- [In a template](#in-a-template)
- [When the job fails](#when-the-job-fails)

## Before you start

- Blender 5.1 or newer, and KiCad 10 with KiLeidoscope installed from its
  Plugin and Content Manager and used once (Open in Blender).
- The cameras saved with the board: set them up in the Studio column and press
  **Save with board**, which writes `kileidoscope-studio.json` beside the board
  ([studio guide](studio.md#keeping-the-cameras-with-the-board)). Without it,
  the job renders one picture, from the KiLeidoscope camera.
- Where Blender is on your computer:
  - Windows: `C:\Program Files\Blender Foundation\Blender 5.2\blender.exe`
    (another version number for another Blender)
  - macOS: `/Applications/Blender.app/Contents/MacOS/Blender`
  - Linux: what `which blender` prints, or the `blender` in the folder you
    unpacked Blender to

## Setting up the job

1. In KiCad's project window, choose **File → New Jobset File...** and save it in
   the project folder. It opens in its own tab, with **Jobs** on one side and
   **Destinations** on the other.
2. Under **Jobs**, click the **+** icon, pick **Special: Execute Command** and
   click OK.
3. In **Execute Command Job Settings**, put this line in **Command:**, with your
   Blender path at the start:

   ```
   "C:\Program Files\Blender Foundation\Blender 5.2\blender.exe" --background --python-exit-code 5 --python "${KICAD10_3RD_PARTY}/plugins/com_github_nvrooijen_kileidoscope/blender_addon/start.py" -- --studio "${KIPRJMOD}/${PROJECTNAME}.kicad_pcb" --output "${JOBSET_OUTPUT_WORK_PATH}/renders"
   ```

   **Expanded command:** under it shows the line with KiCad's variables filled
   in: check that the paths there exist. Leave **Ignore non-zero exit code** off,
   so a render that fails shows as a failed job. Tick **Record output messages**
   to keep KiLeidoscope's messages in a log.
4. Under **Destinations**, click the **+** icon and pick a folder (or an archive,
   for one zip). In its settings, give the **Destination path:** (for example
   `outputs`) and tick the job under **Include jobs:**.
5. Click **Save Jobset**, then **Generate** on the destination, or **Generate All
   Destinations**.

KiCad fills in the variables: `${KICAD10_3RD_PARTY}` is its 3rd-party folder,
where KiLeidoscope is installed; `${KIPRJMOD}` and `${PROJECTNAME}` are the
project's folder and name; `${JOBSET_OUTPUT_WORK_PATH}` is the folder KiCad
collects the job's outputs in.

## Changing the options

Double-click the job in the **Jobs** list (or right-click it and choose **Edit
Job Settings...**). The options go at the end of the **Command:** line, after a
space. For example, quick Eevee renders with solder paste:

```
... --output "${JOBSET_OUTPUT_WORK_PATH}/renders" --engine eevee --samples 64 --solder on
```

What each option does is in the [studio guide's options](studio.md#options):
the render engine, samples, resolution, solder paste, the parts' models, which
cameras, a transparent background and the part library. Anything left out comes
from the board's studio setup.

## Where the renders go

The PNGs, one per camera and named after it, land in a `renders` folder in the
destination, beside the jobset's other outputs, or in the zip. A second job can
render again with other options, for example a quick preview and a final
render: give each its own name after `${JOBSET_OUTPUT_WORK_PATH}/`.

KiCad runs a destination's jobs for each destination that includes them: a
render job included in two destinations renders twice.

## In a template

Keep the jobset file and `kileidoscope-studio.json` in the template's folder,
beside its board. KiCad copies every file of a template into each project made
from it, and the variables in the line point at each new project's own board,
so every project renders its own cameras from the first **Generate**.

The one part of the line that belongs to a computer is the Blender path. A
template shared with someone else needs theirs at the start of the line.

## When the job fails

- Look at **Expanded command:** in the job's settings: a path that does not exist
  there (Blender, or KiLeidoscope in the 3rd-party folder) is the first thing to
  fix.
- With **Record output messages** ticked, right-click the destination and choose
  **View Last Run Log...** for KiLeidoscope's messages.
- The exit code says what happened:

  | Code | Meaning |
  | --- | --- |
  | 0 | every camera rendered |
  | 1 | no camera to render (or none of a `--camera` name, or a render engine this Blender lacks) |
  | 2 | no such board, or an option given wrongly (an unknown `--parts` library included) |
  | 3 | the board or its studio setup could not be read: the message names the file and the value |
  | 4 | the render failed: the board's models or overlays could not be exported, the PNGs could not be written, or Blender is older than 5.1 |
  | 5 | Blender could not run KiLeidoscope at all: most often a wrong path to `start.py` in the line (check **Expanded command:**) |

- If KiLeidoscope's Python is not found (a KiCad that has never loaded the
  plugin, such as a build server), set the environment variable
  `KILEIDO_KICAD_PYTHON` to the full path of a Python that has KiCad's pcbnew and numpy. More in
  the [studio guide](studio.md#what-it-reads-and-when-it-fails).

The board is read as it is saved: save it in KiCad before you generate.
