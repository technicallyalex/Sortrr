"""Build the GUI and stdio bridge against the same Qt and Python runtime."""
import json
import os
from pathlib import Path

root = Path(SPECPATH).parent
tools = json.loads(os.environ["SORTRR_BUILD_TOOLS"])
excluded = ["tkinter", "_tkinter", "legacy_ui", "legacy_previews"]
app = Analysis(
    [str(root / "Start-Sortrr.pyw")], pathex=[str(root)],
    hiddenimports=["PySide6.QtQuick"], hookspath=[str(root / "packaging/hooks")],
    excludes=excluded, datas=[
        (str(root / "ui"), "ui"),
        (str(root / "packaging/install_update.ps1"), "packaging"),
        *((tool, "tools") for tool in tools),
    ],
)
bridge = Analysis([str(root / "sortrr_mcp.py")], pathex=[str(root)], excludes=excluded)
gui = EXE(PYZ(app.pure), app.scripts, [], exclude_binaries=True, name="Sortrr",
          console=False, icon=str(root / "ui/assets/sortrr.ico"))
# Keep the bridge in the managed runtime so the existing updater replaces it too.
agent = EXE(PYZ(bridge.pure), bridge.scripts, [], exclude_binaries=True,
            name="SortrrMCP", console=True, contents_directory=".")
bundle = COLLECT(gui, app.binaries, app.datas, bridge.binaries, bridge.datas,
                 [("SortrrMCP.exe", agent.name, "DATA")], name="Sortrr")
