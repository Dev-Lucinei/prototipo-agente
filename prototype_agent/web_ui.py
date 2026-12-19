"""Interface web embutida do Kodama — design Kodama Forest.

Página única, sem dependências externas (CSS/JS embutidos, funciona
offline/local): paleta verde-musgo/sálvia/terrosos sobre creme quente,
primária #144227, superfície #FBF9F4, tema escuro carvão-floresta
#131411, cantos arredondados e sombras suaves — coerente com o espaço
do Muse e com a CLI (terminal_ui.py). Todos os dados exibidos vêm da
API real do daemon (/api/status, /api/tools, /api/approvals,
/api/chat); nenhuma telemetria é inventada.
"""

UI = """<!doctype html>
<html lang="pt-BR" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kodama — Protótipo de Agente</title>
<style>
:root{
  --primary:#144227; --primary-soft:#1d5c38; --sage:#8fae94; --moss:#5b7a5e;
  --earth:#b08968; --bg:#f3efe4; --surface:#FBF9F4; --surface-2:#f0ead9;
  --text:#1c2a1e; --muted:#66755f; --border:#ddd5bf; --user-bg:#144227;
  --user-text:#fbf9f4; --agent-bg:#ffffff; --danger:#9c3d2e; --warn:#8a6d1f;
  --shadow:0 10px 30px rgba(20,66,39,.12); --radius:20px;
}
html[data-theme="dark"]{
  --bg:#131411; --surface:#1b1e19; --surface-2:#23271f; --text:#ece7d8;
  --muted:#a7b39b; --border:#333a2e; --user-bg:#1d5c38; --agent-bg:#20241d;
  --shadow:0 10px 30px rgba(0,0,0,.45);
}
*{box-sizing:border-box}
body{margin:0;font-family:Inter,system-ui,-apple-system,"Segoe UI",sans-serif;
  background:var(--bg);color:var(--text);height:100dvh;display:flex}
.mono{font-family:"Spline Sans Mono",ui-monospace,SFMono-Regular,Menlo,monospace}
aside{width:280px;flex:0 0 280px;background:var(--surface);border-right:1px solid var(--border);
  display:flex;flex-direction:column;padding:18px 14px;gap:14px}
.logo{display:flex;align-items:center;gap:10px}
.logo svg{flex:0 0 auto}
.logo h1{font-size:20px;margin:0;letter-spacing:.2px}
.logo p{margin:2px 0 0;color:var(--muted);font-size:12px}
button{font:inherit;cursor:pointer;border:1px solid var(--border);background:var(--surface);
  color:var(--text);border-radius:14px;padding:9px 14px;transition:background .15s,transform .1s}
button:hover{background:var(--surface-2)} button:active{transform:scale(.98)}
button.primary{background:var(--primary);border-color:var(--primary);color:#fbf9f4;font-weight:600}
button.primary:hover{background:var(--primary-soft)}
#new-session{width:100%}
.side-label{font-size:11px;text-transform:uppercase;letter-spacing:.12em;color:var(--muted);margin:4px 2px 0}
#sessions{display:flex;flex-direction:column;gap:6px;overflow-y:auto}
.session{text-align:left;display:flex;justify-content:space-between;align-items:center;gap:8px}
.session.active{border-color:var(--primary);background:var(--surface-2);font-weight:600}
.dot{width:8px;height:8px;border-radius:50%;background:var(--sage);flex:0 0 auto}
.dot.on{background:#3d9970;box-shadow:0 0 0 3px rgba(61,153,112,.2)}
.side-foot{margin-top:auto;border-top:1px solid var(--border);padding-top:12px;
  display:flex;flex-direction:column;gap:8px;font-size:13px;color:var(--muted)}
#server-status{display:flex;align-items:center;gap:8px;color:var(--text)}
main{flex:1;display:flex;flex-direction:column;min-width:0}
header{display:flex;align-items:center;gap:12px;padding:14px 20px;
  border-bottom:1px solid var(--border);background:var(--surface)}
header .title{font-weight:700}
header .sub{color:var(--muted);font-size:13px}
header .spacer{flex:1}
#chat{flex:1;overflow-y:auto;padding:22px 20px;display:flex;flex-direction:column;gap:14px;
  max-width:860px;width:100%;margin:0 auto}
.msg{display:flex;gap:10px;max-width:85%}
.msg.user{align-self:flex-end;flex-direction:row-reverse}
.bubble{padding:12px 16px;border-radius:var(--radius);box-shadow:var(--shadow);
  white-space:pre-wrap;word-break:break-word;line-height:1.5}
.msg.user .bubble{background:var(--user-bg);color:var(--user-text);border-bottom-right-radius:6px}
.msg.agent .bubble{background:var(--agent-bg);border:1px solid var(--border);border-bottom-left-radius:6px}
.avatar{width:34px;height:34px;border-radius:50%;background:var(--surface-2);
  border:1px solid var(--border);display:flex;align-items:center;justify-content:center;flex:0 0 auto}
.meta{font-size:11px;color:var(--muted);margin-top:4px}
.msg.user .meta{text-align:right}
.typing{display:flex;gap:5px;padding:14px 16px}
.typing span{width:7px;height:7px;border-radius:50%;background:var(--sage);animation:pulse 1.2s infinite}
.typing span:nth-child(2){animation-delay:.2s}.typing span:nth-child(3){animation-delay:.4s}
@keyframes pulse{0%,100%{opacity:.3;transform:translateY(0)}50%{opacity:1;transform:translateY(-3px)}}
.approval{align-self:stretch;max-width:100%;background:var(--surface);border:1px solid var(--earth);
  border-radius:var(--radius);padding:16px;box-shadow:var(--shadow)}
.approval h3{margin:0 0 6px;font-size:15px}
.badge{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700;
  background:var(--surface-2);color:var(--warn);border:1px solid var(--earth)}
.approval .detail{font-size:13px;color:var(--muted);white-space:pre-wrap;word-break:break-word;margin:8px 0}
.approval .actions{display:flex;gap:8px;flex-wrap:wrap}
#chips{display:flex;gap:8px;flex-wrap:wrap;max-width:860px;width:100%;margin:0 auto;padding:0 20px 10px}
.chip{border-radius:999px;padding:6px 13px;font-size:13px}
#composer{max-width:860px;width:100%;margin:0 auto;padding:0 20px 20px}
#composer form{display:flex;gap:10px;align-items:flex-end;background:var(--surface);
  border:1px solid var(--border);border-radius:24px;padding:10px;box-shadow:var(--shadow)}
#m{flex:1;border:0;background:transparent;color:var(--text);font:inherit;resize:none;
  max-height:140px;padding:8px 6px;outline:none}
#send{border-radius:50%;width:42px;height:42px;padding:0;font-size:18px;flex:0 0 auto}
#error{max-width:860px;width:100%;margin:0 auto;padding:0 20px;color:var(--danger);font-size:14px}
#error:empty{display:none}
#api-key-row{display:none;gap:8px}
#api-key-row input{flex:1;border:1px solid var(--border);border-radius:12px;padding:8px 10px;
  background:var(--bg);color:var(--text);font:inherit}
@media (max-width:760px){
  aside{position:fixed;inset:0 auto 0 0;z-index:20;transform:translateX(-100%);transition:transform .2s;
    box-shadow:var(--shadow)}
  aside.open{transform:none}
  .msg{max-width:94%}
  #menu-btn{display:inline-block !important}
}
#menu-btn{display:none}
</style>
</head>
<body>
<aside id="sidebar">
  <div class="logo">
    <svg width="38" height="38" viewBox="0 0 48 48" aria-hidden="true">
      <circle cx="24" cy="26" r="17" fill="#144227"/>
      <circle cx="18" cy="23" r="3" fill="#FBF9F4"/><circle cx="30" cy="23" r="3" fill="#FBF9F4"/>
      <path d="M24 9c0-4 3-6 6-6 0 4-2 6-6 6z" fill="#8fae94"/>
      <path d="M19 32c3 2 7 2 10 0" stroke="#FBF9F4" stroke-width="2.4" fill="none" stroke-linecap="round"/>
    </svg>
    <div><h1>Kodama</h1><p>espírito da floresta · agente pessoal</p></div>
  </div>
  <button id="new-session" class="primary" type="button">+ Nova sessão</button>
  <p class="side-label">Sessões</p>
  <nav id="sessions" aria-label="Sessões"></nav>
  <div class="side-foot">
    <div id="server-status"><span class="dot" id="status-dot"></span><span id="status-text">verificando servidor…</span></div>
    <div id="brain-line" class="mono"></div>
    <div id="tools-line" class="mono"></div>
    <div id="api-key-row">
      <input id="api-key" type="password" placeholder="API key" autocomplete="off">
      <button id="save-key" type="button">Salvar</button>
    </div>
    <button id="theme" type="button">Alternar tema claro/escuro</button>
  </div>
</aside>
<main>
  <header>
    <button id="menu-btn" type="button" aria-label="Abrir sessões">☰</button>
    <div><div class="title" id="agent-name">Kodama</div>
    <div class="sub" id="session-name">sessão default</div></div>
    <div class="spacer"></div>
    <span class="sub mono" id="mode-line"></span>
  </header>
  <section id="chat" aria-live="polite"></section>
  <div id="error" role="alert"></div>
  <div id="chips">
    <button class="chip mono" type="button" data-cmd="/status">/status</button>
    <button class="chip mono" type="button" data-cmd="/memoria ">/memoria</button>
    <button class="chip mono" type="button" data-cmd="/lembrar ">/lembrar</button>
    <button class="chip mono" type="button" data-cmd="/shell ">/shell</button>
  </div>
  <div id="composer">
    <form id="f">
      <textarea id="m" rows="1" autocomplete="off"
        placeholder="Mensagem para o Kodama… (Enter envia, Shift+Enter quebra linha)"></textarea>
      <button id="send" class="primary" type="submit" aria-label="Enviar">↑</button>
    </form>
  </div>
</main>
<script>
const $=id=>document.getElementById(id);
const chat=$('chat'),form=$('f'),input=$('m'),errorBox=$('error');
let sessionId=localStorage.getItem('kodama-session')||'default';
let knownSessions=new Set([sessionId]);

function apiKey(){return sessionStorage.getItem('kodama-api-key')||''}
async function api(path,opts={}){
  const headers={'Content-Type':'application/json',...(opts.headers||{})};
  if(apiKey())headers['Authorization']='Bearer '+apiKey();
  const r=await fetch(path,{...opts,headers});
  if(r.status===401){$('api-key-row').style.display='flex';
    throw new Error('Autenticação obrigatória: informe a API key na barra lateral.')}
  const d=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(d.message||d.error||('Erro '+r.status));
  return d;
}
function avatar(){
  const d=document.createElement('div');d.className='avatar';d.setAttribute('aria-hidden','true');
  d.innerHTML='<svg width="20" height="20" viewBox="0 0 48 48"><circle cx="24" cy="26" r="17" fill="#144227"/>'
    +'<circle cx="18" cy="23" r="3" fill="#FBF9F4"/><circle cx="30" cy="23" r="3" fill="#FBF9F4"/></svg>';
  return d;
}
function addMessage(role,text){
  const wrap=document.createElement('div');wrap.className='msg '+role;
  if(role==='agent')wrap.appendChild(avatar());
  const col=document.createElement('div');
  const bubble=document.createElement('div');bubble.className='bubble';bubble.textContent=text;
  const meta=document.createElement('div');meta.className='meta';
  meta.textContent=(role==='user'?'você':'Kodama')+' · '
    +new Date().toLocaleTimeString('pt-BR',{hour:'2-digit',minute:'2-digit'});
  col.append(bubble,meta);wrap.appendChild(col);chat.appendChild(wrap);
  chat.scrollTop=chat.scrollHeight;return wrap;
}
function addTyping(){
  const wrap=document.createElement('div');wrap.className='msg agent';wrap.id='typing';
  wrap.appendChild(avatar());
  const bubble=document.createElement('div');bubble.className='bubble typing';
  bubble.innerHTML='<span></span><span></span><span></span>';
  bubble.setAttribute('aria-label','Kodama pensando');
  wrap.appendChild(bubble);chat.appendChild(wrap);chat.scrollTop=chat.scrollHeight;
}
function renderSessions(){
  const nav=$('sessions');nav.innerHTML='';
  [...knownSessions].sort().forEach(id=>{
    const b=document.createElement('button');b.type='button';
    b.className='session'+(id===sessionId?' active':'');
    const label=document.createElement('span');label.textContent=id;
    const dot=document.createElement('span');dot.className='dot'+(id===sessionId?' on':'');
    b.append(label,dot);
    b.onclick=()=>{sessionId=id;localStorage.setItem('kodama-session',id);
      $('session-name').textContent='sessão '+id;renderSessions();
      $('sidebar').classList.remove('open');input.focus()};
    nav.appendChild(b);
  });
}
async function refreshStatus(){
  try{
    const s=await api('/api/status');
    $('status-dot').classList.add('on');
    $('status-text').textContent='servidor online';
    $('agent-name').textContent=s.agent||'Kodama';
    $('brain-line').textContent='cérebro: '+(s.brain||'—');
    $('tools-line').textContent='ferramentas: '+((s.tools||[]).length);
    $('mode-line').textContent=s.tool_mode||'';
    (s.sessions_loaded||[]).forEach(id=>knownSessions.add(id));
    renderSessions();
  }catch(e){
    $('status-dot').classList.remove('on');
    $('status-text').textContent='servidor indisponível';
    if(String(e.message).includes('API key'))errorBox.textContent=e.message;
  }
}
async function refreshApprovals(){
  try{
    const d=await api('/api/approvals');
    document.querySelectorAll('.approval').forEach(el=>el.remove());
    ((d.data||{}).pending||[]).forEach(p=>addApproval(p));
  }catch(e){/* aprovações são complementares; erro já aparece no status/chat */}
}
function addApproval(p){
  const card=document.createElement('div');card.className='approval';
  const title=document.createElement('h3');
  title.textContent='Kodama quer executar uma ação';
  const badge=document.createElement('span');badge.className='badge';
  badge.textContent='classe '+(p.action_class||'?')+' · aprovação necessária'
    +(p.expires_at?' · expira '+new Date(p.expires_at).toLocaleTimeString('pt-BR'):'');
  const detail=document.createElement('div');detail.className='detail mono';
  // Ação exata (argv/alvo/args resumidos sem conteúdo/segredo).
  detail.textContent=[p.tool||p.action,
    p.argv?('argv='+JSON.stringify(p.argv)):'',
    p.path?('path='+p.path):'',p.cwd?('cwd='+p.cwd):'',
    p.args_summary?JSON.stringify(p.args_summary):'',p.reason]
    .filter(Boolean).join('\n');
  const actions=document.createElement('div');actions.className='actions';
  const approve=document.createElement('button');approve.type='button';
  approve.className='primary';approve.textContent='Aprovar e continuar';
  const reject=document.createElement('button');reject.type='button';
  reject.textContent='Rejeitar';
  const always=document.createElement('button');always.type='button';
  always.textContent='Sempre permitir (esta ferramenta e alvo)';
  const decide=async(kind)=>{
    // Trava de reenvio: um clique decide uma vez.
    [approve,reject,always].forEach(b=>b.disabled=true);
    try{
      if(kind==='reject'){
        await api('/api/approvals/reject',{method:'POST',
          body:JSON.stringify({approval_id:p.approval_id})});
        card.remove();
        addMessage('agent','Ação rejeitada — nada foi executado.');
        refreshApprovals();return;
      }
      await api('/api/approvals/approve',{method:'POST',
        body:JSON.stringify({approval_id:p.approval_id,
          always_allow:kind==='always'})});
      card.remove();
      if(lastMessage)await send(lastMessage,p.approval_id);
    }catch(e){
      errorBox.textContent=e.message;
      [approve,reject,always].forEach(b=>b.disabled=false);
      refreshApprovals();
    }
  };
  approve.onclick=()=>decide('approve');
  reject.onclick=()=>decide('reject');
  always.onclick=()=>decide('always');
  actions.append(approve,reject);
  // [s] granular nunca para classe C.
  if(p.action_class!=='C')actions.append(always);
  card.append(title,badge,detail,actions);
  chat.appendChild(card);chat.scrollTop=chat.scrollHeight;
}
let lastMessage='';
let sending=false;
async function send(text,approvedId){
  if(sending&&!approvedId)return;
  sending=true;
  errorBox.textContent='';addTyping();
  try{
    const payload={message:text,session_id:sessionId};
    if(approvedId)payload.approved_id=approvedId;
    const d=await api('/api/chat',{method:'POST',body:JSON.stringify(payload)});
    $('typing')?.remove();
    addMessage('agent',d.reply||d.error||'(sem resposta)');
  }catch(e){
    $('typing')?.remove();
    errorBox.textContent='Não consegui concluir: '+e.message;
    input.value=text;
  }
  sending=false;
  refreshStatus();refreshApprovals();
}
form.onsubmit=async e=>{
  e.preventDefault();const text=input.value.trim();if(!text)return;
  input.value='';input.style.height='auto';lastMessage=text;
  addMessage('user',text);await send(text);
};
input.addEventListener('keydown',e=>{
  if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();form.requestSubmit()}
});
input.addEventListener('input',()=>{
  input.style.height='auto';input.style.height=Math.min(input.scrollHeight,140)+'px'});
document.querySelectorAll('.chip').forEach(chip=>{
  chip.onclick=()=>{input.value=chip.dataset.cmd;input.focus();
    if(chip.dataset.cmd.trim()==='/status')form.requestSubmit()}});
$('new-session').onclick=()=>{
  sessionId='sessao-'+Date.now().toString(36);
  knownSessions.add(sessionId);localStorage.setItem('kodama-session',sessionId);
  $('session-name').textContent='sessão '+sessionId;chat.innerHTML='';
  addMessage('agent','Nova sessão iniciada. Como posso ajudar?');
  renderSessions();$('sidebar').classList.remove('open');input.focus()};
$('menu-btn').onclick=()=>$('sidebar').classList.toggle('open');
$('save-key').onclick=()=>{
  sessionStorage.setItem('kodama-api-key',$('api-key').value.trim());
  $('api-key-row').style.display='none';errorBox.textContent='';
  refreshStatus();refreshApprovals()};
function applyTheme(t){document.documentElement.dataset.theme=t;
  localStorage.setItem('kodama-theme',t)}
applyTheme(localStorage.getItem('kodama-theme')
  ||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'));
$('theme').onclick=()=>applyTheme(
  document.documentElement.dataset.theme==='dark'?'light':'dark');
$('session-name').textContent='sessão '+sessionId;
renderSessions();
addMessage('agent','Olá! Sou o Kodama. Pergunte algo ou use os comandos abaixo.');
refreshStatus();refreshApprovals();
</script>
</body>
</html>
"""
