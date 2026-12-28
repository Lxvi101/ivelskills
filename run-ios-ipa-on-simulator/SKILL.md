---
name: run-ios-ipa-on-simulator
description: Convert a decrypted iOS .ipa/.app (App Store or enterprise build) so it installs and launches in the iOS Simulator on an Apple Silicon Mac, for dynamic analysis, reverse engineering, or just trying an app. Use whenever the user wants to "run an IPA in the simulator", "install an ipa on iOS Simulator", "get this iOS app running on a simulator", "convert an ipa to simulator", or wants to dynamically inspect a decrypted iOS app on a Mac (including over ssh to a build Mac). Covers platform patching, LC_VERSION_MIN conversion, simulator-safe entitlements, ad-hoc re-signing, and diagnosing dyld/launch crashes.
---

# Running an iOS IPA in the iOS Simulator

An App Store `.ipa` cannot be installed in the Simulator as-is. The Simulator only runs
binaries whose Mach-O load commands say `platform = iOS-simulator` and that are signed
ad-hoc, with shared frameworks signed consistently. This skill turns a **decrypted** device
`.app` into one that installs and launches, and tells you how to diagnose the crashes that
follow.

The work is iterative: patch → sign → launch with console → read the exact dyld/crash
reason → fix the cause. Do not guess; the Simulator prints precise reasons.

## Prerequisites (check first)

- Apple Silicon Mac (arm64) with Xcode and an installed iOS Simulator runtime
  (`xcrun simctl list runtimes`). The Mac may be a remote host reached over ssh.
- The IPA must be **decrypted** (`cryptid 0`). Store IPAs are FairPlay-encrypted and will
  crash on launch until decrypted (jailbroken/TrollStore device + `frida-ios-dump`/`bagbak`,
  or a known decrypted IPA). Verify with `ipa2sim.py survey`.
- A booted simulator, or pick one: `xcrun simctl list devices available` and
  `xcrun simctl boot <UDID>` (or use `booted` when only one is booted).
- ~1 GB free disk (the unpacked app is copied into the device container).

## Workflow

Work on a copy in a scratch directory on the Mac that runs the Simulator
(e.g. `scp` the IPA there, unzip to `<work>/Payload/App.app`). Never touch the original.

### 1. Unpack and survey

```bash
unzip -q -o app.ipa -d ipa
APP=ipa/Payload/App.app
python3 scripts/ipa2sim.py survey "$APP"
```

`survey` lists every Mach-O (main binary, `Frameworks/*.framework`, `PlugIns/*.appex`,
etc.) with its platform, `LC_VERSION_MIN_*` commands, encryption state and fat slices.
Stop and decrypt first if anything shows `ENCRYPTED`.

### 2. Patch platforms

```bash
python3 scripts/ipa2sim.py patch "$APP"
```

For every thin arm64 Mach-O:
- `LC_BUILD_VERSION.platform` 2 (iOS) → 7 (iOS-simulator); 3→8, 4→9, 11→12 likewise.
- `LC_VERSION_MIN_IPHONEOS` (a 16-byte command) is rewritten as a 24-byte
  `LC_BUILD_VERSION` with platform 7. The extra 8 bytes are written **into the zero
  padding after the load commands** — never make the file longer and never move section
  data, or every absolute offset (sections, `__LINKEDIT`, rebase opcodes) breaks.
  The script refuses if that padding is not zero.
- Fat/universal binaries are reported and skipped; thin them with `lipo` first.
- arm64e or x86_64 slices: keep the arm64 slice.

### 3. Choose entitlements

Extract the original entitlements to see what the app expects:

```bash
python3 scripts/ipa2sim.py entitlements "$APP" orig_entitlements.plist
plutil -p orig_entitlements.plist
```

**Do not install with the original device entitlements.** On the Simulator they make
launchd fail to spawn the process (`OS_REASON_EXEC`, error 163 "Process failed to
launch"). Start with only the app-group entitlements:

```xml
<key>com.apple.security.application-groups</key>
<array><string>group.…</string>…</array>
```

- Keep app groups even if the app seems to launch without them: a missing app-group
  container URL returns nil and commonly crashes the app on first scene creation
  (`attempt to insert nil object from objects[0]`).
- `get-task-allow`, `keychain-access-groups`, `aps-environment`, iCloud/CloudKit,
  associated-domains, VPN/network-extension, `application-identifier` and the like can each
  break spawn. Add entitlements back **one at a time**, relaunching after each, only when
  a concrete failure needs one. Simulator ignores provisioning profiles; ad-hoc
  entitlements work, but only those the simulator's launchd tolerates.

### 4. Sign everything ad-hoc

```bash
python3 scripts/ipa2sim.py sign "$APP" --entitlements ent_min.plist
```

`codesign --deep` skips nested code whose signature is already invalid after patching,
so the script signs every `.framework`/`.appex`/`.xpc`/`.app` deepest-first, then the root
app (entitlements go on the root executable), and verifies with
`codesign --verify --deep --strict`. Expect `VERIFY_OK` / no output on success.

### 5. Install, launch, observe

```bash
UDID=<udid>
xcrun simctl terminate "$UDID" <bundle-id> 2>/dev/null
xcrun simctl install "$UDID" "$APP"
xcrun simctl launch --console-pty "$UDID" <bundle-id>   # run in background, capture output
```

`--console-pty` is the fastest diagnostic: dyld errors and Objective-C/Swift exceptions
appear there verbatim. After ~5–10 s check whether it is still alive:

```bash
xcrun simctl spawn "$UDID" launchctl list | grep -i <bundle-id-fragment>
```

If it died, read the newest `~/Library/Logs/DiagnosticReports/<Executable>-*.ips`
(JSON after the first line) for `exception`, `termination.reasons`, `asi`, and the
faulting thread — see `references/troubleshooting.md` for the parser and the error→fix
table. Then go back to the step that caused it (patch, entitlements, or signing), re-sign
and relaunch. Do not re-install unless the app bundle changed.

To see the screen without a display (and when the Simulator GUI app is not available):

```bash
xcrun simctl io "$UDID" screenshot shot.png
swift scripts/ocr.swift shot.png        # Vision OCR, prints on-screen text
```

Note: a system alert (e.g. Apple Account sign-in) may overlay the app; it is not a crash.
There is no `simctl` tap/click command; if the Simulator GUI is unavailable, dismiss alerts
with AppleScript/cliclick only if the GUI is actually running, otherwise accept the overlay
and judge from logs/OCR.

### 6. Verify

Success = the process stays alive across several seconds, logs show app activity
(networking, analytics), and the screenshot shows app UI. Report honestly what works and
what does not (e.g. extensions untested, Apple Account prompt overlaying).

## What "works for any app" means

This procedure is general for **decrypted, arm64, non-fat iOS apps**, but not universal:

- **Works**: the majority of large UIKit/Swift apps (verified on Documents by Readdle
  8.22.7, ~430 MB, 110 Mach-Os, 70+ frameworks, 40 app extensions).
- **Needs extra work**: fat binaries (thin first), `LC_VERSION_MIN_*` (script handles),
  encrypted IPAs (decrypt first), apps that require keychain-access-groups or iCloud
  (add entitlements carefully), jailbreak/anti-tamper checks, apps shipping their own
  device-only dylibs missing from the Simulator runtime, `arm64e` slices.
- **Will not behave 1:1 on Simulator**: hardware features (camera, cellular, NFC, Apple Pay,
  real push, VPN/packet-tunnel extensions, some Metal/GPU features), app extensions and
  widgets (must be converted and are only exercised when the host triggers them), Keychain
  access groups / CloudKit without the original entitlements. For full 1:1 runtime
  behavior a real device + Frida (or Corellium) is the better target; use the Simulator for
  fast static/dynamic exploration, UI, networking, and most logic.
- **Other architectures**: Apple Silicon Simulator runs arm64; Intel Macs need x86_64
  simulator slices which device IPAs do not contain.

## Bundled files

- `scripts/ipa2sim.py` — survey/patch/sign/entitlements, stdlib only.
- `scripts/ocr.swift` — Vision OCR on a Simulator screenshot.
- `references/troubleshooting.md` — exact error strings, crash-report parser, root causes.
