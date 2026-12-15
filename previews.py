"""UI-independent local FFmpeg previews. Source media is read only."""
import hashlib,json,os,queue,shutil,struct,subprocess,tempfile,threading,time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from app_paths import RESOURCES

@dataclass(frozen=True)
class Frame:
    path: Path
    seconds: float
    duration: float
    audio_tracks: tuple=()

def timestamp(value):
    seconds=max(0,int(value)); return f'{seconds//3600}:{seconds//60%60:02d}:{seconds%60:02d}'

def media_tool(name):
    bundled = RESOURCES / 'tools' / f'{name}.exe'
    return str(bundled) if bundled.is_file() else shutil.which(name)


class PreviewManager:
    def __init__(self,cache,dispatch):
        self.cache=Path(cache); self.dispatch=dispatch
        self.ffmpeg=media_tool('ffmpeg'); self.ffprobe=media_tool('ffprobe')
        self.pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='sortrr-preview')
        self.lock=threading.RLock(); self.pending={}; self.processes=set(); self.closed=False
        self.probe_locks={}
    @property
    def available(self): return bool(self.ffmpeg and self.ffprobe)
    def identity(self,path):
        path=Path(path).resolve(); st=path.stat()
        if not path.is_file(): raise ValueError('Preview source is not a file')
        key=hashlib.sha256(json.dumps([str(path),st.st_size,st.st_mtime_ns]).encode()).hexdigest()
        return path,key
    def spawn(self,args,**kwargs):
        with self.lock:
            if self.closed: raise RuntimeError('Preview service closed')
            proc=subprocess.Popen(args,stdin=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),**kwargs)
            self.processes.add(proc); return proc
    def release(self,proc):
        if proc.poll() is None:
            try: proc.kill()
            except OSError: pass
        proc.wait(timeout=5)
        if proc.stdout: proc.stdout.close()
        if proc.stderr: proc.stderr.close()
        with self.lock: self.processes.discard(proc)
    def run(self,args,timeout=18):
        proc=self.spawn(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            try: out,error=proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.communicate(); raise RuntimeError('Video preview timed out')
            if proc.returncode: raise RuntimeError(error.decode('utf-8','replace')[-500:].strip() or 'Video cannot be decoded')
            return out
        finally: self.release(proc)
    def atomic(self,path,data):
        path.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent,suffix='.tmp',delete=False) as out:
            temporary=Path(out.name); out.write(data)
        try: os.replace(temporary,path)
        finally: temporary.unlink(missing_ok=True)
    def probe(self,path):
        if not self.available: raise RuntimeError('Install FFmpeg and ffprobe to enable video previews')
        path,key=self.identity(path); folder=self.cache/key
        with self.lock: lock=self.probe_locks.setdefault(key,threading.Lock())
        with lock:
            cached=folder/'probe.json'
            try:
                data=json.loads(cached.read_text())
                if data.get('version')==3 and isinstance(data['index'],int) and data['duration']>=0: return path,folder,data
            except (OSError,ValueError,KeyError,TypeError): pass
            raw=json.loads(self.run([self.ffprobe,'-v','error','-protocol_whitelist','file,pipe','-show_entries','format=duration:stream=index,codec_type,duration,codec_name,width,height,channels:stream_tags=language,title:stream_disposition=attached_pic,default','-of','json',str(path)]))
            videos=[v for v in raw.get('streams',[]) if v.get('codec_type')=='video' and not v.get('disposition',{}).get('attached_pic')]
            if not videos: raise RuntimeError('No playable video track')
            duration = 0
            for value in (videos[0].get('duration'), raw.get('format', {}).get('duration')):
                try:
                    seconds = float(value)
                except (TypeError, ValueError):
                    continue
                if 0 < seconds < 1e8:
                    duration = seconds
                    break
            audio=[]
            for track in raw.get('streams',[]):
                if track.get('codec_type')!='audio': continue
                tags=track.get('tags',{}); language=tags.get('language','und')
                label=f"{track['index']}: {language} / {track.get('codec_name','audio')} / {track.get('channels','?')}ch"
                if tags.get('title'): label+=' / '+tags['title']
                audio.append({'index':track['index'],'label':label,'default':bool(track.get('disposition',{}).get('default'))})
            video=videos[0]
            data={
                'version':3, 'index':video['index'], 'duration':duration, 'audio_tracks':audio,
                'width':video.get('width'), 'height':video.get('height'),
                'codec':video.get('codec_name',''),
            }
            self.atomic(cached,json.dumps(data).encode()); return path,folder,data
    @staticmethod
    def filters(size):
        width,height=size
        if not 16<=width<=1280 or not 16<=height<=720: raise ValueError('Invalid preview size')
        return f'scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1'
    def frame(self,path,fraction=.1,size=(96,54),seconds=None):
        path,folder,info=self.probe(path); duration=info['duration']
        seek=max(0,float(seconds)) if seconds is not None else max(0,min(1,float(fraction)))*duration
        seek=round(min(seek,max(0,duration-.2)) if duration else 0,1)
        target=folder/f'frame-{size[0]}x{size[1]}-{seek:.1f}.png'
        def valid(raw):
            return len(raw)>32 and raw.startswith(b'\x89PNG\r\n\x1a\n') and struct.unpack('>II',raw[16:24])==size and raw.endswith(b'IEND\xaeB`\x82')
        try:
            if valid(target.read_bytes()): return Frame(target,seek,duration,tuple(info.get('audio_tracks',[])))
        except OSError: pass
        args=[self.ffmpeg,'-nostdin','-hide_banner','-loglevel','error','-threads','1','-protocol_whitelist','file,pipe','-ss',str(seek),'-i',str(path),'-map',f'0:{info["index"]}','-an','-sn','-frames:v','1','-vf',self.filters(size),'-threads','1','-f','image2pipe','-vcodec','png','pipe:1']
        raw=self.run(args)
        if not valid(raw): raise RuntimeError('No preview frame at this position')
        self.atomic(target,raw)
        # Bound seek-cache growth within each source fingerprint directory.
        def modified(path):
            try: return path.stat().st_mtime
            except OSError: return 0
        frames=sorted(folder.glob('frame-*.png'),key=modified,reverse=True)
        for old in frames[80:]:
            try: old.unlink()
            except OSError: pass
        return Frame(target,seek,duration,tuple(info.get('audio_tracks',[])))
    def request(self,path,callback,**kwargs):
        return self._request(path,callback,tuple(sorted(kwargs.items())),lambda path:self.frame(path,**kwargs))

    def request_probe(self,path,callback):
        return self._request(path,callback,'probe',lambda path:self.probe(path)[2])

    def _request(self,path,callback,request_key,load):
        try: _,identity=self.identity(path)
        except (OSError,ValueError) as exc:
            self.dispatch(lambda error=str(exc):callback(None,error)); return True
        key=(identity,request_key)
        with self.lock:
            if self.closed: return False
            future=self.pending.get(key)
            if future is None:
                if len(self.pending)>=12: return False
                future=self.pool.submit(load,path); self.pending[key]=future
                def remove(done):
                    with self.lock: self.pending.pop(key,None)
                future.add_done_callback(remove)
        def finished(done):
            try: result,error=done.result(),None
            except Exception as exc: result,error=None,str(exc)
            with self.lock:
                if self.closed: return
            self.dispatch(lambda:callback(result,error))
        future.add_done_callback(finished); return True
    def stream(self,path,seconds,size,stop,attach,emit,clock=None,gate=None):
        proc=None
        try:
            path,folder,info=self.probe(path)
            if stop.is_set(): return
            args=[self.ffmpeg,'-nostdin','-hide_banner','-loglevel','error','-threads','1','-protocol_whitelist','file,pipe','-ss',str(seconds)]+([] if clock else ['-re'])+['-i',str(path),'-map',f'0:{info["index"]}','-an','-sn','-vf','fps=8,'+self.filters(size),'-threads','1','-f','image2pipe','-vcodec','ppm','pipe:1']
            proc=self.spawn(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL); attach(proc)
            number=0
            def token():
                value=b''
                while len(value)<32:
                    c=proc.stdout.read(1)
                    if not c: return value
                    if c.isspace():
                        if value: return value
                    else: value+=c
                raise RuntimeError('Invalid preview frame header')
            while not stop.is_set():
                magic=token()
                if not magic: break
                width,height,maximum=int(token()),int(token()),int(token())
                if magic!=b'P6' or (width,height)!=size or maximum!=255: raise RuntimeError('Unexpected preview frame')
                count=width*height*3; raw=bytearray()
                while len(raw)<count:
                    block=proc.stdout.read(count-len(raw))
                    if not block: break
                    raw.extend(block)
                if len(raw)!=count: break
                if clock and number:
                    while not stop.is_set() and clock()<number/8: stop.wait(.005)
                if stop.is_set(): break
                emit(b'P6\n'+f'{width} {height}\n255\n'.encode()+raw,seconds+number/8,None)
                if number==0 and gate:
                    while not stop.is_set() and not gate.wait(.03): pass
                number+=1
            if clock:
                while not stop.is_set() and clock()<number/8: stop.wait(.005)
            if not stop.is_set(): emit(None,seconds+number/8,'Playback finished')
        except Exception as exc:
            if not stop.is_set(): emit(None,seconds,str(exc))
        finally:
            if proc: self.release(proc)
    def close(self,wait=False):
        with self.lock:
            self.closed=True; processes=list(self.processes)
        for proc in processes:
            try: proc.kill()
            except OSError: pass
        if wait:
            for proc in processes:
                try: proc.wait(timeout=3)
                except (OSError,subprocess.TimeoutExpired): pass
        self.pool.shutdown(wait=wait,cancel_futures=True)
