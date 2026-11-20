"""PyInstaller entry script for ``WhereIsMyGB-App.exe`` (entry point of ``whereismygb-gui``)."""

import sys

from whereismygb.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
