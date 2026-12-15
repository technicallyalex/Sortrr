# Sortrr Release Candidate 5 - local test build

Sortrr is still in testing. Use a small set of test files or a backed-up library before moving, renaming, or cleaning up media.

- Fix the startup failure reporting a missing Tcl data directory.
- Remove an unused legacy GUI dependency from the Qt application and Windows package.
- Reject future packages containing the legacy Tcl/Tk startup hook.

Extract the entire ZIP and launch Sortrr.exe. Python, Qt, FFmpeg and ffprobe are included.

Validation: 168 automated tests passed, including startup with Tkinter blocked. The old RC4 artifact reproduces the reported hook error when its Tcl data directory is unavailable. The rebuilt EXE was verified to open and close without any Tk modules, Tcl startup hook, or Tcl data directories, with invalid Tcl/Tk environment paths and Python/FFmpeg removed from PATH.

This candidate is prepared locally for testing and has not been published.
