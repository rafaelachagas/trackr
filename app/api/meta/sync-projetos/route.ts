import { NextRequest, NextResponse } from 'next/server'
import { orgAtiva } from '@/lib/org-ativa'
import { ORG_RAFAELA } from '@/lib/org-db'
import { projetosComMeta, sincronizarMetaProjeto } from '@/lib/projeto-meta'

// Sync de gasto da Meta dos OUTROS projetos (multi-projeto). A da Rafaela
// continua sendo /api/meta/sync (intocada) — esta rota nunca toca nela.
//   - Cron da Vercel (Bearer CRON_SECRET): todos os projetos com Meta conectada
//   - Usuário logado: só o projeto ativo no seletor
// ?dias=N (padrão 3, máx 90).
export const maxDuration = 300
export const dynamic = 'force-dynamic'

export async function GET(req: NextRequest) {
  const dias = parseInt(req.nextUrl.searchParams.get('dias') ?? '3') || 3
  const secret = process.env.CRON_SECRET
  const ehCron = !!secret && req.headers.get('authorization') === `Bearer ${secret}`

  if (ehCron) {
    const ids = await projetosComMeta()
    const resultados = []
    for (const id of ids) resultados.push(await sincronizarMetaProjeto(id, dias))
    return NextResponse.json({ projetos: resultados.length, resultados })
  }

  const orgId = await orgAtiva()
  if (!orgId || orgId === ORG_RAFAELA) {
    return NextResponse.json({ message: 'Projeto da Rafaela usa /api/meta/sync' })
  }
  const r = await sincronizarMetaProjeto(orgId, dias)
  return NextResponse.json(r, { status: r.ok ? 200 : 400 })
}
