# Third-party notices

Storage Advisor (`storage-advisor`, command `stadv`) is MIT-licensed (see [LICENSE](LICENSE)).
It depends on the open-source components below. The **Python package** (wheel/sdist on
PyPI) contains only Storage Advisor's own code; pip/uv installs these dependencies
separately under their own licences. The **Windows exe** (`stadv-<version>-win-x64.zip`,
built with PyInstaller) bundles all of them, plus the CPython runtime.

In the exe zip, the full licence texts are in `_internal/`:

- `_internal/<name>-<version>.dist-info/` (`licenses/`, `LICENSE*`) for each Python
  distribution below,
- `_internal/typer/_click/LICENSE.txt` for the Click code vendored by Typer,
- `_internal/python/LICENSE.txt` (CPython's own licence file from the python.org Windows
  build: PSF licence, bzip2, libffi, Apache-2.0 for OpenSSL, and the conditions for the
  Microsoft runtime files) and `_internal/python/cpython-3.13-license.rst` (CPython's
  "Licenses and Acknowledgements for Incorporated Software", kept verbatim in
  [`packaging/licenses/`](packaging/licenses/): expat, libmpdec, zlib, OpenSSL, mimalloc,
  and others).

Versions are those pinned in `uv.lock` for the v0.0.1 build.

## Runtime dependencies (direct)

| Component | Version | Licence | Project |
|---|---|---|---|
| Typer | 0.27.3 | MIT | https://github.com/fastapi/typer |
| Rich | 15.0.0 | MIT | https://github.com/Textualize/rich |
| platformdirs | 4.14.2 | MIT | https://github.com/tox-dev/platformdirs |
| PyYAML | 6.0.3 | MIT | https://github.com/yaml/pyyaml |
| pywin32 (Windows only) | 312 | PSF-2.0 (Python Software Foundation License) | https://github.com/mhammond/pywin32 |

## Runtime dependencies (transitive)

| Component | Version | Licence | Pulled in by | Project |
|---|---|---|---|---|
| Click (vendored inside Typer as `typer._click`) | as shipped in Typer 0.27.3 | BSD-3-Clause | Typer | https://github.com/pallets/click |
| markdown-it-py | 4.2.0 | MIT | Rich | https://github.com/executablebooks/markdown-it-py |
| mdurl | 0.1.2 | MIT | markdown-it-py | https://github.com/executablebooks/mdurl |
| Pygments | 2.21.0 | BSD-2-Clause | Rich | https://pygments.org |
| annotated-doc | 0.0.5 | MIT | Typer | https://github.com/fastapi/annotated-doc |
| colorama | 0.4.6 | BSD-3-Clause | Typer | https://github.com/tartley/colorama |
| shellingham | 1.5.4 | ISC | Typer | https://github.com/sarugaku/shellingham |

## Bundled only in the Windows exe

| Component | Licence | Notes |
|---|---|---|
| CPython 3.13 runtime (`python313.dll`, standard library, extension modules) | PSF-2.0 | https://www.python.org |
| OpenSSL 3 (`libcrypto-3.dll`, `libssl-3.dll`) | Apache-2.0 | shipped with CPython; text in `_internal/python/LICENSE.txt` |
| libffi (`libffi-8.dll`) | MIT | shipped with CPython; text in `_internal/python/LICENSE.txt` |
| bzip2 (in `_bz2.pyd`) | bzip2 licence (BSD-style) | text in `_internal/python/LICENSE.txt` |
| expat (in `pyexpat.pyd`), libmpdec (in `_decimal.pyd`), zlib, mimalloc and the other code CPython incorporates | MIT, BSD-2-Clause, zlib, MIT, ... | texts in `_internal/python/cpython-3.13-license.rst` |
| SQLite (`sqlite3.dll`) | Public domain | shipped with CPython |
| xz / liblzma (in `_lzma.pyd`) | 0BSD / public domain | shipped with CPython |
| Microsoft Visual C++ runtime (`VCRUNTIME140.dll`, `VCRUNTIME140_1.dll`) and Universal C Runtime (`ucrtbase.dll`, `api-ms-win-*.dll`) | Microsoft Distributable Code | redistributed as part of CPython's Windows build under the conditions quoted in `_internal/python/LICENSE.txt` ("Additional Conditions for this Windows binary build") |
| PyInstaller bootloader (`stadv.exe` launcher) and runtime hooks | GPL-2.0-or-later **with the PyInstaller bootloader exception** | see below |

### PyInstaller

`stadv.exe` is built with [PyInstaller](https://pyinstaller.org) 6.22.3. PyInstaller is
distributed under the GNU General Public License version 2 or later, with an exception
that allows the bootloader (and the run-time hooks/loaders it embeds) to be combined and
distributed with programs under any licence:

> In addition to the permissions in the GNU General Public License, the authors give you
> unlimited permission to link or embed compiled bootloader and related files into
> combinations with other programs, and to distribute those combinations without any
> restriction coming from the use of those files. (The General Public License
> restrictions do apply in other respects; for example, they cover modification of the
> files, and distribution when not linked into a combined executable file.)

The full text is in PyInstaller's
[COPYING.txt](https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt).
Storage Advisor does not modify PyInstaller or its bootloader.

## Development-only tools (not distributed)

pytest, pytest-cov, pyfakefs, ruff, mypy, hypothesis, types-PyYAML, PyInstaller (build
tool), pefile and their dependencies are used to develop, test and build Storage Advisor
and are not part of the wheel, the sdist or the exe.
