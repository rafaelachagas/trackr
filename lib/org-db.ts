// ————————————————————————————————————————————————————————————————
// Cliente do banco PRESO a um projeto (organização).
//
//   const db = dbDaOrg(orgId)
//   db.from('vendas').select('*')          → ... WHERE org_id = orgId
//   db.from('vendas').update(x).eq(...)    → ... AND org_id = orgId
//   db.from('vendas').delete().eq(...)     → ... AND org_id = orgId
//   db.from('vendas').insert(x)            → x ganha org_id
//   db.from('configuracoes').upsert(x, { onConflict: 'chave' })
//                                          → x ganha org_id e o conflito vira
//                                            'org_id,chave' (cada projeto tem
//                                            suas próprias configurações)
//
// Tabelas fora de TABELAS_DA_ORG passam direto (supabaseAdmin puro).
// Use SEMPRE isto em código de tela/API do usuário. supabaseAdmin direto só em
// cron/webhook que já sabem de qual projeto é o dado, ou em /admin.
// Precisa do SQL supabase_multi_projeto.sql (índices únicos por org_id).
// ————————————————————————————————————————————————————————————————
import { supabaseAdmin } from '@/lib/supabase'

export const TABELAS_DA_ORG = new Set<string>([
  'vendas', 'gastos', 'configuracoes', 'produtos_mapeamento', 'criativos',
  'vsls', 'funis', 'funil_observacoes', 'simulacoes_funil', 'alertas_log',
  'performance_criativo_snapshot',
  'rastreador_bibliotecas', 'rastreador_novidades', 'rastreador_criativos_hist',
  'rastreador_paginas_hist', 'rastreador_transcricoes', 'rastreador_copy_ger',
  'rastreador_radar_termos', 'rastreador_radar_achados',
])

// Chaves únicas que, num mundo multi-projeto, são únicas POR projeto.
const CONFLITO_POR_ORG: Record<string, string[]> = {
  configuracoes: ['chave'],
  produtos_mapeamento: ['nome_produto'],
  performance_criativo_snapshot: ['data', 'chave'],
}

type Builder = ReturnType<typeof supabaseAdmin.from>

function comOrg<T>(valor: T, orgId: string): T {
  if (Array.isArray(valor)) return valor.map((v) => ({ ...v, org_id: orgId })) as T
  if (valor && typeof valor === 'object') return { ...(valor as object), org_id: orgId } as T
  return valor
}

function ajustarConflito(tabela: string, opts: any) {
  const oc: string | undefined = opts?.onConflict
  if (!oc) return opts
  const cols = oc.split(',').map((c) => c.trim())
  if (cols.includes('org_id')) return opts
  const porOrg = CONFLITO_POR_ORG[tabela]
  if (porOrg && cols.length === porOrg.length && cols.every((c) => porOrg.includes(c))) {
    return { ...opts, onConflict: ['org_id', ...cols].join(',') }
  }
  return opts
}

export function dbDaOrg(orgId: string) {
  if (!orgId) throw new Error('dbDaOrg: orgId vazio')
  return {
    orgId,
    from(tabela: string): Builder {
      const qb = supabaseAdmin.from(tabela)
      if (!TABELAS_DA_ORG.has(tabela)) return qb
      const preso = {
        select: (...a: any[]) => (qb.select as any)(...a).eq('org_id', orgId),
        update: (v: any, o?: any) => qb.update(comOrg(v, orgId), o).eq('org_id', orgId),
        delete: (o?: any) => qb.delete(o).eq('org_id', orgId),
        insert: (v: any, o?: any) => qb.insert(comOrg(v, orgId), o),
        upsert: (v: any, o?: any) => qb.upsert(comOrg(v, orgId), ajustarConflito(tabela, o)),
      }
      return preso as unknown as Builder
    },
    rpc: supabaseAdmin.rpc.bind(supabaseAdmin),
    storage: supabaseAdmin.storage,
  }
}

export type DbDaOrg = ReturnType<typeof dbDaOrg>

// ————————————————————————————————————————————————————————————————
// Projeto da Rafaela (o 1º, criado antes de existir multi-projeto).
// Cron, webhook (Hotmart/Make/WhatsApp), censura e MCP ainda são de UM projeto
// só: ficam PRESOS aqui de propósito até a etapa 2 (credenciais por projeto).
// Assim, criar outro projeto nunca faz um cron misturar dados com o dela.
// ————————————————————————————————————————————————————————————————
import { ORG_RAFAELA } from '@/lib/org-constantes'
export { ORG_RAFAELA }
export const dbRafaela = dbDaOrg(ORG_RAFAELA)
