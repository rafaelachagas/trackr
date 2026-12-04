import { NextResponse } from 'next/server'
import { supabaseAdmin } from '@/lib/supabase'
import { bancoDoProjeto } from '@/lib/org-ativa'

export async function GET() {
  const { db } = await bancoDoProjeto()
  const { data: ultimaSync } = await db
    .from('configuracoes')
    .select('valor')
    .eq('chave', 'meta_ultima_sync')
    .single()

  const { data: logs } = await supabaseAdmin
    .from('sync_logs')
    .select('*')
    .eq('tipo', 'meta')
    .order('created_at', { ascending: false })
    .limit(5)

  return NextResponse.json({
    ultima_sync: ultimaSync?.valor ?? null,
    logs: logs ?? [],
  })
}
