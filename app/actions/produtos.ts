'use server'

import { bancoDoProjeto } from '@/lib/org-ativa'

export async function getProdutos() {
  const { db } = await bancoDoProjeto()
  const { data, error } = await db
    .from('produtos_mapeamento')
    .select('*')
    .order('created_at', { ascending: false })

  if (error) {
    console.error('Erro ao buscar produtos:', error)
    return { success: false, error: error.message }
  }

  return { success: true, data }
}

export async function addProduto(nome: string, tipo: 'front' | 'upsell') {
  // produtos_mapeamento.org_id é NOT NULL — sem isso o insert falha
  // ("null value in column org_id") pra QUALQUER produto novo.
  const { db, orgId } = await bancoDoProjeto()
  const { data, error } = await db
    .from('produtos_mapeamento')
    .insert([{ nome_produto: nome, tipo: tipo, org_id: orgId }])
    .select()

  if (error) {
    console.error('Erro ao adicionar produto:', error)
    return { success: false, error: error.message }
  }

  return { success: true, data }
}

export async function deleteProduto(id: string) {
  const { db } = await bancoDoProjeto()
  const { error } = await db
    .from('produtos_mapeamento')
    .delete()
    .eq('id', id)

  if (error) {
    console.error('Erro ao excluir produto:', error)
    return { success: false, error: error.message }
  }

  return { success: true }
}
