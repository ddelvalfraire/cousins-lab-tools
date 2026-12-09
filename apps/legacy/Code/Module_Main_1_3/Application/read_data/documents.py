import sys
from pathlib import Path


def documents_folder(user):
    """
    Returns the Documents folder the modules save their files in.

    Windows keeps the path the lab's installs have always used. Elsewhere a
    C:\\Users path is only a relative file name, so it would land in the working
    directory, which is the acquisition folder while plotting.
    """
    if sys.platform == "win32":
        return "C:\\Users\\" + user + "\\Documents"
    return str(Path.home() / "Documents")
