-- Tabela usada pela página /status para guardar o histórico de requisições.
-- Rode no Supabase: SQL Editor > New query > cole este arquivo > Run.

create table if not exists public.morss_requests (
    id   bigint generated always as identity primary key,
    ts   timestamptz not null default now(),
    url  text not null,
    ok   boolean not null,
    ip   text
);

create index if not exists morss_requests_ts_idx on public.morss_requests (ts desc);

-- RLS ligado e nenhuma policy: só a chave secreta (service_role) do servidor
-- consegue ler ou gravar. A chave pública (anon) não acessa nada.
alter table public.morss_requests enable row level security;

-- Opcional: apagar registros com mais de 90 dias todo dia às 3h (UTC).
-- Exige ativar a extensão pg_cron em Database > Extensions.
-- select cron.schedule('morss-requests-cleanup', '0 3 * * *',
--   $$delete from public.morss_requests where ts < now() - interval '90 days'$$);
