# ![Sortrr](branding/sortrr-lockup.svg)

Sortrr identifies movies and TV episodes and organizes them for Plex, Jellyfin, and Emby. It runs locally on Windows.

> **Release Candidate 7.** Sortrr is still in testing. Use a small set of test files or a backed-up library before moving, renaming, or cleaning up media.

[Download the Windows release](https://github.com/technicallyalex/Sortrr/releases/tag/v1.0.0-rc.7)

## Features

- Identify files using TMDb and TVmaze. Review uncertain matches with video previews or enter a match manually.
- Copy or move files using media server presets. Rename media and carry matching subtitles along.
- Preserve bonus videos in extras folders and review their movie or show associations.
- Watch folders for new or changed media, with live waiting, queued, scanning, and review counts.
- Run in the system tray, get notifications, and optionally start quietly with Windows.
- Track scanning with overall progress and per-file queued and identifying indicators.
- Connect qBittorrent, Sonarr, Radarr, Plex, Jellyfin, Emby and Seerr to check media paths and availability.
- Compare duplicates, pause and resume a sort, and review multi-episode files.
- Follow Windows appearance or choose light or dark mode.
- Check for updates in Settings and install verified updates automatically. See cache size and choose its storage folder.
- Review source cleanup, handle rejected files, and save your place between sessions.
- Search change history by file name or path and restore a file to its original name and folder.

## Requirements

- 64-bit Windows. The portable build includes Python, Qt, and FFmpeg.
- Internet access for database lookups. For movies, add a [TMDb API Read Access Token](https://www.themoviedb.org/settings/api) in **Settings → TMDb connection**. TV lookups use TVmaze.

## Quick start

1. Extract the Windows ZIP and open **Sortrr.exe**. Keep the `_internal` folder beside it.
2. In **Source**, choose a media folder and select **Scan files**.
3. In **Review files**, check the matches. Select **Review unmatched** to resolve uncertain results, then select **Continue to organize**.
4. Choose **Copy to a library folder**, select a destination and choose a **Media server** preset. Under **Files to organize**, check which files are included.
5. Select **Preview** and check the count and paths. Select **Copy** to keep the originals and create the library.
6. Point your media server at the **Movies** and **TV Shows** folders shown in the preview. If **Customize → Use the library root directly** is selected, titles go straight into the destination. Use a separate destination for each media type in that layout.

### Undo a change

In **Organize → File tools**, use **Undo last operation** to reverse the most recent operation. To restore an individual file, open **Change history**, search by filename or path, and select **Restore original**.

## RC7 screenshots

See the [MCP setup guide](docs/mcp.md) to connect a local assistant to Sortrr.

![Organize in RC7 showing Connections, Check Jellyfin, the destination, media server preset and file selection](docs/screenshots/organize-rc7.png)

![Review files in dark mode, showing identified movies and TV episodes with match status](docs/screenshots/review-rc7.png)

<details>
<summary>Change history</summary>

![Change history search showing a file's original path, latest path, and Restore original button](docs/screenshots/history-rc7.png)

</details>

This product uses the TMDb API but is not endorsed or certified by TMDb. TV data comes from [TVmaze](https://www.tvmaze.com/api) under [CC BY-SA](https://creativecommons.org/licenses/by-sa/4.0/).
