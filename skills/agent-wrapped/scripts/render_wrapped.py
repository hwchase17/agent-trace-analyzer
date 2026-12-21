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
WORK_INFO = {
    'build': ('🛠', 'Add a capability, integration, or other deliverable.', '#38bdf8'),
    'debug': ('🐛', 'Diagnose or fix something that was broken.', '#fb7185'),
    'refine': ('✨', 'Improve, simplify, or refactor something that already works.', '#a78bfa'),
    'verify': ('🔍', 'Review, test, or validate work that already exists.', '#34d399'),
    'explore': ('🧭', 'Learn, brainstorm, or investigate, with no change requested.', '#fbbf24'),
    'ship': ('🚀', 'Release, deploy, or otherwise deliver finished work.', '#f472b6'),
}
STYLE_COLORS = {'handoff': '#fb7185', 'pair': '#38bdf8', 'blueprint': '#a78bfa', 'sounding_board': '#fbbf24'}
LESSON_ICONS = {'verify': '✅', 'scope': '🎯', 'approval': '🛑', 'conventions': '📐', 'brevity': '✂️'}
MOMENTS = {
    'clean_win': dict(
        title='Cleanest Win', icon='🏆', color='#34d399', kicker='Win',
        lead='The session where the agent got it done, then proved it, with almost no steering from you.',
        labels=['The work', 'The check', 'The confirmation']),
    'comeback': dict(
        title='Best Comeback', icon='🔥', color='#fb923c', kicker='Comeback',
        lead='The session that went sideways, then got fixed and proved fixed.',
        labels=['The setback', 'The proof it worked', 'The recovery']),
    'rabbit_hole': dict(
        title='Biggest Rabbit Hole', icon='🕳️', color='#a78bfa', kicker='Rabbit hole',
        lead='The session that kept circling: dead ends, resets, and sometimes a nudge to get out.',
        labels=['Dead end', 'Another dead end', 'The reset']),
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


def clip(text, limit):
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + ' …'


def tool_input(value):
    if isinstance(value, dict):
        if isinstance(value.get('command'), str):
            note = f'# {value["description"]}\n' if isinstance(value.get('description'), str) else ''
            return note + value['command']
        return '\n'.join(f'{key}: {item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)}'
                         for key, item in value.items())
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def collapsed(label, body, tool=False):
    body = clip(body, 1600) or '(no output)'
    first = escape(clip(body.splitlines()[0], 90))
    return (f'<details class="tcall{" tres" if tool else ""}"><summary><span>{escape(label)}</span><em>{first}</em></summary>'
            f'<pre>{escape(body)}</pre></details>')


def trace_entry(item, number, stamp, cited):
    role = item.get('role')
    blocks = item.get('content', [item])
    only_results = bool(blocks) and all(isinstance(b, dict) and b.get('type') in ('tool_result', 'custom_tool_call_output')
                                        for b in blocks)
    kind = 'tool' if only_results or role not in ('user', 'assistant') else ('user' if role == 'user' else 'agent')
    name, avatar = {'user': ('You', 'You'), 'agent': ('Agent', '✦'), 'tool': ('Tool output', '⚙')}[kind]
    chunks = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        type_ = block.get('type')
        if type_ in ('tool_use', 'custom_tool_call'):
            chunks.append(collapsed(block.get('name') or 'Tool', tool_input(block.get('input', ''))))
        elif type_ in ('tool_result', 'custom_tool_call_output'):
            value = block.get('content', block.get('output', ''))
            chunks.append(collapsed('Result', value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), True))
        elif block.get('text'):
            text = block['text'].strip()
            if text.startswith('[skill instructions injected'):
                chunks.append(collapsed('Injected', text))
            else:
                chunks.append(f'<div class="say">{escape(clip(text, 2400))}</div>')
    badge = '<b class="cite-badge">★ Cited by Raven</b>' if cited else ''
    clock = f'<time>{escape(stamp[11:16])}</time>' if stamp and len(stamp) >= 16 else ''
    return (f'<div class="te te-{kind}"{" data-cited" if cited else ""}><span class="av">{avatar}</span>'
            f'<div class="tb"><p class="th"><strong>{name}</strong>{clock}<span>#{number}</span>{badge}</p>{"".join(chunks)}</div></div>')


TRACE_STORE = {}
TRACE_STEP = 20


def trace_store_id(session):
    key = id(session)
    if key not in TRACE_STORE:
        TRACE_STORE[key] = (len(TRACE_STORE), session)
    return TRACE_STORE[key][0]


def trace_data():
    blocks = []
    for number, session in sorted(TRACE_STORE.values(), key=lambda item: item[0]):
        entries = [trace_entry(item, i + 1, session['meta'][i].get('timestamp') or '', False)
                   for i, item in enumerate(session['state'])]
        data = json.dumps(entries, ensure_ascii=False).replace('<', '\\u003c').replace('&', '\\u0026')
        blocks.append(f'<script type="application/json" id="trace-data-{number}">{data}</script>')
    return ''.join(blocks)


def gap_label(direction, hidden):
    if not hidden:
        return 'Start of session' if direction == 'up' else 'End of session'
    arrow = '↑' if direction == 'up' else '↓'
    word = 'earlier' if direction == 'up' else 'later'
    return f'{arrow} Show {min(hidden, TRACE_STEP)} {word} entries ({hidden} not shown)'


def trace_dialog(session, where):
    state = session['state']
    cited = where['message']
    if not 0 <= cited < len(state):
        return ''
    total = len(state)
    start, stop = max(0, cited - 4), min(len(state), cited + 5)
    rows = []
    for i in range(start, stop):
        rows.append(trace_entry(state[i], i + 1, session['meta'][i].get('timestamp') or '', i == cited))
    number = trace_store_id(session)
    before = (f'<button type="button" class="gap" data-more="up">{gap_label("up", start)}</button>' if start
              else '<div class="gap" data-more="up">Start of session</div>')
    after = (f'<button type="button" class="gap" data-more="down">{gap_label("down", total - stop)}</button>' if stop < total
             else '<div class="gap" data-more="down">End of session</div>')
    left, width = start / total * 100, max((stop - start) / total * 100, 2)
    source = SOURCES[session['source']]
    return ('<button type="button" class="trace-button" data-view-trace aria-haspopup="dialog">View trace</button>'
            f'<dialog class="trace-dialog" aria-label="Trace context" data-trace="{number}" data-start="{start}" data-stop="{stop}" data-total="{total}">'
            '<div class="trace-heading"><div><h2>Session trace</h2>'
            f'<small data-range data-source="{source}">{source} · excerpt, entries {start + 1}–{stop} of {total}</small></div>'
            '<form method="dialog"><button type="submit" class="trace-button" autofocus>Close</button></form></div>'
            f'<div class="minimap" aria-hidden="true"><i data-mini style="left:{left:.1f}%;width:{width:.1f}%"></i></div>'
            '<p class="mini-l"><span>Start</span><span>Where this excerpt sits in the full session</span><span>End</span></p>'
            f'<div class="trace-scroll" tabindex="0" role="region" aria-label="Trace entries">'
            f'{before}{"".join(rows)}{after}</div></dialog>')


def quote_card(entry, label=None, role=True):
    session, where = entry
    quote = ' '.join(where['quote'].split())
    if len(quote) > 400:
        quote = (quote[:401].rsplit(' ', 1)[0] or quote[:400])[:400] + '…'
    chip = ''
    if role:
        chip = f'<span class="chip">{"You" if where.get("role") == "user" else "Agent"}</span>'
    tag = f'<span class="lab">{escape(label)}</span>' if label else ''
    return (f'<figure class="q">{tag}<blockquote>{inline_markdown(quote)}</blockquote>'
            f'<figcaption>{chip}{trace_dialog(session, where)}</figcaption></figure>')


def project_name(name):
    name = re.sub(r'^-(?:Users|home)-[^-]+-', '', name)
    name = re.sub(r'^(?:Desktop|Documents|code|src|projects|Developer)-', '', name)
    return name.lstrip('-') or name


def first_request(session):
    for item in session['state']:
        if item.get('role') != 'user':
            continue
        for block in item.get('content', []):
            raw = block.get('text') or '' if isinstance(block, dict) else ''
            text = ' '.join(re.sub(r'<[^>]+>', ' ', raw).split())
            if len(WORDS.findall(text)) >= 4 and not raw.lstrip().startswith(('<command-', '<local-command', '[skill instructions injected')):
                return clip(text, 220)
    return ''


def setup_box(session):
    request = first_request(session)
    where = f'{session["day"]:%b} {session["day"].day} · {escape(project_name(session["project"]))}'
    ask = f'<p>You started with: “{inline_markdown(request)}”</p>' if request else ''
    return (f'<div class="setup"><b>The setup</b><p class="where-s">{where} · {len(session["state"]):,} entries</p>{ask}</div>')


def slide(cls, color, kicker, title, lead, body):
    return (f'<section data-slide class="{cls}" style="--a:{color}"><p class="kicker">{kicker}</p><h2>{title}</h2>'
            f'<p class="lead">{lead}</p>{body}</section>')


def percent(count, total):
    return '&lt;1%' if 0 < count * 100 < total else f'{count / total:.0%}'


def mix(ranked, total, colors=True):
    rows = [(STYLES[key], len(entries), STYLE_COLORS[key]) for key, entries in ranked]
    remaining = total - sum(count for _, count, _ in rows)
    if remaining:
        rows.append(('No clear style', remaining, '#475569'))
    stack = ''.join(f'<i style="flex:{max(count / total * 100, 1):.1f};background:{color}"></i>' for _, count, color in rows)
    legend = ''.join(f'<li><b style="background:{color}"></b><strong>{percent(count, total)}</strong> {label}</li>'
                     for label, count, color in rows)
    return f'<div class="stack">{stack}</div><ul class="legend">{legend}</ul>'


def archetype(key, detail=None):
    name, icon, description = ARCHETYPES[key]
    caption = f'<small>{detail}</small>' if detail else ''
    return (f'<div class="archetype"><span class="mark" aria-hidden="true">{icon}</span>'
            f'<div><strong>{name}</strong><p>{description}</p>{caption}</div></div>')


def bars(ranked, total):
    return '<ul class="bars">' + ''.join(
        f'<li><span>{WORK[key]}</span><strong>{len(entries)} / {total}</strong>'
        f'<div class="track" aria-hidden="true"><i style="width:{len(entries) / total:.1%}"></i></div></li>'
        for key, entries in ranked) + '</ul>'


def stats(sessions, days):
    split = Counter(session['source'] for session in sessions)
    values = [('Active days', len(days))]
    values.extend((f'{label} sessions', split[source]) for source, label in SOURCES.items() if split[source])
    return '<dl class="tiles">' + ''.join(f'<div><dd>{value:,}</dd><dt>{label}</dt></div>' for label, value in values) + '</dl>'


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
  const STEP = 20;
  for (const button of document.querySelectorAll('[data-view-trace]')) {
    const dialog = button.nextElementSibling;
    const entries = dialog.querySelector('.trace-scroll');
    const cited = entries.querySelector('[data-cited]');
    const range = dialog.querySelector('[data-range]');
    const mini = dialog.querySelector('[data-mini]');
    const total = Number(dialog.dataset.total);
    let entriesData = null;
    const label = (dir, hidden) => hidden
      ? `${dir === 'up' ? '↑' : '↓'} Show ${Math.min(hidden, STEP)} ${dir === 'up' ? 'earlier' : 'later'} entries (${hidden} not shown)`
      : (dir === 'up' ? 'Start of session' : 'End of session');
    const refresh = () => {
      const start = Number(dialog.dataset.start), stop = Number(dialog.dataset.stop);
      range.textContent = `${range.dataset.source} · excerpt, entries ${start + 1}–${stop} of ${total}`;
      mini.style.left = `${start / total * 100}%`;
      mini.style.width = `${Math.max((stop - start) / total * 100, 2)}%`;
      for (const [dir, hidden] of [['up', start], ['down', total - stop]]) {
        const gap = entries.querySelector(`[data-more="${dir}"]`);
        gap.textContent = label(dir, hidden);
        if (!hidden && gap.tagName === 'BUTTON') {
          const done = document.createElement('div');
          done.className = 'gap';
          done.dataset.more = dir;
          done.textContent = gap.textContent;
          gap.replaceWith(done);
        }
      }
    };
    entries.addEventListener('click', event => {
      const gap = event.target.closest('button[data-more]');
      if (!gap) return;
      entriesData = entriesData || JSON.parse(document.getElementById('trace-data-' + dialog.dataset.trace).textContent);
      let start = Number(dialog.dataset.start), stop = Number(dialog.dataset.stop);
      if (gap.dataset.more === 'up') {
        const from = Math.max(0, start - STEP);
        const before = entries.scrollHeight;
        gap.insertAdjacentHTML('afterend', entriesData.slice(from, start).join(''));
        dialog.dataset.start = from;
        refresh();
        entries.scrollTop += entries.scrollHeight - before;
      } else {
        const to = Math.min(total, stop + STEP);
        gap.insertAdjacentHTML('beforebegin', entriesData.slice(stop, to).join(''));
        dialog.dataset.stop = to;
        refresh();
      }
    });
    button.addEventListener('click', () => {
      dialog.showModal();
      entries.scrollTop += cited.getBoundingClientRect().top - entries.getBoundingClientRect().top - 150;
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

CSS = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'wrapped.css'), encoding='utf-8').read()


def page(period, coverage, headline_stats, body, share=False):
    script_policy = '' if share else f"; script-src 'sha256-{SLIDE_CSP}'"
    nav = '' if share else SLIDE_NAV
    script = '' if share else f'{trace_data()}<script>{SLIDE_SCRIPT}</script>'
    layout = 'share' if share else 'slideshow'
    if share:
        top = (f'<header class="hero"><div><p class="kicker">Raven-1 · {period}</p><h1>Agent <em>Wrapped</em></h1></div>'
               f'<p class="coverage">{coverage}</p>{body}</header>')
    else:
        top = (f'<header data-slide class="hero"><p class="kicker">Raven-1 · {period}</p><h1>Agent <em>Wrapped</em></h1>'
               f'<p class="lead">Every session, read by Raven. Here is how you really work with your agents.</p>'
               f'{headline_stats}</header>{body}')
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'{script_policy}">
<title>Agent Wrapped</title><style>{CSS}</style></head><body><main class="{layout}">
{nav}{top}</main>{script}</body></html>'''


def render(out, sessions, days, sample, results):
    private = []
    total = len(results)
    work = categories(results, 'work', WORK)[:3]
    if work:
        cards = ''
        for key, entries in work:
            icon, description, color = WORK_INFO[key]
            pct = max(round(len(entries) / total * 100), 1)
            cards += (f'<article class="goal" style="--c:{color}"><div class="goal-top"><span class="icon">{icon}</span>'
                      f'<span class="big">{pct}<small>%</small></span></div><h3>{WORK[key]}</h3>'
                      f'<p class="desc">{description}</p><div class="track"><i style="width:{pct}%"></i></div>'
                      f'<p class="count">{len(entries)} of {total} sessions</p>{quote_card(representative(entries), role=False)}</article>')
        private.append(slide('work', '#7c5cff', 'Your goals', 'What You Worked On',
                             'What you came to the agent for, session by session.', f'<div class="grid3">{cards}</div>'))

    delegation = categories(results, 'delegation', STYLES)
    if delegation:
        cards = ''
        for key, entries in delegation:
            name, icon, description = ARCHETYPES[key]
            cards += (f'<article class="style" style="--c:{STYLE_COLORS[key]}"><div class="style-top">'
                      f'<span class="icon big-icon">{icon}</span><div><h3>{name}</h3>'
                      f'<p class="count">{len(entries)} of {total} sessions</p></div></div><p class="desc">{description}</p>'
                      f'{quote_card(representative(entries), role=False)}</article>')
        private.append(slide('delegate', '#22d3ee', 'Your style', 'How You Delegate',
                             'Do you hand over the keys, steer turn by turn, or think out loud? Raven read how each session was run.',
                             mix(delegation, total) + f'<div class="grid2">{cards}</div>'))

    lessons = [(key, entries) for key, entries in categories(results, 'lesson', LESSONS) if len(entries) >= 2][:3]
    if lessons:
        cards = ''.join(
            f'<article class="rule" style="--c:#f59e0b"><div class="rule-n"><b>{len(entries)}</b><span>sessions</span></div>'
            f'<div class="rule-body"><p class="rule-t">{LESSON_ICONS[key]} {LESSONS[key]}</p>'
            + ''.join(quote_card(entry, 'You said', role=False) for entry in entries[:2]) + '</div></article>'
            for key, entries in lessons)
        snippet = '\n'.join(f'- {LESSONS[key]}' for key, _ in lessons)
        private.append(slide('lesson', '#f59e0b', 'Your rules', 'What You Kept Teaching Your Agent',
                             'You said it again and again. It never stuck. Time to write it down.',
                             f'<div class="rules">{cards}</div><p class="rule-s">Add this to your <code>CLAUDE.md</code> or '
                             f'<code>AGENTS.md</code> and stop repeating yourself.</p><pre class="snippet">{escape(snippet)}</pre>'))

    for key, info in MOMENTS.items():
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
            quotes = quotes[:3]
            labels = info['labels'] if len(quotes) == 3 else [info['labels'][0], info['labels'][-1]]
            steps = ''
            for number, (where, label) in enumerate(zip(quotes, labels), 1):
                if where.get('role') == 'user':
                    label = 'You stepped in' if key == 'rabbit_hole' else 'You asked'
                steps += f'<li><span class="n">{number}</span>{quote_card((session, where), label)}</li>'
            private.append(slide('moment', info['color'], f'{info["icon"]} {info["kicker"]}', info['title'], info['lead'],
                                 setup_box(session) + f'<ol class="steps">{steps}</ol>'))

    reviewed = {source: [(session, answers) for session, answers in results if session['source'] == source]
                for source in SOURCES}
    if all(len(rows) >= 2 for rows in reviewed.values()):
        cards = ''
        for source, rows in reviewed.items():
            lines = ''
            for question, labels, caption in [('work', WORK, 'Goes to it for'), ('delegation', STYLES, 'Your style')]:
                ranked = categories(rows, question, labels)
                if ranked:
                    key, entries = ranked[0]
                    lines += f'<p><small>{caption}</small><strong>{labels[key]}</strong><span>{len(entries)} of {len(rows)} sessions</span></p>'
            cards += f'<article class="style" style="--c:#38bdf8"><h3>{SOURCES[source]}</h3>{lines or "<p>No supported pattern</p>"}</article>'
        private.append(slide('compare', '#38bdf8', 'Side by side', 'What You Reach for Each Agent For',
                             'Describes the reviewed sessions, not a performance ranking.', f'<div class="grid2">{cards}</div>'))

    projects = {}
    for session, answers in results:
        projects.setdefault(session['project'], []).append((session, answers))
    ranked_projects = sorted(projects.items(), key=lambda entry: (-len(entry[1]), entry[0]))[:3]
    if ranked_projects:
        name, rows = ranked_projects[0]
        share_pct = round(len(rows) / total * 100)
        top_work = categories(rows, 'work', WORK)
        detail = f' · {WORK[top_work[0][0]]} in {len(top_work[0][1])} of those sessions' if top_work else ''
        others = ''.join(f'<li><span>{escape(project_name(n))}</span><b>{len(r):,}</b></li>' for n, r in ranked_projects[1:])
        lead = ('Almost all of your reviewed sessions lived in one place.' if share_pct >= 80
                else 'Here is where your reviewed sessions lived.')
        private.append(slide('where', '#f472b6', 'Your home base', 'Where You Spent Time', lead,
                             f'<div class="ring-wrap"><div class="ring" style="--p:{share_pct}"><b>{share_pct}<small>%</small></b></div>'
                             f'<div><p class="ring-name">{escape(project_name(name))}</p>'
                             f'<p class="count">{len(rows):,} sessions{escape(detail)}</p></div></div>'
                             + (f'<ul class="others">{others}</ul>' if others else '')))

    period = f'{min(days)} to {max(days)} UTC' if min(days) != max(days) else f'{min(days)} UTC'
    coverage = f'{len(sample):,} selected of {len(sessions):,} sessions in scope · {len(results):,} reviewed'
    body = ''.join(private) or ('<section data-slide class="where" style="--a:#7c5cff"><h2>No Supported Findings</h2>'
                                '<p class="lead">No findings had enough transcript evidence.</p></section>')
    personality = '<p class="lead">No single collaboration style stood out.</p>'
    if delegation and len(delegation[0][1]) >= 2:
        key, entries = delegation[0]
        if len(delegation) == 1 or len(entries) > len(delegation[1][1]):
            personality = archetype(key)
    share = '<div class="recap"><h2>Your collaboration mix</h2>' + personality + mix(delegation, total) + '</div>'
    if work:
        share += '<div class="recap"><h2>What brought you back</h2>' + bars(work, total) + '<small>Out of all reviewed sessions</small></div>'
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
