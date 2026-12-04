'use client'

// Webhook da Hotmart do PROJETO ATIVO (multi-projeto). Não aparece no projeto
// da Rafaela — ela segue com a URL de sempre (/api/webhooks/hotmart).
import { useEffect, useState } from 'react'
import { Copy, Check, Save } from 'lucide-react'
import { supabase } from '@/lib/supabase'
import { orgAtivaNoNavegador } from '@/lib/org-navegador'
import { ORG_RAFAELA } from '@/lib/org-constantes'

export default function WebhookHotmartProjeto() {
  const [orgId, setOrgId] = useState<string | null>(null)
  const [hottok, setHottok] = useState('')
  const [copiado, setCopiado] = useState(false)
  const [salvando, setSalvando] = useState(false)

  useEffect(() => {
    orgAtivaNoNavegador().then(async (id) => {
      if (!id || id === ORG_RAFAELA) return
      setOrgId(id)
      const { data } = await supabase.from('configuracoes').select('valor')
        .eq('org_id', id).eq('chave', 'hotmart_hottok').maybeSingle()
      setHottok(data?.valor ?? '')
    })
  }, [])

  if (!orgId) return null
  const url = `${window.location.origin}/api/webhooks/hotmart/p/${orgId}`

  async function salvar() {
    setSalvando(true)
    const { error } = await supabase.from('configuracoes').upsert(
      { chave: 'hotmart_hottok', valor: hottok.trim(), org_id: orgId, updated_at: new Date().toISOString() },
      { onConflict: 'org_id,chave' })
    setSalvando(false)
    alert(error ? `Erro: ${error.message}` : 'Hottok salvo!')
  }

  return (
    <div className="mb-5 rounded-xl border border-border bg-muted/30 p-5 flex flex-col gap-3">
      <div>
        <p className="text-sm font-bold text-foreground">Webhook da Hotmart deste projeto</p>
        <p className="text-xs text-muted-foreground mt-1">
          Na Hotmart: Ferramentas → Webhook (API e notificações) → cadastrar esta URL, versão 2.0.0,
          com os eventos de compra. Depois copie o <b>hottok</b> que a Hotmart mostra e cole aqui.
          As vendas entram sozinhas, só neste projeto.
        </p>
      </div>
      <div className="flex items-center gap-2">
        <code className="flex-1 truncate rounded-lg border border-border bg-card px-3 py-2 text-xs">{url}</code>
        <button
          onClick={() => { navigator.clipboard.writeText(url); setCopiado(true); setTimeout(() => setCopiado(false), 1500) }}
          className="flex items-center gap-1.5 px-3 py-2 rounded-lg border border-border bg-card text-xs hover:bg-muted"
        >
          {copiado ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
          {copiado ? 'Copiado' : 'Copiar'}
        </button>
      </div>
      <div className="flex items-center gap-2">
        <input
          value={hottok}
          onChange={(e) => setHottok(e.target.value)}
          placeholder="hottok da Hotmart"
          className="flex-1 rounded-lg border border-border bg-card px-3 py-2 text-xs"
        />
        <button
          onClick={salvar}
          disabled={salvando || !hottok.trim()}
          className="flex items-center gap-1.5 px-3 py-2 rounded-lg bg-[#2E90FA] text-white text-xs font-semibold disabled:opacity-50"
        >
          <Save className="w-3.5 h-3.5" />
          {salvando ? 'Salvando...' : 'Salvar hottok'}
        </button>
      </div>
    </div>
  )
}
