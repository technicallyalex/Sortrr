"""Sortrr MCP stdio server. The desktop owns the session and all file operations."""
import hashlib
import json
import sys
import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication
from PySide6.QtNetwork import QLocalSocket

from app_paths import data_directory, FROZEN, APP_DIR
from app_version import VERSION

MAX_REQUEST = 65536
MAX_REPLY = 8 * 1024 * 1024


def endpoint(data):
    digest = hashlib.sha256(str(Path(data).resolve()).casefold().encode()).hexdigest()[:24]
    return "Sortrr-MCP-" + digest


def choice(*values):
    return {"type": "string", "enum": list(values)}


def integer(minimum=0, maximum=2147483647):
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


string = {"type": "string", "maxLength": 4096}
boolean = {"type": "boolean"}
ids = {"type": "array", "items": integer(), "maxItems": 1000, "uniqueItems": True}
page = {"offset": integer(), "limit": integer(1, 100)}
scope = choice("all", "visible", "selected", "none")
reject = choice("leave", "folder", "recycle")
tools = {}


def tool(name, description, required=(), readonly=False, **properties):
    tools[name] = {
        "name": name, "description": description,
        "inputSchema": {"type": "object", "properties": properties,
                        "required": list(required), "additionalProperties": False},
        "annotations": {"readOnlyHint": readonly, "destructiveHint": not readonly,
                        "openWorldHint": not readonly},
    }


tool("status", "Read Sortrr's live state, scan progress, settings, watch folders, update and cache status.", readonly=True)
tool("window", "Launch or show Sortrr, open Settings, or hide to the tray if enabled.", ["action"],
     action=choice("show", "settings", "tray"))
tool("scan", "Scan a source folder or rescan the current one. Saves the current review first. Poll status for completion.",
     source=string)
tool("files", "List scanned files with IDs, candidates, match, status and runtime. Use current IDs only. Default page size 50.",
     readonly=True, visible=boolean, **page)
tool("filters", "Set review filters and sorting. Reset clears existing filters first.",
     reset=boolean, query=string, view=choice("all", "review", "ready", "rejected"),
     media=choice("All media", "Movies", "TV shows"),
     runtime=choice("Any length", "Matches", "Differs", "Unknown", "Unchecked"),
     sort=choice("Source name", "Title", "Type", "Year", "Season", "Episode", "Status"), descending=boolean)
tool("selection", "Replace the selection with visible file IDs, select all visible, or clear. Optionally skip, reidentify or check runtimes.",
     uids=ids, epoch=integer(), all_visible=boolean, action=choice("select", "skip", "reidentify", "runtime"))
tool("review", "Open the wizard with a file ID or the unresolved queue. Search by title, choose a result by index, accept, create a manual entry, skip, reject, return, navigate, or close.",
     ["action"], action=choice("open", "search", "choose", "accept", "manual", "skip", "reject", "return", "next", "back", "close"),
     uid=integer(), epoch=integer(), index=integer(), title=string, year=string, kind=choice("Movie", "TV"), season=integer(0, 99), episode=integer(1, 999), episode_end=integer(0, 999))
tool("preview", "Control wizard playback, seek in milliseconds, choose timeline frame, audio track or output by index, mute, or set volume from 0 to 100.",
     action=choice("play", "pause"), position_ms=integer(), frame=integer(), track=integer(), output=integer(), muted=boolean, volume=integer(0, 100))
tool("related", "List bonus media and parent options, or assign one by exact path, owner path and category. Empty owner detaches.",
     path=string, owner=string, category=string, **page)
tool("layout", "Read or set destination, reject folder, preset, layout options, copy or in-place move, renaming and cleanup. See status for supported values.",
     destination=string, reject_folder=string, preset=string, movie=string, show=string, ids=string,
     move=boolean, rename=boolean, cleanup=boolean, direct_library=boolean)
tool("progress", "Save or resume the current review, wizard or organize session.", ["action"],
     action=choice("save", "resume"), scope=scope, rejects=reject)
tool("sort_session", "Pause after the current file group or open a confirmation to resume a saved sort.",
     ["action"], action=choice("pause", "resume"))
tool("duplicates", "Compare ready media copies or list the most recent comparison.", ["action"],
     action=choice("compare", "list"), **page)
tool("library_check", "Read Jellyfin findings and requestable gaps from the latest check in the app.",
     readonly=True, **page)
tool("watch", "Manage watch folders or background notifications. Add, remove, enable, disable or review require a folder path.",
     ["action"], action=choice("add", "remove", "enable", "disable", "review", "check", "pause", "resume", "background", "notifications", "launch_in_tray"),
     path=string, enabled=boolean)
tool("history", "Load change history, list operations, inspect a run, or find files by path or name. Call refresh first, then poll status.",
     ["action"], action=choice("refresh", "list", "files", "search"), run=string, query=string, **page)
tool("plan", "Open a confirmation in Sortrr for sorting, renaming, cleanup, undo, cache clearing or restoration. The user applies it in the app. Sort defaults to selected files and leaves rejects alone.",
     ["action"], action=choice("sort", "rename", "cleanup", "undo", "clear", "restore", "revert"),
     scope=scope, rejects=reject, key=string, run=string, changes={"type": "array", "items": string, "maxItems": 1000})
tool("plan_details", "Read the current confirmation and its rows, including asynchronous cleanup or rename previews.", readonly=True, **page)
tool("preferences", "Set appearance, refresh cache size, check for updates, or open the corresponding Settings control for cache relocation, Windows startup, installing updates or entering TMDb credentials.",
     appearance=choice("system", "light", "dark"), action=choice("cache_size", "updates", "tmdb", "cache_folder", "startup", "install_update"))


tool("connections", "Read connection status, connect a trusted Windows SSH media host, retest a saved service or compare library paths. Credentials stay outside MCP.",
     ["action"], action=choice("status", "connect", "test", "check"),
     service=choice("qBittorrent", "Sonarr", "Radarr", "Jellyfin", "Plex", "Emby", "Seerr"),
     host=string, local=string, remote=string)


def validate(name, args):
    if not isinstance(name, str) or name not in tools or not isinstance(args, dict):
        raise ValueError("Unknown tool or invalid arguments.")
    schema = tools[name]["inputSchema"]
    if set(args) - schema["properties"].keys() or set(schema["required"]) - args.keys():
        raise ValueError("Check the tool's required and allowed arguments.")
    def check(value, spec):
        kind = spec["type"]
        if type(value) is not {"integer": int, "boolean": bool, "string": str, "array": list}[kind]:
            return False
        if kind == "integer":
            return spec["minimum"] <= value <= spec["maximum"]
        if kind == "string":
            return (len(value) <= spec.get("maxLength", 4096) and "\0" not in value
                    and ("enum" not in spec or value in spec["enum"]))
        if kind == "array":
            return len(value) <= spec["maxItems"] and all(check(v, spec["items"]) for v in value) and (
                not spec.get("uniqueItems") or len(set(value)) == len(value))
        return True
    for key, value in args.items():
        if not check(value, schema["properties"][key]):
            raise ValueError("Invalid argument: " + key)


def invoke(name, args):
    validate(name, args)
    socket = QLocalSocket()
    socket.connectToServer(endpoint(data_directory()))
    if not socket.waitForConnected(500):
        if name != "window" or args["action"] != "show" or not (data_directory() / "mcp.enabled").is_file():
            raise ValueError("Open Sortrr and enable MCP access in Settings. Check that both use the same data folder.")
        root = APP_DIR.parent if FROZEN else APP_DIR
        command = [str(root / "Sortrr.exe")] if FROZEN else [sys.executable, str(root / "Start-Sortrr.pyw")]
        subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            socket.connectToServer(endpoint(data_directory()))
            if socket.waitForConnected(300):
                break
            time.sleep(.1)
        else:
            raise ValueError("Sortrr did not connect. Check MCP access in Settings.")
    try:
        payload = json.dumps({"name": name, "arguments": args}).encode() + b"\n"
        if len(payload) > MAX_REQUEST:
            raise ValueError("Request too large.")
        socket.write(payload)
        socket.flush()
        while not socket.canReadLine():
            if socket.bytesAvailable() > MAX_REPLY or not socket.waitForReadyRead(15000):
                raise ValueError("Sortrr did not respond. Check its status before retrying.")
        return json.loads(bytes(socket.readLine()))
    finally:
        socket.abort()


def handle(request):
    method = request["method"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        raise ValueError("Expected object parameters.")
    if method == "initialize":
        version = params.get("protocolVersion")
        return {"protocolVersion": version if version in ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05") else "2025-11-25",
                "capabilities": {"tools": {}}, "serverInfo": {"name": "Sortrr", "version": VERSION},
                "instructions": "Use status first. Wait for busy=false before follow-up calls. File IDs are session-specific. Only the user can apply a file plan in Sortrr."}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": list(tools.values())}
    if method == "tools/call":
        try:
            result = invoke(params["name"], params.get("arguments", {}))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            result = {"error": str(exc)}
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "isError": "error" in result}
    raise KeyError(method)


def main():
    app = QCoreApplication([])
    for line in sys.stdin.buffer:
        request = {}
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise ValueError("Invalid request")
            if "id" not in request:
                continue
            response = {"result": handle(request)}
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError) as exc:
            response = {"error": {"code": -32601 if isinstance(exc, KeyError) else -32600, "message": str(exc)}}
        response.update(jsonrpc="2.0", id=request.get("id") if isinstance(request, dict) else None)
        sys.stdout.buffer.write(json.dumps(response).encode() + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
