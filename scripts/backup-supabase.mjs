// Backup manual de todas as tabelas do Supabase, em JSON (uma por tabela),
// via service_role (bypassa RLS, então pega tudo mesmo sem sessão).
// Uso: node scripts/backup-supabase.mjs [nome-da-pasta]
// Sai em backups/<nome-da-pasta>/ (gitignored -- contém tokens em texto e
// e-mail de comprador, nunca comitar). Rode antes de qualquer migração de
// schema ou mudança em massa nos dados.
import { createClient } from '@supabase/supabase-js'
import fs from 'fs'
import path from 'path'

const env = Object.fromEntries(fs.readFileSync('.env.local','utf8').split(/\r?\n/).filter(l=>l.includes('=')).map(l=>{const i=l.indexOf('=');return [l.slice(0,i).trim(), l.slice(i+1).trim()]}))
const sb = createClient(env.NEXT_PUBLIC_SUPABASE_URL, env.SUPABASE_SERVICE_ROLE_KEY)

// Descobre TODAS as tabelas expostas pelo PostgREST (antes era uma lista fixa
// que ficou velha: tabelas novas — censura, whatsapp, funis — não entravam).
const schema = await fetch(env.NEXT_PUBLIC_SUPABASE_URL + '/rest/v1/', {
  headers: { apikey: env.SUPABASE_SERVICE_ROLE_KEY, Authorization: 'Bearer ' + env.SUPABASE_SERVICE_ROLE_KEY, Accept: 'application/openapi+json' },
}).then((r) => r.json())
const DEFS = schema.definitions ?? {}
const TABELAS = Object.keys(DEFS).sort()

const stamp = process.argv[2] || 'backup'
const dir = path.join('backups', stamp)
fs.mkdirSync(dir, { recursive: true })

const resumo = []
for (const t of TABELAS) {
  const todas = []
  let offset = 0
  let erro = null
  while (true) {
    const { data, error } = await (DEFS[t]?.properties?.id ? sb.from(t).select('*').order('id') : sb.from(t).select('*')).range(offset, offset + 999)
    if (error) { erro = error.message; break }
    if (!data || data.length === 0) break
    todas.push(...data)
    if (data.length < 1000) break
    offset += 1000
  }
  if (erro) {
    console.log(t, '-> ERRO:', erro)
    resumo.push({ tabela: t, erro })
    continue
  }
  fs.writeFileSync(path.join(dir, `${t}.json`), JSON.stringify(todas, null, 1))
  console.log(t, '->', todas.length, 'linhas')
  resumo.push({ tabela: t, linhas: todas.length })
}
fs.writeFileSync(path.join(dir, '_resumo.json'), JSON.stringify({ criadoEm: new Date().toISOString(), tabelas: resumo }, null, 1))
console.log('\nOK ->', dir)
