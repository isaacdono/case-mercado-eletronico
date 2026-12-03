# ME Genius — Agente de Compras B2B

Aplicação desenvolvida para o case técnico de **AI Forward Deployed Engineer (AI FDE)** no **Mercado Eletrônico**.

---

## Como Rodar

1. Crie o arquivo `.env` a partir do template e preencha sua `OPENROUTER_API_KEY`.

**OBS**: a chave que recebi no PDF do case não funcionou (erro de limite monetário atingido), criei uma própria e usei um modelo gratuito da OpenRouter (nvidia/nemotron-3.5-lightning:free). 



2. Suba os serviços da aplicação e a stack local do **Langfuse** (`postgres`, `mcp_server`, `backend`, `frontend` + serviços `langfuse-*`):
   ```bash
   docker compose up --build -d # ou make up
   ```
**OBS:** Pode ser que o Postgres e as migrações iniciais do Langfuse demorem ~30–60s na primeira subida.

3. Acesse:
   - **Chat B2B (Frontend React):** [http://localhost:5173](http://localhost:5173)
   - **API FastAPI (Docs / Swagger):** [http://localhost:8000/docs](http://localhost:8000/docs)
   - **Langfuse (Observabilidade Local):** [http://localhost:3000](http://localhost:3000) *(credenciais iniciais no `.env.example`: `admin@me.local` / `AdminMe123!`)*

### Rodando os Testes
```bash
make test
```
**OBS:** Os testes de pedidos consultam a LLM em tempo real; com modelos gratuitos na OpenRouter, alguns casos podem demorar ou falhar por *timeout* (60s).

---

## Arquitetura e Principais Decisões

- **4 Serviços Desacoplados (`docker-compose.yaml`):**
  - **`mcp_server`:** Servidor isolado com `FastMCP` (transporte SSE) expondo `buscar_produtos(termo)` e `detalhar_produto(id)` integrados à API DummyJSON com timeout e tratamento de erros HTTP.
  - **`backend`:** FastAPI + SQLAlchemy (`POST /requisicoes` e `GET /requisicoes`), com criação automática das tabelas no startup (`lifespan`) e gerenciador de pacotes `uv`.
  - **`postgres`:** PostgreSQL 16 persistindo `requisicoes` e `itens_requisicao` em relacionamento `1:N`.
  - **`frontend`:** Interface em React + Vite seguindo a identidade visual institucional do Mercado Eletrônico
- **Tool Calling Dinâmico + Persistência Determinística:**
  - O agente utiliza `langchain[mcp]` (`MCPAdapter` + `create_agent` via OpenRouter) para descobrir as ferramentas do servidor MCP e decidir autonomamente quando buscar ou detalhar produtos, sem fluxo fixo no código.
  - O uso de `response_format` (`DecisaoAgente`) separa o raciocínio não-determinístico do LLM da gravação determinística no PostgreSQL (realizada na rota FastAPI apenas quando há itens aprovados).
- **Observabilidade Local (Langfuse):**
  - Stack **Langfuse self-hosted** no `docker-compose.yaml` (`langfuse-web`, `langfuse-worker`, `langfuse-postgres`, `langfuse-clickhouse`, `langfuse-redis`, `langfuse-minio`) com inicialização *headless* (`LANGFUSE_INIT_*`) já conectada ao `backend`.
  - Instrumentação direta com `@observe` e `CallbackHandler` do `langfuse` no `runner.py`, rastreando chamadas ao LLM (tokens e latência) e acionamentos das tools MCP.
- **Falhas e Guardrails:**
  - Falhas ou timeouts na DummyJSON são capturados no servidor MCP e tratados pelo agente com mensagens claras, sem inventar produtos ou quebrar a aplicação.
  - Guardrails de entrada e saída via middlewares nativos do LangChain (`guardrails.py`): mascaramento de PII (`PIIMiddleware` para e-mail, cartão e CPF), limite de chamadas ao modelo (`ModelCallLimitMiddleware`), bloqueio determinístico de *prompt injection* e limite de tamanho (`@before_agent`), e validação de orçamento/valores dos itens aprovados (`@after_agent`).

---

## Uso de IA no Desenvolvimento

Utilizei assistente de IA como **motor principal de escrita de código e debugging**:
- **Geração de código:** Escrita dos endpoints FastAPI, integração do `langchain[mcp]` (`MCPAdapter` e `create_agent`), construção da interface React/CSS, configuração do Docker Compose e dos testes.
- **Debugging e Refinamento:** Investigação de comportamentos da API DummyJSON (como a busca exigir termos em inglês no singular), ajustes de hot reload/cache do MCP e limpeza de redundâncias/overengineering.
- **Meu papel:** Direcionamento das escolhas técnicas e de arquitetura, checagem de documentação das tecnologias utilizadas, escrita parcial do MCP Server, revisão do código gerado, definição das regras de negócio/prompt e testes manuais de ponta a ponta.  

Há um arquivo de melhorias possíveis no projeto em `docs/melhorias.md`, além de outros documentos relevantes.