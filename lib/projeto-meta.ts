// ————————————————————————————————————————————————————————————————
// META (GASTO) POR PROJETO (multi-projeto, etapa 2 — dez/2026)
//
// Cópia PARALELA da sync da Rafaela (app/api/meta/sync/route.ts), que NÃO foi
// tocada. Aqui tudo é do projeto: token e contas de anúncio do configuracoes
// DELE, gastos gravados só nele. Nunca roda pro projeto da Rafaela.
// Mesma blindagem: só apaga o período DEPOIS que a Meta respondeu OK.
// Trava extra: se um anúncio já tem gasto gravado em OUTRO projeto (mesma conta
// de anúncio ligada em dois projetos), ele é pulado — nunca rouba linha alheia.
// ————————————————————————————————————————————————————————————————
import { format, subDays } from 'date-fns'
import { supabaseAdmin } from '@/lib/supabase'
import { dbDaOrg, ORG_RAFAELA } from '@/lib/org-db'
import { extrairCriativo } from '@/lib/utils'
import { resolverFatoresGasto } from '@/lib/meta-fatores'
import type { MetaAdInsight } from '@/types'

const META_API_BASE = 'https://graph.facebook.com/v25.0'

export type ResultadoSyncProjeto = { orgId: string; ok: boolean; registros?: number; pulados?: number; erro?: string }

/** Projetos (fora a Rafaela) que têm token da Meta cadastrado. */
export async function projetosComMeta(): Promise<string[]> {
  const { data } = await supabaseAdmin
    .from('configuracoes').select('org_id').eq('chave', 'meta_access_token').neq('org_id', ORG_RAFAELA)
  return [...new Set((data ?? []).map((r: any) => r.org_id as string).filter(Boolean))]
}

function lp(i: MetaAdInsight) {
  const a = i.actions?.find((x) => x.action_type === 'landing_page_view')
  return a ? parseInt(a.value) || 0 : 0
}
function ck(i: MetaAdInsight) {
  const a = i.actions?.find((x) => x.action_type === 'initiate_checkout')
    ?? i.actions?.find((x) => x.action_type === 'omni_initiated_checkout')
  return a ? parseInt(a.value) || 0 : 0
}

async function buscarInsights(token: string, conta: string, ini: string, fim: string) {
  const todos: MetaAdInsight[] = []
  let cursor: string | null = null
  let pag = 0
  do {
    pag++
    const params = new URLSearchParams({
      fields: 'campaign_id,campaign_name,adset_id,adset_name,ad_id,ad_name,spend,impressions,clicks,cpc,actions,date_start,date_stop',
      level: 'ad', time_range: JSON.stringify({ since: ini, until: fim }), time_increment: '1', limit: '500',
      access_token: token,
    })
    if (cursor) params.set('after', cursor)
    const id = conta.startsWith('act_') ? conta : `act_${conta}`
    const j = await (await fetch(`${META_API_BASE}/${id}/insights?${params}`)).json()
    if (j.error) throw new Error(`Meta API: ${j.error.message}`)
    todos.push(...(j.data ?? []))
    cursor = j.paging?.next ? j.paging?.cursors?.after : null
  } while (cursor && pag < 20)
  return todos
}

export async function sincronizarMetaProjeto(orgId: string, dias = 3): Promise<ResultadoSyncProjeto> {
  if (orgId === ORG_RAFAELA) return { orgId, ok: false, erro: 'Projeto da Rafaela usa a sync própria' }
  const db = dbDaOrg(orgId)
  try {
    const { data: configs } = await db.from('configuracoes').select('chave, valor')
      .in('chave', ['meta_access_token', 'meta_ad_account_ids', 'meta_ad_account_id', 'usd_brl_rate', 'meta_imposto_pct'])
    const cfg = Object.fromEntries((configs ?? []).map((c: any) => [c.chave, c.valor])) as Record<string, string>
    const token = cfg.meta_access_token
    let contas: string[] = []
    try { contas = cfg.meta_ad_account_ids ? JSON.parse(cfg.meta_ad_account_ids) : [] } catch {}
    if (contas.length === 0 && cfg.meta_ad_account_id) contas = [cfg.meta_ad_account_id]
    if (!token || contas.length === 0) return { orgId, ok: false, erro: 'Meta não configurada neste projeto' }

    const n = Math.min(Math.max(dias, 1), 90)
    const fim = format(new Date(), 'yyyy-MM-dd')
    const ini = format(subDays(new Date(), n), 'yyyy-MM-dd')

    const { fatores, moedas, impostoPct } = await resolverFatoresGasto(token, contas, cfg)

    // Busca TUDO antes de apagar qualquer coisa (se a Meta falhar, lança e nada muda)
    const porConta = await Promise.all(contas.map(async (c) => ({ c, ins: await buscarInsights(token, c, ini, fim) })))

    const porAnuncio = new Map<string, any>()
    const brlPorDia = new Map<string, number>()
    for (const { c, ins } of porConta) {
      const idLimpo = c.replace('act_', '')
      const fator = fatores.get(idLimpo) ?? 1
      const ehBRL = moedas.get(idLimpo) !== 'USD'
      for (const i of ins) {
        const spend = parseFloat(i.spend) || 0
        if (ehBRL) brlPorDia.set(i.date_start, (brlPorDia.get(i.date_start) ?? 0) + spend)
        const k = `${i.date_start}||${i.ad_id}`
        const e = porAnuncio.get(k)
        if (!e) {
          porAnuncio.set(k, {
            data: i.date_start, campaign_id: i.campaign_id, campaign_name: i.campaign_name,
            adset_id: i.adset_id, adset_name: i.adset_name, ad_id: i.ad_id, ad_name: i.ad_name,
            criativo: extrairCriativo(i.ad_name), valor_gasto: spend * fator,
            impressions: parseInt(i.impressions) || 0, clicks: parseInt(i.clicks) || 0,
            cpc: i.cpc ? parseFloat(i.cpc) * fator : null, lp_views: lp(i), checkouts: ck(i),
          })
        } else {
          e.valor_gasto += spend * fator
          e.impressions += parseInt(i.impressions) || 0
          e.clicks += parseInt(i.clicks) || 0
          e.lp_views += lp(i)
          e.checkouts += ck(i)
        }
      }
    }

    // Trava: anúncio×dia que já é de OUTRO projeto fica de fora.
    let registros = [...porAnuncio.values()]
    const adIds = [...new Set(registros.map((r) => r.ad_id))]
    const alheios = new Set<string>()
    for (let i = 0; i < adIds.length; i += 200) {
      const { data } = await supabaseAdmin.from('gastos').select('data, ad_id')
        .in('ad_id', adIds.slice(i, i + 200)).gte('data', ini).lte('data', fim).neq('org_id', orgId)
      for (const r of data ?? []) alheios.add(`${r.data}||${r.ad_id}`)
    }
    const antes = registros.length
    registros = registros.filter((r) => !alheios.has(`${r.data}||${r.ad_id}`))

    // Agora sim: apaga o gasto Meta DO PROJETO no período e repõe.
    await db.from('gastos').delete().gte('data', ini).lte('data', fim).not('ad_id', 'is', null)
    for (let i = 0; i < registros.length; i += 500) {
      const { error } = await db.from('gastos').upsert(registros.slice(i, i + 500), { onConflict: 'data,ad_id' })
      if (error) throw new Error(`Erro ao salvar gastos: ${error.message}`)
    }

    // Imposto diário (mesma regra da Rafaela), no configuracoes do projeto
    const { data: imp } = await db.from('configuracoes').select('valor').eq('chave', 'meta_imposto_diario').maybeSingle()
    let mapa: Record<string, number> = {}
    try { mapa = JSON.parse(imp?.valor || '{}') } catch {}
    for (let d = new Date(`${ini}T12:00:00Z`); format(d, 'yyyy-MM-dd') <= fim; d.setUTCDate(d.getUTCDate() + 1)) {
      const dia = format(d, 'yyyy-MM-dd')
      const brl = brlPorDia.get(dia) ?? 0
      if (brl > 0 && impostoPct > 0) mapa[dia] = Number(((brl * impostoPct) / 100).toFixed(2))
      else delete mapa[dia]
    }
    await db.from('configuracoes').upsert(
      { chave: 'meta_imposto_diario', valor: JSON.stringify(mapa), updated_at: new Date().toISOString() },
      { onConflict: 'chave' })
    await db.from('configuracoes').upsert(
      { chave: 'meta_ultima_sync', valor: new Date().toISOString(), updated_at: new Date().toISOString() },
      { onConflict: 'chave' })

    return { orgId, ok: true, registros: registros.length, pulados: antes - registros.length }
  } catch (e) {
    console.error('[Meta/projeto]', orgId, (e as Error).message)
    return { orgId, ok: false, erro: (e as Error).message }
  }
}
