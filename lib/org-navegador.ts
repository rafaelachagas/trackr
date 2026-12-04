'use client'

// Projeto ativo visto do NAVEGADOR — pras poucas páginas que ainda consultam
// o Supabase direto do browser (anon). Pergunta ao servidor (/api/org/ativa),
// que valida o cookie do seletor contra os memberships e aplica o mesmo
// fallback de lib/org-ativa.ts (contas antigas sem membership → Rafaela).
// Memoizado por carregamento de página (trocar de projeto recarrega a página).
//
// Preferível: mover a consulta pra uma rota /api que use bancoDoProjeto().
let pendente: Promise<string | null> | null = null

export function orgAtivaNoNavegador(): Promise<string | null> {
  if (!pendente) {
    pendente = fetch('/api/org/ativa', { cache: 'no-store' })
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => (j?.orgId as string) ?? null)
      .catch(() => null)
  }
  return pendente
}
