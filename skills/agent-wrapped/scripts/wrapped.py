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

MAX_SESSION_BYTES = 2_000_000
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


def transcript_id(source, path):
    if source == 'codex':
        match = re.fullmatch(r'rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-(.+)', path.stem)
        return match[1] if match else None
    return path.stem


def scan(sources, start, end, active_source, current_session, excluded, excluded_projects):
    sessions, skipped, seen = [], collections.Counter(), set()
    active_days = set()
    for source, spec in sources.items():
        files = trace.find_sessions(spec, [spec['root']], None, [], False)
        if source == active_source and files:
            matches = [path for path in files if current_session and transcript_id(source, path) == current_session]
            if len(matches) != 1:
                sys.exit('Cannot identify the running transcript. Pass its full ID with --current-session, '
                         'or use --source to review only the other agent. Nothing uploaded.')
            files.remove(matches[0])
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
            if session['project'] in excluded_projects or (source == active_source and session['id'] == current_session):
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
        if len(payload) > MAX_SESSION_BYTES:
            skipped['over the Wrapped per-session size limit'] += 1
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
    parser.add_argument('--active-source', choices=trace.SOURCES, help='agent running Wrapped')
    parser.add_argument('--current-session', help='full transcript session ID of the running agent')
    parser.add_argument('--exclude-project', action='append', default=[], help='exact project name to omit')
    parser.add_argument('--exclude', action='append', default=[], help='session ID or distinctive fragment to omit')
    parser.add_argument('--limit', type=int, help='maximum number of Raven requests (default: all eligible sessions)')
    parser.add_argument('--out-dir', type=Path, help='new private output directory (default: a temporary directory)')
    parser.add_argument('--preview', action='store_true', help='show outgoing scope without uploading')
    parser.add_argument('--no-open', action='store_true', help='save reports without opening the private report')
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be a positive integer')
    if not 1 <= args.year <= 9999:
        parser.error('--year must be between 1 and 9999')
    if args.current_session and not args.active_source:
        parser.error('--current-session requires --active-source')
    start = args.start or dt.date(args.year, 1, 1)
    end = args.end or dt.date(args.year, 12, 31)
    if start > end:
        parser.error('--start must be on or before --end')
    if args.out_dir and os.path.lexists(args.out_dir):
        parser.error('--out-dir must not already exist')

    sources = {name: spec for name, spec in trace.SOURCES.items() if args.source in ('both', name)}
    questions = json.loads((SKILL / 'questions' / 'wrapped.json').read_text(encoding='utf-8'))
    trace.validate_questions(questions)
    sessions, days, skipped = scan(sources, start, end, args.active_source, args.current_session, args.exclude, args.exclude_project)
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
        sys.exit('Raven is required. Set OPENROUTER_API_KEY in your terminal, never in agent chat.')

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = [(item, answers) for item, answers in zip(sample, pool.map(
            lambda item: review(item, questions, key), sample)) if answers]
    if not results:
        sys.exit('Raven returned no usable reviews. Check your OpenRouter key, model access, and network; no report written.')
    if args.out_dir:
        out = args.out_dir
        out.mkdir(mode=0o700)
    else:
        out = Path(tempfile.mkdtemp(prefix='agent-wrapped-'))
    render(out, start, end, sessions, days, sample, results)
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
