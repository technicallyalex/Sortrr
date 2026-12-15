# Release Candidate 6 - Windows startup fix

**Sortrr is still in testing.** Use test files or a backed-up library before moving, renaming, or cleaning up media.

## Fixed

- Fixed the startup crash reporting `FileNotFoundError: Tcl data directory ..._tcl_data not found` after updating or downloading Sortrr.
- Removed the unused Tcl/Tk dependency from the Qt app and added regression tests and packaging checks to prevent it returning.

## Updating

Use **Settings → Check for updates** if Sortrr opens. If it will not open, download and fully extract the Windows ZIP, keeping `_internal` beside **Sortrr.exe**. Quit any existing tray instance before launching a different copy.

No separate Python or Tcl/Tk installation is needed. Existing settings and saved matches are preserved.

## Validation

168 automated tests passed, plus packaged startup/tray, review/organize, and installer success/rollback checks.
