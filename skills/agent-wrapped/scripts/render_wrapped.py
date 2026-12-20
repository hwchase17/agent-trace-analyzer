"""Render a private evidence report and a separate aggregate-only share card."""
from collections import Counter
from html import escape
import os

SOURCES = {'claude-code': 'Claude Code', 'codex': 'Codex'}
WORK = {'build': 'Building features', 'debug': 'Debugging problems', 'refine': 'Refining existing work',
        'verify': 'Testing and reviewing', 'explore': 'Exploring ideas', 'ship': 'Shipping changes'}
STYLES = {'handoff': 'The Delegator', 'pair': 'The Pair Programmer', 'blueprint': 'The Architect',
          'sounding_board': 'The Sounding Board'}
LESSONS = {
    'verify': 'Verify the result before claiming it works.',
    'scope': 'Keep edits focused on the requested change.',
    'approval': 'Ask before taking actions that require my approval.',
    'conventions': 'Check and follow the existing project conventions.',
    'brevity': 'Keep updates and summaries concise.',
}
MOMENTS = {
    'clean_win': ('Cleanest Win', 'A result the agent verified with little steering.'),
    'comeback': ('Best Comeback', 'A setback, a change of approach, and a verified recovery.'),
    'rabbit_hole': ('Biggest Rabbit Hole', 'Repeated dead ends or a reset after a failed approach.'),
}


def evidence(answer):
    seen = set()
    for item in answer.get('evidence') or []:
        for where in item.get('where') or []:
            quote = where.get('quote')
            line = where.get('line')
            if isinstance(quote, str) and quote.strip() and isinstance(line, int) and line not in seen:
                seen.add(line)
                yield where


def categories(results, question, labels):
    ranked = {}
    for session, answers in results:
        answer = answers.get(question, {})
        selected = answer.get('choice')
        if isinstance(selected, str) and selected in labels:
            quotes = list(evidence(answer))
            if question == 'lesson':
                quotes = [where for where in quotes if where.get('role') == 'user'
                          and where.get('block') != 'tool_result'
                          and not where['quote'].startswith('[skill instructions injected')]
            if quotes:
                ranked.setdefault(selected, []).append((session, quotes[0]))
    return sorted(ranked.items(), key=lambda item: (-len(item[1]), item[0]))


def excerpts(entries):
    markup = []
    for session, where in entries:
        quote = ' '.join(where['quote'].split())
        quote = quote[:400] + ('…' if len(quote) > 400 else '')
        label = f'{SOURCES[session["source"]]} · {session["project"]} · {session["id"]} · line {where["line"]}'
        stamp = where.get('timestamp')
        if isinstance(stamp, str):
            label += f' · {stamp}'
        markup.append(f'<figure><blockquote>{escape(quote)}</blockquote>'
                      f'<figcaption>{escape(label)}<br>{escape(str(session["path"]))}</figcaption></figure>')
    return ''.join(markup)


def card(title, content):
    return f'<section><h2>{title}</h2>{content}</section>'


def page(title, period, coverage, body):
    palette = ('--surface:#111521;--panel:#1b2030;--border:#282e42;--ink:#f5f8fb;'
               '--muted:#e2e8f0;--tint:#0c336a;--tint-border:#0c336a;--accent:#5fbef8;')
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title}</title><style>
:root {{color-scheme:light;--surface:#fff;--panel:#f5f8fb;--border:#edf2f7;--ink:#0f172a;
--muted:#334155;--tint:#e5f4ff;--tint-border:#5fbef8;--accent:#0d3d77;--radius-lg:8px}}
@media (prefers-color-scheme:dark) {{:root:not([data-theme="light"]) {{color-scheme:dark;{palette}}}}}
:root[data-theme="dark"] {{color-scheme:dark;{palette}}}
* {{box-sizing:border-box}}
body {{margin:0;background:var(--surface);color:var(--ink);
font:1rem/1.5 Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}}
main {{max-width:60rem;margin:auto;padding:clamp(16px,5vw,48px);display:grid;gap:24px}}
header,section {{border:1px solid var(--border);border-radius:var(--radius-lg);padding:16px;
background:var(--panel);display:grid;align-content:start;gap:12px}}
header {{background:var(--tint);border-color:var(--tint-border);padding:clamp(16px,5vw,40px)}}
header p:first-child {{color:var(--accent);font-weight:600;text-transform:uppercase;letter-spacing:.03em}}
h1,h2,p,ul,figure,blockquote {{margin:0}}
h1 {{font-size:clamp(2rem,7vw,4rem);line-height:1.1;letter-spacing:-.04em}}
h2 {{font:600 1.25rem/1.5 Inter,system-ui,sans-serif;letter-spacing:-.01em}}
h1,h2 {{text-wrap:balance}}
p,li,blockquote {{max-width:65ch}}
small,figcaption {{font-size:.75rem;line-height:1.25rem;color:var(--muted);overflow-wrap:anywhere}}
.figures,.grid {{display:grid;gap:16px}}
.grid {{grid-template-columns:repeat(auto-fit,minmax(min(100%,18rem),1fr))}}
figure {{display:grid;gap:4px;border-inline-start:2px solid var(--tint-border);padding-inline-start:12px}}
blockquote {{overflow-wrap:anywhere}}
ul {{padding-inline-start:24px}}
</style></head><body><main>
<header><p>Raven-1 · {period}</p><h1>{title}</h1><p>{coverage}</p></header>
{body}</main></body></html>'''


def render(out, start, end, sessions, days, sample, results):
    private, public = [], []
    for title, question, labels in [('What You Worked On', 'work', WORK), ('How You Delegate', 'delegation', STYLES)]:
        ranked = categories(results, question, labels)[:3]
        if ranked:
            highlights = '<ul>' + ''.join(f'<li>{labels[key]} · {len(entries)} reviewed</li>'
                                           for key, entries in ranked) + '</ul>'
            public.append(card(title, highlights))
            private.append(card(title, highlights + '<div class="figures">' +
                                excerpts([entries[0] for _, entries in ranked]) + '</div>'))

    lessons = [(key, entries) for key, entries in categories(results, 'lesson', LESSONS) if len(entries) >= 2]
    if lessons:
        key, entries = lessons[0]
        private.append(card('What You Kept Teaching Your Agent', f'<p>{LESSONS[key]}</p>'
                            f'<small>Suggested instruction · supported by {len(entries)} reviewed sessions</small>'
                            + '<div class="figures">' + excerpts(entries[:2]) + '</div>'))

    for key, (title, description) in MOMENTS.items():
        candidates = []
        for session, answers in results:
            answer = answers.get(key, {})
            score = answer.get('noul')
            if not isinstance(score, (float, int)) or not 0.7 <= score <= 1:
                continue
            quotes = list(evidence(answer))
            if len(quotes) >= 2:
                candidates.append((score, session, quotes))
        if candidates:
            _, session, quotes = max(candidates, key=lambda row: row[0])
            private.append(card(title, f'<p>{description}</p><div class="figures">' +
                                excerpts([(session, where) for where in sorted(quotes, key=lambda w: w['line'])])
                                + '</div>'))

    split = Counter(session['source'] for session in sessions)
    reviewed = {source: [(session, answers) for session, answers in results if session['source'] == source]
                for source in SOURCES}
    if all(len(rows) >= 2 for rows in reviewed.values()):
        lines = []
        for source, rows in reviewed.items():
            best = []
            for question, labels in [('work', WORK), ('delegation', STYLES)]:
                ranked = categories(rows, question, labels)
                if ranked:
                    key, entries = ranked[0]
                    best.append(f'{labels[key]} ({len(entries)} of {len(rows)})')
            summary = ' · '.join(best) if best else 'No supported pattern'
            lines.append(f'<li>{SOURCES[source]}: {summary}</li>')
        comparison = card('What You Reach for Each Agent For', '<ul>' + ''.join(lines) + '</ul>'
                          '<small>Describes the reviewed sample, not a performance ranking.</small>')
        private.append(comparison)
        public.append(comparison)

    period = f'{start} to {end} UTC'
    breakdown = ' / '.join(f'{count} {SOURCES[source]}' for source, count in sorted(split.items()))
    coverage = (f'{len(sessions)} eligible sessions · {len(days)} active days · {breakdown}<br>'
                f'Raven reviewed {len(results)} of {len(sample)} sampled sessions')
    note = '<small>Findings describe the reviewed sample. Cards without enough evidence are omitted.</small>'
    for name, title, cards, empty in [
        ('wrapped.html', 'Agent Wrapped', private, 'No findings had enough transcript evidence.'),
        ('wrapped-share.html', 'Agent Wrapped', public, 'No aggregate findings had enough transcript evidence.'),
    ]:
        body = '<div class="grid">' + (''.join(cards) or f'<p>{empty}</p>') + '</div>' + note
        with os.fdopen(os.open(out / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                       'w', encoding='utf-8') as file:
            file.write(page(title, period, coverage, body))
