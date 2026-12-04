import { NextResponse } from 'next/server'
import { supabaseAdmin } from '@/lib/supabase'
import { createSupabaseServer } from '@/lib/supabase-server'
import { isSuperAdminEmail } from '@/lib/admin'
import { orgAtiva } from '@/lib/org-ativa'

export const dynamic = 'force-dynamic'

// Projetos que o usuário logado pode abrir no seletor do topo + qual está
// ativo agora. Feito no servidor (service role) pra não depender de RLS no
// navegador. Mesmas regras de lib/org-ativa.ts:
//   - membro → os projetos de que é membro
//   - super-admin (dono do The Track) → todos os projetos
//   - conta antiga sem membership → o projeto mais antigo (Rafaela)
export async function GET() {
  const supabase = await createSupabaseServer()
  const { data: { user } } = await supabase.auth.getUser()
  if (!user) return NextResponse.json({ error: 'não autorizado' }, { status: 401 })

  const superAdmin = isSuperAdminEmail(user.email)

  const [{ data: membros }, { data: todas }] = await Promise.all([
    supabaseAdmin.from('organization_members').select('org_id, role').eq('user_id', user.id),
    supabaseAdmin.from('organizations').select('id, name, created_at').order('created_at', { ascending: true }),
  ])
  const papel = new Map((membros ?? []).map((m: any) => [m.org_id, m.role as 'admin' | 'member']))

  let lista = (todas ?? []).filter((o: any) => superAdmin || papel.has(o.id))
  if (lista.length === 0 && todas?.length) lista = [todas[0]]

  const orgs = lista.map((o: any) => ({
    org_id: o.id,
    org_name: o.name,
    role: papel.get(o.id) ?? (superAdmin ? 'admin' : 'member'),
  }))

  return NextResponse.json({ orgs, ativa: await orgAtiva(), superAdmin })
}
