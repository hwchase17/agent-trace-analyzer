import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/agent-wrapped/scripts'))
import wrapped
from render_wrapped import evidence


class WrappedTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.sources = {key: dict(spec, root=self.root / key) for key, spec in wrapped.trace.SOURCES.items()}
        for spec in self.sources.values():
            spec['root'].mkdir()
        sources = patch.object(wrapped.trace, 'SOURCES', self.sources)
        sources.start()
        self.addCleanup(sources.stop)
        self.write('claude-code', 'private-1', '2026-02-02')
        self.write('codex', 'private-2', '2026-02-03')
        self.write('claude-code', 'active', '2026-02-04')
        newest = self.sources['claude-code']['root'] / 'private-project/private-1.jsonl'
        os.utime(newest, (2_000_000_000, 2_000_000_000))
        self.write('codex', 'old', '2025-12-31')

    def write(self, source, name, day, text='Please use this test <script> & private quote to verify version **0.1.1**.'):
        folder = self.sources[source]['root'] / 'private-project'
        folder.mkdir(exist_ok=True)
        stamp = f'{day}T12:00:00Z'
        if source == 'codex':
            path = folder / f'rollout-{day}T12-00-00-{name}.jsonl'
            rows = [{'type': 'session_meta', 'payload': {'id': name, 'cwd': '/private-project'}},
                    {'type': 'response_item', 'timestamp': stamp, 'payload': {
                        'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': text}]}}]
        else:
            path = folder / f'{name}.jsonl'
            rows = [{'type': 'user', 'timestamp': stamp, 'message': {'role': 'user', 'content': text}}]
        path.write_text('\n'.join(map(json.dumps, rows)))
        return path

    def invoke(self, *args, current='active'):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            session_flag = ['--current-session', current] if current is not None else []
            wrapped.main(['--year', '2026', '--active-source', 'claude-code', *session_flag, *args])
        return output.getvalue()

    def test_preview_is_local_and_shows_scope(self):
        with patch.object(wrapped.trace, 'call_raven') as raven, patch.object(wrapped.webbrowser, 'open') as browser:
            output = self.invoke('--preview')
            browser.assert_not_called()
            self.assertIn('2 eligible sessions', output)
            self.assertIn('Would send to OpenRouter', output)
            self.assertIn('private-1', output)
            self.assertIn('private-2', output)
            self.assertNotIn("'active'", output)
            self.assertNotIn("'old'", output)
            raven.assert_not_called()

    def test_review_all_by_default_and_accept_limit_over_fifty(self):
        for i in range(50):
            self.write('codex', f'session-{i}', '2026-02-05')
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': 'test-key'}), patch.object(
            wrapped.trace, 'call_raven', return_value={'answers': {'work': {'choice': 'build'}}},
        ) as raven:
            for label, flags, expected in [('default', [], 52), ('limited', ['--limit', '51'], 51)]:
                with self.subTest(label=label):
                    output = self.invoke('--no-open', '--out-dir', str(self.root / label), *flags)
                    self.assertIn(f'Raven reviewed {expected}/{expected} selected sessions', output)
                    self.assertEqual(expected, raven.call_count)
                    share = (self.root / label / 'wrapped-share.html').read_text()
                    self.assertIn(f'{expected} selected of 52 sessions in scope · {expected} reviewed', share)
                    self.assertIn('100%</strong> No clear style', share)
                    raven.reset_mock()

    def test_reviews_payload_over_two_megabytes(self):
        self.write('codex', 'large', '2026-02-05', text='A long request. ' * 140_000)
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': 'test-key'}), patch.object(
            wrapped.trace.urllib.request, 'urlopen',
            side_effect=lambda *args, **kwargs: io.StringIO('{"answers":{"work":{"choice":"build"}}}'),
        ) as send:
            output = self.invoke('--no-open', '--out-dir', str(self.root / 'large-report'))
        self.assertIn('Raven reviewed 3/3 selected sessions', output)
        self.assertEqual(3, send.call_count)
        self.assertGreater(max(len(call.args[0].data) for call in send.call_args_list), 2_000_000)

    def test_unidentified_running_session_blocks_upload(self):
        with patch.object(wrapped.trace, 'call_raven') as raven:
            for current in [None, 'act', 'unknown']:
                with self.subTest(current=current), self.assertRaisesRegex(SystemExit, 'Nothing uploaded'):
                    self.invoke(current=current)
            raven.assert_not_called()
            self.assertIn('private-2', self.invoke('--source', 'codex', '--preview', current=None))

    def test_codex_requires_full_unique_rollout_id(self):
        with patch.object(wrapped.trace, 'call_raven') as raven:
            output = self.invoke('--active-source', 'codex', '--preview', current='private-2')
            self.assertNotIn("'private-2'", output)
            self.assertIn('private-1', output)
            with self.assertRaisesRegex(SystemExit, 'Nothing uploaded'):
                self.invoke('--active-source', 'codex', current='2')
            self.write('codex', 'private-2', '2026-02-04')
            with self.assertRaisesRegex(SystemExit, 'Nothing uploaded'):
                self.invoke('--active-source', 'codex', current='private-2')
            raven.assert_not_called()

    def test_project_exclusion(self):
        with self.assertRaisesRegex(SystemExit, 'No eligible sessions'):
            self.invoke('--preview', '--exclude-project', 'private-project')

    def test_raven_required_and_share_contains_only_aggregates(self):
        out = self.root / 'reports'
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': ''}), patch.object(wrapped.trace, 'call_raven') as raven:
            with self.assertRaisesRegex(SystemExit, 'Raven is required'):
                self.invoke('--out-dir', str(out))
            raven.assert_not_called()
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': 'test-key'}), patch.object(
            wrapped.trace, 'call_raven', side_effect=RuntimeError('mock failure'),
        ):
            with self.assertRaisesRegex(SystemExit, 'no usable reviews'):
                self.invoke('--out-dir', str(out))
        self.assertFalse(out.exists())

        codex = next(self.sources['codex']['root'].glob('*/rollout-*-private-2.jsonl'))
        meta, citation = map(json.loads, codex.read_text().splitlines())
        earlier = {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant',
                   'content': [{'type': 'output_text', 'text': 'Earlier reply to person@example.invalid.'}]}}
        later = {'type': 'response_item', 'payload': {'type': 'custom_tool_call_output',
                 'output': '<img src=x onerror=alert(1)> private tool result'}}
        codex.write_text('\n'.join(map(json.dumps, [meta, earlier, citation, later])))

        def raven(state, questions, key):
            index = 1 if state[0].get('type') == 'message' else 0
            quote_path = [index, 'content', 0, 'text']
            return {'answers': {'work': {'choice': 'build', 'evidence': [
                {'sources': [{'path': quote_path, 'start': 0, 'end': 100}]}
            ]}, 'delegation': {'choice': 'pair', 'evidence': [
                {'sources': [{'path': quote_path, 'start': 0, 'end': 100}]}
            ]}, 'lesson': {'choice': 'verify', 'evidence': [
                {'sources': [{'path': quote_path, 'start': 0, 'end': 100}]}
            ]}}}

        with patch.dict(os.environ, {'OPENROUTER_API_KEY': 'test-key'}), patch.object(wrapped.trace, 'call_raven', raven):
            with patch('builtins.input', side_effect=AssertionError('unexpected prompt')):
                with patch.object(wrapped.webbrowser, 'open', return_value=True) as browser:
                    self.assertIn('reviewed 2/2', self.invoke('--out-dir', str(out)))
                    browser.assert_called_once_with((out / 'wrapped.html').resolve().as_uri())
                    browser.reset_mock()
                    self.invoke('--no-open', '--out-dir', str(self.root / 'no-browser'))
                    browser.assert_not_called()
                stderr = io.StringIO()
                with patch.object(wrapped.webbrowser, 'open', return_value=False), contextlib.redirect_stderr(stderr):
                    fallback = self.root / 'fallback reports'
                    self.invoke('--out-dir', str(fallback))
                self.assertIn(str(fallback / 'wrapped.html'), stderr.getvalue())
        private = (out / 'wrapped.html').read_text()
        share = (out / 'wrapped-share.html').read_text()
        self.assertIn('&lt;script&gt; &amp; private quote', private)
        self.assertIn('What You Kept Teaching Your Agent', private)
        self.assertIn('Building features', private)
        self.assertIn('<strong>0.1.1</strong>', private)
        self.assertIn('aria-haspopup="dialog">View trace</button>', private)
        self.assertIn('Codex · Entries 1–3 of 3', private)
        self.assertIn('data-cited><p><b>You · Entry 2 · 2026-02-03T12:00:00Z</b> <strong>Cited entry', private)
        self.assertIn('Earlier reply to [EMAIL].', private)
        self.assertNotIn('person@example.invalid', private)
        self.assertIn('Tool result\n&lt;img src=x onerror=alert(1)&gt; private tool result', private)
        self.assertNotIn('<img src=x', private)
        self.assertNotIn(str(codex), private)
        self.assertNotIn('Show source', private)
        self.assertIn('The Pair Programmer', share)
        self.assertIn('2 selected of 2 sessions in scope · 2 reviewed', share)
        self.assertIn('2026-02-02 to 2026-02-03 UTC', share)
        self.assertIn('100%</strong> The Pair Programmer', share)
        self.assertIn('Building features', share)
        self.assertIn('Busiest day:', share)
        self.assertIn('Where You Spent Time', private)
        self.assertEqual(5, private.split('<script>', 1)[0].count(' data-slide>'))
        self.assertIn('aria-label="Slideshow"', private)
        self.assertNotIn('<script>', share)
        self.assertNotIn(' data-slide>', share)
        for private_value in ('private-project', 'private quote', 'private tool result', 'Earlier reply',
                              'private-1', 'line 1', 'View trace', '<dialog'):
            self.assertNotIn(private_value, share)

    def test_structured_quotes_are_not_eligible_evidence(self):
        answer = {'evidence': [{'where': [
            {'line': 1, 'quote': '{"result": true}'},
            {'line': 2, 'quote': '[{"result": true}]'},
            {'line': 3, 'quote': '```json\n{}\n```'},
            {'line': 4, 'quote': 'The regression test passed and the shortcut works.'},
            {'line': 5, 'quote': 'way.“=”All 144'},
            {'line': 6, 'quote': 'Yes, please proceed.'},
            {'line': 7, 'block': 'tool_result', 'quote': 'The regression test passed and the shortcut works.'},
        ]}]}
        self.assertEqual([4], [item['line'] for item in evidence(answer)])

    def test_sampling_rotates_agents_months_and_projects(self):
        rows = [{'source': tool, 'day': dt.date(2026, month, day), 'project': project,
                 'id': f'{tool}-{month}-{day}-{project}'}
                for tool in ['codex', 'claude-code'] for month in [1, 2]
                for day in [1, 2] for project in ['a', 'b']]
        ordered = list(wrapped.sample_order(rows))
        for index, row in enumerate(ordered[:2]):
            self.assertEqual(row['day'].month, 2)
            self.assertNotEqual(row['source'], ordered[1 - index]['source'])
        self.assertEqual([row['day'].month for row in ordered[:4]], [2, 2, 1, 1])
        self.assertNotEqual(ordered[0]['project'], ordered[4]['project'])


if __name__ == '__main__':
    unittest.main()
