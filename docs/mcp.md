# Sortrr MCP controls for RC7

Extract the entire RC7 Windows ZIP and open **Sortrr.exe**. The bridge ships with RC7. RC6 predates MCP support.

In **Settings**, turn on **MCP access**. This allows local clients running under your Windows account to inspect and control the active session, including the tray instance. Turn it off to disconnect clients. The setting is saved in Sortrr's data folder.

Use the packaged **_internal\SortrrMCP.exe** as a stdio MCP server. Keep it in the same runtime folder as the bundled libraries. For a source checkout, use the Python interpreter with PySide6 installed and pass the absolute path to **sortrr_mcp.py**. Source and portable copies use different data folders unless configured with the same SORTRR_DATA_DIR.

For Codex, replace the example folder with the path to your extracted **Sortrr** folder. Run this command once in PowerShell.

~~~powershell
codex mcp add sortrr -- "C:\Apps\Sortrr\_internal\SortrrMCP.exe"
~~~

Restart the MCP client to load the new server. Use **window** with **action = show** to launch the app if MCP access was previously enabled. Use **status** to inspect the current session and wait for **busy** to become false after asynchronous actions.

| Tool | Use |
| --- | --- |
| status, window | Inspect the session, show Sortrr, open Settings or hide to the tray |
| scan, files | Scan a folder and page through results and candidate matches |
| filters, selection | Filter and sort, select files, skip, reidentify or check runtimes |
| review, preview | Search, assign or manually enter a match, reject, navigate and control playback |
| related, layout | Manage bonus media, output folders, presets and naming |
| connections | Check saved services, test a connection or compare library paths |
| library_check | Read the results of the latest **Check Jellyfin** run |
| duplicates | Compare ready copies and inspect the results |
| sort_session | Pause a sort or preview resuming a saved sort |
| progress, watch | Save or resume a session and manage watch folders and tray options |
| history | Refresh, list, inspect or search file changes |
| plan, plan_details | Prepare operations and inspect the confirmation rows |
| preferences | Set appearance, check updates, measure cache or open Settings for protected actions |

For service checks, set up the service in **Connections** first. Use HTTPS for hostnames or HTTP for localhost and private LAN IPs. For Sonarr or Radarr, enter the same library folder as seen from Windows and from the service. For example, a Windows share such as `\\Server\TV` can map to `/media/tv` on Sonarr. For a supported service on a trusted Windows SSH host, use `ssh://alias` with an existing OpenSSH alias. Keep credentials on the host.

For SSH, the remote Windows host needs PowerShell and access to the service. Sonarr, Radarr, Jellyfin and Seerr use the configuration in a running Seerr container. The qBittorrent SSH connection requires a compatible Homarr feed container. Sortrr looks for one running container with a name containing **seerr** or **homarr-feed**, respectively. To choose a specific container, set **SORTRR_SEERR_CONTAINER** or **SORTRR_FEED_CONTAINER** on the SSH host. You can also connect directly using the service address in **Connections**.

File IDs belong to the current scan. Supply the epoch returned by **files** when selecting or reviewing files to reject stale requests. Use **plan** to preview a copy, move, rename, cleanup, restore, revert, undo or cache clear. The default sort scope is selected files. Confirm or cancel in Sortrr. Enter credentials and approve startup registration, cache relocation and update installation in the desktop app.
