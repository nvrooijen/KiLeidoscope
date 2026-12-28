"""KiLeidoscope board viewer for Blender 5.1."""

bl_info = {
    "name": "KiLeidoscope",
    "author": "KiLeidoscope contributors",
    "version": (1, 0, 3),
    "blender": (5, 1, 0),
    "location": "View3D > Sidebar > KiLeidoscope",
    "description": "View read-only KiCad board geometry from a dump or live bridge",
    "category": "3D View",
}
VERSION = "{}.{}.{}".format(*bl_info["version"])

import json
import math
import re
import textwrap
from pathlib import Path

import blf
import bpy
import bpy.utils.previews
from bpy.app.handlers import persistent
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty,
                       IntProperty, StringProperty)
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import (apply, camera, collisions, columns, cosmetics, cut, dump, edge_plating, findings, findings_draw,
               findings_markers, focus, fold, footprints, high_speed_panel, hole_cut, holes, hotkeys, ims, join,
               kicad_cli, kicad_app, layers, lighting, live, models, packages, parts, phase, pick, poses, protection,
               render_depth, saved, slots, solder, studio, studio_setup, undo, watcher, wire_libraries, wire_paths,
               wires)
from . import arrangement, boardprops
from .objects import outline_bounds, view3d_spaces
from . import state
from .state import SLOTS, board, boards, using


class KILEIDO_OT_load_dump(bpy.types.Operator, ImportHelper):
    bl_idname = "kileido.load_dump"
    bl_label = "KiLeidoscope: Load dump"
    bl_description = "Open a saved .kls board dump without KiCad (F3 search)"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".kls"
    filter_glob: StringProperty(default="*.kls", options={"HIDDEN"})

    def execute(self, context):
        dump.load_async(self.filepath)
        self.report({"INFO"}, "KiLeidoscope is loading the dump")
        return {"FINISHED"}


class KILEIDO_OT_export_board(bpy.types.Operator, ExportHelper):
    bl_idname = "kileido.export_board"
    bl_label = "Export board"
    bl_description = ("Save the board shown now as a .blend package, with its models and overlays, "
                      "to import view-only in any KiLeidoscope session")

    filename_ext = ".blend"
    filter_glob: StringProperty(default="*.blend", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        if board.collection is None or board.in_snapshot:
            cls.poll_message_set("No complete board loaded")
            return False
        return True

    def invoke(self, context, event):
        self.filepath = f"{board.board_name or 'board'}.blend"
        return super().invoke(context, event)

    def execute(self, context):
        try:
            packages.export_board(self.filepath)
        except Exception as exc:
            self.report({"ERROR"}, f"KiLeidoscope: export failed: {exc}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"KiLeidoscope: exported {board.board_name}")
        return {"FINISHED"}


class KILEIDO_OT_import_board(bpy.types.Operator, ImportHelper):
    bl_idname = "kileido.import_board"
    bl_label = "Import board"
    bl_description = "Add an exported board package beside the others, view-only"

    filename_ext = ".blend"
    filter_glob: StringProperty(default="*.blend", options={"HIDDEN"})

    def execute(self, context):
        try:
            root = packages.import_board(self.filepath)
        except Exception as exc:
            self.report({"ERROR"}, f"KiLeidoscope: import failed: {exc}")
            return {"CANCELLED"}
        collisions.schedule()
        self.report({"INFO"}, f"KiLeidoscope: imported {root['kls_board_name']} (view-only)")
        return {"FINISHED"}


class KILEIDO_OT_save_arrangement(bpy.types.Operator, ExportHelper):
    bl_idname = "kileido.save_arrangement"
    bl_label = "Save arrangement"
    bl_description = ("Save where each board stands, and which KiCad file it is, as a USD file (.usda) that "
                      "any USD tool opens")

    filename_ext = ".usda"
    filter_glob: StringProperty(default="*.usda", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        if not slots.loaded():
            cls.poll_message_set("No board shown")
            return False
        return True

    def execute(self, context):
        count = arrangement.save(self.filepath)
        self.report({"INFO"}, f"KiLeidoscope: {count} board{'s' if count != 1 else ''} saved to "
                              f"{Path(self.filepath).name}")
        return {"FINISHED"}


class KILEIDO_OT_open_arrangement(bpy.types.Operator, ImportHelper):
    bl_idname = "kileido.open_arrangement"
    bl_label = "Open arrangement"
    bl_description = ("Place the boards as an arrangement file (.usda) says: those shown now at once, the "
                      "others when Open in Blender brings them from their KiCad")
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".usda"
    filter_glob: StringProperty(default="*.usda;*.usd;*.usdc", options={"HIDDEN"})

    def execute(self, context):
        try:
            placed, waiting = arrangement.load(self.filepath)
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, f"KiLeidoscope: cannot read {Path(self.filepath).name}: {exc}")
            return {"CANCELLED"}
        collisions.schedule()
        self.report({"INFO"}, f"KiLeidoscope: {placed} board{'s' if placed != 1 else ''} placed"
                              + (f", {waiting} waiting for KiCad" if waiting else ""))
        return {"FINISHED"}


class KILEIDO_OT_view_only_board(bpy.types.Operator):
    bl_idname = "kileido.view_only_board"
    bl_label = "View-only board"
    bl_description = "Show, hide or remove this view-only board"
    bl_options = {"REGISTER", "UNDO"}

    index: IntProperty()
    action: EnumProperty(items=(("TOGGLE", "Show or hide", ""), ("REMOVE", "Remove", "")))

    def execute(self, context):
        if self.action == "REMOVE":
            packages.remove(self.index)
        else:
            collection = packages.collection_of(self.index)
            if collection is not None:
                packages.set_visible(self.index, collection.hide_viewport)
        collisions.schedule()
        return {"FINISHED"}


class KILEIDO_OT_resync(bpy.types.Operator):
    bl_idname = "kileido.resync"
    bl_label = "KiLeidoscope: Resync with KiCad"
    bl_description = ("Ask KiCad for the whole board again and rebuild it. When a new KiCad was "
                      "detected (after a crash or restart), follow it")

    def execute(self, context):
        live.request_resync(adopt=True)
        return {"FINISHED"}


class KILEIDO_OT_reset_cache(bpy.types.Operator):
    bl_idname = "kileido.reset_cache"
    bl_label = "KiLeidoscope: Reset cache"
    bl_description = ("Delete KiLeidoscope's saved 3D-model and overlay exports and export them again "
                      "from KiCad. For a 3D model file changed in a way KiLeidoscope did not notice")

    def execute(self, context):
        kicad_cli.clear_cache()
        models.export_again()
        cosmetics.export_again()
        return {"FINISHED"}


class KILEIDO_OT_pick(bpy.types.Operator):
    bl_idname = "kileido.pick"
    bl_label = "Select in KiCad"
    bl_description = "Select the track, via, pad's component or component under the mouse in KiCad; a component is " \
                     "selected in Blender too, and a wire (its pad in KiCad)"

    extend: BoolProperty(name="Extend", default=False)

    @classmethod
    def poll(cls, context):
        if not live.any_linked():  # the click falls through to Blender's own selection
            cls.poll_message_set("Not connected to KiCad")
            return False
        if context.mode != "OBJECT":  # editing a mesh of one's own: the click is Blender's
            cls.poll_message_set("Only in Object Mode")
            return False
        return context.area is not None and context.area.type == "VIEW_3D"

    def invoke(self, context, event):
        from bpy_extras import view3d_utils
        coordinate = (event.mouse_region_x, event.mouse_region_y)
        markers = findings_markers.hit(context.region.as_pointer(), *coordinate)
        if markers is not None:  # drawn over everything: a finding's marker comes first
            self.report({"INFO"}, findings_markers.open_markers(context, markers))
            return {"FINISHED"}
        origin = view3d_utils.region_2d_to_origin_3d(context.region, context.region_data, coordinate)
        direction = view3d_utils.region_2d_to_vector_3d(context.region, context.region_data, coordinate)
        # The cut plane is an object to move, not a KiCad item: a click on its wireframe selects it
        # (this operator takes the click before Blender can).
        if cut.clicked(lambda point: view3d_utils.location_3d_to_region_2d(context.region, context.region_data,
                                                                            point), coordinate):
            cut.select(self.extend)
            self.report({"INFO"}, "KiLeidoscope: cut plane selected (G moves it, R then Z turns it)")
            return {"FINISHED"}
        grip = fold.clicked(lambda point: view3d_utils.location_3d_to_region_2d(context.region, context.region_data,
                                                                               point), coordinate)
        if grip is not None:  # a bend's handle, to turn: the board folds with it
            fold.select(grip, self.extend)
            self.report({"INFO"}, f"KiLeidoscope: {grip.name} selected (R turns it, folding the board)")
            return {"FINISHED"}
        found = pick.board_at(context.scene, context.evaluated_depsgraph_get(), origin, direction,
                              space=context.space_data)
        item = part = None
        if found is not None:  # a board's own: picked, and its KiCad selects
            slot, item, hit = found
            _pick_board(context.scene, slot)
            with using(slot):  # a part is selected in Blender too: the Outliner and view keys find it
                part = pick.select_part(context, item, hit, self.extend)
                wires.note_click(item)  # a pad: the Wires column offers it a wire
            if not live.linked():
                self.report({"INFO"}, f"KiLeidoscope: {part['kls_reference']} selected; this board is not connected "
                                      "to KiCad" if part is not None else
                                      "KiLeidoscope: this board is not connected to KiCad")
                return {"FINISHED"}
        else:
            pick.select_part(context, None, extend=self.extend)  # a miss clears Blender's selection, as its click does
            if not live.linked():  # and the picked board has no KiCad whose selection to clear
                self.report({"INFO"}, "KiLeidoscope: nothing to select here")
                return {"FINISHED"}
        # Say what happened in the status bar: a click with no visible result is otherwise
        # impossible to tell apart from one that never arrived.
        if item is not None:
            live.request_select(item if isinstance(item, list) else [item], self.extend,
                                context.scene.kileido_center_in_kicad)
            self.report({"INFO"}, f"KiLeidoscope: {part['kls_reference']} selected here and in KiCad"
                                  if part is not None else f"KiLeidoscope: selecting {pick.describe(item)} in KiCad")
        elif not self.extend:
            live.request_select([], False)  # clicking bare board clears KiCad's selection
            if findings.hide_shown():  # and hides the shown finding, as KiCad's DRC marker goes
                self.report({"INFO"}, "KiLeidoscope: finding hidden; KiCad's selection cleared")
            else:
                self.report({"INFO"}, "KiLeidoscope: nothing to select here; KiCad's selection cleared")
        return {"FINISHED"}


class KILEIDO_OT_viewport(bpy.types.Operator):
    bl_idname = "kileido.viewport"
    bl_label = "KiLeidoscope viewport shading"
    bl_description = "Material Preview (EEVEE, real-time) or Cycles (path traced) in the 3D views"

    mode: EnumProperty(items=(("MATERIAL", "Preview", "EEVEE Material Preview: real-time"),
                              ("RENDERED", "Cycles", "Cycles rendered viewport: slower, physically lit")))

    def execute(self, context):
        if self.mode == "RENDERED":
            context.scene.render.engine = "CYCLES"
        for space in view3d_spaces():
            space.shading.type = self.mode
        return {"FINISHED"}


class KILEIDO_OT_cut_plane(bpy.types.Operator):
    bl_idname = "kileido.cut_plane"
    bl_label = "Cut plane"
    bl_description = "Turn the cut plane across X or Y (keeping its position), or put it back across the middle"

    axis: EnumProperty(items=(("X", "X", "Across X: the right side removed, seen from the right view"),
                              ("Y", "Y", "Across Y: the front side removed, seen from the front view"),
                              ("RESET", "Reset", "Across Y through the middle of the board, front half removed")))

    def execute(self, context):
        if self.axis == "RESET":
            cut.place("Y", centered=True)
        else:
            cut.place(self.axis)
        return {"FINISHED"}


class KILEIDO_OT_save_part(bpy.types.Operator):
    bl_idname = "kileido.save_part"
    bl_label = "Save to my parts"
    bl_description = ("Save the model of the footprint selected in KiCad, with the materials it has now, to My "
                      "parts. From then on every board uses it for that footprint; saving again replaces it")

    @classmethod
    def poll(cls, context):
        footprint = parts.selected()
        if footprint is None:
            cls.poll_message_set("Select one footprint in KiCad")
            return False
        keeper = parts.kept_up_by(footprint)
        if keeper:
            cls.poll_message_set(f"{keeper} keeps this part up to date with KiCad; a copy in My parts would not be")
            return False
        return True

    def execute(self, context):
        footprint = parts.selected()
        if footprint is None:
            return {"CANCELLED"}
        try:
            file = parts.save_to_my_parts(footprint)
        except (ValueError, OSError, RuntimeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Saved to My parts: {file.name}")
        return {"FINISHED"}


class KILEIDO_OT_remove_part(bpy.types.Operator):
    bl_idname = "kileido.remove_part"
    bl_label = "Remove from my parts"
    bl_description = ("Delete My parts' file for the selected footprint's name: every footprint of that name "
                      "takes the next library's part, or KiCad's model")

    @classmethod
    def poll(cls, context):
        footprint = parts.selected()
        if footprint is None or parts.in_my_parts(footprint) is None:
            cls.poll_message_set("My parts holds no part for the selected footprint")
            return False
        return True

    def invoke(self, context, event):
        file = parts.in_my_parts(parts.selected())
        return context.window_manager.invoke_confirm(self, event, title="Remove from my parts",
                                                     message=f"Delete {file.name}? This cannot be undone.",
                                                     confirm_text="Delete", icon="WARNING")

    def execute(self, context):
        footprint = parts.selected()
        if footprint is None:
            return {"CANCELLED"}
        try:
            file = parts.remove_from_my_parts(footprint)
        except (ValueError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Removed from My parts: {file.name}")
        return {"FINISHED"}


class KILEIDO_OT_part_choose(bpy.types.Operator):
    bl_idname = "kileido.part_choose"
    bl_label = "Model from"
    bl_description = "Where every footprint of this name takes its model from, on every board"
    name: StringProperty(options={"HIDDEN"})
    key: StringProperty(options={"HIDDEN"})  # a library's key, "kicad", or "" to follow the Default

    def execute(self, context):
        try:
            parts.set_choice(self.name, self.key or None)
        except OSError as error:
            self.report({"ERROR"}, f"The choice could not be saved: {error}")
            return {"CANCELLED"}
        return {"FINISHED"}


class KILEIDO_MT_part_source(bpy.types.Menu):
    bl_idname = "KILEIDO_MT_part_source"
    bl_label = "Model from"

    def draw(self, context):
        footprint = parts.selected()
        if footprint is None:
            return
        name = parts.match_name(footprint)
        picked = parts.choices().get(name, "")
        for key, label in [("", f"Default ({_default_name()})"), (parts.KICAD, "KiCad"), *parts.options(footprint)]:
            item = self.layout.operator(KILEIDO_OT_part_choose.bl_idname, text=label,
                                        icon="CHECKMARK" if key == picked else "BLANK1")
            item.name, item.key = name, key


class KILEIDO_OT_part_library_add(bpy.types.Operator, ImportHelper):
    bl_idname = "kileido.part_library_add"
    bl_label = "Add library"
    bl_description = ("Add a part library: a .blend of parts or, with no file picked, the folder shown "
                      "(one .blend per part, each named after its footprint)")
    filter_glob: StringProperty(default="*.blend", options={"HIDDEN"})

    def execute(self, context):
        path = Path(self.filepath)
        if not (path.is_dir() or (path.is_file() and path.suffix.lower() == ".blend")):
            self.report({"ERROR"}, "Pick a .blend file, or a folder of them")
            return {"CANCELLED"}
        try:
            parts.add_user_library(path)
        except OSError as error:
            self.report({"ERROR"}, f"The library list could not be saved: {error}")
            return {"CANCELLED"}
        return {"FINISHED"}


class KILEIDO_OT_part_library_remove(bpy.types.Operator):
    bl_idname = "kileido.part_library_remove"
    bl_label = "Remove library"
    bl_description = "Take this library off the list (its file stays where it is)"
    key: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        if not self.key.startswith("user:"):
            return {"CANCELLED"}
        try:
            parts.remove_user_library(self.key[5:])
        except OSError as error:
            self.report({"ERROR"}, f"The library list could not be saved: {error}")
            return {"CANCELLED"}
        return {"FINISHED"}


class KILEIDO_OT_part_default(bpy.types.Operator):
    bl_idname = "kileido.part_default"
    bl_label = "Default library"
    bl_description = ("Where footprints take their model from when their Model from does not say: KiCad, or a "
                      "library (where it has a part for the footprint; KiCad's model where it has none)")
    key: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        try:
            parts.set_default(self.key)
        except OSError as error:
            self.report({"ERROR"}, f"The default could not be saved: {error}")
            return {"CANCELLED"}
        return {"FINISHED"}


class KILEIDO_MT_part_default(bpy.types.Menu):
    bl_idname = "KILEIDO_MT_part_default"
    bl_label = "Default library"

    def draw(self, context):
        current = parts.default()
        for key, label in [(parts.KICAD, "KiCad"), *((row["key"], row["name"]) for row in parts.listing())]:
            item = self.layout.operator(KILEIDO_OT_part_default.bl_idname, text=label,
                                        icon="CHECKMARK" if key == current else "BLANK1")
            item.key = key


class KILEIDO_OT_my_parts_folder(bpy.types.Operator):
    bl_idname = "kileido.my_parts_folder"
    bl_label = "My parts folder"
    bl_description = "Choose the folder My parts are saved to and read from (one .blend per part)"
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN"})

    @classmethod
    def description(cls, context, properties):
        return f"{cls.bl_description}. Now: {parts.my_parts_folder()}"

    def invoke(self, context, event):
        self.directory = str(parts.my_parts_folder()) + "/"
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        if not self.directory:
            return {"CANCELLED"}
        try:
            parts.set_my_parts_folder(Path(self.directory))
        except OSError as error:
            self.report({"ERROR"}, f"The folder could not be saved: {error}")
            return {"CANCELLED"}
        return {"FINISHED"}


def _has_board(cls):
    """Polled on every redraw: a cheap look for a board, not studio.has_board's bounds."""
    if board.collection is None and not any(c.get("kls_view_only") is not None for c in bpy.data.collections):
        cls.poll_message_set("No board loaded")
        return False
    return True


def _view(context):
    space = context.space_data
    return space.region_3d if space is not None and space.type == "VIEW_3D" else None


class KILEIDO_OT_frame_camera(bpy.types.Operator):
    bl_idname = "kileido.frame_camera"
    bl_label = "Frame camera"
    bl_description = ("Put the camera picked in the Cameras list (none yet: the KiLeidoscope camera) where it "
                      "sees every board, parts included, from this view's direction, make it the scene camera "
                      "(F12 renders it) and look through it. It stays where it is put until pressed again")
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return _has_board(cls)

    def execute(self, context):
        view = _view(context)
        chosen = context.scene.camera
        chosen = chosen if chosen is not None and chosen.type == "CAMERA" else None
        placed = camera.frame(rotation=camera.view_rotation(view), camera=chosen)
        if placed is None:
            return {"CANCELLED"}
        if view is not None:
            view.view_perspective = "CAMERA"
        self.report({"INFO"}, f"KiLeidoscope: {placed.name} frames the board")
        return {"FINISHED"}


class KILEIDO_OT_camera_add(bpy.types.Operator):
    bl_idname = "kileido.camera_add"
    bl_label = "Add camera"
    bl_description = ("Add a camera that sees every board from this view's direction, make it the scene "
                      "camera and look through it. It stays where it is put")
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return _has_board(cls)

    def execute(self, context):
        view = _view(context)
        rotation = camera.view_rotation(view)  # before the new camera becomes the scene camera
        added = studio_setup.new_camera(context.scene)
        if camera.frame(rotation=rotation, camera=added) is None:
            studio_setup.remove_camera(context.scene, added)
            return {"CANCELLED"}
        if view is not None:
            view.view_perspective = "CAMERA"
        return {"FINISHED"}


class KILEIDO_OT_camera_remove(bpy.types.Operator):
    bl_idname = "kileido.camera_remove"
    bl_label = "Remove camera"
    bl_description = "Delete the camera picked in the Cameras list"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        chosen = context.scene.camera
        if chosen is None or chosen.type != "CAMERA":
            cls.poll_message_set("No camera picked")
            return False
        return True

    def execute(self, context):
        studio_setup.remove_camera(context.scene, context.scene.camera)
        return {"FINISHED"}


class KILEIDO_UL_cameras(bpy.types.UIList):
    """The Studio column's Cameras list: the scene's cameras by name, the scene camera picked.
    The camera icon beside each skips it in renders (the terminal render included)."""
    bl_idname = "KILEIDO_UL_cameras"

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "name", text="", emboss=False, icon="OUTLINER_OB_CAMERA")
        row.prop(item, "hide_render", text="", emboss=False)

    def filter_items(self, context, data, propname):
        objects = getattr(data, propname)
        helper = bpy.types.UI_UL_list
        if self.filter_name:
            named = helper.filter_items_by_name(self.filter_name, self.bitflag_filter_item, objects, "name",
                                                reverse=self.use_filter_invert)
        else:
            named = [self.bitflag_filter_item] * len(objects)
        flags = [flag if obj.type == "CAMERA" else 0 for flag, obj in zip(named, objects)]
        return flags, helper.sort_items_by_name(objects, "name")


def _camera_index(scene):
    """The Cameras list's row: the scene camera's place among the scene's objects."""
    chosen = scene.camera
    return scene.objects.find(chosen.name) if chosen is not None else -1


def _pick_camera(scene, index):
    """A click on a row of the Cameras list: that camera is the scene camera (F12 renders it)."""
    if 0 <= index < len(scene.objects) and scene.objects[index].type == "CAMERA":
        scene.camera = scene.objects[index]


class KILEIDO_OT_studio_save(bpy.types.Operator):
    bl_idname = "kileido.studio_save"
    bl_label = "Save with board"
    bl_description = (f"Save the cameras, light, background, solder paste and render size beside the board, in its KiCad "
                      f"project folder ({studio_setup.FILE_NAME}). The board loads them when it opens, so a "
                      f"KiCad template made from the project brings them along")

    @classmethod
    def poll(cls, context):
        if studio_setup.board_file() is None:
            cls.poll_message_set("The board has no saved KiCad file to keep them beside")
            return False
        return True

    def execute(self, context):
        try:
            path, count = studio_setup.save_with_board(context.scene)
        except (OSError, ValueError) as exc:  # ValueError: a setup that would not load again (studio_setup.write)
            self.report({"ERROR"}, f"KiLeidoscope: could not save the studio setup: {exc}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"KiLeidoscope: {count} camera{'s' if count != 1 else ''} saved to {path}")
        return {"FINISHED"}


class KILEIDO_OT_studio_export(bpy.types.Operator, ExportHelper):
    bl_idname = "kileido.studio_export"
    bl_label = "Export studio setup"
    bl_description = "Save the cameras, light, background, solder paste and render size to a file, to import on any board"

    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def invoke(self, context, event):
        self.filepath = str(studio_setup.board_file() or studio_setup.FILE_NAME)
        return super().invoke(context, event)

    def execute(self, context):
        try:
            count = studio_setup.write(self.filepath, context.scene)
        except (OSError, ValueError) as exc:  # ValueError: a setup that would not load again (studio_setup.write)
            self.report({"ERROR"}, f"KiLeidoscope: could not save the studio setup: {exc}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"KiLeidoscope: {count} camera{'s' if count != 1 else ''} saved to "
                              f"{Path(self.filepath).name}")
        return {"FINISHED"}


class KILEIDO_OT_studio_import(bpy.types.Operator, ImportHelper):
    bl_idname = "kileido.studio_import"
    bl_label = "Import studio setup"
    bl_description = ("Load cameras, light, background, solder paste and render size from a studio setup file, placed over "
                      "the board. A camera with the same name is moved; the others stay")
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def execute(self, context):
        try:
            placed = studio_setup.apply(studio_setup.read(self.filepath), context.scene)
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, f"KiLeidoscope: cannot read {Path(self.filepath).name}: {exc}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"KiLeidoscope: {len(placed)} camera{'s' if len(placed) != 1 else ''} loaded")
        return {"FINISHED"}


class KILEIDO_OT_reset_lights(bpy.types.Operator):
    bl_idname = "kileido.reset_lights"
    bl_label = "Reset lights"
    bl_description = "Fit the softboxes to the boards again, those moved by hand included"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        lighting.reset_lights()
        return {"FINISHED"}


def _menu_import(self, _context):
    self.layout.operator(KILEIDO_OT_open_arrangement.bl_idname, text="KiLeidoscope arrangement (.usda)")


def _menu_export(self, _context):
    self.layout.operator(KILEIDO_OT_save_arrangement.bl_idname, text="KiLeidoscope arrangement (.usda)")


def _viewport_mode(context):
    space = context.space_data
    return getattr(getattr(space, "shading", None), "type", "")


class KILEIDO_OT_all_layers(bpy.types.Operator):
    bl_idname = "kileido.all_layers"
    bl_label = "All layers"
    bl_description = "Show every layer, or hide them all when all are shown"

    def execute(self, context):
        rows = layers.rows()
        layers.set_all(not all(layers.shown(row) for row, _ in rows))
        return {"FINISHED"}


class KILEIDO_PT_panel(bpy.types.Panel):
    bl_label = "KiLeidoscope"
    bl_idname = "KILEIDO_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "KiLeidoscope"

    def draw_header(self, context):
        icon = _icons.get("logo") if _icons is not None else None
        if icon is not None:
            self.layout.label(text="", icon_value=icon.icon_id)
        self.layout.label(text=VERSION)

    def draw(self, context):
        """With a column open (its bookmark tab, columns.py), two: that column left, the rest right."""
        global _share
        layout = self.layout
        _share = 1.0
        column = COLUMNS.get(context.scene.kileido_column)
        if column is not None:
            split = layout.split(factor=0.5)
            left, layout = split.column(), split.column()
            _share = 0.5
            column(left, context.scene)
        self._draw_main(context, layout)
        for idname, title, section, closed in (("KILEIDO_boards", "Boards", _Boards, False),
                                               ("KILEIDO_status", "Status", _Status, False),
                                               ("KILEIDO_hotkeys", "Hotkeys", hotkeys.Section, True)):
            header, body = layout.panel(idname, default_closed=closed)
            header.label(text=title)
            if body is not None:
                section(body).draw(context)

    def _draw_main(self, context, layout):
        icon = _icons.get("logo") if _icons is not None else None
        if icon is not None:
            logo = layout.row()
            logo.alignment = "CENTER"
            logo.template_icon(icon_value=icon.icon_id, scale=LOGO_SCALE)
        self._draw_link(context, layout)
        self._draw_outline_warnings(context, layout)
        row = layout.row(align=True)
        current = _viewport_mode(context)
        for mode, label in (("MATERIAL", "Preview"), ("RENDERED", "Cycles")):
            row.operator(KILEIDO_OT_viewport.bl_idname, text=label, depress=current == mode).mode = mode
        row = layout.row(align=True)
        row.prop(context.scene, "kileido_color_mode", text="Colors")
        if context.scene.kileido_color_mode != "REALISTIC":
            row.prop(context.scene, "kileido_shaded", text="", icon="SHADING_SOLID")
        finish = board.appearance.get("copper_finish")
        if finish:
            layout.label(text="Board finish: " + ("Bare copper" if finish.casefold() == "none" else finish))
        layout.prop(context.scene, "kileido_mask_opacity", text="Solder mask opacity", slider=True)
        layout.prop(context.scene, "kileido_silk_opacity", text="Silkscreen opacity", slider=True)
        self._draw_vias(context, layout)
        for prop, label, icon in (("kileido_focus", "X-ray mode", "xray"),
                                  ("kileido_center_in_kicad", "Center KiCad on click", None),
                                  ("kileido_clip_silkscreen", "Clip silkscreen to board outline", "scissors")):
            row = layout.row(align=True)
            row.prop(context.scene, prop, text=label)
            if _icons is not None and icon in _icons:
                row.label(text="", icon_value=_icons[icon].icon_id)
        self._draw_cut(context, layout)

    def _draw_vias(self, context, layout):
        """Via protection comes from KiCad; only what KiCad does not store is set here."""
        scene = context.scene
        row = layout.row(align=True)
        row.prop(scene, "kileido_via_fill_material", text="Via fill")
        if _icons is not None and "bucket" in _icons:
            row.label(text="", icon_value=_icons["bucket"].icon_id)
        row = layout.row(align=True)
        row.prop(scene, "kileido_max_tent_mm", text="Max tent hole")
        row.prop(scene, "kileido_via_plating_um", text="Via wall")
        count = board.via_too_big
        if count:
            layout.label(text=f"{count} via{'s' if count > 1 else ''} too large to tent: shown open", icon="ERROR")

    def _draw_cut(self, context, layout):
        scene = context.scene
        box = layout.box()
        box.prop(scene, "kileido_cut", text="Cut plane")
        if not scene.kileido_cut:
            return
        row = box.row(align=True)
        for axis in ("X", "Y"):
            row.operator(KILEIDO_OT_cut_plane.bl_idname, text=axis).axis = axis
        row.operator(KILEIDO_OT_cut_plane.bl_idname, text="Reset").axis = "RESET"
        row.prop(scene, "kileido_cut_flip", text="Flip", toggle=True)
        row = box.row(align=True)
        row.prop(scene, "kileido_cut_face", text="Section face", toggle=True)
        row.prop(scene, "kileido_cut_light", text="Cut light", icon="LIGHT_AREA", toggle=True)
        if not cut.upright(scene):
            box.label(text="Turn the plane upright for a cross section", icon="INFO")

    def _draw_outline_warnings(self, context, layout):
        """KiCad's own words when a board has no usable Edge.Cuts outline, then where."""
        found = [(board.board_name, warning) for warning in packages.outline_warnings()]
        for root in packages.roots():
            index = root[packages.ROOT_TAG]
            found += [(root["kls_board_name"], warning) for warning in packages.outline_warnings(index)]
        if not found:
            return
        box = layout.box()
        box.label(text="Board outline is missing or malformed.", icon="ERROR")
        box.label(text="Run DRC in KiCad for a full analysis.", icon="BLANK1")
        named = len({name for name, _ in found}) > 1 or bool(packages.roots())
        for name, warning in found[:6]:
            detail = warning.removeprefix(packages.OUTLINE_PROBLEM).lstrip(": ")
            for line in _wrap(context, f"{name}: {detail}" if named else detail):
                box.label(text=line, icon="BLANK1")

    def _draw_link(self, context, layout):
        """A status LED: green live, amber waiting or KiCad editing, red lost, grey offline."""
        health = live.health()
        text = {"ok": "Live with KiCad",
                "off": "Not live: use Open in Blender in KiCad"}.get(health, live.status_text())
        if len(slots.loaded()) > 1:  # whose link: the picked board's, in a few words
            text = f"{_short_name(board.board_name)}: " + {"ok": "live", "off": "not live"}.get(health, text)
        layout.label(text=text, icon_value=_swatch("led", LED_COLORS[health]))
        error = live.error_text()
        if error:  # e.g. a second KiCad on Windows: say why the scene is empty
            box = layout.box()
            for index, line in enumerate(_wrap(context, error)):
                box.label(text=line, icon="ERROR" if index == 0 else "BLANK1")


_share = 1.0  # of the sidebar's width the column being drawn has (a column open: half)


WRAP_MARGIN_PX = 50  # unscaled: an icon and a box's margins
FINDINGS_MARGIN_PX = 100  # unscaled: the findings columns' details sit in boxes nested three deep, indented
WRAP_CACHE = 2_000  # wrapped texts kept: the sidebar redraws often, its texts rarely change
_wrapped = {}


def _width(context, margin=WRAP_MARGIN_PX):
    """The px a line has in the column being drawn: its share of the sidebar's current
    width less `margin` (unscaled px)."""
    scale = context.preferences.system.ui_scale or 1.0  # 0 without a window
    return max(80 * scale, (context.region.width if context.region else 300 * scale) * _share - margin * scale)


def _wrap(context, text, margin=WRAP_MARGIN_PX):
    """Lines that fit the sidebar at its current width less `margin` (unscaled px; Blender
    cuts a longer label in its middle): each line measured in the UI font (blf) at the UI
    scale, words kept whole unless one alone is too wide. Without a font to measure with,
    ~8 px per character."""
    scale = context.preferences.system.ui_scale or 1.0  # 0 without a window
    width = _width(context, margin)
    points = context.preferences.ui_styles[0].widget.points if context.preferences.ui_styles else 11
    key = (text, int(width), points, scale)
    if key not in _wrapped:
        if len(_wrapped) > WRAP_CACHE:
            _wrapped.clear()
        _wrapped[key] = _fit(text, width, points * scale)
    return _wrapped[key]


def _fit(text, width, size):
    """`text` in lines at most `width` px wide in the UI font of `size` px."""
    try:
        blf.size(0, size)

        def wide(line):
            return blf.dimensions(0, line)[0]
        wide("x")
    except Exception:  # no font loaded
        return textwrap.wrap(text, max(16, int(width / (size * 0.73))))
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}" if line else word
            if wide(candidate) <= width:
                line = candidate
                continue
            if line:
                lines.append(line)
            while wide(word) > width and len(word) > 1:  # a word wider than the line: cut it
                cut = max(1, next((n for n in range(len(word), 0, -1) if wide(word[:n]) <= width), 1))
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        lines.append(line)
    return [line for line in lines if line] or [""]


def _draw_thickness(layout, scene, copper_m):
    """The 3D heights in one box, for every board: each toggle beside the value it
    raises by (copper: the shown board's stackup)."""
    box = layout.box()
    box.label(text="Thickness (3D)")
    column = box.column(align=True)
    for toggle, label, value, value_label in (
            ("kileido_copper_3d", "Copper", None, layers.format_thickness(copper_m)),
            ("kileido_silk_3d", "Silkscreen", "kileido_silk_um", "µm"),
            ("kileido_show_solder", "Solder paste", "kileido_stencil_mm", "mm")):
        split = column.split(factor=0.5, align=True)
        split.prop(scene, toggle, text=label)
        right = split.row(align=True)
        right.active = getattr(scene, toggle)
        if value is None:  # copper comes from the stackup, not a setting
            right.alignment = "RIGHT"
            right.label(text=value_label or "stackup")
        else:
            right.prop(scene, value, text=value_label)
    reflow = column.row(align=True)  # under Solder paste: printed or reflowed
    reflow.active = scene.kileido_show_solder
    reflow.prop(scene, "kileido_solder_reflowed")


COLUMN_WRAP_MARGIN_PX = 76  # unscaled: a column's box and icon, and the UI font a little wider than measured


def _draw_wrapped(layout, text, icon="INFO", margin=WRAP_MARGIN_PX):
    for index, line in enumerate(_wrap(bpy.context, text, margin)):
        layout.label(text=line, icon=icon if index == 0 else "BLANK1")


def _draw_switched(layout, mode):
    """Say so when switching this mode on turned the other one off."""
    if _switched_off.get(mode):
        _draw_wrapped(layout, f"{_switched_off[mode]} turned off: IMS and Flex cannot be on together")


def _draw_ims(layout, scene):
    """The IMS column, for a 2-layer live board: switched on here, then the base's metal and
    finish and the epoxy; the board keeps KiCad's thickness, and the base takes what the
    epoxy and copper leave."""
    layout.label(text="IMS (metal base)")
    box = layout.box()
    ok, why = ims.eligible(board.heights)
    if not ok:  # unticked whatever the setting: it waits for the next 2-layer board
        toggle = box.row()
        toggle.enabled = False
        toggle.label(text="Enable", icon="CHECKBOX_DEHLT")
        _draw_wrapped(box, why)
        return
    box.prop(scene, boardprops.name("kileido_ims"), text="Enable")
    _draw_switched(box, "IMS")
    stack = board.ims
    if boardprops.get(scene, "kileido_ims") != (stack is not None) and _ims_source() is None:  # nothing to rebuild it from
        _draw_wrapped(box, "Connect KiCad or load the dump again to redraw the board")
    if not boardprops.get(scene, "kileido_ims"):
        return
    box.row(align=True).prop(scene, boardprops.name("kileido_ims_metal"), expand=True)
    box.prop(scene, boardprops.name("kileido_ims_finish"), text="Finish")
    box.prop(scene, boardprops.name("kileido_ims_epoxy_um"), text="Epoxy (µm)")
    if stack is None:  # the board is on its way again, with the base (_ims_update)
        if _ims_source() is not None:
            box.label(text="Rebuilding the board…", icon="TIME")
        return
    column = box.column(align=True)
    for label, metres, source in (("Base", stack.base[1] - stack.base[0], "rest"),
                                  ("Copper", board.layer_thickness.get("F.Cu"), "stackup"),
                                  ("Board", stack.thickness_m, "KiCad")):
        split = column.split(factor=0.5, align=True)
        split.label(text=label)
        right = split.row(align=True)
        right.alignment = "RIGHT"
        right.label(text=f"{layers.format_thickness(metres) or '–'} {source}")
    for warning in board.ims_warnings:
        _draw_wrapped(box, warning, "ERROR")


FLEX_HOW = "KiCad marks flex with Polyimide in the board's stackup, or Flex, Bend and Stiffener user layers"


def _draw_flex_column(layout, scene):
    """The Flex column: switched on here when the board has flex, then the flex box."""
    layout.label(text="Flex and rigid-flex")
    box = layout.box()
    if not board.flex:
        toggle = box.row()
        toggle.enabled = False
        toggle.label(text="Enable", icon="CHECKBOX_DEHLT")
        _draw_wrapped(box, "This board has no flex. " + FLEX_HOW)
        return
    box.prop(scene, boardprops.name("kileido_flex"), text="Enable")
    _draw_switched(box, "FLEX")
    if not boardprops.get(scene, "kileido_flex"):
        _draw_wrapped(box, "Enable to fold the board, see its stiffeners and coverlay, and run the flex checks")
        return
    _draw_flex(layout, scene)


def _ims_state():
    if not ims.eligible(board.heights)[0]:
        return "unavailable"
    return "on" if boardprops.get(bpy.context.scene, "kileido_ims") else "off"


def _flex_state():
    if not board.flex:
        return "unavailable"
    return "on" if boardprops.get(bpy.context.scene, "kileido_flex") else "off"


def _draw_studio(layout, scene):
    """The Studio column: how the picture looks, nothing about the board. The light and
    what reflects in the board, the background the camera sees, a camera framing the
    board, and the camera and lights shown to move by hand."""
    layout.label(text="Studio")
    box = layout.box()
    owner = studio.lighting_owner(scene)
    if owner:  # another add-on looks after the lights and world: the light settings would do nothing
        box.label(text=f"Lighting: {owner}", icon="LIGHT")
    lights = box.column()
    lights.enabled = not owner  # the camera and the overlay below stay KiLeidoscope's whoever owns the lights
    lights.label(text="Light strength")  # above the row: at the column's width the row's own label is dropped
    row = lights.row(align=True)
    row.prop(scene, "kileido_light_power", text="")
    row.prop(scene, "kileido_fill_color", text="")
    lights.prop(scene, "kileido_reflections", text="Reflections")
    lights.separator()
    lights.label(text="Background")
    lights.row(align=True).prop(scene, "kileido_background", expand=True)
    mode = scene.kileido_background
    if mode == "TRANSPARENT":
        _draw_wrapped(lights, "Renders come out without a background: save them as PNG")
    else:
        colors = lights.column(align=True)
        colors.prop(scene, "kileido_background_color", text="Color" if mode == "SOLID" else "Bottom")
        if mode == "GRADIENT":
            colors.prop(scene, "kileido_background_top", text="Top")
    box.separator()
    box.label(text="Cameras")
    # The list takes the column's whole width (a narrow column would cut the names to a letter
    # with Blender's usual add and remove buttons beside it): they sit under it instead.
    box.template_list(KILEIDO_UL_cameras.bl_idname, "", scene, "objects", scene, "kileido_camera_index", rows=3)
    row = box.row(align=True)
    row.operator(KILEIDO_OT_camera_add.bl_idname, text="Add", icon="ADD")
    row.operator(KILEIDO_OT_camera_remove.bl_idname, text="", icon="REMOVE")
    box.operator(KILEIDO_OT_frame_camera.bl_idname, icon="CAMERA_DATA")
    row = box.row(align=True)
    row.prop(scene, "kileido_show_rig", text="Show camera and lights", toggle=True, icon="LIGHT_AREA")
    reset = row.row(align=True)
    reset.enabled = bool(lighting.user_placed_lights())
    reset.operator(KILEIDO_OT_reset_lights.bl_idname, text="", icon="FILE_REFRESH")
    box.separator()
    if studio_setup.problem[0]:  # the setup beside the board did not load: say why, not only in the console
        _draw_wrapped(box, f"Not loaded: {studio_setup.problem[0]}", icon="ERROR")
    box.operator(KILEIDO_OT_studio_save.bl_idname, icon="FILE_TICK")
    row = box.row(align=True)
    row.operator(KILEIDO_OT_studio_import.bl_idname, text="Import…", icon="IMPORT")
    row.operator(KILEIDO_OT_studio_export.bl_idname, text="Export…", icon="EXPORT")


_draw_failures = {}  # library name -> its draw's last error, logged once


def _default_name():
    current = parts.default()
    return next((row["name"] for row in parts.listing() if row["key"] == current), "KiCad")


def _draw_parts(layout, scene):
    """The Parts column: parts made in Blender in place of KiCad's models (parts.py). Where
    models come from (the Default library, the libraries), the selected footprint's model,
    Transparent cases while a placed part has a case, then add-ons' libraries' own boxes."""
    layout.label(text="Parts")
    box = layout.box()
    row = box.row(align=True)
    row.label(text="Default library")
    row.menu(KILEIDO_MT_part_default.bl_idname, text=_default_name())
    status = parts.status()
    if status:
        box.label(text=status)
    box.label(text="Libraries")
    rows = box.column(align=True)
    for library in parts.listing():
        if library["kind"] == "addon":  # an add-on's library: its own box below, not a row here
            continue
        row = rows.row(align=True)
        row.label(text=library["name"] + (f" ({library['problem']})" if library["problem"] else ""),
                  icon="ERROR" if library["problem"] else "NONE")
        if library["kind"] == "my":
            row.operator(KILEIDO_OT_my_parts_folder.bl_idname, text="", icon="FILE_FOLDER", emboss=False)
        elif library["kind"] == "user":
            row.operator(KILEIDO_OT_part_library_remove.bl_idname, text="", icon="X",
                         emboss=False).key = library["key"]
    box.operator(KILEIDO_OT_part_library_add.bl_idname, text="Add library\u2026", icon="ADD")
    _draw_part_selected(layout.box())
    if parts.has_cases():  # KiCad's models have no case: nothing to fade without a library's part
        row = layout.box().row(align=True)
        row.prop(scene, "kileido_see_through", text="Transparent cases")
        amount = row.row(align=True)
        amount.active = scene.kileido_see_through
        amount.prop(scene, "kileido_see_through_amount", text="", slider=True)
    used = parts.libraries_in_use()
    for library in parts.listing():  # an add-on's library: its name, then its own switches
        if library["kind"] != "addon":
            continue
        box = layout.box()
        box.active = library["name"] in used  # greyed while none of its parts is placed
        row = box.row(align=True)
        row.label(text=library["name"] + (f" ({library['problem']})" if library["problem"] else ""),
                  icon="ERROR" if library["problem"] else "NONE")
        if library["draw"] is None:  # its switches show whatever the Default: its parts may be picked
            continue
        try:
            library["draw"](box, bpy.context)
        except Exception as error:  # a broken library must not break the panel
            box.label(text="Its switches could not be drawn", icon="ERROR")
            if _draw_failures.get(library["name"]) != str(error):
                _draw_failures[library["name"]] = str(error)
                state.log(f"part library {library['name']}: drawing its switches failed: {error}")


def _draw_part_selected(box):
    """The footprint selected in KiCad: where its model comes from (Model from overrules the
    Default library for its name), Save to my parts and Remove from my parts."""
    footprint = parts.selected() if board.loaded else None
    if footprint is None:
        _draw_wrapped(box, "Select one footprint in KiCad to see where its model comes from, and to save it",
                      margin=COLUMN_WRAP_MARGIN_PX)
    else:
        source = parts.source_of(footprint)
        box.label(text=f"{footprint.get('kls_reference') or '?'}: {parts.match_name(footprint) or 'no name'}")
        row = box.row(align=True)
        row.label(text="Model from", icon="MESH_CUBE")
        row.menu(KILEIDO_MT_part_source.bl_idname, text=source or "No model")
    row = box.row(align=True)
    row.operator(KILEIDO_OT_save_part.bl_idname, icon="FILE_TICK")
    row.operator(KILEIDO_OT_remove_part.bl_idname, text="", icon="TRASH")


def _draw_findings(tab):
    """The DRC or LLM column (findings.py), its lines wrapped to the column."""
    return lambda layout, scene: findings.draw_column(layout, scene,
                                                      lambda text: _wrap(bpy.context, text, FINDINGS_MARGIN_PX), tab)


def _column_switched():
    """Another column opened or closed: its note was for the column then open, and dynamic
    phase shows only while the High speed column is open."""
    _switched_off.clear()
    phase.refresh_visibility()


def _draw_high_speed(layout, scene):
    """The High speed column (high_speed_panel.py): dynamic phase and the pair list."""
    high_speed_panel.draw(layout, bpy.context, _wrap, _swatch, _width)


def _high_speed_state():
    return "on" if boardprops.get(bpy.context.scene, "kileido_phase_enabled") else "off"


def _draw_boards_column(layout, scene):
    """The Multi-board column, with two boards or more: the picked board (its link, source and
    size) and where it stands, the collision check with what collides and the Mated marks,
    the arrangement file, and what Open in Blender in another KiCad does. The Boards list
    itself stays in the panel: it picks the board every column works on."""
    layout.label(text="Multi-board")
    _draw_wrapped(layout, "Boards from other KiCads in one window: place them, check them, keep the arrangement",
                  margin=COLUMN_WRAP_MARGIN_PX)
    box = layout.box()
    if not _several_boards():
        _draw_wrapped(box, "One board is shown. Open in Blender in another KiCad adds its board beside it "
                           "(or Import… a board exported from one)", margin=COLUMN_WRAP_MARGIN_PX)
        return
    if board.loaded:
        _draw_board_card(box)
        _draw_place(box, scene)
    else:
        _draw_wrapped(box, "Pick a live board in the Boards list to place it", margin=COLUMN_WRAP_MARGIN_PX)
    box = layout.box()
    row = box.row(align=True)
    row.prop(scene, "kileido_collisions", text="Collision check")
    text = collisions.status() if scene.kileido_collisions else None
    if text:
        found = row.row(align=True)
        found.alignment = "RIGHT"
        found.alert = text != "No collisions"
        found.label(text=text, icon="ERROR" if found.alert else "CHECKMARK")
    if scene.kileido_collisions:
        _draw_collisions(box)
    box = layout.box()
    name = arrangement.file_name()
    box.label(text=f"Arrangement: {name}" if name else "Arrangement", icon="FILE")
    row = box.row(align=True)
    row.operator(KILEIDO_OT_save_arrangement.bl_idname, text="Save…", icon="FILE_TICK")
    row.operator(KILEIDO_OT_open_arrangement.bl_idname, text="Open…", icon="FILE_FOLDER")
    join.draw_choice(layout.box(), bpy.context)


def _draw_board_card(layout):
    """The picked board as its row in the Boards list shows it (its link, name and source),
    and its size: the subject of the place controls below."""
    line = layout.row(align=True)
    line.label(text="", icon_value=_swatch("led", LED_COLORS[live.health()]))
    line.label(text=_short_name(board.board_name))
    _hint(line, _source_hint())
    size = _board_size_text()
    if size:
        note = layout.row()
        note.active = False
        note.label(text=size, icon="BLANK1")


def _board_size_text():
    """"80 × 50 mm · 1.6 mm · 4 layers" (its outline, thickness and copper layers) for the picked
    board; "" without an outline."""
    bounds = outline_bounds()
    if bounds is None:
        return ""
    xmin, ymin, xmax, ymax = bounds
    layers = len(board.heights)
    return (f"{_mm(xmax - xmin)} × {_mm(ymax - ymin)} mm · {_mm(board.thickness_m)} mm"
            + (f" · {layers} layer{'s' if layers != 1 else ''}" if layers else ""))


def _mm(metres):
    return f"{metres * 1e3:.2f}".rstrip("0").rstrip(".")


def _draw_place(layout, scene):
    """Where the picked board stands: its centre's offset from where its KiCad coordinates put
    it, and its turn (X, then Y, then Z); Flip and Turn 90° about its centre, Reset back."""
    column = layout.column(align=True)
    column.prop(scene, "kileido_board_offset", text="Offset (mm)")
    column.prop(scene, "kileido_board_rotation", text="Rotation")
    row = layout.row(align=True)
    row.operator(KILEIDO_OT_board_turn.bl_idname, text="Flip").turn = "FLIP"
    row.operator(KILEIDO_OT_board_turn.bl_idname, text="Turn 90°").turn = "TURN"
    row.operator(KILEIDO_OT_board_turn.bl_idname, text="Reset").turn = "RESET"


def _draw_collisions(layout):
    """What collides, the worst few: parts on two boards get a Mated button (a connector in
    its mate); and the pairs marked Mated, each with an X to take the mark off."""
    hits, pairs = collisions.hits(), collisions.mated_shown()
    if not hits and not pairs:
        return
    column = layout.column(align=True)
    for hit in hits[:COLLISIONS_LISTED]:
        line = column.row(align=True)
        line.label(text=hit["text"], icon="ERROR")
        if hit["pair"] is not None:
            button = line.operator(KILEIDO_OT_mated.bl_idname, text="", icon="LINKED", emboss=False)
            button.pair, button.mated = json.dumps(hit["pair"]), True
    if len(hits) > COLLISIONS_LISTED:
        column.label(text=f"and {len(hits) - COLLISIONS_LISTED} more", icon="BLANK1")
    for pair, text in pairs:
        line = column.row(align=True)
        line.label(text=text, icon="LINKED")  # the link icon says Mated: the row keeps its width for names
        button = line.operator(KILEIDO_OT_mated.bl_idname, text="", icon="X", emboss=False)
        button.pair, button.mated = json.dumps([*pair[0], *pair[1]]), False


def _draw_wires(layout, scene):
    """The Wires column: the wires' own switch (Transparent jackets), the
    clicked pad (`_draw_clicked_pad`) and KiCad fields that give no wire (wires.field_notes);
    then every wire on the board on a line of its own, and the settings of the one chosen
    (wires.chosen: clicked in the view, or its line here) in a box (`_draw_wire`)."""
    layout.label(text="Wires")
    if board.loaded and wires.has_wires():  # the wires' own: their jackets fade, the conductors show
        box = layout.box()
        row = box.row(align=True)
        row.prop(scene, "kileido_wires_see_through", text="Transparent jackets")
        amount = row.row(align=True)
        amount.active = scene.kileido_wires_see_through
        amount.prop(scene, "kileido_wires_see_through_amount", text="", slider=True)
    _draw_clicked_pad(layout)
    for label, why in wires.field_notes() if board.loaded else ():
        box = layout.box()
        box.label(text=label, icon="ERROR")
        _draw_wrapped(box, why, icon="BLANK1", margin=COLUMN_WRAP_MARGIN_PX)
    rows = wires.listing() if board.loaded else []
    if not rows:
        _draw_wrapped(layout.box(), "No wires on this board. KiCad's wire footprints (Connector_Wire, SolderWire) "
                                    "get one in each pad", margin=COLUMN_WRAP_MARGIN_PX)
        return
    current = wires.chosen()
    chosen_key = (current.footprint_id, current.pad_id) if current is not None else None
    lines = layout.column(align=True)
    shown = None
    for label, item in rows:
        mine = (item.footprint_id, item.pad_id) == chosen_key
        alert = wires.fit_note(item) is not None or bool(wires.end_note(item) or wires.look_note(item))
        line = lines.row(align=True)
        line.alert = alert
        button = line.operator(wires.KILEIDO_OT_wire_select.bl_idname, text=label, depress=mine,
                               icon="ERROR" if alert else "NONE")
        button.footprint_id, button.pad_id = item.footprint_id, item.pad_id
        if mine:
            shown = (label, item)
    if shown is None:
        _draw_wrapped(layout.box(), "Click a wire in the view, or its line here, to change it",
                      margin=COLUMN_WRAP_MARGIN_PX)
        return
    _draw_wire(layout, scene, *shown)


def _draw_wire(layout, scene, label, item):
    """One wire's settings, in a box: Gauge, Colour (a picker beside a custom one), Cable (its
    length when cabled), Direction, Twist with (and Twists per cm while it twists), Length,
    End, Along (with Bend by hand); then, folded under More, Insulation (an AWG gauge's),
    Finish, its looks and Save look. A gauge too
    thick for its hole in red, with why (wires.fit_note); what a KiCad field sets
    (wires.field_of) as its text, not to be changed here; rows that cannot change now left
    out. An added wire's header has its X (Remove)."""
    box = layout.box()
    field = wires.field_of(item)  # (its name, the settings it fixes, the words it does not take)
    fixed = field[1] if field is not None else {}
    head = box.row(align=True)
    head.label(text=label)
    if item.added and field is None:  # a wire added to a clicked pad: it can go again
        button = head.operator(wires.KILEIDO_OT_wire_remove.bl_idname, text="", icon="X", emboss=False)
        button.footprint_id, button.pad_id = item.footprint_id, item.pad_id
    elif item.housing_key:  # a plugged housing's wire: the housing comes off, its wires with it
        button = head.operator(wires.KILEIDO_OT_wire_unplug.bl_idname, text="", icon="X", emboss=False)
        button.footprint_id = item.footprint_id
    too_thick = wires.fit_note(item)
    cabled = wires.cabled(item)
    fielded = bool(fixed)  # (what KiCad's field fixes, before Length below)
    length_why = wires.length_fixed(item)
    if length_why:  # a cable's wire whose Length places nothing now: shown, not to be changed
        fixed = {**fixed, "length_mm": round(item.length_mm, 1)}
    if wires.cable_finish(item):  # a cable's wire: its conductor's finish the cable's, shown, not to be changed
        fixed = {**fixed, "finish": wires.cable_finish(item)}
    gauge_awg = fixed.get("gauge", item.gauge) != "FOOTPRINT"
    main = [("gauge", "Gauge"), ("colour", "Colour"), ("cable", "Cable"),
            *((("cable_length_mm", "Cable length (mm)"),) if cabled else ()), ("direction", "Direction"),
            *wires.pair_rows(item), ("length_mm", "Length (mm)"), ("end", "End"), *wires.along_rows(item)]
    more = [*((("insulation", "Insulation"),) if gauge_awg and not cabled else ()), ("finish", "Finish"),
            *wires.look_rows(item)]
    if cabled:  # the cable's: its gauge, insulation and pairing; its cores end in it (no End), and
        #         run its first core's way (Direction on that one only)
        main = [row for row in main if row[0] not in ("gauge", "twist_with", "twists_per_cm", "end")
                and (row[0] != "direction" or wires.steers(item))]
    _draw_wire_rows(box.column(align=True), item, main, fixed, too_thick)
    notes = [(too_thick, "ERROR"), (wires.twist_note(item), "INFO"), (wires.look_note(item), "ERROR"),
             (wires.end_note(item), "ERROR"), (wires.cable_note(item), "INFO" if cabled else "ERROR"),
             (f"Length: {length_why}" if length_why else None, "LOCKED")]
    if field is not None:
        notes.append((f"Set by KiCad's field \u201c{field[0]}\u201d" if fielded else None, "LOCKED"))
        notes.append((f"\u201c{field[0]}\u201d: not understood: {', '.join(field[2])}" if field[2] else None,
                      "ERROR"))
    for note, icon in notes:
        if note:
            _draw_wrapped(box, note, icon=icon, margin=COLUMN_WRAP_MARGIN_PX)
    if wires.bent(item) is not None:  # Bend by hand: click the wire, Tab, move its path's points
        row = box.row(align=True)
        row.label(text="Tab to bend its path", icon="CURVE_BEZCURVE")
        button = row.operator(wires.KILEIDO_OT_wire_reset_bend.bl_idname, text="", icon="LOOP_BACK")
        button.footprint_id, button.pad_id = item.footprint_id, item.pad_id
    folded = box.row(align=True)
    folded.prop(scene, "kileido_wire_more", text="More", emboss=False,
                icon="DISCLOSURE_TRI_DOWN" if scene.kileido_wire_more else "DISCLOSURE_TRI_RIGHT")
    if scene.kileido_wire_more:
        _draw_wire_rows(box.column(align=True), item, more, fixed, too_thick)
        button = box.operator(wires.KILEIDO_OT_wire_save_look.bl_idname, icon="FILE_TICK")
        button.footprint_id, button.pad_id = item.footprint_id, item.pad_id


def _draw_wire_rows(column, item, rows, fixed, too_thick):
    """`rows` ((setting, label)) of a wire's settings, one a line; Twists per cm greyed while
    the pair does not twist (wires.twisted)."""
    for name, text in rows:
        line = column.split(factor=0.4, align=True)
        line.active = name != "twists_per_cm" or wires.twisted(item)
        line.alert = name == "gauge" and too_thick is not None
        line.label(text=text)
        colour = fixed.get("colour", item.colour)
        if name in fixed:  # KiCad's field sets it
            shown = wires.field_text(name, fixed[name])
            if name == "colour" and colour == "CUSTOM":
                shown += " " + wires.field_text("custom_colour", fixed["custom_colour"])
            line.label(text=shown, icon="LOCKED")
            continue
        custom = name == "colour" and colour == "CUSTOM"
        line = line.row(align=True) if custom else line
        line.prop(item, name, text="")
        if custom:
            line.prop(item, "custom_colour", text="")


def _draw_clicked_pad(layout):
    """The Wires column's first box: the pad last clicked on this board, with Add a wire, or
    why it takes none (wires.offer); before a click, how to add one. A clicked part a wire
    library's housing plugs onto: Plug in, or the housing plugged on (`_draw_plug`)."""
    offer = wires.plug_offer() if board.loaded else None
    if offer is not None:
        _draw_plug(layout, *offer)
        return
    found = wires.clicked() if board.loaded else None
    box = layout.box()
    if found is None:
        _draw_wrapped(box, "Click an empty plated pad (a DNP part's, or one without a part) to add a wire to it",
                      margin=COLUMN_WRAP_MARGIN_PX)
        return
    label, footprint_id, pad_id, why = found
    box.label(text=f"Clicked: {label}")
    if why:
        _draw_wrapped(box, why, margin=COLUMN_WRAP_MARGIN_PX)
        return
    button = box.operator(wires.KILEIDO_OT_wire_add.bl_idname, text="Add a wire", icon="ADD")
    button.footprint_id, button.pad_id = footprint_id, pad_id


def _draw_plug(layout, reference, footprint_id, offers, held):
    """A clicked part's housings (wires.plug_offer): the one plugged on, with its X (Unplug),
    or each that mates with it, to plug in."""
    box = layout.box()
    if held:
        name = held.partition(wire_libraries.SEPARATOR)[2]
        row = box.row(align=True)
        row.label(text=f"{reference}: {name}", icon="PLUGIN")
        button = row.operator(wires.KILEIDO_OT_wire_unplug.bl_idname, text="", icon="X", emboss=False)
        button.footprint_id = footprint_id
        if all(key != held for key, _name, _library in offers):
            _draw_wrapped(box, f"\u201c{name}\u201d is not installed: no wires", icon="ERROR",
                          margin=COLUMN_WRAP_MARGIN_PX)
        return
    box.label(text=f"Plug onto {reference}:")
    for key, name, library in offers:
        button = box.operator(wires.KILEIDO_OT_wire_plug.bl_idname, text=f"{name} \u00b7 {library}", icon="PLUGIN")
        button.footprint_id, button.key = footprint_id, key


def _boards_state():
    """The Boards tab: lit with two boards or more, greyed with one."""
    return "on" if _several_boards() else "unavailable"


COLUMNS = {"STUDIO": _draw_studio, "BOARDS": _draw_boards_column, "IMS": _draw_ims, "FLEX": _draw_flex_column,
           "DRC": _draw_findings("DRC"), "LLM": _draw_findings("LLM"),
           "HIGH_SPEED": _draw_high_speed, "PARTS": _draw_parts,
           "WIRES": _draw_wires}  # columns.TABS keys -> what the column draws
columns.STATES.update(BOARDS=_boards_state, IMS=_ims_state, FLEX=_flex_state,
                      PARTS=lambda: "on" if board.swapped else "off",
                      WIRES=lambda: "on" if wires.has_wires() else "off",
                      DRC=lambda: findings.tab_state("DRC"), LLM=lambda: findings.tab_state("LLM"),
                      HIGH_SPEED=_high_speed_state)


def _draw_flex(layout, scene):
    """Flex mode, for a board with Polyimide in its stackup or Flex/Bend/Stiffener layers: the
    flex stack, coverlay, bends and stiffeners as KiCad says them (nothing here overrides
    KiCad: each has a button copying its text, to paste in KiCad), and the bridge's checks.
    A check with items selects them in KiCad."""
    found = board.flex
    if not found:
        return
    box = layout.box()
    title = box.split(factor=0.45)
    title.label(text="Use")
    title.row(align=True).prop(scene, boardprops.name("kileido_flex_use"), expand=True)
    use = boardprops.get(scene, "kileido_flex_use").lower()
    total, need = found["total_nm"] * 1e-9, found["limits"][use]
    column = box.column(align=True)
    for label, value in (("Flex layers", " + ".join(found["layers"]) or "–"),
                         ("Flex + coverlay", f"{found['total_nm'] / 1000:.0f} µm")):  # in µm, as the checks say it
        right = _value_row(column, label)
        right.label(text=value)
    _coverlay_row(column, found.get("coverlay", "AMBER"))
    for index, bend in enumerate(found["bends"]):
        if bend.get("kind") == "twist":
            right = _value_row(column, f"Twist {index + 1}  {bend['angle_deg']:g}°")
            right.label(text=f"over {bend['length_nm'] / 1e6:g} mm")
            _copy_button(right, bend["note"], f"beside twist {index + 1} on the Bend layer")
            continue
        ratio = bend["radius_nm"] * 1e-9 / total  # a cone's: at its narrow end
        radius = f"R{bend['radius_nm'] / 1e6:g}"
        if bend.get("kind") == "cone":
            radius += f"–{bend['radius_max_nm'] / 1e6:.3g}"
        name = "Wrap" if bend.get("closed") else bend.get("kind", "bend").capitalize()
        if bend.get("kind") == "dome":
            said = f"{radius}, {len(bend.get('fingers', ()))} fingers"
        else:
            said = f"{bend['angle_deg']:g}° {radius}"
        right = _value_row(column, f"{name} {index + 1}  {said}")
        right.label(text=f"{ratio:.1f}×", icon="CHECKMARK" if need is not None and ratio >= need else "ERROR")
        _copy_button(right, bend["note"], f"beside {name.lower()} {index + 1} on the Bend layer")
    if any(bend.get("kind", "bend") == "bend" for bend in found["bends"]):
        column.label(text=f"{use.capitalize()} flex needs {need}× or more" if need is not None
                     else "Dynamic flex: 1 or 2 copper layers only")
    _draw_stiffeners(box, found.get("stiffeners", ()))
    if fold.failed():
        _draw_wrapped(box, fold.failed(), icon="ERROR")
    elif fold.foldable():
        box.prop(scene, boardprops.name("kileido_fold"), text="Fold", slider=True)
        _draw_steps(box, scene)
        _draw_animation(box, scene)
    lines = [(problem["message"], (), "INFO" if problem.get("level") == "note" else "ERROR", "")
             for problem in found["problems"]]
    lines += [(message, (), "ERROR", _fold_group(message)) for message in board.fold_findings]
    lines += [(finding["message"], tuple(finding["items"]), "ERROR", finding.get("group", ""))
              for finding in found["findings"] if finding["use"] in ("", use)]
    if not lines:
        box.label(text="No flex problems found", icon="CHECKMARK")
        return
    box.label(text=f"Flex checks: {len(lines)} found")
    clickable = live.connected()  # a check with items selects them in KiCad
    groups = {}
    for line in lines:  # one kind of check together, in the order they come
        groups.setdefault(line[3] or line[0], []).append(line)
    opened = set(scene.kileido_flex_open.split("\n"))
    for name, members in groups.items():
        if len(members) == 1:
            _draw_check(box, *members[0][:3], clickable)
            continue
        shown = name in opened
        operator = box.operator(KILEIDO_OT_flex_group.bl_idname, text=f"{name} ({len(members)})", emboss=False,
                                icon="DISCLOSURE_TRI_DOWN" if shown else "DISCLOSURE_TRI_RIGHT")
        operator.group = name
        if shown:
            indent = box.split(factor=0.06)
            indent.label(text="")
            column = indent.column()
            for message, items, icon, _ in members:
                _draw_check(column, message, items, icon, clickable)


_FINGERS = re.compile(r"^(Step \d+|Folded): (\w+ \d+) \(finger \d+\) runs into \2 \(finger \d+\)$")


def _fold_group(message):
    """A collision's kind, for the checks list: a dome's fingers hitting each other are one."""
    found = _FINGERS.match(message)
    return f"{found.group(1)}: {found.group(2)}'s fingers run into each other" if found else ""


def _draw_check(layout, message, items, icon, clickable):
    """One check: its message wrapped, selecting its items in KiCad when live."""
    wrapped = _wrap(bpy.context, message)
    if items and clickable:
        operator = layout.operator(KILEIDO_OT_flex_show.bl_idname, text=wrapped[0], icon=icon, emboss=False)
        operator.ids = " ".join(items)  # KiCad ids: no spaces
    else:
        layout.label(text=wrapped[0], icon=icon)
    for line in wrapped[1:]:
        layout.label(text=line, icon="BLANK1")


class KILEIDO_OT_flex_group(bpy.types.Operator):
    bl_idname = "kileido.flex_group"
    bl_label = "Show or hide"
    bl_description = "Show or hide the checks of this kind"
    bl_options = {"INTERNAL"}

    group: StringProperty()

    def execute(self, context):
        opened = set(filter(None, context.scene.kileido_flex_open.split("\n")))
        opened ^= {self.group}
        context.scene.kileido_flex_open = "\n".join(sorted(opened))
        return {"FINISHED"}


def _draw_steps(box, scene):
    """The folding sequence, one row per step (with two or more): what folds in it, where
    the Fold slider is (done, folding, to come), and a button folding to its end."""
    plan = fold._plan()
    sequence = fold.foldmath.steps(plan) if plan is not None else []
    if len(sequence) < 2:
        return
    progress = boardprops.get(scene, "kileido_fold")
    column = box.column(align=True)
    for count, (number, members) in enumerate(sequence, start=1):
        start, end = (count - 1) / len(sequence), count / len(sequence)
        icon = "CHECKMARK" if progress >= end - 1e-6 else ("PLAY" if progress > start + 1e-6 else "BLANK1")
        names = ", ".join(dict.fromkeys(fold.foldmath.handle_name(plan, plan.bends[k].handle) for k in members))
        row = column.row(align=True)
        row.alignment = "LEFT"  # as the rows above it read
        operator = row.operator(KILEIDO_OT_fold_step.bl_idname, text=f"Step {number}: {names}", icon=icon,
                                emboss=False)
        operator.progress = end


def _draw_animation(box, scene):
    """Key the fold on the timeline for rendering, or go back to live folding."""
    row = box.row(align=True)
    row.prop(scene, boardprops.name("kileido_fold_frames"), text="Frames")
    row.prop(scene, boardprops.name("kileido_fold_fps"), text="fps")
    row = box.row(align=True)
    keyed = fold.keyed()
    row.operator(KILEIDO_OT_fold_animation.bl_idname, text="Re-key fold animation" if keyed else "Key fold animation",
                 icon="KEYFRAME_HLT" if keyed else "KEYFRAME").action = "KEY"
    if keyed:
        row.operator(KILEIDO_OT_fold_animation.bl_idname, text="", icon="X").action = "CLEAR"
        box.label(text="Keyed: the Fold slider moves along the timeline", icon="INFO")


class KILEIDO_OT_fold_animation(bpy.types.Operator):
    bl_idname = "kileido.fold_animation"
    bl_label = "Fold animation"
    bl_description = ("Key the fold on the timeline for rendering: flat at frame 1, folded at the last frame, "
                      "the steps one after another. Key it again after an edit in KiCad")

    action: EnumProperty(items=(("KEY", "Key", "Key the fold on the timeline"),
                                ("CLEAR", "Clear", "Remove the keys: back to live folding")))

    @classmethod
    def description(cls, context, properties):
        if properties.action == "CLEAR":
            return "Remove the fold's keys: back to live folding with the Fold slider"
        return cls.bl_description

    def execute(self, context):
        if self.action == "CLEAR":
            fold.clear_animation()
            return {"FINISHED"}
        scene = context.scene
        frames, fps = boardprops.get(scene, "kileido_fold_frames"), boardprops.get(scene, "kileido_fold_fps")
        if not fold.key_animation(frames, fps):
            self.report({"WARNING"}, fold.failed() or "Nothing to fold: no bends on this board")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Fold keyed over frames 1-{frames} at {fps} fps")
        return {"FINISHED"}


class KILEIDO_OT_fold_step(bpy.types.Operator):
    bl_idname = "kileido.fold_step"
    bl_label = "Fold to this step"
    bl_description = "Fold the flex up to the end of this step of the folding sequence"

    progress: FloatProperty()

    def execute(self, context):
        boardprops.put(context.scene, "kileido_fold", self.progress)
        return {"FINISHED"}


def _value_row(column, label):
    """A label on the left; returns the right-aligned row for its value."""
    split = column.split(factor=0.55, align=True)
    split.label(text=label)
    right = split.row(align=True)
    right.alignment = "RIGHT"
    return right


def _copy_button(row, text, where):
    operator = row.operator(KILEIDO_OT_copy_note.bl_idname, text="", icon="COPYDOWN", emboss=False)
    operator.text, operator.where = text, where


COVERLAY_NAMES = {"AMBER": "Amber", "BLACK": "Black", "WHITE": "White"}


def _coverlay_row(column, colour):
    """The coverlay's colour from KiCad (a "Coverlay black" text on the Flex layer; amber
    without one), with a menu copying the texts that set each colour."""
    right = _value_row(column, "Coverlay")
    right.label(text=COVERLAY_NAMES.get(colour, colour))
    right.menu(KILEIDO_MT_coverlay_texts.bl_idname, text="", icon="COPYDOWN")


class KILEIDO_MT_coverlay_texts(bpy.types.Menu):
    bl_idname = "KILEIDO_MT_coverlay_texts"
    bl_label = "Copy a coverlay text, to paste on the Flex layer in KiCad"

    def draw(self, context):
        for name in COVERLAY_NAMES.values():
            operator = self.layout.operator(KILEIDO_OT_copy_note.bl_idname, text=f"Coverlay {name.lower()}")
            operator.text, operator.where = f"Coverlay {name.lower()}", "on the Flex layer"


def _draw_stiffeners(box, stiffeners):
    """Each stiffener as its KiCad text says (the only source: nothing here overrides it); a
    material KiLeidoscope does not know says what it is drawn as instead."""
    clickable = live.connected()
    for index, stiffener in enumerate(stiffeners):
        row = box.row(align=True)
        text = f"Stiffener {index + 1}"
        if clickable:
            operator = row.operator(KILEIDO_OT_flex_show.bl_idname, text=text, icon="MOD_SOLIDIFY", emboss=False)
            operator.ids = stiffener["id"]
        else:
            row.label(text=text, icon="MOD_SOLIDIFY")
        _copy_button(row, stiffener["note"], f"in or beside stiffener {index + 1} on the Stiffener layer")
        for line in _wrap(bpy.context, stiffener["note"]):  # its own line: a long material reads in full
            box.label(text=line, icon="BLANK1")
        look, known = fold.foldmath.stiffener_look(stiffener.get("material") or "")
        if not known:
            note = (f'"{stiffener.get("material")}" is not a material KiLeidoscope knows: shown as '
                    f'{fold.foldmath.STIFFENER_LOOKS[look]}')
            for number, line in enumerate(_wrap(bpy.context, note)):
                box.label(text=line, icon="INFO" if number == 0 else "BLANK1")


class KILEIDO_OT_copy_note(bpy.types.Operator):
    bl_idname = "kileido.copy_note"
    bl_label = "Copy text for KiCad"

    text: StringProperty()
    where: StringProperty()

    @classmethod
    def description(cls, context, properties):
        return f'Copy "{properties.text}", to paste as a text {properties.where} in KiCad'

    def execute(self, context):
        context.window_manager.clipboard = self.text
        self.report({"INFO"}, f'Copied "{self.text}": paste it as a text {self.where} in KiCad')
        return {"FINISHED"}


class KILEIDO_OT_flex_show(bpy.types.Operator):
    bl_idname = "kileido.flex_show"
    bl_label = "Show in KiCad"
    bl_description = "Select these items in KiCad (and centre KiCad on them)"

    ids: StringProperty()

    @classmethod
    def poll(cls, context):
        if not live.connected():
            cls.poll_message_set("Not live with KiCad")
            return False
        return True

    def execute(self, context):
        live.request_select(self.ids.split(), False, context.scene.kileido_center_in_kicad)
        return {"FINISHED"}


def _layers_board(scene):
    """The board the Layers list shows: None for the picked live board, "ALL" for every
    board, else a view-only index."""
    value = getattr(scene, "kileido_layers_board", "LIVE")
    if value == "ALL" and _several_boards():
        return "ALL"
    if value in ("", "LIVE", "ALL") or value[:1] in ("S", "W") or packages.collection_of(int(value)) is None:
        return None
    return int(value)


def _several_boards():
    """More than one board shown (live ones and view-only ones), or waited for by an opened
    arrangement."""
    return len(slots.loaded()) + len(packages.roots()) + len(arrangement.waiting_entries()) > 1


def _live_row(slot):
    """The Boards list's value for live board `slot`."""
    return f"S{slot}"


def _pick_board(scene, slot):
    """Pick live board `slot` (slots.pick); the Boards list follows when it shows a live board."""
    slots.pick(slot)
    value = getattr(scene, "kileido_layers_board", "LIVE")
    if (value in ("", "LIVE") or value.startswith("S")) and value != _live_row(slot) and len(slots.loaded()) > 1:
        scene.kileido_layers_board = _live_row(slot)


_board_items = []  # Blender needs the enum item strings kept alive


def _layers_board_items(_scene, _context):
    _board_items[:] = [("ALL", "All boards", "Every board's layers together; an eye switches that layer on all")]
    _board_items.append(("LIVE", board.board_name or "Live board", "The board that follows KiCad"))
    _board_items.extend((_live_row(slot), boards[slot].board_name or "Live board", "A board that follows its KiCad")
                        for slot in slots.loaded())
    _board_items.extend((str(root[packages.ROOT_TAG]), f"{root['kls_board_name']} (view-only)", "An imported board")
                        for root in packages.roots())
    return _board_items


class KILEIDO_OT_view_only_row(bpy.types.Operator):
    bl_idname = "kileido.view_only_row"
    bl_label = "Layer"
    bl_description = "Show or hide this layer of the view-only board (no row: all its layers)"

    index: IntProperty()
    row: StringProperty()

    def execute(self, context):
        recorded = packages.layer_list(self.index) or {"sections": []}
        rows = {entry["row"] for section in recorded["sections"] for entry in section["entries"]}
        if self.row:
            packages.set_row_visible(self.index, self.row, not packages.row_shown(self.index, self.row))
        else:
            everything = all(packages.row_shown(self.index, row) for row in rows)
            for row in rows:
                packages.set_row_visible(self.index, row, not everything)
        return {"FINISHED"}


class KILEIDO_board_row(bpy.types.PropertyGroup):
    """A row of the Boards list: "ALL", a live board's "S<slot>" or a view-only board's index,
    and its label."""
    value: StringProperty()
    label: StringProperty()


def _board_rows_wanted():
    """(value, label) per row of the Boards list, as the boards are now: every board, then
    the live boards in slot order, then the view-only ones."""
    rows = [("ALL", "All boards")]
    rows.extend((_live_row(slot), boards[slot].board_name or "Live board") for slot in slots.loaded())
    rows.extend((str(root[packages.ROOT_TAG]), root["kls_board_name"]) for root in packages.roots())
    rows.extend((f"W{index}", entry["name"] or Path(entry["path"]).name)
                for index, entry in enumerate(arrangement.waiting_entries()))
    return rows


def _chosen_wanted(scene):
    """The Boards list's value the picked board needs while the list shows a live board."""
    value = getattr(scene, "kileido_layers_board", "LIVE")
    if value in ("", "LIVE") or (value.startswith("S") and value != _live_row(state.picked())):
        return _live_row(state.picked()) if boards[state.picked()].loaded else value
    return value


_rows_sync_pending = False


def _sync_board_rows():
    """Rebuild the Boards list's rows (a timer: a panel cannot write scene properties while
    drawing) and point its highlight at the chosen board; redraw the 3D Views."""
    global _rows_sync_pending
    _rows_sync_pending = False
    scene = bpy.context.scene
    wanted = _board_rows_wanted()
    rows = scene.kileido_board_rows
    if [(row.value, row.label) for row in rows] != wanted:
        rows.clear()
        for value, label in wanted:
            row = rows.add()
            row.value, row.label = value, label
    chosen = _chosen_wanted(scene)
    if chosen != getattr(scene, "kileido_layers_board", "LIVE"):
        scene.kileido_layers_board = chosen
    _layers_board_changed(scene, None)
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _board_row_chosen(scene, _context):
    """The Boards list's highlight moved (a click on a row): show that board's layers; a live
    board is picked (its tools, its position, its buttons)."""
    rows = scene.kileido_board_rows
    if 0 <= scene.kileido_board_row < len(rows):
        value = rows[scene.kileido_board_row].value
        if value.startswith("W"):  # a board on its way: nothing to show yet, the highlight goes back
            _layers_board_changed(scene, None)
            return
        if value.startswith("S"):
            slots.pick(int(value[1:]))
        if scene.kileido_layers_board != value:
            scene.kileido_layers_board = value


def _layers_board_changed(scene, _context):
    """The chosen board changed (a click, a test, a removed board): move the highlight."""
    value = getattr(scene, "kileido_layers_board", "LIVE")
    for index, row in enumerate(scene.kileido_board_rows):
        if row.value == value and scene.kileido_board_row != index:
            scene.kileido_board_row = index


def _hint(line, text):
    """A dim note at the right end of a row."""
    hint = line.row(align=True)
    hint.alignment = "RIGHT"
    hint.active = False
    hint.label(text=text)


def _live_board_cells(line):
    """The live board's icon, name and source: the assembly variant selected in
    KiCad, else "live", or "dump"; offline with a file, Open in KiCad."""
    line.label(text="", icon="LINKED" if live.connected() else "FILE")
    line.label(text=board.board_name)
    _hint(line, _source_hint())
    if live.health() in ("off", "down") and board.board_path:
        line.operator(KILEIDO_OT_open_in_kicad.bl_idname, text="", emboss=False, icon="WINDOW").slot = board.slot


def _short_name(board_name):
    """A board's name for a narrow row: without ".kicad_pcb"."""
    return board_name.removesuffix(".kicad_pcb")


def _source_hint():
    """The board's source as a row's hint: the assembly variant selected in KiCad, else
    "live", or "dump"."""
    variant = (board.export or {}).get("variant", "")
    return (variant or "live") if live.connected() else "saved" if board.saved_copy else "dump"


class KILEIDO_UL_boards(bpy.types.UIList):
    """The Boards list: a row per board in columns (select arrow, eye or icon, name, hint,
    remove), "All boards" first. A click on a row shows that board's layers below."""
    bl_idname = "KILEIDO_UL_boards"

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        line = layout.row(align=True)
        if item.value == "ALL":
            line.label(text="", icon="BLANK1")
            line.label(text="", icon="OUTLINER_COLLECTION")
            line.label(text=item.label)
            return
        if item.value.startswith("S"):
            slot = int(item.value[1:])
            shown = not slots.hidden(slot)
            arrow = line.row(align=True)
            arrow.enabled = shown  # select needs it visible
            arrow.operator(KILEIDO_OT_select_live_board.bl_idname, text="", emboss=False,
                           icon="RESTRICT_SELECT_OFF").slot = slot
            toggle = line.operator(KILEIDO_OT_live_board.bl_idname, text="", emboss=False,
                                   icon="HIDE_OFF" if shown else "HIDE_ON")
            toggle.slot, toggle.action = slot, "TOGGLE"
            with using(slot):
                health = live.health()
                line.label(text="", icon_value=_swatch("led", LED_COLORS[health]))
                name = line.row(align=True)
                name.active = shown
                name.label(text=_short_name(item.label))
                _hint(line, _source_hint())
                if health in ("off", "down") and board.board_path:  # offline: KiCad brings it back live
                    line.operator(KILEIDO_OT_open_in_kicad.bl_idname, text="", emboss=False,
                                  icon="WINDOW").slot = slot
            drop = line.operator(KILEIDO_OT_live_board.bl_idname, text="", emboss=False, icon="X")
            drop.slot, drop.action = slot, "REMOVE"
            return
        if item.value.startswith("W"):  # an opened arrangement waits for it
            entries = arrangement.waiting_entries()
            entry = entries[int(item.value[1:])] if int(item.value[1:]) < len(entries) else None
            if entry is None:
                return
            line.label(text="", icon="BLANK1")
            line.label(text="", icon="BLANK1")
            line.label(text="", icon_value=_swatch("led", LED_COLORS["off"]))
            name = line.row(align=True)
            name.active = False
            name.label(text=_short_name(item.label))
            _hint(line, "waiting")
            opening = line.row(align=True)
            opening.enabled = bool(entry["path"])
            button = opening.operator(KILEIDO_OT_open_in_kicad.bl_idname, text="", emboss=False, icon="WINDOW")
            button.path = entry["path"]
            drop = line.operator(KILEIDO_OT_forget_waiting.bl_idname, text="", emboss=False, icon="X")
            drop.path, drop.name = entry["path"], entry["name"]
            return
        board_index = int(item.value)
        collection = packages.collection_of(board_index)
        shown = collection is not None and not collection.hide_viewport
        arrow = line.row(align=True)
        arrow.enabled = shown  # select needs its objects visible
        arrow.operator(KILEIDO_OT_select_board.bl_idname, text="", emboss=False,
                       icon="RESTRICT_SELECT_OFF").index = board_index
        toggle = line.operator(KILEIDO_OT_view_only_board.bl_idname, text="", emboss=False,
                               icon="HIDE_OFF" if shown else "HIDE_ON")
        toggle.index, toggle.action = board_index, "TOGGLE"
        name = line.row(align=True)
        name.active = shown
        name.label(text=item.label)
        _hint(line, "view-only")
        drop = line.operator(KILEIDO_OT_view_only_board.bl_idname, text="", emboss=False, icon="X")
        drop.index, drop.action = board_index, "REMOVE"

    def draw_filter(self, context, layout):
        pass  # a few rows: nothing to filter or sort


class KILEIDO_OT_open_in_kicad(bpy.types.Operator):
    bl_idname = "kileido.open_in_kicad"
    bl_label = "Open in KiCad"
    bl_description = ("Open this board in KiCad's PCB editor; Open in Blender there brings it back live here, "
                      "where it stands. Open in a KiCad already: click Open in Blender there")

    # A row's button sets one of these; SKIP_SAVE: Blender fills the other from the last click otherwise
    slot: IntProperty(default=0, options={"SKIP_SAVE"})  # a board shown offline, else
    path: StringProperty(options={"SKIP_SAVE"})  # a board an opened arrangement waits for

    def execute(self, context):
        path, export = self.path, None
        if self.slot:
            path, export = boards[self.slot].board_path, boards[self.slot].export
        leftover = bool(kicad_app.open_in_kicad(path))  # a lock, and open_board finds it left over
        try:
            kicad_app.open_board(path, export)
        except kicad_app.AlreadyOpen as exc:
            self.report({"INFO"}, f"KiLeidoscope: {exc}")
            return {"FINISHED"}
        except (FileNotFoundError, OSError) as exc:
            self.report({"ERROR"}, f"KiLeidoscope: cannot open it in KiCad: {exc}")
            return {"CANCELLED"}
        asks = "; KiCad may ask about its lock, left by a KiCad that closed abruptly: open it anyway" if leftover else ""
        self.report({"INFO"}, f"KiLeidoscope: opening {Path(path).name} in KiCad{asks}; then use Open in Blender there")
        return {"FINISHED"}


class KILEIDO_OT_forget_waiting(bpy.types.Operator):
    bl_idname = "kileido.forget_waiting"
    bl_label = "Stop waiting"
    bl_description = "Stop waiting for this board of the opened arrangement (the file keeps it)"

    path: StringProperty()
    name: StringProperty()

    def execute(self, context):
        arrangement.forget(self.path, self.name)
        return {"FINISHED"}


class KILEIDO_OT_mated(bpy.types.Operator):
    bl_idname = "kileido.mated"
    bl_label = "Mated"
    bl_description = ("Mated: these two parts are plugged into each other (a connector and its mate), so they "
                      "and each one in the other's board are no collision. Kept in the file and the arrangement")
    bl_options = {"REGISTER", "UNDO"}

    pair: StringProperty()  # [board, reference, board, reference] (collisions.board_key)
    mated: BoolProperty(default=True)

    @classmethod
    def description(cls, context, properties):
        return cls.bl_description if properties.mated else "Take the Mated mark off: check these two parts again"

    def execute(self, context):
        collisions.set_mated(*json.loads(self.pair), self.mated)
        collisions.run()
        return {"FINISHED"}


class KILEIDO_OT_live_board(bpy.types.Operator):
    bl_idname = "kileido.live_board"
    bl_label = "Live board"
    bl_description = ("Show or hide this board, or remove it: its link to KiCad closes (Open in Blender there "
                      "brings it back)")

    slot: IntProperty()
    action: EnumProperty(items=(("TOGGLE", "Show or hide", ""), ("REMOVE", "Remove", "")))

    def invoke(self, context, event):
        if self.action == "REMOVE":
            return context.window_manager.invoke_confirm(self, event, title=f"Remove {boards[self.slot].board_name}?",
                                                         message="Its link to KiCad closes", confirm_text="Remove")
        return self.execute(context)

    def execute(self, context):
        if self.action == "REMOVE":
            slots.remove(self.slot)
        else:
            slots.set_hidden(self.slot, not slots.hidden(self.slot))
        collisions.schedule()
        return {"FINISHED"}


class KILEIDO_OT_board_turn(bpy.types.Operator):
    bl_idname = "kileido.board_turn"
    bl_label = "Turn board"
    bl_description = "Turn the picked board about its centre, or put it back where its KiCad coordinates put it"
    bl_options = {"REGISTER", "UNDO"}

    turn: EnumProperty(items=(("FLIP", "Flip", "Turn the board over: 180° about X through its centre"),
                              ("TURN", "Turn 90°", "Turn the board 90° about Z through its centre"),
                              ("RESET", "Reset", "Put the board back where its KiCad coordinates put it, unturned")))

    @classmethod
    def description(cls, context, properties):
        return cls.bl_rna.properties["turn"].enum_items[properties.turn].description

    def execute(self, context):
        if not board.loaded:
            return {"CANCELLED"}
        if self.turn == "RESET":
            poses.set_shown(offset=(0.0, 0.0, 0.0), angles=(0.0, 0.0, 0.0))
        else:
            poses.turn(*((0, math.pi) if self.turn == "FLIP" else (2, math.pi / 2)))
        collisions.schedule()
        return {"FINISHED"}


class KILEIDO_OT_select_live_board(bpy.types.Operator):
    bl_idname = "kileido.select_live_board"
    bl_label = "Select board"
    bl_description = ("Select this board to move (G) or turn (R) it; its Position numbers follow. "
                      "What is on it still follows KiCad")
    bl_options = {"REGISTER", "UNDO"}

    slot: IntProperty()

    def execute(self, context):
        _pick_board(context.scene, self.slot)
        root = poses.root()
        if root is None or slots.hidden(self.slot):
            self.report({"WARNING"}, "KiLeidoscope: show the board first")
            return {"CANCELLED"}
        view_layer = context.view_layer
        for obj in tuple(view_layer.objects.selected):
            obj.select_set(False)
        root.select_set(True)
        view_layer.objects.active = root
        self.report({"INFO"}, f"KiLeidoscope: {_short_name(board.board_name)} selected (G moves it, R turns it)")
        return {"FINISHED"}


class KILEIDO_OT_select_board(bpy.types.Operator):
    bl_idname = "kileido.select_board"
    bl_label = "Select board"
    bl_description = "Select this view-only board to move (G), rotate (R) or scale (S) it"
    bl_options = {"REGISTER", "UNDO"}

    index: IntProperty()

    def execute(self, context):
        if not packages.select(self.index):
            self.report({"WARNING"}, "KiLeidoscope: show the board first")
            return {"CANCELLED"}
        return {"FINISHED"}


class KILEIDO_OT_all_boards_row(bpy.types.Operator):
    bl_idname = "kileido.all_boards_row"
    bl_label = "Layer on all boards"
    bl_description = "Show or hide this layer on every board that has it (no row: all layers)"

    row: StringProperty()

    def execute(self, context):
        rows = [row for _, entries in packages.all_boards_sections() for row, *_ in entries]
        chosen = [self.row] if self.row else rows
        visible = not all(packages.shown_everywhere(row) for row in chosen)
        for row in chosen:
            packages.set_row_everywhere(row, visible)
        return {"FINISHED"}


class _Boards:
    """The Boards section: the live board (it follows KiCad) and the view-only boards
    beside it; then one board's layers top to bottom, an eye each, like KiCad's layer
    list: the live board's (layers.rows), a view-only board's as exported
    (layers.recorded), or all."""

    def __init__(self, layout):
        self.layout = layout

    def draw(self, context):
        scene = context.scene
        join.draw(self.layout, context, _several_boards())  # a board from another KiCad asking to join
        self._draw_boards(context)
        index = _layers_board(scene)
        if packages.roots():
            self.layout.separator()
        if index == "ALL":
            self._draw_all_boards(scene)
        elif index is None:
            self._draw_live(scene)
        else:
            self._draw_view_only(index)

    def _draw_boards(self, context):
        """One live board: its name. With more boards: the Boards list (KILEIDO_UL_boards),
        its rows refreshed by a timer when the boards changed; the Boards column places
        them, checks them and keeps the arrangement. Then the picked board's export and an
        import."""
        global _rows_sync_pending
        layout = self.layout
        scene = context.scene
        if not _several_boards():
            if board.collection is not None:
                _live_board_cells(layout.row(align=True))
        else:
            rows = scene.kileido_board_rows
            if ([(row.value, row.label) for row in rows] != _board_rows_wanted() or
                    _chosen_wanted(scene) != scene.kileido_layers_board) and not _rows_sync_pending:
                _rows_sync_pending = True
                bpy.app.timers.register(_sync_board_rows)
            layout.template_list(KILEIDO_UL_boards.bl_idname, "", scene, "kileido_board_rows",
                                 scene, "kileido_board_row", rows=len(rows), maxrows=len(rows))
        row = layout.row(align=True)
        row.operator(KILEIDO_OT_export_board.bl_idname, text="Export…", icon="EXPORT")
        row.operator(KILEIDO_OT_import_board.bl_idname, text="Import…", icon="IMPORT")

    def _draw_live(self, scene):
        rows = layers.rows()
        if board.collection is None or not rows:
            self.layout.label(text="No board loaded")
            return
        sections = [(title, [(entry, layers.swatch_color(entry)) for entry in entries])
                    for title, entries in layers.sections()]

        def eye(line, row, on):
            line.prop(scene, layers.property_name(row), text="", emboss=False,
                      icon="HIDE_OFF" if on else "HIDE_ON")

        def all_eye(header, everything):
            header.operator(KILEIDO_OT_all_layers.bl_idname, text="All layers",
                            icon="HIDE_OFF" if everything else "HIDE_ON", emboss=False)

        def objects_end(title, column):
            if title == "Objects":  # not a row of its own: DNP parts belong to Components
                line = column.row(align=True)
                on = scene.kileido_show_dnp
                line.prop(scene, "kileido_show_dnp", text="", emboss=False, icon="HIDE_OFF" if on else "HIDE_ON")
                name = line.row(align=True)
                name.active = on
                entry = layers.Entry(None, "DNP components", "components")
                name.label(text=entry.label, icon_value=_swatch(entry.kind, layers.swatch_color(entry)))

        self._draw_rows(sections, board.thickness_m, layers.shown, eye, all_eye, objects_end)
        _draw_thickness(self.layout, scene, board.layer_thickness.get("F.Cu"))

    def _draw_view_only(self, index):
        recorded = packages.layer_list(index)
        if recorded is None:
            self.layout.label(text="This export has no layer list")
            return
        sections = [(section["title"], [(layers.Entry(item["row"], item["label"], item["kind"],
                                                      item["thickness_m"], item["detail"]), item["color"])
                                        for item in section["entries"]])
                    for section in recorded["sections"]]

        def eye(line, row, on):
            button = line.operator(KILEIDO_OT_view_only_row.bl_idname, text="", emboss=False,
                                   icon="HIDE_OFF" if on else "HIDE_ON")
            button.index, button.row = index, row

        def all_eye(header, everything):
            button = header.operator(KILEIDO_OT_view_only_row.bl_idname, text="All layers",
                                     icon="HIDE_OFF" if everything else "HIDE_ON", emboss=False)
            button.index, button.row = index, ""

        self._draw_rows(sections, recorded["thickness_m"], lambda row: packages.row_shown(index, row), eye,
                        all_eye)
        _draw_thickness(self.layout, bpy.context.scene, packages.copper_thickness_of(index))
        found = packages.ims_of(index)
        if found:  # as exported: a view-only board keeps its own base
            base = found["base"][1] - found["base"][0]
            self.layout.box().label(text=f"IMS: {ims.METALS.get(found['metal'], found['metal'])} base, "
                                         f"{layers.format_thickness(base)}", icon="INFO")

    def _draw_all_boards(self, scene):
        sections = [(title, [(layers.Entry(row, label, kind), color) for row, label, kind, color in entries])
                    for title, entries in packages.all_boards_sections()]

        def eye(line, row, on):
            button = line.operator(KILEIDO_OT_all_boards_row.bl_idname, text="", emboss=False,
                                   icon="HIDE_OFF" if on else "HIDE_ON")
            button.row = row

        def all_eye(header, everything):
            header.operator(KILEIDO_OT_all_boards_row.bl_idname, text="All layers",
                            icon="HIDE_OFF" if everything else "HIDE_ON", emboss=False).row = ""

        self._draw_rows(sections, None, packages.shown_everywhere, eye, all_eye)
        _draw_thickness(self.layout, scene, None)  # copper: each board's own stackup

    def _draw_rows(self, sections, thickness_m, shown, eye, all_eye, section_end=None):
        everything = all(shown(entry.row) for _, entries in sections for entry, _ in entries)
        header = self.layout.row()
        all_eye(header, everything)
        total = header.row()
        total.alignment = "RIGHT"
        total.active = False
        total.label(text=layers.format_thickness(thickness_m))
        for title, entries in sections:
            box = self.layout.box()
            box.label(text=title)
            column = box.column(align=True)
            for entry, color in entries:
                line = column.row(align=True)
                on = shown(entry.row)
                eye(line, entry.row, on)
                name = line.row(align=True)
                name.active = on
                name.label(text=entry.label, icon_value=_swatch(entry.kind, color))
                values = " · ".join(text for text in (entry.detail, layers.format_thickness(entry.thickness_m))
                                    if text)
                if values:
                    right = line.row(align=True)
                    right.alignment = "RIGHT"
                    right.active = False
                    right.label(text=values)
            if section_end is not None:
                section_end(title, column)


class _Status:
    """The Status section: link, loading progress and warnings, below Boards."""

    def __init__(self, layout):
        self.layout = layout

    def draw(self, context):
        column = self.layout.column(align=True)
        lines = [live.status_text(), live.outdated_pads_text(), models.export_status(), parts.status(),
                 cosmetics.status(), live.last_apply_text()]
        # The dielectric warning concerns RF numbers only; the viewer never uses them.
        lines += [warning for warning in board.warnings
                  if "no dielectric properties from KiCad IPC" not in warning and
                  not warning.startswith(packages.OUTLINE_PROBLEM)][:4]  # outline: the top box
        for line in lines:
            if line:
                column.label(text=line[:80])
        if live.connected():  # a new KiCad is never followed on its own: it may be an unrelated one
            self.layout.operator("kileido.resync", icon="FILE_REFRESH",
                                 text="Resync with new KiCad" if live.new_kicad() else "Resync")
        if board.collection is not None:
            self.layout.operator("kileido.reset_cache", icon="TRASH", text="Reset cache")


COLLISIONS_LISTED = 6  # collisions named in the Boards section; the rest counted
LED_COLORS = {"ok": (0.2, 0.85, 0.3), "busy": (1.0, 0.68, 0.1), "down": (0.92, 0.2, 0.18),
              "off": (0.45, 0.45, 0.45)}
SWATCH_PX = 32
# Rows of the swatch the layer fills, like a cross-section: thin films, copper, laminate.
SWATCH_BAND = {"silk": 8, "mask": 10, "copper": 12, "dielectric": 26}


def _swatch(kind, color):
    """A preview icon in `color`: a band for stackup layers (thickness by kind), a ring
    for vias, the whole icon for "fill" (side by side they make a colour bar), a tile
    for anything else. Cached by kind and colour."""
    if _icons is None:
        return 0
    rgb = tuple(round(float(channel), 3) for channel in color[:3])
    key = f"swatch {kind} {rgb}"
    if key in _icons:
        return _icons[key].icon_id
    import numpy as np
    size = SWATCH_PX
    centre = (size - 1) / 2
    y, x = np.mgrid[0:size, 0:size]
    if kind in SWATCH_BAND:
        half = SWATCH_BAND[kind] / 2
        inside = (np.abs(y - centre) <= half) & (x >= 1) & (x <= size - 2)
        edge = inside & ((np.abs(y - centre) > half - 1) | (x < 2) | (x > size - 3))
    elif kind == "led":  # a lit dome: bright centre fading to the rim
        radius = np.hypot(x - centre, y - centre)
        inside = radius <= 9
        edge = inside & (radius > 8)
    elif kind == "fill":
        inside = np.ones((size, size), bool)
        edge = np.zeros((size, size), bool)
    elif kind == "vias":
        radius = np.hypot(x - centre, y - centre)
        inside = (radius <= 12) & (radius >= 5)
        edge = inside & ((radius > 11) | (radius < 6))
    else:
        inside = (np.abs(x - centre) <= 11) & (np.abs(y - centre) <= 11)
        edge = inside & ((np.abs(x - centre) > 10) | (np.abs(y - centre) > 10))
    pixels = np.zeros((size, size, 4), dtype=np.float32)
    pixels[inside] = (*rgb, 1.0)
    pixels[edge, :3] *= 0.6  # a darker rim keeps light and dark swatches apart from the panel
    preview = _icons.new(key)
    for prefix in ("image", "icon"):
        setattr(preview, f"{prefix}_size", (size, size))
        getattr(preview, f"{prefix}_pixels_float").foreach_set(pixels.ravel())
    return preview.icon_id


CLASSES = (KILEIDO_OT_frame_camera, KILEIDO_OT_camera_add, KILEIDO_OT_camera_remove, KILEIDO_UL_cameras,
           KILEIDO_OT_studio_save, KILEIDO_OT_studio_export, KILEIDO_OT_studio_import, KILEIDO_OT_reset_lights,
           KILEIDO_OT_load_dump, KILEIDO_OT_export_board, KILEIDO_OT_import_board, KILEIDO_OT_view_only_board,
           KILEIDO_OT_view_only_row, KILEIDO_OT_all_boards_row, KILEIDO_OT_select_board, KILEIDO_board_row,
           KILEIDO_UL_boards, KILEIDO_OT_open_in_kicad, KILEIDO_OT_forget_waiting,
           KILEIDO_OT_mated, KILEIDO_OT_live_board, KILEIDO_OT_select_live_board, KILEIDO_OT_board_turn,
           KILEIDO_OT_save_arrangement,
           KILEIDO_OT_open_arrangement, KILEIDO_OT_resync,
           KILEIDO_OT_reset_cache,
           KILEIDO_OT_viewport, KILEIDO_OT_cut_plane, KILEIDO_OT_pick, KILEIDO_OT_all_layers, KILEIDO_OT_flex_show,
           KILEIDO_OT_copy_note, KILEIDO_MT_coverlay_texts, KILEIDO_OT_fold_step, KILEIDO_OT_fold_animation,
           KILEIDO_OT_flex_group, KILEIDO_OT_save_part, KILEIDO_OT_remove_part, KILEIDO_OT_part_choose,
           KILEIDO_MT_part_source, KILEIDO_OT_part_library_add,
           KILEIDO_OT_part_library_remove, KILEIDO_OT_part_default, KILEIDO_MT_part_default, KILEIDO_OT_my_parts_folder,
           *findings.CLASSES, *high_speed_panel.CLASSES, *columns.CLASSES, *hotkeys.CLASSES, *wires.CLASSES,
           KILEIDO_PT_panel)
_icons = None  # bpy.utils.previews collection with the logo and ICON_FILES
ICON_FILES = ("logo", "xray", "scissors", "bucket")
LOGO_SCALE = 6.0  # the logo at the top of the panel, in icon heights
_KEYMAPS = []


def _on_every_board(refresh, *args):
    """A setting every board shares changed: `refresh(*args)` on each live board, each while
    it is `board`."""
    for _slot in state.each_loaded():
        refresh(*args)


def _layer_update(layer):
    def update(scene, _context):  # run with its board in use (boardprops.expand)
        cosmetics.set_layer_visible(layer, getattr(scene, cosmetics.property_name(layer)))
    return update


def _row_update(row):
    def update(_scene, _context):  # run with its board in use (boardprops.expand)
        layers.refresh(row)
    return update


def _show_dnp_update():
    _on_every_board(footprints.refresh_dnp)
    cut.invalidate()
    collisions.schedule()


def _thickness_update(refresh_live):
    """A Thickness setting changed: every live board, then every view-only board."""
    def update(_scene, _context):
        _on_every_board(refresh_live)
        packages.refresh_thickness()
    return update


IMS_REBUILD_DELAY_S = 0.4  # after the last change: dragging the epoxy value rebuilds once


_switched_off = {}  # mode switched on -> the other mode it turned off, for its column until it closes


def _ims_switched(scene, _context):
    """IMS on or off: Flex goes off when IMS comes on (never both), then the board rebuilds."""
    _switched_off.clear()
    if boardprops.get(scene, "kileido_ims") and boardprops.get(scene, "kileido_flex"):
        boardprops.put(scene, "kileido_flex", False)  # removes the folded copies
        _switched_off["IMS"] = "Flex"
    _ims_update(scene, _context)


def _flex_switched(scene, _context):
    """Flex on or off: IMS goes off when Flex comes on (never both); the folded copies are
    baked again, or removed (fold._plan follows the setting)."""
    _switched_off.clear()
    if boardprops.get(scene, "kileido_flex") and boardprops.get(scene, "kileido_ims"):
        boardprops.put(scene, "kileido_ims", False)  # rebuilds the board without its base
        _switched_off["FLEX"] = "IMS"
    if not boardprops.get(scene, "kileido_flex"):
        fold.clear_animation()  # the keys turn handles that are about to go
        boardprops.put(scene, "kileido_fold", 0.0)  # back on, the handles start flat: so does the slider
    fold.invalidate()


_ims_waiting = set()  # boards (slots) whose IMS setting changed: `_ims_rebuild` sends for them again


def _ims_update(_scene, _context):
    """IMS mode or its base changed: every height moves, so the board comes again (from
    KiCad, or the dump file) and apply._shape_ims fits it to the new stack as it arrives."""
    _ims_waiting.add(board.slot)
    if bpy.app.timers.is_registered(_ims_rebuild):
        bpy.app.timers.unregister(_ims_rebuild)
    bpy.app.timers.register(_ims_rebuild, first_interval=IMS_REBUILD_DELAY_S)


def _ims_source():
    """Where the board can come from again: "live", "dump", or None (the panel says so)."""
    return "live" if live.connected() else "dump" if dump.last_path else None


def _ims_rebuild():
    waiting = set(_ims_waiting)
    _ims_waiting.clear()
    for slot in state.each_loaded():  # the boards whose setting changed, if IMS mode can apply to them
        if slot not in waiting or not ims.eligible(board.heights)[0]:
            continue
        source = _ims_source()
        if source == "live":
            live.request_resync()
        elif source == "dump":
            dump.load_async(dump.last_path)
    return None


def _mask_opacity_update():
    """The solder mask opacity changed: recolour the live boards, then the view-only ones."""
    for _slot in state.each_loaded():
        if board.materials:
            apply.set_color_mode(board.color_mode)
    packages.refresh_mask_opacity()


def _offset_get(_scene):
    return tuple(value * 1e3 for value in poses.shown()[0]) if board.loaded else (0.0, 0.0, 0.0)


def _offset_set(_scene, value):
    if board.loaded:
        poses.set_shown(offset=tuple(v * 1e-3 for v in value))
        collisions.schedule()


def _rotation_get(_scene):
    return poses.shown()[1] if board.loaded else (0.0, 0.0, 0.0)


def _rotation_set(_scene, value):
    if board.loaded:
        poses.set_shown(angles=tuple(value))
        collisions.schedule()


def _see_through_update():
    for _slot in state.each_loaded():
        focus.refresh()


def _scene_properties():
    """Every Scene property the add-on registers (and removes again), by attribute name."""
    with using(1):  # board 1's names: boardprops.expand makes the others
        return _properties()


def _properties():
    properties = {
        "kileido_board_offset": FloatVectorProperty(
            name="Offset", size=3, subtype="XYZ", precision=3, step=10, get=_offset_get, set=_offset_set,
            description="Where the picked board's centre sits from where KiCad's coordinates put it (mm)"),
        "kileido_board_rotation": FloatVectorProperty(
            name="Rotation", size=3, subtype="EULER", unit="ROTATION", get=_rotation_get, set=_rotation_set,
            description="The picked board's turn about its centre: X first, then Y, then Z"),
        "kileido_layers_board": EnumProperty(
            name="Board", description="Whose layers the list below shows and switches",
            items=_layers_board_items, default=1, update=_layers_board_changed),  # 1: the picked live board
        "kileido_board_rows": CollectionProperty(type=KILEIDO_board_row),
        "kileido_wires": CollectionProperty(type=wires.KILEIDO_PG_wire),  # each wire's own settings
        "kileido_board_row": IntProperty(
            name="Board", description="The highlighted row of the Boards list: whose layers show below",
            update=_board_row_chosen),
        "kileido_collisions": BoolProperty(
            name="Collision check", default=True,
            description="Mark where the boards shown overlap, with a red box, and list what collides",
            update=lambda self, context: collisions.schedule()),
        "kileido_color_mode": EnumProperty(
            name="Colors", items=(("FAB", "Board stackup", "Saved mask colors and KiCad 3D copper color"),
                                  ("REALISTIC", "Realistic", "Lit board materials, solder mask and exposed metal"),
                                  ("EDITOR", "PCB Editor", "Active KiCad PCB Editor layer colors")),
            default="FAB", update=lambda self, context: _on_every_board(apply.set_color_mode, self.kileido_color_mode)),
        "kileido_shaded": BoolProperty(
            name="Shaded", default=True,
            description="Board stackup and PCB Editor colors lit by the studio lights (and the cut light), "
                        "with shading and shadows, so depth shows. Off: flat colors, as KiCad draws them",
            update=lambda self, context: _on_every_board(apply.set_color_mode, self.kileido_color_mode)),
        "kileido_show_board": BoolProperty(
            name="Show board solid", default=True,
            update=lambda self, context: _on_every_board(apply.set_board_visible, self.kileido_show_board)),
        "kileido_light_power": FloatProperty(
            name="Light strength", default=lighting.SOFTBOX_POWER_W, min=0.0, soft_max=1.0, step=1,
            precision=3, unit="POWER",
            description="Power of each studio softbox (one above and one below the board); "
                        "dimmed automatically for light solder masks",
            update=lighting.apply_settings),
        "kileido_fill_color": FloatVectorProperty(
            name="Fill color", subtype="COLOR", size=3, min=0.0, max=1.0, default=lighting.FILL_COLOR,
            description="Surroundings seen in shadows and metal reflections (not the background: that is the "
                        "Background setting)",
            update=lighting.apply_settings),
        "kileido_background": EnumProperty(
            name="Background",
            items=(("SOLID", "Color", "One colour behind the board"),
                   ("GRADIENT", "Gradient", "From the bottom colour at the bottom of the frame to the top colour"),
                   ("TRANSPARENT", "None", "No background: renders come out transparent (save them as PNG)")),
            default="SOLID",
            description="What the camera sees behind the board. Lights and reflections are not affected",
            update=lighting.apply_background),
        "kileido_background_color": FloatVectorProperty(
            name="Background color", subtype="COLOR", size=3, min=0.0, max=1.0, default=lighting.BACKGROUND_COLOR,
            description="The colour behind the board (a gradient's bottom)", update=lighting.apply_background),
        "kileido_background_top": FloatVectorProperty(
            name="Background top", subtype="COLOR", size=3, min=0.0, max=1.0, default=lighting.BACKGROUND_TOP,
            description="A gradient's colour at the top of the frame", update=lighting.apply_background),
        "kileido_camera_index": IntProperty(
            name="Camera", get=_camera_index, set=_pick_camera,
            description="The scene camera: F12 renders it and Frame camera places it"),
        "kileido_show_rig": BoolProperty(
            name="Show camera and lights", default=False,
            description="Draw the softboxes and the camera in the 3D views, to select and move them (G). A light "
                        "moved by hand stays where it is put; Reset lights fits it to the boards again",
            update=lighting.show_rig),
        "kileido_reflections": EnumProperty(
            name="Reflections",
            items=(("NONE", "None", "Reflections see the fill colour, as KiLeidoscope always looked"),
                   *((name, name.capitalize(), f"Blender's bundled \"{name}\" studio light, seen only in "
                      "reflections (glossy solder mask, metal finishes, parts)") for name in lighting.REFLECTIONS)),
            default=lighting.DEFAULT_REFLECTIONS,
            description="What glossy surfaces reflect: a studio environment seen only in reflections, so the "
                        "softboxes' light and the black background stay as they are",
            update=lighting.apply_settings),
        "kileido_focus": BoolProperty(
            name="X-ray mode", default=False,
            description="While something is selected in KiCad, everything else turns see-through and grey",
            update=lambda self, context: focus.refresh()),
        "kileido_show_fields": BoolProperty(
            name="Field lines", default=False,
            description="Show what library parts mark as field lines (objects with the role \"field\")",
            update=lambda self, context: parts.show_fields()),
        "kileido_see_through": BoolProperty(
            name="Transparent cases", default=False,
            description="Every library part's case turns see-through, so its insides show (objects with the role "
                        "\"case\"), with or without X-ray mode",
            update=lambda self, context: _see_through_update()),
        "kileido_wires_see_through": BoolProperty(
            name="Transparent jackets", default=False,
            description="Every wire's jacket turns see-through, so its conductor shows (an end item's case too), "
                        "with or without X-ray mode",
            update=lambda self, context: _see_through_update()),
        "kileido_wire_more": BoolProperty(
            name="More", default=False, description="The chosen wire's other settings: insulation, finish, looks"),
        "kileido_wires_see_through_amount": FloatProperty(
            name="Transparency", default=0.85, min=0.0, max=1.0, subtype="FACTOR",
            description="How far Transparent jackets fades the jackets: 1 leaves nothing of them, lower keeps more"),
            # (the wires' shader reads it from the scene, focus.WIRE_SEE_THROUGH_AMOUNT: nothing to run)
        "kileido_see_through_amount": FloatProperty(
            name="Transparency", default=0.85, min=0.0, max=1.0, subtype="FACTOR",
            description="How far Transparent cases fades the cases: 1 leaves nothing of them, lower keeps more "
                        "of the case"),  # the parts' shader reads it from the scene (focus.SEE_THROUGH_AMOUNT): nothing to run
        "kileido_cut": BoolProperty(
            name="Cut plane", default=False,
            description="Cut the board open along a plane (the \"KLS cut plane\" object: move or turn it) and, "
                        "while it stands upright, show the cross section: laminate, copper layers, vias",
            update=lambda self, context: cut.refresh()),
        "kileido_cut_flip": BoolProperty(
            name="Flip", default=False, description="Remove the other side of the cut plane",
            update=lambda self, context: cut.push()),
        "kileido_cut_face": BoolProperty(
            name="Section face", default=True,
            description="Draw the cross section on the plane (the \"KLS cut face\" object). Off: look into the "
                        "cut board itself; hide Board under Layers to see its copper and vias",
            update=lambda self, context: cut.rebuild()),
        "kileido_cut_light": BoolProperty(
            name="Cut light", default=False,
            description="A light on the removed side shining into the cut along the plane's normal (the "
                        "\"KLS cut light\" object, as strong as the Light setting). It lights Realistic and "
                        "Shaded colors, and parts; flat colors ignore lights",
            update=lambda self, context: cut.place_light()),
        "kileido_via_fill_material": EnumProperty(
            name="Via fill", items=(("RESIN", "Resin", "Epoxy-filled barrels (milky)"),
                                    ("COPPER", "Copper", "Copper-filled barrels")),
            default="RESIN",
            description="What fills the vias KiCad marks filled (or capped). KiCad sets each via's protection "
                        "(select it, E, Protection features); it does not store the fill material",
            update=lambda self, context: _on_every_board(apply.refresh_protection)),
        "kileido_max_tent_mm": FloatProperty(
            name="Max tent hole", default=protection.MAX_TENT_M * 1e3, min=0.05, soft_max=1.0, max=5.0,
            step=1, precision=2,
            description="Largest finished hole (mm; the drill less twice the Via wall) a solder mask tent can span. "
                        "A via KiCad tents or covers over a larger empty hole is shown open, and listed here",
            update=lambda self, context: _on_every_board(apply.refresh_protection)),
        "kileido_via_plating_um": FloatProperty(
            name="Via wall (µm)", default=25.0, min=5.0, max=100.0, step=100, precision=0,
            description="Plating thickness of a via's barrel, in 3D and in the cross section (KiCad stores none)",
            update=lambda self, context: _on_every_board(apply.refresh_plating)),
        "kileido_show_dnp": BoolProperty(
            name="DNP components", default=True,
            description="Show the 3D models of footprints KiCad marks \"Do not populate\". "
                        "Off: hide them (their pads stay)",
            update=lambda self, context: _show_dnp_update()),
        "kileido_center_in_kicad": BoolProperty(
            name="Center KiCad on click", default=True,
            description="Clicking an item here also pans KiCad's PCB editor to centre it, keeping its zoom"),
        "kileido_copper_3d": BoolProperty(
            name="Copper thickness", default=True,
            description="Give outer copper its stackup thickness; the mask sits on the laminate between it",
            update=_thickness_update(apply.refresh_thickness)),
        "kileido_ims": BoolProperty(
            name="IMS", default=False,
            description="Insulated metal substrate: a 2-layer board on an aluminum or copper base. The board "
                        "keeps KiCad's thickness; the panel's epoxy sits under F.Cu and the base takes the rest, "
                        "B.Cu's place included. Not with Flex",
            update=_ims_switched),
        "kileido_flex": BoolProperty(
            name="Flex", default=False,
            description="Flex mode, for a board KiCad marks as flex: the board folds at its bends, with its "
                        "stiffeners, coverlay and the flex checks. Not with IMS",
            update=_flex_switched),
        "kileido_column": EnumProperty(
            name="Column", items=columns.column_items(), default=columns.NONE, options={"HIDDEN"},
            description="The column open left of the KiLeidoscope panel (its bookmark tab)",
            update=lambda self, context: _column_switched()),
        "kileido_ims_metal": EnumProperty(
            name="Base metal", items=tuple((key, name, f"{name} base") for key, name in ims.METALS.items()),
            default="AL", description="The metal of the IMS base (KiCad stores none)",
            update=lambda self, context: _on_every_board(apply.refresh_ims_metal)),
        "kileido_ims_finish": EnumProperty(
            name="Base finish", items=tuple((key, label, f"{label} base (Realistic colours)")
                                            for key, (label, _, _) in ims.FINISHES.items()),
            default="MILL", description="The IMS base's outer faces in Realistic colours; the cut plane always "
                                        "shows a polished section, as a micrograph does",
            update=lambda self, context: _on_every_board(apply.refresh_ims_finish)),
        "kileido_ims_epoxy_um": IntProperty(
            name="Epoxy", default=ims.EPOXY_UM[2], min=ims.EPOXY_UM[0], max=ims.EPOXY_UM[1],
            description="The IMS's thermal dielectric under F.Cu, in µm (the fab's; KiCad's 2-layer stackup "
                        "holds the board's thickness). The metal base takes the rest of the board",
            update=_ims_update),
        "kileido_fold": FloatProperty(
            name="Fold", default=0.0, min=0.0, max=1.0, step=5, precision=2, subtype="FACTOR",
            description="Fold the flex at its bends: 0 flat, 1 every bend at its angle from KiCad's Bend layer; "
                        "bends numbered #1, #2, ... fold one step after another",
            update=lambda self, context: fold.set_progress(boardprops.get(self, "kileido_fold"))),
        "kileido_fold_frames": IntProperty(
            name="Frames", default=72, min=2, max=10000,
            description="How many frames the fold animation takes, from flat to folded"),
        "kileido_fold_fps": IntProperty(
            name="Frame rate", default=24, min=1, max=240,
            description="The scene's frames per second for the fold animation"),
        "kileido_flex_open": StringProperty(
            name="Open flex checks", default="",
            description="The kinds of flex check shown in full in the panel, one per line"),
        "kileido_findings_open": StringProperty(
            name="Findings checks toggled", default="",
            description="The findings columns' groups opened or closed from how they start, one per line"),
        "kileido_markers": BoolProperty(
            name="Markers", default=True,
            description="Show each finding as an icon on the board (nearby ones share one); click one to show it",
            update=lambda self, context: findings_markers.invalidate()),
        "kileido_lift_parts": BoolProperty(
            name="Lifted parts", default=True,
            description="Draw every part the Tombstone check lists (and any lift drawing an LLM gives) lifted off "
                        "its pads, as it would stand if it tombstoned, without showing each finding",
            update=lambda self, context: findings_draw.refresh()),
        "kileido_findings_errors": BoolProperty(
            name="Errors", default=True, description="List and mark the errors",
            update=lambda self, context: findings.filter_toggled(context.scene)),
        "kileido_findings_warnings": BoolProperty(
            name="Warnings", default=True, description="List and mark the warnings",
            update=lambda self, context: findings.filter_toggled(context.scene)),
        "kileido_findings_info": BoolProperty(
            name="Info", default=False, description="List and mark the information notes too",
            update=lambda self, context: findings.filter_toggled(context.scene)),
        "kileido_markers_unchecked": BoolProperty(
            name="Unchecked", default=True,
            description="List and mark the findings KiLeidoscope could not measure too (the LLM's word only)",
            update=lambda self, context: findings.filter_toggled(context.scene)),
        "kileido_findings_dismissed": BoolProperty(
            name="Show dismissed", default=False,
            description="List the findings dismissed as not a problem too, greyed",
            update=lambda self, context: findings.filter_toggled(context.scene)),
        "kileido_prompt_checks": StringProperty(
            name="Prompt checks", default="",
            description="The checks Copy prompt asks the LLM for, one id per line; empty: the checks KiLeidoscope "
                        "can measure"),
        "kileido_prompt_show": BoolProperty(
            name="Show prompt", default=False,
            description="Show the prompt last copied to the clipboard"),
        "kileido_prompt_note": StringProperty(
            name="Notes for the LLM", default="",
            description=f"Your own note, sent with the prompt after the ticked ones (plain text; all notes together "
                        f"at most {findings.NOTES_MAX} characters)"),
        "kileido_flex_use": EnumProperty(
            name="Flex use", items=(("STATIC", "Static", "Bent once, at assembly"),
                                    ("DYNAMIC", "Dynamic", "Flexing again and again in use")),
            default="STATIC", description="How the flex is used: dynamic flex needs much larger bend radii"),
        "kileido_show_solder": BoolProperty(
            name="Solder paste", default=False,
            description="Stencil deposits on pads with a paste aperture (KiCad's F.Paste/B.Paste pad shapes)",
            update=_thickness_update(apply.refresh_solder)),
        "kileido_solder_reflowed": BoolProperty(
            name="Reflowed", default=True,
            description="Solder paste as reflowed solder: fillets up each part's leads (KiCad library and "
                        "parts-pack models), a dome on pads without known metal over them",
            update=_thickness_update(apply.refresh_solder)),
        "kileido_stencil_mm": FloatProperty(
            name="Stencil thickness", default=0.12, min=0.03, max=0.3, step=1, precision=3, unit="NONE",
            description="Paste deposit height in mm (the board file does not store the stencil thickness)",
            update=_thickness_update(apply.refresh_solder)),
        "kileido_silk_3d": BoolProperty(
            name="Silkscreen thickness", default=True,
            description="Raise the silkscreen ink by a thickness, with walls along its edges "
                        "(KiCad stores no silkscreen thickness)",
            update=_thickness_update(cosmetics.recolor)),
        "kileido_silk_um": FloatProperty(
            name="Silkscreen thickness (µm)", default=15.0, min=1.0, max=60.0, step=100, precision=0,
            description="Silkscreen ink height in micrometres",
            update=_thickness_update(cosmetics.recolor)),
        "kileido_mask_opacity": FloatProperty(
            name="Solder mask opacity", default=1.0, min=0.0, max=1.0, step=5, precision=2, subtype="FACTOR",
            description="How much the solder mask hides the copper and laminate under it "
                        "(1: KiCad's mask colour; lower shows the traces under the mask more clearly)",
            update=lambda self, context: _mask_opacity_update()),
        "kileido_silk_opacity": FloatProperty(
            name="Silkscreen opacity", default=1.0, min=0.0, max=1.0, step=5, precision=2, subtype="FACTOR",
            description="How much the silkscreen ink hides what lies under it. Printed on the mask, the "
                        "ink follows the copper, so traces under it show by their relief at any opacity",
            update=lambda self, context: cosmetics.apply_silk_settings()),
        "kileido_phase_enabled": BoolProperty(
            name="Diff pairs", default=True,
            description="Show dynamic phase (colours, pulses, markers) while the Diff pairs column is open",
            update=lambda self, context: phase.refresh_visibility()),
        "kileido_phase_show": BoolProperty(
            name="Dynamic phase", default=True,
            description="Colour both traces of each differential pair where one runs ahead of the other, "
                        "with markers at their terminals and where they stay out of phase",
            update=lambda self, context: phase.refresh_visibility()),
        "kileido_phase_labels": BoolProperty(
            name="Terminal labels", default=True, description="Name the pads at both ends of each pair",
            update=lambda self, context: phase.refresh_visibility()),
        "kileido_phase_pulses": BoolProperty(
            name="Pulses", default=True,
            description="A glow launched on both traces together at the start terminal, travelling at each "
                        "trace's own delay (slowed down), so the lagging trace falls behind",
            update=lambda self, context: phase.set_pulses()),
        "kileido_phase_pulse_clock": EnumProperty(
            name="Pulse clock",
            items=(("LIVE", "Live", "The pulses run by themselves in the 3D view (they hold still while a "
                                    "view renders with Cycles, so it can finish)"),
                   ("TIMELINE", "Timeline (renders)", "The frame sets where the pulses are: Play animates "
                                                      "them, and a render has them in place on every frame "
                                                      "(stills and animations)")),
            default="LIVE", update=lambda self, context: phase.set_pulses()),
        "kileido_phase_pulse_count": IntProperty(
            name="Number of pulses", default=1, min=1, max=phase.PULSES,
            description="Pulses on each trace at once, evenly spaced over the loop. One suits short pairs",
            update=lambda self, context: phase.set_pulses()),
        "kileido_phase_pulse_rate": FloatProperty(
            name="Pulse speed", default=30.0, min=0.1, soft_min=5.0, soft_max=500.0, precision=0,
            description="Picoseconds of signal travel shown per second"),
        "kileido_phase_pulse_width_ps": FloatProperty(
            name="Pulse width", default=1.5, min=0.1, soft_max=30.0, precision=1,
            description="Length of the glow in ps of travel",
            update=lambda self, context: phase.set_scale()),
        "kileido_phase_pulse_tail_ps": FloatProperty(
            name="Pulse tail", default=5.0, min=0.0, soft_max=60.0, precision=1,
            description="Length of the fading trail behind each pulse, in ps of travel (0: none)",
            update=lambda self, context: phase.set_scale()),
        "kileido_phase_pulse_glow": FloatProperty(
            name="Pulse brightness", default=5.0, min=0.0, soft_max=20.0, precision=1,
            description="Emission of the pulses and their glow. Brighter bleaches the core of red and blue "
                        "towards pink and white",
            update=lambda self, context: phase.set_scale()),
        "kileido_phase_scale_ps": FloatProperty(
            name="Colour scale", default=3.0, min=0.01, soft_max=50.0, precision=2,
            description="How many ps out of phase shows a trace in its full colour (display only)",
            update=lambda self, context: phase.set_scale()),
        "kileido_phase_tolerance_ps": FloatProperty(
            name="Tolerance", default=phase.DEFAULTS["tolerance_ps"], min=0.0, soft_max=20.0, precision=2,
            description="Mark where |Δt| stays above this many ps (it only places markers)",
            update=phase.send_settings),
        "kileido_phase_min_mm": FloatProperty(
            name="Distance", default=phase.DEFAULTS["min_length_mm"], min=0.0, soft_max=100.0, precision=1,
            description="Mark where |Δt| stays above the tolerance for at least this many mm; the marker sits "
                        "where that stretch starts",
            update=phase.send_settings),
        "kileido_phase_follow_series": BoolProperty(
            name="Follow series parts", default=phase.DEFAULTS["follow_series"],
            description="Measure through 2-pad parts in series on both sides (AC-coupling caps) as one "
                        "channel, terminal to terminal",
            update=phase.send_settings),
        "kileido_phase_flipped": StringProperty(
            name="Flipped pairs", default="[]", options={"HIDDEN"},
            description="Pairs walked from their other end (a JSON list of pair keys)"),
        "kileido_phase_pairs": CollectionProperty(type=high_speed_panel.KILEIDO_PG_phase_pair),
        "kileido_phase_index": IntProperty(
            name="Pair", default=-1, update=lambda self, context: phase.select_row(self)),
        "kileido_clip_silkscreen": BoolProperty(
            name="Clip silkscreen to board outline", default=True,
            description="Hide silkscreen outside Edge.Cuts and inside board cutouts",
            update=lambda self, context: _on_every_board(cosmetics.refresh_geometry)),
    }
    for layer, label, default in cosmetics.LAYERS:
        properties[cosmetics.property_name(layer)] = BoolProperty(
            name=label, default=default, update=_layer_update(layer))
    for name, sentence in findings.NOTE_TOGGLES:  # notes for the LLM, sent with the prompt when ticked
        properties[name] = BoolProperty(name=sentence, default=False,
                                        description=f"Send this note with the prompt: {sentence}")
    for row in (*layers.COPPER_LAYERS, "Vias", "Components", "Placeholders"):
        properties[layers.property_name(row)] = BoolProperty(
            name=row, default=True, update=_row_update(row))
    eyes = {cosmetics.property_name(layer) for layer, _, _ in cosmetics.LAYERS}
    eyes |= {layers.property_name(row) for row in (*layers.COPPER_LAYERS, "Vias", "Components", "Placeholders")}
    return boardprops.expand(properties, eyes)  # each board's own settings, once per board


@persistent
def _file_loaded(_):
    """Loading a file frees every ID the board state refers to: start over, and have a live
    bridge send the board again. A reflection image saved by another Blender install is
    found again in this one. A finding drawn when the file was saved is gone: it may be stale."""
    findings_draw.purge()
    findings.stop_progress()  # the LLM's progress comes again with the findings
    kept = {slot: each.board_path for slot, each in boards.items() if live.links[slot].enabled}
    for each in boards.values():
        each.reset()
    restored = saved.restore(kept)  # the file's boards back in their slots, as saved copies
    slots.follow()
    hole_cut.restore()  # a file saved with a hole finding's cut: the user's own cut back
    lighting.refresh_reflections()
    for slot in SLOTS:  # every live board
        with using(slot):
            live.request_resync()
    if restored:
        join.offer()  # Open in Blender in each board's KiCad puts it back live in its slot


def register():
    global _icons
    _icons = bpy.utils.previews.new()
    for icon in ICON_FILES:  # icons/<name>.png: the logo and the panel's own symbols
        path = Path(__file__).with_name("icons") / f"{icon}.png"
        if path.is_file():
            _icons.load(icon, str(path), "IMAGE")
    watcher.sweep_stale()  # scratch folders a crashed Blender left behind
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    join.register()
    for name, prop in _scene_properties().items():
        setattr(bpy.types.Scene, name, prop)
    keyconfig = bpy.context.window_manager.keyconfigs.addon
    if keyconfig is not None:  # None in background mode
        keymap = keyconfig.keymaps.new(name="3D View", space_type="VIEW_3D")
        # A press on a bookmark tab opens its column: handled on the press, it never
        # becomes the click that selects in KiCad below. Elsewhere it passes through.
        _KEYMAPS.append((keymap, keymap.keymap_items.new(columns.KILEIDO_OT_column_tab.bl_idname,
                                                         "LEFTMOUSE", "PRESS")))
        # A click (press and release without moving) selects in KiCad while connected;
        # dragging still box-selects or navigates. Not connected, the operator's poll
        # fails and the click falls through to Blender's own selection.
        for shift in (False, True):
            entry = keymap.keymap_items.new(KILEIDO_OT_pick.bl_idname, "LEFTMOUSE", "CLICK", shift=shift)
            entry.properties.extend = shift
            _KEYMAPS.append((keymap, entry))
    hotkeys.install(keyconfig)
    collisions.install()
    columns.install()
    cut.install()
    fold.install()
    poses.install()
    studio.install()
    studio.add_settled_listener(studio_setup.load_with_boards)  # a setup kept beside a board loads with it
    parts.install()
    wire_libraries.install()
    wire_paths.install()
    findings_draw.install()
    findings_markers.install()
    solder.install()
    holes.install()
    undo.install()  # last: its undo handlers go first (the boards take their data back before the others read it)
    bpy.app.handlers.load_post.append(_file_loaded)
    bpy.app.handlers.frame_change_pre.append(phase.on_frame)
    bpy.types.TOPBAR_MT_file_import.append(_menu_import)
    bpy.types.TOPBAR_MT_file_export.append(_menu_export)
    bpy.app.handlers.save_pre.append(holes.pack_for_save)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(_menu_import)
    bpy.types.TOPBAR_MT_file_export.remove(_menu_export)
    if _file_loaded in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_file_loaded)
    if phase.on_frame in bpy.app.handlers.frame_change_pre:
        bpy.app.handlers.frame_change_pre.remove(phase.on_frame)
    if holes.pack_for_save in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.remove(holes.pack_for_save)
    for timer in (dump.drain, _ims_rebuild):
        if bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)
    findings.stop_progress()
    findings.release_icons()
    for keymap, entry in _KEYMAPS:
        keymap.keymap_items.remove(entry)
    _KEYMAPS.clear()
    hotkeys.uninstall()
    for slot in SLOTS:  # every board's link and exports
        with using(slot):
            live.disconnect()
            models.stop_following()
            cosmetics.stop_following()
    studio.uninstall()
    parts.uninstall()
    wire_libraries.uninstall()
    wire_paths.uninstall()
    phase.stop_pulses()
    render_depth.uninstall()
    collisions.uninstall()
    columns.uninstall()
    cut.uninstall()
    fold.uninstall()
    poses.uninstall()
    findings_draw.uninstall()
    findings_markers.uninstall()
    solder.uninstall()
    holes.uninstall()
    undo.uninstall()
    edge_plating.uninstall()
    for name in _scene_properties():
        delattr(bpy.types.Scene, name)
    state.pick(1)  # registered again, the panel starts on board 1
    join.unregister()
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    global _icons
    if _icons is not None:
        bpy.utils.previews.remove(_icons)
        _icons = None
