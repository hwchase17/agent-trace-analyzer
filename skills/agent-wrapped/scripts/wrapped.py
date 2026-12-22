#!/usr/bin/env python3
"""Create a Raven-powered recap of local Claude Code and Codex sessions."""
import argparse
import collections
import concurrent.futures
import datetime as dt
import json
import os
import re
from pathlib import Path
import sys
import tempfile
import webbrowser

from render_wrapped import render

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL.parent / 'agent-trace-analyzer' / 'scripts'))
try:
    import analyze_traces as trace
except ModuleNotFoundError as exc:
    if exc.name != 'analyze_traces':
        raise
    sys.exit('Install the agent-trace-analyzer plugin or copy both skill folders side by side.')

UTC = dt.timezone.utc


def timestamp(value):
    try:
        text = (value or '').replace('Z', '+00:00')
        text = re.sub(r'\.(\d+)(?=[+-]\d{2}:\d{2}$)',
                      lambda m: '.' + m[1][:6].ljust(6, '0'), text)
        stamp = dt.datetime.fromisoformat(text)
    except (AttributeError, ValueError):
        return None
    return stamp.astimezone(UTC) if stamp.tzinfo else None


def dates(session):
    return {stamp.date() for item in session['meta'] if (stamp := timestamp(item.get('timestamp')))}


def scan(sources, start, end, active_source, excluded, excluded_projects):
    sessions, skipped, seen = [], collections.Counter(), set()
    active_days = set()
    for source, spec in sources.items():
        # The newest transcript for the host agent is the running session; leave it out.
        files = trace.find_sessions(spec, [spec['root']], None, [], source == active_source)
        files = [path for path in files if not any(prefix in path.stem for prefix in excluded)]
        for path in sorted(files):
            try:
                session = spec['load'](path, keep_thinking=False)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                skipped['unreadable transcripts'] += 1
                continue
            if session.get('skip') or not session['state']:
                skipped[session.get('skip', 'empty transcripts')] += 1
                continue
            if session['project'] in excluded_projects:
                continue
            key = source, session['id']
            if any(prefix in session['id'] for prefix in excluded) or key in seen:
                continue
            days = dates(session)
            if not days:
                skipped['no usable timestamps'] += 1
                continue
            if min(days) < start or max(days) > end:
                if any(start <= day <= end for day in days):
                    skipped['sessions crossing the selected date boundary'] += 1
                continue
            seen.add(key)
            active_days.update(days)
            sessions.append({'source': source, 'id': session['id'], 'project': session['project'],
                             'path': path, 'day': min(days)})
    return sessions, active_days, skipped


def round_robin(groups):
    queues = [iter(items) for items in groups]
    while queues:
        remaining = []
        for queue in queues:
            item = next(queue, None)
            if item is not None:
                yield item
                remaining.append(queue)
        queues = remaining


def sample_order(sessions):
    grouped = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(list)))
    for item in sorted(sessions, key=lambda s: (s['day'], s['id']), reverse=True):
        grouped[item['source']][item['day'].strftime('%Y-%m')][item['project']].append(item)
    return round_robin(round_robin(round_robin(projects.values()) for projects in months.values())
                       for months in grouped.values())


def prepare(sources, sessions, questions, start, end, limit, skipped):
    sample = []
    for item in sample_order(sessions):
        try:
            session = sources[item['source']]['load'](item['path'], keep_thinking=False)
            if session.get('id') != item['id'] or not session['state']:
                raise ValueError
            days = dates(session)
            if not days or min(days) < start or max(days) > end:
                raise ValueError
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            skipped['unreadable or changed before sampling'] += 1
            continue
        state = trace.redact(session['state'])
        payload = json.dumps({'model': trace.MODEL, 'state': state, 'questions': questions}).encode()
        if len(payload) > trace.MAX_BYTES:
            skipped['over the Raven request size limit'] += 1
            continue
        sample.append(dict(item, state=state, meta=session['meta'], size=len(payload)))
        if limit is not None and len(sample) == limit:
            break
    return sample


def review(item, questions, key):
    try:
        answers = trace.call_raven(item['state'], questions, key)['answers']
        answers = {qid: value for qid, value in answers.items()
                   if qid in questions and isinstance(value, dict)
                   and questions[qid]['type'] in value}
        return trace.resolve_evidence(answers, item['state'], item['meta']) if answers else None
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return None


def save_results(out, sessions, days, sample, results):
    saved = {
        'sessions': [{k: str(v) if k == 'path' else (v.isoformat() if k == 'day' else v) for k, v in s.items()}
                     for s in sessions],
        'days': sorted(day.isoformat() for day in days),
        'selected': len(sample),
        'results': [{'source': item['source'], 'id': item['id'], 'project': item['project'], 'path': str(item['path']),
                     'day': item['day'].isoformat(), 'answers': answers} for item, answers in results],
    }
    with os.fdopen(os.open(out / 'raven-results.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                   'w', encoding='utf-8') as file:
        json.dump(saved, file, ensure_ascii=False)


def load_results(folder):
    saved = json.loads((folder / 'raven-results.json').read_text(encoding='utf-8'))
    sessions = [dict(s, path=Path(s['path']), day=dt.date.fromisoformat(s['day'])) for s in saved['sessions']]
    results, missing = [], 0
    for row in saved['results']:
        try:
            session = trace.SOURCES[row['source']]['load'](Path(row['path']), keep_thinking=False)
            if session.get('id') != row['id'] or not session['state']:
                raise ValueError
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            missing += 1
            continue
        item = dict(row, path=Path(row['path']), day=dt.date.fromisoformat(row['day']),
                    state=trace.redact(session['state']), meta=session['meta'])
        results.append((item, row['answers']))
    return sessions, {dt.date.fromisoformat(d) for d in saved['days']}, [0] * saved['selected'], results, missing


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog='By default, a normal run sends all eligible transcripts to OpenRouter and LangChain raven-1 (US). '
               'Use --preview to inspect the scope without uploading.',
    )
    parser.add_argument('--year', type=int, default=dt.datetime.now(UTC).year)
    parser.add_argument('--start', type=dt.date.fromisoformat, help='inclusive UTC date (YYYY-MM-DD)')
    parser.add_argument('--end', type=dt.date.fromisoformat, help='inclusive UTC date (YYYY-MM-DD)')
    parser.add_argument('--source', choices=['both', *trace.SOURCES], default='both')
    parser.add_argument('--active-source', choices=trace.SOURCES, help='agent running Wrapped; its newest transcript (the running session) is left out')
    parser.add_argument('--exclude-project', action='append', default=[], help='exact project name to omit')
    parser.add_argument('--exclude', action='append', default=[], help='session ID or distinctive fragment to omit')
    parser.add_argument('--limit', type=int, help='maximum number of Raven requests (default: all eligible sessions)')
    parser.add_argument('--out-dir', type=Path, help='new private output directory (default: a temporary directory)')
    parser.add_argument('--preview', action='store_true', help='show outgoing scope without uploading')
    parser.add_argument('--render-from', type=Path, help='re-render a finished run from its raven-results.json; uploads nothing')
    parser.add_argument('--descriptors', type=Path, help='descriptors.json written from highlights.json (use with --render-from)')
    parser.add_argument('--no-open', action='store_true', help='save reports without opening the private report')
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be a positive integer')
    if not 1 <= args.year <= 9999:
        parser.error('--year must be between 1 and 9999')
    if args.render_from:
        if args.out_dir and os.path.lexists(args.out_dir):
            parser.error('--out-dir must not already exist')
        descriptors = None
        if args.descriptors:
            if args.descriptors.stat().st_size > 1_000_000:
                parser.error('--descriptors file is too large')
            descriptors = json.loads(args.descriptors.read_text(encoding='utf-8'))
            if not isinstance(descriptors, dict):
                parser.error('--descriptors must be a JSON object')
        sessions, days, sample, results, missing = load_results(args.render_from)
        if not results:
            sys.exit('No saved sessions could be reloaded; the transcripts may have moved.')
        out = args.out_dir or Path(tempfile.mkdtemp(prefix='agent-wrapped-'))
        if args.out_dir:
            out.mkdir(mode=0o700)
        render(out, sessions, days, sample, results, descriptors)
        save_results(out, sessions, days, sample, results)
        print(f'Re-rendered {len(results)} reviewed sessions without uploading anything'
              + (f' ({missing} could not be reloaded)' if missing else '') + f'. Reports: {out.resolve()}')
        if not args.no_open:
            webbrowser.open((out / 'wrapped.html').resolve().as_uri())
        return
    start = args.start or dt.date(args.year, 1, 1)
    end = args.end or dt.date(args.year, 12, 31)
    if start > end:
        parser.error('--start must be on or before --end')
    if args.out_dir and os.path.lexists(args.out_dir):
        parser.error('--out-dir must not already exist')

    sources = {name: spec for name, spec in trace.SOURCES.items() if args.source in ('both', name)}
    questions = json.loads((SKILL / 'questions' / 'wrapped.json').read_text(encoding='utf-8'))
    trace.validate_questions(questions)
    followup = json.loads((SKILL / 'questions' / 'wrapped-followup.json').read_text(encoding='utf-8'))
    trace.validate_questions(followup)
    sessions, days, skipped = scan(sources, start, end, args.active_source, args.exclude, args.exclude_project)
    sample = prepare(sources, sessions, questions, start, end, args.limit, skipped)
    print(f'{start} to {end} UTC · {len(sessions)} eligible sessions · {len(days)} active days')
    if skipped:
        print('Skipped during discovery/sampling: ' + ', '.join(f'{n} {reason}' for reason, n in skipped.items()))
    if not sample:
        sys.exit('No eligible sessions to send to Raven. Check the date range and transcript access.')
    action = 'Would send' if args.preview else 'Sending'
    print(f'{action} to OpenRouter and LangChain raven-1 (US): {len(sample)} sessions, '
          f'{sum(s["size"] for s in sample):,} bytes across {len(sample)} requests.')
    for item in sample:
        print(f'  {item["day"]} · {item["source"]} · {item["project"]!r} · {item["id"]!r}')
    print('Prompts, code/file contents, and tool output may be included. Common secrets are '
          'redacted, but other sensitive content can remain. Reasoning blocks are excluded.', flush=True)
    if args.preview:
        return
    key = os.environ.get('OPENROUTER_API_KEY')
    if not key:
        sys.exit('Raven is required. Create a key at https://openrouter.ai/keys, export OPENROUTER_API_KEY in your shell profile, restart the agent, and ask again. Never paste the key into chat.')

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = [(item, answers) for item, answers in zip(sample, pool.map(
            lambda item: review(item, questions, key), sample)) if answers]
        # Sessions where Raven saw frustration get a second look at why.
        heated = [(item, answers) for item, answers in results
                  if answers.get('tone', {}).get('choice') in ('frustrated', 'abusive')]
        for (item, answers), extra in zip(heated, pool.map(lambda row: review(row[0], followup, key), heated)):
            answers.update(extra or {})
    if not results:
        sys.exit('Raven returned no usable reviews. Check your OpenRouter key, model access, and network; no report written.')
    if args.out_dir:
        out = args.out_dir
        out.mkdir(mode=0o700)
    else:
        out = Path(tempfile.mkdtemp(prefix='agent-wrapped-'))
    render(out, sessions, days, sample, results)
    save_results(out, sessions, days, sample, results)
    print(f'Raven reviewed {len(results)}/{len(sample)} selected sessions. Reports: {out.resolve()}')
    if not args.no_open:
        report = (out / 'wrapped.html').resolve()
        try:
            opened = webbrowser.open(report.as_uri())
        except (OSError, webbrowser.Error):
            opened = False
        if not opened:
            print(f'Could not open the report automatically. Open it manually: {report}', file=sys.stderr)



if __name__ == '__main__':
    main()
