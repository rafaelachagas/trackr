import { NextResponse } from 'next/server'
import { bancoDoProjeto } from '@/lib/org-ativa'

export async function GET() {
  const { db } = await bancoDoProjeto()
  const { data: configs } = await db.from('configuracoes').select('*')
  const token = configs?.find(c => c.chave === 'meta_access_token')?.valor

  if (!token) {
    return NextResponse.json({ error: 'Não conectado ao Meta Ads' }, { status: 401 })
  }

  const res = await fetch(
    `https://graph.facebook.com/v25.0/me/adaccounts?fields=id,name,account_status,currency&limit=50&access_token=${token}`
  )
  const json = await res.json()

  if (json.error) {
    return NextResponse.json({ error: json.error.message, code: json.error.code, type: json.error.type }, { status: 400 })
  }

  return NextResponse.json({ accounts: json.data ?? [] })
}
