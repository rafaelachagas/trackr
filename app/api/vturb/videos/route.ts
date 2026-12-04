import { NextResponse } from 'next/server'
import { bancoDoProjeto } from '@/lib/org-ativa'

export async function GET() {
  const { db } = await bancoDoProjeto()
  const { data: vsls, error } = await db
    .from('vsls')
    .select('*')
    .order('nome')

  if (error) {
    return NextResponse.json({ error: error.message }, { status: 500 })
  }

  return NextResponse.json(vsls ?? [])
}
