'use server'

import { supabaseAdmin } from '@/lib/supabase'
import { resolveOrgId } from '@/lib/resolve-org'
import {
  CONFIG_KEY, DEFAULT_WPP_CONFIG, parseWppConfig, WppConfig,
  EVOLUTION_URL, EVOLUTION_INSTANCE, EVOLUTION_APIKEY,
} from '@/lib/whatsapp'
import { dbRafaela, ORG_RAFAELA } from '@/lib/org-db'
import { orgAtiva } from '@/lib/org-ativa'

export async function getWhatsappConfig(): Promise<WppConfig> {
  const { data } = await dbRafaela
    .from('configuracoes')
    .select('valor')
    .eq('chave', CONFIG_KEY)
    .maybeSingle()
  return parseWppConfig(data?.valor)
}

export async function saveWhatsappConfig(config: WppConfig): Promise<{ success: boolean; error?: string }> {
  // O bot é do projeto da Rafaela: só salva com ele selecionado.
  if ((await orgAtiva()) !== ORG_RAFAELA) return { success: false, error: 'O bot do WhatsApp é do projeto da Rafaela.' }
  // Sanitiza minimamente
  const limpo: WppConfig = {
    commands: (config.commands ?? []).map((c) => ({
      id: c.id,
      trigger: (c.trigger ?? '').trim().toLowerCase(),
      enabled: !!c.enabled,
      blocks: Array.isArray(c.blocks) ? c.blocks : [],
      fields: c.fields && typeof c.fields === 'object' ? c.fields : undefined,
      header: c.header ?? '',
      footer: c.footer ?? '',
    })).filter((c) => c.trigger),
    groups: (config.groups ?? []).map((g) => ({
      jid: g.jid,
      name: g.name ?? '',
      enabled: !!g.enabled,
      allowedCommands: Array.isArray(g.allowedCommands) ? g.allowedCommands : undefined,
    })),
    numbers: (config.numbers ?? []).map((n) => ({
      number: (n.number ?? '').replace(/\D/g, ''),
      name: n.name ?? '',
      enabled: !!n.enabled,
      allowedCommands: Array.isArray(n.allowedCommands) ? n.allowedCommands : undefined,
    })).filter((n) => n.number),
  }
  // configuracoes.org_id é NOT NULL — resolve a org de quem está logado.
  const orgId = await resolveOrgId()

  const { error } = await dbRafaela
    .from('configuracoes')
    .upsert({ chave: CONFIG_KEY, valor: JSON.stringify(limpo), org_id: orgId }, { onConflict: 'chave' })
  if (error) return { success: false, error: error.message }
  return { success: true }
}

export interface GrupoWpp { jid: string; name: string }

// Lista os grupos em que o número está (via Evolution). Fonte pra escolher
// quais grupos o bot atende e as permissões de cada um.
export async function listWhatsappGroups(): Promise<{ groups: GrupoWpp[]; error?: string }> {
  if (!EVOLUTION_APIKEY) return { groups: [], error: 'EVOLUTION_APIKEY não configurada' }
  try {
    const ctrl = new AbortController()
    const t = setTimeout(() => ctrl.abort(), 20000)
    const res = await fetch(
      `${EVOLUTION_URL}/group/fetchAllGroups/${EVOLUTION_INSTANCE}?getParticipants=false`,
      { headers: { apikey: EVOLUTION_APIKEY }, signal: ctrl.signal, cache: 'no-store' }
    ).finally(() => clearTimeout(t))
    if (!res.ok) return { groups: [], error: `Evolution ${res.status}` }
    const data = await res.json()
    const arr = Array.isArray(data) ? data : (data?.groups ?? [])
    const groups: GrupoWpp[] = arr
      .filter((g: any) => g?.id?.endsWith?.('@g.us'))
      .map((g: any) => ({ jid: g.id, name: g.subject ?? g.id }))
    return { groups }
  } catch (e: any) {
    return { groups: [], error: e?.message ?? String(e) }
  }
}
