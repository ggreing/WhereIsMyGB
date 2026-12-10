# Third-party notices

WhereIsMyGB (`whereismygb`, command `whereismygb`) is MIT-licensed (see [LICENSE](LICENSE)).
It depends on the open-source components below. The **Python package** (wheel/sdist on
PyPI) contains only WhereIsMyGB's own code; pip/uv installs these dependencies
separately under their own licences. The **Windows exe** (`whereismygb-<version>-win-x64.zip`,
built with PyInstaller) bundles all of them, plus the CPython runtime. The **Windows
installer** (`WhereIsMyGB-<version>-setup-x64.exe`) installs the same components plus
the desktop window's Qt/PySide6 libraries (see "Desktop GUI" below), the local AI engine
(llama.cpp) and the Claude add-on (see "AI sub-categories" below). No AI model is bundled.

In the exe zip and in the install folder (`%LOCALAPPDATA%\Programs\WhereIsMyGB`), the
full licence texts are in `_internal/`:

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
| Typer | 0.29.1 | MIT | https://github.com/fastapi/typer |
| Rich | 15.0.0 | MIT | https://github.com/Textualize/rich |
| platformdirs | 4.14.5 | MIT | https://github.com/tox-dev/platformdirs |
| PyYAML | 6.0.3 | MIT | https://github.com/yaml/pyyaml |
| pywin32 (Windows only) | 312 | PSF-2.0 (Python Software Foundation License) | https://github.com/mhammond/pywin32 |

## Runtime dependencies (transitive)

| Component | Version | Licence | Pulled in by | Project |
|---|---|---|---|---|
| Click (vendored inside Typer as `typer._click`) | as shipped in Typer 0.29.1 | BSD-3-Clause | Typer | https://github.com/pallets/click |
| markdown-it-py | 4.2.0 | MIT | Rich | https://github.com/executablebooks/markdown-it-py |
| mdurl | 0.1.2 | MIT | markdown-it-py | https://github.com/executablebooks/mdurl |
| Pygments | 2.21.0 | BSD-2-Clause | Rich | https://pygments.org |
| annotated-doc | 0.0.5 | MIT | Typer | https://github.com/fastapi/annotated-doc |
| colorama | 0.4.6 | BSD-3-Clause | Typer | https://github.com/tartley/colorama |
| shellingham | 1.5.4 | ISC | Typer | https://github.com/sarugaku/shellingham |
| pydantic | 2.14.4 | MIT | Typer | https://github.com/pydantic/pydantic |
| pydantic-core | 2.50.5 | MIT | pydantic | https://github.com/pydantic/pydantic-core |
| annotated-types | 0.8.0 | MIT | pydantic | https://github.com/annotated-types/annotated-types |
| typing-inspection | 0.4.5 | MIT | pydantic | https://github.com/pydantic/typing-inspection |
| typing-extensions | 4.16.0 | PSF-2.0 | pydantic | https://github.com/python/typing_extensions |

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
| PyInstaller bootloader (`whereismygb.exe` launcher) and runtime hooks | GPL-2.0-or-later **with the PyInstaller bootloader exception** | see below |

### PyInstaller

`whereismygb.exe` is built with [PyInstaller](https://pyinstaller.org) 6.22.3. PyInstaller is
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
WhereIsMyGB does not modify PyInstaller or its bootloader.

## Desktop GUI: Windows installer and extra `gui` (ADR-0010)

The window (`WhereIsMyGB-App.exe`, or `whereismygb-gui` from pip) uses Qt through PySide6. These
components are bundled in the Windows installer and installed by
`pip install "whereismygb[gui]"`; the plain `whereismygb` package and the console
exe zip do not contain or load them. The installer's `whereismygb.exe` does not load them either.

| Component | Version | Licence (as used by WhereIsMyGB) | Project / source |
|---|---|---|---|
| PySide6-Essentials (Qt for Python bindings) | 6.12.0 | LGPL-3.0-only (offered as LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only) | https://doc.qt.io/qtforpython-6/ , source: https://code.qt.io/cgit/pyside/pyside-setup.git/ (tag `v6.12.0`) |
| shiboken6 (binding runtime) | 6.12.0 | LGPL-3.0-only (same choice as PySide6) | same repository as PySide6 |
| Qt 6 libraries shipped inside the PySide6-Essentials wheel; the installer keeps `Qt6Core.dll`, `Qt6Gui.dll`, `Qt6Widgets.dll` and the plugins `platforms/qwindows.dll`, `platforms/qoffscreen.dll`, `imageformats/qico.dll` | 6.12.0 | LGPL-3.0-only | https://www.qt.io , source: https://download.qt.io/official_releases/qt/6.12/ |
| Third-party code inside Qt (e.g. zlib, libpng, libjpeg, FreeType, HarfBuzz, PCRE2, double-conversion, md4c) | as shipped in Qt 6.12.0 | their own permissive licences (zlib, MIT, BSD, FTL, ...) | listed in "Licenses Used in Qt": https://doc.qt.io/qt-6/licenses-used-in-qt.html |
| Microsoft Visual C++ runtime DLLs shipped inside the PySide6 wheel (`msvcp140*.dll`, `concrt140.dll`) | as shipped | Microsoft Distributable Code | redistributed as part of the PySide6 wheel |

How the LGPL-3.0 is met:

- WhereIsMyGB only **links dynamically** to unmodified Qt, PySide6 and shiboken6. In
  the Python package they are separate distributions that pip installs and that you can
  replace with any compatible build.
- The Windows installer ships them as **separate files** in a PyInstaller onedir layout
  (never onefile, never statically linked), in the install folder
  `%LOCALAPPDATA%\Programs\WhereIsMyGB\_internal\`:
  - `PySide6\Qt6Core.dll`, `PySide6\Qt6Gui.dll`, `PySide6\Qt6Widgets.dll` (Qt 6.12.0),
  - `PySide6\plugins\platforms\qwindows.dll`, `qoffscreen.dll`,
    `PySide6\plugins\imageformats\qico.dll`,
  - `PySide6\QtCore.pyd`, `QtGui.pyd`, `QtWidgets.pyd`, `PySide6\pyside6.abi3.dll`
    (PySide6 6.12.0) and `shiboken6\Shiboken.pyd`, `shiboken6\shiboken6.abi3.dll`.

  **Replacing them:** close WhereIsMyGB, then overwrite these files with your own
  build of Qt 6.12 / PySide6 6.12 for 64-bit Windows built with MSVC (the same ABI as the
  official wheels, e.g. from `pip download PySide6-Essentials==6.12.0` or built from the
  sources above), keeping the file names and folders. WhereIsMyGB's Python code is in
  the archive inside `WhereIsMyGB-App.exe` and does not need to change; to relink against a
  different PySide6 version, build the app from this repository with
  `packaging/build_installer.py` (it takes the PySide6 version from `pyproject.toml`).
  Other Qt components (QML, networking, OpenGL software rendering, translations, image
  formats other than ICO) are left out of the installer because the window does not use
  them.
- The full texts of the GNU LGPL v3 and of the GNU GPL v3 it refers to are kept in
  [`packaging/licenses/LGPL-3.0.txt`](packaging/licenses/LGPL-3.0.txt) and
  [`packaging/licenses/GPL-3.0.txt`](packaging/licenses/GPL-3.0.txt) and are installed as
  `_internal\licenses\LGPL-3.0.txt` and `GPL-3.0.txt`, next to this file
  (`_internal\THIRD_PARTY_NOTICES.md`) and WhereIsMyGB's `_internal\LICENSE`. (The
  PySide6 wheels themselves only carry a commercial licence file in `licenses/`; their
  `.dist-info` metadata is installed too.) The window's "Diagnostics and about" page names
  the Qt and PySide6 versions in use and opens these files.
- The corresponding source code of these exact versions is available from the links
  above. WhereIsMyGB's own licence (MIT) does not restrict modification or reverse
  engineering for debugging such modifications.

## AI sub-categories: the local engine and the Claude add-on (ADR-0014)

AI sub-categories are **off by default**. The components below only run after the user
turns them on in the window's Settings page.

### Local AI engine (Windows installer only)

The installer puts the upstream [llama.cpp](https://github.com/ggml-org/llama.cpp) release
**b12360** (= v1.0.0, commit `2d8a325029`), Windows x64 CPU build
(`llama-b12360-bin-win-cpu-x64.zip`, SHA-256
`eae1726047e0eaa707b1302929d196c999b96c2f243b21aea6e93bcebacc4e17`), into
`%LOCALAPPDATA%\Programs\WhereIsMyGB\engine\`. Only `llama-server.exe` and what it loads are
installed: `llama-server-impl.dll`, `llama-common.dll`, `llama.dll`, `mtmd.dll`,
`ggml.dll`, `ggml-base.dll`, `libomp.dll` and the CPU backends `ggml-cpu-*.dll`. The files are
the unmodified upstream binaries (not signed by this project). The Python package and the
console exe zip do not contain them.

| Component | Version | Licence | Text in the install folder |
|---|---|---|---|
| llama.cpp and ggml (`llama-server.exe`, `llama*.dll`, `ggml*.dll`, `mtmd.dll`) | b12360 | MIT | `engine\LICENSE-llama.cpp.txt` (below) |
| LLVM OpenMP runtime (`libomp.dll`, shipped in the llama.cpp zip) | as shipped in b12360 | Apache-2.0 WITH LLVM-exception (older parts: University of Illinois/NCSA and MIT) | `engine\LICENSE-LLVM-OpenMP` (from the zip) |
| Microsoft Visual C++ runtime (`MSVCP140.dll`, `VCRUNTIME140.dll`, `VCRUNTIME140_1.dll`) | as shipped in the bundle | Microsoft Distributable Code | copies of the files the bundle already ships (see "Desktop GUI") |

llama.cpp licence (`packaging/licenses/llama.cpp-MIT.txt`, installed as
`engine\LICENSE-llama.cpp.txt`):

```text
MIT License

Copyright (c) 2023-2026 The ggml authors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### AI models (not bundled)

The local models are **not** part of the installer, the exe zip or the Python package.
When the user turns on the built-in AI and agrees on the download screen, the app downloads
one GGUF file from huggingface.co (pinned repository revision, size and SHA-256 in
`src/whereismygb/llm/models.py`) into its own data folder:

| Model | File | Licence | Source |
|---|---|---|---|
| Qwen3.5-2B (default with 8 GB RAM or more) | `Qwen3.5-2B-Q4_K_M.gguf` (1,280,835,840 bytes) | Apache-2.0 | https://huggingface.co/unsloth/Qwen3.5-2B-GGUF |
| Qwen3.5-0.8B (less than 8 GB RAM) | `Qwen3.5-0.8B-Q4_K_M.gguf` (532,517,120 bytes) | Apache-2.0 | https://huggingface.co/unsloth/Qwen3.5-0.8B-GGUF |

### Claude add-on: extra `cloud`

The window of the Windows installer bundles the official Anthropic SDK and the runtime
dependencies it pulls in (versions from `uv.lock`); `pip install "whereismygb[cloud]"`
installs the same. The installer's `whereismygb.exe`, the console exe zip and the plain
Python package do not contain them, except pydantic, pydantic-core, annotated-types,
typing-inspection and typing-extensions, which Typer also needs. Their licence texts are installed with their
`.dist-info` folders in `_internal\`.

| Component | Version | Licence | Pulled in by | Project |
|---|---|---|---|---|
| anthropic | 2.6.0 | Apache-2.0 (its vendored `httpx_aiohttp` code: its own notice in the package; `LICENSE-MIT` for MIT-licensed parts) | extra `cloud` | https://github.com/anthropics/anthropic-sdk-python |
| anyio | 4.16.0 | MIT | anthropic, httpx2 | https://github.com/agronholm/anyio |
| idna | 3.20 | BSD-3-Clause | anyio, httpx2 | https://github.com/kjd/idna |
| typing-extensions | 4.16.0 | PSF-2.0 | anthropic, pydantic | https://github.com/python/typing_extensions |
| docstring-parser | 0.18.0 | MIT | anthropic | https://github.com/rr-/docstring_parser |
| httpx2 | 2.16.2 | BSD-3-Clause | anthropic | https://pypi.org/project/httpx2/ |
| httpcore2 | 2.16.2 | BSD-3-Clause | httpx2 | https://pypi.org/project/httpcore2/ |
| h11 | 0.16.0 | MIT | httpcore2 | https://github.com/python-hyper/h11 |
| truststore | 0.10.5 | MIT | httpx2, httpcore2 | https://github.com/sethmlarson/truststore |
| jiter | 0.19.0 | MIT | anthropic | https://github.com/pydantic/jiter |
| opentelemetry-api | 1.45.2 | Apache-2.0 | anthropic | https://github.com/open-telemetry/opentelemetry-python |
| pydantic | 2.14.4 | MIT | anthropic, Typer | https://github.com/pydantic/pydantic |
| pydantic-core | 2.50.5 | MIT | pydantic | https://github.com/pydantic/pydantic-core |
| annotated-types | 0.8.0 | MIT | pydantic | https://github.com/annotated-types/annotated-types |
| typing-inspection | 0.4.5 | MIT | pydantic | https://github.com/pydantic/typing-inspection |
| sniffio | 1.3.1 | MIT OR Apache-2.0 | anthropic | https://github.com/python-trio/sniffio |

## Windows installer (Inno Setup)

`WhereIsMyGB-<version>-setup-x64.exe` and the uninstaller it installs
(`unins000.exe`) are built with [Inno Setup](https://jrsoftware.org/isinfo.php) 6.7.4.
Inno Setup is free software under its own licence ("Copyright (C) 1997-2026 Jordan
Russell. All rights reserved. Portions Copyright (C) 2000-2026 Martijn Laan. All rights
reserved."); redistributions in binary form must keep its copyright notice and web site
addresses where they are, which the setup program does in its "About Setup" box.
WhereIsMyGB does not modify Inno Setup. Full text:
https://github.com/jrsoftware/issrc/blob/is-6_7_4/license.txt

## Development-only tools (not distributed)

pytest, pytest-cov, pyfakefs, ruff, mypy, hypothesis, types-PyYAML, PyInstaller (build
tool), pefile, the Inno Setup compiler and their dependencies are used to develop, test and
build WhereIsMyGB and are not part of the wheel, the sdist or the exe.
