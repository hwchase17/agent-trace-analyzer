#!/usr/bin/env python3
"""Create a Raven-powered recap of local Claude Code and Codex sessions."""
import argparse
import collections
import concurrent.futures
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path
import sys
import tempfile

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


def scan(sources, start, end, active_source, excluded):
    sessions, skipped, seen = [], collections.Counter(), set()
    active_days = set()
    for source, spec in sources.items():
        files = trace.find_sessions(spec, [spec['root']], None, excluded, False)
        if source == active_source:
            all_files = trace.find_sessions(spec, [spec['root']], None, [], False)
            newest = max(all_files, key=lambda path: (path.stat().st_mtime, str(path)), default=None)
            files = [path for path in files if path != newest]
        for path in sorted(files):
            try:
                session = spec['load'](path, keep_thinking=False)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                skipped['unreadable transcripts'] += 1
                continue
            if session.get('skip') or not session['state']:
                skipped[session.get('skip', 'empty transcripts')] += 1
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
        sample.append(dict(item, state=state, meta=session['meta'], size=len(payload),
                           digest=hashlib.sha256(payload).hexdigest()))
        if len(sample) == limit:
            break
    return sample


def approval_token(sample):
    encoded = json.dumps([(s['source'], s['id'], str(s['path']), s['digest']) for s in sample])
    return hashlib.sha256(encoded.encode()).hexdigest()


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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--year', type=int, default=dt.datetime.now(UTC).year)
    parser.add_argument('--start', type=dt.date.fromisoformat, help='inclusive UTC date (YYYY-MM-DD)')
    parser.add_argument('--end', type=dt.date.fromisoformat, help='inclusive UTC date (YYYY-MM-DD)')
    parser.add_argument('--source', choices=['both', *trace.SOURCES], default='both')
    parser.add_argument('--active-source', choices=trace.SOURCES, help='host agent (excludes its newest transcript)')
    parser.add_argument('--exclude', action='append', default=[], help='session ID or distinctive fragment to omit')
    parser.add_argument('--limit', type=int, default=24, help='at most this many Raven requests (1–50)')
    parser.add_argument('--out-dir', type=Path, help='new private output directory (default: a temporary directory)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--preview', action='store_true', help='show exact outgoing scope without sending anything')
    mode.add_argument('--approve', metavar='TOKEN', help='approve the upload shown by --preview')
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 50 or not 1 <= args.year <= 9999:
        parser.error('use a limit from 1 to 50 and a year from 1 to 9999')
    start = args.start or dt.date(args.year, 1, 1)
    end = args.end or dt.date(args.year, 12, 31)
    if start > end:
        parser.error('--start must be on or before --end')
    if args.out_dir and os.path.lexists(args.out_dir):
        parser.error('--out-dir must not already exist')

    sources = {name: spec for name, spec in trace.SOURCES.items() if args.source in ('both', name)}
    questions = json.loads((SKILL / 'questions' / 'wrapped.json').read_text(encoding='utf-8'))
    trace.validate_questions(questions)
    sessions, days, skipped = scan(sources, start, end, args.active_source, args.exclude)
    sample = prepare(sources, sessions, questions, start, end, args.limit, skipped)
    print(f'{start} to {end} UTC · {len(sessions)} eligible sessions · {len(days)} active days')
    if skipped:
        print('Skipped during discovery/sampling: ' + ', '.join(f'{n} {reason}' for reason, n in skipped.items()))
    if not sample:
        sys.exit('No eligible sessions to send to Raven. Check the date range and transcript access.')
    print(f'Upload to OpenRouter and LangChain raven-1 (US): {len(sample)} sessions, '
          f'{sum(s["size"] for s in sample):,} bytes across {len(sample)} requests.')
    for item in sample:
        print(f'  {item["day"]} · {item["source"]} · {item["project"]!r} · {item["id"]!r}')
    print('Prompts, code/file contents, and tool output may be included. Common secrets are '
          'redacted, but other sensitive content can remain. Reasoning blocks are excluded.')
    token = approval_token(sample)
    if args.preview:
        print(f'Approval token: {token}')
        return
    if args.approve != token:
        if args.approve is not None:
            sys.exit('The upload differs from the approved preview. Run --preview and approve the new scope.')
        if not sys.stdin.isatty() or input('Send these transcripts? [y/N] ').strip().lower() != 'y':
            sys.exit('Nothing uploaded. Use --preview first for non-interactive runs.')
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
    print(f'Raven reviewed {len(results)}/{len(sample)} sampled sessions. Reports: {out.resolve()}')


if __name__ == '__main__':
    main()
