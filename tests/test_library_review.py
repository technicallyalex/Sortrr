import json
import random
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import core
from activity import Activity
import duplicates
import library_check
import sort_session


class LibraryReview(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.output = self.root / 'library'
        patcher = patch.object(core, 'DATA', self.root / 'data')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pause = threading.Event()

    def media(self, name, title='Film'):
        path = self.source / name
        path.write_bytes(b'video')
        media = core.parse(path)
        media.status = 'Ready'
        media.chosen = dict(title=title, year='2020', id=123, provider='TMDB')
        return media

    def plan(self, files, mode='move', cleanup=False):
        return (files, self.output, self.source, mode, core.SortOptions(), cleanup, [], None, True)

    def execute(self, payload=None, report=lambda message: None):
        return sort_session.execute(payload, self.pause, report, Mock())

    def test_transfer_reports_bytes_and_verification_separately(self):
        movie = self.media('Film.mkv')
        movie.source.write_bytes(b'a' * (4 * 1024 * 1024 + 123))
        movie.signature = core.parse(movie.source).signature
        progress = Activity()
        snapshots = []
        update = progress.transferred
        def sample(position):
            update(position)
            snapshots.append(progress.snapshot())
        progress.transferred = sample
        sort_session.execute(self.plan([movie], 'copy'), self.pause, lambda text: None, Mock(), progress)
        self.assertEqual([s['position'] for s in snapshots if s['detail'] == 'Copying'],
                         [4194304, 4194427])
        self.assertEqual({s['detail'] for s in snapshots}, {'Copying', 'Verifying copy', 'Verifying original'})
        self.assertEqual(progress.snapshot()['completed'], 1)

    def test_fast_move_progress_counts_skips_and_resumes(self):
        a, b, c = self.media('a.mkv'), self.media('b.mkv', 'Other'), self.media('c.mkv', 'Third')
        b.source.write_bytes(b'changed')
        progress = Activity()
        def stop(text):
            if progress.snapshot()['completed'] == 2:
                self.pause.set()
        sort_session.execute(self.plan([a, b, c]), self.pause, stop, Mock(), progress)
        self.assertEqual(progress.snapshot()['completed'], 2)
        self.assertEqual(progress.snapshot()['skipped'], 1)
        self.pause.clear()
        start = []
        item = progress.item
        def observe(*args):
            start.append(progress.snapshot()['completed'])
            item(*args)
        progress.item = observe
        with patch.object(core, 'digest', side_effect=AssertionError('Fast moves must not read file data')):
            sort_session.execute(None, self.pause, lambda text: None, Mock(), progress)
        self.assertEqual(start[0], 2)
        self.assertEqual(progress.snapshot()['completed'], 3)
        self.assertEqual(progress.snapshot()['skipped'], 1)
        self.assertEqual(progress.snapshot()['size'], 0)

    def test_pause_restart_and_single_undo(self):
        first, second = self.media('a.mkv'), self.media('b.mkv', 'Other')
        junk = self.source / 'a.sfv'
        junk.touch()
        journal, *_ = self.execute(self.plan([first, second], cleanup=True), lambda text: self.pause.set())
        self.assertIn('1 of 2', sort_session.describe())
        self.assertFalse(first.source.exists())
        self.assertTrue(junk.exists())
        self.assertTrue(second.source.exists())
        self.pause.clear()
        resumed, _, _, rows = self.execute()
        self.assertEqual(resumed, journal)
        self.assertEqual([m.status for m in rows], ['Moved', 'Moved'])
        self.assertFalse(junk.exists())
        self.assertFalse(sort_session.path().exists())
        self.assertEqual(core.undo(journal), 3)
        self.assertTrue(first.source.exists() and second.source.exists() and junk.exists())

    def test_recovery_after_video_move_before_sidecars(self):
        movie = self.media('Film.mkv')
        subtitle = movie.source.with_suffix('.en.srt')
        subtitle.write_text('text')
        # Run the first move normally, then simulate a process stopping between files.
        original = core.recorded_move
        def stop(*args):
            if args[1] == subtitle:
                raise KeyboardInterrupt
            original(*args)
        with patch.object(core, 'recorded_move', side_effect=stop):
            with self.assertRaises(KeyboardInterrupt):
                self.execute(self.plan([movie]))
        self.assertFalse(movie.source.exists())
        self.assertTrue(subtitle.exists())
        journal, _, _, rows = self.execute()
        self.assertEqual(rows[0].status, 'Moved')
        self.assertTrue(rows[0].organized_path.with_suffix('.en.srt').exists())
        self.assertEqual(core.undo(journal), 2)

    def test_incomplete_copy_resumes_without_exposing_partial_video(self):
        movie = self.media('Film.mkv')
        def stop(src, dst, *args):
            dst.write(b'partial')
            raise KeyboardInterrupt
        with patch.object(core.shutil, 'copyfileobj', side_effect=stop):
            with self.assertRaises(KeyboardInterrupt):
                self.execute(self.plan([movie], 'copy'))
        target = core.destination(movie, self.output)
        self.assertFalse(target.exists())
        self.assertEqual(len(list(target.parent.glob('*.partial'))), 1)
        journal, _, _, rows = self.execute()
        self.assertEqual(rows[0].status, 'Copied')
        self.assertEqual(target.read_bytes(), b'video')
        self.assertFalse(list(target.parent.glob('*.partial')))
        self.assertEqual(core.undo(journal), 1)

    def test_combined_episodes_cover_both_numbers_and_are_not_single_duplicates(self):
        pair=self.media('Show.S01E01-E02.mkv')
        single=self.media('Show.S01E01.mkv')
        self.assertEqual(duplicates.groups([pair,single]),[])
        single.source.unlink()
        server=Mock()
        server.items.return_value=[dict(Type='Series',Id='s',Name='Show',Path='/tv/Show',
                                       ProviderIds=dict(Tvdb='4',Tmdb='10')),
            dict(Type='Episode',Name='Both',Path='/tv/'+pair.source.name,SeriesId='s',
                 ParentIndexNumber=1,IndexNumber=1,IndexNumberEnd=2)]
        catalog=Mock()
        catalog.get.side_effect=[dict(id=4),[dict(season=1,number=i,airdate='2020-01-01') for i in (1,2)]]
        result=library_check.check(server,self.source,'/tv',catalog)
        self.assertEqual(result['issues'],[])
        self.assertEqual(result['gaps'],[])

    def test_unindexed_episode_is_not_a_request(self):
        folder = self.source / 'Show' / 'Season 1'
        folder.mkdir(parents=True)
        (folder / 'Show.S01E02.mkv').write_bytes(b'video')
        server = Mock()
        server.items.return_value = [dict(Type='Series', Id='s', Name='Show', Path='/tv/Show',
                                         ProviderIds=dict(Tvdb='4', Tmdb='10'))]
        catalog = Mock()
        catalog.get.side_effect = [dict(id=4), [dict(season=1, number=2, airdate='2020-01-01')]]
        result = library_check.check(server, self.source, '/tv', catalog)
        self.assertEqual(result['gaps'], [])
        self.assertEqual(result['issues'][0]['kind'], 'Not indexed')

    def test_unverified_copy_is_preserved(self):
        movie = self.media('Film.mkv')
        plan = sort_session.create(self.plan([movie], 'copy'))
        target = core.destination(movie, self.output)
        target.parent.mkdir(parents=True)
        target.write_bytes(b'someone else')
        with (core.DATA / plan['journal']).open('a') as log:
            core.write_record(log, dict(event='intent', mode='copy', source=str(movie.source), target=str(target)))
        with self.assertRaisesRegex(ValueError, 'incomplete copy'):
            self.execute()
        self.assertEqual(target.read_bytes(), b'someone else')

    def test_rejects_resume_without_replaying_completed_rejects(self):
        a, b = self.media('a.mkv'), self.media('b.mkv')
        root = self.root / 'rejects'
        rejects = [(m, m.source, root / m.source.name) for m in (a, b)]
        plan = ([], None, self.source, 'move', core.SortOptions(), False, rejects, root, True)
        self.execute(plan, lambda text: self.pause.set())
        self.pause.clear()
        journal, _, outcomes, _ = self.execute()
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(core.undo(journal), 2)

    def test_compare_different_episodes_and_bad_high_resolution_copy(self):
        a, b = self.media('A.S01E01.mkv'), self.media('B.S01E01.mkv')
        c = self.media('C.S01E02.mkv')
        good = dict(detail='720p', tracks='English', duration=100, pixels=720, playable=True,
                    subtitles=[], audio=None)
        with patch.object(duplicates, 'inspect', side_effect=[RuntimeError('bad video'), good]):
            result = duplicates.compare(None, [a, b, c], lambda message: None)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['preferred'], 1)

    def test_audio_shift_and_unreliable_matches(self):
        rng = random.Random(31)
        reference = [rng.random() * 4 for _ in range(200)]
        self.assertEqual(duplicates.offset(reference, [0]*35 + reference + [0]*30), 35)
        self.assertIsNone(duplicates.offset(reference, reference + reference))
        self.assertIsNone(duplicates.offset([1]*200, [1]*300))

    def test_cue_timing(self):
        path = self.source / 'movie.srt'
        path.write_text('1\n00:00:05,000 --> 00:00:08,000\nText')
        self.assertIn('within', duplicates.subtitle_check(path, 10))
        self.assertIn('out-of-range', duplicates.subtitle_check(path, 5))

    def test_library_paths_duplicates_provider_and_gaps(self):
        media = self.media('Film.mkv')
        core.History().save(media)
        self.media('Unindexed.mkv')
        show = dict(Type='Series', Id='s', Name='Show', Path='/tv/Show',
                    ProviderIds=dict(Tvdb='4', Tmdb='10'))
        ep = dict(Type='Episode', Name='Pilot', Path='/tv/Show/Pilot.mkv',
                  SeriesId='s', ParentIndexNumber=1, IndexNumber=1)
        server = Mock()
        server.items.return_value = [show, ep, dict(ep, Path='/tv/Show/Other.mkv'),
            dict(Type='Movie', Name='Film', Path='/tv/Film.mkv', ProviderIds=dict(Tmdb='9')),
            dict(Type='Movie', Name='Outside', Path='/tv2/Unindexed.mkv')]
        catalog = Mock()
        catalog.get.side_effect = [dict(id=4), [
            dict(season=1, number=1, airdate='2020-01-01'),
            dict(season=1, number=2, airdate='2020-01-02'),
            dict(season=1, number=3, airdate='2999-01-01')]]
        result = library_check.check(server, self.source, '/tv', catalog)
        kinds = {r['kind'] for r in result['issues']}
        self.assertTrue({'Duplicate episode', 'Match differs', 'Missing on disk', 'Not indexed'} <= kinds)
        self.assertEqual(result['gaps'][0]['detail'], 'Missing E02')
        self.assertNotIn('Outside', json.dumps(result))
        server.call.assert_not_called()

    def test_only_selected_seasons_sent(self):
        server = Mock()
        server.call.side_effect = [dict(mediaInfo={'seasons':[dict(seasonNumber=2, status=5)]}), {}]
        gaps = [dict(title='Show', season=s, tmdb=13) for s in (1, 2)]
        library_check.submit(server, gaps)
        server.call.assert_called_with('/request', dict(mediaType='tv', mediaId=13, seasons=[1]))

    def test_pagination_and_no_credentials_in_url(self):
        server = library_check.Server('https://example.org', 'private')
        server.call = Mock(side_effect=[dict(Items=[1], TotalRecordCount=2), dict(Items=[2], TotalRecordCount=2)])
        self.assertEqual(list(server.items()), [1, 2])
        self.assertNotIn('private', str(server.call.call_args_list))
        self.assertIn('StartIndex=1', str(server.call.call_args))
