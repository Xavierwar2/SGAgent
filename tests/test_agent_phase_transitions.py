import ast
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]

class HumanMessage:
    def __init__(self, content, **kwargs):
        self.content = content
        self.__dict__.update(kwargs)

class AIMessage(HumanMessage):
    def model_dump(self, exclude=None):
        return {'content': self.content}

class ToolMessage(HumanMessage):
    pass

class AgentPhaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = Path(self.temp.name) / 'resolveType.ts'
        self.file.write_text('export function inferRuntimeType() {\n  return ["Object"];\n}\n')
        self.location = {'file_path': str(self.file), 'start_line': 1, 'end_line': 3}
        def parse_locations(content):
            result=json.loads(content)
            return types.SimpleNamespace(locations=[types.SimpleNamespace(**loc) for loc in result['locations']])
        namespace = dict(AgentState=dict, HumanMessage=HumanMessage, AIMessage=AIMessage, ToolMessage=ToolMessage,
                         is_tool_result_message=lambda message: False, ANALYZE_PROMPT='analyze',
                         parser=types.SimpleNamespace(parse=parse_locations), record_api_call=Mock(),
                         agent_logger=Mock(), res_json={}, json=json)
        tree=ast.parse((ROOT/'agent/core.py').read_text())
        function=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='agent_node')
        exec(compile(ast.Module(body=[function],type_ignores=[]),'agent/core.py','exec'),namespace)
        self.node=namespace['agent_node']

    def state(self, ready=True, next_node='Locator'):
        return dict(messages=[HumanMessage(content='The problem statement the project is: keyof bug')],
                    summary='', locations=[], location={}, suggestion='', ready_to_locate=ready,
                    ready_to_fix=False, next=next_node, update_num=1, suggest_count=0, fix_count=0,
                    patch=None, failed_location=[], location_content='', problem_statement='keyof bug')

    def invoke(self, state, name, content):
        captured=[]
        def respond(value):
            captured.extend(msg.content for msg in value['messages'])
            return AIMessage(content=content)
        result=self.node(state,types.SimpleNamespace(invoke=respond),name,'test-model')
        return result,captured

    def test_successful_location_json_with_info_enough_does_not_reenter_location_mode(self):
        content=json.dumps({'locations':[self.location], 'status':'INFO ENOUGH'})
        result,_=self.invoke(self.state(),'Locator',content)
        self.assertEqual(result['next'],'Suggester')
        self.assertFalse(result['ready_to_locate'])
        self.assertFalse(any('add \'PROPOSE LOCATION\'' in msg.content for msg in result['messages']))

    def test_suggester_cannot_receive_stale_location_json_instructions(self):
        state=self.state(ready=True,next_node='Suggester')
        state['locations']=[self.location]
        result,prompts=self.invoke(state,'Suggester','PROPOSE SUGGESTION\nHandle keyof by inferring key types.')
        self.assertFalse(any('output them in the format of a JSON list' in msg for msg in prompts))
        self.assertFalse(result['ready_to_locate'])
        result,_=self.invoke(dict(state,**result),'Suggester','CONTINUE TO FIX')
        self.assertEqual(result['next'],'Fixer')

    def test_info_enough_without_locations_still_requests_location_json(self):
        result,_=self.invoke(self.state(ready=False),'Locator','INFO ENOUGH')
        self.assertTrue(result['ready_to_locate'])
        self.assertEqual(result['next'],'Locator')

    def test_location_tool_call_can_continue_before_json_is_ready(self):
        result,_=self.invoke(self.state(),'Locator','#TOOL_CALL read_file_lines {"start_line":1,"end_line":3}')
        self.assertTrue(result['ready_to_locate'])
        self.assertEqual(result['next'],'Locator')

if __name__=='__main__':
    unittest.main()
