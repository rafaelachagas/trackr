-- ============================================================================
-- MULTI-PROJETO (estilo Utmify) — dez/2026
-- Rode no Supabase → SQL Editor.
--
-- PARTE A: só ACRESCENTA. Não apaga linha, não muda dado da Rafaela.
--          Pode rodar quantas vezes quiser. Rode ANTES do deploy do código.
-- PARTE B: solta as chaves únicas antigas (só por chave, sem projeto).
--          Rode só quando for criar o 2º projeto. Até lá, se algo tentar
--          gravar uma config com a mesma chave em outro projeto, o banco
--          RECUSA em vez de sobrescrever a da Rafaela.
-- ============================================================================

-- ─────────────────────────────── PARTE A ───────────────────────────────────

-- 1) Tabelas que ainda não tinham org_id: ganham a coluna, preenchida com o
--    projeto da Rafaela (único projeto que existe hoje).
do $$
declare
  rafa uuid := (select id from organizations order by created_at asc limit 1);
  t text;
begin
  foreach t in array array['performance_criativo_snapshot', 'funil_observacoes', 'simulacoes_funil'] loop
    if to_regclass('public.' || t) is not null then
      execute format('alter table public.%I add column if not exists org_id uuid', t);
      execute format('update public.%I set org_id = %L where org_id is null', t, rafa);
      execute format('alter table public.%I alter column org_id set default %L', t, rafa);
    end if;
  end loop;
end $$;

-- 2) Chaves únicas POR projeto (convivem com as antigas até a Parte B).
create unique index if not exists configuracoes_org_chave_key
  on public.configuracoes (org_id, chave);
create unique index if not exists produtos_mapeamento_org_nome_key
  on public.produtos_mapeamento (org_id, nome_produto);
create unique index if not exists performance_snapshot_org_data_chave_key
  on public.performance_criativo_snapshot (org_id, data, chave);

-- 3) Índices pra filtrar por projeto não ficar lento.
create index if not exists idx_vendas_org_data on public.vendas (org_id, data);
create index if not exists idx_gastos_org_data on public.gastos (org_id, data);

-- Conferência (tem que dar 0 em todas):
select 'vendas sem org' as o, count(*) from vendas where org_id is null
union all select 'gastos sem org', count(*) from gastos where org_id is null
union all select 'config sem org', count(*) from configuracoes where org_id is null
union all select 'snapshot sem org', count(*) from performance_criativo_snapshot where org_id is null;


-- ─────────────────────────────── PARTE B ───────────────────────────────────
-- Rode quando for criar o 2º projeto. Solta as chaves únicas ANTIGAS (só por
-- chave, sem projeto). As novas (org_id + chave) da Parte A continuam valendo,
-- então cada projeto segue sem duplicar — só que agora 2 projetos podem ter
-- cada um o SEU token/config. Não apaga nenhuma linha.
-- Acha a trava pelo que ela é (colunas), não por nome adivinhado.
do $$
declare
  alvo record;
  r record;
begin
  for alvo in
    select * from (values
      ('configuracoes', array['chave']),
      ('produtos_mapeamento', array['nome_produto']),
      ('performance_criativo_snapshot', array['data','chave'])
    ) as v(tabela, cols)
  loop
    -- constraints UNIQUE exatamente nessas colunas
    for r in
      select c.conname
      from pg_constraint c
      join pg_class t on t.oid = c.conrelid
      join pg_namespace n on n.oid = t.relnamespace and n.nspname = 'public'
      where t.relname = alvo.tabela and c.contype = 'u'
        and (select array_agg(a.attname::text order by a.attname)
             from unnest(c.conkey) k join pg_attribute a on a.attrelid = t.oid and a.attnum = k)
            = (select array_agg(x order by x) from unnest(alvo.cols) x)
    loop
      execute format('alter table public.%I drop constraint %I', alvo.tabela, r.conname);
      raise notice 'removida constraint % em %', r.conname, alvo.tabela;
    end loop;
    -- índices UNIQUE soltos exatamente nessas colunas (sem org_id)
    for r in
      select i.relname as idx
      from pg_index x
      join pg_class i on i.oid = x.indexrelid
      join pg_class t on t.oid = x.indrelid
      join pg_namespace n on n.oid = t.relnamespace and n.nspname = 'public'
      where t.relname = alvo.tabela and x.indisunique and not x.indisprimary
        and not exists (select 1 from pg_constraint c where c.conindid = x.indexrelid)
        and (select array_agg(a.attname::text order by a.attname)
             from unnest(x.indkey::int2[]) k join pg_attribute a on a.attrelid = t.oid and a.attnum = k)
            = (select array_agg(y order by y) from unnest(alvo.cols) y)
    loop
      execute format('drop index public.%I', r.idx);
      raise notice 'removido índice % em %', r.idx, alvo.tabela;
    end loop;
  end loop;
end $$;

-- Conferência: tem que listar SÓ as travas com org_id
select t.relname as tabela, i.relname as trava
from pg_index x join pg_class i on i.oid = x.indexrelid join pg_class t on t.oid = x.indrelid
where t.relname in ('configuracoes','produtos_mapeamento','performance_criativo_snapshot')
  and x.indisunique and not x.indisprimary
order by 1, 2;
