"""Optional desktop integrations. Service paths are translated only through explicit roots."""
import base64
import ctypes
from dataclasses import dataclass, field
from http.cookiejar import CookieJar
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import threading
from urllib import error, parse, request

import core
import library_check
import ssh_media

SERVICES = ('qBittorrent', 'Sonarr', 'Radarr', 'Jellyfin', 'Plex', 'Emby', 'Seerr')
MANAGERS = {'Sonarr': ('series', 'TV'), 'Radarr': ('movie', 'Movie')}
SERVERS = ('Jellyfin', 'Plex', 'Emby')
HEADERS = {'Sonarr': 'X-Api-Key', 'Radarr': 'X-Api-Key', 'Jellyfin': 'X-Emby-Token',
           'Emby': 'X-Emby-Token', 'Plex': 'X-Plex-Token', 'Seerr': 'X-Api-Key'}


def protect(data, decrypt=False):
    """Windows DPAPI, scoped to the current Windows user."""
    if os.name != 'nt':
        raise ValueError('Saving connections requires Windows.')
    class Blob(ctypes.Structure):
        _fields_ = [('size', ctypes.c_uint32), ('data', ctypes.c_void_p)]
    buf = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.addressof(buf))
    result = Blob()
    operation = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ValueError('Windows could not unlock this connection. Re-enter its credentials.')
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


@dataclass(frozen=True)
class Profile:
    name: str
    url: str
    local: str = ''
    remote: str = ''
    username: str = ''
    secret: str = field(default='', repr=False)

    def __post_init__(self):
        parts = parse.urlsplit(self.url)
        if (self.name not in SERVICES or parts.scheme not in ('http', 'https', 'ssh') or not parts.hostname
                or parts.username or parts.password or parts.query or parts.fragment
                or any(c in self.url for c in '\r\n\\') or any(c in self.secret for c in '\r\n')):
            raise ValueError('Enter a server URL without credentials, a query or a fragment.')
        if parts.scheme == 'http' and parts.hostname != 'localhost':
            try:
                address = ipaddress.ip_address(parts.hostname)
            except ValueError:
                raise ValueError('Use HTTPS for hostnames or a private LAN IP for HTTP.') from None
            if not (address.is_private or address.is_loopback):
                raise ValueError('Use HTTPS outside your local network.')
        if parts.scheme == 'ssh':
            if (self.name == 'Emby' or self.username or self.secret or parts.path not in ('', '/')
                    or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', parts.netloc)):
                raise ValueError('Use a trusted SSH alias without credentials for this service.')
        if self.username and self.name != 'qBittorrent':
            raise ValueError('Only qBittorrent uses a Web UI username.')
        if parts.scheme != 'ssh' and self.name != 'qBittorrent' and not self.secret:
            raise ValueError('Enter the API key or token.')
        if self.username and not self.secret:
            raise ValueError('Enter the Web UI password.')
        if self.name in MANAGERS or self.name == 'qBittorrent' or self.local or self.remote:
            if not self.local or not Path(self.local).is_absolute() or not self.remote:
                raise ValueError('Enter both the local and the service folder paths.')
            if '..' in Path(self.local).parts or not remote_path(self.remote).is_absolute() or '..' in remote_path(self.remote).parts:
                raise ValueError('The service folder must be an absolute path.')

    def public(self):
        return dict(name=self.name, url=self.url, local=self.local, remote=self.remote,
                    username=self.username, saved=True, hasSecret=bool(self.secret))

    def translate(self, path):
        if not self.local:
            candidate = Path(path)
            return candidate if candidate.is_absolute() and '..' not in candidate.parts else None
        remote = remote_path(path)
        root = remote_path(self.remote)
        if '..' in remote.parts or not remote.is_relative_to(root):
            return None
        parts = remote.relative_to(root).parts
        if any(':' in part or Path(part).is_absolute() for part in parts):
            return None
        return Path(self.local).joinpath(*parts)

    def service_path(self, path):
        relative = Path(path).relative_to(Path(self.local))
        value = str(remote_path(self.remote).joinpath(*relative.parts))
        if re.match(r'^/[A-Za-z]:/', value):
            value = value[1:]
        return value.replace('/', '\\') if '\\' in self.remote else value


def remote_path(value):
    text = str(value).replace('\\', '/')
    return PurePosixPath('/' + text if re.match(r'^[A-Za-z]:/', text) else text)


class Store:
    def __init__(self, folder):
        self.path = Path(folder) / 'connections.json'
        self.profiles = {}
        self.errors = {}
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            for name, row in data.items():
                try:
                    raw = base64.b64decode(row['secret'], validate=True)
                    secret = protect(raw, True).decode() if raw else ''
                    self.profiles[name] = Profile(name, row['url'], row['local'], row['remote'],
                                                  row['username'], secret)
                except (KeyError, TypeError, ValueError, OSError):
                    self.errors[name] = 'Reconnect to unlock the saved credentials.'
        except (OSError, ValueError, AttributeError):
            self.errors['settings'] = 'Could not read the saved connections.'

    def save(self, name, profile=None):
        if 'settings' in self.errors:
            raise ValueError(self.errors['settings'])
        data = json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {}
        if profile:
            encrypted = protect(profile.secret.encode()) if profile.secret else b''
            data[name] = dict(url=profile.url, local=profile.local, remote=profile.remote,
                              username=profile.username, secret=base64.b64encode(encrypted).decode())
        else:
            data.pop(name, None)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', dir=self.path.parent, encoding='utf-8', delete=False) as tmp:
            json.dump(data, tmp)
        os.replace(tmp.name, self.path)
        self.errors.pop(name, None)
        if profile:
            self.profiles[name] = profile
        else:
            self.profiles.pop(name, None)


class Client:
    def __init__(self, profile):
        self.profile = profile
        self.url = profile.url.rstrip('/')
        self.ssh_host = parse.urlsplit(self.url).netloc if self.url.startswith('ssh://') else ''
        if self.ssh_host:
            return
        self.headers = {'Accept': 'application/json'}
        self.opener = request.build_opener(library_check.NoRedirect, request.HTTPCookieProcessor(CookieJar()))
        if profile.name == 'qBittorrent':
            self.url += '/api/v2'
            if profile.username:
                self.login()
            elif profile.secret:
                self.headers['Authorization'] = 'Bearer ' + profile.secret
        else:
            self.headers[HEADERS[profile.name]] = profile.secret
            if profile.name in MANAGERS:
                self.url += '/api/v3'
            elif profile.name == 'Seerr':
                self.url += '/api/v1'

    def login(self):
        body = parse.urlencode(dict(username=self.profile.username, password=self.profile.secret)).encode()
        if self.call('/auth/login', 'POST', body) != 'Ok.':
            raise ValueError('qBittorrent rejected the Web UI login.')

    def call(self, path, method='GET', body=None):
        if isinstance(method, dict) and body is None:
            method, body = 'POST', method
        if self.ssh_host:
            return ssh_media.call(self.ssh_host, self.profile.name, path, method, body)
        headers = dict(self.headers)
        if isinstance(body, dict):
            headers['Content-Type'] = 'application/json'
            body = json.dumps(body).encode()
        if self.profile.name == 'qBittorrent':
            headers['Referer'] = self.profile.url.rstrip('/') + '/'
        try:
            req = request.Request(self.url + path, data=body, headers=headers, method=method)
            with self.opener.open(req, timeout=10) as response:
                raw = response.read()
                if path == '/auth/login':
                    return raw.decode().strip()
                return json.loads(raw) if raw else None
        except error.HTTPError as exc:
            if 300 <= exc.code < 400:
                raise ValueError('Use the direct API address. This address redirected to another page.') from None
            raise ValueError(f'{self.profile.name} returned HTTP {exc.code}. Check the address and access.') from None
        except (OSError, ValueError, UnicodeError):
            raise ValueError(f'Could not read {self.profile.name}. Check its address and network access.') from None

    def items(self, activity=None):
        yield from library_check.Server.items(self, activity)

    def test(self):
        name = self.profile.name
        if name == 'qBittorrent':
            return self.downloads()
        path = ('/system/status' if name in MANAGERS else '/status' if name == 'Seerr'
                else '/library/sections' if name == 'Plex' else '/System/Info')
        result = self.call(path)
        if not isinstance(result, dict) or not result:
            raise ValueError('Unexpected response. Check the service URL.')
        if name == 'Seerr' and self.ssh_host:
            if not ssh_media.verify_seerr(self.ssh_host):
                raise ValueError('Seerr could not authenticate the configured API key.')
        if name in MANAGERS:
            roots = self.call('/rootfolder')
            if not any(remote_path(r['path']) == remote_path(self.profile.remote) for r in roots):
                raise ValueError('Use a root folder registered in ' + name + '.')
        return []

    def downloads(self):
        jobs = self.call('/torrents/info')
        if not isinstance(jobs, list):
            raise ValueError('Unexpected qBittorrent response.')
        result = []
        for job in jobs:
            progress = float(job['progress'])
            state = job.get('state', '')
            if progress >= 1 and state not in ('checkingUP', 'checkingDL', 'moving', 'checkingResumeData'):
                continue
            path = job.get('content_path') or job.get('save_path')
            local = self.profile.translate(path) if path else None
            result.append(dict(title=job['name'], path=str(local or ''), state=state,
                               progress=max(0, min(100, int(progress * 100))),
                               detail=f"{int(progress * 100)}% · {state}"))
        return result

    def managed(self):
        kind, _ = MANAGERS[self.profile.name]
        records = self.call('/' + kind)
        if not isinstance(records, list):
            raise ValueError('Could not read the manager library.')
        return records

    def plex_locations(self, rating_key):
        if not str(rating_key).isdigit():
            raise ValueError('Missing Plex show ID.')
        page = self.call('/library/metadata/' + str(rating_key) + '?includeGuids=1')
        shows = page['MediaContainer'].get('Metadata', [])
        if len(shows) != 1 or str(shows[0].get('ratingKey')) != str(rating_key):
            raise ValueError('Could not confirm the Plex show.')
        return [entry['path'] for entry in shows[0].get('Location', []) if entry.get('path')]

    def plex_episodes(self, rating_key):
        if not str(rating_key).isdigit():
            return set()
        page = self.call('/library/metadata/' + str(rating_key) + '/allLeaves')
        return {self.profile.translate(part['file'])
                for item in page['MediaContainer'].get('Metadata', [])
                for media in item.get('Media', []) for part in media.get('Part', []) if part.get('file')}

    def library(self):
        if self.profile.name == 'Plex':
            sections = self.call('/library/sections')['MediaContainer'].get('Directory', [])
            for section in sections:
                if section.get('type') not in ('movie', 'show'):
                    continue
                key = str(int(section['key']))
                rows = self.call('/library/sections/' + key + '/all?includeGuids=1')['MediaContainer']
                for item in rows.get('Metadata', []):
                    ids = {}
                    for guid in item.get('Guid', []):
                        provider, _, identifier = guid['id'].partition('://')
                        ids[provider] = identifier
                    paths = ([x['path'] for x in item.get('Location', [])] if section['type'] == 'show'
                             else [p['file'] for m in item.get('Media', []) for p in m.get('Part', [])])
                    # Plex often omits Location from section listings. Retain the
                    # show identity so a check can resolve only the titles it needs.
                    if not paths and section['type'] == 'show':
                        paths = [None]
                    for path in paths:
                        yield dict(title=item['title'], kind='TV' if section['type'] == 'show' else 'Movie',
                                   path=path, ids=ids, id=str(item.get('ratingKey', '')))
            return
        start = 0
        while True:
            page = self.call('/Items?Recursive=true&IncludeItemTypes=Movie,Series,Episode'
                             '&Fields=Path,ProviderIds,MediaSources&Limit=500&StartIndex=' + str(start))
            rows = page['Items']
            for item in rows:
                kind = item['Type']
                if not item.get('Path'):
                    continue
                yield dict(title=item['Name'], kind='Movie' if kind == 'Movie' else 'TV',
                           path=item['Path'], ids=library_check.providers(item), id=item['Id'],
                           episode=kind == 'Episode', series=item.get('SeriesId'),
                           versions=[v['Path'] for v in item.get('MediaSources', []) if v.get('Path')])
            start += len(rows)
            if start >= page['TotalRecordCount']:
                return
            if not rows:
                raise ValueError('Incomplete library response.')


def holding(path, downloads):
    path = Path(path)
    for job in downloads:
        if job['path'] and path.is_relative_to(Path(job['path'])):
            return job
    return None


_sessions = threading.local()


def download_list(profiles):
    profile = profiles.get('qBittorrent')
    if not profile:
        return []
    if not profile.username:
        return Client(profile).downloads()
    client = getattr(_sessions, 'torrent', None)
    if not client or client.profile is not profile:
        _sessions.torrent = client = Client(profile)
    try:
        return client.downloads()
    except ValueError:
        _sessions.torrent = None
        raise


def ensure_idle(paths, profiles):
    jobs = download_list(profiles)
    for path in paths:
        if holding(path, jobs):
            raise ValueError('qBittorrent is still working on ' + Path(path).name + '. Wait and scan again.')


def manager_ids(row):
    return {k[:-2].lower(): str(v) for k, v in row.items()
            if k in ('tmdbId', 'tvdbId', 'imdbId') and v}


def matches(ids, other):
    common = ids.keys() & other.keys()
    return bool(common) and all(ids[k] == other[k] for k in common)


def attach_paths(items, profiles, output, options):
    """Respect the registered folder for a verified match under the chosen library."""
    notices = []
    for name, (_, kind) in MANAGERS.items():
        profile = profiles.get(name)
        if not profile or not any(m.kind == kind for m in items):
            continue
        records = Client(profile).managed()
        for media in items:
            if media.kind != kind:
                continue
            identity = core.provider_identifier(media)
            if not identity:
                notices.append(f'{name} folder unverified for {media.query}. No database ID.')
                continue
            found = [r for r in records if manager_ids(r).get(identity[0]) == identity[1]]
            if len(found) > 1:
                raise ValueError('Multiple records in ' + name + ' match ' + media.query + '.')
            if not found:
                notices.append(f'No {name} record for {media.query}. Using the selected layout.')
                continue
            folder = profile.translate(found[0]['path'])
            if folder is None or not folder.is_relative_to(output):
                raise ValueError(name + ' expects a different library for ' + media.query + '. Check Connections.')
            if not folder.is_relative_to(Path(profile.local)) or folder == Path(profile.local):
                raise ValueError('Invalid manager folder.')
            planned = core.destination(media, output, options)
            if any(core.is_link(p) for p in (folder, *folder.parents) if p != output and p.is_relative_to(output)):
                raise ValueError('The registered folder contains a linked directory. Review the path first.')
            if not folder.is_dir() and media.source.is_relative_to(Path(profile.local)):
                notices.append(f"{name} expects {folder}. Check the path in Connections after sorting.")
                continue
            media.managed_folder = str(folder)
            if not planned.is_relative_to(folder):
                notices.append(f'{name} folder used for {media.chosen["title"]} · {folder}')
    return list(dict.fromkeys(notices))


def title_rows(client, wanted=()):
    wanted = set(wanted)
    locations = {}
    rows = []
    episodes = {}
    for row in client.library():
        if row.get('episode'):
            episodes.setdefault(row['series'], []).append(row)
            continue
        paths = [row['path']]
        if row['path'] is None:
            if not wanted.intersection(row['ids'].items()):
                continue
            key = row['id']
            if key not in locations:
                locations[key] = client.plex_locations(key)
            paths = locations[key]
            if not paths:
                raise ValueError('Plex did not return a folder for ' + row['title'])
        for path in paths:
            local = client.profile.translate(path)
            if local is None or not local.is_absolute():
                continue
            folder = local.parent if row['kind'] == 'Movie' else local
            rows.append(dict(row, path=path, folder=folder, local=local, server=client.profile.name))
    for row in rows:
        row['episodes'] = episodes.get(row['id'], [])
    return rows


def matching_rows(record, kind, rows):
    ids = manager_ids(record)
    return [r for r in rows if r['kind'] == kind and matches(ids, r['ids'])]


def verified_folder(record, kind, rows, profile, jobs):
    candidates = matching_rows(record, kind, rows)
    folders = {r['folder'] for r in candidates}
    if len(folders) != 1:
        return None
    folder = folders.pop()
    root = Path(profile.local)
    if not folder.is_relative_to(root) or folder == root or not folder.is_dir():
        return None
    if any(core.is_link(p) for p in (folder, *folder.parents) if p != root and p.is_relative_to(root)):
        return None
    if any(j['path'] and (folder.is_relative_to(Path(j['path'])) or Path(j['path']).is_relative_to(folder))
           for j in jobs):
        return None
    videos = [p for p in folder.rglob('*') if p.suffix.lower() in core.VIDEO and p.is_file()
              and not core.is_link(p) and p.stat().st_size > 0]
    if not videos or (kind == 'Movie' and not any(r['local'] in videos for r in candidates)):
        return None
    if kind == 'TV' and not any(core.parse(p).kind == 'TV' for p in videos):
        return None
    return folder


def audit(profiles, items=(), activity=None):
    """Read-only comparison. Repairs are offered only for corroborated folder changes."""
    findings = []
    rows = []
    jobs = download_list(profiles)
    managers = {name: Client(profiles[name]).managed() for name in MANAGERS if name in profiles}
    wanted = {identity for record in managers.get('Sonarr', []) for identity in manager_ids(record).items()}
    wanted.update(identity for m in items if m.kind == 'TV' and (identity := core.provider_identifier(m)))
    for name in SERVERS:
        if name not in profiles:
            continue
        if activity:
            activity.phase('Reading ' + name)
        try:
            rows.extend(title_rows(Client(profiles[name]), wanted))
        except (KeyError, TypeError, ValueError, OSError) as exc:
            findings.append(dict(title=name, detail='Library unavailable. Check the address and folder mapping.'))
    for name, (_, kind) in MANAGERS.items():
        profile = profiles.get(name)
        if not profile:
            continue
        if activity:
            activity.phase('Comparing ' + name + ' folders')
        for record in managers[name]:
            current = profile.translate(record['path'])
            if current is None:
                continue
            matches_here = matching_rows(record, kind, rows)
            if any(r['folder'] == current for r in matches_here) and current.is_dir():
                missing = (name == 'Radarr' and record.get('hasFile') is False or
                           name == 'Sonarr' and record.get('statistics', {}).get('episodeFileCount') == 0)
                if missing and verified_folder(record, kind, rows, profile, jobs):
                    findings.append(dict(title=record['title'], detail=f'{name} has no imported files in {current}',
                                         rescan=dict(service=name, id=record['id'], ids=manager_ids(record),
                                                     old=record['path'], new=record['path'])))
                continue
            if not matches_here and current.is_dir():
                continue
            finding = dict(title=record['title'], service=name, detail=f'{name} expects {current}')
            candidate = verified_folder(record, kind, rows, profile, jobs)
            if candidate and candidate != current:
                finding['detail'] += f'\nFound {candidate}'
                if not current.exists() or (current.is_dir() and not any(current.iterdir())):
                    finding['repair'] = dict(service=name, id=record['id'], ids=manager_ids(record),
                                             old=record['path'], new=profile.service_path(candidate))
                else:
                    finding['detail'] += '\nBoth folders contain files. Review manually.'
            elif matches_here:
                finding['detail'] += '\nCheck for active downloads, conflicting paths or missing files.'
            else:
                finding['detail'] += '\nNo verified replacement folder.'
            findings.append(finding)
    if items:
        findings.extend(check_items(profiles, items, rows, activity))
    return findings


def check_items(profiles, items, rows, activity=None):
    results = []
    seerr = Client(profiles['Seerr']) if 'Seerr' in profiles else None
    statuses = {1:'Unknown', 2:'Pending', 3:'Processing', 4:'Partial', 5:'Available', 6:'Blacklisted', 7:'Deleted'}
    requests = {}
    plex_paths = {}
    for index, media in enumerate(items):
        if not media.chosen:
            continue
        if activity:
            activity.phase('Checking availability', len(items), index, unit='files')
        path = media.organized_path or media.source
        identity = core.provider_identifier(media)
        detail = []
        for name in SERVERS:
            if name not in profiles:
                continue
            candidates = [r for r in rows if r['server'] == name and r['kind'] == media.kind]
            matching = [r for r in candidates if r['local'] == path or
                        (media.kind == 'TV' and path.is_relative_to(r['folder'])) or
                        (media.kind == 'Movie' and any(profiles[name].translate(v) == path
                                                       for v in r.get('versions', [])))]
            if not matching:
                result = 'Waiting for scan'
            elif len(matching) != 1:
                result = 'Multiple matches'
            elif not identity or not matching[0]['ids'].get(identity[0]):
                result = 'Check title ID'
            elif matching[0]['ids'][identity[0]] != identity[1]:
                result = 'Different title'
            elif media.kind == 'TV' and name == 'Plex':
                key = matching[0]['id']
                if key not in plex_paths:
                    try:
                        plex_paths[key] = Client(profiles[name]).plex_episodes(key)
                    except (KeyError, ValueError, TypeError):
                        plex_paths[key] = None
                result = ('Episode check unavailable' if plex_paths[key] is None else
                          'Indexed' if path in plex_paths[key] else 'Episode not indexed yet')
            elif media.kind == 'TV' and name != 'Plex' and not any(
                    profiles[name].translate(v) == path for e in matching[0]['episodes']
                    for v in [e['path'], *e.get('versions', [])]):
                result = 'Episode not indexed yet'
            else:
                result = 'Indexed'
            detail.append(name + ' · ' + result)
        if seerr:
            tmdb = identity[1] if identity and identity[0] == 'tmdb' else None
            if not tmdb and identity:
                ids = {r['ids']['tmdb'] for r in rows if r['kind'] == media.kind and 'tmdb' in r['ids']
                       and r['ids'].get(identity[0]) == identity[1]}
                if len(ids) == 1:
                    tmdb = ids.pop()
            result = 'Needs TMDb ID'
            if tmdb and str(tmdb).isdigit():
                key = (media.kind, tmdb)
                if key not in requests:
                    try:
                        info = seerr.call('/' + media.kind.lower() + '/' + str(tmdb))
                        requests[key] = statuses.get((info.get('mediaInfo') or {}).get('status'), 'Not listed')
                    except (ValueError, TypeError, KeyError):
                        requests[key] = 'Unavailable'
                result = requests[key]
            detail.append('Seerr · ' + result)
        if detail:
            results.append(dict(title=path.name, detail='   |   '.join(detail)))
    return results


def repair(profiles, change):
    """Revalidate the same ID and destination immediately before the manager write."""
    name = change['service']
    profile = profiles[name]
    kind, media_type = MANAGERS[name]
    client = Client(profile)
    endpoint = f"/{kind}/{int(change['id'])}"
    record = client.call(endpoint)
    if record['path'] != change['old'] or manager_ids(record) != change['ids']:
        raise ValueError('The manager record changed. Check the library again.')
    rows = [row for server in SERVERS if server in profiles
            for row in title_rows(Client(profiles[server]), manager_ids(record).items())]
    jobs = download_list(profiles)
    folder = verified_folder(record, media_type, rows, profile, jobs)
    old = profile.translate(record['path'])
    rescan = change['old'] == change['new']
    if (not folder or profile.service_path(folder) != change['new'] or old is None
            or (not rescan and old.exists() and (not old.is_dir() or any(old.iterdir())))):
        raise ValueError('The folder is no longer safe to reconnect. Check the library again.')
    queue = client.call('/queue?page=1&pageSize=1000')
    if queue['totalRecords'] > len(queue['records']) or any(
            r.get(kind + 'Id') == record['id'] for r in queue['records']):
        raise ValueError('Wait for the manager queue to clear before changing the path.')
    if not rescan:
        client.call(endpoint + '?moveFiles=false', 'PUT', dict(record, path=change['new']))
        if client.call(endpoint)['path'] != change['new']:
            raise ValueError('Check the path in ' + name + ' before retrying.')
    command = 'RefreshSeries' if kind == 'series' else 'RefreshMovie'
    try:
        client.call('/command', 'POST', {'name': command, kind + 'Id': record['id']})
    except ValueError:
        if rescan:
            raise
        return f'{name} path updated. Start the rescan in {name}.'
    return f'{name} rescan requested for {record["title"]}.' if rescan else (
        f'{name} path updated. Rescan requested for {record["title"]}.')
