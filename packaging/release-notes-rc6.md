# Release Candidate 6 - Windows startup fix

**Sortrr is still in testing.** Use test files or a backed-up library before moving, renaming, or cleaning up media.

## Fixed

- Fixed the startup crash reporting `FileNotFoundError: Tcl data directory ..._tcl_data not found` after updating or downloading Sortrr.
- Removed the unused Tcl/Tk dependency from the Qt app and added regression tests and packaging checks to prevent it returning.

<!-- Carry this recovery section into future release notes. Users on affected builds can skip directly to a later version. -->

## Updating from an older build

RC6 removes the Tcl/Tk dependency that caused the missing Tcl data directory error. Later releases include the fix, so you can skip RC6 and update directly to a newer release.

- **If Sortrr opens**, use **Settings → Check for updates**. The updater replaces the active runtime and removes the old Tcl/Tk files from it. The previous runtime stays in the rollback backup.
- **If Sortrr won't open**, download the latest Windows ZIP from [GitHub Releases](https://github.com/technicallyalex/Sortrr/releases) and fully extract it into a new folder. Keep `_internal` beside **Sortrr.exe** and quit any existing Sortrr tray instance before opening the new copy.

Your settings, saved matches, and change history stay in `%LOCALAPPDATA%\Sortrr`. The Windows build includes everything it needs to run.

## Validation

168 automated tests passed, plus packaged startup/tray, review/organize, and installer success/rollback checks.
