import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class LauncherRunnerTests(unittest.TestCase):
    def launch(self, runner_kind, explicit=False):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'main.py').touch(); (root/'run_batch.py').touch()
            (root/'dataset.jsonl').write_text('')
            (root/'cases.txt').write_text('org/repo:pr-1\n')
            (root/'repos').mkdir()
            home=root/'home'; home.mkdir()
            if runner_kind=='uv':
                runner=home/'.local/bin/uv'
            else:
                runner=root/'.venv/bin/python'
            runner.parent.mkdir(parents=True)
            runner.write_text('#!/bin/sh\nprintf "SELECTED='+runner_kind+' ARGS=%s\\n" "$*"\n')
            runner.chmod(0o755)
            env=dict(os.environ,HOME=str(home),PATH='/usr/bin:/bin',SGAGENT_ROOT=str(root),DATASET_PATH=str(root/'dataset.jsonl'),TEST_BED=str(root/'repos'),OUTPUT_JSONL=str(root/'predictions.jsonl'),PYTHON_BIN='')
            command=['/bin/bash',str(ROOT/'run_multi_swe_bench_ts.sh'),'--test-cases',str(root/'cases.txt')]
            if explicit:
                custom=root/'custom-python'
                custom.write_text('#!/bin/sh\necho SELECTED=explicit\n'); custom.chmod(0o755)
                command+=['--python',str(custom)]
            return subprocess.run(command,env=env,capture_output=True,text=True)

    def test_default_configuration_selects_only_vuejs_10874(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'main.py').touch(); (root/'run_batch.py').touch()
            dataset=root/'data/ts/vuejs__core_dataset.jsonl'
            dataset.parent.mkdir(parents=True); dataset.touch()
            repository=root/'repos/10874'; repository.mkdir(parents=True)
            env=dict(os.environ,SGAGENT_ROOT=str(root),MULTI_SWE_ROOT=str(root),TEST_BED=str(root/'repos'),PYTHON_BIN='/usr/bin/python3')
            for key in ('INSTANCE_ID','DATASET_PATH','REPO_PATH','OUTPUT_JSONL'):
                env.pop(key,None)
            result=subprocess.run(['/bin/bash',str(ROOT/'run_multi_swe_bench_ts.sh'),'--dry-run'],env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('Instance: vuejs__core-10874',result.stdout)
            self.assertIn('Dataset: '+str(dataset),result.stdout)
            self.assertIn('Repository override: '+str(repository),result.stdout)
            self.assertIn('main.py',result.stdout)
            self.assertNotIn('run_batch.py',result.stdout)

    def test_uv_in_user_install_directory_is_found_without_path_entry(self):
        result=self.launch('uv')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('SELECTED=uv ARGS=run run_batch.py',result.stdout)

    def test_project_python_is_used_when_uv_is_unavailable(self):
        result=self.launch('venv')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('SELECTED=venv ARGS=run_batch.py',result.stdout)

    def test_explicit_python_takes_priority(self):
        result=self.launch('uv',explicit=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('SELECTED=explicit',result.stdout)

if __name__=='__main__':
    unittest.main()
