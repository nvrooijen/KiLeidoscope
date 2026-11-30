"""Libraries other add-ons offer (part libraries, wire libraries), asked for when a hook starts.

An add-on that registers before KiLeidoscope finds its hook missing and offers again later,
from a timer of its own (docs/part-libraries.md). A render without a window gets no timers at
all, so such a library would be missing from it. So each hook, at its start, asks every loaded
module that names it (a module-level `HOOK = "<the hook's alias>"`) and has a module-level
`offer()` to offer now. Offering twice must be harmless to the add-on (`has_library` first).
"""

import sys


def ask(alias):
    """Call `offer()` of every loaded module whose `HOOK` is `alias`. Returns the names of
    the modules that offered. One add-on's error is printed and does not stop the rest."""
    offered = []
    for name, module in list(sys.modules.items()):
        try:
            namespace = vars(module)  # not getattr: a lazy module's __getattr__ is not woken
        except TypeError:  # None, or not a module
            continue
        offer = namespace.get("offer")
        if namespace.get("HOOK") != alias or not callable(offer):
            continue
        try:
            offer()
        except Exception as error:
            print(f"KiLeidoscope: {name} could not offer its library: {error!r}", flush=True)
            continue
        offered.append(name)
    return offered
