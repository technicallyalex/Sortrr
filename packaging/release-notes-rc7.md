# Sortrr Release Candidate 7

**Sortrr is still in testing.** Start with a small set of test files or a backed-up library before moving, renaming or cleaning up media.

## Library connections

- Use **Connections** to compare local media with Plex, Jellyfin and Emby. Check Sonarr and Radarr folder mappings, review path corrections and request rescans.
- Connect qBittorrent to keep unfinished downloads out of scans and sorts. Check availability in Seerr.
- Use **Check Jellyfin** to find mismatches, duplicates and missing episodes. Review the missing seasons before sending a request to Seerr.

## Review and organize

- Review combined episodes such as `S12E17-E18` as one file. Sortrr checks the combined runtime and accounts for both episodes.
- Compare duplicate files and choose which copy to keep. Review subtitle timing before using subtitles from another copy.
- See progress by file and operation. Pause a sort and resume it later, including after restarting Sortrr.
- Under **Customize**, choose **Use the library root directly** to organize into an existing movie or TV library without creating another level of folders. Use **Full path** in a preview to inspect or copy the destination.
- **Skip checksums for same-drive moves** is optional. When enabled, Sortrr uses file details for restore checks on those moves.

## Local assistant access

Enable **MCP access** in Settings to let a local assistant inspect scans, help review matches and prepare plans. You confirm file changes in Sortrr. The [setup guide](https://github.com/technicallyalex/Sortrr/blob/v1.0.0-rc.7/docs/mcp.md) explains how to use the bundled bridge.

## Install or update

Download **Sortrr-Windows-x64.zip** for 64-bit Windows. Extract the entire ZIP into a new folder and open **Sortrr.exe**. Keep **_internal** beside it.

- **If Sortrr opens**, select **Settings → Check for updates**. The updater replaces the active runtime and keeps the previous runtime for rollback.
- **If an older version fails to start** with a missing Tcl data directory or `_tcl_data` error, quit any remaining tray instance and use the fresh ZIP. RC7 includes the RC6 startup fix, so you can update directly from an affected version. The active runtime no longer requires Tcl/Tk.

Your settings, saved matches and change history stay in `%LOCALAPPDATA%\Sortrr`.

## Screenshots

![Organize with Connections, Check Jellyfin, destination and file selection](https://raw.githubusercontent.com/technicallyalex/Sortrr/v1.0.0-rc.7/docs/screenshots/organize-rc7.png)

![Review files in dark mode with movie and episode match statuses](https://raw.githubusercontent.com/technicallyalex/Sortrr/v1.0.0-rc.7/docs/screenshots/review-rc7.png)

[View Change history](https://github.com/technicallyalex/Sortrr/blob/v1.0.0-rc.7/docs/screenshots/history-rc7.png)
