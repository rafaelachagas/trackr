# Multi-projeto (organizações) — estilo Utmify

Desde dez/2026 o The Track tem vários **projetos** (tabela `organizations`) numa conta só.
O seletor no topo troca o projeto ativo. A Rafaela é o projeto mais antigo
(`ORG_RAFAELA = 10000000-0000-0000-0000-000000000001`).

## Como o projeto ativo chega no servidor
1. `hooks/useAuth.ts` grava o cookie `org_ativa` e recarrega a página ao trocar.
2. `lib/org-ativa.ts → orgAtiva()` valida o cookie: membro do projeto → ele; super-admin → qualquer
   projeto; senão o 1º membership; sem membership/sem sessão → projeto mais antigo (Rafaela).
3. `bancoDoProjeto()` devolve `{ orgId, db }`.

## Regra de código
- Tela/API/server action do usuário: **sempre** `const { db } = await bancoDoProjeto()` e `db.from(...)`.
  O wrapper (`lib/org-db.ts`) filtra `org_id` em select/update/delete, põe `org_id` em insert/upsert e
  troca `onConflict: 'chave'` → `'org_id,chave'` (configuracoes, produtos_mapeamento, snapshot).
- Nunca `supabaseAdmin.from('<tabela de projeto>')` em código de tela. Lista em `TABELAS_DA_ORG`.
- Cliente (browser) que consulta direto: `await orgAtivaNoNavegador()` + `.eq('org_id', id)`.
- `lib/llm.ts` e `lib/meta-campanhas.ts`: `db` opcional; sem ele usam `dbPadrao()` (projeto ativo, ou
  Rafaela sem sessão).

## Etapa 1 (feita) × o que falta
Presos de propósito na Rafaela (`dbRafaela`) até a etapa 2: webhook Hotmart/Make/ht-notify,
syncs Hotmart/Meta/fb-costs/vt-data, refresh do token Meta, crons (alertas, conteúdo, censura,
snapshot), WhatsApp, censura, MCP e afazeres públicos.
O rastreador (cron/vigia) já roda por biblioteca usando o `org_id` de cada uma.

Etapa 2: webhook Hotmart com URL/hottok por projeto; syncs e crons iterando todos os projetos;
token Meta e refresh por projeto; MCP resolvendo o projeto pelo token.

## Banco
`supabase_multi_projeto.sql` — Parte A (aditiva, antes do deploy) e Parte B (soltar chaves únicas
antigas, só ao criar o 2º projeto real). Backup antes da migração em
`backups/2026-12-03_antes-multi-projeto/` + tag git `antes-multi-projeto`.

## Etapa 2 (04/12/2026) — Hotmart e Meta dos OUTROS projetos, em paralelo
Nada da Rafaela foi editado. Arquivos novos:
- `lib/projeto-hotmart.ts` + `app/api/webhooks/hotmart/p/[orgId]/route.ts` — webhook por projeto
  (hottok e hotmart_basic do próprio projeto; recusa a Rafaela; ignora transação de outro projeto).
  A URL aparece na tela Vendas (`components/org/WebhookHotmartProjeto.tsx`) quando o projeto ativo não é a Rafaela.
- `lib/projeto-meta.ts` + `app/api/meta/sync-projetos` — sync de gasto dos projetos com token Meta
  (cron :15 de hora em hora, 3 dias; 06:30, 90 dias). Pula anúncio×dia que já é de outro projeto.
- São CÓPIAS da lógica da Rafaela: mudou regra no webhook/sync dela (ex.: formato do sck)? Espelhe aqui.
- `lib/projeto-manutencao.ts` — renovação diária do token Meta (`/api/meta/refresh-token-projetos`, 05:10)
  e reconciliação de sck pela API da Hotmart (`/api/hotmart/reconciliar-sck-projetos`, :40 de hora em hora),
  só pros projetos que não são a Rafaela, com credenciais do próprio projeto.
