import { NextResponse } from 'next/server'
import { bancoDoProjeto } from '@/lib/org-ativa'
import { extrairCriativoCompleto } from '@/lib/utils'

export interface HistoricoCriativo {
  criativo: string          // código (ad12) — chave do gasto Meta
  nome_completo: string | null // nome descritivo (parte 3 do sck), representativo
  gasto_total: number
  receita_total: number
  roas: number | null
  vendas: number
}

// Paginação: o PostgREST corta em 1000 linhas por request. O histórico é geral
// (sem filtro de data), então gastos/vendas manuais passam MUITO de 1000 — sem
// isso, criativos sumiam da lista e os totais saíam parciais.
async function fetchAll<T>(build: (from: number, to: number) => any): Promise<T[]> {
  const todas: T[] = []
  for (let offset = 0; ; offset += 1000) {
    const { data, error } = await build(offset, offset + 999)
    if (error) throw error
    if (!data || data.length === 0) break
    todas.push(...(data as T[]))
    if (data.length < 1000) break
  }
  return todas
}

// HISTÓRICO AUTOMÁTICO (todo o período), reconciliado com o painel V2:
//   - GASTO: gastos REAIS da Meta (ad_id IS NOT NULL), agrupados pelo código
//     do criativo (ad12, ad54...) extraído no sync.
//   - RECEITA: vendas REAIS da Hotmart (não-manuais) com código de anúncio no
//     sck (criativo != null) — mesmo universo do V2. Faturamento LÍQUIDO
//     (valor_liquido, fallback valor), pra o ROAS bater com o painel automático.
// Sem filtro de data e sem filtro de "ativos": é o acumulado geral, incluindo
// criativo já pausado.
export async function GET() {
  const { db } = await bancoDoProjeto()
  const [gastos, vendas] = await Promise.all([
    fetchAll<{ criativo: string; valor_gasto: number }>((from, to) =>
      db
        .from('gastos')
        .select('criativo, valor_gasto')
        .not('ad_id', 'is', null)
        .not('criativo', 'is', null)
        .range(from, to)
    ),
    fetchAll<{ criativo: string; sck: string | null; valor: number; valor_liquido: number | null }>((from, to) =>
      db
        .from('vendas')
        .select('criativo, sck, valor, valor_liquido')
        .eq('status', 'approved')
        .not('transaction_id', 'like', 'manual_%')
        .not('criativo', 'is', null)
        .range(from, to)
    ),
  ])

  const gastoMap = new Map<string, number>()
  for (const g of gastos ?? []) {
    gastoMap.set(g.criativo, (gastoMap.get(g.criativo) ?? 0) + Number(g.valor_gasto))
  }

  const receitaMap = new Map<string, number>()
  const vendasMap = new Map<string, number>()
  // por código, conta cada nome completo (parte 3 do sck) pra eleger o mais
  // representativo (o que mais vendeu) como rótulo da linha.
  const nomeContagem = new Map<string, Map<string, number>>()
  for (const v of vendas ?? []) {
    receitaMap.set(v.criativo, (receitaMap.get(v.criativo) ?? 0) + Number(v.valor_liquido ?? v.valor))
    vendasMap.set(v.criativo, (vendasMap.get(v.criativo) ?? 0) + 1)
    const nome = extrairCriativoCompleto(v.sck)
    if (nome) {
      const m = nomeContagem.get(v.criativo) ?? new Map<string, number>()
      m.set(nome, (m.get(nome) ?? 0) + 1)
      nomeContagem.set(v.criativo, m)
    }
  }
  const nomeDe = (codigo: string): string | null => {
    const m = nomeContagem.get(codigo); if (!m) return null
    let melhor: string | null = null, max = -1
    for (const [nome, n] of m) if (n > max) { max = n; melhor = nome }
    return melhor
  }

  const criativos = new Set([...gastoMap.keys(), ...receitaMap.keys()])
  const resultado: HistoricoCriativo[] = []

  for (const criativo of criativos) {
    const gasto = gastoMap.get(criativo) ?? 0
    const receita = receitaMap.get(criativo) ?? 0
    resultado.push({
      criativo,
      nome_completo: nomeDe(criativo),
      gasto_total: gasto,
      receita_total: receita,
      roas: gasto > 0 ? receita / gasto : null,
      vendas: vendasMap.get(criativo) ?? 0,
    })
  }

  // Do mais escalado (maior investimento) ao menos escalado.
  resultado.sort((a, b) => b.gasto_total - a.gasto_total)

  return NextResponse.json({ criativos: resultado })
}
