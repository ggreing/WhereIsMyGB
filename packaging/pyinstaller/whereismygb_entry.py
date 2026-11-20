"""PyInstaller entry script for ``whereismygb.exe`` (the same entry point as the ``whereismygb``
console script)."""

from whereismygb.cli.app import main

if __name__ == "__main__":
    main()
