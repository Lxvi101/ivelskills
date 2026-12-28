# ivelskills

Agent skills by [Lxvi101](https://github.com/Lxvi101).

## Skills

### run-ios-ipa-on-simulator
Convert a decrypted iOS `.ipa` / `.app` so it installs and launches in the iOS Simulator on an Apple Silicon Mac (for dynamic analysis, reverse engineering, or testing). Covers platform patching, `LC_VERSION_MIN_*` conversion, simulator-safe entitlements, ad-hoc re-signing, and diagnosing dyld/launch crashes.

Includes `scripts/ipa2sim.py` (`survey | patch | sign | entitlements | all`), `scripts/ocr.swift`, and `references/troubleshooting.md`.

**Install:** copy `run-ios-ipa-on-simulator/` into `~/.claude/skills/` (or `~/.agents/skills/`).
