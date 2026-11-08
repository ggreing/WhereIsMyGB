"""PyInstaller entry script for ``StorageAdvisor.exe`` (same entry point as ``stadv-gui``)."""

import sys

from storage_advisor.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
