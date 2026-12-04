import { NextResponse } from 'next/server'
import { orgAtiva } from '@/lib/org-ativa'

export const dynamic = 'force-dynamic'

// Projeto ativo desta sessão, já validado (ver lib/org-ativa.ts).
export async function GET() {
  return NextResponse.json({ orgId: await orgAtiva() })
}
