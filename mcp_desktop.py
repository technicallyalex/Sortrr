"""Local IPC boundary. All commands run on the Qt GUI thread."""
import json
import logging
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Property, Slot, QTimer
from PySide6.QtNetwork import QLocalServer

import core
from app_version import VERSION
from sortrr_mcp import endpoint, validate, MAX_REQUEST, MAX_REPLY


def require(condition, message):
    if not condition:
        raise ValueError(message)


def page(rows, args):
    start = args.get("offset", 0)
    return {"total": len(rows), "offset": start, "rows": rows[start:start + args.get("limit", 50)]}


def folder(value):
    path = Path(value).expanduser()
    require(path.is_absolute() and path.is_dir(), "Choose an absolute path to an existing folder.")
    return str(path.resolve())


class DesktopAccess(QObject):
    changed = Signal()

    def __init__(self, controller):
        super().__init__(controller)
        self.controller = controller
        self.path = core.DATA / "mcp.enabled"
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self.accept)
        self.plan = {}
        self.last_tool = ""
        self.message = ""
        controller.dialogRequested.connect(self.capture)
        if self.path.is_file():
            self.setEnabled(True)

    @Property("QVariantMap", notify=changed)
    def info(self):
        return {"enabled": self.server.isListening(), "lastTool": self.last_tool, "message": self.message}

    @Slot(bool)
    def setEnabled(self, enabled):
        self.message = ""
        try:
            if enabled and not self.server.isListening():
                if not self.server.listen(endpoint(core.DATA)):
                    raise OSError(self.server.errorString())
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.touch()
            elif not enabled:
                self.close()
                self.path.unlink(missing_ok=True)
        except OSError as exc:
            self.close()
            self.message = str(exc)
        self.changed.emit()

    def close(self):
        self.server.close()
        self.last_tool = ""

    def capture(self, data):
        if data.get("kind") == "confirm":
            self.plan = data

    def accept(self):
        while self.server.hasPendingConnections():
            client = self.server.nextPendingConnection()
            client.setReadBufferSize(MAX_REQUEST + 1)
            client.disconnected.connect(client.deleteLater)
            timer = QTimer(client)
            timer.setSingleShot(True)
            timer.timeout.connect(client.abort)
            timer.start(5000)
            client.readyRead.connect(lambda socket=client: self.receive(socket))
            self.receive(client)

    def receive(self, client):
        if client.bytesAvailable() > MAX_REQUEST or not self.server.isListening():
            client.abort()
            return
        if not client.canReadLine():
            return
        try:
            request = json.loads(bytes(client.readLine()))
            name, args = request["name"], request["arguments"]
            validate(name, args)
            result = self.dispatch(name, args)
            self.last_tool = name
            self.changed.emit()
        except (ValueError, OSError, TypeError, KeyError, IndexError) as exc:
            result = {"error": str(exc)}
        except Exception:
            logging.exception("MCP tool failed")
            result = {"error": "Sortrr could not complete the request. Check the application log."}
        data = json.dumps(result, default=str).encode() + b"\n"
        if len(data) > MAX_REPLY:
            data = b'{"error":"Response too large. Request a smaller page."}\n'
        client.write(data)
        client.disconnectFromServer()

    def status(self):
        c = self.controller
        watch = c.watchInfo
        for row in watch["folders"]:
            row.pop("pending_files", None)
        return dict(c.state, operationProgress=c.operationProgress, version=VERSION, startup=c.startupInfo, appearance=c.appearance, watch=watch,
                    cache=c.cacheInfo, update=c.updateState, wizard=c.wizard, playback=c.playback,
                    audio=c.audioOutputs, pending=c.pending[0] if c.pending else None,
                    presets=c.presets, movies=c.movieLayouts, shows=c.showLayouts, ids=c.idStyles,
                    categories=c.extraTypes, epoch=c.epoch)

    def dispatch(self, name, args):
        c = self.controller
        action = args.get("action")
        if "epoch" in args:
            require(args["epoch"] == c.epoch, "Review changed. List the files again.")
        if name == "status":
            return self.status()
        if name == "files":
            indexes = c.visible_ids() if args.get("visible") else range(len(c.items))
            result = page(indexes, args)
            result["epoch"] = c.epoch
            result["rows"] = [dict(c.row(i), match=c.items[i].chosen, candidates=c.items[i].candidates,
                                   signature=c.items[i].signature) for i in result["rows"]]
            return result
        if name == "plan_details":
            require(c.pending and self.plan.get("action") == c.pending[0], "No confirmation is open.")
            return {**self.plan, **page(self.plan["rows"], args)}
        if name == "history" and action != "refresh":
            if action == "list":
                return page(c.changeHistory, args)
            if action == "search":
                require(args.get("query"), "Enter a search term.")
                return page(c.searchFileHistory(args["query"]), args)
            require(args.get("run") in c.change_runs, "Refresh history and choose a run.")
            return page(c.fileChanges(args["run"]), args)
        if name == "related" and "path" not in args:
            return dict(page(c.relatedMedia, args), parents=page(c.relatedParents, args), categories=c.extraTypes)
        if name == "connections" and action == "status":
            return {"services": c.connections, "busy": c.busy, "message": c.connectionMessage,
                    "findings": len(c.connectionFindings)}
        if name == "library_check":
            return dict(page(c.libraryResults.get('issues', []), args),
                        gaps=page(c.libraryResults.get('gaps', []), args),
                        summary=c.libraryResults.get('summary', ''))
        if name == "duplicates" and action == "list":
            return page(c.duplicateResults, args)
        if name == "sort_session" and action == "pause":
            require(c.sort_running, "No sort is running.")
            c.pauseSort()
            return {"pausing": True}
        tray = c.tray_handler
        if name == "window":
            require(tray, "Desktop window unavailable.")
            if action == "tray":
                require(tray.hide() and not tray.window.isVisible(), "Enable background mode first.")
            else:
                tray.show()
                if action == "settings":
                    c.openSettingsRequested.emit()
            return {"visible": tray.window.isVisible()}
        require(not c.busy and not c.pending and not c.closed, "Finish the current operation or dialog first.")
        require(not c.w.get("busy"), "Wait for the wizard search to finish.")
        if c.w.get("open"):
            require(name in ("review", "preview", "progress"), "Close the review wizard first.")
        if name == "connections":
            require(not c.watch.busy, "Wait for the background scan to finish.")
            if action == "check":
                c.checkConnections()
            else:
                service = args["service"]
                if action == "test":
                    profile = c.services.profiles.get(service)
                    require(profile, "Connect this service first.")
                    c.connectService(service, profile.url, profile.local, profile.remote, profile.username, '')
                else:
                    from connections import Profile
                    url = "ssh://" + args["host"]
                    local, remote = args.get("local", ""), args.get("remote", "")
                    Profile(service, url, local, remote)
                    c.connectService(service, url, local, remote, "", "")
            return {"busy": c.busy}
        if tray and name in ("plan", "review", "scan", "progress"):
            from PySide6.QtQuick import QQuickWindow
            settings = tray.window.findChild(QQuickWindow, "settingsWindow")
            require(not settings or not settings.isVisible(), "Close Settings before continuing.")
        if name in ("scan", "watch", "plan", "selection", "progress"):
            require(not c.watch.busy, "Wait for the background scan to finish.")
        if name == "scan":
            source = folder(args.get("source", c.source))
            if c.items:
                require(c.saveProgress("review", "all", "leave"), "Could not save the current review.")
            c.setPath("source", source)
            c.scan()
        elif name == "filters":
            if args.get("reset"):
                c.resetFilters()
            for key, setter in (("query", c.setQuery), ("media", c.setMediaFilter),
                                ("runtime", c.setRuntimeFilter), ("view", c.setReviewView)):
                if key in args:
                    setter(args[key])
            if "sort" in args or "descending" in args:
                c.setSort(args.get("sort", c.sort_by), args.get("descending", c.descending))
        elif name == "selection":
            visible = c.visible_ids()
            chosen = set(visible if args.get("all_visible") else args.get("uids", []))
            require(not (args.get("all_visible") and "uids" in args), "Choose IDs or all visible.")
            require(chosen.issubset(visible), "Select only IDs visible in the current review.")
            require(chosen or action in (None, "select"), "Select at least one file.")
            for uid in c.selected ^ chosen:
                c.select(uid, uid in chosen)
            if action in ("skip", "reidentify", "runtime"):
                {"skip": c.skipSelected, "reidentify": c.reidentifySelected, "runtime": c.checkRuntimes}[action]()
        elif name == "review":
            self.review(args)
        elif name == "preview":
            self.preview(args)
        elif name == "related":
            require(any(r["path"] == args["path"] for r in c.relatedMedia), "Unknown bonus file.")
            require(args.get("owner") in [p["path"] for p in c.relatedParents] and
                    args.get("category") in c.extraTypes, "Choose an owner and category from related.")
            c.assignRelatedMedia(args["path"], args["owner"], args["category"])
        elif name == "layout":
            self.layout(args)
        elif name == "progress":
            if action == "resume":
                require(c.saved_progress and not c.w.get("open"), "Close the wizard and save progress first.")
                c.resumeProgress()
            else:
                stage = "wizard" if c.w.get("open") else "organize" if tray and tray.window.property("step") == 2 else "review"
                require(c.saveProgress(stage, args.get("scope", "all"), args.get("rejects", "leave")), "Could not save progress.")
        elif name == "sort_session":
            require(c.active_sort, "No sort to resume.")
            if tray: tray.show()
            c.resumeSort()
        elif name == "duplicates":
            c.compareDuplicates()
        elif name == "watch":
            self.watch(args)
        elif name == "history":
            c.loadChangeHistory()
        elif name == "plan":
            return self.prepare(args) or {"busy": True, "status": "Preparing plan. Poll plan_details."}
        elif name == "preferences":
            if "appearance" in args:
                c.setAppearance(args["appearance"])
            if action in ("cache_folder", "startup", "install_update"):
                require(tray, "Desktop window unavailable.")
                tray.show()
                c.openSettingsRequested.emit()
                return {"settings": "Use the " + {"cache_folder": "Change folder", "startup": "Start Sortrr with Windows",
                              "install_update": "Install update and restart"}[action] + " control in Sortrr."}
            if action == "tmdb":
                require(tray, "Desktop window unavailable.")
                tray.show()
                c.requestDatabase()
            elif action == "updates":
                c.checkForUpdates()
            elif action == "cache_size":
                c.refreshCacheInfo()
        return {"busy": c.busy, "status": c.status, "pending": c.pending[0] if c.pending else None,
                "wizard": c.wizard if name == "review" else None}

    def review(self, args):
        c = self.controller
        action = args["action"]
        if action == "open":
            require(not c.w.get("open"), "Close the current wizard first.")
            if "uid" in args:
                require(args["uid"] < len(c.items), "Unknown file ID.")
            c.openWizard(args.get("uid", -1))
            require(c.w.get("open"), "No matching file or unresolved queue.")
            return
        require(c.w.get("open"), "Open the wizard first.")
        if action == "close":
            c.closeWizard()
            return
        if action in ("next", "back"):
            c.wizardMove(1 if action == "next" else -1)
            return
        w = c.w
        require(not w.get("complete") and args.get("uid", w["uid"]) == w["uid"], "Check the active wizard file.")
        if action in ("reject", "return"):
            require(w["rejected"] == (action == "return"), "Check the current rejection state.")
            uid = w["uid"]
            c.toggleWizardReject()
            require((c.items[uid].status == core.REJECTED) == (action == "reject"), w.get("message", "Could not update rejection."))
            return
        if action == "skip":
            require(w["queue"], "Use selection to skip a single file.")
            c.skipWizard()
            return
        require(not w["rejected"] and not w["unsupported"], "Return the file to review or correct its filename.")
        if action == "accept":
            require(args.get("kind", w["kind"]) == w["kind"], "Search again to change the media type.")
            require(not w["manualMode"] and 0 <= w["chosen"] < len(w["candidates"]), "Select a database match first.")
        if action in ("manual", "search"):
            require(args.get("title", "").strip(), "Enter a title.")
            if action == "manual":
                core.build_manual_entry(c.items[w["uid"]], args["title"], args.get("year", ""),
                                        args.get("kind", w["kind"]), args.get("season", w["season"]),
                                        args.get("episode", w["episode"]), args.get("episode_end"))
            c.setWizardManualMode(action == "manual")
        if action in ("manual", "search", "accept"):
            c.updateWizard(args.get("title", w["query"]), args.get("year", "" if action == "manual" else w["year"]),
                           args.get("kind", w["kind"]), args.get("season", w["season"]), args.get("episode", w["episode"]), args.get("episode_end"))
        if action == "search":
            c.searchWizard()
        elif action == "choose":
            require(0 <= args.get("index", -1) < len(w["candidates"]), "Choose a valid candidate index.")
            c.chooseCandidate(args["index"])
        else:
            uid = w["uid"]
            w["message"] = ""
            c.acceptWizard()
            require(not w.get("message") and c.items[uid].chosen, w.get("message") or "Match could not be saved.")

    def preview(self, args):
        c = self.controller
        require(c.w.get("open") and not c.w.get("complete"), "Open a file in the wizard first.")
        if "output" in args:
            require(args["output"] <= len(c.output_devices), "Unknown output.")
            c.setAudioOutputDevice(args["output"])
        if "track" in args:
            require(args["track"] < len(c.playback["tracks"]), "Unknown audio track.")
            c.setAudioTrack(args["track"])
        if "frame" in args:
            require(args["frame"] < len(c.w["timeline"]), "Unknown timeline frame.")
            c.previewWizardFrame(args["frame"])
        if "position_ms" in args:
            require(c.player.isSeekable() and args["position_ms"] <= c.player.duration(), "Position unavailable.")
            c.seek(args["position_ms"])
        if "volume" in args:
            c.setVolume(args["volume"] / 100)
        if "muted" in args:
            c.setMuted(args["muted"])
        if "action" in args and (args["action"] == "play") != c.playback["playing"]:
            c.playPause()

    def layout(self, args):
        c = self.controller
        options = c.options
        if "preset" in args:
            require(args["preset"] in core.LAYOUT_PRESETS, "Unknown preset.")
            options = core.LAYOUT_PRESETS[args["preset"]].options
        layout = core.SortOptions(args.get("movie", options.movie_layout), args.get("show", options.show_layout),
                                  args.get("ids", options.id_style), args.get("rename", c.options.rename_files))
        paths = {key: folder(args[key]) if args[key] else "" for key in ("destination", "reject_folder") if key in args}
        for key, value in paths.items():
            c.setPath("reject" if key == "reject_folder" else key, value)
        if any(key in args for key in ("preset", "movie", "show", "ids")):
            c.setLayouts(layout.movie_layout, layout.show_layout, layout.id_style)
        if "direct_library" in args:
            c.setDirectLibrary(args["direct_library"])
        if any(key in args for key in ("move", "rename", "cleanup")):
            c.setAutomatic(args.get("move", c.in_place), layout.rename_files, args.get("cleanup", c.auto_cleanup))

    def watch(self, args):
        c = self.controller
        action = args["action"]
        if action in ("pause", "resume"):
            c.setWatchOption("paused", action == "pause")
        elif action == "check":
            c.checkWatchFolders()
        elif action in ("background", "notifications", "launch_in_tray"):
            require("enabled" in args, "Specify enabled.")
            if action == "launch_in_tray":
                c.setLaunchInTray(args["enabled"])
            else:
                c.setWatchOption(action, args["enabled"])
        elif action == "add":
            c.watch.add(folder(args["path"]))
        else:
            path = args.get("path")
            require(any(r["path"] == path for r in c.watch.config["folders"]), "Unknown watch folder.")
            if action == "review":
                c.reviewWatchFolder(path)
            elif action == "remove":
                c.removeWatchFolder(path)
            else:
                c.enableWatchFolder(path, action == "enable")

    def prepare(self, args):
        c = self.controller
        action = args["action"]
        require(c.tray_handler, "Desktop window unavailable.")
        c.tray_handler.show()
        self.plan = {}
        if action == "sort":
            c.tray_handler.window.setProperty("scope", args.get("scope", "selected"))
            c.tray_handler.window.setProperty("rejectMode", args.get("rejects", "leave"))
            c.prepareSort(args.get("scope", "selected"), args.get("rejects", "leave"))
        elif action == "restore":
            c.prepareOriginalRestore(args["key"])
        elif action == "revert":
            require(args.get("changes"), "Choose one or more change IDs.")
            valid = {row["id"] for row in c.fileChanges(args["run"]) if row["reversible"]}
            require(set(args["changes"]) <= valid, "Choose reversible changes from this run.")
            c.prepareFileRevert(args["run"], args["changes"])
        else:
            c.prepare(action)
        require(c.pending or c.busy, "No applicable plan. Check the selection, source and destination.")
        if c.pending:
            return self.dispatch("plan_details", {})
