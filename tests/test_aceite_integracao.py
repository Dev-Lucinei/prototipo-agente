import json, os, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from prototype_agent.policy import ToolMode
from prototype_agent.tools import ToolContext, build_default_registry
from prototype_agent.tool_loop import FakeToolBrain, ToolLoop, ToolLoopConfig

def make_ws(root):
    ws = root / 'ws'; ws.mkdir(); return ws

class AceiteIntegracaoTests(unittest.TestCase):
    def test_14_itens(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            # setup git repo
            subprocess.run(['git','init'],cwd=ws,check=True,capture_output=True)
            subprocess.run(['git','config','user.email','t@t.com'],cwd=ws,check=True,capture_output=True)
            subprocess.run(['git','config','user.name','T'],cwd=ws,check=True,capture_output=True)
            (ws/'a.txt').write_text('hello\nworld\n', encoding='utf-8')
            (ws/'b.txt').write_text('findme here\n', encoding='utf-8')
            subprocess.run(['git','add','.'],cwd=ws,check=True,capture_output=True)
            subprocess.run(['git','commit','-m','init'],cwd=ws,check=True,capture_output=True)
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)

            # list/read paginado/search/find/git_status/git_diff/update_plan
            r = reg.call('list_files', {'path':'.'}, ctx); self.assertTrue(r['ok'])
            r = reg.call('read_file', {'path':'a.txt','offset':1,'limit':1}, ctx)
            self.assertTrue(r['ok']); self.assertIn('1: hello', r['data']['content']); self.assertTrue(r['data']['truncated'])
            r = reg.call('search_text', {'pattern':'findme'}, ctx); self.assertTrue(r['ok']); self.assertEqual(r['data']['matches'][0]['path'],'b.txt')
            r = reg.call('find_files', {'pattern':'*.txt'}, ctx); self.assertTrue(r['ok']); self.assertIn('a.txt', r['data']['files'])
            r = reg.call('git_status', {}, ctx); self.assertTrue(r['ok'])
            (ws/'a.txt').write_text('hello\nworld2\n', encoding='utf-8')
            r = reg.call('git_diff', {}, ctx); self.assertTrue(r['ok']); self.assertIn('world2', r['data']['stdout'])
            r = reg.call('update_plan', {'steps':['s1'],'status':'in_progress'}, ctx); self.assertTrue(r['ok'])

            # write/edit/patch com aprovação
            approvals = []
            def approve_all(req): approvals.append(req); return True
            brain = FakeToolBrain([
                {'tool_calls':[{'name':'write_file','args':{'path':'new.txt','content':'novo'}}]},
                {'tool_calls':[{'name':'edit_file','args':{'path':'new.txt','old_string':'novo','new_string':'novo2'}}]},
                {'tool_calls':[{'name':'apply_patch','args':{'patch':"--- a/new.txt\n+++ b/new.txt\n@@ -1 +1 @@\n-novo2\n+novo3\n"}}]},
                {'tool_calls':[{'name':'submit_result','args':{'status':'done','summary':'ok'}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx, config=ToolLoopConfig(mode=ToolMode.APPROVE_WRITES, approver=approve_all))
            res = loop.run('do it'); self.assertEqual(res.status,'done')
            self.assertEqual((ws/'new.txt').read_text(),'novo3')
            self.assertTrue(any(a['tool']=='write_file' for a in approvals))

            # escrita negada sem alteração
            (ws/'keep.txt').write_text('orig', encoding='utf-8')
            brain = FakeToolBrain([
                {'tool_calls':[{'name':'write_file','args':{'path':'keep.txt','content':'changed'}}]},
                {'tool_calls':[{'name':'submit_result','args':{'status':'blocked','summary':'denied'}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx, config=ToolLoopConfig(mode=ToolMode.APPROVE_WRITES, approver=lambda req: False))
            res = loop.run('write'); self.assertEqual((ws/'keep.txt').read_text(),'orig')

            # run_command e timeout
            r = reg.call('run_command', {'argv':['echo','ok']}, ctx); self.assertTrue(r['ok']); self.assertIn('ok', r['data']['stdout'])
            ctx_t = ToolContext(workspace_root=ws, command_timeout_seconds=1)
            r = reg.call('run_command', {'argv':['sh','-c','sleep 10']}, ctx_t); self.assertFalse(r['ok']); self.assertEqual(r['error_code'],'timeout')

            # delete/move/run_shell só com aprovação explícita (classe C)
            self.assertEqual(reg.get('delete_file').action_class,'C')
            self.assertEqual(reg.get('move_file').action_class,'C')
            self.assertEqual(reg.get('run_shell').action_class,'C')

            # escape de workspace bloqueado
            r = reg.call('read_file', {'path':'../x'}, ctx); self.assertFalse(r['ok'])

            # args inválidos/desconhecidos rejeitados estruturado
            r = reg.call('read_file', {'path':123}, ctx); self.assertFalse(r['ok']); self.assertEqual(r['error_code'],'invalid_args')
            r = reg.call('nope', {}, ctx); self.assertFalse(r['ok']); self.assertEqual(r['error_code'],'unknown_tool')

            # loop completo leitura→observação→submit_result uma única vez validado
            brain = FakeToolBrain([
                {'tool_calls':[{'name':'read_file','args':{'path':'b.txt'}}]},
                {'tool_calls':[{'name':'submit_result','args':{'status':'done','summary':'li b.txt'}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx, config=ToolLoopConfig(mode=ToolMode.READ_ONLY))
            res = loop.run('read')
            self.assertEqual(res.status,'done'); self.assertTrue(res.submitted)
            # submit_result called once
            self.assertEqual(sum(1 for o in res.observations if o.get('_submit')), 1)

if __name__ == '__main__':
    unittest.main()
