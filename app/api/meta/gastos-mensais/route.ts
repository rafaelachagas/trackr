import { NextResponse } from 'next/server'
import { bancoDoProjeto } from '@/lib/org-ativa'

// Sem isso o Next cacheia a resposta (rota GET sem API dinâmica) e o card
// "Gasto Mensal" fica mostrando número velho mesmo depois de sincronizar.
export const dynamic = 'force-dynamic'

export async function GET() {
  const { db } = await bancoDoProjeto()
  // Start of the month 2 months ago = 3 months total (e.g. April, May, June when today is June)
  const hoje = new Date()
  const dataInicio = new Date(Date.UTC(hoje.getUTCFullYear(), hoje.getUTCMonth() - 2, 1))
    .toISOString()
    .slice(0, 10)

  // PostgREST corta em 1000 linhas por request (db-max-rows). Se pedir range de
  // 10000, ele devolve só as 1000 mais recentes (Agosto) e o loop para achando
  // que acabou — Junho/Julho sumiam. pageSize TEM que ser <= 1000. Ver memory
  // paginacao-1000-postgrest.
  let page = 0
  const pageSize = 1000
  const mapa: Record<string, number> = {}

  while (true) {
    const { data, error } = await db
      .from('gastos')
      .select('data, valor_gasto')
      .not('ad_id', 'is', null)
      .gte('data', dataInicio)
      .order('data', { ascending: false })
      .range(page * pageSize, (page + 1) * pageSize - 1)

    if (error) {
      console.error('[gastos-mensais]', error)
      return NextResponse.json({ gastos: [], error: error.message }, { status: 500 })
    }

    for (const g of data ?? []) {
      const mes = (g.data as string).slice(0, 7)
      mapa[mes] = (mapa[mes] ?? 0) + (g.valor_gasto ?? 0)
    }

    if (!data || data.length < pageSize) break
    page++
    if (page > 20) break // safety
  }

  // Always include the last 3 months even if they have R$0
  const meses3: string[] = []
  for (let i = 2; i >= 0; i--) {
    const d = new Date(Date.UTC(hoje.getUTCFullYear(), hoje.getUTCMonth() - i, 1))
    meses3.push(d.toISOString().slice(0, 7))
  }

  const gastos = meses3
    .map((mes) => ({ mes, total: mapa[mes] ?? 0 }))
    .sort((a, b) => b.mes.localeCompare(a.mes))

  return NextResponse.json({ gastos, debug: { dataInicio, pages: page + 1 } })
}
