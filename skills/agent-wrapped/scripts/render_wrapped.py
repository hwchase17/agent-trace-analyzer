"""Render a private evidence report and a separate aggregate-only share card."""
from collections import Counter
from html import escape
import os
import re

SOURCES = {'claude-code': 'Claude Code', 'codex': 'Codex'}
WORK = {'build': 'Building features', 'debug': 'Debugging problems', 'refine': 'Refining existing work',
        'verify': 'Testing and reviewing', 'explore': 'Exploring ideas', 'ship': 'Shipping changes'}
ARCHETYPES = {
    'handoff': ('The Delegator', '↗', 'You set the destination and let the agent find the route.'),
    'pair': ('The Pair Programmer', '⇄', 'You trade turns and steer as the work unfolds.'),
    'blueprint': ('The Architect', '◇', 'You draw the blueprint up front, then hand over the build.'),
    'sounding_board': ('The Sounding Board', '◌', 'You pressure-test ideas before picking a direction.'),
}
STYLES = {key: value[0] for key, value in ARCHETYPES.items()}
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


INLINE = re.compile(r'`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*')


def inline_markdown(text):
    parts, pos = [], 0
    for match in INLINE.finditer(text):
        parts.append(escape(text[pos:match.start()]))
        tag = ('code', 'strong', 'em')[match.lastindex - 1]
        parts.append(f'<{tag}>{escape(match[match.lastindex])}</{tag}>')
        pos = match.end()
    return ''.join(parts) + escape(text[pos:])


def evidence(answer):
    seen = set()
    for item in answer.get('evidence') or []:
        for where in item.get('where') or []:
            quote = where.get('quote')
            line = where.get('line')
            if isinstance(quote, str) and quote.strip() and isinstance(line, int) and line not in seen:
                if re.match(r'\s*(?:```|\{\s*["}]|\[\s*[{"\]0-9-])', quote):
                    continue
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
        markup.append(f'<figure><blockquote>{inline_markdown(quote)}</blockquote>'
                      f'<figcaption><details><summary>Source</summary>{escape(label)}<br>{escape(str(session["path"]))}</details></figcaption></figure>')
    return ''.join(markup)


def card(title, content):
    return f'<section><h2>{title}</h2>{content}</section>'


def stats(sessions, days):
    split = Counter(session['source'] for session in sessions)
    values = [('Sessions', len(sessions)), ('Active days', len(days))]
    values.extend((label, split[source]) for source, label in SOURCES.items())
    return '<dl class="stats">' + ''.join(
        f'<div><dt>{label}</dt><dd>{value:,}</dd></div>' for label, value in values) + '</dl>'


def archetype(key, detail):
    name, icon, description = ARCHETYPES[key]
    return (f'<div class="archetype"><span class="mark" aria-hidden="true">{icon}</span>'
            f'<div><strong>{name}</strong><p>{description}</p><small>{detail}</small></div></div>')


def bars(ranked, total):
    return '<ul class="bars">' + ''.join(
        f'<li><span>{WORK[key]}</span><strong>{len(entries)} / {total}</strong>'
        f'<div class="track" aria-hidden="true"><i style="width:{len(entries) / total:.1%}"></i></div></li>'
        for key, entries in ranked) + '</ul>'


def page(period, coverage, headline_stats, body, share=False):
    palette = ('--surface:#111521;--panel:#1b2030;--border:#282e42;--ink:#f5f8fb;'
               '--muted:#e2e8f0;--tint:#0c336a;--tint-border:#0c336a;--accent:#5fbef8;')
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Agent Wrapped</title><style>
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
header > div:first-child > p {{color:var(--accent);font-weight:600;text-transform:uppercase;letter-spacing:.03em}}
h1,h2,p,ul,dl,dd,figure,blockquote {{margin:0}}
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
summary {{cursor:pointer;width:max-content;font-weight:600;color:var(--accent)}}
summary:focus-visible {{outline:2px solid var(--accent);outline-offset:2px}}
.archetype {{display:flex;align-items:flex-start;gap:12px}}
.archetype strong {{font-size:1.25rem;line-height:1.2}}
.archetype p {{color:var(--muted)}}
.mark {{display:grid;place-items:center;flex:none;width:40px;height:40px;font-size:1.5rem;
background:var(--tint);color:var(--accent);border:1px solid var(--tint-border);border-radius:var(--radius-lg)}}
.stats {{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;font-variant-numeric:tabular-nums}}
.stats div {{display:flex;flex-direction:column-reverse;justify-content:flex-end}}
.stats dd {{font-size:clamp(1.5rem,5vw,2.5rem);line-height:1.2;font-weight:650}}
.stats dt {{font-size:.875rem;color:var(--muted)}}
.bars {{display:grid;gap:12px;list-style:none;padding:0}}
.bars li {{display:grid;grid-template-columns:1fr auto;gap:4px 8px}}
.track {{grid-column:1/-1;height:4px;background:var(--border);border-radius:8px;overflow:hidden}}
.track i {{display:block;height:100%;background:var(--accent)}}
.share {{max-width:42rem;padding:16px;grid-template-columns:minmax(0,1fr)}}
.share header {{width:100%;aspect-ratio:1;align-content:space-between;gap:16px}}
.share .archetype {{flex-direction:column}}
.share .archetype strong {{font-size:clamp(1.5rem,5vw,2.5rem);letter-spacing:-.03em}}
.share .mark {{width:48px;height:48px;font-size:2rem}}
@media (max-width:30rem) {{
.stats {{grid-template-columns:repeat(2,minmax(0,1fr))}}
.share header {{gap:8px;padding:12px}}
.share header > div:first-child > p {{font-size:.625rem}}
.share h1 {{font-size:1.75rem}}
.share .archetype {{flex-direction:row;gap:8px}}
.share .archetype strong {{font-size:1.125rem}}
.share .archetype p {{font-size:.8125rem;line-height:1.3}}
.share .mark {{width:28px;height:28px;font-size:1.25rem}}
.share .stats {{gap:4px 12px}}
.share .stats dd {{font-size:1.25rem}}
.share .stats dt {{font-size:.75rem}}
}}
@media (max-width:21rem) {{
.share header {{gap:6px;padding:10px}}
.share small {{line-height:1rem}}
.share .stats dt {{line-height:1.25}}
}}
</style></head><body><main{' class="share"' if share else ''}>
<header><div><p>Raven-1 · {period}</p><h1>Agent Wrapped</h1></div>
{body if share else ''}{headline_stats}<small>{coverage}</small></header>
{'' if share else body}</main></body></html>'''


def render(out, start, end, sessions, days, sample, results):
    private = []
    delegation = categories(results, 'delegation', STYLES)
    work = categories(results, 'work', WORK)[:3]
    if work:
        private.append(card('What You Worked On', bars(work, len(results)) +
                            '<small>Sessions with evidence for each goal, out of those Raven reviewed.</small>' +
                            '<div class="figures">' + excerpts([entries[0] for _, entries in work]) + '</div>'))
    if delegation:
        private.append(card('How You Delegate', ''.join(
            archetype(key, f'{len(entries)} of {len(results)} reviewed sessions') + excerpts(entries[:1])
            for key, entries in delegation[:3])))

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
            quotes = sorted(evidence(answer), key=lambda where: where['line'])
            if len(quotes) >= 2:
                candidates.append((score, session, quotes))
        if candidates:
            _, session, quotes = max(candidates, key=lambda row: row[0])
            private.append(card(title, f'<p>{description}</p><div class="figures">' +
                                excerpts([(session, where) for where in quotes[:3]])
                                + '</div>'))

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
                          '<small>Describes the reviewed sessions, not a performance ranking.</small>')
        private.append(comparison)

    period = f'{start} to {end} UTC'
    coverage = f'Raven reviewed {len(results)} of {len(sample)} selected sessions'
    note = '<small>Findings describe the reviewed sessions. Cards without enough evidence are omitted.</small>'
    body = '<div class="grid">' + (''.join(private) or '<p>No findings had enough transcript evidence.</p>') + '</div>' + note
    share = '<p>Not enough evidence to name a top collaboration style.</p>'
    if delegation:
        key, entries = delegation[0]
        if len(delegation) > 1 and len(entries) == len(delegation[1][1]):
            share = '<p>No single collaboration style led the reviewed sessions.</p>'
        elif len(entries) >= 2:
            share = archetype(key, f'Most common style · {len(entries)} of {len(results)} reviewed sessions')
    headline = stats(sessions, days)
    for name, contents in [
        ('wrapped.html', page(period, coverage, headline, body)),
        ('wrapped-share.html', page(period, coverage, headline, share, share=True)),
    ]:
        with os.fdopen(os.open(out / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                       'w', encoding='utf-8') as file:
            file.write(contents)
