import { NextRequest, NextResponse } from 'next/server'
import { supabaseAdmin } from '@/lib/supabase'
import { extrairCriativo } from '@/lib/utils'
import { resolverFatoresGasto } from '@/lib/meta-fatores'
import { MetaAdInsight } from '@/types'
import { subDays, format } from 'date-fns'
import { dbRafaela } from '@/lib/org-db'

const META_API_VERSION = 'v25.0'
const META_API_BASE = `https://graph.facebook.com/${META_API_VERSION}`

// Sync de várias contas × até 90 dias é pesado — sem isso a função corta no
// tempo padrão e (no modelo antigo) deixava o gasto apagado. Ver reorder abaixo.
export const maxDuration = 300

export async function GET(request: NextRequest) {
  return sincronizarMeta(request)
}

export async function POST(request: NextRequest) {
  return sincronizarMeta(request)
}

async function sincronizarMeta(request: NextRequest) {
  try {
    // Buscar configurações
    const { data: configs } = await dbRafaela
      .from('configuracoes')
      .select('chave, valor')
      .in('chave', ['meta_access_token', 'meta_ad_account_ids', 'meta_ad_account_id', 'usd_brl_rate', 'meta_imposto_pct'])

    const configMap = Object.fromEntries(configs?.map((c) => [c.chave, c.valor]) ?? [])
    const accessToken = configMap['meta_access_token']

    // Lê todas as contas selecionadas; fallback para campo legado
    let adAccountIds: string[] = []
    if (configMap['meta_ad_account_ids']) {
      try { adAccountIds = JSON.parse(configMap['meta_ad_account_ids']) } catch {}
    }
    if (adAccountIds.length === 0 && configMap['meta_ad_account_id']) {
      adAccountIds = [configMap['meta_ad_account_id']]
    }

    if (!accessToken || adAccountIds.length === 0) {
      return NextResponse.json(
        { error: 'Meta Ads não configurado. Configure o access_token e ad_account_id.' },
        { status: 400 }
      )
    }

    // Resolver organização (single-tenant). Coluna org_id é NOT NULL em gastos —
    // sem isso o upsert falha e a tabela fica vazia.
    const { data: org } = await supabaseAdmin
      .from('organizations')
      .select('id')
      .order('created_at', { ascending: true })
      .limit(1)
      .single()
    const orgId = org?.id
    if (!orgId) {
      return NextResponse.json({ error: 'Organização não encontrada' }, { status: 500 })
    }

    // Determinar período (padrão: últimos 7 dias)
    const searchParams = request.nextUrl?.searchParams ?? new URL(request.url).searchParams
    const diasParam = searchParams.get('dias') ?? '7'
    const dias = Math.min(parseInt(diasParam), 90)

    const dataFim = format(new Date(), 'yyyy-MM-dd')
    const dataInicio = format(subDays(new Date(), dias), 'yyyy-MM-dd')

    // Registrar início da sync
    const { data: syncLog } = await supabaseAdmin
      .from('sync_logs')
      .insert({ tipo: 'meta', status: 'em_andamento', mensagem: `Sincronizando ${dias} dias` })
      .select()
      .single()

    // (O DELETE dos gastos Meta do período foi movido pra DEPOIS da busca na Meta —
    // ver abaixo. Assim, se a Meta falhar/estourar tempo, não apagamos nada e o
    // gasto existente é preservado, em vez de sumir.)

    // Fator por conta (só câmbio: USD→BRL; BRL fica cru) + alíquota do imposto.
    // O imposto NÃO entra no valor_gasto — é salvo por dia em meta_imposto_diario
    // e exibido no card "Imposto total" do overview. Ver lib/meta-fatores.
    const { fatores, moedas, impostoPct } = await resolverFatoresGasto(accessToken, adAccountIds, configMap)

    // Gasto CRU das contas BRL por dia — base de cálculo do imposto.
    const gastoBrlPorDia = new Map<string, number>()

    // Duas agregações dos mesmos insights, sobre TODAS as contas:
    //  - POR ANÚNCIO (data + ad_id) — a certa. O mesmo ad_name roda em
    //    campanhas diferentes ao mesmo tempo (ex: ad111 na campanha
    //    "AD111 | AD112 | AD113" e numa nova "AD111 | AD112"); somar por nome
    //    jogava o gasto das duas na campanha que aparecesse primeiro.
    //  - POR NOME (data + ad_name) — o formato antigo, usado só enquanto o banco
    //    ainda tiver a trava única (data, ad_name). Ver supabase_gastos_por_anuncio.sql.
    // Os mapas vivem FORA do loop de contas (mesmo anúncio em CA01/CA02 soma).
    const porAnuncio = new Map<string, ReturnType<typeof buildRegistro>>()
    const porNome = new Map<string, ReturnType<typeof buildRegistro>>()
    const somar = (mapa: typeof porAnuncio, chave: string, insight: MetaAdInsight, fator: number) => {
      const existente = mapa.get(chave)
      if (!existente) { mapa.set(chave, buildRegistro(insight, orgId, fator)); return }
      existente.valor_gasto += (parseFloat(insight.spend) || 0) * fator
      existente.impressions += parseInt(insight.impressions) || 0
      existente.clicks += parseInt(insight.clicks) || 0
      existente.lp_views += extrairLpViews(insight)
      existente.checkouts += extrairCheckouts(insight)
    }

    // Busca os insights de TODAS as contas em paralelo (antes era uma de cada
    // vez, com await encadeado — com várias contas isso dava os ~10s que
    // seguravam os cards do overview). A agregação continua sequencial abaixo.
    const porConta = await Promise.all(adAccountIds.map(async (adAccountId) => {
      // Coleta TODOS os insights de todas as páginas antes de agregar
      // (evita o bug onde page2 sobrescreve page1 para o mesmo ad_name+data)
      const todosInsights: MetaAdInsight[] = []
      let cursor: string | null = null
      let paginaAtual = 0

      do {
        paginaAtual++
        const resultado = await buscarInsightsMeta({
          accessToken,
          adAccountId,
          dataInicio,
          dataFim,
          cursor,
        })

        if (resultado.error) return { adAccountId, error: resultado.error, insights: [] as MetaAdInsight[] }

        todosInsights.push(...(resultado.data ?? []))
        cursor = resultado.nextCursor ?? null
      } while (cursor && paginaAtual < 20)

      return { adAccountId, error: null as string | null, insights: todosInsights }
    }))

    const falha = porConta.find(c => c.error)
    if (falha) {
      await atualizarSyncLog(syncLog?.id, 'erro', falha.error!)
      return NextResponse.json({ error: falha.error }, { status: 500 })
    }

    for (const { adAccountId, insights: todosInsights } of porConta) {
      const idLimpo = adAccountId.replace('act_', '')
      const fator = fatores.get(idLimpo) ?? 1
      const ehBRL = moedas.get(idLimpo) !== 'USD'
      for (const insight of todosInsights) {
        const spendRaw = parseFloat(insight.spend) || 0
        if (ehBRL) {
          gastoBrlPorDia.set(insight.date_start, (gastoBrlPorDia.get(insight.date_start) ?? 0) + spendRaw)
        }
        somar(porAnuncio, `${insight.date_start}||${insight.ad_id}`, insight, fator)
        somar(porNome, `${insight.date_start}||${insight.ad_name}`, insight, fator)
      }
    }

    let totalRegistros = 0
    let modoGravacao: 'por_anuncio' | 'por_nome' = 'por_anuncio'
    const registros = Array.from(porAnuncio.values())
    if (registros.length > 0) {
      // Agora sim (Meta respondeu OK): apaga os gastos Meta do período e reinsere.
      // Se a busca acima tivesse falhado, já teríamos retornado ANTES daqui, sem
      // apagar nada — some o risco de "apagou e não repôs".
      await dbRafaela
        .from('gastos')
        .delete()
        .gte('data', dataInicio)
        .lte('data', dataFim)
        .not('ad_id', 'is', null)

      // Por anúncio precisa da trava única (data, ad_id). Sem ela (SQL ainda não
      // rodado) o upsert falha INTEIRO — nada é gravado — e cai no formato
      // antigo, exatamente como era antes. O período nunca fica apagado.
      let erroUpsert = await gravarGastos(registros, 'data,ad_id')
      if (erroUpsert) {
        console.warn('[Meta] gravação por anúncio indisponível, usando por nome:', erroUpsert.message)
        modoGravacao = 'por_nome'
        erroUpsert = await gravarGastos(Array.from(porNome.values()), 'data,ad_name')
      }

      if (erroUpsert) {
        console.error('[Meta] Erro ao salvar gastos:', erroUpsert)
        await atualizarSyncLog(syncLog?.id, 'erro', `Erro ao salvar: ${erroUpsert.message}`)
        return NextResponse.json({ error: `Erro ao salvar gastos: ${erroUpsert.message}`, detalhes: erroUpsert }, { status: 500 })
      }
      totalRegistros = modoGravacao === 'por_anuncio' ? registros.length : porNome.size
    }

    // Salva o imposto diário: alíquota × gasto CRU das contas BRL de cada dia.
    // Mapa { 'yyyy-MM-dd': valor } em meta_imposto_diario — recalcula só os
    // dias da janela sincronizada e preserva o histórico fora dela.
    {
      const { data: cfgImp } = await dbRafaela
        .from('configuracoes')
        .select('valor')
        .eq('chave', 'meta_imposto_diario')
        .maybeSingle()

      let mapaImposto: Record<string, number> = {}
      try { mapaImposto = JSON.parse(cfgImp?.valor || '{}') } catch {}

      for (let d = new Date(`${dataInicio}T12:00:00Z`); format(d, 'yyyy-MM-dd') <= dataFim; d.setUTCDate(d.getUTCDate() + 1)) {
        const dia = format(d, 'yyyy-MM-dd')
        const brl = gastoBrlPorDia.get(dia) ?? 0
        if (brl > 0 && impostoPct > 0) mapaImposto[dia] = Number(((brl * impostoPct) / 100).toFixed(2))
        else delete mapaImposto[dia]
      }

      await dbRafaela.from('configuracoes').upsert(
        { chave: 'meta_imposto_diario', valor: JSON.stringify(mapaImposto), org_id: orgId, updated_at: new Date().toISOString() },
        { onConflict: 'chave' }
      )
    }

    // Atualizar última sync
    await dbRafaela
      .from('configuracoes')
      .update({ valor: new Date().toISOString() })
      .eq('chave', 'meta_ultima_sync')

    await atualizarSyncLog(
      syncLog?.id,
      'sucesso',
      `${totalRegistros} registros sincronizados`,
      totalRegistros
    )

    return NextResponse.json({
      success: true,
      total_registros: totalRegistros,
      modo_gravacao: modoGravacao,
      periodo: { inicio: dataInicio, fim: dataFim },
    })
  } catch (error) {
    console.error('[Meta] Erro na sincronização:', error)
    return NextResponse.json({ error: 'Erro interno na sincronização' }, { status: 500 })
  }
}

// Upsert com a blindagem de colunas opcionais: se checkouts/lp_views ainda não
// existem (SQL não rodado), repõe sem elas pra não deixar o período apagado.
async function gravarGastos(registros: ReturnType<typeof buildRegistro>[], onConflict: string) {
  let { error } = await dbRafaela.from('gastos').upsert(registros, { onConflict })
  if (error && /checkouts/i.test(error.message)) {
    const semCk = registros.map(({ checkouts, ...r }) => r)
    ;({ error } = await dbRafaela.from('gastos').upsert(semCk, { onConflict }))
  }
  if (error && /lp_views/i.test(error.message)) {
    const semLp = registros.map(({ lp_views, checkouts, ...r }) => r)
    ;({ error } = await dbRafaela.from('gastos').upsert(semLp, { onConflict }))
  }
  return error
}

// Extrai as Landing Page Views das ações da Meta (denominador do play rate real).
// O câmbio NÃO se aplica aqui — é contagem de gente, não dinheiro.
function extrairLpViews(insight: MetaAdInsight): number {
  const a = insight.actions?.find((x) => x.action_type === 'landing_page_view')
  return a ? parseInt(a.value) || 0 : 0
}

// Initiate Checkout (pixel) — coluna "Checkouts" da Análise de Funil. Prefere o
// action_type específico; omni_initiated_checkout é o agregado (fallback).
function extrairCheckouts(insight: MetaAdInsight): number {
  const a = insight.actions?.find((x) => x.action_type === 'initiate_checkout')
    ?? insight.actions?.find((x) => x.action_type === 'omni_initiated_checkout')
  return a ? parseInt(a.value) || 0 : 0
}

function buildRegistro(insight: MetaAdInsight, orgId: string, fator = 1) {
  return {
    org_id: orgId,
    data: insight.date_start,
    campaign_id: insight.campaign_id,
    campaign_name: insight.campaign_name,
    adset_id: insight.adset_id,
    adset_name: insight.adset_name,
    ad_id: insight.ad_id,
    ad_name: insight.ad_name,
    criativo: extrairCriativo(insight.ad_name),
    valor_gasto: (parseFloat(insight.spend) || 0) * fator,
    impressions: parseInt(insight.impressions) || 0,
    clicks: parseInt(insight.clicks) || 0,
    cpc: insight.cpc ? parseFloat(insight.cpc) * fator : null,
    lp_views: extrairLpViews(insight),
    checkouts: extrairCheckouts(insight),
  }
}

async function buscarInsightsMeta({
  accessToken,
  adAccountId,
  dataInicio,
  dataFim,
  cursor,
}: {
  accessToken: string
  adAccountId: string
  dataInicio: string
  dataFim: string
  cursor: string | null
}): Promise<{ data?: MetaAdInsight[]; nextCursor?: string; error?: string }> {
  try {
    const campos = [
      'campaign_id',
      'campaign_name',
      'adset_id',
      'adset_name',
      'ad_id',
      'ad_name',
      'spend',
      'impressions',
      'clicks',
      'cpc',
      'actions',
      'date_start',
      'date_stop',
    ].join(',')

    const params = new URLSearchParams({
      fields: campos,
      level: 'ad',
      time_range: JSON.stringify({ since: dataInicio, until: dataFim }),
      time_increment: '1',
      limit: '500',
      access_token: accessToken,
    })

    if (cursor) params.set('after', cursor)

    const accountId = adAccountId.startsWith('act_') ? adAccountId : `act_${adAccountId}`
    const url = `${META_API_BASE}/${accountId}/insights?${params}`
    const response = await fetch(url)
    const json = await response.json()

    if (json.error) {
      console.error('[Meta API] Erro:', json.error)
      return { error: `Meta API: ${json.error.message}` }
    }

    return {
      data: json.data ?? [],
      // cursors.after exists even on the last page; paging.next only exists when there IS a next page
      nextCursor: json.paging?.next ? json.paging?.cursors?.after : undefined,
    }
  } catch (error) {
    return { error: `Erro de conexão com Meta API: ${error}` }
  }
}

async function atualizarSyncLog(
  id: string | undefined,
  status: string,
  mensagem: string,
  registros = 0
) {
  if (!id) return
  await supabaseAdmin
    .from('sync_logs')
    .update({ status, mensagem, registros_processados: registros })
    .eq('id', id)
}
