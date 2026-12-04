import { NextRequest, NextResponse } from 'next/server'
import { bancoDoProjeto } from '@/lib/org-ativa'
import { subDays, format } from 'date-fns'
import { toZonedTime } from 'date-fns-tz'
import { criarResolvedor, casaChave } from '@/lib/meta-chave'

const TIMEZONE = 'America/Sao_Paulo'
// Mesma regra do /api/performance-v2: conta reclamada/refunded/chargeback pelo
// valor cheio (o criativo vendeu; reembolso é sinal de qualidade, não desconta
// do ROAS de escala). Só cancelled/expired ficam fora.
const STATUS_RECEITA = ['approved', 'reclamada', 'refunded', 'chargeback']

// faseToken/flagsToken vêm de @/lib/meta-chave (mesma normalização da v2, com o
// marcador de retest) — tem que ser a MESMA função pra chave do modal casar.

/**
 * QUEBRA DIA A DIA do gasto/receita de uma campanha (chave código|fase|flags),
 * pra qualquer janela (7/3/1). Serve pra abrir ao clicar num ROAS e ver a conta
 * completa: dia a dia + total acumulado — a mesma "prova real" que o modal de
 * faturamento já dá, só que também mostrando o gasto.
 */
export async function GET(req: NextRequest) {
  try {
    const { db } = await bancoDoProjeto()
    const chave = req.nextUrl.searchParams.get('chave') || ''
    const janela = Math.max(1, Math.min(30, Number(req.nextUrl.searchParams.get('janela')) || 7))
    const [codigo] = chave.split('|')
    if (!codigo) return NextResponse.json({ error: 'chave inválida' }, { status: 400 })

    const agora = toZonedTime(new Date(), TIMEZONE)
    const hoje = format(agora, 'yyyy-MM-dd')
    const ontem = format(subDays(agora, 1), 'yyyy-MM-dd')
    const inicio = format(subDays(agora, janela), 'yyyy-MM-dd')
    // A campanha de cada venda é decidida olhando os gastos — com a MESMA janela
    // da tabela (7d até hoje), senão a venda cai numa linha lá e noutra aqui.
    const d7 = format(subDays(agora, 7), 'yyyy-MM-dd')
    const desdeGasto = inicio < d7 ? inicio : d7
    const diaSP = (iso: string) => format(toZonedTime(new Date(iso), TIMEZONE), 'yyyy-MM-dd')

    async function fetchAll<T>(build: (from: number, to: number) => any): Promise<T[]> {
      const out: T[] = []
      for (let off = 0; ; off += 1000) {
        const { data, error } = await build(off, off + 999)
        if (error) throw error
        if (!data || data.length === 0) break
        out.push(...(data as T[]))
        if (data.length < 1000) break
      }
      return out
    }

    type G = { valor_gasto: number; data: string; campaign_name: string | null; ad_name: string | null; criativo: string | null }
    type V = { sck: string | null; valor: number; valor_liquido: number | null; data: string; criativo: string | null }

    const [gastos, vendas] = await Promise.all([
      fetchAll<G>((f, t) => db.from('gastos').select('valor_gasto, data, campaign_name, ad_name, criativo')
        .not('ad_id', 'is', null).eq('criativo', codigo).gte('data', desdeGasto).lte('data', hoje).range(f, t)),
      fetchAll<V>((f, t) => db.from('vendas').select('sck, valor, valor_liquido, data, criativo')
        .in('status', STATUS_RECEITA).not('transaction_id', 'like', 'manual_%').eq('criativo', codigo)
        .gte('data', `${inicio}T00:00:00-03:00`).lte('data', `${hoje}T23:59:59.999-03:00`).range(f, t)),
    ])

    // Os dias fora da janela (d7..hoje entra só pra resolver campanha) não somam:
    // o laço abaixo só percorre inicio..ontem.
    const chaves = criarResolvedor(gastos)
    const gastoDaChave = gastos.filter((g) => g.criativo && casaChave(chaves.doGasto(g.criativo, g.campaign_name, g.ad_name), chave))
    const vendaDaChave = vendas.filter((v) => v.criativo && casaChave(chaves.doVenda(v.criativo, v.sck), chave))

    // Monta os dias da janela (inicio..ontem), mesmo os sem gasto/venda.
    const dias: { data: string; gasto: number; receita: number; roas: number | null }[] = []
    for (let n = janela; n >= 1; n--) {
      const dia = format(subDays(agora, n), 'yyyy-MM-dd')
      const gastoDia = gastoDaChave.filter((g) => g.data === dia).reduce((a, g) => a + (Number(g.valor_gasto) || 0), 0)
      const receitaDia = vendaDaChave.filter((v) => diaSP(v.data) === dia).reduce((a, v) => a + (Number(v.valor_liquido ?? v.valor) || 0), 0)
      dias.push({ data: dia, gasto: gastoDia, receita: receitaDia, roas: gastoDia > 0 ? receitaDia / gastoDia : null })
    }

    const totalGasto = dias.reduce((a, d) => a + d.gasto, 0)
    const totalReceita = dias.reduce((a, d) => a + d.receita, 0)

    return NextResponse.json({
      dias,
      total: { gasto: totalGasto, receita: totalReceita, roas: totalGasto > 0 ? totalReceita / totalGasto : null },
      periodo: { de: inicio, ate: ontem },
    })
  } catch (err: any) {
    console.error('[performance-v2/diario]', err)
    return NextResponse.json({ error: err.message ?? 'Erro interno' }, { status: 500 })
  }
}
