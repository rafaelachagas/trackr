'use server'

import { bancoDoProjeto } from '@/lib/org-ativa'

// Multi-projeto: simulações do PROJETO ATIVO (lib/org-ativa.ts); o db já filtra/grava org_id.

export interface SimulacaoResumo {
  id: string
  nome: string
  dados: any
  created_at: string
}

export async function listarSimulacoes(): Promise<SimulacaoResumo[]> {
  const { db } = await bancoDoProjeto()
  const { data, error } = await db
    .from('simulacoes_funil')
    .select('id, nome, dados, created_at')
    .order('created_at', { ascending: false })
  if (error) return []
  return (data ?? []) as SimulacaoResumo[]
}

export async function salvarSimulacao(nome: string, dados: any, id?: string): Promise<{ success: boolean; id?: string; error?: string }> {
  const { db } = await bancoDoProjeto()
  const nomeLimpo = (nome ?? '').trim() || 'Sem nome'
  if (id) {
    const { error } = await db
      .from('simulacoes_funil')
      .update({ nome: nomeLimpo, dados, updated_at: new Date().toISOString() })
      .eq('id', id)
    if (error) return { success: false, error: error.message }
    return { success: true, id }
  }
  const { data, error } = await db
    .from('simulacoes_funil')
    .insert({ nome: nomeLimpo, dados })
    .select('id').single()
  if (error) return { success: false, error: error.message }
  return { success: true, id: data?.id }
}

export async function deletarSimulacao(id: string): Promise<{ success: boolean; error?: string }> {
  const { db } = await bancoDoProjeto()
  const { error } = await db
    .from('simulacoes_funil')
    .delete().eq('id', id)
  if (error) return { success: false, error: error.message }
  return { success: true }
}
