'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { useState, useEffect } from 'react'
import { LayoutGrid,
  LayoutDashboard, TrendingUp, Settings, Zap, RefreshCw, LogOut,
  ShoppingBag, ShoppingCart, PlusCircle, Film, Database, DollarSign,
  CreditCard, Menu as MenuIcon, X, Eye, EyeOff, Sun, Moon, Trophy, MessageCircle,
  Wrench, Binoculars, Search, Video, MonitorPlay, Brain, FolderSearch, Wand2, Bell,
  Filter as FilterIcon, FileText, Clapperboard, ListTodo, Tags, AudioLines, Building2, Check, ChevronDown,
} from 'lucide-react'
import { useDashboard } from '@/context/DashboardContext'
import FacebookIcon from '@/components/ui/FacebookIcon'
import { useAuth } from '@/hooks/useAuth'
import BrandLogo from '@/components/ui/BrandLogo'

const navigation = [
  { href: '/overview', label: 'Visão Geral', icon: LayoutDashboard },
  { href: '/sales', label: 'Vendas', icon: ShoppingCart },
  { href: '/campaigns', label: 'Meta', icon: FacebookIcon },
  // Criativos e Lançamento (cadastro manual) ocultos — puxados automaticamente.
  { href: '/sales-creatives', label: 'Vendas × Criativos', icon: Trophy },
  { href: '/whatsapp', label: 'WhatsApp', icon: MessageCircle },
  { href: '/ad-analysis', label: 'Analisar Criativos', icon: Film },
  { href: '/vsls', label: 'Análise de VSL', icon: MonitorPlay },
  { href: '/funnel', label: 'Análise de Funil', icon: FilterIcon },
]

const dataSources = [
  { href: '/data-sources/sales', label: 'Vendas', icon: DollarSign },
  { href: '/data-sources/ad-accounts', label: 'Contas de anúncios', icon: CreditCard },
  { href: '/data-sources/vturb', label: 'VTurb', icon: Video },
]

const ferramentas = [
  { href: '/tools/ad-tracker', label: 'Rastreador de Anúncios', icon: Binoculars },
  { href: '/tools/content-tracker', label: 'Rastreador de Conteúdos', icon: Clapperboard },
  { href: '/tools/transcribe', label: 'Transcrição rápida', icon: FileText },
  { href: '/tools/page-analyzer', label: 'Analisador de Páginas', icon: Search },
  { href: '/tools/swipe-file', label: 'Swipe File', icon: FolderSearch },
  { href: '/tools/copy-generator', label: 'Gerador de Copy', icon: Wand2 },
  { href: '/tools/alerts', label: 'Central de Alertas', icon: Bell },
  { href: '/tools/simulator', label: 'Simulador de Funil', icon: TrendingUp },
  { href: '/tools/ad-naming', label: 'Gerador de Nomenclatura', icon: Tags },
  { href: '/tools/audio-camouflage', label: 'Camuflagem de Criativos', icon: AudioLines },
  { href: '/tools/censor', label: 'Editor de Censura', icon: EyeOff },
  { href: '/tools/creative-formats', label: 'Formatos de Criativo', icon: LayoutGrid },
  { href: '/tools/creative-generator', label: 'Gerador de Criativos', icon: Video },
  { href: '/tools/tasks', label: 'Afazeres', icon: ListTodo },
]

export default function MobileNav() {
  const pathname = usePathname()
  const [open, setOpen] = useState(false)
  const { sincronizarTudo, isRefreshing, theme, setTheme, isPrivate, setIsPrivate } = useDashboard()
  const { user, orgs, activeOrg, setActiveOrg, signOut } = useAuth()
  const [trocandoOrg, setTrocandoOrg] = useState<string | null>(null)
  const [listaOrgs, setListaOrgs] = useState(false)

  // Trava o scroll do body enquanto o menu está aberto
  useEffect(() => {
    document.body.style.overflow = open ? 'hidden' : ''
    return () => { document.body.style.overflow = '' }
  }, [open])

  const initials = user?.user_metadata?.full_name
    ? user.user_metadata.full_name.split(' ').map((n: string) => n[0]).join('').slice(0, 2).toUpperCase()
    : user?.email?.slice(0, 2).toUpperCase() ?? '?'

  const itemClass = (active: boolean) =>
    `flex items-center gap-3 px-4 py-3.5 rounded-xl text-[15px] font-semibold transition-all ${active ? '' : 'hover:bg-white/5'}`

  return (
    <div className="md:hidden">
      {/* Barra do topo. O paddingTop reserva a faixa do relógio/notch: no
          navegador o valor é 0; no app instalado (tela cheia) é o que impede a
          barra de subir por cima da hora. */}
      <div
        className="flex items-center justify-between px-4 h-14 sticky top-0 z-40"
        style={{
          backgroundColor: 'var(--card)', borderBottom: '1px solid var(--border)',
          paddingTop: 'env(safe-area-inset-top)',
          height: 'calc(3.5rem + env(safe-area-inset-top))',
        }}
      >
        <div className="flex items-center gap-2">
          <BrandLogo size={24} wordmarkSize={16} />
        </div>

        <div className="flex items-center gap-1">
          <button
            onClick={() => setIsPrivate(!isPrivate)}
            className={`p-2 rounded-lg transition ${isPrivate ? 'text-rose-400 bg-rose-500/10' : 'text-muted-foreground'}`}
          >
            {isPrivate ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
          </button>
          <button
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
            className="p-2 rounded-lg text-primary transition"
          >
            {theme === 'dark' ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
          </button>
          <button
            onClick={() => setOpen(true)}
            className="flex items-center gap-1.5 pl-2 pr-1 py-1 text-sm font-bold text-foreground"
          >
            Menu
            <MenuIcon className="w-5 h-5" />
          </button>
        </div>
      </div>

      {/* Overlay tela cheia */}
      {open && (
        <div className="fixed inset-0 z-50 flex flex-col" style={{ backgroundColor: 'var(--background)' }}>
          {/* Header do menu */}
          <div
            className="flex items-center justify-between px-4 h-14 flex-shrink-0"
            style={{
              backgroundColor: 'var(--card)', borderBottom: '1px solid var(--border)',
              paddingTop: 'env(safe-area-inset-top)',
              height: 'calc(3.5rem + env(safe-area-inset-top))',
            }}
          >
            <div className="flex items-center gap-2">
              <BrandLogo size={24} wordmarkSize={16} />
            </div>
            <button onClick={() => setOpen(false)} className="flex items-center gap-1.5 text-sm font-bold text-foreground">
              Fechar
              <X className="w-5 h-5" />
            </button>
          </div>

          {/* Itens */}
          <nav className="flex-1 overflow-y-auto px-3 py-4 space-y-1">
            {/* Projeto (multi-projeto): troca igual ao seletor do topo no computador */}
            {activeOrg && orgs.length > 1 && (
              <div className="mb-3 rounded-xl" style={{ backgroundColor: 'var(--card)', border: '1px solid var(--border)' }}>
                <button
                  onClick={() => setListaOrgs((v) => !v)}
                  className="w-full flex items-center gap-3 px-4 py-3 text-left"
                >
                  <Building2 className="w-5 h-5 flex-shrink-0 text-primary" />
                  <span className="flex-1 min-w-0">
                    <span className="block text-[10px] font-bold uppercase tracking-widest text-muted-foreground">Projeto</span>
                    <span className="block text-[15px] font-semibold text-foreground truncate">{activeOrg.org_name}</span>
                  </span>
                  <ChevronDown className={`w-4 h-4 text-muted-foreground transition-transform ${listaOrgs ? 'rotate-180' : ''}`} />
                </button>
                {listaOrgs && (
                  <div className="px-2 pb-2 space-y-1 border-t" style={{ borderColor: 'var(--border)' }}>
                    {orgs.map((org) => {
                      const ativo = org.org_id === activeOrg.org_id
                      return (
                        <button
                          key={org.org_id}
                          disabled={!!trocandoOrg}
                          onClick={() => {
                            if (ativo) { setListaOrgs(false); return }
                            setTrocandoOrg(org.org_id)
                            setActiveOrg(org)
                          }}
                          className="w-full flex items-center gap-3 px-3 py-3 mt-1 rounded-lg text-sm font-semibold text-left disabled:opacity-60"
                          style={ativo ? { backgroundColor: '#8FCBFF14', color: '#2E90FA' } : { color: '#c7ccce' }}
                        >
                          <span className="flex-1 truncate">{org.org_name}</span>
                          {trocandoOrg === org.org_id ? <RefreshCw className="w-4 h-4 animate-spin" /> : ativo && <Check className="w-4 h-4" />}
                        </button>
                      )
                    })}
                  </div>
                )}
              </div>
            )}

            {navigation.map(({ href, label, icon: Icon }) => {
              const active = pathname === href || (href === '/overview' && pathname === '/')
              return (
                <Link
                  key={href}
                  href={href}
                  onClick={() => setOpen(false)}
                  className={itemClass(active)}
                  style={active ? { backgroundColor: '#8FCBFF14', color: '#2E90FA' } : { color: '#c7ccce' }}
                >
                  <Icon className="w-5 h-5 flex-shrink-0" style={{ color: active ? '#2E90FA' : 'var(--muted-foreground)' }} />
                  {label}
                </Link>
              )
            })}

            {/* Fontes de dados */}
            <div className="pt-2 mt-2 border-t border-white/5">
              <div className="flex items-center gap-2 px-4 pt-2 pb-1">
                <Database className="w-4 h-4" style={{ color: 'var(--muted-foreground)' }} />
                <span className="text-[11px] font-bold uppercase tracking-widest text-muted-foreground">Fontes de dados</span>
              </div>
              {dataSources.map(({ href, label, icon: Icon }) => {
                const active = pathname === href
                return (
                  <Link
                    key={href}
                    href={href}
                    onClick={() => setOpen(false)}
                    className={`${itemClass(active)} ml-2`}
                    style={active ? { backgroundColor: '#8FCBFF14', color: '#2E90FA' } : { color: '#c7ccce' }}
                  >
                    <Icon className="w-5 h-5 flex-shrink-0" style={{ color: active ? '#2E90FA' : 'var(--muted-foreground)' }} />
                    {label}
                  </Link>
                )
              })}
            </div>

            {/* Ferramentas */}
            <div className="pt-2 mt-2 border-t border-white/5">
              <div className="flex items-center gap-2 px-4 pt-2 pb-1">
                <Wrench className="w-4 h-4" style={{ color: 'var(--muted-foreground)' }} />
                <span className="text-[11px] font-bold uppercase tracking-widest text-muted-foreground">Ferramentas</span>
              </div>
              {ferramentas.map(({ href, label, icon: Icon }) => {
                const active = pathname === href
                return (
                  <Link
                    key={href}
                    href={href}
                    onClick={() => setOpen(false)}
                    className={`${itemClass(active)} ml-2`}
                    style={active ? { backgroundColor: '#8FCBFF14', color: '#2E90FA' } : { color: '#c7ccce' }}
                  >
                    <Icon className="w-5 h-5 flex-shrink-0" style={{ color: active ? '#2E90FA' : 'var(--muted-foreground)' }} />
                    <span className="flex-1">{label}</span>
                    <span className="text-[8px] font-black uppercase tracking-widest px-1 py-0.5 rounded bg-primary/15 text-primary">Beta</span>
                  </Link>
                )
              })}
            </div>

            {/* Integrações */}
            <div className="pt-2 mt-2 border-t border-white/5">
              <Link
                href="/settings"
                onClick={() => setOpen(false)}
                className={itemClass(pathname === '/settings')}
                style={pathname === '/settings' ? { backgroundColor: '#8FCBFF14', color: '#2E90FA' } : { color: '#c7ccce' }}
              >
                <Settings className="w-5 h-5 flex-shrink-0" style={{ color: pathname === '/settings' ? '#2E90FA' : 'var(--muted-foreground)' }} />
                Configurações
              </Link>
            </div>
          </nav>

          {/* Rodapé: sincronizar + usuário */}
          <div className="flex-shrink-0 p-3 border-t border-white/5 space-y-3" style={{ backgroundColor: 'var(--card)' }}>
            <button
              onClick={() => { sincronizarTudo() }}
              disabled={isRefreshing}
              className="w-full flex items-center justify-center gap-2 py-3 rounded-xl text-sm font-semibold bg-primary/10 text-primary border border-primary/20 disabled:opacity-50"
            >
              <RefreshCw className={`w-4 h-4 ${isRefreshing ? 'animate-spin' : ''}`} />
              {isRefreshing ? 'Sincronizando...' : 'Sincronizar Dados'}
            </button>
            <div className="flex items-center gap-3 px-1">
              <div className="w-9 h-9 rounded-lg flex items-center justify-center font-black text-xs text-white flex-shrink-0" style={{ backgroundColor: '#2E90FA' }}>
                {initials}
              </div>
              <div className="flex-1 min-w-0">
                <p className="text-sm font-semibold text-foreground truncate">{user?.user_metadata?.full_name ?? user?.email ?? 'Sua Conta'}</p>
                <p className="text-[11px] text-muted-foreground truncate">{activeOrg?.org_name ?? (activeOrg?.role === 'admin' ? 'Administrador' : 'Usuário')}</p>
              </div>
              <button onClick={signOut} className="text-muted-foreground hover:text-rose-400 transition p-2">
                <LogOut className="w-5 h-5" />
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
