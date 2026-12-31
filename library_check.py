"""Read-only Jellyfin reconciliation and explicit, season-scoped Seerr requests."""
from collections import defaultdict
from datetime import date
import json
import os
from pathlib import Path
import re
from urllib import error, parse, request

import core
import related_media


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Server:
    def __init__(self, url, key, seerr=False):
        parts = parse.urlsplit(url.strip())
        if (parts.scheme not in ('http', 'https') or not parts.hostname or parts.username
                or parts.query or parts.fragment or not key.strip() or '\n' in key or '\r' in key):
            raise ValueError('Enter a server URL and API key. Use HTTPS for remote connections.')
        self.url = url.strip().rstrip('/') + ('/api/v1' if seerr else '')
        self.headers = {'X-Api-Key' if seerr else 'X-Emby-Token': key.strip(),
                        'Content-Type': 'application/json', 'Accept': 'application/json'}
        self.opener = request.build_opener(NoRedirect)

    def call(self, endpoint, data=None):
        body = None if data is None else json.dumps(data).encode()
        req = request.Request(self.url + endpoint, headers=self.headers, data=body)
        try:
            with self.opener.open(req, timeout=20) as response:
                return json.load(response)
        except error.HTTPError as exc:
            raise ValueError(f'Server returned HTTP {exc.code}. Check the URL, key and permissions.') from None
        except (OSError, ValueError):
            raise ValueError('Could not read the server response. Check connectivity and the server address.') from None

    def items(self, activity=None):
        start = 0
        while True:
            params = dict(Recursive='true', IncludeItemTypes='Movie,Series,Season,Episode',
                          Fields='Path,ProviderIds,MediaSources', StartIndex=start, Limit=500, EnableTotalRecordCount='true')
            page = self.call('/Items?' + parse.urlencode(params))
            rows = page['Items']
            if activity: activity.phase('Reading Jellyfin catalog',page['TotalRecordCount'],start+len(rows),unit='entries')
            yield from rows
            start += len(rows)
            if start >= page['TotalRecordCount']:
                return
            if not rows:
                raise ValueError('Jellyfin returned an incomplete library list.')


def providers(row):
    return {k.casefold(): str(v) for k, v in (row.get('ProviderIds') or {}).items() if v}


def normalized(path):
    return str(path).replace('\\', '/').rstrip('/').casefold()


def series_episodes(catalog, ids):
    """Resolve a TVmaze show using a verified external ID, never a title guess."""
    if ids.get('tvdb', '').isdigit():
        lookup = 'thetvdb=' + ids['tvdb']
    elif re.fullmatch(r'tt\d+', ids.get('imdb', '')):
        lookup = 'imdb=' + ids['imdb']
    elif ids.get('tmdb', '').isdigit() and os.environ.get('SORTRR_TMDB_TOKEN'):
        url = 'https://api.themoviedb.org/3/tv/' + ids['tmdb']
        series = catalog.get(url)
        episodes = []
        for season in series.get('seasons', []):
            number = season['season_number']
            if number > 0 and (season.get('air_date') or '') <= date.today().isoformat():
                data = catalog.get(f'{url}/season/{number}')
                episodes.extend(dict(season=number, number=e['episode_number'], airdate=e.get('air_date'))
                                for e in data['episodes'])
        return episodes
    else:
        return None
    show = catalog.get('https://api.tvmaze.com/lookup/shows?' + lookup)
    return catalog.get(f"https://api.tvmaze.com/shows/{int(show['id'])}/episodes")


def check(server, local_root, remote_root, catalog, report=lambda text: None, activity=None, downloading=None):
    root = Path(local_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('Choose the local library folder to check.')
    prefix = normalized(remote_root or root) + '/'
    if activity: activity.phase('Connecting to Jellyfin')
    entries = [r for r in server.items(activity) if normalized(r.get('Path') or '').startswith(prefix)]
    if not entries:
        raise ValueError('No Jellyfin items matched that server path. Check the library path and access.')
    by_path = defaultdict(list)
    versions = set()
    waiting = set()
    series = {r['Id']: r for r in entries if r['Type'] == 'Series'}
    groups = defaultdict(list)
    episodes = defaultdict(set)
    issues = []
    gaps = []

    def issue(kind, title, detail):
        issues.append(dict(kind=kind, title=title, detail=detail))

    for row in entries:
        kind = row['Type']
        ids = providers(row)
        if kind in ('Movie', 'Episode'):
            by_path[normalized(row['Path'])].append(row)
            versions.update(normalized(v['Path']) for v in row.get('MediaSources', []) if v.get('Path'))
        if kind in ('Movie', 'Series'):
            identity = next(((key, ids[key]) for key in ('tmdb', 'tvdb', 'imdb') if key in ids),
                            (core.norm(row['Name']), row.get('ProductionYear')))
            groups[(kind, identity)].append(row)
        elif kind in ('Episode', 'Season'):
            season = row.get('ParentIndexNumber') if kind == 'Episode' else row.get('IndexNumber')
            episode = row.get('IndexNumber') if kind == 'Episode' else None
            if season is not None and (kind == 'Season' or episode is not None):
                groups[(kind, row.get('SeriesId'), season, episode)].append(row)
                if kind == 'Episode':
                    end = row.get('IndexNumberEnd') or episode
                    episodes[row.get('SeriesId')].update((season, n) for n in range(episode, min(end, episode + 100) + 1))
    for group in groups.values():
        if len(group) > 1:
            issue('Duplicate ' + group[0]['Type'].lower(), group[0]['Name'],
                  ' · '.join(r['Path'] for r in group))

    if activity: activity.phase('Comparing files with Jellyfin')
    report('Comparing library files with Jellyfin…')
    history = core.History()
    local = set()
    present = defaultdict(set)
    series_roots = {normalized(show['Path']): sid for sid, show in series.items()}
    def fail(error):
        raise error
    for folder, dirs, names in os.walk(root, onerror=fail):
        parent = Path(folder)
        dirs[:] = [d for d in dirs if d.casefold() != '.sortrr-trash' and not core.is_link(parent / d)]
        for name in names:
            file = parent / name
            if file.suffix.lower() not in core.VIDEO or core.is_link(file):
                continue
            if downloading and downloading(file):
                waiting.add(prefix + normalized(file.relative_to(root)))
                continue
            if activity: activity.item(file.name)
            media = core.parse(file)
            if related_media.context(file, root) and media.season != 0:
                continue
            key = prefix + normalized(file.relative_to(root))
            local.add(key)
            if activity: activity.advance()
            history.restore(media)
            if media.kind == 'TV':
                parent_key = key.rpartition('/')[0]
                while parent_key:
                    if parent_key in series_roots:
                        present[series_roots[parent_key]].update((media.season,n) for n in media.episode_numbers)
                        break
                    parent_key = parent_key.rpartition('/')[0]
            matches = by_path.get(key, [])
            if not matches:
                if key in versions:
                    continue
                issue('Not indexed', name, str(file))
                continue
            if len(matches) > 1:
                issue('Duplicate path', name, str(file))
            for r in matches:
                actual = series.get(r.get('SeriesId'), r)
                ids = providers(actual)
                expected = core.provider_identifier(media)
                wrong_id = expected and expected[0] in ids and ids[expected[0]] != expected[1]
                wrong_episode = media.kind == 'TV' and (media.season, media.episode) != (
                    r.get('ParentIndexNumber'), r.get('IndexNumber'))
                if media.kind=='TV' and (media.episode_end or media.episode)!=(r.get('IndexNumberEnd') or r.get('IndexNumber')):
                    wrong_episode=True
                if media.chosen and media.kind == 'Movie' and r['Type'] != 'Movie':
                    wrong_episode = True
                if wrong_id or wrong_episode:
                    issue('Match differs', name, f"Jellyfin: {actual['Name']} · {r['Name']} · {r['Path']}")
                elif media.chosen and not expected and core.norm(media.chosen['title']) != core.norm(actual['Name']):
                    issue('Check title', name, f"Expected {media.chosen['title']} · Jellyfin: {actual['Name']}")
    for key, rows in by_path.items():
        if key not in local and key not in waiting:
            issue('Missing on disk', rows[0]['Name'], rows[0]['Path'])

    if activity: activity.phase('Checking aired episodes',len(series),unit='shows')
    for i, (sid, show) in enumerate(series.items()):
        if activity: activity.item(show['Name'])
        if any(p.startswith(normalized(show['Path']) + '/') for p in waiting):
            issue('Download in progress', show['Name'], 'Check again after the download finishes.')
            continue
        ids = providers(show)
        report(f"Checking episodes {i + 1}/{len(series)} · {show['Name']}")
        try:
            expected = series_episodes(catalog, ids)
        except (OSError, KeyError, RuntimeError, ValueError):
            expected = None
        if activity: activity.advance(expected is None)
        if expected is None:
            issue('Episode check unavailable', show['Name'], 'No episode list was available for the series IDs. Check the match and database connection.')
            continue
        missing = defaultdict(list)
        for episode in expected:
            season, number = episode.get('season'), episode.get('number')
            if not season or not number or not episode.get('airdate') or episode['airdate'] > date.today().isoformat():
                continue
            if (season, number) not in episodes[sid] and (season, number) not in present[sid]:
                missing[season].append(number)
        for season, numbers in sorted(missing.items()):
            label = f"{show['Name']} · Season {season}"
            detail = 'Missing ' + ', '.join(f'E{n:02d}' for n in sorted(numbers))
            issue('Missing episodes', label, detail)
            tmdb = ids.get('tmdb', '')
            if tmdb.isdigit() and int(tmdb) > 0:
                gaps.append(dict(title=label, detail=detail, season=season, tmdb=int(tmdb)))
    return dict(summary=f'{len(local)} files · {len(series)} shows · {len(issues)} findings',
                issues=issues, gaps=gaps)


def submit(server, gaps, activity=None):
    """A missing episode is evidence for a season request. Seerr decides what to acquire."""
    selected = defaultdict(set)
    for gap in gaps:
        selected[gap['tmdb']].add(gap['season'])
    messages = []
    if activity: activity.phase('Reviewing Seerr requests',len(selected),unit='shows')
    for tmdb, seasons in selected.items():
        title = next(g['title'] for g in gaps if g['tmdb'] == tmdb).split(' · ')[0]
        if activity: activity.item(title,'Checking availability')
        try:
            details = server.call(f'/tv/{tmdb}')
            info = details.get('mediaInfo') or {}
            existing = {r['seasonNumber'] for r in info.get('seasons', []) if r.get('status', 1) in (2, 4, 5)}
            existing.update(s['seasonNumber'] for r in info.get('requests', []) if r.get('status') != 3
                            for s in r.get('seasons', []))
            if 'seasons' in details:
                seasons &= {r['seasonNumber'] for r in details['seasons']}
            eligible = sorted(seasons - existing)
            if not eligible:
                messages.append(f'{title}: no new seasons eligible for a request.')
                continue
            if activity: activity.item(title,'Submitting season request')
            server.call('/request', dict(mediaType='tv', mediaId=tmdb, seasons=eligible))
            messages.append(f'{title}: requested seasons {eligible}.')
        except (ValueError, KeyError, TypeError) as exc:
            messages.append(f'{title}: check Seerr before retrying. {exc}')
        finally:
            if activity: activity.advance()
    return '\n'.join(messages)
