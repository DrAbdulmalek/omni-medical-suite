#!/usr/bin/env python3
"""audit_lfs_core.py — جوهر تدقيق اتساق LFS (يستدعى من audit-lfs-coverage.sh).

يفحص كائنات HEAD مقابل أنماط .gitattributes عبر git check-attr (الدلالات الرسمية).
"""
import os
import subprocess
import sys

POINTER_PREFIX = b"version https://git-lfs.github.com/spec/v1"
STRICT = os.environ.get("GIT_AUDIT_STRICT", "0") == "1"


def git(*args, binary=False):
    out = subprocess.run(["git", *args], capture_output=True, check=True)
    return out.stdout if binary else out.stdout.decode("utf-8", "replace")


def main(root):
    os.chdir(root)
    if not os.path.exists(".gitattributes"):
        print("ERROR: .gitattributes not found", file=sys.stderr)
        return 1
    if "filter=lfs" not in open(".gitattributes", encoding="utf-8").read():
        print("No LFS patterns in .gitattributes — nothing to audit.")
        return 0

    print("=== Git LFS Consistency Audit ===")
    print(f"Repo: {root}")
    print()
    pats = [l.split()[0] for l in open(".gitattributes", encoding="utf-8")
            if l.strip() and not l.strip().startswith("#") and "filter=lfs" in l]
    print("--- LFS patterns (%d) ---" % len(pats))
    for p in pats[:30]:
        print(" ", p)
    print()

    # 1) جرد كائنات HEAD: hash، size، path
    rows = []  # (hash, size, path)
    for line in git("ls-tree", "-r", "-l", "HEAD").splitlines():
        meta, _, path = line.partition("\t")
        parts = meta.split()
        if len(parts) < 4 or parts[1] != "blob":
            continue
        rows.append((parts[2], int(parts[3]), path))

    # 2) أي المسارات يعلنها filter=lfs؟ عبر check-attr (دلالات gitattributes الرسمية)
    # مع --stdin تُقرأ المسارات من stdin (NUL-delimited بسبب -z)
    paths = [r[2] for r in rows]
    paths_in = b"\0".join(p.encode("utf-8") for p in paths) + b"\0"
    raw = subprocess.run(["git", "check-attr", "filter", "--stdin", "-z", "--"],
                         input=paths_in, capture_output=True, check=True).stdout
    lfs_paths = set()
    # الصيغة NUL-delimited: path NUL filter NUL value NUL (بالتكرار لكل مسار)
    toks = raw.split(b"\0")
    i = 0
    while i + 2 < len(toks):
        p, attr, val = toks[i], toks[i + 1], toks[i + 2]
        if attr == b"filter" and val == b"lfs":
            lfs_paths.add(p.decode("utf-8", "replace"))
        i += 3

    inconsistent = pointers_ok = large_real = 0

    def blob_prefix(h):
        return subprocess.run(["git", "cat-file", "blob", h], capture_output=True,
                              check=True).stdout[:42]

    for h, size, path in rows:
        if path in lfs_paths:
            if size < 400:
                if blob_prefix(h) == POINTER_PREFIX:
                    pointers_ok += 1
                else:
                    print(f"INCONSISTENT (filter=lfs declared but stored blob is real): {path}")
                    inconsistent += 1
            else:
                print(f"INCONSISTENT (filter=lfs declared but stored blob is real, {size}B): {path}")
                inconsistent += 1
        else:
            if size < 400 and blob_prefix(h) == POINTER_PREFIX:
                print(f"INCONSISTENT (stored pointer but no LFS pattern covers it): {path}")
                inconsistent += 1
            elif size > 1_048_576:
                print(f"INFO (real content >1MB, intentionally not LFS): {path} ({size//1024}KB)")
                large_real += 1

    print()
    print("=== Summary ===")
    print(f"LFS-declared paths:      {len(lfs_paths)}")
    print(f"Consistent LFS pointers: {pointers_ok}")
    print(f"Inconsistencies found:   {inconsistent}")
    print(f"Large real files (info): {large_real}")
    print()
    if STRICT and inconsistent:
        print(f"STRICT: failing due to {inconsistent} inconsistency(ies).", file=sys.stderr)
        return 1
    print("Audit passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
