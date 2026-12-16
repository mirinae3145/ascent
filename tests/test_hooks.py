"""Behavioral checks through the hook interface and instrumented file reads."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'skills/ascent/scripts/ascent_hook.py'
# Load the hook without running main() so tests can instrument file access.
_spec = importlib.util.spec_from_file_location('ascent_hook', SCRIPT)
HOOK = importlib.util.module_from_spec(_spec)
sys.modules.setdefault('ascent_hook', HOOK)  # dataclasses resolve annotations through sys.modules
_spec.loader.exec_module(HOOK)


class HooksTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.workspace = self.base / 'workspace'
        self.workspace.mkdir()
        (self.workspace / '.ascent.toml').touch()
        (self.workspace / 'README.md').write_text('# Sample\n', encoding='utf-8')
        self.state_dir = self.base / 'state'

    def call(self, kind, turn='t1', session='s1', root=None, interval=5, options=(), **fields):
        event = {'hook_event_name': kind, 'session_id': session, 'turn_id': turn,
                 'cwd': str(root or self.workspace), **fields}
        return self.raw(json.dumps(event), interval, options)

    def raw(self, raw, interval=5, options=()):
        # interval=None leaves the option out, as a registration with --hooks-file does.
        schedule = [] if interval is None else ['--interval', str(interval)]
        result = subprocess.run([sys.executable, str(SCRIPT), '--state-dir', str(self.state_dir),
                                 *schedule, *options], input=raw,
                                capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        if result.stdout:
            return json.loads(result.stdout)
        return None

    def diagnose(self, options=()):
        result = subprocess.run([sys.executable, str(SCRIPT), '--diagnose', str(self.workspace),
                                 '--state-dir', str(self.state_dir), *options],
                                input='not an event', capture_output=True, text=True, timeout=8)
        return result, json.loads(result.stdout)

    def state(self, root=None):
        states = [json.loads(p.read_text()) for p in self.state_dir.glob('*/state.json')]
        root = str((root or self.workspace).resolve())
        return next(s for s in states if s['workspace'] == root)

    def count(self, root=None):
        """Changed turns since the single hook's last request."""
        state = self.state(root)
        return state['turns'] - state['hooks']['--interval']['since']

    def pending(self, root=None):
        """Paths that the single hook has yet to list."""
        state = self.state(root)
        since = state['hooks']['--interval']['since']
        return sorted(p for p, turn in state['changes'].items() if turn > since)

    def change(self, name='knowledge.md', text='new knowledge'):
        p = self.workspace / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8')
        return p

    def test_readme_declarations_without_marker_do_not_create_state(self):
        (self.workspace / '.ascent.toml').unlink()
        for content in ['# A project about Ascent\n', 'This directory is an Ascent workspace.\n',
                        '이 디렉터리는 Ascent 워크스페이스입니다.\n',
                        '> This directory is an Ascent workspace.\n',
                        '```md\nThis directory is an Ascent workspace.\n```\n',
                        'Create an empty `.ascent.toml` file.\n']:
            (self.workspace/'README.md').write_text(content, encoding='utf-8')
            self.assertIsNone(self.call('UserPromptSubmit'))
            self.assertIsNone(self.call('Stop'))
        self.assertFalse(self.state_dir.exists())

    def test_empty_marker_works_without_readme(self):
        (self.workspace / 'README.md').unlink()
        result, report = self.diagnose()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['selected_paths'], [])
        self.call('UserPromptSubmit')
        self.change()
        self.assertEqual(self.call('Stop', interval=1)['decision'], 'block')

    def test_readme_wording_does_not_control_identity(self):
        for n, content in enumerate(['# 프로젝트\n', '\n'*40 + 'Workspace notes\n',
                                     '> This directory is an Ascent workspace.\n']):
            with self.subTest(content=content):
                (self.workspace / 'README.md').write_text(content, encoding='utf-8')
                self.call('UserPromptSubmit', turn=f't{n}')
                self.change(text=f'change {n}')
                self.assertEqual(self.call('Stop', turn=f't{n}', interval=1)['decision'], 'block')

    def test_valid_toml_keys_do_not_override_hook_options(self):
        (self.workspace / '.ascent.toml').write_text('# Future settings\n[hook]\ninterval = 1\n')
        self.call('UserPromptSubmit')
        self.change()
        self.assertIsNone(self.call('Stop'))
        self.assertEqual(self.count(), 1)

    def test_workspace_include_replaces_options_and_defaults(self):
        (self.workspace / '.ascent.toml').write_text('[hook]\ninclude = ["*.md", "design/**/*.md"]\n')
        options = ['--include', 'docs/**/*.md']
        self.call('UserPromptSubmit', options=options)
        self.change('design.md')
        self.change('design/review/notes.md')
        self.change('docs/ignored.md')
        self.call('Stop', options=options)
        self.assertEqual(self.pending(), ['design.md', 'design/review/notes.md'])
        result, report = self.diagnose()
        self.assertEqual(report['include'], ['*.md', 'design/**/*.md'])

    def test_exclusions_use_include_globs_and_apply_before_size_limits(self):
        marker = self.workspace / '.ascent.toml'
        marker.write_text('[hook]\nexclude = ["records/**/facts.md", "records/**/recovered_*.local.md"]\n')
        self.change('records/facts.md', 'x' * (2 * 1024 * 1024 + 1))
        self.call('UserPromptSubmit')
        self.change('records/nested/facts.md')
        self.change('records/recovered_old.local.md')
        self.assertIsNone(self.call('Stop', interval=1))
        self.assertEqual(self.count(), 0)
        self.call('SubagentStart', agent_id='writer')
        self.change('records/nested/recovered_1.local.md')
        self.change('records/nested/note.md')
        self.call('SubagentStop', agent_id='writer')
        self.call('UserPromptSubmit', turn='two', session='next')
        self.assertEqual(self.call('Stop', turn='two', session='next', interval=1)['decision'], 'block')
        self.assertEqual(self.state()['last_request']['paths'], ['records/nested/note.md'])
        _, report = self.diagnose()
        self.assertEqual(report['exclude'], ['records/**/facts.md', 'records/**/recovered_*.local.md'])
        self.assertEqual(report['selected_paths'], ['README.md', 'records/nested/note.md'])

    def test_exclude_change_invalidates_turn_and_subagent_snapshots(self):
        self.change('facts.md')
        self.call('UserPromptSubmit')
        self.call('SubagentStart', agent_id='writer')
        (self.workspace / '.ascent.toml').write_text('[hook]\nexclude = ["facts.md"]')
        self.change('note.md', 'changed during the selection transition')
        self.call('SubagentStop', agent_id='writer')
        self.assertIsNone(self.call('Stop', interval=1))
        self.assertEqual(self.count(), 0)

    def test_new_exclusion_filters_previously_pending_deleted_path(self):
        self.call('UserPromptSubmit')
        generated = self.change('facts.md')
        self.call('Stop')
        (self.workspace / '.ascent.toml').write_text('[hook]\nexclude = ["facts.md"]')
        generated.unlink()
        self.call('UserPromptSubmit', turn='two')
        self.change('note.md')
        self.call('Stop', turn='two', interval=2)
        self.assertEqual(self.state()['last_request']['paths'], ['note.md'])
        self.assertEqual(self.state()['last_request']['removed'], [])

    def test_old_snapshot_and_explicit_empty_exclude_are_compatible(self):
        self.call('UserPromptSubmit')
        state_file = next(self.state_dir.glob('*/state.json'))
        state = self.state()
        del state['sessions']['s1']['exclude']
        state_file.write_text(json.dumps(state), encoding='utf-8')
        (self.workspace / '.ascent.toml').write_text('[hook]\nexclude = []')
        self.change()
        self.assertEqual(self.call('Stop', interval=1)['decision'], 'block')

    def test_invalid_exclude_fails_open_without_state(self):
        for value in ('"*.md"', '[1]', '["../records"]', '["C:/records/**"]'):
            with self.subTest(value=value):
                (self.workspace / '.ascent.toml').write_text('[hook]\nexclude = ' + value)
                self.assertEqual(self.diagnose()[1]['stage'], 'config')
                self.assertIsNone(self.call('UserPromptSubmit'))
                self.assertFalse(self.state_dir.exists())

    def test_invalid_workspace_include_is_a_config_error(self):
        for content in ['hook = 1', '[hook]\ninclude = "*.md"', '[hook]\ninclude = []',
                        '[hook]\ninclude = ["*.md", 1]', '[hook]\ninclude = ["../outside.md"]',
                        '[hook]\ninclude = ["/absolute.md"]']:
            with self.subTest(content=content):
                (self.workspace / '.ascent.toml').write_text(content)
                result, report = self.diagnose()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(report['stage'], 'config')
                self.assertIsNone(self.call('UserPromptSubmit'))
                self.assertIsNone(self.call('Stop'))
                self.assertFalse(self.state_dir.exists())

    def request(self, marker):
        (self.workspace / '.ascent.toml').write_text(marker, encoding='utf-8')
        self.call('UserPromptSubmit')
        self.change()
        output = self.call('Stop', interval=1)
        self.assertEqual(output['decision'], 'block')
        return output['reason']

    def test_default_guidance_sits_inside_the_fixed_frame(self):
        reason = self.request('')
        self.assertTrue(reason.startswith(HOOK.REQUEST_OPENING + ' ' + HOOK.DEFAULT_GUIDANCE + ' '
                                          + HOOK.REQUEST_LIMITS + ' Workspace: '))
        self.assertNotIn('Workspace instruction', reason)
        self.assertNotIn(HOOK.INSTRUCTION_LIMIT, reason)
        self.assertEqual(self.diagnose()[1]['guidance'], 'default')

    def test_workspace_instruction_replaces_only_the_guidance(self):
        reason = self.request('[hook]\ninstruction = """\n  Keep a dated changelog.\n"""\n')
        self.assertTrue(reason.startswith(
            HOOK.REQUEST_OPENING + ' Workspace instruction from .ascent.toml: Keep a dated changelog. '
            + HOOK.REQUEST_LIMITS + ' ' + HOOK.INSTRUCTION_LIMIT + ' Workspace: '))
        self.assertNotIn(HOOK.DEFAULT_GUIDANCE, reason)
        self.assertIn('Changed: ["knowledge.md"]', reason)
        self.assertEqual(self.diagnose()[1]['guidance'], 'workspace')

    def test_preserve_default_puts_the_instruction_after_the_default(self):
        reason = self.request('[hook]\ninstruction = "Keep a dated changelog."\npreserve_default = true\n')
        self.assertIn(HOOK.DEFAULT_GUIDANCE + ' Workspace instruction from .ascent.toml: Keep a dated changelog. '
                      + HOOK.REQUEST_LIMITS + ' ' + HOOK.INSTRUCTION_LIMIT, reason)
        self.assertEqual(self.diagnose()[1]['guidance'], 'default+workspace')

    def test_preserve_default_alone_keeps_the_default(self):
        reason = self.request('[hook]\npreserve_default = false\n')
        self.assertIn(HOOK.DEFAULT_GUIDANCE, reason)
        self.assertNotIn(HOOK.INSTRUCTION_LIMIT, reason)

    def instruction_file(self, data):
        path = self.base / 'instruction.txt'
        if isinstance(data, str):
            path.write_text(data, encoding='utf-8')
        else:
            path.write_bytes(data)
        return ['--instruction-file', str(path)]

    def test_user_instruction_follows_the_default_guidance(self):
        options = self.instruction_file('\ufeff  Restate the earlier answer.\n\n')
        self.call('UserPromptSubmit', options=options)
        self.change()
        output = self.call('Stop', interval=1, options=options)
        self.assertTrue(output['reason'].startswith(
            HOOK.REQUEST_OPENING + ' ' + HOOK.DEFAULT_GUIDANCE
            + ' User instruction from --instruction-file: Restate the earlier answer. '
            + HOOK.REQUEST_LIMITS + ' ' + HOOK.USER_INSTRUCTION_LIMIT + ' Workspace: '))
        self.assertNotIn(HOOK.INSTRUCTION_LIMIT, output['reason'])
        self.assertEqual(self.diagnose(options)[1]['guidance'], 'default+user')

    def test_unicode_instruction_survives_legacy_stdout_encoding(self):
        instruction = 'Mark completed items with \U0001F600.'
        options = self.instruction_file(instruction)
        with patch.dict(os.environ, {'PYTHONIOENCODING': 'cp1252'}):
            self.call('UserPromptSubmit', options=options)
            self.change()
            output = self.call('Stop', interval=1, options=options)
        self.assertIsNotNone(output)
        self.assertEqual(output['decision'], 'block')
        self.assertIn(HOOK.USER_INSTRUCTION_LABEL + ' ' + instruction, output['reason'])

    def test_diagnostics_preserve_unicode_paths_with_legacy_stdout_encoding(self):
        name = '기록.md'
        self.change(name)
        with patch.dict(os.environ, {'PYTHONIOENCODING': 'cp1252'}):
            result, report = self.diagnose()
        self.assertEqual(result.returncode, 0, report)
        self.assertIn(name, report['selected_paths'])

    def test_user_instruction_edits_reach_the_next_stop(self):
        options = self.instruction_file('Restate the earlier answer.')
        self.call('UserPromptSubmit', options=options)
        self.change()
        self.instruction_file('Restate the answer in full.')
        output = self.call('Stop', interval=1, options=options)
        self.assertIn('User instruction from --instruction-file: Restate the answer in full. ', output['reason'])

    def test_user_instruction_file_limits(self):
        path = self.base / 'instruction.txt'
        for text in ['x' * HOOK.MAX_INSTRUCTION, '\U0001F600' * HOOK.MAX_INSTRUCTION]:
            with self.subTest(length=len(text.encode('utf-8'))):
                path.write_text(text + '\n', encoding='utf-8')
                self.assertEqual(HOOK.read_user_instruction(str(path)), text)

    def test_instruction_file_expands_home(self):
        self.instruction_file('From home.')
        with patch.dict(os.environ, {'HOME': str(self.base), 'USERPROFILE': str(self.base)}):
            self.assertEqual(HOOK.read_user_instruction('~/instruction.txt'), 'From home.')

    def test_unexpandable_instruction_home_is_an_option_error(self):
        with patch.object(Path, 'expanduser', side_effect=RuntimeError):
            with self.assertRaisesRegex(ValueError, 'unexpandable home'):
                HOOK.read_user_instruction('~/instruction.txt')

    def test_instruction_file_is_not_read_outside_workspaces(self):
        other = self.base / 'other'
        other.mkdir()
        event = {'hook_event_name': 'UserPromptSubmit', 'session_id': 's1', 'turn_id': 't1', 'cwd': str(other)}
        result = subprocess.run([sys.executable, str(SCRIPT), '--state-dir', str(self.state_dir),
                                 '--instruction-file', str(self.base / 'absent.txt')],
                                input=json.dumps(event), capture_output=True, text=True, timeout=8)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))

    def test_user_instruction_follows_the_workspace_instruction(self):
        options = self.instruction_file('Restate the answer.')
        for marker, prefix, source in [
                ('[hook]\ninstruction = "Keep a dated changelog."\n', HOOK.REQUEST_OPENING, 'workspace+user'),
                ('[hook]\ninstruction = "Keep a dated changelog."\npreserve_default = true\n',
                 HOOK.REQUEST_OPENING + ' ' + HOOK.DEFAULT_GUIDANCE, 'default+workspace+user')]:
            with self.subTest(source=source):
                (self.workspace / '.ascent.toml').write_text(marker, encoding='utf-8')
                self.call('UserPromptSubmit', turn=source, options=options)
                self.change(text=source)
                output = self.call('Stop', turn=source, interval=1, options=options)
                self.assertTrue(output['reason'].startswith(
                    prefix + ' Workspace instruction from .ascent.toml: Keep a dated changelog. '
                    'User instruction from --instruction-file: Restate the answer. '
                    + HOOK.REQUEST_LIMITS + ' ' + HOOK.BOTH_INSTRUCTIONS_LIMIT + ' Workspace: '))
                self.assertEqual(self.diagnose(options)[1]['guidance'], source)

    def test_invalid_instruction_file_fails_open(self):
        cases = [
            ('relative', 'ValueError', lambda: ['--instruction-file', 'instruction.txt']),
            ('missing', 'FileNotFoundError', lambda: ['--instruction-file', str(self.base / 'absent.txt')]),
            ('directory', 'ValueError', lambda: ['--instruction-file', str(self.base)]),
            ('empty', 'ValueError', lambda: self.instruction_file('')),
            ('blank', 'ValueError', lambda: self.instruction_file(' \n\t\n')),
            ('too long', 'ValueError', lambda: self.instruction_file('x' * (HOOK.MAX_INSTRUCTION + 1))),
            ('oversized', 'ValueError', lambda: self.instruction_file('a' + ' ' * (4 * HOOK.MAX_INSTRUCTION + 64))),
            ('invalid utf-8', 'UnicodeDecodeError', lambda: self.instruction_file(b'\xff\xfe instruction')),
        ]
        for name, error, make_options in cases:
            with self.subTest(case=name):
                options = make_options()
                result, report = self.diagnose(options)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(report['stage'], 'instruction-file')
                self.assertEqual(report['error'], error)
                self.assertIsNone(self.call('UserPromptSubmit', options=options))
                self.change(text=name)
                self.assertIsNone(self.call('Stop', interval=1, options=options))
                self.assertFalse(self.state_dir.exists())

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'requires FIFO support')
    def test_instruction_fifo_without_a_writer_fails_open(self):
        fifo = self.base / 'instruction.fifo'
        os.mkfifo(fifo)
        options = ['--instruction-file', str(fifo)]
        result, report = self.diagnose(options)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(report['stage'], 'instruction-file')
        self.assertEqual(report['error'], 'ValueError')
        self.assertIsNone(self.call('UserPromptSubmit', options=options))
        self.assertFalse(self.state_dir.exists())

    def test_invalid_workspace_instruction_is_a_config_error(self):
        too_long = 'x' * (HOOK.MAX_INSTRUCTION + 1)
        for content in ['[hook]\ninstruction = 1', '[hook]\ninstruction = ""', '[hook]\ninstruction = "  \\n "',
                        '[hook]\ninstruction = ["a"]', f'[hook]\ninstruction = "{too_long}"',
                        '[hook]\ninstruction = "a"\npreserve_default = "yes"', '[hook]\npreserve_default = 1']:
            with self.subTest(content=content[:60]):
                (self.workspace / '.ascent.toml').write_text(content)
                result, report = self.diagnose()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(report['stage'], 'config')
                self.assertIsNone(self.call('UserPromptSubmit'))
                self.assertIsNone(self.call('Stop'))
                self.assertFalse(self.state_dir.exists())

    def test_hook_guide_quotes_the_default_guidance(self):
        guide = (SCRIPT.parents[1] / 'references/hooks.md').read_text(encoding='utf-8')
        intro = 'Without a workspace instruction, the guidance is this default:\n\n```text\n'
        self.assertEqual(guide.count(intro), 1)
        quoted = guide.split(intro, 1)[1].split('\n```', 1)[0]
        self.assertEqual(' '.join(quoted.split()), HOOK.DEFAULT_GUIDANCE)

    def test_selection_change_within_a_turn_is_not_counted(self):
        self.call('UserPromptSubmit')
        (self.workspace / '.ascent.toml').write_text('[hook]\ninclude = ["*.md", "design/**/*.md"]\n')
        self.change('design/notes.md')
        self.change()
        self.assertIsNone(self.call('Stop', interval=1))
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.pending(), [])
        self.call('UserPromptSubmit', turn='t2')
        self.change('design/notes.md', 'later knowledge')
        self.assertEqual(self.call('Stop', turn='t2', interval=1)['decision'], 'block')

    def test_mismatched_event_options_are_not_counted(self):
        self.call('UserPromptSubmit', options=['--include', 'a.md'])
        self.change('a.md')
        self.change('b.md')
        self.assertIsNone(self.call('Stop', interval=1, options=['--include', 'b.md']))
        self.assertEqual(self.count(), 0)

    def test_invalid_workspace_config_fails_open_before_state_creation(self):
        for content in [b'private = [', b'\xff', b'#' + b'x' * (2 * 1024 * 1024)]:
            with self.subTest(size=len(content)):
                (self.workspace / '.ascent.toml').write_bytes(content)
                result, report = self.diagnose()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(report['status'], 'error')
                self.assertEqual(report['stage'], 'config')
                self.assertEqual(report['workspace'], str(self.workspace.resolve()))
                self.assertNotIn('private', result.stdout)
                self.assertIsNone(self.call('UserPromptSubmit'))
                self.assertIsNone(self.call('Stop'))
                self.assertFalse(self.state_dir.exists())

    def test_invalid_config_preserves_state_until_repaired(self):
        self.call('UserPromptSubmit')
        path = next(self.state_dir.glob('*/state.json'))
        before = path.read_bytes()
        self.change()
        marker = self.workspace / '.ascent.toml'
        marker.write_text('broken = [')
        self.assertIsNone(self.call('Stop', interval=1))
        self.assertEqual(path.read_bytes(), before)
        marker.write_text('')
        self.assertEqual(self.call('Stop', interval=1)['decision'], 'block')

    def test_unreadable_config_is_an_error_without_creating_state(self):
        marker = self.workspace / '.ascent.toml'
        original = marker.stat().st_mode & 0o777
        marker.chmod(0)
        self.addCleanup(marker.chmod, original)
        if os.access(marker, os.R_OK):
            self.skipTest('runtime can bypass file permissions')
        result, report = self.diagnose()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(report['stage'], 'config')
        self.assertIsNone(self.call('UserPromptSubmit'))
        self.assertFalse(self.state_dir.exists())

    def test_removing_and_restoring_marker_reuses_saved_counter(self):
        self.call('UserPromptSubmit')
        self.change(text='first change')
        self.call('Stop', interval=2)
        path = next(self.state_dir.glob('*/state.json'))
        before = path.read_bytes()
        marker = self.workspace / '.ascent.toml'
        marker.unlink()
        self.assertIsNone(self.call('UserPromptSubmit', turn='t2'))
        self.assertIsNone(self.call('Stop', turn='t2'))
        self.assertEqual(path.read_bytes(), before)
        marker.touch()
        self.call('UserPromptSubmit', turn='t3')
        self.change(text='second change')
        self.assertEqual(self.call('Stop', turn='t3', interval=2)['decision'], 'block')
        self.assertEqual(self.state()['last_request']['changed_turns'], 2)

    def test_marker_must_be_a_regular_file(self):
        marker = self.workspace / '.ascent.toml'
        marker.unlink()
        marker.mkdir()
        self.assertIsNone(self.call('UserPromptSubmit'))
        result, report = self.diagnose()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(report['stage'], 'marker')
        self.assertFalse(self.state_dir.exists())

    def test_marker_symlinks_are_errors_including_dangling_links(self):
        marker = self.workspace / '.ascent.toml'
        marker.unlink()
        external = self.base / 'external.toml'
        external.touch()
        try:
            marker.symlink_to(external)
        except OSError:
            self.skipTest('symbolic links unavailable')
        for dangling in [False, True]:
            if dangling:
                external.unlink()
            with self.subTest(dangling=dangling):
                self.assertIsNone(self.call('UserPromptSubmit'))
                result, report = self.diagnose()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(report['stage'], 'marker')
                self.assertFalse(self.state_dir.exists())

    def test_marker_edits_do_not_count_as_document_changes(self):
        self.call('UserPromptSubmit')
        (self.workspace / '.ascent.toml').write_text('# Workspace settings\n')
        self.assertIsNone(self.call('Stop', interval=1))
        self.assertEqual(self.count(), 0)

    def test_relative_or_missing_cwd_is_not_a_workspace(self):
        for root in ['relative/path', self.base / 'missing']:
            self.assertIsNone(self.call('UserPromptSubmit', root=root))
        self.assertFalse(self.state_dir.exists())

    def test_claude_code_prompt_id_is_the_turn_identity(self):
        claude = {'permission_mode': 'default', 'transcript_path': '/x'}
        def event(kind, prompt):
            return json.dumps({'hook_event_name': kind, 'session_id': 's1', 'prompt_id': prompt,
                               'cwd': str(self.workspace), **claude})
        self.raw(event('UserPromptSubmit', 'p1'), interval=1)
        self.change()
        self.assertEqual(self.raw(event('Stop', 'p1'), interval=1)['decision'], 'block')

    def test_missing_turn_identifier_fails_open(self):
        raw = json.dumps({'hook_event_name': 'UserPromptSubmit', 'session_id': 's1', 'cwd': str(self.workspace)})
        self.assertIsNone(self.raw(raw))
        self.assertFalse(self.state_dir.exists())

    def test_diagnostics_without_state_does_not_create_files(self):
        self.change('docs/note.md', 'PRIVATE CONTENT')
        result, report = self.diagnose()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['selected_paths'], ['README.md', 'docs/note.md'])
        self.assertFalse(report['state_exists'])
        self.assertFalse(self.state_dir.exists())
        self.assertNotIn('PRIVATE CONTENT', result.stdout)

    def test_diagnostics_reports_invalid_options(self):
        diagnostic_forms = [
            ['--diagnose', str(self.workspace)],
            ['--diagnose=' + str(self.workspace)],
            ['--diag', str(self.workspace)],
        ]
        invalid_options = [
            ['--interval', '0'], ['--include', '../outside.md'],
            ['--interval', 'not-an-integer'], ['--unknown-option'], ['--include'],
        ]
        for diagnostic in diagnostic_forms:
            for invalid in invalid_options:
                for options in (diagnostic + invalid, invalid + diagnostic):
                    with self.subTest(options=options):
                        result = subprocess.run(
                            [sys.executable, str(SCRIPT), '--state-dir', str(self.state_dir), *options],
                            input='not an event', capture_output=True, text=True, timeout=8)
                        self.assertEqual(result.returncode, 1, result.stderr)
                        self.assertEqual(json.loads(result.stdout), {
                            'status': 'error', 'stage': 'options', 'error': 'ValueError',
                        })
                        self.assertEqual(result.stderr, '')
                        self.assertFalse(self.state_dir.exists())

    def test_diagnostics_reads_counter_without_changing_saved_state(self):
        self.call('UserPromptSubmit')
        self.change()
        self.call('Stop')
        before = {str(p): (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.state_dir.rglob('*') if p.is_file()}
        result, report = self.diagnose()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report['changed_turns'], 1)
        self.assertEqual(report['pending_paths'], ['knowledge.md'])
        self.assertEqual(report['sessions'], 1)
        self.assertEqual(report['awaiting_stop'], 0)
        after = {str(p): (p.read_bytes(), p.stat().st_mtime_ns)
                 for p in self.state_dir.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_diagnostics_distinguishes_non_ascent_and_corrupt_state(self):
        (self.workspace / '.ascent.toml').unlink()
        (self.workspace / 'README.md').write_text('# Ordinary folder')
        result, report = self.diagnose()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(report['status'], 'not-ascent')
        self.assertEqual(report['stage'], 'marker')
        self.assertFalse(self.state_dir.exists())
        (self.workspace / '.ascent.toml').touch()
        self.call('UserPromptSubmit')
        path = next(self.state_dir.glob('*/state.json'))
        path.write_text('{broken')
        result, report = self.diagnose()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report['status'], 'error')
        self.assertEqual(report['stage'], 'state')
        self.assertEqual(path.read_text(), '{broken')

    def test_diagnostics_reports_snapshot_failure_without_new_state(self):
        self.change('too-large.md', 'x' * (2 * 1024 * 1024 + 1))
        result, report = self.diagnose()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report['stage'], 'snapshot')
        self.assertEqual(report['error'], 'ValueError')
        self.assertFalse(self.state_dir.exists())

    def test_only_cache_misses_are_opened_across_events(self):
        note = self.change(text='old')
        self.call('UserPromptSubmit')
        args = SimpleNamespace(state_dir=self.state_dir, include=None, interval=5)
        event = dict(cwd=str(self.workspace), session_id='s1', agent_id='writer', turn_id='t1')
        opened = []
        original = Path.open

        def track(path, *a, **kw):
            if path.suffix == '.md':
                opened.append(path.name)
            return original(path, *a, **kw)

        with patch.object(Path, 'open', track):
            HOOK.handle(dict(event, hook_event_name='SubagentStart'), args)
            self.assertEqual(opened, [])
            timestamp = note.stat().st_mtime_ns
            note.write_bytes(b'new')
            os.utime(note, ns=(timestamp, timestamp + 2_000_000_000))
            opened.clear()
            HOOK.handle(dict(event, hook_event_name='SubagentStop'), args)
            self.assertEqual(opened, [note.name])
            opened.clear()
            HOOK.handle(dict(event, hook_event_name='Stop'), args)
            self.assertEqual(opened, [])
        self.assertEqual(self.pending(), [note.name])
        self.assertEqual(self.count(), 1)

    def test_size_change_at_same_time_and_timestamp_only_change(self):
        note = self.change(text='first')
        timestamp = note.stat().st_mtime_ns
        self.call('UserPromptSubmit')
        note.write_bytes(b'longer')
        os.utime(note, ns=(timestamp, timestamp))
        self.call('Stop')
        self.call('UserPromptSubmit', turn='two')
        os.utime(note, ns=(timestamp, timestamp - 2_000_000_000))
        self.call('Stop', turn='two')
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.pending(), [note.name])

    def test_bad_cache_and_missing_cache_preserve_turn_baseline(self):
        note = self.change()
        self.call('UserPromptSubmit')
        cache = next(self.state_dir.glob('*/hashes-v1.json'))
        cache.write_text('{broken')
        self.change(text='a longer value after corruption')
        self.call('Stop')
        cache.unlink()
        self.call('UserPromptSubmit', turn='two')
        cache.write_text(json.dumps({note.name: [note.stat().st_size, note.stat().st_mtime_ns, 'bad']}))
        self.call('Stop', turn='two')
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.pending(), [note.name])

    def test_cached_snapshot_lists_sibling_directories_concurrently(self):
        self.change('docs/left/one.md')
        self.change('docs/right/two.md')
        self.call('UserPromptSubmit')
        before = {p: p.read_bytes() for p in self.state_dir.rglob('*.json')}
        original = os.scandir
        barrier = Barrier(2, timeout=3)

        def scan(path):
            if Path(path).name in ('left', 'right'):
                barrier.wait()
                if Path(path).name == 'right':
                    raise PermissionError
            return original(path)

        event = dict(cwd=str(self.workspace), session_id='s1', turn_id='t1', hook_event_name='Stop')
        args = SimpleNamespace(state_dir=self.state_dir, include=None, interval=5)
        with patch.object(os, 'scandir', scan), self.assertRaises(PermissionError):
            HOOK.handle(event, args)
        self.assertEqual(before, {p: p.read_bytes() for p in self.state_dir.rglob('*.json')})
        self.change('docs/left/deeper/new.md')
        (self.workspace / 'docs/right/two.md').unlink()
        self.call('Stop')
        self.assertEqual(self.pending(), ['docs/left/deeper/new.md', 'docs/right/two.md'])

    def test_cached_snapshot_takes_metadata_in_sibling_directories_concurrently(self):
        self.change('docs/left/one.md')
        self.change('docs/right/two.md')
        self.call('UserPromptSubmit')
        original = Path.lstat
        barrier = Barrier(2, timeout=3)

        def lstat(path):
            if path.name in ('one.md', 'two.md'):
                barrier.wait()
            return original(path)

        event = dict(cwd=str(self.workspace), session_id='s1', turn_id='t1', hook_event_name='Stop')
        args = SimpleNamespace(state_dir=self.state_dir, include=None, interval=5)
        with patch.object(Path, 'lstat', lstat):
            HOOK.handle(event, args)
        self.assertFalse(barrier.broken)
        self.assertEqual(self.count(), 0)

    def test_directory_replaced_by_link_after_listing_preserves_state_and_cache(self):
        self.change('docs/kept/one.md')
        self.change('docs/moved/two.md')
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'three.md').write_text('target', encoding='utf-8')
        link = self.base / 'link'
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symbolic links unavailable')
        self.call('UserPromptSubmit')
        before = {p: p.read_bytes() for p in self.state_dir.rglob('*.json')}
        original = os.scandir
        moved = self.workspace / 'docs/moved'

        class ReplacedAfterListing:
            """Stand in for os.scandir: a link replaces the listed directory before it is opened."""
            def __init__(self, path):
                with original(path) as entries:
                    self.listed = iter(list(entries))
                moved.rename(outside / 'moved')
                link.rename(moved)

            def __enter__(self):
                return self

            def __exit__(self, *error):
                return False

            def __iter__(self):
                return self

            def __next__(self):
                return next(self.listed)

        def scan(path):
            return ReplacedAfterListing(path) if Path(path).name == 'docs' else original(path)

        event = dict(cwd=str(self.workspace), session_id='s1', turn_id='t1', hook_event_name='Stop')
        args = SimpleNamespace(state_dir=self.state_dir, include=None, interval=5)
        with patch.object(os, 'scandir', scan), self.assertRaises(ValueError):
            HOOK.handle(event, args)
        self.assertEqual(before, {p: p.read_bytes() for p in self.state_dir.rglob('*.json')})
        self.call('Stop')
        self.assertEqual(self.pending(), ['docs/moved/two.md'])

    def test_failed_parallel_read_preserves_state_and_cache(self):
        self.call('UserPromptSubmit')
        before = {p: p.read_bytes() for p in self.state_dir.rglob('*.json')}
        self.change('a.md')
        self.change('b.md')
        original = Path.open
        barrier = Barrier(2, timeout=3)

        def fail_one(path, *a, **kw):
            if path.name in ('a.md', 'b.md'):
                barrier.wait()
                if path.name == 'b.md':
                    raise PermissionError
            return original(path, *a, **kw)

        event = dict(cwd=str(self.workspace), session_id='s1', turn_id='t1', hook_event_name='Stop')
        args = SimpleNamespace(state_dir=self.state_dir, include=None, interval=5)
        with patch.object(Path, 'open', fail_one), self.assertRaises(PermissionError):
            HOOK.handle(event, args)
        self.assertEqual(before, {p: p.read_bytes() for p in self.state_dir.rglob('*.json')})
        self.call('Stop')
        self.assertEqual(self.pending(), ['a.md', 'b.md'])

    def test_worker_rejects_replaced_file_before_reading(self):
        note = self.change(text='old')
        info = note.lstat()
        replacement = self.change('replacement.md', 'new')
        os.utime(replacement, ns=(info.st_mtime_ns, info.st_mtime_ns))
        replacement.replace(note)
        with self.assertRaises(ValueError):
            HOOK.document_contents(note, info)

    def test_document_changed_during_snapshot_is_read_again(self):
        self.call('UserPromptSubmit')
        self.change('own.md', 'edited in this turn')
        log = self.change('log.md', 'one\n')
        original = HOOK.document_contents
        writes = []

        def racing(path, info):
            # Another writer saves the document after the walk has taken its metadata.
            if path.name == 'log.md' and len(writes) < limit:
                writes.append(path)
                with path.open('a') as stream:
                    stream.write('more\n')
            return original(path, info)

        event = dict(cwd=str(self.workspace), session_id='s1', turn_id='t1', hook_event_name='Stop')
        args = SimpleNamespace(state_dir=self.state_dir, include=None, interval=5)
        limit = HOOK.READ_ATTEMPTS
        with patch.object(HOOK, 'document_contents', racing), self.assertRaises(ValueError):
            HOOK.handle(event, args)
        self.assertFalse(self.state()['sessions']['s1']['handled'])
        writes.clear()
        limit = 1
        with patch.object(HOOK, 'document_contents', racing):
            HOOK.handle(event, args)
        self.assertEqual(writes, [log])
        self.assertEqual(self.pending(), ['log.md', 'own.md'])
        self.assertEqual(self.count(), 1)
        cache = json.loads(next(self.state_dir.glob('*/hashes-v1.json')).read_text())
        self.assertEqual(cache['log.md'][:2], [log.stat().st_size, log.stat().st_mtime_ns])
        self.call('UserPromptSubmit', turn='two')
        self.call('Stop', turn='two')
        self.assertEqual(self.count(), 1)

    def test_cache_write_failure_does_not_suppress_request(self):
        self.call('UserPromptSubmit')
        cache = next(self.state_dir.glob('*/hashes-v1.json'))
        cache.unlink()
        cache.mkdir()
        self.change()
        result = self.call('Stop', interval=1)
        self.assertEqual(result['decision'], 'block')
        self.assertEqual(self.state()['last_request']['paths'], ['knowledge.md'])

    def test_diagnosis_opens_even_a_cached_document(self):
        self.call('UserPromptSubmit')
        original = Path.open

        def fail_read(path, *a, **kw):
            if path.name == 'README.md':
                raise PermissionError
            return original(path, *a, **kw)

        args = SimpleNamespace(state_dir=self.state_dir, include=None, interval=5)
        with patch.object(Path, 'open', fail_read):
            report = HOOK.diagnose(self.workspace, args)
        self.assertEqual((report['stage'], report['error']), ('snapshot', 'PermissionError'))

    def test_cached_documents_count_toward_limits(self):
        self.call('UserPromptSubmit')
        self.change('other.md', 'x')
        args = SimpleNamespace(state_dir=self.state_dir, include=None, interval=5)
        event = dict(cwd=str(self.workspace), session_id='s1', turn_id='t1', hook_event_name='Stop')
        for limit in ('MAX_FILES', 'MAX_TOTAL'):
            with self.subTest(limit=limit), patch.object(HOOK, limit, 1), self.assertRaises(ValueError):
                HOOK.handle(event, args)
        self.assertFalse(self.state()['sessions']['s1']['handled'])

    def test_unchanged_turn_does_not_increment(self):
        self.change(text='pre-existing work')
        self.call('UserPromptSubmit')
        self.assertIsNone(self.call('Stop'))
        self.assertEqual(self.count(), 0)

    def test_every_n_changed_turns_accumulates_paths_and_resets(self):
        for n in range(1, 6):
            turn = f't{n}'
            self.call('UserPromptSubmit', turn)
            self.change(f'part-{n}.md', f'private content {n}')
            output = self.call('Stop', turn)
            if n < 5:
                self.assertIsNone(output)
                self.assertEqual(self.count(), n)
            else:
                self.assertEqual(output['decision'], 'block')
                self.assertIn('part-1.md', output['reason'])
                self.assertIn('part-5.md', output['reason'])
                self.assertNotIn('private content', output['reason'])
                self.assertIn('maintaining knowledge and continuity', output['reason'])
                self.assertIn('reassess which instructions and skills apply', output['reason'])
                self.assertIn('content that this guidance says not to record', output['reason'])
        state = self.state()
        self.assertEqual((self.count(), self.pending()), (0, []))
        self.assertEqual(state['turns'], 5)
        self.assertEqual(len(state['last_request']['paths']), 5)

    def test_multiple_edits_are_one_turn_and_stop_is_deduplicated(self):
        self.call('UserPromptSubmit')
        self.change('a.md', 'first')
        self.change('a.md', 'second')
        self.change('b.md')
        self.assertIsNone(self.call('Stop', interval=2))
        self.assertIsNone(self.call('Stop', interval=2))
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.pending(), ['a.md', 'b.md'])

    def test_repeated_start_preserves_original_baseline(self):
        self.call('UserPromptSubmit')
        self.change()
        self.call('UserPromptSubmit')
        self.assertEqual(self.call('Stop', interval=1)['decision'], 'block')

    def test_hook_continuation_is_not_counted(self):
        self.call('UserPromptSubmit')
        self.change()
        self.assertIsNone(self.call('Stop', stop_hook_active=True, interval=1))
        self.assertEqual(self.count(), 0)

    def test_sessions_share_workspace_counter(self):
        for n in range(3):
            sid=f's{n}'
            self.call('UserPromptSubmit', session=sid)
            self.change(f'n-{n}.md')
            output = self.call('Stop', session=sid, interval=3)
            self.assertEqual(output is not None, n == 2)
        self.assertEqual(self.state()['last_request']['changed_turns'], 3)

    def test_workspaces_have_independent_counters(self):
        other=self.base/'other'
        other.mkdir()
        (other/'.ascent.toml').touch()
        for root in [self.workspace, other]:
            self.call('UserPromptSubmit', root=root)
            (root/'note.md').write_text('changed')
            self.assertIsNone(self.call('Stop', root=root, interval=2))
            self.assertEqual(self.count(root), 1)

    def test_targets_hidden_files_and_symlinks_do_not_expand_scope(self):
        (self.workspace/'targets').mkdir()
        (self.workspace/'.cache').mkdir()
        outside=self.base/'external'
        outside.mkdir()
        (outside/'note.md').write_text('original')
        try:
            (self.workspace/'linked').symlink_to(outside, target_is_directory=True)
            (self.workspace/'alias.md').symlink_to(outside/'note.md')
        except OSError:
            self.skipTest('symbolic links unavailable')
        self.call('UserPromptSubmit', options=['--include', '**/*.md'])
        self.change('targets/note.md')
        self.change('.cache/note.md')
        (outside/'note.md').write_text('changed externally')
        self.assertIsNone(self.call('Stop', options=['--include', '**/*.md']))
        self.assertEqual(self.count(), 0)

    def test_agent_instruction_files_are_not_refinement_documents(self):
        self.call('UserPromptSubmit')
        self.change('AGENTS.md', 'Fixture instruction content')
        self.change('CLAUDE.md', 'Fixture instruction content')
        self.assertIsNone(self.call('Stop', interval=1))
        self.assertEqual(self.count(), 0)

    def test_direct_target_entry_is_not_assigned_to_parent(self):
        child=self.workspace/'targets'/'repository'
        child.mkdir(parents=True)
        (child/'README.md').write_text('# Independent repository\n')
        self.call('UserPromptSubmit', root=child)
        self.assertFalse(self.state_dir.exists())

    def test_default_globs_cover_nested_docs_and_skip_other_artifacts(self):
        self.call('UserPromptSubmit')
        self.change('docs/direct.md')
        self.change('docs/deep/inner.md')
        self.change('draft/presentation.md')
        self.call('Stop')
        self.assertEqual(self.pending(), ['docs/deep/inner.md','docs/direct.md'])

    def test_custom_scope_replaces_defaults(self):
        opts=['--include','knowledge/**/*.md']
        self.call('UserPromptSubmit', options=opts)
        self.change('knowledge/direct.md')
        self.change('knowledge/nested/detail.md')
        self.change('irrelevant.md')
        self.call('Stop', options=opts)
        self.assertEqual(self.pending(), ['knowledge/direct.md','knowledge/nested/detail.md'])

    def test_deleted_document_is_preserved_in_pending_paths(self):
        p=self.change()
        self.call('UserPromptSubmit')
        p.unlink()
        self.call('Stop')
        self.assertEqual(self.pending(), ['knowledge.md'])

    def test_request_includes_other_sessions_and_separates_removed_paths(self):
        gone = self.change('gone.md')
        self.change('dropped/old.md')
        self.call('UserPromptSubmit', session='other')
        self.change('other.md')
        gone.unlink()
        self.assertIsNone(self.call('Stop', session='other', interval=2))
        self.call('UserPromptSubmit', session='mine')
        self.change('mine.md')
        output = self.call('Stop', session='mine', interval=2)
        reason = output['reason']
        self.assertIn('in this session or others', reason)
        self.assertIn('Changed: ["mine.md", "other.md"]', reason)
        self.assertIn('Removed: ["gone.md"]', reason)
        self.assertEqual(self.state()['last_request']['removed'], ['gone.md'])

    def test_paths_no_longer_selected_are_not_requested(self):
        (self.workspace / '.ascent.toml').write_text('[hook]\ninclude = ["*.md", "notes/*.md"]\n', encoding='utf-8')
        self.call('UserPromptSubmit')
        self.change('notes/a.md')
        self.assertIsNone(self.call('Stop', interval=2))
        (self.workspace / '.ascent.toml').write_text('[hook]\ninclude = ["*.md"]\n', encoding='utf-8')
        self.call('UserPromptSubmit', 't2')
        self.change('kept.md')
        output = self.call('Stop', 't2', interval=2)
        self.assertIn('Changed: ["kept.md"]', output['reason'])
        self.assertIn('Removed: []', output['reason'])
        self.assertNotIn('notes/a.md', output['reason'])

    def test_plan_mode_and_unsupported_events_do_not_create_state(self):
        self.call('UserPromptSubmit', permission_mode='plan')
        self.call('Stop', permission_mode='plan')
        self.call('SessionEnd')
        self.assertFalse(self.state_dir.exists())

    def test_malformed_input_and_invalid_options_fail_open(self):
        for raw in ['not-json','[]','{}','null']:
            self.assertIsNone(self.raw(raw))
        for options in [['--interval','0'],['--include','../*.md'],['--unknown']]:
            self.assertIsNone(self.call('UserPromptSubmit', options=options))
        self.assertFalse(self.state_dir.exists())

    def test_state_cannot_live_in_workspace(self):
        self.assertIsNone(self.call('UserPromptSubmit', options=['--state-dir',str(self.workspace/'state')]))
        self.assertFalse((self.workspace/'state').exists())

    def test_corrupt_state_is_not_overwritten_or_treated_as_success(self):
        self.call('UserPromptSubmit')
        path=next(self.state_dir.glob('*/state.json'))
        path.write_text('{broken')
        self.change()
        self.assertIsNone(self.call('Stop'))
        self.assertEqual(path.read_text(), '{broken')

    def test_unreadable_directory_does_not_count_partial_deletion(self):
        self.change('docs/note.md')
        docs = self.workspace / 'docs'
        self.call('UserPromptSubmit')
        original = docs.stat().st_mode & 0o777
        docs.chmod(0)
        try:
            if os.access(docs, os.R_OK):
                self.skipTest('runtime can bypass directory permissions')
            self.assertIsNone(self.call('Stop'))
            self.assertEqual(self.count(), 0)
            self.assertFalse(self.state()['sessions']['s1']['handled'])
        finally:
            docs.chmod(original)

    def test_unselected_unreadable_directory_does_not_disable_observation(self):
        unrelated = self.workspace / 'raw-data'
        unrelated.mkdir()
        unrelated.chmod(0)
        self.addCleanup(unrelated.chmod, 0o700)
        if os.access(unrelated, os.R_OK):
            self.skipTest('runtime can bypass directory permissions')
        self.call('UserPromptSubmit')
        self.change('docs/note.md')
        self.assertEqual(self.call('Stop', interval=1)['decision'], 'block')

    def test_exact_include_skips_unreadable_sibling_directory(self):
        self.change('docs/selected.md', 'before')
        sibling = self.workspace / 'docs' / 'other'
        sibling.mkdir()
        sibling.chmod(0)
        self.addCleanup(sibling.chmod, 0o700)
        if os.access(sibling, os.R_OK):
            self.skipTest('runtime can bypass directory permissions')
        options = ['--include', 'docs/selected.md']
        self.call('UserPromptSubmit', options=options)
        self.change('docs/selected.md', 'after')
        self.assertEqual(self.call('Stop', interval=1, options=options)['decision'], 'block')

    def test_cancelled_include_skips_unreadable_directory(self):
        generated = self.workspace / 'generated'
        generated.mkdir()
        generated.chmod(0)
        self.addCleanup(generated.chmod, 0o700)
        if os.access(generated, os.R_OK):
            self.skipTest('runtime can bypass directory permissions')
        marker = self.workspace / '.ascent.toml'
        for pattern in ('generated/**/*.md', 'generated/*/facts.md', '**/*.md'):
            with self.subTest(include=pattern):
                marker.write_text(f'[hook]\ninclude = ["README.md", "{pattern}"]\nexclude = ["generated/**/*.md"]\n')
                result, report = self.diagnose()
                self.assertEqual(result.returncode, 0, report)
                self.assertEqual(report['selected_paths'], ['README.md'])
                self.call('UserPromptSubmit', turn=pattern)
                self.change('README.md', pattern)
                self.assertEqual(self.call('Stop', turn=pattern, interval=1)['decision'], 'block')
                self.assertEqual(self.state()['last_request']['paths'], ['README.md'])

        marker.write_text('[hook]\ninclude = ["generated/**/*.md"]\nexclude = ["generated/*/facts.md"]\n')
        self.assertEqual(self.diagnose()[1]['stage'], 'snapshot')

    def test_directory_wildcards_keep_matching_descendants(self):
        options = ['--include', 'notes-*/**/entry-?.md']
        self.call('UserPromptSubmit', options=options)
        self.change('notes-a/entry-1.md')
        self.change('notes-b/deep/entry-2.md')
        self.change('other/entry-3.md')
        self.call('Stop', options=options)
        self.assertEqual(self.pending(), ['notes-a/entry-1.md', 'notes-b/deep/entry-2.md'])

    def test_oversized_snapshot_does_not_count_partial_deletion(self):
        self.call('UserPromptSubmit')
        self.change('huge.md', 'x'*(2*1024*1024+1))
        self.assertIsNone(self.call('Stop'))
        self.assertEqual(self.count(),0)
        self.assertFalse(self.state()['sessions']['s1']['handled'])

    def test_state_contains_no_document_or_prompt_content(self):
        self.call('UserPromptSubmit', prompt='PRIVATE PROMPT')
        self.change(text='PRIVATE DOCUMENT')
        self.call('Stop')
        raw=next(self.state_dir.glob('*/state.json')).read_text()
        self.assertNotIn('PRIVATE PROMPT',raw)
        self.assertNotIn('PRIVATE DOCUMENT',raw)

    def test_concurrent_sessions_do_not_lose_counter_updates(self):
        for i in range(8):
            self.call('UserPromptSubmit',session=f's{i}')
        self.change()
        with ThreadPoolExecutor(max_workers=8) as pool:
            outputs=list(pool.map(lambda i:self.call('Stop',session=f's{i}',interval=20),range(8)))
        self.assertTrue(all(o is None for o in outputs))
        self.assertEqual(self.count(),8)

    def test_symbolic_workspace_entry_uses_same_counter(self):
        alias=self.base/'workspace-alias'
        try:
            alias.symlink_to(self.workspace,target_is_directory=True)
        except OSError:
            self.skipTest('symbolic links unavailable')
        self.call('UserPromptSubmit',root=alias)
        self.change()
        self.call('Stop',root=alias)
        self.assertEqual(self.count(),1)
        self.assertEqual(len(list(self.state_dir.glob('*/state.json'))),1)

    def test_background_subagent_edit_after_parent_stop_is_counted(self):
        self.call('UserPromptSubmit', interval=1)
        self.assertIsNone(self.call('SubagentStart', 'child', agent_id='a1', agent_type='default', interval=1))
        self.assertIsNone(self.call('Stop', interval=1))
        self.change('late.md')
        self.assertIsNone(self.call('SubagentStop', 'child', agent_id='a1', agent_type='default', interval=1))
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.pending(), ['late.md'])
        self.call('UserPromptSubmit', 't2', interval=1)
        output = self.call('Stop', 't2', interval=1)
        self.assertEqual(output['decision'], 'block')
        self.assertIn('Changed: ["late.md"]', output['reason'])

    def test_subagent_within_parent_turn_counts_once(self):
        self.call('UserPromptSubmit')
        self.call('SubagentStart', agent_id='a1')
        self.change('child.md')
        self.assertIsNone(self.call('SubagentStop', agent_id='a1', interval=1))
        self.change('parent.md')
        self.assertIsNone(self.call('Stop', interval=2))
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.pending(), ['child.md', 'parent.md'])

    def test_subagent_edit_before_new_parent_baseline_is_carried(self):
        self.call('UserPromptSubmit')
        self.call('SubagentStart', agent_id='a1')
        self.call('Stop')
        self.change('early.md')
        self.call('UserPromptSubmit', 't2')
        self.call('SubagentStop', agent_id='a1')
        self.call('Stop', 't2')
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.pending(), ['early.md'])

    def test_carried_paths_move_past_a_turn_without_stop(self):
        self.call('UserPromptSubmit')
        self.call('SubagentStart', agent_id='a1')
        self.change('child.md')
        self.call('SubagentStop', agent_id='a1')
        self.call('UserPromptSubmit', 't2')
        self.call('Stop', 't2')
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.pending(), ['child.md'])

    def test_claude_code_subagent_payloads(self):
        def event(kind, **fields):
            return json.dumps({'hook_event_name': kind, 'session_id': 's1', 'cwd': str(self.workspace), **fields})
        self.raw(event('UserPromptSubmit', prompt_id='p1'))
        self.raw(event('SubagentStart', prompt_id='p1', agent_id='a1', agent_type='general-purpose'))
        self.raw(event('Stop', prompt_id='p1', stop_hook_active=False,
                       background_tasks=[{'id': 'a1', 'type': 'subagent', 'status': 'running'}]))
        self.change()
        self.assertIsNone(self.raw(event('SubagentStop', prompt_id='p1', agent_id='a1',
                                         agent_type='general-purpose', stop_hook_active=False), interval=1))
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.state()['agents'], {})

    def test_unchanged_or_unpaired_subagents_are_not_counted(self):
        self.call('SubagentStart', agent_id='a1')
        self.assertEqual(self.diagnose()[1]['awaiting_subagent_stop'], 1)
        self.call('SubagentStop', agent_id='a1')
        self.change()
        self.call('SubagentStop', agent_id='unknown')
        self.assertEqual((self.count(), self.pending(), self.state()['agents']), (0, [], {}))

    def test_repeated_subagent_start_keeps_its_baseline(self):
        self.call('SubagentStart', agent_id='a1')
        self.change()
        self.call('SubagentStart', agent_id='a1')
        self.call('SubagentStop', agent_id='a1')
        self.assertEqual(self.count(), 1)

    def test_subagent_selection_change_is_not_counted(self):
        self.call('SubagentStart', agent_id='a1')
        (self.workspace / '.ascent.toml').write_text('[hook]\ninclude = ["*.md", "notes/*.md"]\n', encoding='utf-8')
        self.change('notes/a.md')
        self.call('SubagentStop', agent_id='a1')
        self.assertEqual(self.count(), 0)

    def test_subagent_events_without_agent_id_or_in_plan_mode_create_no_state(self):
        self.assertIsNone(self.call('SubagentStart'))
        self.assertIsNone(self.call('SubagentStart', agent_id=''))
        self.assertIsNone(self.call('SubagentStart', agent_id='a1', permission_mode='plan'))
        self.assertIsNone(self.call('SubagentStop', agent_id='a1', permission_mode='plan'))
        self.assertFalse(self.state_dir.exists())

    def test_state_without_subagent_entries_remains_valid(self):
        self.call('UserPromptSubmit')
        path = next(self.state_dir.glob('*/state.json'))
        data = json.loads(path.read_text())
        del data['agents']
        path.write_text(json.dumps(data))
        self.change()
        self.call('Stop')
        self.assertEqual(self.count(), 1)

    def test_subagent_edit_counted_by_parent_stop_is_not_counted_again(self):
        self.call('UserPromptSubmit')
        self.call('SubagentStart', agent_id='a1')
        self.change('child.md')
        self.call('Stop')
        self.call('SubagentStop', agent_id='a1')
        self.assertEqual(self.count(), 1)
        self.call('UserPromptSubmit', 't2')
        self.call('Stop', 't2')
        self.assertEqual(self.count(), 1)

    def test_running_subagent_edit_before_turn_baseline_is_counted_with_turn(self):
        self.call('UserPromptSubmit')
        self.call('SubagentStart', agent_id='a1')
        self.call('Stop')
        self.change('gap.md')
        self.call('UserPromptSubmit', 't2')
        self.call('Stop', 't2')
        self.assertEqual((self.count(), self.pending()), (1, ['gap.md']))
        self.call('SubagentStop', agent_id='a1')
        self.assertEqual(self.count(), 1)

    def test_carried_paths_count_when_turn_selection_changes(self):
        self.call('UserPromptSubmit')
        self.call('SubagentStart', agent_id='a1')
        self.change('child.md')
        self.call('SubagentStop', agent_id='a1')
        (self.workspace / '.ascent.toml').write_text('[hook]\ninclude = ["*.md", "notes/*.md"]\n', encoding='utf-8')
        self.call('Stop')
        self.assertEqual((self.count(), self.pending()), (1, ['child.md']))

    def test_paths_handed_to_open_turn_are_pending_without_stop(self):
        self.call('UserPromptSubmit')
        self.call('SubagentStart', agent_id='a1')
        self.change('child.md')
        self.call('SubagentStop', agent_id='a1')
        report = self.diagnose()[1]
        self.assertEqual((report['changed_turns'], report['pending_paths']), (0, ['child.md']))

    def test_same_path_handover_preserves_a_counted_change_until_dispatch(self):
        self.call('SubagentStart', session='background', agent_id='one', interval=1)
        self.change('file.md', 'first')
        self.call('SubagentStop', session='background', agent_id='one', interval=1)
        self.call('UserPromptSubmit', session='parent', interval=1)
        self.call('SubagentStart', session='parent', agent_id='two', interval=1)
        self.change('file.md', 'second')
        self.call('SubagentStop', session='parent', agent_id='two', interval=1)
        self.call('UserPromptSubmit', session='idle', interval=1)
        output = self.call('Stop', session='idle', interval=1)
        self.assertIsNotNone(output)
        self.assertIn('Changed: ["file.md"]', output['reason'])
        self.assertEqual(self.diagnose(['--interval', '1'])[1]['pending_paths'], ['file.md'])
        output = self.call('Stop', session='parent', interval=1)
        self.assertIn('Changed: ["file.md"]', output['reason'])
        self.assertEqual(self.state()['turns'], 2)
        self.assertEqual(self.diagnose(['--interval', '1'])[1]['pending_paths'], [])

    def test_unrelated_count_does_not_dispatch_an_open_turn_handover(self):
        self.call('UserPromptSubmit', interval=1)
        self.call('SubagentStart', agent_id='child', interval=1)
        self.change('child.md')
        self.call('SubagentStop', agent_id='child', interval=1)
        self.call('UserPromptSubmit', session='other', interval=1)
        self.change('other.md')
        output = self.call('Stop', session='other', interval=1)
        self.assertIn('Changed: ["other.md"]', output['reason'])
        self.assertEqual(self.diagnose(['--interval', '1'])[1]['pending_paths'], ['child.md'])

    def hooks_file(self, text, **instructions):
        folder = self.base / 'config'
        folder.mkdir(exist_ok=True)
        for name, instruction in instructions.items():
            (folder / f'{name}.txt').write_text(instruction, encoding='utf-8')
        (folder / 'hooks.toml').write_text(text, encoding='utf-8')
        return ['--hooks-file', str(folder / 'hooks.toml')]

    def turns(self, options, names, interval=None):
        """Run one changed turn per name and return each Stop's output."""
        outputs = []
        for name in names:
            self.call('UserPromptSubmit', name, interval=interval, options=options)
            self.change(f'{name}.md', name)
            outputs.append(self.call('Stop', name, interval=interval, options=options))
        return outputs

    def documents(self, output):
        return json.loads(output['reason'].split(' Documents: ', 1)[1])

    TWO_HOOKS = ('[hooks.small]\ninterval = 2\ninstruction_file = "small.txt"\n'
                 '[hooks.large]\ninterval = 4\ninstruction_file = "large.txt"\n')

    def test_hooks_due_together_share_one_request(self):
        options = self.hooks_file(self.TWO_HOOKS, small='Drop posted drafts.', large='Check summaries.')
        first, second, third, fourth = self.turns(options, ['a', 'b', 'c', 'd'])
        self.assertIsNone(first)
        self.assertIsNone(third)
        self.assertTrue(second['reason'].startswith(
            HOOK.HOOKS_REQUEST_OPENING + ' ' + HOOK.DEFAULT_GUIDANCE + ' ' + HOOK.HOOKS_LABEL
            + ' Hook "small": Drop posted drafts. '
            + HOOK.REQUEST_LIMITS + ' ' + HOOK.HOOK_INSTRUCTIONS_LIMIT + ' Workspace: '))
        self.assertNotIn('Check summaries.', second['reason'])
        self.assertEqual(self.documents(second), {'a.md': {'small': ['changed']}, 'b.md': {'small': ['changed']}})
        # The rarer hook lists what the frequent one already listed, and each
        # document appears once with every hook that selected it.
        self.assertIn(' Hook "small": Drop posted drafts. Hook "large": Check summaries. ', fourth['reason'])
        self.assertEqual(self.documents(fourth), {
            'a.md': {'large': ['changed']}, 'b.md': {'large': ['changed']},
            'c.md': {'small': ['changed'], 'large': ['changed']},
            'd.md': {'small': ['changed'], 'large': ['changed']},
        })
        state = self.state()
        self.assertEqual((state['turns'], state['changes']), (4, {}))
        self.assertEqual(state['last_request']['paths'], ['a.md', 'b.md', 'c.md', 'd.md'])
        self.assertEqual(state['last_request']['hooks']['small'], {'changed': ['c.md', 'd.md'], 'removed': []})
        self.assertEqual(self.diagnose(options)[1]['guidance'], 'default+user')

    def test_delegation_applies_once_to_the_combined_pass(self):
        options = self.hooks_file('[hooks.local]\ninterval = 1\ndelegate = false\n'
                                  '[hooks.review]\ninterval = 2\ndelegate = true\n'
                                  'expand = "backlinks"\nextra_budget_kib = 1\n'
                                  '[hooks.audit]\ninterval = 4\ndelegate = true\n')
        self.linked_records()
        first = self.turn(options, 'a', {'docs/log.md': 'second'})
        self.assertTrue(first['reason'].startswith(HOOK.HOOKS_REQUEST_OPENING))
        second, third, fourth = self.turns(options, ['b', 'c', 'd'])
        self.assertTrue(third['reason'].startswith(HOOK.HOOKS_REQUEST_OPENING))
        for output in (second, fourth):
            self.assertIn('delegate this entire pass once to one subagent', output['reason'])
            self.assertIn('without further delegation', output['reason'])
            self.assertTrue(output['reason'].startswith(HOOK.DELEGATION_REQUEST + ' ' + HOOK.HOOKS_REQUEST_OPENING))
            self.assertEqual(output['reason'].count(HOOK.DELEGATION_REQUEST), 1)
            self.assertIn(HOOK.REQUEST_LIMITS, output['reason'])
        self.assertIn(HOOK.ADDITION_LIMITS, second['reason'])
        self.assertEqual(self.documents(second)['README.md'], {'review': [{'links_to': ['docs/log.md']}]})
        self.assertEqual(set(self.documents(fourth)['d.md']), {'local', 'review', 'audit'})
        self.assertIsNone(self.call('Stop', 'd', interval=None, options=options))
        report = self.diagnose(options)[1]
        self.assertTrue(report['hooks']['review']['delegate'])
        self.assertEqual(report['changed_turns'], 4)

    def test_empty_due_hook_cannot_delegate_another_hooks_records(self):
        options = self.hooks_file('[hooks.local]\ninterval = 2\n[hooks.review]\ninterval = 1\ndelegate = true\n')
        self.turn(options, 'first', {'one.md': 'one'})
        # A second registration advances the shared count with a path
        # excluded before the next dispatch. Only local still has work.
        self.turns((), ['tmp'], interval=9)
        (self.workspace / '.ascent.toml').write_text('[hook]\nexclude = ["tmp.md"]\n')
        output = self.turn(options, 'idle')
        self.assertEqual(self.documents(output), {'one.md': {'local': ['changed']}})
        self.assertNotIn(HOOK.DELEGATION_REQUEST, output['reason'])
        self.assertEqual(self.diagnose(options)[1]['hooks']['review']['next_boundary'], 3)

    def test_delegation_on_claude_removal_keeps_instructions_and_limits(self):
        (self.workspace / '.ascent.toml').write_text('[hook]\ninstruction = "Keep dates."\n')
        options = self.hooks_file('[hooks.check]\ninterval = 1\ndelegate = true\ninstruction_file = "check.txt"\n',
                                  check='Verify summaries.')
        gone = self.change('gone.md')
        event = {'session_id': 'claude', 'prompt_id': 'one', 'cwd': str(self.workspace)}
        self.raw(json.dumps(dict(event, hook_event_name='UserPromptSubmit')), None, options)
        gone.unlink()
        output = self.raw(json.dumps(dict(event, hook_event_name='Stop')), None, options)
        self.assertTrue(output['reason'].startswith(HOOK.DELEGATION_REQUEST))
        self.assertIn('Keep dates.', output['reason'])
        self.assertIn('Verify summaries.', output['reason'])
        self.assertIn(HOOK.WORKSPACE_AND_HOOKS_LIMIT, output['reason'])
        self.assertEqual(self.documents(output), {'gone.md': {'check': ['removed']}})

    def test_hooks_list_removed_documents_and_follow_the_workspace_instruction(self):
        (self.workspace / '.ascent.toml').write_text('[hook]\ninstruction = "Keep a dated changelog."\n')
        gone = self.change('gone.md')
        options = self.hooks_file('[hooks.only]\ninterval = 1\ninstruction_file = "only.txt"\n', only='Check links.')
        self.call('UserPromptSubmit', interval=None, options=options)
        gone.unlink()
        output = self.call('Stop', interval=None, options=options)
        self.assertTrue(output['reason'].startswith(
            HOOK.HOOKS_REQUEST_OPENING + ' Workspace instruction from .ascent.toml: Keep a dated changelog. '
            + HOOK.HOOKS_LABEL + ' Hook "only": Check links. '
            + HOOK.REQUEST_LIMITS + ' ' + HOOK.WORKSPACE_AND_HOOKS_LIMIT + ' Workspace: '))
        self.assertEqual(self.documents(output), {'gone.md': {'only': ['removed']}})
        self.assertEqual(self.state()['last_request']['removed'], ['gone.md'])
        self.assertEqual(self.diagnose(options)[1]['guidance'], 'workspace+user')

    def test_hook_without_instruction_adds_only_its_documents(self):
        options = self.hooks_file('[hooks.plain]\ninterval = 1\n')
        output = self.turns(options, ['a'])[0]
        self.assertTrue(output['reason'].startswith(
            HOOK.HOOKS_REQUEST_OPENING + ' ' + HOOK.DEFAULT_GUIDANCE + ' ' + HOOK.REQUEST_LIMITS + ' Workspace: '))
        self.assertNotIn(HOOK.HOOKS_LABEL, output['reason'])
        self.assertEqual(self.documents(output), {'a.md': {'plain': ['changed']}})
        self.assertEqual(self.diagnose(options)[1]['guidance'], 'default')

    def test_late_request_keeps_the_next_boundary(self):
        self.turns((), ['a'], interval=2)
        # Two subagent runs that outlive their parent's turn pass the boundary at 2 before any Stop.
        for agent in ('one', 'two'):
            self.call('SubagentStart', agent_id=agent, interval=2)
            self.change(f'{agent}.md')
            self.call('SubagentStop', agent_id=agent, interval=2)
        self.call('UserPromptSubmit', 'idle', interval=2)
        late = self.call('Stop', 'idle', interval=2)
        self.assertEqual(self.state()['last_request']['changed_turns'], 3)
        self.assertIn('Changed: ["a.md", "one.md", "two.md"]', late['reason'])
        # The request sent at 3 was due at 2, so the next one is due at 4, not at 5.
        output = self.turns((), ['b'], interval=2)[0]
        self.assertIn('Changed: ["b.md"]', output['reason'])
        self.assertEqual(self.state()['last_request']['changed_turns'], 4)

    def test_added_hook_starts_at_its_last_boundary(self):
        options = self.hooks_file('[hooks.small]\ninterval = 2\n')
        self.turns(options, ['a', 'b', 'c'])
        options = self.hooks_file('[hooks.small]\ninterval = 2\n[hooks.large]\ninterval = 4\n[hooks.odd]\ninterval = 3\n')
        hooks = self.diagnose(options)[1]['hooks']
        self.assertEqual([(name, hooks[name]['since'], hooks[name]['next_boundary']) for name in hooks],
                         [('small', 2, 4), ('large', 0, 4), ('odd', 3, 6)])
        output = self.turns(options, ['d'])[0]
        # The new hook lists the changes that the state still holds for other hooks.
        self.assertEqual(self.documents(output), {'c.md': {'small': ['changed'], 'large': ['changed']},
                                                  'd.md': {'small': ['changed'], 'large': ['changed']}})
        self.assertEqual(self.diagnose(options)[1]['hooks']['odd']['pending_paths'], ['d.md'])

    def test_edited_interval_uses_the_boundaries_since_the_last_request(self):
        options = self.hooks_file('[hooks.only]\ninterval = 5\n')
        self.assertEqual(self.turns(options, ['a', 'b', 'c']), [None, None, None])
        options = self.hooks_file('[hooks.only]\ninterval = 2\n')
        self.call('UserPromptSubmit', 'idle', interval=None, options=options)
        output = self.call('Stop', 'idle', interval=None, options=options)
        self.assertEqual(sorted(self.documents(output)), ['a.md', 'b.md', 'c.md'])
        # The request at 3 lies in the cycle that started at 2, so the next boundary is 4.
        self.assertEqual(self.diagnose(options)[1]['hooks']['only']['next_boundary'], 4)

    def test_hooks_of_other_registrations_keep_their_schedules(self):
        options = self.hooks_file('[hooks.rare]\ninterval = 3\n')
        self.turns(options, ['a'])
        # Another host's registration, with the single hook, shares the count but not the hook.
        output = self.turns((), ['b'], interval=2)[0]
        self.assertIn('Changed: ["a.md", "b.md"]', output['reason'])
        state = self.state()
        self.assertEqual({name: schedule['since'] for name, schedule in state['hooks'].items()},
                         {'rare': 0, '--interval': 2})
        self.assertEqual(state['changes'], {'a.md': 1, 'b.md': 2})
        output = self.turns(options, ['c'])[0]
        self.assertEqual(sorted(self.documents(output)), ['a.md', 'b.md', 'c.md'])

    def test_unused_hook_schedules_expire(self):
        options = self.hooks_file('[hooks.old]\ninterval = 9\n')
        self.turns(options, ['a'])
        path = next(self.state_dir.glob('*/state.json'))
        data = json.loads(path.read_text())
        data['hooks']['old']['seen'] -= 31 * 86400
        path.write_text(json.dumps(data))
        self.turns((), ['b'], interval=9)
        self.assertEqual(list(self.state()['hooks']), ['--interval'])

    def test_idle_workspace_expires_schedule_before_reactivating_same_hook(self):
        self.budgeted_records()
        options = self.hooks_file(self.BACKLINKS)
        self.turn(options, 'one', {'docs/log.md': 'second'})
        self.call('SubagentStart', agent_id='child', interval=None, options=options)
        self.change('late.md')
        self.call('SubagentStop', agent_id='child', interval=None, options=options)
        path = next(self.state_dir.glob('*/state.json'))
        data = self.state()
        self.assertTrue(data['hooks']['only']['deferred'])
        data['hooks']['only']['seen'] -= 31 * 86400
        path.write_text(json.dumps(data))
        schedule = self.diagnose(options)[1]['hooks']['only']
        self.assertEqual((schedule['since'], schedule['next_boundary'], schedule['deferred']), (2, 3, []))
        self.assertIsNone(self.turn(options, 'reopen'))
        self.assertNotIn('deferred', self.state()['hooks']['only'])

    def test_version_1_uncounted_handover_waits_for_the_parent(self):
        options = self.hooks_file(self.BACKLINKS)
        self.call('UserPromptSubmit', session='parent')
        path = next(self.state_dir.glob('*/state.json'))
        sessions = self.state()['sessions']
        sessions['parent']['carried'] = ['child.md']
        self.change('child.md')
        path.write_text(json.dumps({'version': 1, 'workspace': str(self.workspace.resolve()), 'count': 0,
                                    'pending': ['child.md'], 'sessions': sessions, 'agents': {}}))
        other = self.turn(options, 'other', {'other.md': 'new'})
        self.assertEqual(self.documents(other), {'other.md': {'only': ['changed']}})
        self.assertEqual(self.diagnose(options)[1]['pending_paths'], ['child.md'])
        parent = self.call('Stop', session='parent', interval=None, options=options)
        self.assertEqual(self.documents(parent)['child.md'], {'only': ['changed']})
        self.assertEqual(self.state()['turns'], 2)

    def test_empty_due_hook_preserves_last_dispatched_request(self):
        options = self.hooks_file(self.BACKLINKS)
        self.turn(options, 'first', {'one.md': 'one'})
        first = self.state()['last_request']
        self.turns((), ['tmp'], interval=9)
        (self.workspace / '.ascent.toml').write_text('[hook]\nexclude = ["tmp.md"]\n')
        self.assertIsNone(self.turn(options, 'idle'))
        report = self.diagnose(options)[1]
        self.assertEqual(report['hooks']['only']['next_boundary'], 3)
        self.assertEqual(self.state()['last_request'], first)

    def test_waiting_links_can_fit_in_separate_requests(self):
        options = self.hooks_file(self.BACKLINKS)
        self.change('a.md', '[x](x.md)'.ljust(700))
        self.change('b.md', '[x](x.md) [y](y.md)'.ljust(400))
        self.turn(options, 'first', {'x.md': 'x' * 500, 'y.md': 'y' * 500})
        self.assertEqual(self.state()['hooks']['only']['deferred'], [['b.md', 'x.md'], ['b.md', 'y.md']])
        for source in ('x.md', 'y.md'):
            output = self.turn(options, source, {'other.md': source})
            self.assertEqual(self.documents(output), {
                'b.md': {'only': [{'links_to': [source]}]},
                source: {'only': [{'context_for': ['b.md']}]},
                'other.md': {'only': ['changed']},
            })
            self.assertEqual(self.state()['last_request']['hooks']['only']['extra_bytes'], 900)
        self.assertNotIn('deferred', self.state()['hooks']['only'])

    def test_waiting_link_with_oversized_source_keeps_other_checks(self):
        options = self.hooks_file(self.BACKLINKS)
        self.change('a.md', '[x](x.md)'.ljust(700))
        self.change('b.md', '[x](x.md) [y](y.md) [z](z.md)'.ljust(400))
        self.turn(options, 'first', {'x.md': 'x' * 700, 'y.md': 'y' * 500})
        output = self.turn(options, 'next', {'z.md': 'new'})
        self.assertEqual(self.documents(output), {
            'b.md': {'only': [{'links_to': ['y.md', 'z.md']}]},
            'y.md': {'only': [{'context_for': ['b.md']}]},
            'z.md': {'only': ['changed']},
        })
        self.assertEqual(self.state()['hooks']['only']['oversized'], ['b.md'])
        self.assertNotIn('deferred', self.state()['hooks']['only'])

    def test_backlinks_in_list_paragraphs_and_code(self):
        self.change('ordered.md', '1. Status\n\n    [log](log.md)')
        self.change('bullet.md', '- Status\n\n    [log](log.md)')
        self.change('nested.md', '- Status\n  - Details\n\n      [log](log.md)')
        self.change('example.md', '1. Status\n\n       [example](log.md)')
        self.change('heading.md', '# Examples\n    [example](log.md)')
        self.change('fenced.md', '- ~~~\n  [example](log.md)\n  ~~~')
        options = self.hooks_file(self.BACKLINKS)
        output = self.turn(options, 'edit', {'log.md': 'new'})
        self.assertEqual(self.documents(output), {
            'log.md': {'only': ['changed']},
            'bullet.md': {'only': [{'links_to': ['log.md']}]},
            'nested.md': {'only': [{'links_to': ['log.md']}]},
            'ordered.md': {'only': [{'links_to': ['log.md']}]},
        })

    def test_local_links_ignore_examples_and_link_titles(self):
        examples = {
            'nested label': ('[log [v2]](log.md)', ['log.md']),
            'link title': ('[real](log.md "see [fake](bad.md)")', ['log.md']),
            'unmatched backtick': ('literal `\n\n[real](log.md)\n\n`example`', ['log.md']),
            'quoted fence': ('> ~~~\n> [example](bad.md)\n> ~~~\n[real](log.md)', ['log.md']),
            'indented code': ('    [example](bad.md)\n\n[real](log.md)', ['log.md']),
            'quoted fence ends': ('> ~~~\n> [example](bad.md)\n[real](log.md)', ['log.md']),
            'continued paragraph': ('First line\n    [real](log.md)', ['log.md']),
            'image': ('![example](bad.md) [real](log.md)', ['log.md']),
        }
        for name, (body, expected) in examples.items():
            with self.subTest(name=name):
                self.assertEqual(HOOK.local_links('index.md', body.encode()), expected)

    def test_version_1_state_is_carried_into_the_shared_count(self):
        self.call('UserPromptSubmit')
        path = next(self.state_dir.glob('*/state.json'))
        for count, pending in ((3, ['old.md']), (0, ['handed.md'])):
            with self.subTest(count=count):
                self.change(pending[0], 'earlier')
                path.write_text(json.dumps({'version': 1, 'workspace': str(self.workspace.resolve()), 'count': count,
                                            'pending': pending, 'sessions': {}, 'agents': {}}))
                report = self.diagnose()[1]
                self.assertEqual((report['changed_turns'], report['pending_paths']), (count, pending))
                self.assertEqual(json.loads(path.read_text())['version'], 1)
                turn = f'after-{count}'
                self.call('UserPromptSubmit', turn)
                self.change('new.md', turn)
                output = self.call('Stop', turn, interval=count + 1)
                self.assertIn('Changed: ' + json.dumps(sorted(['new.md', pending[0]])), output['reason'])
                state = self.state()
                self.assertEqual((state['version'], state['turns']), (2, count + 1))
                self.assertNotIn('upgraded', state)
                self.assertNotIn('count', state)

    def test_version_1_count_past_the_interval_is_still_due(self):
        self.call('UserPromptSubmit')
        path = next(self.state_dir.glob('*/state.json'))
        data = json.loads(path.read_text())
        self.change('waiting.md')
        self.call('UserPromptSubmit', 'two')
        session = self.state()['sessions']
        path.write_text(json.dumps({'version': 1, 'workspace': data['workspace'], 'count': 5,
                                    'pending': ['waiting.md'], 'sessions': session, 'agents': {}}))
        output = self.call('Stop', 'two')
        self.assertIn('Changed: ["waiting.md"]', output['reason'])

    def test_hooks_file_replaces_the_single_hook_options(self):
        options = self.hooks_file('[hooks.only]\ninterval = 1\n')
        for extra in (['--interval', '1'], self.instruction_file('Restate the answer.')):
            with self.subTest(extra=extra[0]):
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), '--state-dir', str(self.state_dir), *options, *extra],
                    input=json.dumps({'hook_event_name': 'UserPromptSubmit', 'session_id': 's1', 'turn_id': 't1',
                                      'cwd': str(self.workspace)}), capture_output=True, text=True, timeout=8)
                self.assertEqual((result.returncode, result.stdout), (0, ''))
                self.assertIn('Ascent observer skipped (ValueError).', result.stderr)
                self.assertFalse(self.state_dir.exists())
                result, report = self.diagnose(options + extra)
                self.assertEqual((result.returncode, report['stage']), (1, 'options'))

    def test_invalid_hooks_file_fails_open(self):
        def instruction(text):
            return lambda: self.hooks_file('[hooks.only]\ninterval = 1\ninstruction_file = "only.txt"\n', only=text)
        cases = [
            ('relative', 'ValueError', lambda: ['--hooks-file', 'hooks.toml']),
            ('missing', 'FileNotFoundError', lambda: ['--hooks-file', str(self.base / 'absent.toml')]),
            ('directory', 'ValueError', lambda: ['--hooks-file', str(self.base)]),
            ('invalid toml', 'TOMLDecodeError', lambda: self.hooks_file('[hooks.only\n')),
            ('no hooks', 'ValueError', lambda: self.hooks_file('')),
            ('empty table', 'ValueError', lambda: self.hooks_file('[hooks]\n')),
            ('other table', 'ValueError', lambda: self.hooks_file('[hooks.only]\ninterval = 1\n[hook]\n')),
            ('too many', 'ValueError', lambda: self.hooks_file(
                ''.join(f'[hooks.h{n}]\ninterval = 1\n' for n in range(HOOK.MAX_HOOKS + 1)))),
            ('bad name', 'ValueError', lambda: self.hooks_file('[hooks."--interval"]\ninterval = 1\n')),
            ('unknown setting', 'ValueError', lambda: self.hooks_file('[hooks.only]\ninterval = 1\nintervals = 2\n')),
            ('integer delegate', 'ValueError', lambda: self.hooks_file('[hooks.only]\ninterval = 1\ndelegate = 1\n')),
            ('string delegate', 'ValueError', lambda: self.hooks_file('[hooks.only]\ninterval = 1\ndelegate = "true"\n')),
            ('no interval', 'ValueError', lambda: self.hooks_file('[hooks.only]\n')),
            ('zero interval', 'ValueError', lambda: self.hooks_file('[hooks.only]\ninterval = 0\n')),
            ('boolean interval', 'ValueError', lambda: self.hooks_file('[hooks.only]\ninterval = true\n')),
            ('oversized', 'ValueError', lambda: self.hooks_file(
                '[hooks.only]\ninterval = 1\n' + '#' * HOOK.MAX_HOOKS_FILE)),
            ('missing instruction', 'FileNotFoundError', lambda: self.hooks_file(
                '[hooks.only]\ninterval = 1\ninstruction_file = "absent.txt"\n')),
            ('non-string instruction', 'ValueError', lambda: self.hooks_file(
                '[hooks.only]\ninterval = 1\ninstruction_file = 1\n')),
            ('blank instruction', 'ValueError', instruction(' \n')),
            ('long instruction', 'ValueError', instruction('x' * (HOOK.MAX_INSTRUCTION + 1))),
        ]
        for name, error, make_options in cases:
            with self.subTest(case=name):
                options = make_options()
                result, report = self.diagnose(options)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual((report['stage'], report['error']), ('hooks-file', error))
                self.assertIsNone(self.call('UserPromptSubmit', interval=None, options=options))
                self.change(text=name)
                self.assertIsNone(self.call('Stop', interval=None, options=options))
                self.assertFalse(self.state_dir.exists())

    def test_invalid_hooks_file_preserves_state_until_repaired(self):
        options = self.hooks_file('[hooks.only]\ninterval = 2\n')
        self.turns(options, ['a'])
        before = next(self.state_dir.glob('*/state.json')).read_bytes()
        broken = self.hooks_file('[hooks.only]\ninterval = 0\n')
        self.assertEqual(self.turns(broken, ['b']), [None])
        self.assertEqual(next(self.state_dir.glob('*/state.json')).read_bytes(), before)
        options = self.hooks_file('[hooks.only]\ninterval = 2\n')
        output = self.turns(options, ['c'])[0]
        self.assertEqual(sorted(self.documents(output)), ['a.md', 'c.md'])

    def test_hooks_file_is_not_read_outside_workspaces(self):
        elsewhere = self.base / 'elsewhere'
        elsewhere.mkdir()
        result = subprocess.run(
            [sys.executable, str(SCRIPT), '--state-dir', str(self.state_dir),
             '--hooks-file', str(self.base / 'absent.toml')],
            input=json.dumps({'hook_event_name': 'UserPromptSubmit', 'session_id': 's1', 'turn_id': 't1',
                              'cwd': str(elsewhere)}), capture_output=True, text=True, timeout=8)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))

    def test_hook_instructions_resolve_beside_the_hooks_file_or_from_home(self):
        home = self.base / 'home'
        home.mkdir()
        (home / 'shared.txt').write_text('From home.\n', encoding='utf-8')
        options = self.hooks_file('[hooks.near]\ninterval = 1\ninstruction_file = "near.txt"\n'
                                  '[hooks.far]\ninterval = 1\ninstruction_file = "~/shared.txt"\n', near='Beside the file.')
        with patch.dict(os.environ, {'HOME': str(home), 'USERPROFILE': str(home)}):
            output = self.turns(options, ['a'])[0]
        self.assertIn(' Hook "near": Beside the file. Hook "far": From home. ', output['reason'])

    def test_long_hook_request_points_to_the_full_lists(self):
        options = self.hooks_file('[hooks.only]\ninterval = 1\n')
        self.call('UserPromptSubmit', interval=None, options=options)
        for n in range(HOOK.MAX_LISTED + 1):
            self.change(f'part-{n:02}.md')
        output = self.call('Stop', interval=None, options=options)
        self.assertEqual(len(self.documents(output.copy() | {
            'reason': output['reason'].split('. Full lists are in last_request of ')[0]})), HOOK.MAX_LISTED)
        self.assertIn('. Full lists are in last_request of ', output['reason'])
        self.assertEqual(len(self.state()['last_request']['paths']), HOOK.MAX_LISTED + 1)

    def test_diagnostics_report_each_hook_schedule(self):
        options = self.hooks_file(self.TWO_HOOKS, small='Drop posted drafts.', large='Check summaries.')
        self.turns(options, ['a', 'b', 'c'])
        report = self.diagnose(options)[1]
        self.assertNotIn('interval', report)
        self.assertEqual((report['changed_turns'], report['pending_paths']), (3, ['a.md', 'b.md', 'c.md']))
        self.assertEqual(report['hooks'], {
            'small': {'interval': 2, 'instruction': True, 'since': 2, 'next_boundary': 4, 'pending_paths': ['c.md'],
                      'expand': 'none'},
            'large': {'interval': 4, 'instruction': True, 'since': 0, 'next_boundary': 4,
                      'pending_paths': ['a.md', 'b.md', 'c.md'], 'expand': 'none'},
        })
        self.assertEqual(report['last_request']['hooks'], {'small': {'changed': ['a.md', 'b.md'], 'removed': []}})
        self.assertNotIn('Drop posted drafts.', json.dumps(report))
        single = self.diagnose()[1]
        self.assertEqual((single['interval'], list(single['hooks'])), (5, ['--interval']))

    def test_local_links_resolve_markdown_targets_inside_the_workspace(self):
        text = '\n'.join([
            'See [the log](log.md#today), [the entry](../README.md), and [a folder](sub/).',
            '[spaced](<with space.md> "title") and [encoded](with%20percent.md?plain=1)',
            '[site](https://example.com/page.md) [mail](mailto:someone@example.com) [drive](C:/notes.md)',
            '[absolute](/srv/notes.md) [outside](../../elsewhere.md) [image](figure.png)',
            '[reference]: ./deep/../reference.md',
            '   [indented]: <angle reference.md>',
            '```markdown',
            '[example](in-code.md)',
            '```',
            '~~~~',
            '```',
            '[example](in-tilde-code.md)',
            '~~~~',
            '[after](after.md)',
        ])
        self.assertEqual(HOOK.local_links('docs/index.md', text.encode()), [
            'README.md', 'docs/after.md', 'docs/angle reference.md', 'docs/log.md', 'docs/reference.md',
            'docs/with percent.md', 'docs/with space.md'])
        self.assertEqual(HOOK.local_links('index.md', b'[up](../README.md) [here](./notes.md)'), ['notes.md'])
        self.assertEqual(HOOK.local_links('index.md', b'\xff[here](notes.md)'), [])
        many = ''.join(f'[n](n{n:04}.md)' for n in range(HOOK.MAX_LINKS + 1)).encode()
        self.assertEqual(len(HOOK.local_links('index.md', many)), HOOK.MAX_LINKS)

    def test_local_links_require_complete_links_outside_code_spans(self):
        text = '\n'.join([
            '[log](log(v2).md) [nested](dir(a(b))/file.md#part "title")',
            r'[escaped](one\(two\).md) [literal](part\).md)',
            r'[reference]: ref\(1\).md',
            '`[code](inline.md)` and ``[example](double.md) ` tick`` [real](real.md)',
            'Missing opener](orphan.md) [no close](missing.md',
            '[bad](<angle.md> [unbalanced](log(v2.md) [bad title](title.md "open)',
            r'\[example](escaped-label.md) [end](end.md)',
        ])
        self.assertEqual(HOOK.local_links('index.md', text.encode()), [
            'dir(a(b))/file.md', 'end.md', 'log(v2).md', 'one(two).md', 'part).md', 'real.md', 'ref(1).md'])

    def turn(self, options, turn, edits=None, remove=()):
        self.call('UserPromptSubmit', turn, interval=None, options=options)
        for name, text in (edits or {}).items():
            self.change(name, text)
        for name in remove:
            (self.workspace / name).unlink()
        return self.call('Stop', turn, interval=None, options=options)

    def linked_records(self):
        self.change('README.md', '# Sample\n\nSee [the log](docs/log.md#today).\n')
        self.change('docs/index.md', '[log]: log.md\n[up](../README.md)\n')
        self.change('docs/log.md', 'first')
        self.change('plain.md', 'no links')

    BACKLINKS = '[hooks.only]\ninterval = 1\nexpand = "backlinks"\nextra_budget_kib = 1\n'

    def test_backlink_hook_adds_unchanged_documents_that_link_to_a_change(self):
        self.linked_records()
        options = self.hooks_file('[hooks.small]\ninterval = 1\n'
                                  '[hooks.medium]\ninterval = 2\nexpand = "backlinks"\nextra_budget_kib = 1\n')
        first = self.turn(options, 'one', {'docs/log.md': 'second'})
        self.assertEqual(self.documents(first), {'docs/log.md': {'small': ['changed']}})
        self.assertNotIn(HOOK.ADDITION_LIMITS, first['reason'])
        # Only the backlink hook adds the unchanged documents, also when both hooks share the request.
        second = self.turn(options, 'two', {'plain.md': 'still no links'})
        self.assertEqual(self.documents(second), {
            'README.md': {'medium': [{'links_to': ['docs/log.md']}]},
            'docs/index.md': {'medium': [{'links_to': ['docs/log.md']}]},
            'docs/log.md': {'medium': ['changed']},
            'plain.md': {'small': ['changed'], 'medium': ['changed']},
        })
        self.assertIn(HOOK.REQUEST_LIMITS + ' ' + HOOK.ADDITION_LIMITS + ' Workspace: ', second['reason'])
        request = self.state()['last_request']
        self.assertEqual(request['paths'], ['README.md', 'docs/index.md', 'docs/log.md', 'plain.md'])
        sizes = sum((self.workspace / name).stat().st_size for name in ('README.md', 'docs/index.md'))
        self.assertEqual(request['hooks']['medium'], {
            'changed': ['docs/log.md', 'plain.md'], 'removed': [], 'context_for': {}, 'extra_bytes': sizes,
            'links_to': {'README.md': ['docs/log.md'], 'docs/index.md': ['docs/log.md']}})
        self.assertEqual(request['hooks']['small'], {'changed': ['plain.md'], 'removed': []})

    def test_dense_backlinks_leave_state_readable_for_diagnosis_and_later_turns(self):
        options = self.hooks_file(''.join(
            f'[hooks.h{i}]\ninterval = 1\nexpand = "backlinks"\nextra_budget_kib = 4096\n'
            for i in range(4)))
        sources = [f'log-{i:04}.md' for i in range(400)]
        links = ''.join(f'[x]({name})' for name in sources)
        for i in range(400):
            self.change(f'index-{i:04}.md', links)
        output = self.turn(options, 'dense', dict.fromkeys(sources, 'changed'))
        self.assertIn('Full lists are in last_request', output['reason'])
        self.assertLessEqual(next(self.state_dir.glob('*/state.json')).stat().st_size, 8 * 1024 * 1024)
        result, report = self.diagnose(options)
        self.assertEqual(result.returncode, 0, report.get('stage'))
        self.assertEqual(len(report['last_request']['paths']), 800)
        self.assertEqual(len(report['last_request']['hooks']), 4)
        for listing in report['last_request']['hooks'].values():
            self.assertEqual(listing['changed'], sources)
            self.assertEqual(listing['extra_bytes'], 400 * len(links))
            self.assertEqual(listing['link_groups'], [
                {'documents': [f'index-{i:04}.md' for i in range(400)], 'links_to': sources}])
        self.assertIsNotNone(self.turn(options, 'later', {'another.md': 'later'}))
        self.assertEqual(self.state()['turns'], 2)

    def test_distinct_backlinks_wait_when_saved_metadata_budget_runs_out(self):
        hook = HOOK.Hook('only', 1, expand='backlinks', budget=1024)
        entries = {'a.md': [20, 0, '', ['one.md']], 'b.md': [20, 0, '', ['two.md']]}
        schedule = {}
        listed = HOOK.add_backlinks(hook, schedule, ['one.md', 'two.md'], [], entries,
                                    set(entries), lambda name: True, metadata_budget=90)
        self.assertEqual(listed['links_to'], {'a.md': ['one.md']})
        self.assertEqual(listed['extra_bytes'], 20)
        self.assertEqual(schedule['deferred'], [['b.md', 'two.md']])

    def test_oversized_state_does_not_replace_the_previous_observation(self):
        self.call('UserPromptSubmit')
        path = next(self.state_dir.glob('*/state.json'))
        previous = path.read_bytes()
        with patch.object(HOOK, 'MAX_STATE_BYTES', len(previous)):
            args = SimpleNamespace(state_dir=self.state_dir, include=None, interval=1)
            self.change('new.md')
            event = dict(cwd=str(self.workspace), session_id='s1', turn_id='t1', hook_event_name='Stop')
            with self.assertRaisesRegex(ValueError, 'workspace state exceeds limits'):
                HOOK.handle(event, args)
        self.assertEqual(path.read_bytes(), previous)
        self.assertIsNotNone(self.call('Stop', interval=1))

    def test_backlinks_reach_references_to_a_removed_document(self):
        self.linked_records()
        output = self.turn(self.hooks_file(self.BACKLINKS), 'one', remove=['docs/log.md'])
        self.assertEqual(self.documents(output), {
            'README.md': {'only': [{'links_to': ['docs/log.md']}]},
            'docs/index.md': {'only': [{'links_to': ['docs/log.md']}]},
            'docs/log.md': {'only': ['removed']},
        })
        self.assertEqual(self.state()['last_request']['removed'], ['docs/log.md'])

    def test_changed_documents_are_not_added_as_backlinks(self):
        self.linked_records()
        output = self.turn(self.hooks_file(self.BACKLINKS), 'one',
                           {'docs/log.md': 'second', 'README.md': 'Now see [the log](docs/log.md).'})
        self.assertEqual(self.documents(output)['README.md'], {'only': ['changed']})

    def test_workspace_limits_the_unchanged_documents_a_hook_may_add(self):
        self.linked_records()
        marker = self.workspace / '.ascent.toml'
        marker.write_text('[hook]\nunchanged_include = ["docs/*.md"]\n')
        options = self.hooks_file(self.BACKLINKS)
        output = self.turn(options, 'one', {'docs/log.md': 'second'})
        self.assertEqual(sorted(self.documents(output)), ['docs/index.md', 'docs/log.md'])
        self.assertEqual(self.diagnose(options)[1]['unchanged_include'], ['docs/*.md'])
        marker.write_text('[hook]\nunchanged_include = []\n')
        output = self.turn(options, 'two', {'docs/log.md': 'third'})
        self.assertEqual(self.documents(output), {'docs/log.md': {'only': ['changed']}})
        marker.write_text('')
        self.assertNotIn('unchanged_include', self.diagnose(options)[1])

    def test_invalid_unchanged_include_is_a_config_error(self):
        for value in ('"*.md"', '["../outside.md"]', '[1]'):
            with self.subTest(value=value):
                (self.workspace / '.ascent.toml').write_text(f'[hook]\nunchanged_include = {value}\n')
                result, report = self.diagnose()
                self.assertEqual((result.returncode, report['stage']), (1, 'config'))
                self.assertIsNone(self.call('UserPromptSubmit'))
                self.assertFalse(self.state_dir.exists())

    def budgeted_records(self, log='first'):
        link = '[log](log.md) '
        self.change('docs/a.md', link.ljust(600, 'a'))
        self.change('docs/b.md', link.ljust(600, 'b'))
        self.change('docs/huge.md', link.ljust(2000, 'h'))
        self.change('docs/log.md', log)
        self.change('plain.md', 'no links')

    def test_additions_beyond_the_budget_wait_for_the_next_request(self):
        self.budgeted_records()
        options = self.hooks_file(self.BACKLINKS)
        first = self.turn(options, 'one', {'docs/log.md': 'second'})
        self.assertEqual(self.documents(first), {'docs/a.md': {'only': [{'links_to': ['docs/log.md']}]},
                                                 'docs/log.md': {'only': ['changed']}})
        schedule = self.diagnose(options)[1]['hooks']['only']
        self.assertEqual((schedule['expand'], schedule['extra_budget_kib']), ('backlinks', 1))
        # A document larger than the whole budget is reported, and a smaller one waits with its link.
        self.assertEqual((schedule['deferred'], schedule['oversized']),
                         ([['docs/b.md', 'docs/log.md']], ['docs/huge.md']))
        self.assertEqual(self.state()['last_request']['hooks']['only']['extra_bytes'], 600)
        # The source has left the hook's list by the next request, so it comes back as evidence.
        second = self.turn(options, 'two', {'plain.md': 'still no links'})
        self.assertEqual(self.documents(second), {
            'docs/b.md': {'only': [{'links_to': ['docs/log.md']}]},
            'docs/log.md': {'only': [{'context_for': ['docs/b.md']}]},
            'plain.md': {'only': ['changed']},
        })
        self.assertIn(HOOK.ADDITION_LIMITS, second['reason'])
        self.assertEqual(self.state()['last_request']['hooks']['only']['extra_bytes'], 606)
        schedule = self.state()['hooks']['only']
        self.assertNotIn('deferred', schedule)
        self.assertNotIn('oversized', schedule)

    def test_waiting_document_that_changed_is_only_listed_as_changed(self):
        self.budgeted_records()
        options = self.hooks_file(self.BACKLINKS)
        self.turn(options, 'one', {'docs/log.md': 'second'})
        output = self.turn(options, 'two', {'docs/b.md': 'Updated [log](log.md)'})
        self.assertEqual(self.documents(output), {'docs/b.md': {'only': ['changed']}})
        self.assertNotIn(HOOK.ADDITION_LIMITS, output['reason'])
        self.assertEqual(self.state()['last_request']['hooks']['only']['extra_bytes'], 0)
        self.assertNotIn('deferred', self.state()['hooks']['only'])

    def test_waiting_documents_keep_priority_over_newly_deferred_ones(self):
        self.budgeted_records()
        self.change('docs/c.md', '[log](log.md) '.ljust(600, 'c'))
        options = self.hooks_file(self.BACKLINKS)
        for turn, expected in enumerate('abcabc'):
            output = self.turn(options, str(turn), {'docs/log.md': str(turn)})
            self.assertEqual(set(self.documents(output)), {'docs/log.md', f'docs/{expected}.md'})

    def test_waiting_addition_gets_a_request_without_a_changed_document(self):
        self.budgeted_records()
        options = self.hooks_file(self.BACKLINKS)
        self.turn(options, 'one', {'docs/log.md': 'second'})
        # Another registration counts a turn whose document then leaves the selection.
        self.turns((), ['tmp'], interval=9)
        (self.workspace / '.ascent.toml').write_text('[hook]\nexclude = ["tmp.md"]\n')
        output = self.turn(options, 'three')
        self.assertEqual(self.documents(output), {
            'docs/b.md': {'only': [{'links_to': ['docs/log.md']}]},
            'docs/log.md': {'only': [{'context_for': ['docs/b.md']}]},
        })

    def test_waiting_pair_too_large_for_a_whole_budget_is_reported(self):
        self.budgeted_records(log='l' * 500)
        options = self.hooks_file(self.BACKLINKS)
        self.turn(options, 'one', {'docs/log.md': 'm' * 500})
        self.assertEqual(self.state()['hooks']['only']['deferred'], [['docs/b.md', 'docs/log.md']])
        output = self.turn(options, 'two', {'plain.md': 'still no links'})
        self.assertEqual(self.documents(output), {'plain.md': {'only': ['changed']}})
        schedule = self.state()['hooks']['only']
        self.assertEqual(schedule['oversized'], ['docs/b.md'])
        self.assertNotIn('deferred', schedule)

    def test_waiting_addition_is_dropped_when_its_link_or_eligibility_is_gone(self):
        cases = {
            'link removed': lambda: self.change('docs/b.md', 'no link any more'),
            'not eligible': lambda: (self.workspace / '.ascent.toml').write_text(
                '[hook]\nunchanged_include = ["docs/a.md"]\n'),
            'expansion off': lambda: self.hooks_file('[hooks.only]\ninterval = 1\n'),
        }
        for name, act in cases.items():
            with self.subTest(case=name):
                self.budgeted_records()
                options = self.hooks_file(self.BACKLINKS)
                self.turn(options, f'{name} one', {'docs/log.md': f'{name} second'})
                self.assertEqual(self.state()['hooks']['only']['deferred'], [['docs/b.md', 'docs/log.md']])
                self.call('UserPromptSubmit', f'{name} two', interval=None, options=options)
                act()
                self.change('plain.md', name)
                output = self.call('Stop', f'{name} two', interval=None, options=options)
                documents = self.documents(output)
                self.assertNotIn('docs/log.md', documents)
                self.assertEqual(documents.get('docs/b.md'), {'only': ['changed']} if name == 'link removed' else None)
                self.assertNotIn('deferred', self.state()['hooks']['only'])
                (self.workspace / '.ascent.toml').write_text('')

    def test_invalid_expansion_settings_are_hooks_file_errors(self):
        for settings in ('expand = "rotation"', 'expand = true', 'expand = "backlinks"',
                         'expand = "backlinks"\nextra_budget_kib = 0', 'extra_budget_kib = 1.5',
                         'extra_budget_kib = true'):
            with self.subTest(settings=settings):
                options = self.hooks_file(f'[hooks.only]\ninterval = 1\n{settings}\n')
                result, report = self.diagnose(options)
                self.assertEqual((result.returncode, report['stage'], report['error']), (1, 'hooks-file', 'ValueError'))
                self.assertIsNone(self.call('UserPromptSubmit', interval=None, options=options))
                self.assertFalse(self.state_dir.exists())
        # A budget may stay in the file while expansion is off.
        options = self.hooks_file('[hooks.only]\ninterval = 1\nexpand = "none"\nextra_budget_kib = 8\n')
        self.assertEqual(self.diagnose(options)[1]['hooks']['only']['expand'], 'none')

    def test_cache_keeps_each_document_links_and_replaces_entries_without_them(self):
        self.linked_records()
        self.call('UserPromptSubmit')
        cache = next(self.state_dir.glob('*/hashes-v1.json'))
        entries = json.loads(cache.read_text())
        self.assertEqual(entries['docs/index.md'][3], ['README.md', 'docs/log.md'])
        self.assertEqual(entries['plain.md'][3], [])
        # An entry written before links were kept is read again rather than trusted.
        cache.write_text(json.dumps({name: entry[:3] for name, entry in entries.items()}))
        self.call('UserPromptSubmit', 'two')
        self.assertEqual(json.loads(cache.read_text()), entries)
        # An old parser may have missed a link in a document that has not changed.
        cache.write_text(json.dumps({name: [*entry[:3], []] for name, entry in entries.items()}))
        self.call('UserPromptSubmit', 'three')
        self.assertEqual(json.loads(cache.read_text()), entries)


if __name__ == '__main__':
    unittest.main()
