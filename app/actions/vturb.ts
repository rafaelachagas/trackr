'use server'

import { bancoDoProjeto } from '@/lib/org-ativa'
import { revalidatePath } from 'next/cache'
import { mascararToken } from '@/lib/vturb'

const CHAVE = 'vturb_api_key'

// Status da conexão (sem devolver o token em claro — só a máscara).
export async function getVturbStatus() {
  try {
    const { db } = await bancoDoProjeto()
    const { data } = await db
      .from('configuracoes').select('valor, updated_at').eq('chave', CHAVE).maybeSingle()
    const token = data?.valor?.toString().trim() ?? ''
    return {
      success: true,
      conectado: !!token,
      mascara: token ? mascararToken(token) : null,
      atualizadoEm: data?.updated_at ?? null,
    }
  } catch (e: any) {
    return { success: false, error: e.message, conectado: false, mascara: null, atualizadoEm: null }
  }
}

export async function salvarVturbKey(key: string) {
  const { db, orgId: org_id } = await bancoDoProjeto()
  if (!org_id) return { success: false, error: 'Organização não encontrada. Faça login novamente.' }
  const token = (key || '').trim()
  if (token.length < 20) return { success: false, error: 'Chave inválida — cole a API Key completa da VTurb.' }

  const { error } = await db.from('configuracoes').upsert(
    { chave: CHAVE, valor: token, org_id, updated_at: new Date().toISOString() },
    { onConflict: 'chave' }
  )
  if (error) return { success: false, error: error.message }
  revalidatePath('/data-sources/vturb')
  return { success: true }
}

export async function removerVturbKey() {
  const { db } = await bancoDoProjeto()
  const { error } = await db.from('configuracoes').delete().eq('chave', CHAVE)
  if (error) return { success: false, error: error.message }
  revalidatePath('/data-sources/vturb')
  return { success: true }
}
