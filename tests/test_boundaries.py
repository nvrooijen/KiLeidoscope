"""CI guard for process separation and read-only KiCad calls."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "kileido_bridge"
ADDON = ROOT / "blender_addon"
FORBIDDEN_IMPORTS = {"bpy", "pcbnew", "shapely", "bmesh", "kipy"}
FORBIDDEN_CALLS = {
    "create_items", "update_items", "remove_items", "remove_items_by_id",
    "push_commit", "begin_commit", "save", "save_as", "revert",
    "refill_zones", "interactive_move", "add_to_selection",
    "remove_from_selection", "clear_selection", "run_action",
}


def imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module.split(".")[0]


# Scripts KiCad's own Python runs in a process of its own (board_file starts it): the one
# place pcbnew is used. Nothing in the bridge imports them.
KICAD_SCRIPTS = {"pcbnew_extract.py"}


def test_only_reader_imports_kipy_and_no_banned_bridge_imports():
    for path in BRIDGE.rglob("*.py"):
        present = set(imports(path))
        allowed = {"kipy"} | ({"pcbnew"} if path.name in KICAD_SCRIPTS else set())
        assert not present & (FORBIDDEN_IMPORTS - allowed), path
        if path.name != "kicad_reader.py":
            assert "kipy" not in present, path


def test_kicad_scripts_run_apart():
    """pcbnew never loads in the bridge's process: no module imports a KiCad script."""
    names = {Path(name).stem for name in KICAD_SCRIPTS}
    for path in BRIDGE.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert node.module not in names and not ({alias.name for alias in node.names} & names), path
            elif isinstance(node, ast.Import):
                assert not {alias.name.split(".")[-1] for alias in node.names} & names, path


def test_addon_has_no_bridge_or_kipy_imports():
    for path in ADDON.rglob("*.py") if ADDON.exists() else ():
        assert not set(imports(path)) & {"kipy", "kileido_bridge", "pcbnew"}, path


SELECTION_CALLS = {"clear_selection", "add_to_selection"}  # select_in_kicad: a click in Blender


def _calls(tree):
    return {node.func.attr for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}


def test_no_board_mutation_calls_in_reader():
    tree = ast.parse((BRIDGE / "kicad_reader.py").read_text(encoding="utf-8"))
    exception = [node for node in ast.walk(tree)
                 if isinstance(node, ast.FunctionDef) and node.name == "select_in_kicad"]
    assert len(exception) == 1
    assert _calls(exception[0]) & FORBIDDEN_CALLS <= SELECTION_CALLS  # only the selection calls
    exception[0].body = []  # everything outside it stays read-only
    used = _calls(tree)
    assert not used & FORBIDDEN_CALLS
    assert not any(name.startswith("set_") for name in used)


def test_no_board_mutation_calls_elsewhere_in_bridge():
    for path in BRIDGE.rglob("*.py"):
        if path.name != "kicad_reader.py":
            used = _calls(ast.parse(path.read_text(encoding="utf-8")))
            assert not used & FORBIDDEN_CALLS, path


RAW_COMMANDS = {"GetKiCadBinaryPath", "GetVersion", "PathResponse", "GetVersionResponse"}
VIEW_COMMANDS = {"RunAction", "RunActionResponse"}  # select_in_kicad: pan KiCad to the selection
VIEW_ACTION = "common.Control.centerSelection"


def _commands(tree):
    return {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name) and node.value.id == "commands"}


def _select_in_kicad(tree):
    return next(node for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef) and node.name == "select_in_kicad")


def test_raw_ipc_commands_are_read_only():
    """`client.send` passes any command through kipy: only these queries may use it,
    and select_in_kicad may also run a view action."""
    tree = ast.parse((BRIDGE / "kicad_reader.py").read_text(encoding="utf-8"))
    select = _select_in_kicad(tree)
    assert _commands(select) <= RAW_COMMANDS | VIEW_COMMANDS
    select.body = []
    assert _commands(tree) <= RAW_COMMANDS


def test_the_only_kicad_action_pans_the_view():
    """RunAction runs any KiCad tool, editing ones too: the action is always
    CENTER_ACTION, which only pans the PCB editor."""
    tree = ast.parse((BRIDGE / "kicad_reader.py").read_text(encoding="utf-8"))
    assigned = [node.value for node in ast.walk(_select_in_kicad(tree)) if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Attribute) and target.attr == "action" for target in node.targets)]
    assert assigned and all(isinstance(value, ast.Name) and value.id == "CENTER_ACTION" for value in assigned)
    constants = {target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
                 for target in node.targets if isinstance(target, ast.Name)}
    assert isinstance(constants["CENTER_ACTION"], ast.Constant)
    assert constants["CENTER_ACTION"].value == VIEW_ACTION


# Modules that may write files, and where: the live board copy and the hatch job in
# folders of their own, kls_folder only inside the project's .kileidoscope folder, the
# launcher its lock, log and pid files, the dev CLI the dump the user names, and
# pcbnew_extract the board's JSON in the temporary folder board_file gives it.
WRITERS = {"live_copy.py", "hatch.py", "kls_folder.py", "launcher.py", "cli.py", "pcbnew_extract.py"}
WRITE_CALLS = {"write_text", "write_bytes", "replace", "rename", "copyfile", "copy", "copy2", "copytree", "move",
               "dump", "unlink", "rmtree", "mkdir", "makedirs"}


def _writes(tree) -> list[str]:
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in WRITE_CALLS:
            if func.attr in ("replace", "copy") and not (isinstance(func.value, ast.Name)
                                                         and func.value.id in ("os", "shutil")):
                continue  # str.replace, dict.copy, dataclasses.replace
            if func.attr == "dump" and not (isinstance(func.value, ast.Name) and func.value.id == "json"):
                continue
            found.append(func.attr)
        is_open = (isinstance(func, ast.Name) and func.id == "open") or             (isinstance(func, ast.Attribute) and func.attr == "open")
        if is_open:
            modes = [arg for arg in node.args[1:2]] + [kw.value for kw in node.keywords if kw.arg == "mode"]
            if any(not isinstance(mode, ast.Constant) or set(str(mode.value)) & set("wax+") for mode in modes):
                found.append("open")
    return found


def test_only_known_modules_write_files():
    """The bridge reads the user's project; writing into it is kls_folder's alone."""
    for path in BRIDGE.rglob("*.py"):
        if path.name not in WRITERS:
            assert not _writes(ast.parse(path.read_text(encoding="utf-8"))), path
    for name in WRITERS:  # the list stays honest
        assert _writes(ast.parse((BRIDGE / name).read_text(encoding="utf-8"))), name
