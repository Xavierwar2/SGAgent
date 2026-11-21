import ast
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from settings import Settings

class RegressionTests(unittest.TestCase):
    def test_api_base_url_alias(self):
        with patch.dict(os.environ, {'OPENAI_API_BASE_URL':'https://example.test/v1'}, clear=True):
            self.assertEqual(Settings(_env_file=None).openai_base_url,'https://example.test/v1')

    def test_legacy_base_url(self):
        with patch.dict(os.environ, {'OPENAI_BASE_URL':'https://legacy.test/v1'}, clear=True):
            self.assertEqual(Settings(_env_file=None).openai_base_url,'https://legacy.test/v1')

    def invoke_main(self, error=None):
        graph=Mock()
        if error:
            graph.stream.side_effect=error
        else:
            graph.stream.return_value=[]
        workflow=Mock(); workflow.compile.return_value=graph
        module=types.ModuleType('workflow.graph'); module.create_workflow=Mock(return_value=workflow)
        save=Mock(return_value='')
        ns={k:None for k in ('llm','locator_template','suggester_template','fixer_template','base_dir','project_name','PROBLEM_STATEMENT')}
        ns.update(settings=types.SimpleNamespace(RERUN_EXISTING=False),_prediction_output_path=lambda:ROOT/'unused.jsonl',completed_instance_ids=lambda path:set(),REPO_PATH=ROOT,INSTANCE_ID='test',checkout_to_base_commit=Mock(),get_default_tools=lambda:[],HumanMessage=lambda **kw:kw,logger=Mock(),GraphRecursionError=type('GraphRecursionError',(Exception,),{}),_save_current_patch=save,_append_output_jsonl=Mock())
        tree=ast.parse((ROOT/'main.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='main')
        exec(compile(ast.Module(body=[node],type_ignores=[]),'main.py','exec'),ns)
        with patch.dict(sys.modules, {'workflow.graph':module}):
            with self.assertRaises(RuntimeError):
                ns['main']()
        ns['_append_output_jsonl'].assert_not_called()
        if error:
            save.assert_not_called()

    def test_workflow_failure_is_not_success_or_patch(self):
        self.invoke_main(RuntimeError('simulated API failure'))

    def test_empty_patch_is_failure(self):
        self.invoke_main()

if __name__=='__main__': unittest.main()
