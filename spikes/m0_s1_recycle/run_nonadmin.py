"""M0-S1 spike: run the non-admin experiments E1-E7 and write results.json next to this file.

    python run_nonadmin.py --sandbox <dir> [--out results.json]

Every dummy is created under --sandbox and named 'stadv-s1-dummy-*'. Each probe runs in its own
process (probe.py) so COM state never leaks between runs. Anything that is still on disk after a
run (refused / cancelled) is removed again; things that landed in the Recycle Bin are left there
and listed in results.json ("recycled_items") so the user can empty them manually.

E1 file, E2 directory tree, E3 SUBST drive, E4 path > 260, E5 dir with descendant > 260,
E6 PreDeleteItem cancel semantics, E7 open handles (DESIGN 4.3 canonical() style) during recycle.
Must be run NON-elevated. Does not touch the registry.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import string
import subprocess
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
PROBE = os.path.join(HERE, "probe.py")
METHODS = ["ifo", "send2trash", "shfileop"]


def ext(p: str) -> str:
    return p if p.startswith("\\\\?\\") else "\\\\?\\" + os.path.abspath(p)


def mkfile(path: str, size: int = 64) -> str:
    os.makedirs(ext(os.path.dirname(path)), exist_ok=True)
    with open(ext(path), "wb") as f:
        f.write(b"stadv-s1 dummy\n" + b"x" * max(0, size - 15))
    return path


def mktree(root: str) -> str:
    mkfile(os.path.join(root, "stadv-s1-dummy-a.txt"))
    mkfile(os.path.join(root, "stadv-s1-dummy-sub", "stadv-s1-dummy-b.txt"))
    mkfile(os.path.join(root, "stadv-s1-dummy-sub", "stadv-s1-dummy-sub2", "stadv-s1-dummy-c.bin"), 4096)
    return root


def max_desc_len(path: str) -> int:
    """Length (without the long-path prefix) of the longest path at or below `path`."""
    best = len(path)
    for dirpath, dirs, files in os.walk(ext(path)):
        for n in dirs + files:
            best = max(best, len(os.path.join(dirpath, n)) - 4)
    return best


def pad_file(dirpath: str, prefix: str, total_len: int, suffix: str = ".txt") -> str:
    """Create a file whose full path has exactly total_len characters."""
    fill = total_len - len(dirpath) - 1 - len(prefix) - len(suffix)
    if fill < 1:
        raise ValueError("directory too long for requested length")
    p = os.path.join(dirpath, prefix + "P" * fill + suffix)
    assert len(p) == total_len
    return mkfile(p)


def uid() -> str:
    return uuid.uuid4().hex[:6]


def probe(method: str, target: str, *extra: str) -> dict:
    real = target[4:] if target.startswith("\\\\?\\") else target
    mdl = max_desc_len(real) if os.path.isdir(ext(real)) else None
    cmd = [sys.executable, PROBE, "--method", method, "--target", target, *extra]
    cp = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    try:
        res = json.loads(cp.stdout)
    except json.JSONDecodeError:
        res = {"verdict": "probe-crashed", "stdout": cp.stdout[-4000:]}
    if cp.stderr.strip():
        res["probe_stderr"] = cp.stderr[-4000:]
    if mdl is not None:
        res["max_desc_len"] = mdl
    return res


def remove_leftover(path: str) -> str | None:
    p = ext(path)
    if not os.path.lexists(p):
        return None
    if os.path.isdir(p) and not os.path.islink(p):
        shutil.rmtree(p)
    else:
        os.remove(p)
    return path


def summarize(exp: str, case: str, res: dict) -> dict:
    op = res.get("op", {}) or {}
    pre = [e for e in op.get("events", []) if e.get("event") == "PreDeleteItem"]
    post = [e for e in op.get("events", []) if e.get("event") == "PostDeleteItem"]
    po = op.get("PerformOperations")
    return {
        "exp": exp, "case": case, "method": res.get("method"), "target_len": res.get("target_len"),
        "max_desc_len": res.get("max_desc_len"), "sink_mode": (res.get("op") or {}).get("sink_mode"),
        "verdict": res.get("verdict"),
        "pre_flags": [e["flags"] for e in pre],
        "pre_recycle_bit": [e["recycle_if_possible"] for e in pre],
        "post_newly_null": [e["psiNewlyCreated_is_null"] for e in post],
        "post_hr": [e.get("hrDelete_name") for e in post],
        "post_newly": [e.get("psiNewlyCreated") for e in post],
        "perform": po, "aborted": op.get("GetAnyOperationsAborted"),
        "create_item_error": op.get("com_error"),
        "send2trash": {k: op.get(k) for k in ("raised", "exception")} if res.get("method") == "send2trash" else None,
        "shfileop": {k: op.get(k) for k in ("return", "return_name", "fAnyOperationsAborted")}
        if res.get("method") == "shfileop" else None,
        "bin_entries": [
            {k: e.get(k) for k in ("bin_dir", "i_file", "r_exists", "original_path", "matches_target")}
            for e in res.get("new_bin_entries", [])
        ],
        "shell_bin_matches": (res.get("shell_recycle_bin") or {}).get("matches"),
    }


def free_drive_letter() -> str:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mask = k32.GetLogicalDrives()
    buf = ctypes.create_unicode_buffer(1024)
    for letter in reversed(string.ascii_uppercase[3:]):  # Z..D
        if mask & (1 << (ord(letter) - 65)):
            continue
        if k32.QueryDosDeviceW(f"{letter}:", buf, 1024):
            continue
        return letter
    raise RuntimeError("no free drive letter")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sandbox", required=True)
    ap.add_argument("--out", default=os.path.join(HERE, "results.json"))
    ap.add_argument("--only", help="comma-separated experiment ids, e.g. E1,E3")
    args = ap.parse_args()
    sb = os.path.abspath(args.sandbox)
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        root = os.environ.get(var)
        if root and (sb.casefold() + "\\").startswith(os.path.abspath(root).casefold() + "\\"):
            raise SystemExit(f"refusing: sandbox is inside the OneDrive sync root ({var})")
    if os.path.commonpath([sb.casefold(), HERE.casefold()]) == HERE.casefold():
        raise SystemExit("refusing: sandbox must not be inside the repository")
    os.makedirs(sb, exist_ok=True)
    only = set(args.only.split(",")) if args.only else None

    runs: list[dict] = []
    full: list[dict] = []
    leftovers: list[str] = []
    notes: dict = {}

    def record(exp: str, case: str, res: dict, cleanup: str | None):
        if cleanup and os.path.lexists(ext(cleanup)) and os.path.isdir(ext(cleanup)):
            # refused directory: check nothing inside was destroyed before the abort
            res["files_left_after"] = sum(len(f) for _, _, f in os.walk(ext(cleanup)))
        full.append({"exp": exp, "case": case, "result": res})
        runs.append(summarize(exp, case, res))
        print(f"{exp:4} {case:42} {res.get('method',''):11} -> {res.get('verdict')}", flush=True)
        if cleanup:
            r = remove_leftover(cleanup)
            if r:
                leftovers.append(r)

    def want(e: str) -> bool:
        return only is None or e in only

    # E1: small file on C:
    if want("E1"):
        d = os.path.join(sb, "e1")
        for m in METHODS:
            t = mkfile(os.path.join(d, f"stadv-s1-dummy-E1-{m}-{uid()}.txt"))
            record("E1", "file", probe(m, t), t)

    # E2: small directory tree
    if want("E2"):
        d = os.path.join(sb, "e2")
        for m in METHODS:
            t = mktree(os.path.join(d, f"stadv-s1-dummy-E2-{m[0]}{uid()}"))
            record("E2", "dir tree", probe(m, t), t)

    # E3: SUBST drive pointing into the sandbox
    if want("E3"):
        root = os.path.join(sb, "e3s")
        os.makedirs(root, exist_ok=True)
        letter = free_drive_letter()
        drive = f"{letter}:"
        extra_bin = os.path.join(root, "$Recycle.Bin")
        notes["E3"] = {"letter": drive, "subst_target": root}
        cp = subprocess.run(["subst", drive, root], capture_output=True, text=True)
        notes["E3"]["subst_rc"] = cp.returncode
        try:
            if cp.returncode != 0:
                raise RuntimeError(f"subst failed: {cp.stdout} {cp.stderr}")
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            buf = ctypes.create_unicode_buffer(1024)
            n = k32.QueryDosDeviceW(drive, buf, 1024)
            notes["E3"]["QueryDosDeviceW"] = buf.value if n else None
            cases = [(m, "observe") for m in METHODS] + [("ifo", "enforce"), ("ifo", "post-abort")]
            for m, mode in cases:
                name = f"stadv-s1-dummy-E3-{m}-{mode}-{uid()}.txt"
                real = mkfile(os.path.join(root, name))
                ex = ["--sink-mode", mode] if m == "ifo" else []
                res = probe(m, f"{drive}\\{name}", *ex)
                record("E3", f"subst file ({mode})" if m == "ifo" else "subst file", res, real)
            # directory through SUBST
            for m, mode in [(m, "observe") for m in METHODS] + [("ifo", "enforce"), ("ifo", "post-abort")]:
                dname = f"stadv-s1-dummy-E3d-{m[0]}{mode[:2]}{uid()}"
                real = mktree(os.path.join(root, dname))
                ex = ["--sink-mode", mode] if m == "ifo" else []
                res = probe(m, f"{drive}\\{dname}", *ex)
                record("E3", f"subst dir tree ({mode})" if m == "ifo" else "subst dir tree", res, real)
            # the design's way: canonicalize the SUBST path first, then recycle the canonical path
            name = f"stadv-s1-dummy-E3c-{uid()}.txt"
            real = mkfile(os.path.join(root, name))
            cp2 = subprocess.run(
                [sys.executable, "-c", "import json,sys,probe;print(json.dumps(probe.final_path(sys.argv[1])))",
                 f"{drive}\\{name}"], capture_output=True, text=True, cwd=HERE,
            )
            canon = json.loads(cp2.stdout)
            notes["E3"]["canonical_of_subst_item"] = canon
            record("E3", "subst item via canonical path (design)",
                   probe("ifo", canon["canonical"], "--sink-mode", "design"), real)
            notes["E3"]["subst_root_recycle_bin_exists"] = os.path.lexists(extra_bin)
        finally:
            d = subprocess.run(["subst", drive, "/D"], capture_output=True, text=True)
            notes["E3"]["subst_delete_rc"] = d.returncode
            notes["E3"]["subst_after"] = subprocess.run(["subst"], capture_output=True, text=True).stdout

    # E4: file whose full path is > 260 chars
    if want("E4"):
        base = os.path.join(sb, "e4")
        deep = base
        i = 0
        while len(deep) < 230:
            deep = os.path.join(deep, f"stadv-s1-dummy-seg{i:02d}-" + "L" * 20)
            i += 1
        os.makedirs(ext(deep), exist_ok=True)
        notes["E4"] = {"deep_dir_len": len(deep)}
        for m in METHODS:
            for form in ("plain", "ext"):
                t = mkfile(os.path.join(deep, f"stadv-s1-dummy-E4-{m}-{form}-{uid()}-" + "N" * 30 + ".txt"))
                arg = ext(t) if form == "ext" else t
                record("E4", f"file>260 ({form}, len={len(t)})", probe(m, arg), t)
        for mode in ("enforce", "post-abort"):
            t = mkfile(os.path.join(deep, f"stadv-s1-dummy-E4-ifo-{mode}-{uid()}-" + "N" * 30 + ".txt"))
            record("E4", f"file>260 (plain, len={len(t)}) {mode}", probe("ifo", t, "--sink-mode", mode), t)
        remove_leftover(base)  # empty deep dir chain

    # E5: directory (< 260) whose descendant path is > 260
    if want("E5"):
        base = os.path.join(sb, "e5")
        cases = [(m, "observe") for m in METHODS] + [("ifo", "enforce"), ("ifo", "post-abort"), ("ifo", "design")]
        for m, mode in cases:
            top = os.path.join(base, f"stadv-s1-dummy-E5-{m}-{mode}-{uid()}")
            deep = top
            i = 0
            while len(deep) < 250:
                deep = os.path.join(deep, f"stadv-s1-dummy-d{i:02d}-" + "D" * 20)
                i += 1
            mkfile(os.path.join(top, "stadv-s1-dummy-short.txt"))
            leaf = mkfile(os.path.join(deep, "stadv-s1-dummy-deep-" + "F" * 30 + ".txt"))
            ex = ["--sink-mode", mode] if m == "ifo" else []
            res = probe(m, top, *ex)
            res["e5_top_len"] = len(top)
            res["e5_deepest_len"] = len(leaf)
            record("E5", f"dir {len(top)}ch, desc {len(leaf)}ch ({mode})", res, top)
        remove_leftover(base)

    # E4b/E5b: exact MAX_PATH threshold (file length / deepest-descendant length 256..262)
    if want("E4b"):
        d = os.path.join(sb, "e4b")
        os.makedirs(d, exist_ok=True)
        for n in range(256, 263):
            for m in ("ifo", "shfileop"):
                t = pad_file(d, f"stadv-s1-dummy-E4b-{n}-{m[0]}{uid()}-", n)
                record("E4b", f"file len={n}", probe(m, t), t)
        remove_leftover(d)
    if want("E5b"):
        d = os.path.join(sb, "e5b")
        for n in range(256, 263):
            for m in ("ifo", "shfileop"):
                top = os.path.join(d, f"stadv-s1-dummy-E5b-{n}-{m[0]}{uid()}")
                mkfile(os.path.join(top, "stadv-s1-dummy-short.txt"))
                pad_file(os.path.join(top, "stadv-s1-dummy-sub"), "stadv-s1-dummy-deep-", n)
                record("E5b", f"dir {len(top)}ch, deepest={n}", probe(m, top), top)
        remove_leftover(d)

    # E6: PreDeleteItem cancel semantics (IFileOperation only)
    if want("E6"):
        d = os.path.join(sb, "e6")
        for mode in ("return-abort", "raise-abort", "raise-cancelled", "enforce"):
            t = mkfile(os.path.join(d, f"stadv-s1-dummy-E6-{mode}-{uid()}.txt"))
            record("E6", f"sink {mode}", probe("ifo", t, "--sink-mode", mode), t)
        # same on a directory: does cancelling the top item stop the children?
        t = mktree(os.path.join(d, f"stadv-s1-dummy-E6d-{uid()}"))
        record("E6", "sink raise-abort (dir tree)", probe("ifo", t, "--sink-mode", "raise-abort"), t)

    # E7: open handles held during the operation (the "ancestor handle blocks rename?" question)
    if want("E7"):
        d = os.path.join(sb, "e7")
        os.makedirs(d, exist_ok=True)
        for m in ("ifo", "shfileop"):
            t = mktree(os.path.join(d, f"stadv-s1-dummy-E7p-{m[0]}{uid()}"))
            record("E7", "dir; handle on PARENT dir", probe(m, t, "--hold-handle", d), t)
            t = mktree(os.path.join(d, f"stadv-s1-dummy-E7s-{m[0]}{uid()}"))
            record("E7", "dir; handle on TARGET dir", probe(m, t, "--hold-handle", t), t)
            t = mktree(os.path.join(d, f"stadv-s1-dummy-E7c-{m[0]}{uid()}"))
            child = os.path.join(t, "stadv-s1-dummy-a.txt")
            record("E7", "dir; handle on CHILD file", probe(m, t, "--hold-handle", child), t)
            t = mkfile(os.path.join(d, f"stadv-s1-dummy-E7f-{m[0]}{uid()}.txt"))
            record("E7", "file; handle on TARGET file", probe(m, t, "--hold-handle", t), t)

    # remove now-empty experiment folders
    for sub in ("e1", "e2", "e3s", "e4", "e4b", "e5", "e5b", "e6", "e7"):
        p = os.path.join(sb, sub)
        if os.path.isdir(ext(p)):
            try:
                os.rmdir(ext(p))
            except OSError:
                notes.setdefault("not_empty_after_run", []).append(p)

    recycled = []
    for f in full:
        for e in f["result"].get("new_bin_entries", []):
            if e.get("matches_target") and e.get("r_exists"):
                recycled.append({"exp": f["exp"], "original_path": e["original_path"],
                                 "bin": e["bin_dir"], "r_file": "$R" + e["i_file"][2:]})
    out = {
        "spike": "M0-S1 non-admin", "sandbox": sb, "notes": notes, "summary": runs,
        "recycled_items": recycled, "leftovers_removed": leftovers, "raw": full,
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
