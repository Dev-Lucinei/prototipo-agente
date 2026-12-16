# Fase 3 — Desempenho de sessões longas

## Requisito

Otimizar o agente sem mudar o formato em disco: appends repetidos numa
sessão longa não podem reler a transcrição inteira a cada mensagem
(custo quadrático), mas uma escrita externa no arquivo continua visível.

## Evidência TDD (vermelho)

Novo `tests/test_fase3.py` (2 testes). Antes da implementação, 60 appends
relêem a transcrição **200 vezes**; o teste de escrita externa já passava.

## Implementação mínima

Somente `prototype_agent/core.py`, na classe `Session`:

- Cache incremental das mensagens, invalidado pelo carimbo
  `(tamanho, mtime)` do arquivo — escrita de outro processo continua
  sendo detectada e relida.
- `append()` atualiza o cache em memória e passa as mensagens para
  metadados e compactação, sem reler o disco.
- Contador de compactações em cache na instância.

Nenhum formato de arquivo mudou: transcrição JSONL, `sessions.json` e
resumo de compactação são os mesmos de antes.

## Resultado

- Suíte canônica `python3 -m unittest discover -s tests -v`:
  **19 testes, 100% verdes, 0 falhas, 0 erros** (regressão reexecutada).
- Medição local: 300 appends de ~110 caracteres caíram de **0,764s para
  0,157s** (~4,9× mais rápido) no mesmo ambiente.
- `python3 run.py doctor` reconfirmado: OpenCode v2.5.1 instalado, 10
  modelos free listados, `authenticated: false`, `ready: false` — a
  delegação aos agentes free continua dependendo do login do usuário.

## Plano de commit/fase

Git não está configurado neste projeto; nenhum commit executado.

- Commit proposto: `perf(fase-3): cache incremental de sessão sem reler transcrição`
- Versionamento proposto: SemVer `v0.3.1` ao adotar git.
