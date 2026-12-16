"""Demo ponta a ponta real: daemon + ToolLoop + policy + approvals + execução."""
from __future__ import annotations
import json, sys, tempfile, subprocess
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.daemon import AgentDaemon
from prototype_agent.model import MockBrain
from prototype_agent.policy import ToolMode
from prototype_agent.tool_loop import FakeToolBrain, ToolLoop, ToolLoopConfig
from prototype_agent.tools import ToolContext, build_default_registry

def show(title, obj):
    print(f"\n=== {title} ===")
    if isinstance(obj, str):
        print(obj)
    else:
        print(json.dumps(obj, ensure_ascii=False, indent=2))

def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / 'home'
        home.mkdir()
        (home/'IDENTITY.md').write_text('# Identidade\n\n- **Nome:** Tamakoshi\n', encoding='utf-8')
        (home/'AGENTS.md').write_text('# AGENTS\n', encoding='utf-8')
        (home/'MEMORY.md').write_text('# Memória\n', encoding='utf-8')
        ws = home / 'workspace'
        ws.mkdir()
        subprocess.run(['git','init'], cwd=ws, check=True, capture_output=True)
        subprocess.run(['git','config','user.email','demo@example.com'], cwd=ws, check=True, capture_output=True)
        subprocess.run(['git','config','user.name','Demo'], cwd=ws, check=True, capture_output=True)
        (ws/'base.txt').write_text('base\n', encoding='utf-8')
        subprocess.run(['git','add','.'], cwd=ws, check=True, capture_output=True)
        subprocess.run(['git','commit','-m','init'], cwd=ws, check=True, capture_output=True)

        reg = build_default_registry()
        ctx = ToolContext(workspace_root=ws)

        # 1) list workspace
        r1 = reg.call('list_files', {'path': '.'}, ctx)
        show('list_files', r1)

        # 2) git status
        r2 = reg.call('git_status', {}, ctx)
        show('git_status', r2)

        # 3) cria/edita arquivo temporário com aprovação (via ToolLoop)
        brain = FakeToolBrain([
            {"tool_calls":[{"name":"write_file","args":{"path":"nota_tmp.txt","content":"rascunho\n"}}]},
            {"tool_calls":[{"name":"edit_file","args":{"path":"nota_tmp.txt","old_string":"rascunho","new_string":"rascunho revisado"}}]},
            {"tool_calls":[{"name":"submit_result","args":{"status":"done","summary":"arquivo criado e editado"}}]},
        ])
        approvals = []
        def approver(req):
            approvals.append({k:req.get(k) for k in ('tool','action_class','path','argv','cwd','args_summary','fingerprint')})
            return True
        loop = ToolLoop(registry=reg, brain=brain, ctx=ctx, config=ToolLoopConfig(mode=ToolMode.APPROVE_WRITES, approver=approver))
        r3 = loop.run('crie e edite nota_tmp.txt')
        show('loop write/edit (com aprovação)', {"status": r3.status, "summary": r3.summary, "iterations": r3.iterations, "submitted": r3.submitted})
        show('conteúdo final nota_tmp.txt', (ws/'nota_tmp.txt').read_text(encoding='utf-8'))
        show('aprovações registradas (write/edit)', approvals)

        # 4) remove com aprovação
        brain2 = FakeToolBrain([
            {"tool_calls":[{"name":"delete_file","args":{"path":"nota_tmp.txt"}}]},
            {"tool_calls":[{"name":"submit_result","args":{"status":"done","summary":"arquivo removido"}}]},
        ])
        approvals2 = []
        loop2 = ToolLoop(registry=reg, brain=brain2, ctx=ctx, config=ToolLoopConfig(mode=ToolMode.APPROVE_WRITES, approver=lambda req: (approvals2.append(req.get('tool')) or True)))
        r4 = loop2.run('remova nota_tmp.txt')
        show('loop delete (com aprovação)', {"status": r4.status, "summary": r4.summary, "submitted": r4.submitted})
        show('arquivo removido existe?', (ws/'nota_tmp.txt').exists())

        # 5) integração daemon: pending approval real
        daemon = AgentDaemon(home, brain=FakeToolBrain([
            {"tool_calls":[{"name":"write_file","args":{"path":"via_daemon.txt","content":"x"}}]},
            {"tool_calls":[{"name":"submit_result","args":{"status":"blocked","summary":"aguardando aprovação"}}]},
        ]), tool_mode='approve_writes')
        # primeiro turno cria pending
        from prototype_agent.tool_loop import ToolLoop as TL, ToolLoopConfig as TLC
        ctxd = ToolContext(workspace_root=ws)
        loopd = TL(registry=reg, brain=FakeToolBrain([
            {"tool_calls":[{"name":"write_file","args":{"path":"via_daemon.txt","content":"x"}}]},
            {"tool_calls":[{"name":"submit_result","args":{"status":"blocked","summary":"aguardando aprovação"}}]},
        ]), ctx=ctxd, config=TLC(mode=ToolMode.APPROVE_WRITES, approver=daemon._make_tool_approver('demo')))
        rd = loopd.run('cria arquivo')
        show('daemon pending approvals', daemon.pending_approvals())
        if daemon.pending_approvals():
            aid = daemon.pending_approvals()[0]['approval_id']
            show('approve()', daemon.approve(aid))
            # re-run with same brain sequence approves
            loopd2 = TL(registry=reg, brain=FakeToolBrain([
                {"tool_calls":[{"name":"write_file","args":{"path":"via_daemon.txt","content":"x"}}]},
                {"tool_calls":[{"name":"submit_result","args":{"status":"done","summary":"criado após aprovação"}}]},
            ]), ctx=ctxd, config=TLC(mode=ToolMode.APPROVE_WRITES, approver=daemon._make_tool_approver('demo')))
            rd2 = loopd2.run('cria arquivo')
            show('após aprovação re-run', {"status": rd2.status, "summary": rd2.summary, "file_exists": (ws/'via_daemon.txt').exists()})

    print('\n=== DEMO E2E OK ===')

if __name__ == '__main__':
    main()
