"""Qt Quick controller: UI changes are dispatched onto the GUI thread."""
import time
import json,logging,os,urllib.request,hashlib,tempfile,re,sqlite3
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor,as_completed
from dataclasses import replace
from datetime import datetime
from PySide6.QtCore import QObject,Signal,Slot,Property,QAbstractListModel,QModelIndex,Qt,QSortFilterProxyModel,QUrl,QTimer,QLocale,QFile,QLockFile
from PySide6.QtGui import QDesktopServices,QGuiApplication,QImage
from PySide6.QtWidgets import QFileDialog
from PySide6.QtMultimedia import QMediaPlayer,QAudioOutput,QMediaMetaData,QAudioDevice,QMediaDevices
import core
import sort_session
from activity import Activity
import library_check
import connections
import duplicates
import threading
import related_media
import updates
import cache_storage
import windows_startup
from watch_folders import WatchFolders
from mcp_desktop import DesktopAccess
import window_chrome  # Registers the native folder-window mask for QML.
from app_paths import FROZEN
from app_version import VERSION
from previews import PreviewManager,timestamp
log=logging.getLogger('sortrr')
class ArtworkCache:
    def __init__(self,path): self.path=Path(path)
    def poster(self,url):
        parsed=core.urllib.parse.urlsplit(url)
        if parsed.scheme!='https' or parsed.netloc not in {'image.tmdb.org','static.tvmaze.com'}: raise ValueError('Invalid artwork source')
        target=self.path/(hashlib.sha256(url.encode()).hexdigest()+'.png')
        if target.is_file() and not QImage(str(target)).isNull(): return target
        with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'Sortrr/2.0'}),timeout=12) as response: raw=response.read(4*1024*1024+1)
        if len(raw)>4*1024*1024: raise ValueError('Artwork exceeds preview limit')
        image=QImage.fromData(raw)
        if image.isNull() or image.width()*image.height()>16000000: raise ValueError('Invalid artwork image')
        image=image.scaled(240,360,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)
        self.path.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path,suffix='.tmp',delete=False) as f: tmp=Path(f.name)
        try:
            if not image.save(str(tmp),'PNG'): raise ValueError('Artwork conversion failed')
            os.replace(tmp,target)
        finally: tmp.unlink(missing_ok=True)
        return target
    def clear(self):
        if self.path.exists():
            for p in self.path.iterdir():
                if re.fullmatch(r'[a-f0-9]{64}\.png',p.name) and not p.is_symlink(): p.unlink()
def runtime_key(candidate,kind,season,episode,episode_end=None):
    key = [str(candidate.get('provider','')).upper(),str(candidate.get('id','')),kind,season,episode]
    return key+[episode_end] if episode_end else key

def saved_runtime(m):
    return m.runtime_check if m.chosen and m.runtime_check.get('key')==runtime_key(m.chosen,m.kind,m.season,m.episode,m.episode_end) else {}

class MediaModel(QAbstractListModel):
    names=['uid','mediaTitle','fileName','filePath','mediaKind','releaseYear','seasonText','episodeText','statusText','statusTone','thumbnail','isSelected','isRemembered','runtimeStatus','runtimeLabel','relatedCount','scanPhase']
    def __init__(self,c): super().__init__(c); self.c=c
    def roleNames(self): return {int(Qt.ItemDataRole.UserRole)+i+1:name.encode() for i,name in enumerate(self.names)}
    def rowCount(self,parent=QModelIndex()): return 0 if parent.isValid() else len(self.c.items)
    def data(self,index,role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0<=index.row()<len(self.c.items): return None
        if role==Qt.ItemDataRole.DisplayRole: return self.c.items[index.row()].source.name
        position=int(role)-int(Qt.ItemDataRole.UserRole)-1
        return self.c.row(index.row()).get(self.names[position]) if 0<=position<len(self.names) else None
    def append(self,m):
        i=len(self.c.items); self.beginInsertRows(QModelIndex(),i,i); self.c.items.append(m); self.endInsertRows()
    def changed(self,uid):
        if 0<=uid<len(self.c.items): self.dataChanged.emit(self.index(uid),self.index(uid),list(self.roleNames()))
    def reset(self, items=None):
        self.beginResetModel()
        self.c.items = [] if items is None else items
        self.endResetModel()
class MediaProxy(QSortFilterProxyModel):
    def __init__(self,c):
        super().__init__(c); self.c=c; self.query=''; self.kind='All media'; self.review=False; self.ready_only=False; self.rejected_only=False; self.runtime='Any length'; self.field='file'; self.setDynamicSortFilter(True)
    def filterAcceptsRow(self,row,parent):
        m=self.c.items[row]
        if self.ready_only and m.status != 'Ready':
            return False
        if self.rejected_only and m.status != core.REJECTED:
            return False
        return (self.runtime=='Any length' or self.runtime==saved_runtime(m).get('status','Unchecked')) and (self.kind=='All media' or m.kind==('Movie' if self.kind=='Movies' else 'TV')) and (not self.review or bool(core.unresolved_media([m]))) and (not self.query or self.query in (m.source.name+' '+(m.chosen['title'] if m.chosen else m.query)).casefold())
    def lessThan(self,left,right):
        def key(index):
            m=self.c.items[index.row()]; title=m.chosen['title'] if m.chosen else m.query
            value={'file':m.source.name.casefold(),'match':title.casefold(),'kind':m.kind,'year':(m.chosen or {}).get('year',m.year),'season':m.season,'episode':m.episode,'status':m.status}.get(self.field)
            if self.field=='year': value=int(value) if str(value).isdigit() else None
            return value
        a,b=key(left),key(right)
        if a is None or b is None:
            if a is None and b is None: return left.row()<right.row()
            return a is not None if self.sortOrder()==Qt.SortOrder.AscendingOrder else a is None
        return a<b if a!=b else left.row()<right.row()
class Controller(QObject):
    invoke=Signal(object); stateChanged=Signal(); wizardChanged=Signal(); playbackChanged=Signal()
    darkModeChanged = Signal()
    appearanceChanged = Signal()
    watchChanged = Signal()
    startupChanged = Signal()
    openSettingsRequested = Signal()
    updateChanged = Signal()
    cacheChanged = Signal()
    changeHistoryChanged = Signal()
    relatedMediaChanged = Signal()
    audioOutputsChanged=Signal()
    progressResumed=Signal(str,str,str)
    operationProgressChanged=Signal()
    libraryResultsChanged=Signal()
    motionChanged=Signal()
    scanStarted=Signal(); dialogRequested=Signal('QVariantMap'); toast=Signal(str); hoverReady=Signal(int,int,str,str)
    def __init__(self,parent=None):
        super().__init__(parent); self.invoke.connect(self.deliver,Qt.ConnectionType.QueuedConnection)
        self.items=[]; self.selected=set(); self.thumbs={}; self.thumb_requested=set(); self.busy=False; self.mutating=False; self.status='Choose a source folder to begin.'
        self.source_error = ''
        self.source=''; self.destination=''; self.reject_folder=''; self.in_place=False; self.options=core.SortOptions(); self.auto_cleanup=False; self.sort_by='Source name'; self.descending=False
        self.skip_move_checksums = False
        self.active_sort = sort_session.describe()
        self.sort_running = False
        self.check_result = {}
        self.duplicate_results = []
        self.check_message = ''
        self.pause_sort = threading.Event()
        self.activity = Activity()
        self.operation_snapshot = {}
        self.activity_timer = QTimer(self)
        self.activity_timer.setInterval(100)
        self.activity_timer.timeout.connect(self.refresh_operation_progress)
        self.catalog=core.Catalog(); self.pending=None; self.last_sort=''; self.epoch=0; self.closed=False
        self.scanning=False
        self.scan_phase=''
        self.scan_states={}
        self.scan_total=0
        self.scan_completed=0
        self.scan_discovered=0
        self.scan_folder=''
        self.update_info={'status':'idle','message':'Check GitHub for a newer version.','progress':0}
        self.update_release=None
        self.update_installer=None
        self.cache_info={'size':'Not measured','bytes':0,'files':0,'message':'','measuring':False,'moving':False}
        self.cache_generation=0
        self.related = []
        self.change_runs = {}
        self.file_trails = {}
        self.change_errors = {}
        self.ops=ThreadPoolExecutor(max_workers=1,thread_name_prefix='sortrr-work'); self.details_pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='sortrr-info')
        self.previews=PreviewManager(cache_storage.root(core.DATA)/'previews',self.invoke.emit); self.art=ArtworkCache(cache_storage.root(core.DATA)/'posters')
        self.model=MediaModel(self); self.proxy=MediaProxy(self); self.proxy.setSourceModel(self.model)
        self._counts = None
        self._counts_busy = False
        for model in (self.model, self.proxy):
            for signal in (model.modelReset, model.rowsInserted, model.rowsRemoved, model.dataChanged, model.layoutChanged):
                signal.connect(self.invalidate_counts)
        self._motion_enabled = True
        self.refresh_motion()
        if QGuiApplication.instance():
            QGuiApplication.instance().applicationStateChanged.connect(self.refresh_motion)
        self.notify_timer=QTimer(self); self.notify_timer.setSingleShot(True); self.notify_timer.setInterval(45); self.notify_timer.timeout.connect(self.stateChanged)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(.7)
        self.player.setAudioOutput(self.audio)
        self.frame_ready = False
        self.audio_device_id = ''
        self.dark_mode = False
        self.appearance_mode = 'system'
        self.output_devices = []
        self.media_devices = QMediaDevices(self)
        self.media_devices.audioOutputsChanged.connect(self.refresh_audio_outputs)
        self.audio.deviceChanged.connect(self.audioOutputsChanged.emit)
        self.player.tracksChanged.connect(self.ensure_audio_track)
        for signal in (self.player.positionChanged, self.player.durationChanged,
                       self.player.playbackStateChanged, self.player.errorChanged,
                       self.player.tracksChanged, self.player.activeTracksChanged,
                       self.player.seekableChanged, self.audio.volumeChanged, self.audio.mutedChanged):
            signal.connect(lambda *_: self.playbackChanged.emit())
        self.w={'open':False}; self.wids=[]; self.windex=0; self.wdrafts={}; self.detail_generation=0; self.detail_future=None
        self.player.seekableChanged.connect(self.apply_wizard_seek)
        self.load_settings()
        app = QGuiApplication.instance()
        if app:
            app.styleHints().colorSchemeChanged.connect(self.sync_color_scheme)
        self.apply_appearance()
        self.refresh_audio_outputs()
        self.saved_progress = self.read_progress()
        self.tray_handler = None
        self.services = connections.Store(core.DATA)
        self.connection_status = {}
        self.connection_findings = []
        self.connection_message = ''
        self.downloads_now = []
        self.download_pending = False
        self.download_timer = QTimer(self)
        self.download_timer.setInterval(10000)
        self.download_timer.timeout.connect(self.refresh_downloads)
        self.download_timer.start()
        self.watch = WatchFolders(core.DATA, self)
        self.watch.download_guard = self.guard_watch
        from PySide6.QtWidgets import QSystemTrayIcon
        self._start_in_tray = bool(self.watch.config['launch_in_tray'] and self.watch.config['background']
                                   and QSystemTrayIcon.isSystemTrayAvailable())
        self.startup_message = ''
        self.watch.changed.connect(self.watchChanged.emit)
        self.watch.notification.connect(lambda path, message: self.toast.emit(message) if self.watch.config['notifications'] else None)
        self.watch.blocked = lambda: self.busy or self.pending is not None or self.closed or self.update_info['status'] in {'checking','downloading','installing'}
        self.watch.exclusions = self.watch_exclusions
        self.mcp = DesktopAccess(self)

    @Property(QObject, constant=True)
    def mcpAccess(self):
        return self.mcp

    @Property(bool, constant=True)
    def startInTray(self):
        return self._start_in_tray

    @Property('QVariantMap', notify=startupChanged)
    def startupInfo(self):
        try:
            enabled = windows_startup.enabled() if windows_startup.supported() else False
        except OSError:
            enabled = False
        return dict(enabled=enabled, supported=windows_startup.supported(), message=self.startup_message)

    @Slot(bool)
    def setLaunchInTray(self, enabled):
        from PySide6.QtWidgets import QSystemTrayIcon
        if enabled and not QSystemTrayIcon.isSystemTrayAvailable():
            self.toast.emit('The Windows system tray is unavailable.')
            return
        previous = dict(self.watch.config)
        self.watch.config['launch_in_tray'] = bool(enabled)
        if enabled:
            self.watch.config['background'] = True
        try:
            self.watch.save()
        except OSError as exc:
            self.watch.config = previous
            self.toast.emit('Could not save startup preference: ' + str(exc))
        self.watch.changed.emit()

    @Slot(bool)
    def setStartWithWindows(self, enabled):
        previous = dict(self.watch.config)
        try:
            if enabled:
                from PySide6.QtWidgets import QSystemTrayIcon
                if not QSystemTrayIcon.isSystemTrayAvailable():
                    raise ValueError('The Windows system tray is unavailable.')
                self.watch.config.update(background=True, launch_in_tray=True)
                self.watch.save()
            windows_startup.set_enabled(enabled)
            self.startup_message = ''
        except (OSError, ValueError) as exc:
            self.watch.config = previous
            try:
                self.watch.save()
            except OSError:
                pass
            self.startup_message = 'Could not change Windows startup: ' + str(exc)
            self.toast.emit(self.startup_message)
        self.watch.changed.emit()
        self.startupChanged.emit()

    def watch_exclusions(self):
        paths = [self.destination, self.reject_folder, str(core.DATA), str(cache_storage.root(core.DATA))]
        for row in self.watch.config['folders']:
            paths.append(str(Path(row['path']) / '.sortrr-cleanup'))
            if self.in_place and self.source and Path(self.source) == Path(row['path']):
                paths.extend(str(Path(row['path']) / name) for name in ('Movies','TV Shows'))
        return [path for path in paths if path]

    @Property('QVariantMap', notify=watchChanged)
    def watchInfo(self):
        from PySide6.QtWidgets import QSystemTrayIcon
        return dict(self.watch.state(), trayAvailable=QSystemTrayIcon.isSystemTrayAvailable())

    @Slot()
    def addWatchFolder(self):
        if self.busy:
            return
        path = QFileDialog.getExistingDirectory(None, 'Choose a watch folder', self.source)
        if path:
            try:
                self.watch.add(path)
            except (OSError, ValueError) as exc:
                self.toast.emit(str(exc))

    @Slot(str)
    def removeWatchFolder(self, path):
        try:
            self.watch.remove(path)
        except OSError as exc:
            self.toast.emit(str(exc))

    @Slot(str, bool)
    def enableWatchFolder(self, path, enabled):
        self.watch.enable(path, enabled)

    @Slot(str, bool)
    def setWatchOption(self, name, enabled):
        try:
            self.watch.option(name, enabled)
        except OSError as exc:
            self.toast.emit(str(exc))

    @Slot()
    def checkWatchFolders(self):
        if self.watch.config['paused']:
            self.toast.emit('Resume watch folders before checking for changes.')
            return
        self.watch.poll()

    @Slot(str)
    def reviewWatchFolder(self, path):
        if self.w.get('open') or self.pending is not None:
            self.toast.emit('Close the current dialog or review wizard before opening a watch folder.')
            return
        if self.busy or self.watch.busy:
            self.toast.emit('Wait for the current scan or operation to finish.')
            return
        if not any(row['path'] == path for row in self.watch.config['folders']):
            return
        if self.items and not self.saveProgress('review','all','leave'):
            return
        self.setPath('source', path)
        self.scan()

    @Slot(result=bool)
    def hideToTray(self):
        return bool(self.tray_handler and self.tray_handler.hide())

    connectionsChanged = Signal()
    serviceConnected = Signal(str)

    @Property('QVariantMap', notify=connectionsChanged)
    def connections(self):
        return {name: dict(self.services.profiles[name].public() if name in self.services.profiles else {},
                           message=self.connection_status.get(name, self.services.errors.get(name, 'Not connected')))
                for name in connections.SERVICES}

    @Property('QVariantList', notify=connectionsChanged)
    def connectionFindings(self):
        return self.connection_findings

    @Property('QVariantList', notify=connectionsChanged)
    def downloads(self):
        return self.downloads_now

    @Slot(str, result=str)
    def chooseConnectionFolder(self, current):
        return QFileDialog.getExistingDirectory(None, 'Choose the local folder', current or self.source)

    @Slot(str, str, str, str, str, str)
    def connectService(self, name, url, local, remote, username, secret):
        if self.busy or self.pending or self.watch.busy or name not in connections.SERVICES:
            return
        old = self.services.profiles.get(name)
        if old and not secret and old.url == url.strip() and old.username == username.strip():
            secret = old.secret
        try:
            profile = connections.Profile(name, url.strip(), local.strip(), remote.strip(),
                                          username.strip(), secret if username else secret.strip())
        except ValueError as exc:
            self.toast.emit(str(exc))
            return
        self.connection_status[name] = 'Connecting…'
        self.connectionsChanged.emit()
        def job():
            try:
                if profile.local and not Path(profile.local).is_dir():
                    raise ValueError('Choose a local folder that Sortrr can access.')
                jobs = connections.Client(profile).test()
                self.services.save(name, profile)
                return jobs, ''
            except (KeyError, TypeError, ValueError, OSError) as exc:
                return [], str(exc) if isinstance(exc, ValueError) else 'Could not save or verify this connection.'
        def done(result):
            jobs, error = result
            self.connection_status[name] = error or 'Connected'
            if error:
                self.toast.emit(error)
            if not error:
                self.connection_findings = []
                self.connection_message = ''
                if name == 'qBittorrent':
                    self.downloads_now = jobs
                    self.refresh_downloads()
                self.status = name + ' connected.'
                self.serviceConnected.emit(name)
            self.connectionsChanged.emit()
        self.work(job, done, phase='Connecting to ' + name)

    @Slot(str)
    def disconnectService(self, name):
        if self.busy or self.pending or self.watch.busy or name not in connections.SERVICES:
            return
        try:
            self.services.save(name)
        except (OSError, ValueError):
            self.toast.emit('Could not remove the saved connection.')
            return
        self.connection_status.pop(name, None)
        self.connection_findings = []
        self.connection_message = ''
        if name == 'qBittorrent':
            self.downloads_now = []
        self.connectionsChanged.emit()

    @Slot()
    def refresh_downloads(self):
        profile = self.services.profiles.get('qBittorrent')
        if not profile or self.busy or self.closed or self.download_pending:
            return
        self.download_pending = True
        def job():
            try:
                jobs = connections.download_list({"qBittorrent":profile})
                message = 'Connected'
            except (ValueError, OSError, KeyError, TypeError):
                jobs = None
                message = 'Unavailable · check connection'
            def done():
                self.download_pending = False
                if self.services.profiles.get('qBittorrent') is not profile:
                    return
                self.connection_status['qBittorrent'] = message
                if jobs is not None:
                    self.downloads_now = jobs
                    for uid, item in enumerate(self.items):
                        if item.status.startswith('Downloading ·'):
                            active = connections.holding(item.source, jobs)
                            item.status = ('Downloading · ' + str(active['progress']) + '%'
                                           if active else 'Download finished · scan again')
                            self.model.changed(uid)
                self.connectionsChanged.emit()
            self.invoke.emit(done)
        self.details_pool.submit(job)

    @Property(str, notify=connectionsChanged)
    def connectionMessage(self):
        return self.connection_message

    @Slot()
    def checkConnections(self):
        if self.busy or self.pending:
            return
        items = [m for m in self.items if m.chosen and m.status not in {core.REJECT_MOVED, core.REJECT_RECYCLED}]
        profiles = dict(self.services.profiles)
        self.connection_message = ''
        self.connection_findings = []
        self.connectionsChanged.emit()
        def done(results):
            self.connection_findings = results
            self.connection_message = 'Check complete' if results else 'No folder mismatches found.'
            self.connectionsChanged.emit()
        def job():
            try:
                return connections.audit(profiles, items, self.activity)
            except (OSError, KeyError, TypeError, ValueError) as exc:
                return [{'title':'Could not complete the check', 'detail':str(exc) if isinstance(exc, ValueError)
                         else 'Check your server addresses and folder mappings.'}]
        self.work(job, done, phase='Checking library connections')

    @Slot(int)
    def preparePathRepair(self, index):
        if self.busy or self.pending or not 0 <= index < len(self.connection_findings):
            return
        row = self.connection_findings[index]
        change = row.get('repair') or row.get('rescan')
        if not change:
            return
        self.pending = ('repair-path', change)
        if row.get('rescan'):
            self.dialogRequested.emit({'kind':'confirm', 'action':'repair-path',
                'title':'Rescan in ' + change['service'], 'button':'Rescan',
                'text':'Refresh this title using the existing folder.',
                'rows':[{'label':row['title'], 'detail':change['old']}]})
            return
        self.dialogRequested.emit({'kind':'confirm', 'action':'repair-path',
            'title':'Update ' + change['service'] + ' folder', 'button':'Update and rescan',
            'text':'Only the manager record changes. Existing files stay in place.',
            'rows':[{'label':row['title'], 'detail':change['old'] + ' → ' + change['new']}]})

    def verify_sort(self, payload):
        if payload:
            items, output, _, _, options, _, rejects, _, _ = payload
            paths = [entry[1] for entry in rejects]
        else:
            plan = sort_session.load()
            items = [sort_session.media(row) for row in plan['items']]
            output = Path(plan['output'])
            options = core.SortOptions(**plan['options'])
            paths = [Path(entry['media']['source']) for entry in plan['rejects']]
        for media in items:
            paths.extend((media.source, core.destination(media, output, options)))
            paths.extend(Path(extra['path']) for extra in media.extras)
        connections.ensure_idle(paths, self.services.profiles)

    def guard_watch(self, snapshot):
        jobs = connections.download_list(self.services.profiles)
        return {path for path in snapshot if connections.holding(path, jobs)}

    @Slot(object)
    def deliver(self,fn):
        if self.closed: return
        try: fn()
        except Exception: log.exception('GUI callback failed')
    def refresh_motion(self, *_):
        enabled = True
        if os.name == 'nt':
            import ctypes
            setting = ctypes.c_int()
            # SPI_GETCLIENTAREAANIMATION tracks Windows Accessibility > Animation effects.
            if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(setting), 0):
                enabled = bool(setting.value)
        if enabled != self._motion_enabled:
            self._motion_enabled = enabled
            self.motionChanged.emit()

    @Property(bool, notify=motionChanged)
    def motionEnabled(self):
        return self._motion_enabled

    def notify(self):
        if not self.notify_timer.isActive(): self.notify_timer.start()
    @Property(bool, notify=darkModeChanged)
    def darkMode(self):
        return self.dark_mode

    @Property(str, notify=appearanceChanged)
    def appearance(self):
        return self.appearance_mode

    def sync_color_scheme(self, *_):
        app = QGuiApplication.instance()
        dark = self.appearance_mode == 'dark' or (
            self.appearance_mode == 'system' and app is not None
            and app.styleHints().colorScheme() == Qt.ColorScheme.Dark)
        if self.dark_mode != dark:
            self.dark_mode = dark
            self.darkModeChanged.emit()

    def apply_appearance(self):
        app = QGuiApplication.instance()
        if app:
            schemes = {'system': Qt.ColorScheme.Unknown,
                       'light': Qt.ColorScheme.Light, 'dark': Qt.ColorScheme.Dark}
            app.styleHints().setColorScheme(schemes[self.appearance_mode])
        self.sync_color_scheme()

    @Slot(str)
    def setAppearance(self, mode):
        if mode not in {'system', 'light', 'dark'} or mode == self.appearance_mode:
            return
        self.appearance_mode = mode
        self.apply_appearance()
        self.appearanceChanged.emit()
        try:
            self.save()
        except OSError:
            log.exception('Could not save appearance preference')
            self.toast.emit('Appearance changed, but the preference could not be saved.')

    @Slot(bool)
    def setDarkMode(self, enabled):
        self.setAppearance('dark' if enabled else 'light')

    @Property('QVariantMap',notify=updateChanged)
    def updateState(self):
        return dict(self.update_info,current=VERSION,
                    available=self.update_release['version'] if self.update_release else '',
                    canInstall=updates.FROZEN and os.name=='nt')

    def set_update_state(self,status,message,progress=0):
        self.update_info={'status':status,'message':message,'progress':progress}
        self.updateChanged.emit()

    @Slot()
    def checkForUpdates(self):
        if self.busy:
            return
        self.update_release=None
        self.set_update_state('checking','Checking GitHub for updates…')
        def check():
            try:
                return updates.check_updates(),''
            except Exception as exc:
                return None,str(exc)
        def checked(result):
            release,error=result
            self.update_release=release
            if error:
                self.set_update_state('error','Could not check for updates. '+error)
            elif release:
                self.set_update_state('available','Version '+release['version']+' is ready to install.')
            else:
                self.set_update_state('current','You have the newest available version.')
        self.work(check,checked)

    @Slot(str,str,str)
    def installUpdate(self,stage,scope,reject_mode):
        if self.busy or not self.update_release or not (updates.FROZEN and os.name=='nt'):
            return
        if self.items and self.source:
            saved_stage='wizard' if self.w.get('open') else stage
            if not self.saveProgress(saved_stage,scope,reject_mode):
                self.set_update_state('error','Save your progress before installing the update.')
                return
        release=dict(self.update_release)
        self.set_update_state('downloading','Downloading update…')
        def progress(done,total):
            fraction=done/total
            message=('Verifying and preparing the update…' if done==total
                     else f'Downloading update… {fraction:.0%}')
            self.invoke.emit(lambda:self.set_update_state('downloading',message,fraction))
        def install():
            try:
                manifest=updates.stage_update(release,progress=progress)
                process=updates.launch_installer(manifest)
                return process,''
            except Exception as exc:
                return None,str(exc)
        def staged(result):
            process,error=result
            if error:
                self.set_update_state('error','Could not install the update. '+error)
                return
            self.update_installer=process
            self.set_update_state('installing','Restarting Sortrr to finish the update…',1)
            QTimer.singleShot(200,QGuiApplication.instance().quit)
        self.work(install,staged)

    @Property('QVariantMap',notify=cacheChanged)
    def cacheInfo(self):
        return dict(self.cache_info,directory=str(cache_storage.root(core.DATA)))

    @Slot()
    def refreshCacheInfo(self):
        if self.busy or self.cache_info['measuring'] or self.closed:
            return
        self.cache_info.update(measuring=True)
        self.cacheChanged.emit()
        generation=self.cache_generation
        location=cache_storage.root(core.DATA)
        def measure():
            try:
                result=cache_storage.measure(location)
                error=''
            except (OSError,ValueError) as exc:
                result=(0,0)
                error=str(exc)
            def done():
                if generation!=self.cache_generation:
                    return
                size,count=result
                self.cache_info.update(measuring=False,bytes=size,files=count,
                    size=cache_storage.format_size(size) if not error else 'Unavailable')
                if error:
                    self.cache_info['message']='Could not measure the cache. '+error
                elif self.cache_info['message'].startswith('Could not measure'):
                    self.cache_info['message']=''
                self.cacheChanged.emit()
            self.invoke.emit(done)
        self.details_pool.submit(measure)

    @Slot()
    def chooseCacheDirectory(self):
        if self.watch.busy:
            self.toast.emit('Wait for the background scan to finish before moving the cache.')
            return
        if self.busy:
            return
        folder=QFileDialog.getExistingDirectory(None,'Choose cache folder',str(cache_storage.root(core.DATA)))
        if folder:
            self.moveCacheDirectory(folder)

    @Slot(str)
    def moveCacheDirectory(self,folder):
        if self.watch.busy:
            self.toast.emit('Wait for the background scan to finish before moving the cache.')
            return
        if self.busy:
            return
        destination=Path(folder).expanduser().absolute()
        if destination.resolve()==cache_storage.root(core.DATA):
            return
        if FROZEN and any(destination.resolve().is_relative_to(updates.APP_DIR/name) for name in updates.MANAGED):
            self.toast.emit('Choose a cache folder outside the application runtime files.')
            return
        self.cache_generation+=1
        self.detail_generation+=1
        if self.detail_future:
            self.detail_future.cancel()
        self.cache_info.update(moving=True,measuring=False,message='Moving cache…')
        self.cacheChanged.emit()
        def progress(done,total):
            self.activity.phase('Moving cache', total, done, unit='bytes')
        def move():
            self.details_pool.shutdown(wait=True,cancel_futures=True)
            try:
                remaining=cache_storage.relocate(core.DATA,destination,progress)
                return remaining,''
            except (OSError,ValueError) as exc:
                return 0,str(exc)
            finally:
                self.details_pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='sortrr-info')
                self.catalog=core.Catalog()
                self.art=ArtworkCache(cache_storage.root(core.DATA)/'posters')
        def moved(result):
            remaining,error=result
            self.cache_info.update(moving=False,message=('Could not move the cache. '+error if error
                else 'Cache moved.'+(' Some old files could not be removed.' if remaining else '')))
            self.epoch+=1
            self.thumbs.clear()
            self.thumb_requested.clear()
            self.cacheChanged.emit()
            self.all_changed()
            self.refreshCacheInfo()
        self.work(move,moved,mutation=True,phase='Preparing cache move')

    @Property(QObject,constant=True)
    def mediaModel(self): return self.proxy
    def invalidate_counts(self, *_):
        self._counts = None

    def media_counts(self):
        if self._counts is not None and self._counts_busy == self.busy:
            return self._counts
        ids = self.visible_ids()
        visible = [self.items[i] for i in ids]
        selected = [self.items[i] for i in ids if i in self.selected]
        self._counts_busy = self.busy
        self._counts = {
            'rejected': sum(m.status == core.REJECTED for m in self.items),
            'duplicateCount': len(duplicates.groups(self.items)) if not self.busy else 0,
            'total': len(self.items), 'ready': sum(m.status == 'Ready' for m in self.items),
            'unresolved': len(core.unresolved_media(self.items)),
            'visible': len(visible), 'visibleReady': sum(m.status == 'Ready' for m in visible),
            'visibleUnresolved': len(core.unresolved_media(visible)),
            'visibleMatched': sum(bool(m.chosen) for m in visible),
            'selected': len(selected), 'selectedReady': sum(m.status == 'Ready' for m in selected),
            'selectedMatched': sum(bool(m.chosen) for m in selected),
            'selectedSkippable': sum(m.status == 'Ready' for m in selected) + len(core.unresolved_media(selected)),
            'selectedReidentifiable': sum(m.status not in {core.REJECTED, core.REJECT_MOVED, core.REJECT_RECYCLED} for m in selected),
        }
        return self._counts

    @Property('QVariantMap',notify=stateChanged)
    def state(self):
        connected = bool(os.environ.get('SORTRR_TMDB_TOKEN', '').strip())
        return {
            **self.media_counts(),
            'source': self.source, 'sourceError': self.source_error, 'destination': self.destination, 'inPlace': self.in_place,
            'savedSource': self.saved_progress['source'] if self.saved_progress else '',
            'savedStage': self.saved_progress['stage'] if self.saved_progress else '',
            'rejectFolder': self.reject_folder,
            'canRecycle': QFile.supportsMoveToTrash(),
            'directLibrary': self.options.direct_library, 'autoRename': self.options.rename_files, 'autoCleanup': self.auto_cleanup,
            'skipMoveChecksums': self.skip_move_checksums,
            'activeSort': self.active_sort, 'sortRunning': self.sort_running,
            'pausing': self.pause_sort.is_set() and self.sort_running,
            'scanning':self.scanning,'scanPhase':self.scan_phase,'scanTotal':self.scan_total,
            'scanCompleted':self.scan_completed,'scanDiscovered':self.scan_discovered,
            'scanFolder':self.scan_folder,
            'scanActive':sum(value=='identifying' for value in self.scan_states.values()) if self.scanning else 0,
            'scanQueued':sum(value=='queued' for value in self.scan_states.values()) if self.scanning else 0,
            'busy': self.busy, 'mutating': self.mutating, 'status': self.status,
            'relatedCount': len(self.related),
            'lastSort': self.last_sort,
            'query': self.proxy.query, 'filter': self.proxy.kind, 'runtimeFilter': self.proxy.runtime,
            'reviewOnly': self.proxy.review, 'readyOnly': self.proxy.ready_only,
            'rejectedOnly': self.proxy.rejected_only,
            'sortBy': self.sort_by, 'descending': self.descending,
            'preset': core.preset_name(replace(self.options, rename_files=True, direct_library=False)),
            'movieLayout': self.options.movie_layout, 'showLayout': self.options.show_layout,
            'idStyle': self.options.id_style, 'connected': connected,
        }
    @Property('QVariantMap',notify=wizardChanged)
    def wizard(self): return dict(self.w)
    @Property('QVariantMap',notify=playbackChanged)
    def playback(self):
        labels=[]
        for i,track in enumerate(self.player.audioTracks()):
            language=track.stringValue(QMediaMetaData.Key.Language); title=track.stringValue(QMediaMetaData.Key.Title)
            labels.append(f'{i+1}: '+(language or title or 'Audio track')+((' - '+title) if language and title else ''))
        return {'playing':self.player.playbackState()==QMediaPlayer.PlaybackState.PlayingState,'position':self.player.position(),'duration':self.player.duration(),'seekable':self.player.isSeekable(),'volume':self.audio.volume(),'muted':self.audio.isMuted(),'tracks':labels,'activeTrack':self.player.activeAudioTrack(),'error':self.player.errorString(),'frameReady':self.frame_ready}
    @Property('QVariantMap', notify=audioOutputsChanged)
    def audioOutputs(self):
        default = QMediaDevices.defaultAudioOutput()
        names = ['Windows default' + (f' ({default.description()})' if not default.isNull() else '')]
        names.extend(device.description() for device in self.output_devices)
        selected = next((i for i, device in enumerate(self.output_devices, 1)
                         if bytes(device.id()).hex() == self.audio_device_id), 0)
        return {'names': names, 'selected': selected, 'current': self.audio.device().description()}

    def refresh_audio_outputs(self):
        self.output_devices = QMediaDevices.audioOutputs()
        preferred = next((device for device in self.output_devices
                          if bytes(device.id()).hex() == self.audio_device_id), QAudioDevice())
        self.audio.setDevice(preferred)
        self.audioOutputsChanged.emit()

    @Slot(int)
    def setAudioOutputDevice(self, index):
        if not 0 <= index <= len(self.output_devices):
            return
        self.audio_device_id = bytes(self.output_devices[index - 1].id()).hex() if index else ''
        self.refresh_audio_outputs()
        try:
            self.save()
        except OSError:
            log.exception('Could not save the playback device')

    def ensure_audio_track(self):
        if self.player.audioTracks() and self.player.activeAudioTrack() < 0:
            self.player.setActiveAudioTrack(0)

    @Property('QVariantList',constant=True)
    def presets(self): return list(core.LAYOUT_PRESETS)
    @Property('QVariantList',constant=True)
    def movieLayouts(self): return [{'label':k,'value':v} for k,v in core.MOVIE_LAYOUTS.items()]
    @Property('QVariantList',constant=True)
    def showLayouts(self): return [{'label':k,'value':v} for k,v in core.SHOW_LAYOUTS.items()]
    @Property('QVariantList',constant=True)
    def idStyles(self): return [{'label':k,'value':v} for k,v in core.ID_STYLES.items()]
    def actual(self,m): return m.organized_path if m.organized_path and m.status in {'Moved','Renamed',core.REJECT_MOVED} else m.source
    def row(self,uid):
        m=self.items[uid]; c=m.chosen or {}; status=m.status
        tone='good' if status=='Ready' else ('done' if status in {'Copied','Moved','Renamed','Already organized','Previously copied','Previously moved',core.REJECT_MOVED,core.REJECT_RECYCLED} else ('muted' if status=='Skipped by you' else ('error' if status.startswith('Lookup failed') or status=='Connect TMDb' else 'review')))
        return dict(scanPhase=self.scan_states.get(uid,'') if self.scanning else '',relatedCount=len(m.extras),uid=uid,mediaTitle=c.get('title',m.query),fileName=self.actual(m).name,filePath=str(self.actual(m)),mediaKind=m.kind,releaseYear=c.get('year',m.year),seasonText=str(m.season) if m.season is not None else '',episodeText=m.episode_label,statusText=status,statusTone=tone,thumbnail=self.thumbs.get(uid,''),isSelected=uid in self.selected,isRemembered=m.cached,runtimeStatus=saved_runtime(m).get('status','Unchecked'),runtimeLabel=saved_runtime(m).get('label','Runtime not checked'))
    def visible_ids(self): return [self.proxy.mapToSource(self.proxy.index(i,0)).row() for i in range(self.proxy.rowCount())]
    def selected_visible(self): return [i for i in self.visible_ids() if i in self.selected]
    def load_settings(self):
        try:
            d=json.loads((core.DATA/'settings.json').read_text(encoding='utf-8-sig')); self.source=d.get('source',''); self.destination=d.get('library',''); self.reject_folder=d.get('reject_folder',''); self.in_place=bool(d.get('in_place',False)); self.options=core.SortOptions(**d.get('sorting',{})); self.auto_cleanup=bool(d.get('auto_cleanup',False)); self.proxy.kind=d.get('media_filter','All media'); self.sort_by=d.get('sort_by','Source name'); self.descending=bool(d.get('descending',False)); self.audio_device_id=str(d.get('audio_output_device') or ''); self.appearance_mode=d.get('appearance', ('dark' if d.get('dark_mode') is True else 'light') if 'dark_mode' in d else 'system'); self.appearance_mode=self.appearance_mode if self.appearance_mode in {'system','light','dark'} else 'system'
            self.skip_move_checksums = d.get('skip_move_checksums') is True
        except (OSError,ValueError,TypeError): pass
        token=core.DATA/'tmdb-token.txt'
        try:
            if token.exists(): os.environ['SORTRR_TMDB_TOKEN']=token.read_text(encoding='utf-8-sig').strip()
        except OSError: log.exception('Could not read TMDb connection')
        self.proxy.field=core.VIEW_SORT_FIELDS.get(self.sort_by,'file'); self.proxy.sort(0,Qt.SortOrder.DescendingOrder if self.descending else Qt.SortOrder.AscendingOrder)
    def save(self):
        core.DATA.mkdir(parents=True,exist_ok=True)
        (core.DATA/'settings.json').write_text(json.dumps(dict(source=self.source,library=self.destination,reject_folder=self.reject_folder,in_place=self.in_place,sorting=self.options.to_dict(),auto_cleanup=self.auto_cleanup,skip_move_checksums=self.skip_move_checksums,media_filter=self.proxy.kind,sort_by=self.sort_by,descending=self.descending,audio_output_device=self.audio_device_id,appearance=self.appearance_mode,dark_mode=self.dark_mode)),encoding='utf-8')
    def read_progress(self):
        try:
            progress = json.loads((core.DATA / 'progress.json').read_text(encoding='utf-8'))
            if (progress.get('version') == 1
                    and isinstance(progress.get('source'), str)
                    and progress.get('stage') in {'review', 'wizard', 'organize'}
                    and isinstance(progress.get('rows'), list)
                    and isinstance(progress.get('plan'), dict)
                    and isinstance(progress.get('view'), dict)):
                return progress
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        return None

    @Slot(str, str, str, result=bool)
    def saveProgress(self, stage, scope, reject_mode):
        if self.busy:
            return False
        rows = []
        for media in self.items:
            path = self.actual(media)
            unresolved = bool(core.unresolved_media([media]))
            rows.append({
                'path': str(path), 'signature': list(media.signature),
                'status': media.status if unresolved else 'Not identified',
                'candidates': media.candidates if unresolved else [],
            })
        if not rows or not self.source:
            self.toast.emit('Scan a source folder before saving progress.')
            return False
        checkpoint = {
            'version': 1, 'source': self.source, 'stage': stage,
            'rows': rows, 'related': [
                dict(extra,owner=next((str(self.actual(m)) for m in self.items if str(m.source)==extra['owner']),extra['owner']))
                for extra in self.related
            ], 'selected': sorted(self.selected),
            'view': {'query': self.proxy.query, 'kind': self.proxy.kind, 'runtime': self.proxy.runtime,
                     'tab': 'review' if self.proxy.review else 'ready' if self.proxy.ready_only
                     else 'rejected' if self.proxy.rejected_only else 'all',
                     'sort': self.sort_by, 'descending': self.descending},
            'plan': {'scope': scope, 'reject_mode': reject_mode, 'destination': self.destination,
                     'reject_folder': self.reject_folder, 'in_place': self.in_place,
                     'auto_cleanup': self.auto_cleanup, 'options': self.options.to_dict()},
        }
        if stage == 'wizard':
            self.draft()
            checkpoint['wizard'] = {
                'order': self.wids, 'index': self.windex, 'queue': self.wqueue,
                'drafts': {str(i): draft for i, draft in self.wdrafts.items()},
                'deferred': list(self.wdeferred),
            }
        temporary = None
        try:
            core.DATA.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=core.DATA, delete=False) as file:
                temporary = Path(file.name)
                json.dump(checkpoint, file, ensure_ascii=False)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, core.DATA / 'progress.json')
        except (OSError, ValueError) as exc:
            if temporary:
                temporary.unlink(missing_ok=True)
            message = f'Could not save progress: {exc}'
            if self.w.get('open'):
                self.w['message'] = message
                self.wizardChanged.emit()
            else:
                self.toast.emit(message)
            return False
        self.saved_progress = checkpoint
        self.status = 'Progress saved. Resume it from Source or Review files.'
        self.stateChanged.emit()
        return True

    @Slot(bool)
    def saveReviewAndClose(self, search_open):
        if self.w.get('open') and not self.w.get('complete'):
            self.w['searchOpen'] = search_open
            if self.saveProgress('wizard', 'all', 'leave'):
                self.closeWizard()

    @Slot()
    def resumeProgress(self):
        if self.busy or not self.saved_progress or self.w.get('open'):
            return
        checkpoint = self.saved_progress
        plan = checkpoint['plan']
        view = checkpoint['view']
        try:
            source = Path(checkpoint['source']).expanduser().resolve()
            options = core.SortOptions(**plan['options'])
            in_place = bool(plan['in_place'])
            destination = str(plan['destination'])
            output = source if in_place else Path(destination).expanduser().resolve() if destination else None
            if not source.is_dir():
                raise ValueError('The saved source folder is unavailable.')
        except (KeyError, TypeError, OSError, ValueError) as exc:
            self.toast.emit(f'Could not resume progress: {exc}')
            return

        self.status = 'Opening saved progress...'

        def load():
            history = core.History()
            jobs = connections.download_list(self.services.profiles)
            items = []
            remap = {}
            self.activity.phase('Opening saved progress',len(checkpoint['rows']))
            for old_uid, row in enumerate(checkpoint['rows']):
                if old_uid: self.activity.advance()
                self.activity.item(str(row.get('path','')) if isinstance(row,dict) else '')
                try:
                    path = core.source_boundary(Path(row['path']), source)
                    if path.suffix.lower() not in core.VIDEO:
                        continue
                    media = core.parse(path)
                    if list(media.signature) != row['signature']:
                        continue
                    active = connections.holding(path, jobs)
                    if active:
                        media.status = f"Downloading · {active['progress']}%"
                        items.append(media)
                        continue
                    if not history.restore(media, output, 'move' if in_place else 'copy', options):
                        media.status = row['status']
                        media.candidates = row['candidates']
                except (OSError, ValueError, TypeError, KeyError):
                    continue
                remap[old_uid] = len(items)
                items.append(media)
            if checkpoint['rows']: self.activity.advance()
            related = []
            for extra in checkpoint.get('related', []):
                try:
                    path = core.source_boundary(Path(extra['path']),source)
                    stat = path.stat()
                    if (not connections.holding(path, jobs) and path.suffix.lower() in core.VIDEO
                            and extra['category'] in related_media.EXTRA_TYPES
                            and [stat.st_size,stat.st_mtime_ns] == extra['signature']):
                        related.append(dict(extra))
                except (OSError,ValueError,KeyError,TypeError):
                    continue
            related_media.attach(items,related)
            return items, remap, related

        def resume(result):
            items, remap, related = result
            self.source_error = ''
            self.source = checkpoint['source']
            self.destination = destination
            self.in_place = in_place
            self.options = options
            self.auto_cleanup = bool(plan.get('auto_cleanup'))
            self.reject_folder = str(plan.get('reject_folder', ''))
            self.last_sort = ''
            self.epoch += 1
            self.thumbs.clear()
            self.thumb_requested.clear()
            self.selected = {remap[i] for i in checkpoint.get('selected', []) if i in remap}
            self.model.reset(items)
            self.recheck()
            self.set_related(related)
            self.scanStarted.emit()
            self.proxy.query = view.get('query', '')
            self.proxy.kind = view.get('kind', 'All media')
            self.proxy.runtime = view.get('runtime', 'Any length')
            self.setReviewView(view.get('tab', 'all'))
            self.setSort(view.get('sort', 'Source name'), bool(view.get('descending')))
            missing = len(checkpoint['rows']) - len(items)
            self.status = f'Resumed {len(items)} saved files.'
            if missing:
                self.status += f' {missing} changed or missing files were left out. Scan again to refresh.'
            self.stateChanged.emit()
            self.progressResumed.emit(checkpoint['stage'], plan.get('scope', 'all'), plan.get('reject_mode', 'leave'))
            if checkpoint['stage'] == 'wizard' and checkpoint.get('wizard'):
                self.resume_wizard(checkpoint['wizard'], remap)

        self.work(load, resume,phase='Opening saved progress')

    def resume_wizard(self, wizard, remap):
        if not isinstance(wizard, dict):
            return
        order = wizard.get('order', [])
        drafts = wizard.get('drafts', {})
        position = wizard.get('index', 0)
        deferred = wizard.get('deferred', [])
        if not (isinstance(order, list) and all(isinstance(i, int) for i in order)
                and isinstance(drafts, dict) and isinstance(position, int) and isinstance(deferred, list)):
            return
        self.wqueue = bool(wizard.get('queue'))
        self.wids = [remap[i] for i in order if i in remap]
        if not self.wids:
            return
        self.wdrafts = {
            remap[i]: drafts[str(i)] for i in order
            if i in remap and isinstance(drafts.get(str(i)), dict)
        }
        self.wdeferred = {remap[i] for i in deferred if isinstance(i, int) and i in remap}
        start = sum(i in remap for i in order[:position])
        if self.wqueue:
            pending = [i for i, uid in enumerate(self.wids)
                       if uid not in self.wdeferred and core.unresolved_media([self.items[uid]])]
            self.windex = next((i for i in pending if i >= start), pending[0] if pending else len(self.wids))
        else:
            self.windex = min(start, len(self.wids) - 1)
        self.show_step()

    def output(self): return self.source if self.in_place else self.destination
    @Property('QVariantMap', notify=operationProgressChanged)
    def operationProgress(self):
        return self.operation_snapshot

    def refresh_operation_progress(self):
        snapshot = self.activity.snapshot()
        if snapshot != self.operation_snapshot:
            self.operation_snapshot = snapshot
            self.operationProgressChanged.emit()

    def work(self,fn,done=None,mutation=False,phase=''):
        if self.busy: return
        if phase:
            self.activity.phase(phase)
            self.refresh_operation_progress()
            self.activity_timer.start()
        self.busy=True; self.mutating=mutation; self.stateChanged.emit()
        if mutation: self.player.stop(); self.player.setSource(QUrl())
        def task():
            result=None; error=None
            try:
                if mutation:
                    self.previews.close(wait=True)
                    core.DATA.mkdir(parents=True, exist_ok=True)
                    lock = QLockFile(str(core.DATA / 'file-changes.lock'))
                    lock.setStaleLockTime(0)
                    if not lock.tryLock(0):
                        raise OSError('Another Sortrr window is changing files. Try again when it finishes.')
                    try:
                        result = fn()
                    finally:
                        lock.unlock()
                else:
                    result = fn()
            except Exception as exc: error=str(exc); log.exception('Operation failed')
            def finish():
                self.activity_timer.stop()
                self.activity.clear()
                self.refresh_operation_progress()
                self.busy=False; self.mutating=False
                if self.sort_running:
                    self.sort_running = False
                    self.active_sort = sort_session.describe()
                if self.previews.closed: self.previews=PreviewManager(cache_storage.root(core.DATA)/'previews',self.invoke.emit); self.thumb_requested.clear()
                if error:
                    self.scanning=False
                    self.all_changed()
                    self.status=error
                    self.toast.emit(error)
                elif done: done(result)
                self.stateChanged.emit()
            self.invoke.emit(finish)
        self.ops.submit(task)
    @Slot(str,str)
    def setPath(self,field,value):
        if self.busy: return
        if field=='source':
            if self.source!=value:
                self.source_error = ''
                self.duplicate_results = []
                self.source=value; self.epoch+=1; self.selected.clear(); self.thumbs.clear(); self.thumb_requested.clear(); self.model.reset()
                self.set_related([])
                self.status='Source changed. Scan to identify files.'; self.last_sort=''
        elif field == 'reject':
            self.reject_folder = value
        elif self.destination!=value:
            self.destination=value; self.recheck()
        self.save(); self.stateChanged.emit()
    @Slot(str)
    def pickFolder(self,field):
        if self.busy: return
        title, initial = {
            'source': ('Choose media folder', self.source),
            'reject': ('Choose a folder for rejected files', self.reject_folder),
            'destination': ('Choose library destination', self.destination),
        }[field]
        path=QFileDialog.getExistingDirectory(None,title,initial)
        if path: self.setPath(field,path)
    @Slot(bool,bool,bool)
    def setAutomatic(self,move,rename,cleanup):
        if self.busy: return
        self.in_place=move; self.options=replace(self.options,rename_files=rename); self.auto_cleanup=cleanup; self.recheck(); self.save(); self.stateChanged.emit()
    @Slot(bool)
    def setSkipMoveChecksums(self, enabled):
        if self.busy or self.pending or self.skip_move_checksums == enabled:
            return
        self.skip_move_checksums = enabled
        self.save()
        self.stateChanged.emit()

    @Slot(str)
    def setQuery(self,text): self.proxy.query=text.casefold(); self.proxy.invalidateFilter(); self.notify()
    @Slot(str)
    def setMediaFilter(self, kind):
        self.proxy.kind = kind
        self.proxy.invalidateFilter()
        self.save()
        self.notify()

    @Slot(str)
    def setReviewView(self, view):
        self.proxy.review = view == 'review'
        self.proxy.ready_only = view == 'ready'
        self.proxy.rejected_only = view == 'rejected'
        self.proxy.invalidateFilter()
        self.notify()

    @Slot()
    def resetFilters(self):
        self.proxy.query = ''
        self.proxy.kind = 'All media'
        self.proxy.runtime = 'Any length'
        self.proxy.invalidateFilter()
        self.save()
        self.notify()

    @Slot(str,bool)
    def setSort(self,name,descending): self.sort_by=name; self.descending=descending; self.proxy.field=core.VIEW_SORT_FIELDS.get(name,'file'); self.proxy.invalidate(); self.proxy.sort(0,Qt.SortOrder.DescendingOrder if descending else Qt.SortOrder.AscendingOrder); self.save(); self.notify()
    @Slot(int,bool)
    def select(self,uid,checked):
        if not 0 <= uid < len(self.items) or self.items[uid].status.startswith("Download"): return
        if checked: self.selected.add(uid)
        else: self.selected.discard(uid)
        self.model.changed(uid); self.notify()
    @Slot(bool)
    def selectVisible(self,checked):
        for uid in self.visible_ids():
            if self.items[uid].status.startswith("Download"): continue
            if checked: self.selected.add(uid)
            else: self.selected.discard(uid)
            self.model.changed(uid)
        self.notify()
    def all_changed(self):
        self.relatedMediaChanged.emit()
        if self.items: self.model.dataChanged.emit(self.model.index(0),self.model.index(len(self.items)-1),list(self.model.roleNames()))
    @Slot()
    def scan(self):
        if self.busy: return
        self.duplicate_results = []
        src = Path(self.source).expanduser()
        if not self.source or not src.is_dir():
            self.source_error = 'Choose an existing source folder.'
            self.status = self.source_error
            self.stateChanged.emit()
            return
        self.source_error = ''
        src = src.resolve()
        dest = Path(self.output()).expanduser().resolve() if self.output() else None
        if not self.in_place and dest and (src == dest or src.is_relative_to(dest)):
            dest = None
        reject_folder = Path(self.reject_folder).expanduser().resolve() if self.reject_folder else None
        excluded = [path for path in (dest if not self.in_place else None, reject_folder)
                    if path and path != src and path.is_relative_to(src)]
        self.save(); self.epoch+=1; self.selected.clear(); self.thumbs.clear(); self.thumb_requested.clear(); self.model.reset(); self.set_related([]); options=self.options; mode='move' if self.in_place else 'copy'; self.status='Discovering and identifying files...'; self.last_sort=''
        self.scanning=True
        self.scan_phase='discovering'
        self.scan_states={}
        self.scan_total=0
        self.scan_completed=0
        self.scan_discovered=0
        self.scan_folder=str(src)
        def discovered(folder,count):
            self.scan_folder=folder
            self.scan_discovered=count
            self.notify()
        def prepared(media,related):
            self.scan_phase='identifying'
            self.scan_total=len(media)
            self.scan_discovered=len(media)+len(related)
            self.scan_states={uid:'queued' for uid in range(len(media))}
            self.model.reset(media)
            self.set_related(related)
            self.notify()
        def job():
            history=core.History()
            last_update=0
            def discovery(folder,count):
                nonlocal last_update
                now=time.monotonic()
                if now-last_update>=.1:
                    last_update=now
                    self.invoke.emit(lambda folder=folder,count=count:discovered(folder,count))
            media,related=related_media.inventory(src,excluded,core.VIDEO,core.is_link,core.parse,discovery)
            jobs = connections.download_list(self.services.profiles)
            held = {m.source for m in media if connections.holding(m.source, jobs)}
            for m in media:
                if m.source not in held:
                    continue
                m.status = 'Downloading · ' + str(connections.holding(m.source, jobs)['progress']) + '%'
            related = [e for e in related if not connections.holding(e['path'], jobs)]
            history.restore_related(media,related)
            self.invoke.emit(lambda: self.set_downloads(jobs))
            self.invoke.emit(lambda:prepared(media,related))
            for uid, item in enumerate(media):
                if item.source in held:
                    self.invoke.emit(lambda uid=uid: self.scan_finished_item(uid))
            return core.identify_batch(((uid, m) for uid, m in enumerate(media) if m.source not in held),
                self.catalog,history,dest,mode,options=options,
                started=lambda uid:self.invoke.emit(lambda uid=uid:self.scan_started_item(uid)),
                report=lambda uid,m:self.invoke.emit(lambda uid=uid:self.scan_finished_item(uid)),
                finish_scan_on_setup=True)
        def done(result):
            self.scanning=False
            self.scan_phase='complete'
            self.all_changed()
            if result['setup']:
                self.status = 'Scan complete. Connect TMDb for movie lookup, or create entries manually.'
            else: self.status=f"Scan complete. {result['completed']} files, {result['remembered']} remembered, {result['errors']} errors."
            waiting = sum(m.status.startswith('Downloading ·') for m in self.items)
            if waiting:
                self.status += f' {waiting} waiting for qBittorrent.'
            if self.related:
                unassigned=sum(not extra['owner'] for extra in self.related)
                self.status+=f" Found {len(self.related)} bonus videos."
                if unassigned:
                    self.status+=f" {unassigned} need an association in Related media."
            if any(row['path'] == str(src) for row in self.watch.config['folders']):
                self.watch.reviewed(str(src))
        self.work(job,done)
        self.scanStarted.emit()
    def set_downloads(self, jobs):
        self.downloads_now = jobs
        self.connectionsChanged.emit()

    def scan_started_item(self,uid):
        self.scan_states[uid]='identifying'
        self.model.changed(uid)
        self.notify()

    def scan_finished_item(self,uid):
        if self.scan_states.get(uid)!='complete':
            self.scan_completed+=1
        self.scan_states[uid]='complete'
        self.model.changed(uid)
        self.relatedMediaChanged.emit()
        self.notify()

    def set_related(self, related):
        self.related = related
        self.relatedMediaChanged.emit()
        self.stateChanged.emit()

    @Property('QVariantList',notify=relatedMediaChanged)
    def relatedMedia(self):
        return [dict(extra,name=Path(extra['path']).name) for extra in self.related]

    @Property('QVariantList',notify=relatedMediaChanged)
    def relatedParents(self):
        return [{'path': '', 'title': 'Leave in source'}] + [
            {'path': str(m.source),
             'title': (m.chosen or {}).get('title',m.query) + ' · ' + m.source.name}
            for m in self.items if m.status not in {core.REJECTED,core.REJECT_MOVED,core.REJECT_RECYCLED}
        ]

    @Property('QVariantList',constant=True)
    def extraTypes(self):
        return related_media.EXTRA_TYPES

    @Slot(str,str,str)
    def assignRelatedMedia(self,path,owner,category):
        if self.busy or category not in related_media.EXTRA_TYPES:
            return
        if owner and owner not in {str(m.source) for m in self.items}:
            return
        for extra in self.related:
            if extra['path'] == path:
                updated=dict(extra,owner=owner,category=category,reason='Chosen by you')
                try:
                    core.History().save_related(updated)
                except (OSError,sqlite3.Error) as exc:
                    self.toast.emit('Could not save the bonus association: '+str(exc))
                    return
                extra.update(updated)
                related_media.attach(self.items,self.related)
                self.recheck()
                self.all_changed()
                self.stateChanged.emit()
                break

    @Slot(int)
    def requestThumbnail(self,uid):
        if self.mutating or not 0<=uid<len(self.items) or self.items[uid].status.startswith('Download'): return
        m=self.items[uid]; path=self.actual(m); key=(uid,str(path),self.epoch)
        if key in self.thumb_requested: return
        self.thumb_requested.add(key); epoch=self.epoch
        def done(frame,error):
            if epoch!=self.epoch or uid>=len(self.items) or self.items[uid] is not m: return
            if frame: self.thumbs[uid]=QUrl.fromLocalFile(str(frame.path)).toString(); self.model.changed(uid)
        if not self.previews.request(path,done,size=(160,90),fraction=.1): self.thumb_requested.discard(key)
    @Slot(int,float,int)
    def requestHover(self,uid,fraction,token):
        if self.mutating or not 0<=uid<len(self.items) or self.items[uid].status.startswith('Download'): return
        epoch=self.epoch
        def done(frame,error):
            if epoch==self.epoch and frame: self.hoverReady.emit(uid,token,QUrl.fromLocalFile(str(frame.path)).toString(),timestamp(frame.seconds)+' / '+timestamp(frame.duration))
        self.previews.request(self.actual(self.items[uid]),done,size=(320,180),fraction=max(0,min(1,fraction)))
    @Slot()
    def skipSelected(self):
        if self.busy: return
        history = core.History()
        skipped = 0
        for uid in self.selected_visible():
            media = self.items[uid]
            if media.status != 'Ready' and not core.unresolved_media([media]):
                continue
            try:
                history.save(replace(media, chosen=None, runtime_check={}, status='Skipped by you'))
            except OSError:
                self.toast.emit(f'Could not update {media.source.name}. Scan the folder again.')
                continue
            media.chosen = None
            media.runtime_check = {}
            media.status = 'Skipped by you'
            self.model.changed(uid)
            skipped += 1
        if skipped:
            self.status = f'Marked {skipped} files as skipped.'
        self.notify()
    @Slot()
    def reidentifySelected(self):
        ids=[i for i in self.selected_visible() if self.items[i].status not in {core.REJECTED,core.REJECT_MOVED,core.REJECT_RECYCLED}]
        if not ids or self.busy: return
        self.scanning=True
        self.scan_phase='identifying'
        self.scan_total=len(ids)
        self.scan_completed=0
        self.scan_states={uid:'queued' for uid in ids}
        for uid in ids:
            m=self.items[uid]; m.source=self.actual(m); m.chosen=None; m.runtime_check={}; m.cached=False; m.status='Re-identifying'; self.model.changed(uid)
        def job():
            return core.identify_batch([(i,self.items[i]) for i in ids],self.catalog,reidentify=True,
                started=lambda uid:self.invoke.emit(lambda uid=uid:self.scan_started_item(uid)),
                report=lambda uid,m:self.invoke.emit(lambda uid=uid:self.scan_finished_item(uid)))
        def done(result):
            self.scanning=False
            self.scan_phase='complete'
            self.all_changed()
            self.status=f"Re-identified {result['completed']} files; {result['errors']} errors."
            if result['setup']: self.status=result['setup']; self.dialogRequested.emit({'kind':'database','title':'Connect TMDb'})
        self.work(job,done)
    @Slot(str)
    def setRuntimeFilter(self,value):
        if value not in {'Any length','Matches','Differs','Unknown','Unchecked'}: return
        self.proxy.runtime=value; self.proxy.invalidateFilter(); self.notify()
    def measure_runtime(self,path,candidate,kind,season,episode,episode_end=None):
        if candidate.get('provider') == 'Manual':
            return {**core.compare_runtime(None, None), 'label': 'No database runtime for this manual entry'}
        try: local=self.previews.probe(path)[2]['duration']
        except (OSError,RuntimeError,ValueError) as exc: return {**core.compare_runtime(None,None),'label':'File runtime unavailable: '+str(exc)}
        try: expected=self.catalog.expected_runtime(candidate,kind,season,episode,episode_end)
        except (OSError,RuntimeError,ValueError) as exc: return {**core.compare_runtime(local,None),'label':'Database runtime unavailable: '+str(exc)}
        if episode_end and expected is None:
            return {**core.compare_runtime(local,None),'label':'Combined episode runtime unavailable'}
        return core.compare_runtime(local,expected)
    @Slot()
    def checkRuntimes(self):
        if self.busy: return
        ids=[i for i in (self.selected_visible() or self.visible_ids()) if self.items[i].chosen]
        if not ids: self.toast.emit('Identify files before checking their runtimes.'); return
        jobs=[(i,self.actual(m),m.chosen,m.kind,m.season,m.episode,m.episode_end) for i in ids for m in [self.items[i]]]
        self.status=f'Checking runtimes for {len(jobs)} files...'
        def apply(uid,result):
            self.items[uid].runtime_check=result; self.model.changed(uid); self.notify()
        def check(job):
            uid,path,candidate,kind,season,episode,episode_end=job
            try:
                stat=path.stat()
                if (stat.st_size,stat.st_mtime_ns)!=self.items[uid].signature: raise ValueError('File changed; scan again.')
                result=self.measure_runtime(path,candidate,kind,season,episode,episode_end)
                updated=path.stat()
                if (updated.st_size,updated.st_mtime_ns)!=(stat.st_size,stat.st_mtime_ns): raise ValueError('File changed; scan again.')
            except (OSError,ValueError) as exc:
                result={**core.compare_runtime(None,None),'label':str(exc)}
            result['key']=runtime_key(candidate,kind,season,episode,episode_end)
            return uid,path,result
        def run():
            self.activity.phase('Checking runtimes',len(jobs))
            counts={'Matches':0,'Differs':0,'Unknown':0}
            history=core.History()
            with ThreadPoolExecutor(max_workers=8) as pool:
                for start in range(0,len(jobs),32):
                    for future in as_completed([pool.submit(check,j) for j in jobs[start:start+32]]):
                        uid,path,result=future.result(); counts[result['status']]+=1
                        self.activity.advance(result['status']=='Unknown')
                        self.activity.item(path.name, 'Last checked')
                        if result['status']!='Unknown':
                            try: history.save(replace(self.items[uid],source=path,runtime_check=result))
                            except OSError: pass
                        self.invoke.emit(lambda uid=uid,result=result:apply(uid,result))
            return counts
        def done(counts):
            self.status=f"Runtime check complete: {counts['Matches']} match, {counts['Differs']} differ, {counts['Unknown']} unknown."
        self.work(run,done,phase='Checking runtimes')
    @Slot()
    def requestDatabase(self):
        self.dialogRequested.emit({'kind':'database'})
    @Slot(str,str,str)
    def setLayouts(self,movie,show,ids):
        if self.busy: return
        try: self.options=core.SortOptions(movie,show,ids,self.options.rename_files,self.options.direct_library)
        except ValueError as exc: self.toast.emit(str(exc)); return
        self.recheck(); self.save(); self.stateChanged.emit()
    @Slot(str)
    def setPreset(self,name):
        if not self.busy and name in core.LAYOUT_PRESETS:
            self.options=replace(core.LAYOUT_PRESETS[name].options,rename_files=self.options.rename_files,direct_library=self.options.direct_library); self.recheck(); self.save(); self.stateChanged.emit()
    @Slot(bool)
    def setDirectLibrary(self,enabled):
        if self.busy or self.pending or self.options.direct_library==enabled: return
        self.options=replace(self.options,direct_library=enabled)
        self.recheck(); self.save(); self.stateChanged.emit()
    @Slot(str,str,str,bool,result='QVariantList')
    @Slot(str,str,str,bool,bool,result='QVariantList')
    def layoutExamples(self,movie,show,ids,rename,direct=False):
        options=core.SortOptions(movie,show,ids,rename,direct)
        examples=[
            core.Media(Path('Example.Movie.2020.mp4'),'Example Movie','2020',chosen={'title':'Example Movie','year':'2020','provider':'TMDB','id':12345}),
            core.Media(Path('Example.Show.S01E02.mkv'),'Example Show','2018',1,2,chosen={'title':'Example Show','year':'2018','provider':'TVmaze','id':1,'external_ids':{'thetvdb':54321}}),
        ]
        return [core.destination(m,Path('.'),options).as_posix() for m in examples]
    @Slot(str)
    def openGuide(self,server):
        docs={'Plex':core.PLEX_DOCS,'Jellyfin':core.JELLYFIN_DOCS,'Emby':core.EMBY_DOCS}.get(server)
        if docs: QDesktopServices.openUrl(QUrl(docs[0][1]))
    @Slot(str)
    def saveToken(self,token):
        if self.busy: return
        token=token.strip(); core.DATA.mkdir(parents=True,exist_ok=True); (core.DATA/'tmdb-token.txt').write_text(token,encoding='utf-8')
        if token: os.environ['SORTRR_TMDB_TOKEN']=token
        else: os.environ.pop('SORTRR_TMDB_TOKEN',None)
        self.catalog=core.Catalog(); self.status='TMDb connection saved. Scan again to use it.'; self.stateChanged.emit()
    @Slot(str)
    def openUrl(self,url):
        parsed=core.urllib.parse.urlsplit(url)
        if parsed.scheme=='https' and parsed.hostname in {'www.themoviedb.org','www.tvmaze.com','support.plex.tv','jellyfin.org','emby.media'}: QDesktopServices.openUrl(QUrl(url))
    def recheck_match(self, media, output, history):
        if media.status in {'Moved', 'Renamed'}:
            media.source = self.actual(media)
            for extra in media.extras:
                extra['owner'] = str(media.source)
        if not media.source.exists():
            media.status = 'File unavailable; scan again'
        elif history.key(media.source) == history.key(core.destination(media, output, self.options)):
            media.status = 'Ready' if core.needs_sort(media,core.destination(media,output,self.options),self.options) else 'Already organized'
        elif history.processed(media, output, 'move' if self.in_place else 'copy', self.options):
            media.status = 'Previously moved' if self.in_place else 'Previously copied'
        else:
            media.status = 'Ready'

    def recheck(self):
        if not self.output():
            return
        output = Path(self.output()).expanduser()
        history = core.History()
        for uid, media in enumerate(self.items):
            if media.chosen and media.status in {'Ready', 'Copied', 'Moved', 'Renamed',
                                                'Already organized', 'Previously copied', 'Previously moved'}:
                self.recheck_match(media, output, history)
                self.model.changed(uid)

    @Property('QVariantMap', notify=libraryResultsChanged)
    def libraryResults(self):
        return self.check_result

    @Property('QVariantList', notify=stateChanged)
    def duplicateResults(self):
        return self.duplicate_results

    @Property(str, notify=stateChanged)
    def checkMessage(self):
        return self.check_message

    @Slot(str, str, str, str)
    def checkLibrary(self, url, key, local, remote):
        if self.busy or self.pending: return
        self.check_result = {}
        self.libraryResultsChanged.emit()
        self.check_message = ''
        if not local.strip():
            self.toast.emit('Choose a local library folder.')
            return
        self.status = 'Reading Jellyfin library…'
        def job():
            saved = self.services.profiles.get('Jellyfin')
            if not key and saved and saved.url == url.strip():
                key_value = saved.secret
            else:
                key_value = key
            server = (connections.Client(saved) if saved and saved.url == url.strip() and not key
                      else library_check.Server(url, key_value))
            jobs = connections.download_list(self.services.profiles)
            return library_check.check(server, local, remote, self.catalog, activity=self.activity,
                                       downloading=lambda path: connections.holding(path, jobs))
        def done(result):
            self.check_result = result
            self.libraryResultsChanged.emit()
            self.status = result['summary']
        self.work(job,done,phase='Connecting to Jellyfin')

    @Slot(str, str, 'QVariantList')
    def prepareRequests(self, url, key, selected):
        if self.busy or self.pending: return
        gaps = self.check_result.get('gaps', [])
        chosen = [gap for index, gap in enumerate(gaps) if index in selected]
        if not chosen: return
        try:
            saved = self.services.profiles.get('Seerr')
            server = (connections.Client(saved) if saved and not key and saved.url == url.strip()
                      else library_check.Server(url, key, True))
        except ValueError as exc:
            self.toast.emit(str(exc))
            return
        self.pending = ('seerr', (server,chosen))
        self.dialogRequested.emit({'kind':'confirm', 'action':'seerr', 'title':'Request seasons in Seerr',
            'text':'Seerr requests entire seasons. Review the missing episodes below. Already requested or available seasons are skipped.',
            'rows':[{'label':gap['title'], 'detail':gap['detail']} for gap in chosen], 'button':'Send requests'})

    @Slot()
    def compareDuplicates(self):
        if self.busy or self.pending: return
        self.duplicate_results = []
        self.status = 'Checking duplicate copies…'
        def job():
            return duplicates.compare(self.previews, self.items,lambda text:None,activity=self.activity)
        def done(result):
            self.duplicate_results = result
            self.status = f'{len(result)} duplicate groups checked.'
        self.work(job,done,phase='Checking duplicate copies')

    @Slot(int, int)
    def prepareDuplicate(self, index, uid):
        if self.busy or self.pending or self.active_sort or not 0 <= index < len(self.duplicate_results): return
        copies = self.duplicate_results[index]['copies']
        if uid not in [r['uid'] for r in copies]: return
        ids = [r['uid'] for r in copies]
        if not any(set(group)==set(ids) for group in duplicates.groups(self.items)):
            self.toast.emit('The review changed. Compare these copies again.')
            return
        self.pending = ('duplicate', (ids,uid))
        self.dialogRequested.emit({'kind':'confirm', 'action':'duplicate', 'title':'Keep this copy?',
            'text':'Mark the other videos as rejected. You can choose their destination in Organize. Their sidecars stay in place.',
            'rows':[{'label': 'Keep' if r['uid']==uid else 'Reject', 'detail': r['path']} for r in copies],
            'button':'Mark rejects'})

    @Slot()
    def pauseSort(self):
        if self.sort_running:
            self.pause_sort.set()
            self.status = 'Pausing after the current file group…'
            self.stateChanged.emit()

    @Slot()
    def resumeSort(self):
        if self.busy or self.pending or not self.active_sort: return
        self.pending = ('sort', None)
        self.dialogRequested.emit({'kind':'confirm', 'action':'sort', 'title':'Resume interrupted sort',
            'text': self.active_sort + '. Continue the original plan, including its cleanup and reject choices.',
            'rows':[], 'button':'Resume sort'})

    @Slot()
    def discardSort(self):
        if self.busy or self.pending or not self.active_sort: return
        self.pending = ('discard-sort', None)
        self.dialogRequested.emit({'kind':'confirm', 'action':'discard-sort', 'title':'Discard saved sort?',
            'text':'Completed changes stay in change history. Remaining files will need a new plan.',
            'rows':[], 'button':'Discard plan'})

    @Slot(str)
    @Slot(str, str)
    def prepareSort(self, scope, reject_mode='leave', checked=None):
        if self.busy or reject_mode not in {'leave', 'folder', 'recycle'}:
            return
        if self.active_sort:
            self.toast.emit('Resume or discard the saved sort first.')
            return
        if scope == 'all':
            ids = range(len(self.items))
        elif scope == 'selected':
            ids = self.selected_visible()
        elif scope == 'visible':
            ids = self.visible_ids()
        elif scope == 'none':
            ids = []
        else:
            return
        items = [self.items[i] for i in ids if self.items[i].chosen and self.items[i].status == 'Ready']
        rejected = [m for m in self.items if m.status == core.REJECTED] if reject_mode != 'leave' else []
        if not items and not rejected:
            self.toast.emit('Choose ready or rejected files to include in the plan.')
            return

        source = Path(self.source).expanduser().resolve()
        mode = 'Move' if self.in_place else 'Copy'
        output = None
        rows = []
        messages = []
        if items:
            if not self.output():
                self.toast.emit('Choose a library destination for the ready files.')
                return
            output = Path(self.output()).expanduser().resolve()
            if not self.in_place and source.is_relative_to(output):
                self.toast.emit('Choose a library folder that does not contain the source folder.')
                return
            if output.exists() and not output.is_dir():
                self.toast.emit('The library destination must be a folder.')
                return
            if checked is None and any(k in self.services.profiles for k in connections.MANAGERS):
                proposed = [replace(m, managed_folder='') for m in items]
                def inspect():
                    notices = connections.attach_paths(proposed, self.services.profiles, output, self.options)
                    return [m.managed_folder for m in proposed], notices
                self.work(inspect, lambda result: self.prepareSort(scope, reject_mode, result),
                          phase='Checking registered media folders')
                return
            if checked is not None:
                folders, notices = checked
                if len(items) != len(folders):
                    self.toast.emit('The selection changed. Preview again.')
                    return
                for media, folder in zip(items, folders):
                    media.managed_folder = folder
                messages.extend(notices[:2])
                if len(notices) > 2:
                    messages.append(f"{len(notices)-2} more folder notes. Review the paths below.")
            else:
                for media in items:
                    media.managed_folder = ''
            rows.extend({'label': m.source.name, 'detail': str(core.destination(m, output, self.options))}
                        for m in items)
            for media in items:
                for extra_source, extra_target in related_media.targets(media,core.destination(media,output,self.options),self.options):
                    rows.append({'label': 'Bonus · ' + extra_source.name, 'detail': str(extra_target)})
            extra_count = sum(len(media.extras) for media in items)
            if extra_count:
                messages.append(f'Includes {extra_count} related bonus videos and matching subtitles.')
            if any(not extra['owner'] for extra in self.related):
                messages.append('Unassigned bonus videos stay in the source. Use Related media to attach them.')
            ready_label = 'ready file' if len(items) == 1 else 'ready files'
            messages.append(f'{mode} {len(items)} {ready_label} to {output}.')
            if self.auto_cleanup:
                messages.append('Common source junk will be archived after each successful group.')

        reject_root = None
        reject_paths = []
        if rejected:
            reject_label = 'rejected file' if len(rejected) == 1 else 'rejected files'
            if reject_mode == 'folder':
                if not self.reject_folder:
                    self.toast.emit('Choose a destination for rejected files.')
                    return
                reject_root = Path(self.reject_folder).expanduser().resolve()
                if source.is_relative_to(reject_root) or (reject_root.exists() and not reject_root.is_dir()):
                    self.toast.emit('Choose a reject folder that is separate from the source root.')
                    return
                messages.append(f'Move {len(rejected)} {reject_label} to {reject_root}, keeping their relative paths.')
            else:
                messages.append(f'Send {len(rejected)} {reject_label} to the Recycle Bin. Restore them in Windows if needed. Files on network shares or other drives that cannot recycle will be left in place.')
            for media in rejected:
                path = media.source.absolute()
                if not path.is_relative_to(source):
                    self.toast.emit('A rejected path is outside the source. Scan again before organizing.')
                    return
                target = reject_root / path.relative_to(source) if reject_root else None
                reject_paths.append((media, path, target))
                rows.append({'label': 'Rejected · ' + str(path), 'detail': str(target) if target else 'Recycle Bin'})

        count = len(items) + len(reject_paths)
        file_label = f'{count} file' + ('s' if count != 1 else '')
        if rejected:
            title = f'Organize {file_label}' if items else f'Handle {file_label} marked as rejected'
            button = 'Apply plan' if items else ('Move rejected files' if reject_root else 'Send to Recycle Bin')
        else:
            title = button = f'{mode} {file_label}'
        if self.skip_move_checksums and ((items and mode == 'Move') or reject_root):
            messages.append('Same-drive moves will use file details instead of checksums for restore checks.')
        self.pending = ('sort', (items, output, source, mode.lower(), self.options, self.auto_cleanup,
                                 reject_paths, reject_root, self.skip_move_checksums))
        self.dialogRequested.emit({'kind': 'confirm', 'action': 'sort', 'title': title,
                                   'text': ' '.join(messages), 'rows': rows, 'button': button})

    @staticmethod
    def recycle_file(path):
        if os.name == 'nt':
            from ctypes import windll
            # Windows Recycle Bin is only used here on fixed local volumes.
            if windll.kernel32.GetDriveTypeW(str(path.anchor)) != 3:
                raise OSError('Recycle Bin needs a local fixed drive. Choose a reject folder instead.')
        file = QFile(path.as_posix())
        if not file.moveToTrash():
            raise OSError('Could not send to the Recycle Bin: ' + file.errorString())

    def read_change_history(self):
        runs = {}
        journals = core.change_journals()
        self.activity.phase('Reading change history',len(journals),unit='operations')
        for path in journals:
            self.activity.item(path.name)
            try:
                changes = core.read_file_changes(path)
                if changes:
                    runs[path.name] = (changes, '')
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                runs[path.name] = ([], 'This operation log could not be read.')
            self.activity.advance()
        trails = core.file_trails({name: changes for name, (changes, _) in runs.items()})
        return runs, {f'{trail.key[0]}:{trail.key[1]}': trail for trail in reversed(trails)}

    def update_change_history(self, snapshot):
        self.change_runs, self.file_trails = snapshot
        self.changeHistoryChanged.emit()

    @Slot()
    def loadChangeHistory(self):
        self.work(self.read_change_history, self.update_change_history,phase='Reading change history')

    @Property('QVariantList', notify=changeHistoryChanged)
    def changeHistory(self):
        rows = []
        for name, (changes, error) in self.change_runs.items():
            labels = dict.fromkeys(core.CHANGE_LABELS[c.record['mode']] for c in changes)
            stamp = datetime.fromtimestamp(int(Path(name).stem[4:]) / 1e9)
            rows.append({
                'id': name, 'date': stamp.strftime('%b %d, %Y  %I:%M:%S %p'),
                'label': ' + '.join(labels) or 'Unreadable operation',
                'count': len(changes), 'remaining': sum(c.reversible for c in changes),
                'reverted': sum(c.reverted for c in changes), 'error': error,
            })
        return rows

    @Slot(str, result='QVariantList')
    def fileChanges(self, run):
        changes, _ = self.change_runs.get(run, ([], ''))
        errors = self.change_errors.get(run, {})
        return [{
            'id': str(c.index), 'label': core.CHANGE_LABELS[c.record['mode']],
            'source': c.record['source'], 'target': c.record['target'],
            'mode': c.record['mode'], 'reversible': c.reversible,
            'status': ('Reverted' if c.reverted else 'Restore in Windows Recycle Bin' if c.record['mode'] == 'recycle'
                       else errors.get(c.index) or ('Check on revert' if c.record['event'] == 'intent' else '')),
        } for c in changes]

    @Slot(str, result='QVariantList')
    def searchFileHistory(self, query):
        query = query.strip().casefold().replace('\\', '/')
        if not query:
            return []
        results = []
        for key, trail in self.file_trails.items():
            if not any(query in path.casefold().replace('\\', '/') for path in trail.aliases):
                continue
            first = trail.steps[0][1].record
            stamp = datetime.fromtimestamp(int(Path(trail.steps[-1][0]).stem[4:]) / 1e9)
            results.append({
                'id': key, 'name': Path(trail.original).name, 'original': trail.original,
                'current': trail.current, 'count': len(trail.steps), 'status': trail.unavailable,
                'copy': first['mode'] == 'copy', 'canRestore': trail.can_restore,
                'date': stamp.strftime('%b %d, %Y  %I:%M:%S %p'),
            })
        return results

    @Slot(str)
    def prepareOriginalRestore(self, key):
        trail = self.file_trails.get(key)
        if self.busy or not trail or not trail.can_restore:
            return
        count = len(trail.steps)
        is_copy = trail.steps[0][1].record['mode'] == 'copy'
        self.pending = ('restore-original', tuple((name, change.index) for name, change in trail.steps))
        self.dialogRequested.emit({
            'kind': 'confirm', 'action': 'restore-original', 'title': 'Restore original file',
            'text': (
                'Sortrr will keep the unchanged original and remove this verified copy.'
                if is_copy else 'Sortrr will return this file to its original name and folder.'
            ) + (f' This reverses {count} recorded changes for this file.' if count > 1 else ''),
            'rows': [{'label': 'Latest recorded path', 'detail': trail.current},
                     {'label': 'Original path', 'detail': trail.original}],
            'button': 'Restore original',
        })

    @Slot(str, 'QVariantList')
    def prepareFileRevert(self, run, selected):
        if self.busy or run not in self.change_runs:
            return
        chosen = set(selected)
        rows = [row for row in self.fileChanges(run) if row['reversible'] and (not chosen or row['id'] in chosen)]
        if not rows:
            return
        self.pending = ('revert', (run, [int(row['id']) for row in rows]))
        count = len(rows)
        self.dialogRequested.emit({
            'kind': 'confirm', 'action': 'revert',
            'title': 'Revert 1 change' if count == 1 else f'Revert {count} changes',
            'text': ('Sortrr will restore original paths and names, or remove unchanged copies it created. '
                     'Edited files, occupied paths, and paths needed by newer changes are skipped.'),
            'rows': [{'label': row['label'] + '  |  ' + Path(row['source']).name,
                      'detail': row['target'] if row['mode'] == 'copy' else row['source']} for row in rows],
            'button': 'Revert changes',
        })

    @Slot(str)
    def prepare(self,action):
        if action == 'clear' and self.watch.busy:
            self.toast.emit('Wait for the background scan to finish before clearing the cache.')
            return
        if self.busy: return
        if action=='sort':
            self.prepareSort('visible')
        elif action=='rename':
            items=[self.items[i] for i in self.selected_visible() if self.items[i].chosen]
            if not items: self.toast.emit('Select identified files to rename.'); return
            for m in items: m.source=self.actual(m)
            def done(changes):
                self.pending=(action,items); self.dialogRequested.emit({'kind':'confirm','action':action,'title':'Rename in current folders','text':'Media, matching subtitles and assets follow the selected preset. Existing files are preserved.','rows':[{'label':c.source.name,'detail':c.target.name+(' - '+c.error if c.error else '')} for c in changes],'button':'Rename files'})
            self.work(lambda:core.plan_renames(items,self.options,self.activity),done,phase='Previewing names')
        elif action=='cleanup':
            if not self.source or not Path(self.source).is_dir(): self.toast.emit('Choose a source folder first.'); return
            root=Path(self.source).resolve(); output=Path(self.output()).resolve() if self.output() else None; excluded=[output] if output and output!=root else [root/'Movies',root/'TV Shows']
            def done(plan):
                possible_empty = core.cleanup_empty_folders(plan, {item.path for item in plan.files})
                if not plan.files and not possible_empty:
                    self.toast.emit('No cleanup candidates or empty folders were found in the source.')
                    return
                self.pending = (action, plan)
                rows = [{'label': str(item.path.relative_to(plan.root)), 'detail': item.category,
                         'path': str(item.path), 'checked': item.recommended} for item in plan.files]
                self.dialogRequested.emit({
                    'kind': 'confirm', 'action': action, 'title': 'Review source cleanup',
                    'text': ('Selected items move to .sortrr-trash for recovery. '
                             'Sortrr preselects system junk and checksums. Archived files still use disk space.'),
                    'rows': rows, 'canRemoveEmpty': bool(possible_empty), 'button': 'Archive selected items',
                })
            self.work(lambda:core.plan_cleanup(root,excluded,self.activity),done,phase='Inspecting source folders')
        elif action in {'undo','clear'}:
            self.pending=(action,None); self.dialogRequested.emit({'kind':'confirm','action':action,'title':'Undo last operation' if action=='undo' else 'Clear identification cache','text':'Restore unchanged moved, renamed and cleaned files; remove unchanged copies. Occupied paths are preserved.' if action=='undo' else 'Forget saved progress, matches, skips, reject marks, API responses, artwork and cached video previews. Media and file change history are preserved.','rows':[],'button':'Undo operation' if action=='undo' else 'Clear cache'})
    @Slot()
    def cancelPlan(self):
        if self.pending and self.pending[0] == 'sort' and self.pending[1]:
            for media in self.pending[1][0]:
                media.managed_folder = ''
        self.pending = None

    @Slot(str,'QVariantList',bool)
    def confirm(self,action,paths,remove_empty):
        if action == 'clear' and self.watch.busy:
            self.toast.emit('Wait for the background scan to finish before clearing the cache.')
            return
        if self.busy or not self.pending or self.pending[0]!=action: return
        payload=self.pending[1]; self.pending=None
        if action == 'sort':
            self.duplicate_results = []
            self.connection_message = ""
            self.connection_findings = []
            self.connectionsChanged.emit()
            self.check_result = {}
            self.libraryResultsChanged.emit()
            self.pause_sort.clear()
            self.sort_running = True
        def job():
            if action == 'repair-path':
                return None, connections.repair(self.services.profiles, payload)
            if action == 'seerr':
                return None, library_check.submit(*payload,activity=self.activity)
            if action == 'duplicate':
                ids, keep = payload
                decisions = []
                for uid in ids:
                    m = self.items[uid]
                    stat = m.source.stat()
                    if (stat.st_size,stat.st_mtime_ns)!=m.signature:
                        raise ValueError('File changed. Scan again before marking rejects.')
                    if uid != keep:
                        decisions.append((uid,replace(m, chosen=None, status=core.REJECTED,
                            runtime_check={}, candidates=m.candidates or [m.chosen])))
                history = core.History()
                with history.connect() as db:
                    for uid, decision in decisions:
                        if not history.save(decision, db=db):
                            raise ValueError('File changed. Scan again before marking rejects.')
                return None, f'Marked {len(decisions)} duplicate videos as rejected.', decisions
            if action == 'sort':
                if 'qBittorrent' in self.services.profiles:
                    self.verify_sort(payload)
                result = sort_session.execute(payload, self.pause_sort, lambda text:None, self.recycle_file, self.activity)
                if not self.pause_sort.is_set() and any(name in self.services.profiles for name in (*connections.SERVERS, 'Seerr')):
                    try:
                        verified = [m for m in result[3] if m.organized_path]
                        findings = connections.audit(self.services.profiles, verified, self.activity)
                    except (ValueError, OSError, KeyError, TypeError):
                        findings = [dict(title='Availability check incomplete', detail='Retry in Connections.')]
                    self.invoke.emit(lambda: self.show_connection_results(findings))
                return result
            if action == 'discard-sort':
                sort_session.path().unlink(missing_ok=True)
                return None, 'Saved sort discarded. Scan again to review the remaining files.'
            if action=='rename':
                connections.ensure_idle((m.source for m in payload), self.services.profiles)
                for m in payload: m.status='Ready'
                self.activity.phase('Renaming files',len(payload))
                count,journal=core.organize(payload,self.output() or self.source,mode='rename',options=self.options,activity=self.activity)
                return journal,f'Renamed {count} media files and matching companions.'
            if action=='cleanup':
                connections.ensure_idle((Path(p) for p in paths), self.services.profiles)
                result,journal=core.apply_cleanup(payload,set(Path(p) for p in paths),remove_empty,
                                                  skip_move_checksums=self.skip_move_checksums,activity=self.activity)
                return journal,f"Archived {result['files']} files; removed {result['folders']} empty folders; {len(result['skipped'])} skipped."
            if action == 'restore-original':
                try:
                    trail = core.restore_original_file(payload,self.activity)
                except (OSError, ValueError) as exc:
                    return None, f'Restore stopped. {exc}'
                return None, f'Restored {Path(trail.original).name} to its original location.'
            if action in {'undo', 'revert'}:
                journals = core.change_journals()
                if action == 'revert':
                    name, selected = payload
                    journal = core.DATA / name
                    if journal not in journals:
                        raise ValueError('The selected operation log is unavailable.')
                else:
                    selected = None
                    journal = next((path for path in journals if core.read_file_changes(path)), None)
                    if journal is not None and not any(c.reversible for c in core.read_file_changes(journal)):
                        return None, 'No reversible changes in the latest operation. Open Change history to choose an older one.'
                if journal is None:
                    return None, 'No operation to revert.'
                count, skipped = core.revert_file_changes(journal, selected,self.activity)
                message = f'Reverted {count} of {count + len(skipped)} changes.'
                if skipped:
                    message += f' Skipped {len(skipped)}. ' + (next(iter(skipped.values())) if action == 'undo'
                                                              else 'See the affected rows for details.')
                return journal, message, (selected, skipped)
            self.details_pool.shutdown(wait=True,cancel_futures=True)
            try:
                core.History().clear()
                self.catalog.clear_cache()
                cache_storage.clear(cache_storage.root(core.DATA), self.activity)
            finally:
                self.details_pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='sortrr-info')
            (core.DATA / 'progress.json').unlink(missing_ok=True)
            for m in self.items:
                if m.status not in {core.REJECT_MOVED, core.REJECT_RECYCLED}:
                    m.chosen=None; m.candidates=[]; m.runtime_check={}; m.cached=False; m.status='Not identified'
            return None,'Cache cleared. Scan to identify files again.'
        def done(result):
            journal,text,*extra=result
            if action == 'repair-path':
                self.connection_findings = [r for r in self.connection_findings if (r.get('repair') or r.get('rescan')) != payload]
                self.connection_message = text
                self.connectionsChanged.emit()
                self.toast.emit(text)
            if action == 'seerr':
                self.check_message = text
                self.check_result = {**self.check_result, 'gaps': []}
                self.libraryResultsChanged.emit()
            if action == 'duplicate':
                for uid, decision in extra[0]:
                    self.items[uid] = decision
                self.duplicate_results = [g for g in self.duplicate_results
                                          if not any(r['uid']==payload[1] for r in g['copies'])]
                self.epoch += 1
            if action == 'sort':
                for media, target, error in extra[0]:
                    if not error:
                        media.status = core.REJECT_MOVED if target else core.REJECT_RECYCLED
                        media.organized_path = target
            if action == 'sort':
                for media in extra[1]:
                    media.managed_folder = ''
                if payload is None:
                    rows = {core.History.key(m.source): m for m in extra[1]}
                    rows.update({core.History.key(m.source): m for m, _, _ in extra[0]})
                    for i, m in enumerate(self.items):
                        if core.History.key(m.source) in rows:
                            self.items[i] = rows[core.History.key(m.source)]
                    self.epoch += 1
                    self.selected.clear()
                    self.model.reset(self.items)
                if self.connection_message == "Checked after organizing":
                    text += " See Connections for availability."
                self.last_sort=text
            if action == 'discard-sort':
                self.active_sort = ''
                self.last_sort = ''
            if action=='clear':
                self.duplicate_results = []
                self.saved_progress=None
                self.thumbs.clear()
                self.thumb_requested.clear()
                self.cache_generation+=1
                self.cache_info.update(measuring=False)
                self.refreshCacheInfo()
            if action in {'undo', 'revert', 'restore-original'}:
                self.last_sort=''
                self.epoch+=1; self.selected.clear(); self.thumbs.clear(); self.thumb_requested.clear(); self.model.reset()
                text+=' Scan again to refresh the library.'
            self.status=text; self.all_changed()
            if action == 'revert':
                selected, skipped = extra[0]
                errors = self.change_errors.setdefault(journal.name, {})
                for index in selected:
                    errors.pop(index, None)
                errors.update(skipped)
            if action in {'revert', 'restore-original'}:
                self.loadChangeHistory()
        phases = {'sort':'Preparing sort', 'rename':'Preparing rename', 'cleanup':'Preparing cleanup',
                  'undo':'Finding last operation', 'revert':'Checking change history',
                  'restore-original':'Checking original file', 'clear':'Clearing cache',
                  'seerr':'Checking Seerr', 'duplicate':'Saving duplicate decisions', 'discard-sort':'Discarding plan'}
        self.save()
        self.work(job,done,mutation=action in {'sort','discard-sort','rename','cleanup','undo','revert','restore-original','clear'},
                  phase=phases[action])
    def show_connection_results(self, findings):
        self.connection_findings = findings
        self.connection_message = 'Checked after organizing'
        self.connectionsChanged.emit()

    @Slot(int)
    def openLocation(self,uid):
        if 0<=uid<len(self.items): QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.actual(self.items[uid]).parent)))
    @Slot(int)
    def openWizard(self,uid=-1):
        if self.busy or uid >= len(self.items):
            return
        if uid >= 0 and self.items[uid].status.startswith('Download'):
            self.toast.emit('Wait for the download to finish, then scan again.')
            return
        if uid >= 0 and self.items[uid].status in {core.REJECT_MOVED, core.REJECT_RECYCLED}:
            return
        unmatched = [i for i in self.visible_ids() if core.unresolved_media([self.items[i]])]
        if uid < 0 and not unmatched:
            self.toast.emit('No unresolved files in this view.')
            return
        self.wqueue = uid < 0 or uid in unmatched
        self.wids = unmatched if self.wqueue else [uid]
        self.windex = self.wids.index(uid) if uid in self.wids else 0
        self.wdrafts = {}
        self.wdeferred = set()
        self.show_step()

    def show_step(self):
        self.detail_generation += 1
        if self.detail_future:
            self.detail_future.cancel()
        self.player.stop()
        self.player.setSource(QUrl())
        self.frame_ready = False
        resolved = sum(bool(self.items[i].chosen) for i in self.wids)
        count = len(self.wids)
        if self.windex >= count:
            self.w = {'open': True, 'complete': True, 'queue': self.wqueue,
                      'index': count, 'count': count, 'resolved': resolved,
                      'rejectedCount': sum(self.items[i].status == core.REJECTED for i in self.wids)}
            self.wizardChanged.emit()
            return
        uid = self.wids[self.windex]
        media = self.items[uid]
        media.source = self.actual(media)
        draft = self.wdrafts.get(uid, {})
        candidates = draft.get('candidates', list(media.candidates))
        if media.chosen and not candidates:
            candidates = [media.chosen]
        selected = next((i for i, candidate in enumerate(candidates) if candidate == media.chosen), 0)
        path = media.source.absolute()
        unsupported = media.status.startswith('Unsupported')
        entry = {
            'open': True, 'complete': False, 'queue': self.wqueue, 'uid': uid,
            'index': self.windex, 'count': count, 'resolved': resolved, 'deferred': uid in self.wdeferred,
            'fileStatus': media.status, 'rejected': media.status == core.REJECTED, 'file': path.name, 'path': str(path),
            'query': draft.get('query', media.query), 'year': draft.get('year', media.year),
            'searchOpen': draft.get('searchOpen'),
            'manualMode': draft.get('manualMode', (media.chosen or {}).get('provider') == 'Manual'),
            'kind': draft.get('kind', media.kind), 'season': draft.get('season', media.season if media.season is not None else 1),
            'episode': draft.get('episode', media.episode or 1),
            'episodeEnd': draft.get('episodeEnd', media.episode_end or 0), 'candidates': candidates,
            'chosen': draft.get('chosen', selected) if candidates else -1, 'busy': False,
            'details': {}, 'poster': '', 'frame': '', 'metadata': [], 'timeline': [],
            'timelineLoading': True, 'previewIndex': -1,
            'unsupported': unsupported,
            'message': 'Correct the unsupported filename and rescan, or skip this file.' if unsupported else '',
        }
        if media.signature:
            entry['metadata'] = [QLocale.system().formattedDataSize(media.signature[0])]
        self.w = entry
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.wizardChanged.emit()
        self.load_wizard_timeline(path, entry)
        if not entry['manualMode'] and 0 <= entry['chosen'] < len(candidates):
            self.chooseCandidate(entry['chosen'])

    def load_wizard_timeline(self, path, entry):
        # One frame per active entry is queued at a time. Navigation discards stale callbacks.
        fractions = (0.02, 0.20, 0.40, 0.60, 0.80, 0.96)

        def request_frame(index):
            if self.closed or self.w is not entry:
                return
            if index == len(fractions):
                entry['timelineLoading'] = False
                if not any(frame['url'] for frame in entry['timeline']):
                    entry['previewMessage'] = 'Timeline thumbnails unavailable. Try playing the file.'
                self.wizardChanged.emit()
                return

            def frame_ready(frame, error):
                if self.w is not entry:
                    return
                if frame:
                    url = QUrl.fromLocalFile(str(frame.path)).toString()
                    entry['timeline'][index] = {
                        'url': url, 'time': timestamp(frame.seconds), 'position': round(frame.seconds * 1000),
                    }
                    if not entry['frame']:
                        entry['frame'] = url
                    self.wizardChanged.emit()
                request_frame(index + 1)

            if not self.previews.request(path, frame_ready, size=(240, 135), fraction=fractions[index]):
                QTimer.singleShot(160, lambda: request_frame(index))

        def probe_ready(info, error):
            if self.w is not entry:
                return
            if not info or not info['duration']:
                entry['timelineLoading'] = False
                entry['previewMessage'] = 'Could not read a timeline. Try playing the file.'
            if info:
                metadata = entry['metadata']
                if info['duration']:
                    metadata.insert(0, timestamp(info['duration']))
                if info.get('width') and info.get('height'):
                    metadata.append(f"{info['width']} × {info['height']}")
                if info.get('codec'):
                    metadata.append(info['codec'].upper())
                tracks = len(info['audio_tracks'])
                metadata.append(f"{tracks} audio track" + ('s' if tracks != 1 else ''))
                if info['duration']:
                    entry['timeline'] = [
                        {'url': '', 'time': timestamp(fraction * info['duration'])}
                        for fraction in fractions
                    ]
            self.wizardChanged.emit()
            if entry['timeline']:
                request_frame(0)

        def request_probe():
            if not self.closed and self.w is entry:
                if not self.previews.request_probe(path, probe_ready):
                    QTimer.singleShot(160, request_probe)

        request_probe()

    @Slot(str)
    def copyPath(self, path):
        if path:
            QGuiApplication.clipboard().setText(path)

    @Slot()
    def copyWizardPath(self):
        self.copyPath(self.w.get('path', ''))

    @Slot(int)
    def previewWizardFrame(self, index):
        frames = self.w.get('timeline', [])
        if not 0 <= index < len(frames) or not frames[index]['url']:
            return
        frame = frames[index]
        self.w['previewIndex'] = index
        self.w['frame'] = frame['url']
        if self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self.frame_ready = False
        self.w['pendingSeek'] = frame['position']
        self.apply_wizard_seek(self.player.isSeekable())
        self.playbackChanged.emit()
        self.wizardChanged.emit()

    def apply_wizard_seek(self, seekable):
        if seekable and 'pendingSeek' in self.w:
            self.player.setPosition(self.w.pop('pendingSeek'))

    def draft(self):
        if not self.w.get('complete') and 'uid' in self.w: self.wdrafts[self.w['uid']]={k:self.w.get(k) for k in ('query','year','kind','season','episode','episodeEnd','candidates','chosen','searchOpen','manualMode')}
    @Slot(str,str,str,int,int)
    @Slot(str,str,str,int,int,int)
    def updateWizard(self,q,y,k,s,e,episode_end=None):
        if self.w.get('busy') or self.w.get('complete'): return
        changed=self.w.get('kind')!=k
        if episode_end is None:
            episode_end=self.w.get('episodeEnd',0) if self.w.get('episode')==e else 0
        if k!='TV' or episode_end<=e: episode_end=0
        episode_changed=(self.w.get('season'),self.w.get('episode'),self.w.get('episodeEnd'))!=(s,e,episode_end)
        self.w.update(query=q.strip(),year=y.strip(),kind=k,season=s,episode=e,episodeEnd=episode_end)
        if changed: self.w.update(candidates=[],details={},poster='',runtime='',chosen=-1); self.detail_generation+=1
        self.draft(); self.wizardChanged.emit()
        if not self.w.get('manualMode') and not changed and k=='TV' and episode_changed: self.chooseCandidate(self.w.get('chosen',-1))
    @Slot()
    def searchWizard(self):
        if self.w.get('busy') or not self.w.get('query') or self.w.get('unsupported') or self.w.get('manualMode'): return
        m=self.items[self.w['uid']]; request=core.Media(m.source,self.w['query'],self.w['year'],0 if self.w['kind']=='TV' else None,1 if self.w['kind']=='TV' else None)
        self.w['busy']=True; self.w['message']='Searching '+core.History.provider(request)+'...'; self.wizardChanged.emit(); uid=self.w['uid']
        def wrapped():
            try:
                with self.catalog.fresh(): results=self.catalog.search(request)
                return results,None
            except Exception as exc: return [],str(exc)
        def done(result):
            if self.w.get('uid')!=uid: return
            results,error=result; self.w.update(busy=False,candidates=results,chosen=0 if results else -1,details={},poster='',runtime='',message=error or ('Select the result that matches the source file.' if results else 'No results. Try another title or media type.')); self.draft(); self.wizardChanged.emit()
            if results: self.chooseCandidate(0)
        self.work(wrapped,done)
    @Slot(int)
    def chooseCandidate(self,index):
        candidates=self.w.get('candidates',[])
        if not 0<=index<len(candidates): return
        self.w['chosen']=index; candidate=dict(candidates[index]); self.detail_generation+=1; generation=self.detail_generation; kind=self.w['kind']; season=self.w['season']; episode=self.w['episode']; episode_end=self.w.get('episodeEnd') or None; path=self.items[self.w['uid']].source
        self.w.update(runtime='Checking runtime...', runtimeResult={})
        self.w['details']={'title':candidate['title'],'info':core.entry_info_text(candidate),'provider':candidate.get('provider',''),'url':''}; self.w['poster']=''; self.w['detailLoading']=True; self.draft(); self.wizardChanged.emit()
        if self.detail_future: self.detail_future.cancel()
        def apply(data,error=None):
            if generation!=self.detail_generation or not self.w.get('open'): return
            self.w['detailLoading']=False
            if data: self.w['details']={'title':data.get('title') or data.get('name',candidate['title']),'info':core.entry_info_text(data),'provider':data.get('provider',''),'url':data.get('entry_url','')}
            elif error: self.w['details']['info']+='\n\nDetails unavailable: '+error
            self.wizardChanged.emit()
        def job():
            try: data=self.catalog.entry_details(candidate,kind)
            except Exception as exc: data={}; self.invoke.emit(lambda error=str(exc):apply(None,error))
            if data: self.invoke.emit(lambda:apply(data))
            try:
                url=self.catalog.poster_url(data); poster=self.art.poster(url) if url else None
            except Exception: poster=None
            def artwork():
                if generation==self.detail_generation and self.w.get('open'):
                    self.w['poster']=QUrl.fromLocalFile(str(poster)).toString() if poster else ''; self.wizardChanged.emit()
            self.invoke.emit(artwork)
            result=self.measure_runtime(path,candidate,kind,season,episode,episode_end)
            def runtime_ready():
                if generation==self.detail_generation and self.w.get('open'):
                    self.w['runtime']=result['label']
                    self.w['runtimeResult']={**result,'key':runtime_key(candidate,kind,season if kind=='TV' else None,episode if kind=='TV' else None,episode_end)}
                    self.wizardChanged.emit()
            self.invoke.emit(runtime_ready)
        self.detail_future=self.details_pool.submit(job)
    @Slot(int)
    def wizardMove(self,delta):
        if self.w.get('busy') or not self.w.get('open') or not self.wqueue:
            return
        index = self.windex + delta
        if 0 <= index < len(self.wids):
            self.draft()
            self.windex = index
            self.show_step()

    def advance_wizard(self):
        self.draft()
        pending = [
            i for i in range(len(self.wids))
            if self.wids[i] not in self.wdeferred and core.unresolved_media([self.items[self.wids[i]]])
        ]
        self.windex = next((i for i in pending if i > self.windex), pending[0] if pending else len(self.wids))
        self.show_step()

    @Slot()
    def skipWizard(self):
        if not self.w.get('open') or self.w.get('complete') or self.w.get('busy') or not self.wqueue:
            return
        self.wdeferred.add(self.w['uid'])
        self.advance_wizard()
    @Slot()
    def toggleWizardReject(self):
        if not self.w.get('open') or self.w.get('complete') or self.w.get('busy'):
            return
        media = self.items[self.w['uid']]
        was_rejected = media.status == core.REJECTED
        if was_rejected:
            status = 'Choose match' if media.candidates else 'No match'
        else:
            status = core.REJECTED
        try:
            source_root = Path(self.source).expanduser().resolve()
            core.source_boundary(media.source, source_root)
            stat = media.source.stat()
            if (stat.st_size, stat.st_mtime_ns) != media.signature:
                raise ValueError('File changed. Scan again before updating its reject status.')
            if was_rejected:
                parsed = core.parse(media.source)
                if parsed.status.startswith('Unsupported'):
                    status = parsed.status
            candidates = media.candidates or ([media.chosen] if media.chosen else [])
            decision = replace(media, chosen=None, status=status, runtime_check={}, candidates=candidates)
            if not core.History().save(decision):
                raise ValueError('File changed. Scan again before updating its reject status.')
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.w['message'] = str(exc)
            self.wizardChanged.emit()
            return
        media.chosen = None
        media.runtime_check = {}
        media.candidates = candidates
        media.status = status
        self.model.changed(self.w['uid'])
        self.status = ('Returned to review: ' if was_rejected else 'Marked as rejected: ') + media.source.name
        self.notify()
        if was_rejected:
            self.w.update(rejected=False, fileStatus=status, unsupported=status.startswith('Unsupported'),
                          message='Returned to review.')
            self.wizardChanged.emit()
        elif self.wqueue:
            self.advance_wizard()
        else:
            self.closeWizard()

    @Slot(bool)
    def setWizardManualMode(self, manual):
        if (not self.w.get('open') or self.w.get('complete') or self.w.get('busy')
                or self.w.get('unsupported') or self.w.get('rejected')):
            return
        self.w.update(manualMode=manual, message='')
        if manual:
            self.detail_generation += 1
            if self.detail_future:
                self.detail_future.cancel()
        else:
            candidates = self.w.get('candidates', [])
            if any(candidate.get('provider') == 'Manual' for candidate in candidates):
                candidates = [candidate for candidate in candidates if candidate.get('provider') != 'Manual']
                self.w.update(candidates=candidates, chosen=0 if candidates else -1)
            self.chooseCandidate(self.w.get('chosen', -1))
        self.draft()
        self.wizardChanged.emit()

    @Slot(int, str, str, str, int, int, result='QVariantMap')
    @Slot(int, str, str, str, int, int, int, result='QVariantMap')
    def manualEntryPreview(self, uid, title, year, kind, season, episode, episode_end=None):
        if not 0 <= uid < len(self.items):
            return {}
        try:
            entry = core.build_manual_entry(self.items[uid], title, year, kind, season, episode, episode_end)
            root = Path(self.output()).expanduser() if self.output() else Path('.')
            return {'path': str(core.destination(entry, root, self.options))}
        except ValueError as exc:
            return {'error': str(exc)}

    @Slot()
    def acceptWizard(self):
        if not self.w.get('open') or self.w.get('busy') or self.w.get('complete') or self.w.get('rejected'):
            return
        media = self.items[self.w['uid']]
        query, year, kind = self.w['query'], self.w['year'], self.w['kind']
        season, episode = self.w['season'], self.w['episode']
        episode_end = self.w.get('episodeEnd',0)
        manual = self.w.get('manualMode', False)
        try:
            if manual:
                candidate = core.build_manual_entry(media, query, year, kind, season, episode, episode_end).chosen
            else:
                index = self.w.get('chosen', -1)
                candidates = self.w.get('candidates', [])
                if not 0 <= index < len(candidates):
                    raise ValueError('Select a database result first.')
                candidate = candidates[index]
            core.resolve_manually(media, candidate, query, year, season, episode, kind, episode_end)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.w['message'] = str(exc)
            self.wizardChanged.emit()
            return
        m = media
        if manual:
            self.w.update(candidates=m.candidates, chosen=0)
        runtime=self.w.get('runtimeResult',{})
        if runtime.get('key')==runtime_key(m.chosen,m.kind,m.season,m.episode,m.episode_end) and runtime.get('status') in {'Matches','Differs'}:
            m.runtime_check=runtime
            try: core.History().save(m)
            except OSError: log.exception('Could not save runtime check')
        if self.output():
            self.recheck_match(m, Path(self.output()).expanduser(), core.History())
        self.model.changed(self.w['uid'])
        self.status = ('Saved manual entry for ' if manual else 'Saved match for ') + m.source.name
        if not self.wqueue:
            self.closeWizard()
            return
        self.notify()
        self.wdeferred.discard(self.w['uid'])
        self.advance_wizard()

    @Slot()
    def closeWizard(self):
        self.draft(); self.detail_generation+=1; self.w={'open':False}; self.player.stop(); self.player.setSource(QUrl()); self.wizardChanged.emit(); self.notify()
    @Slot(QObject)
    def attachVideoSink(self,sink):
        self.player.setVideoSink(sink); sink.videoFrameChanged.connect(self.video_frame)
    def video_frame(self,frame):
        if frame.isValid() and not self.frame_ready: self.frame_ready=True; self.playbackChanged.emit()
    @Slot()
    def playPause(self):
        if self.player.playbackState()==QMediaPlayer.PlaybackState.PlayingState: self.player.pause()
        else:
            self.ensure_audio_track()
            if self.player.duration() and self.player.position()>=self.player.duration()-100: self.player.setPosition(0)
            self.player.play()
    @Slot(int)
    def seek(self,value): self.player.setPosition(value)
    @Slot(float)
    def setVolume(self, value):
        self.audio.setVolume(max(0, min(1, value)))
        if value > 0 and self.audio.isMuted():
            self.audio.setMuted(False)

    @Slot(bool)
    def setMuted(self, value):
        if not value and self.audio.volume() == 0:
            self.audio.setVolume(.7)
        self.audio.setMuted(value)

    @Slot(int)
    def setAudioTrack(self, index):
        if 0 <= index < len(self.player.audioTracks()):
            self.player.setActiveAudioTrack(index)
    @Slot()
    def shutdown(self):
        if self.closed: return
        self.pause_sort.set()
        self.download_timer.stop()
        self.mcp.close()
        self.watch.close()
        self.closed=True; self.player.stop(); self.player.setSource(QUrl()); self.previews.close(); self.ops.shutdown(wait=False,cancel_futures=True); self.details_pool.shutdown(wait=False,cancel_futures=True)
