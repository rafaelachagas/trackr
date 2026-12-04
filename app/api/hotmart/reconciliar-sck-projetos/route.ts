import { NextRequest, NextResponse } from 'next/server'
import { projetosCom, reconciliarSckProjeto } from '@/lib/projeto-manutencao'

// Reconcilia o sck das vendas dos OUTROS projetos (multi-projeto). O da
// Rafaela continua em /api/hotmart/reconciliar-sck (intocado). Só o cron chama.
export const maxDuration = 300
export const dynamic = 'force-dynamic'

export async function GET(req: NextRequest) {
  const secret = process.env.CRON_SECRET
  if (!secret || req.headers.get('authorization') !== `Bearer ${secret}`) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 })
  }
  const dias = Number(req.nextUrl.searchParams.get('dias') ?? '3') || 3
  const desde = Date.now() - dias * 24 * 60 * 60 * 1000
  const ids = await projetosCom('hotmart_basic')
  const resultados = []
  for (const id of ids) resultados.push(await reconciliarSckProjeto(id, desde))
  console.log('[reconciliar-sck-projetos]', JSON.stringify(resultados))
  return NextResponse.json({ projetos: ids.length, resultados })
}
