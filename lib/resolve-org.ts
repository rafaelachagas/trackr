'use server'

import { orgAtiva } from '@/lib/org-ativa'

// Resolve o org_id de quem está chamando a server action = o PROJETO ATIVO
// escolhido no seletor do topo (cookie `org_ativa`), validado contra os
// memberships do usuário. Regras completas em lib/org-ativa.ts.
// Sem sessão ou sem membership → projeto mais antigo (Rafaela), como antes.
export async function resolveOrgId(): Promise<string | null> {
  return orgAtiva()
}
