import ast
from collections import defaultdict
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import tempfile
import types
import textwrap
import unittest

import test_agent_phase_transitions as phases

ROOT = Path(__file__).resolve().parents[1]


class Responses:
    def __init__(self, responses, default='No code available'):
        self.responses = iter(responses)
        self.default = default
        self.calls = []

    def invoke(self, messages):
        self.calls.append(list(messages))
        response = next(self.responses, self.default)
        if isinstance(response, Exception):
            raise response
        return phases.AIMessage(content=response, response_metadata={})


class PatchRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.file = self.repo / 'file.js'
        self.file.write_text('const value = 1;\n')
        self.git('init', '-q')
        self.git('add', 'file.js')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.test', 'commit', '-qm', 'initial')
        self.records = []
        self.ns = dict(AgentState=dict, HumanMessage=phases.HumanMessage,
                       AIMessage=phases.AIMessage, ToolMessage=phases.ToolMessage,
                       is_tool_result_message=lambda message: False,
                       ANALYZE_PROMPT='analyze', agent_logger=logging.getLogger('patch-recovery'),
                       record_api_call=lambda *args: self.records.append(args),
                       Path=Path, textwrap=textwrap,
                       settings=types.SimpleNamespace(REPO_PATH=str(self.repo)),
                       defaultdict=defaultdict, subprocess=subprocess, os=os, json=json, re=re,
                       res_dir=str(self.repo / 'output' / 'patches.json'), res_json={})
        text_tree = ast.parse((ROOT / 'utils/text_processing.py').read_text())
        exec(compile(ast.Module(body=[n for n in text_tree.body if isinstance(n, ast.FunctionDef)],
                                type_ignores=[]), 'utils/text_processing.py', 'exec'), self.ns)
        tree = ast.parse((ROOT / 'agent/core.py').read_text())
        nodes = [n for n in tree.body if
                 isinstance(n, ast.FunctionDef) and n.name in
                 {'extract_code_blocks', '_request_code_block', 'agent_node'} or
                 isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'FENCED_CODE_RE' for t in n.targets)]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'agent/core.py', 'exec'), self.ns)

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout

    def generate(self, initial, zero, variants, locations=None):
        state = dict(messages=[phases.HumanMessage(content='Fix value')], summary='',
                     locations=locations or [dict(file_path=str(self.file), start_line=1, end_line=1)],
                     location={}, suggestion='Use value 2', ready_to_locate=False,
                     ready_to_fix=True, next='Fixer', update_num=1, suggest_count=1,
                     fix_count=0, patch=None, failed_location=[], location_content='',
                     problem_statement='Fix value')
        self.ns.update(zero_llm=zero, eighty_llm=variants)
        result = self.ns['agent_node'](state, Responses([initial]), 'Fixer', 'test-model')
        return result, json.loads(Path(self.ns['res_dir']).read_text())

    def test_invalid_initial_candidate_retries_then_recovers(self):
        zero = Responses(['No fenced code', '```js\nconst value = 2;\n```'])
        variants = Responses([], default='```js\nconst value = 3;\n```')
        result, data = self.generate('#PROPOSE PATCH\n```js\nconst value = 2;\n```', zero, variants)
        self.assertEqual(result['next'], 'END')
        self.assertIn('+const value = 2;', data['combined_diffs']['variant_0'])
        self.assertEqual(len(zero.calls), 2)
        self.assertIn('fenced code block', zero.calls[1][-1].content)
        self.assertEqual(len(self.records), 11)
        self.assertEqual(self.file.read_text(), 'const value = 1;\n')
        self.assertEqual(self.git('diff'), '')

    def test_invalid_variants_fall_back_without_losing_patch(self):
        zero = Responses(['```js\nconst value = 2;\n```'])
        variants = Responses([])
        result, data = self.generate('#PROPOSE PATCH\n```js\nconst value = 2;\n```', zero, variants)
        self.assertEqual(result['next'], 'END')
        self.assertEqual(len(variants.calls), 24)
        for i in range(1, 9):
            self.assertIn('+const value = 2;', data['combined_diffs'][f'variant_{i}'])

    def test_invalid_initial_candidate_uses_valid_proposed_patch(self):
        zero = Responses([])
        result, data = self.generate('#PROPOSE PATCH\n```js\nconst value = 2;\n```', zero,
                                     Responses([], default='```js\nconst value = 3;\n```'))
        self.assertEqual(result['next'], 'END')
        self.assertEqual(len(zero.calls), 3)
        self.assertIn('+const value = 2;', data['combined_diffs']['variant_0'])

    def test_missing_proposed_block_uses_generated_code_instead_of_none(self):
        result, data = self.generate('#PROPOSE PATCH',
                                     Responses(['```js\nconst value = 2;\n```']),
                                     Responses([], default='```js\nconst value = 3;\n```'))
        self.assertIn('+const value = 2;', data['combined_diffs']['raw_patch'])
        self.assertNotIn('+None', data['combined_diffs']['raw_patch'])

    def test_partial_proposal_keeps_multiple_locations_aligned(self):
        original = 'const first = 1;\n// separator\nconst second = 1;\n'
        self.file.write_text(original)
        self.git('add', 'file.js')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.test', 'commit', '-qm', 'two locations')
        locations = [dict(file_path=str(self.file), start_line=n, end_line=n) for n in (1, 3)]
        _, data = self.generate(
            '#PROPOSE PATCH\n```js\nconst first = 2;\n```',
            Responses(['```js\nconst first = 2;\n```', '```js\nconst second = 2;\n```']),
            Responses([], default='```js\nconst candidate = 3;\n```'), locations=locations)
        diff = data['combined_diffs']['raw_patch']
        self.assertIn('+const first = 2;', diff)
        self.assertIn('+const second = 2;', diff)
        self.assertNotIn('+None', diff)
        self.assertEqual(self.file.read_text(), original)

    def test_no_valid_code_fails_clearly_and_does_not_export(self):
        with self.assertRaisesRegex(RuntimeError, 'No fenced code block'):
            self.generate('#PROPOSE PATCH', Responses([]), Responses([]))
        self.assertFalse(Path(self.ns['res_dir']).exists())
        self.assertEqual(self.git('diff'), '')

    def test_api_errors_are_not_disguised_as_format_errors(self):
        with self.assertRaisesRegex(ConnectionError, 'API down'):
            self.generate('#PROPOSE PATCH\n```js\nconst value = 2;\n```',
                          Responses([ConnectionError('API down')]), Responses([]))
        self.assertFalse(Path(self.ns['res_dir']).exists())

    def test_empty_code_block_can_delete_location(self):
        _, data = self.generate('#PROPOSE PATCH\n```js\n\n```',
                                Responses(['```js\n\n```']),
                                Responses([], default='```js\n\n```'))
        self.assertIn('-const value = 1;', data['combined_diffs']['variant_0'])
        self.assertEqual(self.file.read_text(), 'const value = 1;\n')


class SuggesterRecoveryTests(phases.AgentPhaseTests):
    def test_stale_location_history_is_overridden_by_current_phase_instruction(self):
        state = self.state(ready=True, next_node='Suggester')
        state['locations'] = [self.location]
        state['messages'].append(phases.HumanMessage(content='Output only locations JSON'))

        def respond(value):
            last = value['messages'][-1].content
            if 'PROPOSE SUGGESTION' in last:
                return phases.AIMessage(content='PROPOSE SUGGESTION\nUse the correct key type.')
            return phases.AIMessage(content=json.dumps({'locations': [self.location]}))

        result = self.node(state, types.SimpleNamespace(invoke=respond), 'Suggester', 'test-model')
        self.assertIn('Use the correct key type.', result['suggestion'])
        self.assertFalse(result['ready_to_locate'])
        result, _ = self.invoke(dict(state, **result), 'Suggester', 'CONTINUE TO FIX')
        self.assertEqual(result['next'], 'Fixer')


if __name__ == '__main__':
    unittest.main()
