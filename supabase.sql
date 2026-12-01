-- Tabelas do morss no Supabase.
-- Rode no Supabase: SQL Editor > New query > cole este arquivo > Run.
-- Pode rodar de novo depois de atualizar o morss: só cria o que falta.

-- Histórico de requisições, mostrado na página /status.
create table if not exists public.morss_requests (
    id   bigint generated always as identity primary key,
    ts   timestamptz not null default now(),
    url  text not null,
    ok   boolean not null,
    ip   text
);

alter table public.morss_requests
    add column if not exists duration_ms integer,  -- tempo para montar o feed
    add column if not exists items       integer,  -- itens no feed devolvido
    add column if not exists user_agent  text,     -- leitor (Feedly informa os assinantes)
    add column if not exists error       text;     -- mensagem quando ok = false

create index if not exists morss_requests_ts_idx on public.morss_requests (ts desc);

-- Texto completo dos artigos já extraídos, para não extrair tudo de novo
-- quando a máquina para por ociosidade e perde o cache em memória.
create table if not exists public.morss_articles (
    url        text primary key,
    content    text not null,
    updated_at timestamptz not null default now()
);

create index if not exists morss_articles_updated_at_idx on public.morss_articles (updated_at);

-- RLS ligado e nenhuma policy: só a chave secreta (service_role) do servidor
-- consegue ler ou gravar. A chave pública (anon) não acessa nada.
alter table public.morss_requests enable row level security;
alter table public.morss_articles enable row level security;

-- Limpeza diária (o plano grátis tem ~500MB), com pg_cron:
-- requisições com mais de 90 dias às 3h00 (UTC), artigos com mais de 30 dias
-- às 3h15. cron.schedule substitui o job de mesmo nome, então rodar de novo
-- não duplica nada. Para mudar o prazo, edite aqui e rode de novo.
create extension if not exists pg_cron with schema pg_catalog;

grant usage on schema cron to postgres;
grant all privileges on all tables in schema cron to postgres;

select cron.schedule('morss-requests-cleanup', '0 3 * * *',
  $$delete from public.morss_requests where ts < now() - interval '90 days'$$);
select cron.schedule('morss-articles-cleanup', '15 3 * * *',
  $$delete from public.morss_articles where updated_at < now() - interval '30 days'$$);

-- Conferir os jobs e as últimas execuções:
-- select jobname, schedule, active from cron.job where jobname like 'morss-%';
-- select j.jobname, d.status, d.return_message, d.start_time
--   from cron.job_run_details d join cron.job j using (jobid)
--   where j.jobname like 'morss-%' order by d.start_time desc limit 10;
