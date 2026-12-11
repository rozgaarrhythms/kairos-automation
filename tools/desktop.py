#!/Library/Frameworks/Python.framework/Versions/3.13/bin/python3
"""Read-only: which macOS desktops (Spaces) a process's windows are on, and which desktop is currently active.

    desktop.py where <pid>
    desktop.py active

Never switches desktops or steals focus while Kairos runs.
Needs PyObjC, so it runs on framework Python, not the project venv.
"""
import sys

import objc
from Foundation import NSBundle
from Quartz import CGWindowListCopyWindowInfo, kCGNullWindowID, kCGWindowListOptionAll

_SKY = {}
objc.loadBundleFunctions(NSBundle.bundleWithPath_("/System/Library/PrivateFrameworks/SkyLight.framework"), _SKY, [
    ("SLSMainConnectionID", b"i"), ("SLSCopyManagedDisplaySpaces", b"@i"),
    ("SLSCopySpacesForWindows", b"@ii@"), ("SLSGetActiveSpace", b"Qi")])
_CID = _SKY["SLSMainConnectionID"]()


def desktop_ids():
    act = _SKY["SLSGetActiveSpace"](_CID)
    displays = list(_SKY["SLSCopyManagedDisplaySpaces"](_CID))
    spaces = next((d["Spaces"] for d in displays if any(s["ManagedSpaceID"] == act for s in d["Spaces"])),
                  displays[0]["Spaces"])
    return [s["ManagedSpaceID"] for s in spaces if s.get("type", 0) == 0]


def where(pid):
    ids = desktop_ids()
    wins = [w["kCGWindowNumber"] for w in CGWindowListCopyWindowInfo(kCGWindowListOptionAll, kCGNullWindowID)
            if w.get("kCGWindowOwnerPID") == pid and w.get("kCGWindowLayer") == 0]
    spaces = {s for w in wins for s in (_SKY["SLSCopySpacesForWindows"](_CID, 7, [w]) or [])}
    return sorted(ids.index(s) + 1 for s in spaces if s in ids)


if __name__ == "__main__":
    if sys.argv[1:2] == ["where"]:
        print(where(int(sys.argv[2])))
    elif sys.argv[1:2] == ["active"]:
        a, ids = _SKY["SLSGetActiveSpace"](_CID), desktop_ids()
        print(ids.index(a) + 1 if a in ids else "full-screen app")
    else:
        print(__doc__)
