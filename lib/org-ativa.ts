// ————————————————————————————————————————————————————————————————
// PROJETO (organização) ATIVO — multi-projeto estilo Utmify (dez/2026).
//
// O seletor no topo (components/ui/Topbar.tsx → hooks/useAuth.ts) grava o
// projeto escolhido no cookie `org_ativa`. Aqui o servidor lê esse cookie e
// CONFERE que o usuário pode ver aquele projeto:
//   1. cookie aponta pra um projeto do qual o usuário é membro → ele
//   2. super-admin (dono do The Track) → qualquer projeto que exista
//   3. senão → o primeiro projeto de que o usuário é membro
//   4. usuário sem nenhum membership (contas antigas, de antes de existir
//      organização) ou chamada sem sessão (cron/webhook) → o projeto mais
//      antigo = Rafaela. É EXATAMENTE o comportamento de antes, pra nada
//      mudar pra quem já usa.
//
// Nunca confie no cookie sem passar por aqui: ele vem do navegador.
// Sem 'use server' neste arquivo de propósito (ver memória use-server-export-type).
// ————————————————————————————————————————————————————————————————
import { cache } from 'react'
import { cookies } from 'next/headers'
import { supabaseAdmin } from '@/lib/supabase'
import { createSupabaseServer } from '@/lib/supabase-server'
import { isSuperAdminEmail } from '@/lib/admin'
import { dbDaOrg } from '@/lib/org-db'

export const COOKIE_ORG_ATIVA = 'org_ativa'

const projetoMaisAntigo = cache(async (): Promise<string | null> => {
  const { data } = await supabaseAdmin
    .from('organizations')
    .select('id')
    .order('created_at', { ascending: true })
    .limit(1)
    .maybeSingle()
  return data?.id ?? null
})

/** org_id do projeto ativo desta requisição (memoizado por requisição). */
export const orgAtiva = cache(async (): Promise<string | null> => {
  let pedido: string | undefined
  try {
    pedido = (await cookies()).get(COOKIE_ORG_ATIVA)?.value
  } catch {
    // fora de um request (script) — segue sem cookie
  }

  try {
    const supabase = await createSupabaseServer()
    const { data: { user } } = await supabase.auth.getUser()
    if (user) {
      const { data: membros } = await supabaseAdmin
        .from('organization_members')
        .select('org_id')
        .eq('user_id', user.id)
        .order('created_at', { ascending: true })
      const ids = (membros ?? []).map((m: { org_id: string }) => m.org_id)

      if (pedido && ids.includes(pedido)) return pedido

      if (pedido && isSuperAdminEmail(user.email)) {
        const { data: existe } = await supabaseAdmin
          .from('organizations').select('id').eq('id', pedido).maybeSingle()
        if (existe?.id) return existe.id
      }

      if (ids.length > 0) return ids[0]
    }
  } catch {
    // sem sessão (cron/webhook): cai no projeto mais antigo, como sempre foi
  }

  return projetoMaisAntigo()
})

/** Atalho: orgId + cliente do banco já preso nesse projeto. */
export async function bancoDoProjeto() {
  const orgId = await orgAtiva()
  if (!orgId) throw new Error('Nenhum projeto (organização) encontrado')
  return { orgId, db: dbDaOrg(orgId) }
}

/** Banco do projeto ativo; sem sessão (cron/webhook) = projeto mais antigo. */
export async function dbPadrao() {
  return (await bancoDoProjeto()).db
}
