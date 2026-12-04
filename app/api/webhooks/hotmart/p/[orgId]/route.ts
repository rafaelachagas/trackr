import { NextRequest, NextResponse } from 'next/server'
import { processarWebhookProjeto, projetoValido } from '@/lib/projeto-hotmart'
import type { HotmartWebhookPayload } from '@/types'

// Webhook da Hotmart de UM projeto (multi-projeto). A URL carrega o id do
// projeto; o hottok validado é o DO PROJETO. O webhook da Rafaela continua
// sendo /api/webhooks/hotmart (intocado) — esta rota recusa o projeto dela.
export const maxDuration = 30

export async function POST(request: NextRequest, { params }: { params: Promise<{ orgId: string }> }) {
  const { orgId } = await params
  try {
    if (!(await projetoValido(orgId))) {
      return NextResponse.json({ error: 'Projeto inválido' }, { status: 404 })
    }
    const payload = (await request.json()) as HotmartWebhookPayload
    const r = await processarWebhookProjeto(orgId, request.headers.get('x-hotmart-hottok'), payload)
    return NextResponse.json(r.body, { status: r.status })
  } catch (e) {
    console.error('[Hotmart/projeto] erro inesperado:', (e as Error).message)
    return NextResponse.json({ error: 'Internal server error' }, { status: 500 })
  }
}
