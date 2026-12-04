'use server'

import { bancoDoProjeto } from '@/lib/org-ativa'
import type { DbDaOrg } from '@/lib/org-db'

// Afazeres — lista de tarefas do The Track, guardada em `configuracoes` como JSON
// (afazeres_<orgId>), sem tabela nova. Persiste por organização (todos veem a
// mesma lista, some do localStorage do exemplo).

export type SecaoAfazer = 'urgente' | 'andamento' | 'planejado' | 'rotina'
export type PrioridadeAfazer = 'alta' | 'media' | 'baixa' | 'rotina'

export interface Afazer {
  id: string
  titulo: string
  descricao?: string
  secao: SecaoAfazer
  prioridade: PrioridadeAfazer
  prazo?: string        // texto livre, ex.: "Até sexta"
  feito: boolean
  criadoEm: string
}

async function ler(db: DbDaOrg): Promise<Afazer[]> {
  try {
    const { data } = await db.from('configuracoes').select('valor').eq('chave', `afazeres_${db.orgId}`).maybeSingle()
    return data?.valor ? JSON.parse(data.valor) : []
  } catch { return [] }
}
async function gravar(db: DbDaOrg, itens: Afazer[]) {
  await db.from('configuracoes').upsert(
    { chave: `afazeres_${db.orgId}`, valor: JSON.stringify(itens.slice(0, 500)), updated_at: new Date().toISOString() },
    { onConflict: 'chave' })
}

export async function listarAfazeres(): Promise<{ success: boolean; data: Afazer[] }> {
  const { db } = await bancoDoProjeto()
  return { success: true, data: await ler(db) }
}

export async function adicionarAfazer(input: {
  titulo: string; descricao?: string; secao: SecaoAfazer; prioridade: PrioridadeAfazer; prazo?: string
}): Promise<{ success: boolean; data?: Afazer[]; error?: string }> {
  try {
    const { db } = await bancoDoProjeto()
    if (!input.titulo?.trim()) return { success: false, error: 'O título é obrigatório.' }
    const itens = await ler(db)
    itens.unshift({
      id: `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`,
      titulo: input.titulo.trim(),
      descricao: input.descricao?.trim() || undefined,
      secao: input.secao,
      prioridade: input.prioridade,
      prazo: input.prazo?.trim() || undefined,
      feito: false,
      criadoEm: new Date().toISOString(),
    })
    await gravar(db, itens)
    return { success: true, data: itens }
  } catch (e: any) { return { success: false, error: e.message } }
}

export async function atualizarAfazer(id: string, patch: Partial<Omit<Afazer, 'id' | 'criadoEm'>>): Promise<{ success: boolean; data: Afazer[] }> {
  const { db } = await bancoDoProjeto()
  const itens = await ler(db)
  const it = itens.find((x) => x.id === id)
  if (it) {
    if (patch.titulo !== undefined) it.titulo = patch.titulo.trim()
    if (patch.descricao !== undefined) it.descricao = patch.descricao?.trim() || undefined
    if (patch.secao !== undefined) it.secao = patch.secao
    if (patch.prioridade !== undefined) it.prioridade = patch.prioridade
    if (patch.prazo !== undefined) it.prazo = patch.prazo?.trim() || undefined
    if (patch.feito !== undefined) it.feito = patch.feito
    await gravar(db, itens)
  }
  return { success: true, data: itens }
}

export async function alternarAfazer(id: string): Promise<{ success: boolean; data: Afazer[] }> {
  const { db } = await bancoDoProjeto()
  const itens = await ler(db)
  const it = itens.find((x) => x.id === id)
  if (it) { it.feito = !it.feito; await gravar(db, itens) }
  return { success: true, data: itens }
}

export async function removerAfazer(id: string): Promise<{ success: boolean; data: Afazer[] }> {
  const { db } = await bancoDoProjeto()
  const itens = (await ler(db)).filter((x) => x.id !== id)
  await gravar(db, itens)
  return { success: true, data: itens }
}

// ---- Link público (somente leitura) pra compartilhar o andamento ----
// Guarda os dois lados no `configuracoes`: afazeres_share_<org> = token (pra a
// página saber o token atual) e afazeres_pub_<token> = orgId (pra a página
// pública resolver de volta sem login).
async function tokenAtual(db: DbDaOrg): Promise<string | null> {
  const { data } = await db.from('configuracoes').select('valor').eq('chave', `afazeres_share_${db.orgId}`).maybeSingle()
  return data?.valor || null
}

export async function statusLinkPublico(): Promise<{ token: string | null }> {
  const { db } = await bancoDoProjeto()
  return { token: await tokenAtual(db) }
}

export async function gerarLinkPublico(): Promise<{ success: boolean; token?: string; error?: string }> {
  try {
    const { db, orgId } = await bancoDoProjeto()
    let token = await tokenAtual(db)
    if (!token) {
      token = Math.random().toString(36).slice(2, 10) + Math.random().toString(36).slice(2, 10)
      const now = new Date().toISOString()
      await db.from('configuracoes').upsert({ chave: `afazeres_share_${orgId}`, valor: token, updated_at: now }, { onConflict: 'chave' })
      await db.from('configuracoes').upsert({ chave: `afazeres_pub_${token}`, valor: orgId, updated_at: now }, { onConflict: 'chave' })
    }
    return { success: true, token }
  } catch (e: any) { return { success: false, error: e.message } }
}

export async function revogarLinkPublico(): Promise<{ success: boolean }> {
  const { db, orgId } = await bancoDoProjeto()
  const token = await tokenAtual(db)
  if (token) await db.from('configuracoes').delete().eq('chave', `afazeres_pub_${token}`)
  await db.from('configuracoes').delete().eq('chave', `afazeres_share_${orgId}`)
  return { success: true }
}
