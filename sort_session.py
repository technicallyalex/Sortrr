"""A confirmed plan stays on disk until its journal records all work."""
import json
import os
import re
import tempfile
import time
from pathlib import Path

import core


def path():
    return core.DATA / 'active-sort.json'


def row(media):
    return dict(source=str(media.source), query=media.query, year=media.year,
                season=media.season, episode=media.episode, episode_end=media.episode_end, chosen=media.chosen,
                status=media.status, signature=media.signature, extras=media.extras,
                managed_folder=media.managed_folder)


def media(row):
    return core.Media(**dict(row, source=Path(row['source']), signature=tuple(row['signature'])))


def create(payload):
    items, output, source, mode, options, cleanup, rejects, reject_root, fast = payload
    if path().exists():
        raise ValueError('Resume or discard the saved sort before starting another.')
    core.DATA.mkdir(parents=True, exist_ok=True)
    plan = dict(version=1, journal=f'run-{time.time_ns()}.jsonl', source=str(source),
                output=str(output or ''), mode=mode, options=options.to_dict(), cleanup=cleanup,
                fast=fast, items=[row(m) for m in items], reject_root=str(reject_root or ''),
                rejects=[dict(media=row(m), target=str(target or '')) for m, _, target in rejects])
    journal = core.DATA / plan['journal']
    journal.touch(exist_ok=False)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=core.DATA, delete=False) as tmp:
        json.dump(plan, tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path())
    return plan


def load():
    plan = json.loads(path().read_text(encoding='utf-8'))
    if plan.get('version') != 1 or not re.fullmatch(r'run-\d{1,19}\.jsonl', plan['journal']):
        raise ValueError('Invalid saved sort.')
    if not (core.DATA / plan['journal']).is_file():
        raise ValueError('Saved sort journal is missing.')
    return plan


def describe():
    if not path().exists():
        return ''
    try:
        plan = load()
        records = core.journal_records(core.DATA / plan['journal'])
        count = sum(r.get('event') in ('sorted', 'handled') for r in records)
        total = len(plan['items']) + len(plan['rejects'])
        return f"{count} of {total} processed · {plan['source']} → {plan['output'] or 'Rejected files'}"
    except (ValueError, OSError, KeyError, TypeError):
        return 'Saved sort needs attention. Check change history.'


def recover(journal, records):
    # A crash in the middle of a group may leave the video moved but its subtitles behind.
    boundary = max((i for i, r in enumerate(records)
                    if r.get('event') in ('sorted', 'handled', 'cleanup-start', 'cleanup-end')), default=-1)
    tail = records[boundary + 1:]
    if not tail:
        return
    if boundary >= 0 and records[boundary].get('event') == 'cleanup-start':
        # Cleanup is idempotent. Rebuild the eligible inventory from remaining files.
        return
    for r in tail:
        if r.get('event') == 'staging':
            partial = Path(r['partial'])
            if partial.parent != Path(r['target']).parent or not re.fullmatch(r'\.sortrr-[a-f0-9]{32}\.partial',partial.name):
                raise ValueError('Invalid partial copy in the journal.')
            core.source_boundary(partial, Path(partial.anchor))
            partial.unlink(missing_ok=True)
        if r.get('event') != 'intent':
            continue
        if r['mode'] == 'recycle' and not Path(r['source']).exists():
            raise ValueError('Check the Recycle Bin and change history before continuing.')
        if r['mode'] == 'copy' and not r.get('sha256') and Path(r['target']).exists() and not any(
                e.get('event') == 'complete' and e.get('target') == r['target'] for e in tail):
            raise ValueError('An incomplete copy needs review in change history before resuming.')
    changes = [c for c in core.read_file_changes(journal) if c.index > boundary and c.reversible]
    pending = [c.index for c in changes if Path(c.record['target']).exists()]
    if pending:
        _, errors = core.revert_file_changes(journal, pending)
        if errors:
            raise ValueError('Interrupted files need review. ' + next(iter(errors.values())))


def execute(payload, pause, report, recycle, activity=None):
    fresh = payload is not None
    plan = create(payload) if fresh else load()
    journal = core.DATA / plan['journal']
    if not fresh:
        if activity: activity.phase('Checking saved sort')
        core.repair_journal_tail(journal)
    records = core.journal_records(journal)
    if not fresh:
        recover(journal, records)
    items = payload[0] if fresh else [media(r) for r in plan['items']]
    source = Path(plan['source'])
    root = Path(plan['reject_root']) if plan['reject_root'] else None
    rejects = payload[6] if fresh else [(m, m.source, Path(r['target']) if r['target'] else None)
                                        for r in plan['rejects'] for m in [media(r['media'])]]
    completed = [r for r in records if r.get('event') == 'sorted']
    handled = [r for r in records if r.get('event') == 'handled']
    outcomes = []
    for i, record in enumerate(completed):
        m = items[i]
        m.status = record['status']
        m.organized_path = Path(record['target']) if record['target'] else None
        m.extras = record.get('extras',m.extras)
        if m.organized_path and not m.organized_path.is_file():
            raise ValueError('A completed destination is missing. Check change history before resuming.')
    for i, record in enumerate(handled):
        m, _, target = rejects[i]
        outcomes.append((m, target, record['error']))
    total = len(items) + len(rejects)
    count = len(completed) + len(handled)

    def checkpoint(log, m):
        nonlocal count
        core.write_record(log, dict(event='sorted', status=m.status, target=str(m.organized_path or ''), extras=m.extras))
        count += 1
        report(f'{count} of {total} · {m.source.name} · {m.status}')

    def mark(event):
        with journal.open('a', encoding='utf-8') as log:
            core.write_record(log, dict(event=event))

    cleanup = plan['cleanup'] and not any(r.get('event') == 'cleanup-end' for r in records)
    summary = []
    if items and (len(completed) < len(items) or cleanup) and not pause.is_set():
        result, _ = core.sort_and_finish(
            items, Path(plan['output']), source, plan['mode'], core.SortOptions(**plan['options']),
            cleanup, report, skip_move_checksums=plan['fast'], journal=journal,
            checkpoint=checkpoint, paused=pause.is_set, cleanup_marker=mark, activity=activity)
        if cleanup and not pause.is_set():
            summary.append(f"Archived {result['cleanup']['files']} junk files.")
            summary.extend(result['warnings'])
    if activity and rejects and not pause.is_set():
        activity.phase('Handling rejected files',len(rejects),len(handled),
                       skipped=sum(bool(r['error']) for r in handled))
    for entry in rejects[len(handled):]:
        if pause.is_set():
            break
        result, _ = core.dispose_rejects([entry], source, root, recycle, journal,
                                         skip_move_checksums=plan['fast'],activity=activity)
        outcomes.extend(result)
        with journal.open('a', encoding='utf-8') as log:
            core.write_record(log, dict(event='handled', error=result[0][2]))
        count += 1
        if activity: activity.advance(bool(result[0][2]))
        report(f'{count} of {total} · {entry[0].source.name}')
    if pause.is_set():
        message = f'Paused after {count} of {total}. Resume this sort to continue.'
    else:
        successful = sum(m.status in ('Moved', 'Copied', 'Already organized') for m in items)
        message = f'Organized {successful} of {len(items)} files.'
        if rejects:
            message += f' Handled {sum(not e for _, _, e in outcomes)} of {len(rejects)} rejects.'
        if successful < len(items) or any(e for _, _, e in outcomes):
            message += ' Review skipped files before sorting again.'
        path().unlink()
    return journal, ' '.join([message, *summary]), outcomes, items
