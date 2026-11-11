"""PyInstaller entry script for ``WhereDidMyGBGo.exe`` (same entry point as ``wheremygb-gui``)."""

import sys

from wheremygb.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
