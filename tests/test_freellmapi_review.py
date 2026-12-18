import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from sleepycrew.core import Candidate, workflow_stages
from sleepycrew.freellmapi_review import request_review, review, MODEL, SERVED_MODEL, KEY_ENV
from sleepycrew.process import ProcessFailure
from sleepycrew.workflow import create_run, execute_run, load_manifest


def event(text):
    return json.dumps({"type":"text","part":{"text":text}})


class FreeLLMAPIReviewTests(unittest.TestCase):
    def test_request_is_toolless_and_validates_route(self):
        from io import BytesIO
        from contextlib import nullcontext
        class Opener:
            def __init__(self,model): self.model=model
            def open(self,req,timeout):
                self.body=json.loads(req.data);self.url=req.full_url
                return nullcontext(BytesIO(json.dumps({'model':self.model,'choices':[{'message':{'content':'CHANGES_REQUIRED\nBug'}}]}).encode()))
        ok=Opener(SERVED_MODEL)
        self.assertEqual(request_review('toy patch','fake-secret',ok),'CHANGES_REQUIRED\nBug')
        self.assertEqual(ok.body['model'],MODEL);self.assertNotIn('tools',ok.body)
        self.assertEqual(ok.url,'http://127.0.0.1:31415/v1/chat/completions')
        with self.assertRaises(ValueError):request_review('toy patch','fake-secret',Opener('other-model'))

    def test_secret_is_environment_only_and_redacted(self):
        with tempfile.TemporaryDirectory() as d, patch('sleepycrew.freellmapi_review.gateway_key',return_value='fake-secret'):
            def fake(command,prompt,cwd,timeout,env,monitor,poll_interval):
                self.assertNotIn('fake-secret',' '.join(command)); self.assertEqual(env[KEY_ENV],'fake-secret')
                self.assertEqual(prompt,'test review')
                return 'APPROVE\nfake-secret'
            with patch('sleepycrew.process.run_command',side_effect=fake):
                self.assertEqual(review('test review',Path(d),10),'APPROVE\n[REDACTED]')
            self.assertEqual(list(Path(d).iterdir()),[])

    def test_only_explicit_project_is_reviewed(self):
        with tempfile.TemporaryDirectory() as d:
            tasks=[Candidate('sleepycrew','Public task'),Candidate('private','Private task')]
            run=create_run(Path(d),tasks); calls=[]
            def runner(stage,prompt,cwd,timeout):
                if stage.name=='plan':return 'PUBLIC_RESEARCH_QUERY: public topic'
                if stage.name=='research':return 'Research'
                if stage.name=='implement':return 'Implemented'
                self.assertEqual(stage.agent,'freellmapi');calls.append(prompt)
                return 'APPROVE\nReview'
            self.assertFalse(execute_run(run,lambda _:None,runner,time.monotonic()+15,parallel_tasks=3,stages=workflow_stages('codex','freellmapi'),freellmapi_review_projects=['sleepycrew']))
            self.assertEqual(len(calls),1); self.assertIn('Public task',calls[0]);self.assertNotIn('Private task',calls[0])
            state=load_manifest(run)['tasks']; self.assertEqual(state[1]['stages']['review']['status'],'deferred')
            self.assertEqual(state[1]['stages']['implement']['status'],'complete')

    def test_provider_failure_stops_following_reviews_not_coding(self):
        with tempfile.TemporaryDirectory() as d:
            run=create_run(Path(d),[Candidate('sleepycrew','A'),Candidate('sleepycrew','B')]);calls=[]
            def runner(stage,prompt,cwd,timeout):
                if stage.name=='plan':return 'PUBLIC_RESEARCH_QUERY: public topic'
                if stage.name=='research':return 'Research'
                if stage.name=='implement':return 'Implemented'
                calls.append(stage.name);raise ProcessFailure('free route unavailable')
            self.assertFalse(execute_run(run,lambda _:None,runner,time.monotonic()+15,parallel_tasks=3,stages=workflow_stages('codex','freellmapi'),freellmapi_review_projects=['sleepycrew']))
            self.assertEqual(calls,['review']);self.assertTrue(all(t['stages']['implement']['status']=='complete' for t in load_manifest(run)['tasks']))
