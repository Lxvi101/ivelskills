#!/usr/bin/env python3
"""Convert a decrypted iOS device .app bundle so it can install and run in the iOS Simulator.

Usage:
  ipa2sim.py survey <App.app>
  ipa2sim.py patch  <App.app>
  ipa2sim.py sign   <App.app> [--entitlements plist]
  ipa2sim.py all    <App.app> [--entitlements plist]
  ipa2sim.py entitlements <App.app> <out.plist>

Stdlib only. Run on the Mac that hosts the Simulator (or via ssh to it).
The app directory is modified in place, so work on a copy of the unzipped IPA.
"""
import os
import plistlib
import shutil
import struct
import subprocess
import sys

MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
LC_SEGMENT_64 = 0x19
LC_VERSION_MIN_MACOSX = 0x24
LC_VERSION_MIN_IPHONEOS = 0x25
LC_VERSION_MIN_TVOS = 0x27
LC_VERSION_MIN_WATCHOS = 0x28
LC_BUILD_VERSION = 0x32
LC_ENCRYPTION_INFO_64 = 0x2C

PLATFORM_MACOS = 1
PLATFORM_IOS = 2
PLATFORM_TVOS = 3
PLATFORM_WATCHOS = 4
PLATFORM_IOSSIMULATOR = 7
PLATFORM_TVOSSIMULATOR = 8
PLATFORM_WATCHOSSIMULATOR = 9
PLATFORM_VISIONOS = 11
PLATFORM_VISIONOSSIMULATOR = 12

# version-min command -> (current platform label, simulator platform)
VERMIN_TO_SIM = {
    LC_VERSION_MIN_IPHONEOS: (PLATFORM_IOS, PLATFORM_IOSSIMULATOR),
    LC_VERSION_MIN_TVOS: (PLATFORM_TVOS, PLATFORM_TVOSSIMULATOR),
    LC_VERSION_MIN_WATCHOS: (PLATFORM_WATCHOS, PLATFORM_WATCHOSSIMULATOR),
}
PLATFORM_NAMES = {
    1: "macOS", 2: "iOS", 3: "tvOS", 4: "watchOS", 5: "bridgeOS", 6: "MacCatalyst",
    7: "iOS-simulator", 8: "tvOS-simulator", 9: "watchOS-simulator", 10: "DriverKit",
    11: "visionOS", 12: "visionOS-simulator",
}
SIM_PLATFORMS = {7, 8, 9, 12}


def is_thin_macho(path):
    try:
        with open(path, "rb") as fh:
            head = fh.read(4)
    except OSError:
        return False
    return len(head) == 4 and struct.unpack("<I", head)[0] == MH_MAGIC_64


def parse_macho(path):
    """Return dict with header fields, load commands, and file bytes."""
    with open(path, "rb") as fh:
        data = fh.read()
    magic = struct.unpack_from("<I", data, 0)[0]
    if magic != MH_MAGIC_64:
        return None
    _, cputype, cpusubtype, filetype, ncmds, sizeofcmds, flags, _ = struct.unpack_from("<IIIIIIII", data, 0)
    if 32 + sizeofcmds > len(data):
        return None
    cmds = []
    pos = 32
    for _i in range(ncmds):
        if pos + 8 > 32 + sizeofcmds:
            break
        cmd, cmdsize = struct.unpack_from("<II", data, pos)
        if cmdsize < 8 or pos + cmdsize > 32 + sizeofcmds:
            return None
        cmds.append((pos, cmd, cmdsize))
        pos += cmdsize
    return {
        "data": data, "ncmds": ncmds, "sizeofcmds": sizeofcmds, "filetype": filetype,
        "flags": flags, "cputype": cputype, "cmds": cmds, "end": pos,
    }


def macho_files(root):
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            p = os.path.join(dp, f)
            if is_thin_macho(p):
                yield p


def survey(root):
    counts = {"ok": 0, "device": 0, "vermin": 0, "ciphered": 0, "fat": 0, "other": 0}
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            p = os.path.join(dp, f)
            try:
                with open(p, "rb") as fh:
                    head = fh.read(8)
            except OSError:
                continue
            if len(head) < 8:
                continue
            magic = struct.unpack_from("<I", head, 0)[0]
            if magic in (FAT_MAGIC, FAT_MAGIC_64):
                counts["fat"] += 1
                print("FAT (universal binary, needs slice handling):", os.path.relpath(p, root))
                continue
            m = parse_macho(p)
            if not m:
                continue
            rel = os.path.relpath(p, root)
            platforms, vermins, crypt = [], [], None
            for pos, cmd, cmdsize in m["cmds"]:
                if cmd == LC_BUILD_VERSION:
                    plat, minos, sdk, _ntools = struct.unpack_from("<IIII", m["data"], pos + 8)
                    platforms.append(plat)
                elif cmd in VERMIN_TO_SIM:
                    vermins.append(cmd)
                elif cmd == LC_ENCRYPTION_INFO_64:
                    crypt = struct.unpack_from("<I", m["data"], pos + 16)[0]
                    if crypt:
                        counts["ciphered"] += 1
                        print("ENCRYPTED (cryptid=%d, decrypt first):" % crypt, rel)
            bad = [p for p in platforms if p not in SIM_PLATFORMS]
            if bad:
                counts["device"] += 1
                print("device platform %s:" % [PLATFORM_NAMES.get(p, p) for p in bad], rel)
            elif vermins:
                counts["vermin"] += 1
                print("LC_VERSION_MIN_* (needs conversion):", rel)
            elif platforms:
                counts["ok"] += 1
            else:
                counts["other"] += 1
                print("no platform load command (unusual):", rel)
    print("summary:", counts)
    return counts


def patch(root):
    patched = converted = skipped = 0
    for p in macho_files(root):
        m = parse_macho(p)
        if not m:
            continue
        data = bytearray(m["data"])
        rel = os.path.relpath(p, root)
        changed_platform = False
        for pos, cmd, cmdsize in m["cmds"]:
            if cmd == LC_BUILD_VERSION:
                plat, minos, sdk, _ntools = struct.unpack_from("<IIII", data, pos + 8)
                if plat == PLATFORM_IOS:
                    struct.pack_into("<I", data, pos + 8, PLATFORM_IOSSIMULATOR)
                    changed_platform = True
                    patched += 1
                elif plat == PLATFORM_TVOS:
                    struct.pack_into("<I", data, pos + 8, PLATFORM_TVOSSIMULATOR)
                    changed_platform = True
                    patched += 1
                elif plat == PLATFORM_WATCHOS:
                    struct.pack_into("<I", data, pos + 8, PLATFORM_WATCHOSSIMULATOR)
                    changed_platform = True
                    patched += 1
                elif plat == PLATFORM_VISIONOS:
                    struct.pack_into("<I", data, pos + 8, PLATFORM_VISIONOSSIMULATOR)
                    changed_platform = True
                    patched += 1
                elif plat not in SIM_PLATFORMS:
                    print("WARN unhandled platform %d (%s):" % (plat, PLATFORM_NAMES.get(plat, "?")), rel)
        # Replace LC_VERSION_MIN_* with LC_BUILD_VERSION by rewriting the load-command
        # region IN PLACE (24-byte command > 16-byte command). The 8 extra bytes must fit
        # in the zero padding between the load commands and the first section, otherwise
        # every absolute file offset in the file would shift.
        cmds_region = bytes(data[32:32 + m["sizeofcmds"]])
        out = b""
        n_conv = 0
        for pos, cmd, cmdsize in m["cmds"]:
            rel_pos = pos - 32
            if cmd in VERMIN_TO_SIM:
                _cur, sim_plat = VERMIN_TO_SIM[cmd]
                minos, sdk = struct.unpack_from("<II", cmds_region, rel_pos + 8)
                out += struct.pack("<IIIIII", LC_BUILD_VERSION, 24, sim_plat, minos, sdk, 0)
                n_conv += 1
            else:
                out += cmds_region[rel_pos:rel_pos + cmdsize]
        if n_conv:
            old_end = 32 + m["sizeofcmds"]
            new_end = old_end + 8 * n_conv
            if new_end > len(data):
                print("FAIL no room to grow load commands:", rel)
                skipped += 1
                continue
            padding = bytes(data[old_end:new_end])
            if any(b != 0 for b in padding):
                print("FAIL non-zero bytes after load commands, cannot convert in place:", rel)
                skipped += 1
                continue
            data[32:32 + len(out)] = out
            struct.pack_into("<I", data, 20, m["sizeofcmds"] + 8 * n_conv)
            converted += 1
        if changed_platform or n_conv:
            with open(p, "wb") as fh:
                fh.write(data)
            print("patched:", rel)
    print("platform patched: %d, version-min converted: %d, skipped: %d" % (patched, converted, skipped))


def run(cmd, check=True):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if check and r.returncode != 0:
        raise SystemExit("command failed (%d): %s\n%s" % (r.returncode, " ".join(cmd), r.stdout[-2000:]))
    return r.stdout


def bundle_dirs(root):
    """Nested code bundles, deepest first, excluding the root bundle itself."""
    found = []
    for dp, dn, _fn in os.walk(root):
        for d in dn:
            if d.endswith((".framework", ".appex", ".xpc", ".app")):
                found.append(os.path.join(dp, d))
    found.sort(key=lambda p: p.count(os.sep), reverse=True)
    return found


def sign(root, entitlements=None):
    # codesign --deep silently skips nested code whose signature is already invalid after
    # patching. Sign every nested bundle deepest-first, then the root bundle.
    for b in bundle_dirs(root):
        run(["codesign", "--force", "--sign", "-", b])
    cmd = ["codesign", "--force", "--sign", "-"]
    if entitlements:
        cmd += ["--entitlements", entitlements]
    cmd.append(root)
    out = run(cmd).strip()
    if out:
        print(out.splitlines()[-1])
    run(["codesign", "--verify", "--deep", "--strict", root])
    print("codesign verify --deep --strict: OK")


def dump_entitlements(app, out):
    r = subprocess.run(["codesign", "-d", "--entitlements", ":-", app],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    with open(out, "wb") as fh:
        fh.write(r.stdout)
    print("wrote", out, len(r.stdout), "bytes")


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        raise SystemExit(2)
    action, app = sys.argv[1], sys.argv[2]
    if not os.path.isdir(app):
        raise SystemExit("not a directory: " + app)
    ent = None
    if "--entitlements" in sys.argv:
        ent = sys.argv[sys.argv.index("--entitlements") + 1]
    if action == "survey":
        survey(app)
    elif action == "patch":
        patch(app)
    elif action == "sign":
        sign(app, ent)
    elif action == "entitlements":
        dump_entitlements(app, sys.argv[3])
    elif action == "all":
        survey(app)
        patch(app)
        sign(app, ent)
    else:
        print(__doc__)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
