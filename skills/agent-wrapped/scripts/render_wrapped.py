"""Render a private evidence report and a separate aggregate-only share card."""
from base64 import b64encode
from collections import Counter
from hashlib import sha256
from html import escape
import json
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


TOOL_BLOCKS = {'tool_use', 'tool_result', 'custom_tool_call', 'custom_tool_call_output'}
WORDS = re.compile(r'[^\W\d_]+', re.UNICODE)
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
            if not isinstance(quote, str) or not isinstance(line, int) or line in seen:
                continue
            text = ' '.join(quote.split())
            words = WORDS.findall(text)
            if (len(text) < 24 or len(words) < 5 or '\ufffd' in text
                    or where.get('block') in TOOL_BLOCKS
                    or re.match(r'(?i)(?:```|\{\s*["}]|\[\s*[{"\]0-9-]|\[skill instructions injected\])', text)):
                continue
            seen.add(line)
            yield where


def representative(entries):
    return max(entries, key=lambda entry: min(len(WORDS.findall(entry[1]['quote'])), 35))


def categories(results, question, labels):
    ranked = {}
    for session, answers in results:
        answer = answers.get(question, {})
        selected = answer.get('choice')
        if isinstance(selected, str) and selected in labels:
            quotes = list(evidence(answer))
            if question == 'lesson':
                quotes = [where for where in quotes if where.get('role') == 'user']
            if quotes:
                ranked.setdefault(selected, []).append(representative((session, quote) for quote in quotes))
    return sorted(ranked.items(), key=lambda item: (-len(item[1]), item[0]))


def trace_text(item):
    parts = []
    for block in item.get('content', [item]):
        kind = block.get('type')
        if kind in ('tool_use', 'custom_tool_call'):
            label = f'Tool call: {block.get("name") or "Unknown tool"}'
            value = block.get('input', '')
        elif kind in ('tool_result', 'custom_tool_call_output'):
            label = 'Tool result'
            value = block.get('content', block.get('output', ''))
        else:
            if block.get('text'):
                parts.append(block['text'])
            continue
        parts.append(label + '\n' + (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)))
    text = '\n\n'.join(parts)
    return text[:3000] + '\n[Entry truncated]' if len(text) > 3000 else text


def trace_dialog(session, where):
    state = session['state']
    cited = where['message']
    if not 0 <= cited < len(state):
        return ''
    start, stop = max(0, cited - 4), min(len(state), cited + 5)
    rows = []
    for i in range(start, stop):
        item = state[i]
        role = {'user': 'You', 'assistant': 'Agent'}.get(item.get('role'), 'Tool')
        if item.get('content') and all(block.get('type') == 'tool_result' for block in item['content']):
            role = 'Tool'
        stamp = session['meta'][i].get('timestamp')
        meta = f'{role} · Entry {i + 1}' + (f' · {stamp}' if stamp else '')
        flag = ' <strong>Cited entry</strong>' if i == cited else ''
        rows.append(f'<div class="trace-entry"{" data-cited" if flag else ""}>'
                    f'<p><b>{escape(meta)}</b>{flag}</p><div class="trace-text">{escape(trace_text(item))}</div></div>')
    source = SOURCES[session['source']]
    return ('<button type="button" class="trace-button" data-view-trace aria-haspopup="dialog">View trace</button>'
            '<dialog class="trace-dialog" aria-label="Trace context">'
            '<div class="trace-heading"><div><h2>Trace context</h2>'
            f'<small>{source} · Entries {start + 1}–{stop} of {len(state)}</small></div>'
            '<form method="dialog"><button type="submit" class="trace-button" autofocus>Close</button></form></div>'
            '<div class="trace-scroll" tabindex="0" role="region" aria-label="Trace entries">' + ''.join(rows) + '</div></dialog>')


def excerpts(entries):
    markup = []
    for session, where in entries:
        quote = ' '.join(where['quote'].split())
        if len(quote) > 400:
            quote = (quote[:401].rsplit(' ', 1)[0] or quote[:400])[:400] + '…'
        markup.append(f'<figure><blockquote>{inline_markdown(quote)}</blockquote>'
                      f'<figcaption>{trace_dialog(session, where)}</figcaption></figure>')
    return ''.join(markup)


def card(title, content):
    return f'<section data-slide><h2>{title}</h2>{content}</section>'


def stats(sessions, days):
    split = Counter(session['source'] for session in sessions)
    values = [('Active days', len(days))]
    values.extend((f'{label} sessions in scope', split[source]) for source, label in SOURCES.items())
    return '<dl class="stats">' + ''.join(
        f'<div><dt>{label}</dt><dd>{value:,}</dd></div>' for label, value in values) + '</dl>'


def archetype(key, detail=None):
    name, icon, description = ARCHETYPES[key]
    caption = f'<small>{detail}</small>' if detail else ''
    return (f'<div class="archetype"><span class="mark" aria-hidden="true">{icon}</span>'
            f'<div><strong>{name}</strong><p>{description}</p>{caption}</div></div>')


def percent(count, total):
    return '&lt;1%' if 0 < count * 100 < total else f'{count / total:.0%}'


def mix(ranked, total):
    rows = [(STYLES[key], len(entries)) for key, entries in ranked]
    remaining = total - sum(count for _, count in rows)
    if remaining:
        rows.append(('No clear style', remaining))
    return '<ul class="mix">' + ''.join(
        f'<li><strong>{percent(count, total)}</strong> {label}</li>' for label, count in rows) + '</ul>'


def bars(ranked, total):
    return '<ul class="bars">' + ''.join(
        f'<li><span>{WORK[key]}</span><strong>{len(entries)} / {total}</strong>'
        f'<div class="track" aria-hidden="true"><i style="width:{len(entries) / total:.1%}"></i></div></li>'
        for key, entries in ranked) + '</ul>'


SLIDE_SCRIPT = """(() => {
  const slides = Array.from(document.querySelectorAll('[data-slide]'));
  const nav = document.querySelector('.slide-nav');
  const previous = nav.querySelector('[data-prev]');
  const next = nav.querySelector('[data-next]');
  const count = nav.querySelector('[role="status"]');
  let index = 0;
  function show(number) {
    if (number < 0 || number >= slides.length) return;
    index = number;
    slides.forEach((slide, i) => { slide.hidden = i !== index; });
    previous.setAttribute('aria-disabled', String(index === 0));
    next.setAttribute('aria-disabled', String(index === slides.length - 1));
    const title = slides[index].querySelector('h1, h2').textContent;
    count.textContent = `Slide ${index + 1} of ${slides.length}`;
    const name = document.createElement('span');
    name.className = 'visually-hidden';
    name.textContent = `: ${title}`;
    count.append(name);
  }
  previous.addEventListener('click', () => show(index - 1));
  next.addEventListener('click', () => show(index + 1));
  for (const button of document.querySelectorAll('[data-view-trace]')) {
    const dialog = button.nextElementSibling;
    const entries = dialog.querySelector('.trace-scroll');
    const cited = entries.querySelector('[data-cited]');
    button.addEventListener('click', () => {
      dialog.showModal();
      entries.scrollTop += cited.getBoundingClientRect().top - entries.getBoundingClientRect().top;
    });
    dialog.addEventListener('close', () => button.focus({preventScroll: true}));
  }
  document.addEventListener('keydown', event => {
    if (document.querySelector('.trace-dialog[open]')) return;
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    if (window.getSelection()?.type === 'Range') return;
    if (slides[index].contains(document.activeElement)) next.focus();
    event.preventDefault();
    show(index + (event.key === 'ArrowLeft' ? -1 : 1));
    window.scrollTo(0, 0);
  });
  show(0);
  nav.hidden = false;
})();"""
SLIDE_CSP = b64encode(sha256(SLIDE_SCRIPT.encode()).digest()).decode()
SLIDE_NAV = """<nav class="slide-nav" aria-label="Slideshow" hidden>
<p role="status" aria-atomic="true"></p>
<div><button type="button" data-prev>Previous</button><button type="button" data-next>Next</button></div>
</nav>"""


def page(period, coverage, headline_stats, body, share=False):
    palette = ('--surface:#111521;--panel:#1b2030;--border:#282e42;--ink:#f5f8fb;'
               '--muted:#e2e8f0;--tint:#0c336a;--tint-border:#0c336a;--accent:#5fbef8;')
    script_policy = '' if share else f"; script-src 'sha256-{SLIDE_CSP}'"
    nav = '' if share else SLIDE_NAV
    script = '' if share else f'<script>{SLIDE_SCRIPT}</script>'
    layout = 'share' if share else 'slideshow'
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'{script_policy}">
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
.figures {{display:grid;gap:16px}}
figure {{display:grid;gap:4px;border-inline-start:2px solid var(--tint-border);padding-inline-start:12px}}
blockquote, li {{overflow-wrap:anywhere}}
ul {{padding-inline-start:24px}}
.trace-button {{min-height:44px;padding:0 12px;border:1px solid var(--tint-border);border-radius:var(--radius-lg);
background:var(--panel);color:var(--accent);font:inherit;font-size:.875rem;font-weight:600;cursor:pointer}}
.trace-button:hover {{background:var(--tint)}}
.trace-button:focus-visible,.trace-scroll:focus-visible {{outline:2px solid var(--accent);outline-offset:2px}}
.trace-dialog {{width:min(42rem,calc(100% - 32px));max-height:min(42rem,calc(100% - 32px));padding:16px;
border:1px solid var(--border);border-radius:var(--radius-lg);background:var(--surface);color:var(--ink);overflow:hidden}}
.trace-dialog[open] {{display:flex;flex-direction:column;gap:12px}}
.trace-dialog::backdrop {{background:rgb(0 0 0 / .55)}}
.trace-heading {{display:flex;justify-content:space-between;align-items:start;gap:12px}}
.slideshow .trace-heading h2 {{font-size:1.25rem;line-height:1.5}}
.trace-scroll {{display:grid;gap:8px;overflow:auto;min-height:0;overscroll-behavior:contain}}
.trace-entry {{min-width:0;padding:12px;border:1px solid var(--border);border-radius:var(--radius-lg);background:var(--panel)}}
.trace-entry[data-cited] {{border-color:var(--accent);background:var(--tint)}}
.trace-entry p {{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 8px;font-size:.75rem;color:var(--muted)}}
.trace-entry strong {{color:var(--accent)}}
.trace-text {{white-space:pre-wrap;overflow-wrap:anywhere;margin-top:4px;font-size:.875rem}}
.archetype {{display:flex;align-items:flex-start;gap:12px}}
.archetype strong {{font-size:1.25rem;line-height:1.2}}
.archetype p {{color:var(--muted)}}
.mark {{display:grid;place-items:center;flex:none;width:40px;height:40px;font-size:1.5rem;
background:var(--tint);color:var(--accent);border:1px solid var(--tint-border);border-radius:var(--radius-lg)}}
.stats {{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;font-variant-numeric:tabular-nums}}
.stats div {{display:flex;flex-direction:column-reverse;justify-content:flex-end}}
.stats dd {{font-size:clamp(1.5rem,5vw,2.5rem);line-height:1.2;font-weight:650}}
.stats dt {{font-size:.875rem;color:var(--muted)}}
.bars {{display:grid;gap:12px;list-style:none;padding:0}}
.bars li {{display:grid;grid-template-columns:1fr auto;gap:4px 8px}}
.track {{grid-column:1/-1;height:4px;background:var(--border);border-radius:8px;overflow:hidden}}
.track i {{display:block;height:100%;background:var(--accent)}}
.mix {{display:flex;flex-wrap:wrap;gap:4px 8px;list-style:none;padding:0}}
.mix li {{border:1px solid var(--border);border-radius:9999px;background:var(--panel);padding:2px 8px;font-size:.8125rem}}
.mix strong {{font-variant-numeric:tabular-nums}}
.coverage {{font-size:.875rem;color:var(--muted)}}
[hidden] {{display:none!important}}
.slideshow {{max-width:64rem;grid-template-columns:minmax(0,1fr);gap:16px}}
.slide-nav {{display:flex;justify-content:space-between;align-items:center;gap:12px;
font-size:.875rem;color:var(--muted);font-variant-numeric:tabular-nums}}
.slide-nav div {{display:flex;gap:8px}}
.slide-nav button {{min-height:44px;padding:0 16px;border:1px solid var(--border);border-radius:var(--radius-lg);
background:var(--panel);color:var(--ink);font:inherit;font-weight:600;cursor:pointer}}
.slide-nav button:not([aria-disabled="true"]):hover {{background:var(--tint);border-color:var(--tint-border)}}
.slide-nav button[aria-disabled="true"] {{color:var(--muted);opacity:.6;cursor:default}}
.slide-nav button:focus-visible {{outline:2px solid var(--accent);outline-offset:2px}}
.visually-hidden {{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}}
.slideshow [data-slide] {{min-height:min(26rem,65vh);padding:clamp(20px,5vw,48px);gap:20px}}
.slideshow header {{align-content:center}}
.slideshow header .stats {{margin-top:12px}}
.slideshow section h2 {{font-size:clamp(1.65rem,5vw,3rem);line-height:1.15;letter-spacing:-.035em}}
.slideshow section > ul:not([class]) {{display:grid;gap:12px}}
.slideshow section > .archetype + figure {{margin-top:-8px}}
.share {{max-width:42rem;padding:16px;grid-template-columns:minmax(0,1fr)}}
.share header {{width:100%;aspect-ratio:1;align-content:space-between;gap:16px}}
.share h1 {{font-size:clamp(2rem,6vw,3.5rem)}}
.share .archetype strong {{font-size:clamp(1.25rem,4vw,2rem);letter-spacing:-.03em}}
.share .archetype .mark {{background:var(--panel);border-color:var(--border)}}
.share h2 {{font-size:1rem}}
.share .bars {{gap:6px}}
.share .bars li {{max-width:none}}
.share .track {{background:var(--panel)}}
.recap {{display:grid;gap:8px}}
.share .fun-stat {{border-block-start:1px solid var(--accent);padding-top:8px}}
@media (max-width:30rem) {{
.stats {{grid-template-columns:repeat(2,minmax(0,1fr))}}
.share header {{gap:12px;padding:16px}}
.share header > div:first-child > p {{font-size:.625rem}}
.share .archetype p, .share .bars, .share .fun-stat, .share .coverage {{font-size:.8125rem}}
}}
</style></head><body><main class="{layout}">
{nav}<header{'' if share else ' data-slide'}><div><p>Raven-1 · {period}</p><h1>Agent Wrapped</h1></div>
<p class="coverage">{coverage}</p>{body if share else headline_stats}</header>
{'' if share else body}</main>{script}</body></html>'''


def render(out, sessions, days, sample, results):
    private = []
    delegation = categories(results, 'delegation', STYLES)
    work = categories(results, 'work', WORK)[:3]
    if work:
        private.append(card('What You Worked On', bars(work, len(results)) +
                            '<small>Sessions with evidence for each goal, out of those Raven reviewed.</small>' +
                            '<div class="figures">' + excerpts([representative(entries) for _, entries in work]) + '</div>'))
    if delegation:
        private.append(card('How You Delegate', mix(delegation, len(results)) + ''.join(
            archetype(key, f'{len(entries)} of {len(results)} reviewed sessions') + excerpts([representative(entries)])
            for key, entries in delegation)))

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

    projects = {}
    for session, answers in results:
        projects.setdefault(session['project'], []).append((session, answers))
    project_rows = []
    for project, rows in sorted(projects.items(), key=lambda entry: (-len(entry[1]), entry[0]))[:3]:
        ranked = categories(rows, 'work', WORK)
        detail = (f' · {WORK[ranked[0][0]]} in {len(ranked[0][1])} of those sessions' if ranked else '')
        project_rows.append(f'<li><strong>{escape(project)}</strong> · {len(rows):,} reviewed{detail}</li>')
    if project_rows:
        private.append(card('Where You Spent Time', '<ul>' + ''.join(project_rows) + '</ul>'))

    period = f'{min(days)} to {max(days)} UTC' if min(days) != max(days) else f'{min(days)} UTC'
    coverage = f'{len(sample):,} selected of {len(sessions):,} sessions in scope · {len(results):,} reviewed'
    note = '<small>Findings describe the reviewed sessions. Slides without enough evidence are omitted.</small>'
    body = (''.join(private) or card('No Supported Findings', '<p>No findings had enough transcript evidence.</p>')) + note
    personality = '<p>No single collaboration style stood out.</p>'
    if delegation and len(delegation[0][1]) >= 2:
        key, entries = delegation[0]
        if len(delegation) == 1 or len(entries) > len(delegation[1][1]):
            personality = archetype(key)
    share = '<div class="recap"><h2>Your collaboration mix</h2>' + personality + mix(delegation, len(results)) + '</div>'
    if work:
        share += '<div class="recap"><h2>What brought you back</h2>' + bars(work, len(results)) + '<small>Out of all reviewed sessions</small></div>'
    busiest = Counter(session['day'] for session in sessions).most_common(1)[0][1]
    share += (f'<p class="fun-stat"><strong>Busiest day:</strong> {busiest:,} '
              f'{"session" if busiest == 1 else "sessions"} started</p>')
    headline = stats(sessions, days)
    for name, contents in [
        ('wrapped.html', page(period, coverage, headline, body)),
        ('wrapped-share.html', page(period, coverage, headline, share, share=True)),
    ]:
        with os.fdopen(os.open(out / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                       'w', encoding='utf-8') as file:
            file.write(contents)
