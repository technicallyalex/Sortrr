"""Compare identified copies without moving media or changing subtitle timing."""
from array import array
from collections import defaultdict
import math
import re

import core
from previews import timestamp


def groups(items):
    by_title = defaultdict(list)
    for uid, m in enumerate(items):
        if m.status != 'Ready' or not m.chosen:
            continue
        identity = core.provider_identifier(m)
        if not identity:
            identity = (core.norm(m.chosen['title']), m.chosen.get('year'))
        by_title[m.kind, identity, m.season, m.episode, m.episode_end].append(uid)
    return [ids for ids in by_title.values() if len(ids) > 1]


def inspect(previews, media, activity=None):
    path = media.source
    stat = path.stat()
    if (stat.st_size, stat.st_mtime_ns) != media.signature:
        raise ValueError('File changed since the scan.')
    info = previews.probe(path)[2]
    duration = info['duration']
    if not duration:
        raise ValueError('Unknown runtime.')
    audio = info['audio_tracks']
    primary = next((t for t in audio if t['default']), audio[0] if audio else None)
    for sample, fraction in enumerate((.05, .5, .92), 1):
        if activity: activity.item(path.name, f'Playback sample {sample} of 3')
        cmd = [previews.ffmpeg, '-nostdin', '-v', 'error', '-xerror', '-protocol_whitelist', 'file,pipe',
               '-ss', str(duration * fraction), '-i', str(path), '-map', f"0:{info['index']}"]
        if primary:
            cmd += ['-map', f"0:{primary['index']}"]
        previews.run(cmd + ['-t', '1.5', '-f', 'null', '-'], timeout=30)
    width, height = info['width'] or 0, info['height'] or 0
    detail = f"{width} × {height} · {info['codec']} · {timestamp(duration)} · {stat.st_size / 2**20:.0f} MiB"
    tracks = ' · '.join(t['label'] for t in audio) or 'No audio track'
    subtitles = [p for p, _ in core.companions(media, path, include_extras=False) if p != path]
    return dict(detail=detail, tracks=tracks, duration=duration, pixels=width * height,
                playable=bool(primary and width and height), audio=primary, subtitles=subtitles)


def envelope(previews, path, stream, start, length):
    cmd = [previews.ffmpeg, '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe',
           '-ss', str(start), '-i', str(path), '-map', f'0:{stream}', '-t', str(length),
           '-vn', '-sn', '-ac', '1', '-ar', '2000', '-f', 's16le', 'pipe:1']
    samples = array('h', previews.run(cmd, timeout=30))
    # 100 ms audio energy windows give a compact fingerprint that survives transcoding.
    return [math.log1p(sum(abs(v) for v in samples[i:i + 200]) / 200)
            for i in range(0, len(samples) - 199, 200)]


def offset(reference, candidate):
    if len(reference) < 150 or len(candidate) < len(reference):
        return None
    n = len(reference)
    mean = sum(reference) / n
    centered = [x - mean for x in reference]
    energy = sum(x*x for x in centered)
    if energy < n * .04:
        return None
    scores = []
    for i in range(len(candidate) - n + 1):
        window = candidate[i:i+n]
        variance = sum(x*x for x in window) - sum(window)**2 / n
        if variance > n * .04:
            scores.append((sum(x*y for x, y in zip(centered, window)) / math.sqrt(energy*variance), i))
    if not scores:
        return None
    score, index = max(scores)
    other = max((s for s, i in scores if abs(i-index) > 2), default=0)
    if score < .65 or score - other < .08:
        return None
    return index


def alignment(previews, original, preferred, activity=None):
    a, b = original['audio'], preferred['audio']
    if not a or not b or a['label'].split(': ')[-1].split(' / ')[0] != b['label'].split(': ')[-1].split(' / ')[0]:
        return 'Different or missing audio tracks. Check manually.'
    duration = min(original['duration'], preferred['duration'])
    if duration < 90:
        return 'Too short for a reliable timing comparison.'
    shifts = []
    for sample, point in enumerate((.2, .5, .8), 1):
        if activity: activity.item(original['path'].name, f'Comparing audio · sample {sample} of 3')
        start = duration * point - 10
        margin = min(20, start, duration - start - 20)
        reference = envelope(previews, original['path'], a['index'], start, 20)
        candidate = envelope(previews, preferred['path'], b['index'], start - margin, 20 + margin*2)
        position = offset(reference, candidate)
        if position is not None:
            shifts.append(position / 10 - margin)
    if len(shifts) < 3:
        return 'Audio match inconclusive. Check subtitles manually.'
    if max(shifts) - min(shifts) > .25:
        return 'Timing varies across the video. Check for a different cut.'
    shift = sum(shifts) / len(shifts)
    if abs(shift) > .2:
        return f'Audio offset {shift:+.1f} s. Subtitles need adjustment.'
    return 'Audio aligned in three samples (within 0.2 s).'


def subtitle_check(path, duration):
    if path.suffix.lower() not in ('.srt', '.vtt', '.ass', '.ssa') or path.stat().st_size > 8_000_000:
        return 'Check manually'
    raw = path.read_bytes()
    text = raw.decode('utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig', errors='replace')
    if path.suffix.lower() in ('.ass', '.ssa'):
        cues = re.findall(r'(?im)^Dialogue:\s*[^,]+,([^,]+),([^,]+),', text)
    else:
        cues = re.findall(r'(?m)^\s*([\d:.,]+)\s*-->\s*([\d:.,]+)', text)
    def seconds(value):
        return sum(float(v) * 60**i for i, v in enumerate(reversed(value.replace(',', '.').split(':'))))
    if not cues:
        return 'No readable cues'
    try:
        times = [(seconds(start), seconds(end)) for start, end in cues]
    except ValueError:
        return 'Invalid cue times'
    if any(start >= end or end > duration + 1 for start, end in times):
        return 'Invalid or out-of-range cues'
    return f'{len(times)} cues within runtime'


def compare(previews, items, report, activity=None):
    results = []
    batches = groups(items)
    if activity: activity.phase('Comparing duplicates',len(batches),unit='groups')
    for group in batches:
        versions = []
        for uid in group:
            m = items[uid]
            if activity: activity.item(m.source.name, 'Reading video and audio tracks')
            report(f'Checking playback · {m.source.name}')
            try:
                info = inspect(previews, m, activity)
            except (OSError, ValueError, RuntimeError, KeyError) as exc:
                info = dict(detail='Playback check failed · ' + str(exc), tracks='', playable=False,
                            pixels=0, duration=0, subtitles=[], audio=None)
            info.update(path=m.source, uid=uid)
            versions.append(info)
        versions.sort(key=lambda v: (v['playable'], v['pixels']), reverse=True)
        best = versions[0]
        if best['playable']:
            preferred = best['uid']
        else:
            preferred = -1
        rows = []
        for v in versions:
            timing = []
            for path in v['subtitles']:
                if activity: activity.item(path.name, 'Checking subtitle timestamps')
                try:
                    timing.append(path.name + ' · ' + subtitle_check(path, best['duration']))
                except OSError:
                    timing.append(path.name + ' · Unavailable')
            if timing and v is not best and preferred >= 0:
                try:
                    timing.append(alignment(previews, v, best, activity))
                except (OSError, ValueError, RuntimeError):
                    timing.append('Audio comparison failed. Check timing manually.')
            rows.append(dict(uid=v['uid'], path=str(v['path']), detail=v['detail'], tracks=v['tracks'],
                             playable=v['playable'], timing='\n'.join(timing)))
        m = items[group[0]]
        title = m.chosen['title'] + (f' · {m.episode_label}' if m.kind == 'TV' else '')
        results.append(dict(title=title, preferred=preferred, copies=rows))
        if activity: activity.advance()
    return results
