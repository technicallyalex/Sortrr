# ![Sortrr](branding/sortrr-lockup.svg)

Sortrr identifies movies and TV episodes and organizes them for Plex, Jellyfin, and Emby. It runs locally on Windows.

> **Release Candidate 6.** Sortrr is still in testing. Use a small set of test files or a backed-up library before moving, renaming, or cleaning up media.

[Download the Windows release](https://github.com/technicallyalex/Sortrr/releases/tag/v1.0.0-rc.6)

<!-- Keep this recovery guidance in future releases: affected users may skip directly to a newer build. -->

## Updating from an older build

Older builds may fail to open with `FileNotFoundError: Tcl data directory ..._tcl_data not found`. **RC6 fixes this by removing the unused Tcl/Tk dependency. Later releases carry the fix forward**, so you can update directly to RC6 or any newer release without installing intermediate versions.

- **If Sortrr opens:** use **Settings → Check for updates**. The updater replaces the active app runtime, removing its old Tcl/Tk dependency. The previous runtime remains in the rollback backup.
- **If Sortrr will not open:** download the newest Windows ZIP from [Releases](https://github.com/technicallyalex/Sortrr/releases) and fully extract it into a new folder. Keep `_internal` beside **Sortrr.exe**, and quit any existing tray instance before launching the new copy.

Existing settings, saved matches, and history remain in `%LOCALAPPDATA%\Sortrr`. No separate Python or Tcl/Tk installation is needed; this fix does not alter other applications' installations. If you use **Start with Windows**, switch that option off and on in the new copy to point it at the new EXE.

## Features

- Identify files using TMDb and TVmaze. Review uncertain matches with video previews or enter a match manually.
- Copy or move files using media server presets. Rename media and carry matching subtitles along.
- Preserve bonus videos in extras folders and review their movie or show associations.
- Watch folders for new or changed media, with live waiting, queued, scanning, and review counts.
- Run in the system tray, get notifications, and optionally start quietly with Windows.
- Track scanning with overall progress and per-file queued and identifying indicators.
- Follow Windows appearance or choose light or dark mode, with a browser-style title strip and dedicated window controls.
- Check for updates in Settings and install verified updates automatically. See cache size and choose its storage folder.
- Review source cleanup, handle rejected files, and save your place between sessions.
- Search change history by file name or path and restore a file to its original name and folder.

## Requirements

- 64-bit Windows. The portable build includes Python, Qt, and FFmpeg.
- Internet access for database lookups. For movies, add a [TMDb API Read Access Token](https://www.themoviedb.org/settings/api) in **Settings → TMDb connection**. TV lookups use TVmaze.

## Quick start

1. Extract the Windows ZIP and open **Sortrr.exe**. Keep the `_internal` folder beside it.
2. In **Source**, choose a media folder and click **Scan files**.
3. In **Review files**, check matches and resolve uncertain results.
4. In **Organize**, choose **Copy to a library folder** and a media server preset. Preview the destination paths and file count before applying the plan. Copy keeps the original files.
5. Point your media server at the resulting **Movies** and **TV Shows** folders as separate libraries.

### Undo a change

In **Organize → File tools**, use **Undo last operation** to reverse the most recent operation. To restore an individual file, open **Change history**, search by filename or path, and select **Restore original**.

## Screenshots

![Review files in dark mode, showing identified movies and TV episodes with thumbnails and match status](docs/screenshots/review-files.png)

<details>
<summary>Organize and Change history</summary>

![Organize in light mode, showing the destination, folder naming preset, and file selection](docs/screenshots/organize.png)

![Change history search showing a file's original path, latest path, and Restore original button](docs/screenshots/change-history.png)

</details>

This product uses the TMDb API but is not endorsed or certified by TMDb. TV data comes from [TVmaze](https://www.tvmaze.com/api) under [CC BY-SA](https://creativecommons.org/licenses/by-sa/4.0/).
