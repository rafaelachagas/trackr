// ————————————————————————————————————————————————————————————————
// HOTMART POR PROJETO (multi-projeto, etapa 2 — dez/2026)
//
// Cópia PARALELA do webhook da Rafaela (app/api/webhooks/hotmart/route.ts),
// que NÃO foi tocado. Aqui tudo é do projeto da URL:
//   - banco: dbDaOrg(orgId) (lê/grava só nele)
//   - hottok e hotmart_basic: os do PRÓPRIO projeto (configuracoes dele)
//   - nunca aceita o projeto da Rafaela (ela tem a rota dela)
//   - nunca "rouba" uma venda que já pertence a outro projeto
// Se mudar regra de venda no webhook da Rafaela (ex.: formato do sck),
// espelhe aqui. Regras de atribuição: docs/VENDAS-ATRIBUICAO-ROAS.md.
// ————————————————————————————————————————————————————————————————
import { supabaseAdmin } from '@/lib/supabase'
import { dbDaOrg, ORG_RAFAELA, type DbDaOrg } from '@/lib/org-db'
import { extrairCriativo, extrairFase, extrairCampanha, normalizarPagamento } from '@/lib/utils'
import type { HotmartWebhookPayload } from '@/types'

const TOKEN_URL = 'https://api-sec-vlc.hotmart.com/security/oauth/token'
const SALES_URL = 'https://developers.hotmart.com/payments/api/v1/sales/history'
const BROWSER_HEADERS = {
  'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36',
  Accept: 'application/json, text/plain, */*',
  'Accept-Language': 'pt-BR,pt;q=0.9,en;q=0.8',
}

const EVENTOS_ACEITOS = [
  'PURCHASE_COMPLETE', 'PURCHASE_APPROVED', 'PURCHASE_REFUNDED', 'PURCHASE_CHARGEBACK',
  'PURCHASE_CANCELED', 'PURCHASE_PROTEST', 'PURCHASE_EXPIRED',
]
const STATUS_MAP: Record<string, string> = {
  PURCHASE_COMPLETE: 'approved', PURCHASE_APPROVED: 'approved', PURCHASE_REFUNDED: 'refunded',
  PURCHASE_CHARGEBACK: 'chargeback', PURCHASE_CANCELED: 'cancelled', PURCHASE_PROTEST: 'reclamada',
  PURCHASE_EXPIRED: 'expired',
}

export type RespostaWebhook = { status: number; body: Record<string, unknown> }

/** O projeto existe e NÃO é a Rafaela? */
export async function projetoValido(orgId: string): Promise<boolean> {
  if (!/^[0-9a-f-]{36}$/i.test(orgId) || orgId === ORG_RAFAELA) return false
  const { data } = await supabaseAdmin.from('organizations').select('id').eq('id', orgId).maybeSingle()
  return !!data?.id
}

async function lerConfig(db: DbDaOrg, chave: string): Promise<string | null> {
  const { data } = await db.from('configuracoes').select('valor').eq('chave', chave).maybeSingle()
  return data?.valor?.toString().trim() || null
}

/** sck de uma transação, na API da Hotmart, com a credencial DO PROJETO. */
async function buscarSckDoProjeto(db: DbDaOrg, transactionId: string): Promise<string | null> {
  try {
    const basic = await lerConfig(db, 'hotmart_basic')
    if (!basic) return null
    const rt = await fetch(`${TOKEN_URL}?grant_type=client_credentials`, {
      method: 'POST',
      headers: { Authorization: `Basic ${basic}`, 'Content-Type': 'application/json', ...BROWSER_HEADERS },
    })
    if (!rt.ok) return null
    const token = (await rt.json()).access_token
    const p = new URLSearchParams({
      max_results: '10', transaction: transactionId,
      start_date: String(Date.now() - 90 * 24 * 60 * 60 * 1000), end_date: String(Date.now()),
    })
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 8000)
    try {
      const r = await fetch(`${SALES_URL}?${p}`, {
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...BROWSER_HEADERS },
        signal: controller.signal,
      })
      if (!r.ok) return null
      const j = await r.json()
      const item = (j.items ?? []).find((it: any) => it.purchase?.transaction === transactionId)
      return item?.purchase?.tracking?.source_sck ?? null
    } finally {
      clearTimeout(timer)
    }
  } catch {
    return null
  }
}

export async function processarWebhookProjeto(
  orgId: string,
  hottokHeader: string | null,
  payload: HotmartWebhookPayload,
): Promise<RespostaWebhook> {
  const db = dbDaOrg(orgId)

  // 1. hottok DO PROJETO. Sem hottok cadastrado → recusa (rota pública: não
  //    aceita venda de qualquer um que descubra a URL).
  const hottokEsperado = await lerConfig(db, 'hotmart_hottok')
  if (!hottokEsperado || hottokHeader !== hottokEsperado) {
    console.error('[Hotmart/projeto] hottok inválido ou não cadastrado', orgId)
    return { status: 401, body: { error: 'Unauthorized' } }
  }

  const { event, data } = payload
  console.log('[Hotmart/projeto]', orgId, 'evento:', event, data?.purchase?.transaction)
  if (!EVENTOS_ACEITOS.includes(event)) return { status: 200, body: { message: 'Evento ignorado', event } }
  if (!data?.purchase?.transaction) return { status: 400, body: { error: 'Payload inválido' } }

  const { purchase, product, buyer } = data
  const status = STATUS_MAP[event] ?? 'pending'

  // 2. Trava: essa transação já é de OUTRO projeto (ex.: Rafaela)? Não mexe.
  const { data: dono } = await supabaseAdmin
    .from('vendas').select('org_id').eq('transaction_id', purchase.transaction).maybeSingle()
  if (dono?.org_id && dono.org_id !== orgId) {
    console.warn('[Hotmart/projeto] transação pertence a outro projeto, ignorada:', purchase.transaction)
    return { status: 200, body: { message: 'Transação de outro projeto — ignorada' } }
  }

  // 3. front × upsell (mapeamento do projeto, senão heurística)
  const { data: mapeamentos } = await db.from('produtos_mapeamento').select('*').eq('ativo', true)
  let tipo: 'front' | 'upsell' = 'front'
  if (mapeamentos && mapeamentos.length > 0) {
    const m = mapeamentos.find((x: any) => product.name.toLowerCase().includes(x.nome_produto.toLowerCase()))
    if (m) tipo = m.tipo
  } else if (['upsell', 'order bump', 'bump', 'adicional', 'plataforma'].some((p) => product.name.toLowerCase().includes(p))) {
    tipo = 'upsell'
  }

  // 4. sck: payload novo (origin.sck) → antigo → o já salvo → API (2 tentativas)
  let sck = (purchase as any).origin?.sck ?? purchase.tracking?.source_sck ?? purchase.sckPaymentLink ?? null
  if (!sck) {
    const { data: existente } = await db.from('vendas').select('sck').eq('transaction_id', purchase.transaction).maybeSingle()
    if (existente?.sck) sck = existente.sck
  }
  if (!sck) {
    sck = await buscarSckDoProjeto(db, purchase.transaction)
    if (!sck) {
      await new Promise((res) => setTimeout(res, 5000))
      sck = await buscarSckDoProjeto(db, purchase.transaction)
    }
  }

  // 5. valores (mesma regra da Rafaela: comissão do produtor convertida pelo câmbio da venda)
  const valorCentavos = Math.round((purchase.original_offer_price?.value ?? purchase.price?.value ?? 0) * 100)
  const precoOriginal = purchase.price?.value
  const precoBRL = purchase.original_offer_price?.value
  let cambio = 1
  if (precoOriginal && precoBRL && precoOriginal > 0) {
    const r = precoBRL / precoOriginal
    if (r > 0.01 && r < 100) cambio = r
  }
  const comissao = (data.commissions ?? []).find((c) => c.source === 'PRODUCER')
  const liqBruto = comissao
    ? Number(typeof comissao.value === 'object' ? (comissao.value as any)?.value : comissao.value)
    : null
  const valorLiquido = liqBruto != null && Number.isFinite(liqBruto) ? Math.round(liqBruto * cambio * 100) / 100 : null

  const novaVenda = {
    transaction_id: purchase.transaction,
    data: new Date(purchase.order_date).toISOString(),
    valor: valorCentavos / 100,
    valor_centavos: valorCentavos,
    valor_liquido: valorLiquido,
    moeda: purchase.original_offer_price?.currency_value ?? purchase.price?.currency_value ?? 'BRL',
    produto: product.name,
    tipo,
    status,
    buyer_email: buyer?.email ?? null,
    sck,
    criativo: extrairCriativo(sck),
    fase: extrairFase(sck),
    campanha: extrairCampanha(sck),
    metodo_pagamento: normalizarPagamento(purchase.payment?.type),
    vsl: null as string | null,
    ...((status === 'refunded' || status === 'chargeback') ? { data_reembolso: new Date().toISOString() } : {}),
  }

  // 6. grava (o wrapper põe org_id do projeto)
  const { data: venda, error } = await db
    .from('vendas').upsert(novaVenda, { onConflict: 'transaction_id' }).select().single()
  if (error) {
    console.error('[Hotmart/projeto] erro ao salvar venda:', error.message)
    return { status: 500, body: { error: error.message } }
  }

  // 7. upsell herda o criativo do front do mesmo comprador (30 dias), só dentro do projeto
  if (tipo === 'upsell' && buyer?.email && venda) {
    try {
      const desde = new Date(purchase.order_date - 30 * 24 * 60 * 60 * 1000).toISOString()
      const { data: front } = await db
        .from('vendas').select('id, criativo, vsl, sck, fase, campanha')
        .eq('buyer_email', buyer.email).eq('tipo', 'front').not('sck', 'is', null)
        .gte('data', desde).order('data', { ascending: false }).limit(1).maybeSingle()
      if (front) {
        await db.from('vendas').update({
          venda_front_id: front.id, criativo: front.criativo, vsl: front.vsl, sck: front.sck,
          fase: front.fase, campanha: front.campanha, atribuicao_manual: true,
        }).eq('id', venda.id)
      }
    } catch (e) {
      console.error('[Hotmart/projeto] vincular upsell:', (e as Error).message)
    }
  }

  console.log('[Hotmart/projeto] venda salva', orgId, venda?.id)
  return { status: 200, body: { success: true, id: venda?.id } }
}
