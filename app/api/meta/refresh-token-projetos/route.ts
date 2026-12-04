import { NextRequest, NextResponse } from 'next/server'
import { projetosCom, renovarTokenMetaProjeto } from '@/lib/projeto-manutencao'

// Renova o token da Meta dos OUTROS projetos (multi-projeto). O da Rafaela
// continua em /api/meta/refresh-token (intocado). Só o cron da Vercel chama.
export const maxDuration = 60
export const dynamic = 'force-dynamic'

export async function GET(req: NextRequest) {
  const secret = process.env.CRON_SECRET
  if (!secret || req.headers.get('authorization') !== `Bearer ${secret}`) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 })
  }
  const ids = await projetosCom('meta_access_token')
  const resultados = []
  for (const id of ids) resultados.push(await renovarTokenMetaProjeto(id))
  console.log('[refresh-token-projetos]', JSON.stringify(resultados))
  return NextResponse.json({ projetos: ids.length, resultados })
}
