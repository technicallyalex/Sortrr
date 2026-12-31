"""Regression coverage for library-folder repairs and download safety."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import connections
import core
import sort_session


class ConnectionsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / 'Film (2020)'
        self.folder.mkdir()
        self.file = self.folder / 'Film.mkv'
        self.file.write_bytes(b'video')
        self.manager = connections.Profile('Radarr', 'http://127.0.0.1:7878', str(self.root),
                                              '/movies', secret='private')
        self.record = dict(id=7, title='Film', tmdbId=12, path='/movies/Old title', hasFile=False)
        self.rows = [dict(title='Film', kind='Movie', folder=self.folder, local=self.file,
                          ids={'tmdb':'12'}, server='Jellyfin')]

    def test_mapping_rejects_escapes_and_uses_windows_service_paths(self):
        self.assertIsNone(self.manager.translate('/movies/../other'))
        self.assertIsNone(self.manager.translate('/movies-other/movie'))
        profile = connections.Profile('Sonarr', 'https://example.org', str(self.root),
                                      r'I:\TV', secret='private')
        expected = self.root / 'Show' / 'Season 01'
        self.assertEqual(profile.translate(r'I:\TV\Show\Season 01'), expected)
        self.assertEqual(profile.service_path(expected), r'I:\TV\Show\Season 01')

    def test_credentials_are_not_public_or_stored_in_plaintext(self):
        store = connections.Store(self.root)
        with patch('connections.protect', side_effect=lambda data, decrypt=False: data[::-1]):
            store.save('Radarr', self.manager)
            self.assertEqual(connections.Store(self.root).profiles['Radarr'], self.manager)
        self.assertNotIn('private', store.path.read_text())
        self.assertNotIn('private', repr(self.manager))
        self.assertNotIn('secret', self.manager.public())
        with self.assertRaises(ValueError):
            connections.Profile('Seerr', 'https://example.org?apiKey=private', secret='private')

    def test_active_folder_holds_every_file_even_if_full_size(self):
        profile = connections.Profile('qBittorrent', 'http://localhost:8080', str(self.root), '/downloads')
        jobs = [dict(name='Film', content_path='/downloads/Film (2020)', progress=.7038, state='downloading')]
        with patch.object(connections.Client, 'call', return_value=jobs):
            self.assertEqual(connections.holding(self.file, connections.download_list(
                {'qBittorrent': profile}))['progress'], 70)
            with self.assertRaises(ValueError):
                connections.ensure_idle([self.file], {'qBittorrent': profile})
            jobs[0].update(progress=1, state='uploading')
            connections.ensure_idle([self.file], {'qBittorrent': profile})

    def test_folder_repair_requires_independent_identity_and_no_live_transfer(self):
        find = lambda rows, jobs: connections.verified_folder(self.record, 'Movie', rows, self.manager, jobs)
        self.assertEqual(find(self.rows, []), self.folder)
        self.assertIsNone(find([dict(self.rows[0], ids={'tmdb':'13'})], []))
        self.assertIsNone(find(self.rows, [{'path':str(self.file)}]))
        self.assertIsNone(find(self.rows + [dict(self.rows[0], folder=self.root / 'Other')], []))

    def test_confirmed_path_is_pinned_across_resume(self):
        media = core.parse(self.file)
        media.chosen = dict(title='Film', year='2020', id=12, provider='TMDB')
        media.managed_folder = str(self.folder)
        restored = sort_session.media(json.loads(json.dumps(sort_session.row(media))))
        self.assertEqual(core.destination(restored, self.root).parent, self.folder)
        with self.assertRaises(ValueError):
            core.destination(restored, self.root / 'Other')

    def test_stale_manager_record_blocks_repair_before_a_write(self):
        change = dict(service='Radarr', id=7, ids={'tmdb':'12'}, old='/movies/Old title',
                      new='/movies/Film (2020)')
        with patch.object(connections.Client, 'call', return_value=dict(self.record, tmdbId=19)) as call:
            with self.assertRaises(ValueError):
                connections.repair({'Radarr': self.manager}, change)
            call.assert_called_once_with('/movie/7')

    def test_plex_resolves_missing_locations_once_and_checks_actual_episode_files(self):
        profile = connections.Profile('Plex', 'https://example.org', str(self.root), '/library', secret='test')
        client = connections.Client(profile)
        folder = self.root / 'Series'
        folder.mkdir()
        episodes = [folder / f'Show - S01E0{n}.mkv' for n in (1, 2, 3)]
        for path in episodes:
            path.write_bytes(b'episode')
        items = [core.parse(path) for path in episodes]
        for item in items:
            item.chosen = dict(title='Show', id=12, provider='TMDB')
        show = dict(title='Show', ratingKey='7', Guid=[{'id':'tmdb://12'}])
        responses = {
            '/library/sections': {'Directory':[dict(key='1', type='show')]},
            '/library/sections/1/all?includeGuids=1': {'Metadata':[show, dict(show, ratingKey='8', Guid=[{'id':'tmdb://13'}])]},
            '/library/metadata/7?includeGuids=1': {'Metadata':[dict(show, Location=[{'path':'/library/Series'}])]},
            '/library/metadata/7/allLeaves': {'Metadata':[
                {'Media':[{'Part':[{'file':'/library/Series/' + p.name}]}]} for p in episodes[:2]]},
        }
        with patch.object(connections.Client, 'call', side_effect=lambda path: {'MediaContainer':responses[path]}) as call:
            result = connections.audit({'Plex':profile}, items)
        self.assertEqual([r['detail'] for r in result],
                         ['Plex · Indexed', 'Plex · Indexed', 'Plex · Episode not indexed yet'])
        self.assertEqual([x.args[0] for x in call.call_args_list], list(responses))

    def test_plex_unavailable_and_ambiguous_show_locations(self):
        profile = connections.Profile('Plex', 'https://example.org', str(self.root), '/library', secret='test')
        show = dict(title='Show', ratingKey='7', Guid=[{'id':'tmdb://12'}])
        item = core.Media(
            self.root / 'Show' / 'Season 01' / 'Show - S01E01.mkv', 'Show', season=1, episode=1,
            chosen=dict(title='Show', id=12, provider='TMDB'))
        def check(locations):
            responses = [{'Directory':[dict(key='1', type='show')]}, {'Metadata':[show]},
                         {'Metadata':[dict(show, Location=[{'path':p} for p in locations])]}]
            with patch.object(connections.Client, 'call', side_effect=[{'MediaContainer':r} for r in responses]):
                return connections.audit({'Plex':profile}, [item])
        self.assertIn('Library unavailable', check([])[0]['detail'])
        self.assertEqual(check(['/library/Show', '/library/Show/Season 01'])[0]['detail'], 'Plex · Multiple matches')
