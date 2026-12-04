'use client'

import { useEffect, useState } from 'react'
import { createSupabaseBrowser } from '@/lib/supabase-browser'
import type { User } from '@supabase/supabase-js'

export interface OrgMembership {
  org_id: string
  org_name: string
  role: 'admin' | 'member'
}

// Cookie lido pelo servidor (lib/org-ativa.ts) pra saber o projeto ativo.
// O servidor revalida — o cookie sozinho não dá acesso a nada.
function gravarCookieOrg(orgId: string) {
  document.cookie = `org_ativa=${orgId}; path=/; max-age=31536000; samesite=lax`
}

export function useAuth() {
  const [user, setUser] = useState<User | null>(null)
  const [orgs, setOrgs] = useState<OrgMembership[]>([])
  const [activeOrg, setActiveOrgState] = useState<OrgMembership | null>(null)
  const [loading, setLoading] = useState(true)
  const [superAdmin, setSuperAdmin] = useState(false)

  useEffect(() => {
    const supabase = createSupabaseBrowser()

    // Lista vem do servidor (/api/org/minhas): não depende de RLS no
    // navegador e usa a MESMA regra que o servidor usa pra filtrar os dados.
    async function loadOrgs(_userId: string) {
      try {
        const r = await fetch('/api/org/minhas', { cache: 'no-store' })
        if (!r.ok) return
        const j = await r.json()
        const memberships: OrgMembership[] = j.orgs ?? []
        setOrgs(memberships)
        setSuperAdmin(!!j.superAdmin)
        const found = memberships.find(m => m.org_id === j.ativa) ?? memberships[0] ?? null
        setActiveOrgState(found)
        if (found) {
          gravarCookieOrg(found.org_id)
          try { localStorage.setItem('activeOrgId', found.org_id) } catch {}
        }
      } catch {}
    }

    // Carrega imediatamente com getUser (não depende de evento)
    supabase.auth.getUser().then(({ data: { user } }) => {
      if (user) {
        setUser(user)
        loadOrgs(user.id).finally(() => setLoading(false))
      } else {
        setLoading(false)
      }
    })

    // Listener só para login/logout explícitos
    const { data: { subscription } } = supabase.auth.onAuthStateChange((event, session) => {
      if (event === 'SIGNED_IN' && session?.user) {
        setUser(session.user)
        loadOrgs(session.user.id)
      }
      if (event === 'SIGNED_OUT') {
        setUser(null)
        setOrgs([])
        setActiveOrgState(null)
      }
    })

    return () => subscription.unsubscribe()
  }, [])

  function setActiveOrg(org: OrgMembership) {
    if (org.org_id === activeOrg?.org_id) return
    setActiveOrgState(org)
    try { localStorage.setItem('activeOrgId', org.org_id) } catch {}
    gravarCookieOrg(org.org_id)
    // Tudo na tela é do projeto anterior: recarrega pra buscar do novo.
    window.location.reload()
  }

  async function signOut() {
    await fetch('/api/auth/signout', { method: 'POST' })
    window.location.replace('/login')
  }

  return { user, orgs, activeOrg, setActiveOrg, loading, signOut, superAdmin }
}
