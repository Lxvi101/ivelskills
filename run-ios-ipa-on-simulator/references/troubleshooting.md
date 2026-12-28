# Troubleshooting: iOS IPA on Simulator

Every error below was observed while getting Documents by Readdle 8.22.7 running on an
iPhone 17 Pro simulator (iOS 27.0, Xcode 27). The Simulator reports the exact reason —
read it before changing anything.

## How to read the failure

1. Launch with console and capture output:
   ```bash
   (xcrun simctl launch --console-pty "$UDID" <bundle-id> > console.log 2>&1 &)
   sleep 8; pkill -f "simctl launch --console-pty"
   head -c 2500 console.log
   ```
   dyld errors look like `dyld[NN]: Library not loaded: … Reason: tried: … (have 'iOS', need
   'iOS-simulator')` or `(code signature …)`.
2. If the process dies, read the crash report:
   ```python
   python3 - INSPECT.ips <<'EOF'
   import json, sys
   d = json.loads(open(sys.argv[1]).read().split("\n", 1)[1])
   print(d.get("exception")); print(d.get("termination")); print("asi", d.get("asi"))
   imgs = d.get("usedImages", [])
   def show(th, n=25):
       for fr in th["frames"][:n]:
           im = imgs[fr["imageIndex"]] if fr.get("imageIndex") is not None else {}
           print(hex(fr.get("imageOffset", 0)), im.get("name"), fr.get("symbol"))
   if "lastExceptionBacktrace" in d:
       print("lastExceptionBacktrace"); show({"frames": d["lastExceptionBacktrace"]})
   show(d["threads"][d.get("faultingThread", 0)], 12)
   EOF
   ```
   Reports live in `~/Library/Logs/DiagnosticReports/<Executable>-<date>-<time>.ips`.
3. For launch failures that never create a process, the Simulator log names the OS reason:
   ```bash
   xcrun simctl spawn "$UDID" log show --last 30s --style compact | grep -i -E "readdle|<bundle-id>|xpcproxy exited|OS_REASON"
   ```
   `xpcproxy exited due to OS_REASON_EXEC … namespace: 9 code: 0x8` or a runningboard
   `job failed to spawn` → exec rejected the Mach-O (platform still device, or entitlements
   the Simulator refuses).

## Error → cause → fix

| Symptom | Cause | Fix |
| --- | --- | --- |
| `Library not loaded: @rpath/F.framework/F` … `(mach-o file …, but incompatible platform (have 'iOS', need 'iOS-simulator'))` | Some binary still has device platform. Often a dependency whose load command is `LC_VERSION_MIN_IPHONEOS` rather than `LC_BUILD_VERSION`, so a naive `platform 2→7` byte patch misses it. | `ipa2sim.py survey` finds it (`LC_VERSION_MIN_*`); `ipa2sim.py patch` rewrites the 16-byte command as a 24-byte `LC_BUILD_VERSION` platform 7 inside the zero padding after the load commands. Re-sign that framework and the app. |
| `… (code signature invalid)` after patching, even after `codesign --force --deep` | `codesign --deep` did not re-sign nested code whose existing signature was already invalid. Check with `codesign -vvv path/to/binary`. | Sign each `.framework`/`.appex`/`.xpc`/`.app` deepest-first, then the root app (`ipa2sim.py sign`). |
| App installs but `simctl launch` says `failed to launch … No such process` / error 163; log shows `xpcproxy exited due to OS_REASON_EXEC` | Device entitlements from the original IPA are rejected at spawn on the Simulator. In the Readdle app the full entitlement set, `get-task-allow` alone and `keychain-access-groups` alone all caused this. | Re-sign without those entitlements (plain ad-hoc, or only app groups). Add entitlements one at a time only if a symptom requires them, and relaunch after each. |
| `dyld: rebase opcodes terminated early at offset X of Y` | The Mach-O was grown by inserting bytes (e.g. replacing a 16-byte load command with 24 bytes by splicing). Every absolute file offset (sections, `__LINKEDIT`, dyld info) now points 8 bytes early. | Rewrite the load-command region in place: extend into the zero padding after the commands without changing the file length or offsets (`ipa2sim.py patch` does this). Also undo any `__LINKEDIT` filesize "fix" you may have added. |
| Crash on scene creation: `NSInvalidArgumentException … -[__NSPlaceholderArray initWithObjects:count:]: attempt to insert nil object from objects[0]`, stack under `+[UIScene _sceneForFBSScene:create:…]` | App reads an app-group container URL (`containerURL(forSecurityApplicationGroupIdentifier:)`) that is nil because the app-group entitlement was stripped. | Re-sign keeping `com.apple.security.application-groups` from the original entitlements. |
| Swift crash `EXC_BREAKPOINT`/`SIGTRAP` in `_assertionFailure` on a background thread right after launch | App logic failing a precondition (e.g. an iCloud/keychain/background-task result that is nil or unexpected on Simulator). Seen once in `ReaddleLib` on a background Swift-concurrency task; the same build was stable on the next run. | Check whether it is deterministic. If it recurs, look at the app's logs just before the crash and try adding the single related entitlement (one at a time). |
| Screen shows the app behind a system alert ("Sign in to Apple Account" etc.) | Simulator/SpringBoard alert triggered by iCloud/Apple Account access; not a crash. | Ignore or dismiss if a GUI is available; process and logs show the app is running. |
| `Memory`/`failed to install` with "Missing bundle ID" | `Info.plist` missing from the `.app` (only happens with hand-built test apps). | Ensure `Info.plist` sits next to the executable. |
| App launches then exits with no crash report | Check `console.log` for `Terminating app due to uncaught exception` or `Fatal error:`; the message names the concrete reason. | Fix from the message. |

## Verified working recipe (Documents by Readdle 8.22.7)

1. 109 Mach-Os with `LC_BUILD_VERSION platform 2` → 7; 1 framework (`AmplitudeCore`) had
   `LC_VERSION_MIN_IPHONEOS` → rewritten in place as `LC_BUILD_VERSION platform 7`
   (minos 11.0, sdk 18.4).
2. Every `.framework` and `.appex` re-signed ad-hoc individually, then the root app.
3. Entitlements: only `com.apple.security.application-groups`
   (`group.com.readdle.documents`, `group.com.readdle.shared`). Original device
   entitlements, `get-task-allow` alone and `keychain-access-groups` alone all failed to
   spawn; without app groups the app crashed on scene creation (nil app-group URL).
4. Result: `xcrun simctl install` OK, `xcrun simctl launch` OK, process stable for minutes, network calls (Braze, Amplitude) visible in console, Readdle launch screen on screen.

## Remote Mac via ssh

Copy the IPA with `scp` to the build host, do all work there (the simulator runtime and
`simctl` must run on that host). Do not edit files in the user's attachment directory.
Scratch dirs like `~/rea/<app>/` are fine; use `xcrun simctl io <udid> screenshot` to pull
frames back if you need to inspect them locally.
