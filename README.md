# rss-full

> Proxy RSS que busca e embute o texto completo dos artigos no feed, com suporte a extratores customizados para sites com proteção anti-bot.

## Funcionalidades

- Conversão de feeds RSS parciais em feeds com texto completo dos artigos
- Extratores customizados para sites com proteção anti-bot:
  - `br.investing.com` — utiliza versão AMP com spoofing de TLS fingerprint via `curl_cffi`
  - `moneytimes.com.br` — seletores CSS específicos para o layout do site
- Compatibilidade com Python 3.13 (corrige remoção dos módulos `cgi` e `cgitb` do upstream)
- Página de status (`/status`) com uptime, estatísticas de cache, últimas requisições e IP do cliente
- Interface web redesenhada para inserção de feeds
- Página de erro limpa e informativa
- Cache configurável (memória, Redis ou disco)
- Implantação via Docker com suporte a reverse proxy Caddy
- Healthcheck integrado no container

## Tecnologias

- Python 3.13
- Flask (framework web)
- curl_cffi (spoofing de TLS fingerprint para sites protegidos)
- lxml / BeautifulSoup (parsing HTML)
- Docker + Docker Compose (conteinerização)
- Alpine Linux (imagem base)
- Caddy (reverse proxy, gerenciado externamente)

## Pré-requisitos

- Docker e Docker Compose instalados no host
- Rede Docker externa chamada `proxy` (para integração com Caddy)
- Caddy configurado no host como reverse proxy (opcional, mas recomendado para produção)

## Instalação / Deploy

### 1. Clonar o repositório

```bash
git clone https://github.com/zseleme/morss-rss-full /opt/docker/morss
cd /opt/docker/morss
```

### 2. Criar o arquivo `compose.yml`

```yaml
networks:
  proxy:
    external: true

services:
  morss:
    build: .
    image: morss:local
    container_name: morss
    restart: unless-stopped
    environment:
      - PORT=8000
      - MAX_ITEM=10
      - MAX_TIME=30
      - LIM_ITEM=20
    ports:
      - "127.0.0.1:8001:8000"
    volumes:
      - morss_cache:/var/cache/morss
      - /opt/docker/morss/www:/usr/share/morss/www:ro
    networks:
      - proxy

volumes:
  morss_cache:
```

### 3. Subir o container

```bash
docker compose up -d --build
```

### 4. Configurar o Caddy (Caddyfile)

```
rss.example.com {
  reverse_proxy morss:8000
}
```

### 5. Executar localmente sem Docker

```bash
pip install -r requirements.txt
python -m flask run
```

## Uso

Acesse `https://rss.example.com/` e cole a URL do feed RSS desejado, ou use diretamente na URL:

```
https://rss.example.com/br.investing.com/rss/news_285.rss
https://rss.example.com/www.moneytimes.com.br/feed/
```

### Perfil público do Instagram

O morss não lê o Instagram diretamente: o atalho abaixo monta o feed do perfil
via [RSS-Bridge](https://github.com/RSS-Bridge/rss-bridge) (instância pública
`rss-bridge.org/bridge01` por padrão, configurável com `RSSBRIDGE_URL`), já no
modo `:proxy`, porque as páginas dos posts exigem login:

```
https://rss.example.com/instagram/nasa
https://rss.example.com/:format=json/instagram/nasa
```

### Forçar atualização (ignorar cache)

```
https://rss.example.com/:force/br.investing.com/rss/news_285.rss
```

### Verificar status do serviço

```
https://rss.example.com/status
```

### Variáveis de ambiente

| Variável | Padrão | Descrição |
|----------|--------|-----------|
| `MAX_ITEM` | 5 | Itens cujo texto completo é buscado; os seguintes só entram se já estiverem no cache |
| `MAX_TIME` | 2 | Depois desse tempo (s), os itens restantes só entram se já estiverem no cache |
| `LIM_ITEM` | 10 | Máximo de itens no feed (demais são descartados) |
| `LIM_TIME` | 2.5 | Depois desse tempo (s), os itens restantes são descartados |
| `GUNICORN_WORKERS` | 1 | Processos do gunicorn (cada um com seu próprio cache em memória) |
| `GUNICORN_THREADS` | 4 | Threads por processo, ou seja, requisições atendidas em paralelo |
| `WORKER_TIMEOUT` | 120 | Tempo máximo (s) de uma requisição antes do gunicorn reiniciar o worker |
| `EXTRACTOR_TIMEOUT` | 10 | Tempo máximo (s) de cada extração customizada (todas as URLs e fingerprints somadas) |
| `IMPERSONATE` | `chrome,safari` | Fingerprints do curl_cffi tentados em ordem nos extratores customizados |
| `CLIENT_IP_HEADER` | `Fly-Client-IP` no Fly, senão nenhum | Cabeçalho confiável com o IP do cliente no `/status` (ex.: `CF-Connecting-IP` atrás do Cloudflare, `X-Forwarded-For` atrás de nginx/Traefik). Sem ele, usa o IP da conexão |
| `RSSBRIDGE_URL` | `https://rss-bridge.org/bridge01/` | Instância do RSS-Bridge usada pelo atalho `/instagram/<usuário>` |
| `CACHE` | `memory` | Backend de cache: `memory`, `redis` ou `diskcache` |
| `CACHE_SIZE` | 1000 | Número máximo de itens no cache em memória |
| `DISKCACHE_SIZE` | 104857600 (100 MB) | Tamanho máximo (bytes) do cache com `CACHE=diskcache` |
| `REDIS_TTL` | 604800 (7 dias) | Validade (s) das entradas com `CACHE=redis`; `0` ou negativo = nunca expiram |
| `STATUS_PASSWORD` | — | Senha do `/status` (HTTP Basic). Sem ela, a página fica desativada (404) |
| `STATUS_USER` | `admin` | Usuário do `/status` |
| `STATUS_TZ` | `America/Sao_Paulo` | Fuso horário usado para exibir as datas no `/status` |
| `SUPABASE_URL` | — | URL do projeto Supabase (ex.: `https://xxxx.supabase.co`). Com `SUPABASE_KEY`, guarda no Supabase o histórico do `/status` e o texto dos artigos já extraídos |
| `SUPABASE_KEY` | — | Chave secreta (`service_role` / `sb_secret_...`) do projeto. Guarde como secret, nunca no `fly.toml` |
| `SUPABASE_TABLE` | `morss_requests` | Tabela do histórico (crie com `supabase.sql`) |
| `SUPABASE_ARTICLE_TABLE` | `morss_articles` | Tabela dos artigos extraídos (crie com `supabase.sql`) |
| `ARTICLE_MAX_SIZE` | `204800` | Tamanho máximo (em caracteres) de um artigo guardado no Supabase; maiores ficam só na memória |

### Adicionar extrator customizado

Para sites que bloqueiam o crawler padrão, adicione um extrator em `morss/morss.py` seguindo o padrão:

```python
@custom_extractor('exemplo.com.br')
def extract_exemplo(url, deadline=None):
    from bs4 import BeautifulSoup
    resp = cffi_get(url, deadline)  # respeita EXTRACTOR_TIMEOUT e IMPERSONATE
    if resp is None:
        return None
    soup = BeautifulSoup(resp.content, 'lxml')
    el = soup.select_one('div.article-content')
    return str(el) if el else None
```

### Ver logs

```bash
docker compose logs -f
```

## Arquitetura

```
rss-full/
├── morss/              # Código-fonte principal (fork do morss)
│   └── morss.py        # Lógica central, extratores customizados
├── www/                # Arquivos estáticos da interface web
├── Dockerfile          # Build Alpine Linux com dependências Python
├── morss-helper        # Script de entrypoint e healthcheck
├── main.py             # Entry point Flask
└── setup.py            # Definição do pacote Python
```

O fluxo de uma requisição é:

1. O cliente envia a URL do feed para o proxy
2. O proxy baixa o feed RSS original e itera sobre os itens
3. Para cada item, busca o conteúdo completo da página (com extrator padrão ou customizado)
4. O feed enriquecido com o texto completo é retornado ao cliente em formato RSS 2.0

O cache (em memória por padrão) evita requisições repetidas ao site original. O endpoint `/status` expõe métricas de uptime e cache em tempo real — uptime e cache são voláteis e reiniciam junto com o container. A lista de requisições também, a menos que `SUPABASE_URL` e `SUPABASE_KEY` estejam definidos. Nesse caso, o Supabase guarda:

- **cada requisição** (`morss_requests`): hora, IP, feed, tempo para montar o feed, número de itens, leitor (User-Agent; o Feedly informa quantos assinantes tem) e a mensagem de erro, quando houver. Tudo aparece no `/status`, e o histórico sobrevive a reinícios e deploys;
- **o texto completo dos artigos já extraídos** (`morss_articles`): quando a máquina para por ociosidade, o cache em memória se perde. Antes de montar um feed, o morss busca no Supabase, numa só consulta, os artigos dos itens que outra máquina já extraiu, em vez de extrair todos de novo.

As gravações acontecem em segundo plano, sem atrasar o feed. Erros do Supabase sempre aparecem nos logs (`fly logs`), com o prefixo `supabase:`.

Para configurar: crie um projeto no Supabase, rode `supabase.sql` no SQL Editor e defina os secrets. Ao atualizar o morss, rode `supabase.sql` de novo: ele só cria o que falta. O arquivo também agenda, com `pg_cron`, uma limpeza diária: requisições com mais de 90 dias e artigos com mais de 30 dias (o plano grátis do Supabase tem cerca de 500MB).

```
fly secrets set SUPABASE_URL=https://xxxx.supabase.co SUPABASE_KEY=sb_secret_...
```

## Licença

[GNU AGPLv3](LICENSE) — fork do [morss](https://github.com/pictuga/morss) por pictuga.
