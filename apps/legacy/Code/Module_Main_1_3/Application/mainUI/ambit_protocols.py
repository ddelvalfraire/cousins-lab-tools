import os
import sys

# Where LabView_modules.spec puts the protocols inside the Module 2 executable,
# relative to the bundle folder. It mirrors the source layout under apps/legacy.
BUNDLE_PATH = "Code/Module_Main_1_3/Application/protocols"


def protocols_folder():
    # A one-file executable unpacks its data into a temporary folder
    # (sys._MEIPASS) that is deleted when the app exits, so the folder is only
    # good for reading while the app runs.
    bundle = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and bundle:
        return os.path.join(bundle, *BUNDLE_PATH.split("/"))
    application = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(application, "protocols")


def list_protocols(folder=None):
    # (file name, path) for each JSON protocol, sorted by name.
    folder = folder or protocols_folder()
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return []
    names = [name for name in names if name.lower().endswith(".json")]
    return [
        (name, os.path.join(folder, name)) for name in sorted(names, key=str.casefold)
    ]
