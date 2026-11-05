"""PyInstaller entry script for ``stadv.exe`` (same entry point as the ``stadv`` console script)."""

from storage_advisor.cli.app import main

if __name__ == "__main__":
    main()
