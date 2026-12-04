// ————————————————————————————————————————————————————————————————
// MANUTENÇÃO DOS OUTROS PROJETOS (multi-projeto, etapa 2 — dez/2026)
//
// Cópias PARALELAS de rotinas da Rafaela, que NÃO foram tocadas:
//   - renovarTokenMetaProjeto  ← app/api/meta/refresh-token/route.ts
//   - reconciliarSckProjeto    ← lib/reconciliar-sck.ts (reconciliarSck)
// Tudo com o banco e as credenciais DO PROJETO. Nunca roda pra Rafaela.
// Mudou a regra numa das originais? Espelhe aqui.
// ————————————————————————————————————————————————————————————————
import { supabaseAdmin } from '@/lib/supabase'
import { dbDaOrg, ORG_RAFAELA, type DbDaOrg } from '@/lib/org-db'
import { extrairCriativo, extrairFase, extrairCampanha } from '@/lib/utils'

const TOKEN_URL = 'https://api-sec-vlc.hotmart.com/security/oauth/token'
const SALES_URL = 'https://developers.hotmart.com/payments/api/v1/sales/history'
const BROWSER_HEADERS = {
  'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36',
  Accept: 'application/json, text/plain, */*',
  'Accept-Language': 'pt-BR,pt;q=0.9,en;q=0.8',
}

/** Projetos (fora a Rafaela) que têm a config `chave` preenchida. */
export async function projetosCom(chave: string): Promise<string[]> {
  const { data } = await supabaseAdmin
    .from('configuracoes').select('org_id, valor').eq('chave', chave).neq('org_id', ORG_RAFAELA)
  return [...new Set((data ?? []).filter((r: any) => r.valor).map((r: any) => r.org_id as string))]
}

async function lerConfig(db: DbDaOrg, chave: string): Promise<string | null> {
  const { data } = await db.from('configuracoes').select('valor').eq('chave', chave).maybeSingle()
  return data?.valor?.toString().trim() || null
}

// ─────────────────────────── token da Meta ───────────────────────────
/** Estende o token longo da Meta do projeto antes de vencer (igual à Rafaela). */
export async function renovarTokenMetaProjeto(orgId: string): Promise<Record<string, unknown>> {
  if (orgId === ORG_RAFAELA) return { orgId, ok: false, motivo: 'Rafaela usa a rotina própria' }
  const appId = process.env.META_APP_ID
  const appSecret = process.env.META_APP_SECRET
  if (!appId || !appSecret) return { orgId, ok: false, motivo: 'META_APP_ID/META_APP_SECRET ausentes' }

  const db = dbDaOrg(orgId)
  const atual = await lerConfig(db, 'meta_access_token')
  if (!atual) return { orgId, ok: false, motivo: 'sem token salvo' }

  try {
    const appToken = `${appId}|${appSecret}`
    const dbg = await fetch(`https://graph.facebook.com/debug_token?input_token=${encodeURIComponent(atual)}&access_token=${appToken}`).then((r) => r.json())
    const info = dbg?.data ?? {}
    if (info.is_valid === false) return { orgId, ok: false, motivo: 'token inválido — reconectar a Meta neste projeto' }
    if (info.expires_at === 0) return { orgId, ok: true, motivo: 'token vitalício — nada a renovar' }

    const res = await fetch(`https://graph.facebook.com/oauth/access_token?grant_type=fb_exchange_token&client_id=${appId}&client_secret=${appSecret}&fb_exchange_token=${encodeURIComponent(atual)}`).then((r) => r.json())
    if (res.error || !res.access_token) return { orgId, ok: false, motivo: res.error?.message ?? 'resposta sem access_token' }

    const { error } = await db.from('configuracoes').upsert(
      { chave: 'meta_access_token', valor: res.access_token, updated_at: new Date().toISOString() },
      { onConflict: 'chave' })
    if (error) return { orgId, ok: false, motivo: error.message }
    return { orgId, ok: true, renovado: true }
  } catch (e) {
    return { orgId, ok: false, motivo: (e as Error).message }
  }
}

// ─────────────────────────── sck da Hotmart ───────────────────────────
/** Preenche o sck das vendas do projeto que ficaram sem (API sales/history). Não destrutivo. */
export async function reconciliarSckProjeto(orgId: string, startDate: number, maxPages = 30): Promise<Record<string, unknown>> {
  if (orgId === ORG_RAFAELA) return { orgId, ok: false, motivo: 'Rafaela usa a rotina própria' }
  const db = dbDaOrg(orgId)
  const basic = await lerConfig(db, 'hotmart_basic')
  if (!basic) return { orgId, ok: false, motivo: 'hotmart_basic não configurado' }

  try {
    const rt = await fetch(`${TOKEN_URL}?grant_type=client_credentials`, {
      method: 'POST',
      headers: { Authorization: `Basic ${basic}`, 'Content-Type': 'application/json', ...BROWSER_HEADERS },
    })
    if (!rt.ok) return { orgId, ok: false, motivo: `Hotmart auth falhou (${rt.status})` }
    const token = (await rt.json()).access_token
    const endDate = Date.now()
    const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

    // 1. transaction → sck, em todos os status
    const apiSck = new Map<string, string>()
    const erros: string[] = []
    for (const status of ['', 'CANCELLED', 'REFUNDED', 'PROTESTED', 'CHARGEBACK', 'EXPIRED']) {
      let pageToken: string | null = null
      let pags = 0
      do {
        const p = new URLSearchParams({ max_results: '100', start_date: String(startDate), end_date: String(endDate) })
        if (status) p.set('transaction_status', status)
        if (pageToken) p.set('page_token', pageToken)
        let r: Response | null = null
        for (let t = 0; t < 4; t++) {
          const x = await fetch(`${SALES_URL}?${p}`, { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...BROWSER_HEADERS } })
          if (x.ok) { r = x; break }
          if (x.status !== 429 && x.status < 500) { erros.push(String(x.status)); break }
          await sleep(1000 * (t + 1))
        }
        if (!r) break
        const j = await r.json()
        for (const it of j.items ?? []) {
          const tx = it.purchase?.transaction
          const sck = it.purchase?.tracking?.source_sck
          if (tx && sck) apiSck.set(tx, sck)
        }
        pageToken = j.page_info?.next_page_token ?? null
        pags++
      } while (pageToken && pags < maxPages)
    }

    // 2. só vendas DO PROJETO ainda sem sck
    let atualizadas = 0
    const txs = [...apiSck.keys()]
    for (let i = 0; i < txs.length; i += 200) {
      const { data: rows } = await db.from('vendas').select('transaction_id').in('transaction_id', txs.slice(i, i + 200)).is('sck', null)
      for (const row of rows ?? []) {
        const sck = apiSck.get(row.transaction_id)!
        const { error } = await db.from('vendas').update({
          sck, criativo: extrairCriativo(sck), fase: extrairFase(sck), campanha: extrairCampanha(sck),
        }).eq('transaction_id', row.transaction_id).is('sck', null)
        if (!error) atualizadas++
      }
    }

    // 3. upsell sem sck herda do front do mesmo comprador (30 dias), dentro do projeto
    let upsellsVinculados = 0
    const { data: upsells } = await db.from('vendas').select('id, buyer_email, data')
      .eq('tipo', 'upsell').is('sck', null).not('buyer_email', 'is', null)
      .gte('data', new Date(startDate).toISOString()).lte('data', new Date(endDate).toISOString())
    for (const up of upsells ?? []) {
      const desde = new Date(new Date(up.data).getTime() - 30 * 24 * 60 * 60 * 1000).toISOString()
      const { data: front } = await db.from('vendas').select('id, criativo, fase, campanha, sck, vsl')
        .eq('buyer_email', up.buyer_email).eq('tipo', 'front').not('sck', 'is', null)
        .gte('data', desde).lte('data', up.data).order('data', { ascending: false }).limit(1).maybeSingle()
      if (front?.sck) {
        const { error } = await db.from('vendas').update({
          venda_front_id: front.id, sck: front.sck, criativo: front.criativo, fase: front.fase,
          campanha: front.campanha, vsl: front.vsl, atribuicao_manual: true,
        }).eq('id', up.id).is('sck', null)
        if (!error) upsellsVinculados++
      }
    }

    // 4. sck sem criativo (formato novo que a extração antiga não pegava)
    const { data: semCriativo } = await db.from('vendas').select('id, sck')
      .is('criativo', null).not('sck', 'is', null).not('transaction_id', 'like', 'manual_%')
      .gte('data', new Date(startDate).toISOString()).range(0, 999)
    for (const r of semCriativo ?? []) {
      const criativo = extrairCriativo(r.sck)
      if (criativo) await db.from('vendas').update({ criativo }).eq('id', r.id).is('criativo', null)
    }

    return { orgId, ok: true, coletadas: apiSck.size, atualizadas, upsellsVinculados, erros: erros.length ? erros : undefined }
  } catch (e) {
    return { orgId, ok: false, motivo: (e as Error).message }
  }
}
