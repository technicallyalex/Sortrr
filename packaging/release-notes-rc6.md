# Release Candidate 6 - Windows startup fix

**Sortrr is still in testing.** Use a small set of test files or a backed-up library before moving, renaming, or cleaning up media.

## Fixed

- Fixed a startup crash reporting `FileNotFoundError: Tcl data directory ..._tcl_data not found`, which could occur after updating or downloading a fresh copy.
- Removed an unused Tcl/Tk dependency left over from the previous interface. The Qt app no longer loads the Tcl startup hook.
- Added a startup regression test and build checks to prevent this dependency from returning.

## Updating

If Sortrr opens, use **Settings → Check for updates**. If the error prevents it from opening, download the Windows ZIP and extract the entire folder, then launch **Sortrr.exe**. Keep `_internal` beside the EXE. Quit any existing tray instance before launching a different copy.

Python and Tcl/Tk do not need to be installed separately. Existing settings and saved matches are preserved.

## Validation

168 automated tests passed. Additional checks covered startup without Tcl/Tk, tray launch and restore, review/organize workflows, and installer success and rollback.
