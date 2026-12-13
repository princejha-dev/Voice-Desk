# VoiceDesk — Multi-Tenant Voice AI SaaS Platform

VoiceDesk is a multi-tenant Voice AI platform that enables businesses to build, configure, and deploy real-time voice agents for customer support, appointment booking, sales, and general business assistance. Built on **LiveKit**, **Supabase**, **Redis**, **FastAPI**, and **Next.js**, VoiceDesk separates control-plane management from real-time voice execution.

<!-- Add your recorded demo GIF at docs/demo.gif and uncomment below:
![VoiceDesk Demo](docs/demo.gif)
-->

---

## Architecture Overview

VoiceDesk follows a **three-layer architecture**:

```
┌─────────────────────────────────────────────────────┐
│                   CONTROL PLANE                     │
│  Next.js 15 Dashboard  ·  FastAPI Management API    │
│  Agent Studio  ·  Knowledge Base  ·  Monitoring     │
├─────────────────────────────────────────────────────┤
│                   RUNTIME PLANE                     │
│  LiveKit Agent Workers  ·  LLM Orchestration        │
│  Deepgram STT / Cartesia & OpenAI TTS  ·  RAG/Tools │
├─────────────────────────────────────────────────────┤
│                    DATA PLANE                       │
│  Supabase (PostgreSQL + Auth + RLS + Storage)       │
│  pgvector Embeddings  ·  Redis Pub/Sub & Streams    │
└─────────────────────────────────────────────────────┘
```

### Control Plane
- **Web Dashboard** (`apps/web/`): Next.js 15 App Router dashboard for the 5-step Agent Wizard (with live LiveKit testing), Agent Studio, Knowledge Base management, Call Sessions, Tools Hub, and Live Monitoring.
- **Management API** (`apps/api/app/modules/`): Modular FastAPI service handling auth, organizations, versioned agent publishing, document ingestion, tool records, LiveKit room/session orchestration, and monitoring WebSockets.

### Runtime Plane
- **Voice Agent Workers** (`runtime/`): LiveKit Agents workers that run STT → LLM → TTS pipelines, enforce server-side `SessionContext` isolation, and execute tools (`knowledge_search`, `book_appointment`, `create_ticket`, `request_callback`, custom webhooks).
- **Background Workers** (`apps/api/app/workers/`): Async workers for document chunking/embedding (`ingestion_worker.py`) and webhook event handling (`events_worker.py`).

### Data Plane & Telemetry
- **Supabase**: PostgreSQL with Row-Level Security (RLS), `pgvector` embeddings (`search_knowledge` RPC), Supabase Auth, and Supabase Storage (`knowledge-documents`).
- **Redis**: Tenant-scoped Pub/Sub (`voicedesk:events:{tenant_id}`) and Redis Streams (`voicedesk:events`, `voicedesk:session_events`) streaming live `session_started`, `tool_called`, and `session_ended` events from workers to the FastAPI WebSocket (`/api/v1/organizations/{org_id}/monitoring/live`) and dashboard.

---

## Directory Structure

```
voicedesk/
├── apps/
│   ├── api/                        # FastAPI management API
│   │   ├── app/
│   │   │   ├── main.py             # FastAPI entry point & healthcheck
│   │   │   ├── config.py           # Pydantic settings
│   │   │   ├── dependencies.py     # Auth & TenantContext dependencies
│   │   │   ├── modules/            # Feature routers (agents, auth, billing, deployments,
│   │   │   │                       #   evaluations, knowledge, monitoring, organizations,
│   │   │   │                       #   public, sessions, tools)
│   │   │   ├── services/           # supabase.py, livekit_service.py, event_publisher.py, encryption.py
│   │   │   └── workers/            # ingestion_worker.py, events_worker.py, eval_worker.py
│   │   └── requirements.txt
│   └── web/                        # Next.js 15 dashboard & public call UI
│       ├── app/
│       │   ├── (auth)/             # login, signup
│       │   ├── c/[slug]/           # Public customer LiveKit call page
│       │   └── dashboard/          # agents (list, new, [agentId]), knowledge, sessions,
│       │                           #   monitoring, tools, api, billing, settings
│       ├── components/             # agents/, call/, dashboard/, knowledge/, ui/
│       ├── hooks/use-api.ts        # API data & mutation hooks
│       ├── lib/                    # api.ts, types.ts, utils.ts, supabase/
│       ├── package.json
│       └── next.config.ts
├── runtime/                        # LiveKit voice agent runtime worker
│   ├── entrypoint.py               # Worker entrypoint & room/session lifecycle
│   ├── engine/                     # agent_factory.py, config_loader.py, context.py, session_manager.py
│   ├── providers/                  # llm.py (OpenAI/Anthropic), stt.py (Deepgram), tts.py (Cartesia/OpenAI)
│   ├── telemetry/events.py         # Redis Pub/Sub session & tool telemetry
│   ├── tools/                      # rag.py, booking.py, tickets.py, callback.py, webhook.py, registry.py
│   └── requirements.txt
├── packages/
│   ├── shared-schemas/schemas.py   # Shared Pydantic schemas
│   ├── agent-config/templates.py   # Agent template definitions
│   └── eval-framework/             # Offline/CI evaluation runner & voice/IR scorers
├── supabase/
│   ├── migrations/                 # Numbered SQL migrations (00001–00010)
│   └── seed.sql                    # Demo seed data
├── tests/
│   ├── evals/                      # Phase 1 & 2 deterministic + live regression evals
│   │   ├── datasets/               # Golden RAG, voice formatting & tool-routing datasets
│   │   ├── run_phase2_evals.py     # Live LLM tool/faithfulness/multi-turn eval CLI
│   │   └── baseline_report.json    # CI baseline thresholds
│   └── test_*.py                   # Unit & integration tests (RAG, tools, chunking, Redis)
├── .github/workflows/              # ci.yml (PR tests & tsc) and evals.yml (live LLM regression)
├── infrastructure/                 # Dockerfile.api
├── docker-compose.yml              # Multi-service compose stack (api, runtime, redis)
├── .env.example
└── README.md
```

---

## Quick Start

### Prerequisites
- Python 3.11+
- Node.js 20+ (`npm`)
- Docker & Docker Compose (optional, for Redis or containerized API/worker)
- Supabase project (or Supabase CLI) & LiveKit Cloud / server credentials

### 1. Configure Environment

```bash
git clone <repo-url> voicedesk
cd voicedesk
cp .env.example .env
# Fill in Supabase, LiveKit, Redis, and AI provider keys in .env (plus apps/web/.env.local)
```

### 2. Start Services

```bash
# 1. Start Redis (if running locally via Docker)
docker compose up -d redis

# 2. FastAPI Management API (from repo root or apps/api)
cd apps/api
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000

# 3. LiveKit Voice Worker (from repo root)
pip install -r runtime/requirements.txt
python runtime/entrypoint.py dev

# 4. Next.js Web Dashboard
cd apps/web
npm install
npm run dev
```

### 3. Run Tests & Regression Evals

```bash
# Unit tests, Redis telemetry checks, and deterministic Phase 1/2 evals (zero API cost)
python -m unittest discover -s tests -v

# Verify Phase 2 tool schemas & prompt assembly
python -m tests.evals.run_phase2_evals

# Run live OpenAI tool-calling, faithfulness & multi-turn evals against baseline
python -m tests.evals.run_phase2_evals --live --save-report --baseline tests/evals/baseline_report.json

# Frontend TypeScript check
cd apps/web && npx tsc --noEmit
```

---

## Environment Variables

| Variable | Description | Required |
|---|---|---|
| `SUPABASE_URL` | Supabase project URL | Yes |
| `SUPABASE_ANON_KEY` | Supabase anonymous/public key | Yes |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase service role key (server-side only) | Yes |
| `LIVEKIT_URL` | LiveKit Cloud or self-hosted WebSocket URL | Yes |
| `LIVEKIT_API_KEY` | LiveKit API key | Yes |
| `LIVEKIT_API_SECRET` | LiveKit API secret | Yes |
| `OPENAI_API_KEY` | OpenAI API key for LLM & embeddings | Yes |
| `DEEPGRAM_API_KEY` | Deepgram STT API key | Yes |
| `CARTESIA_API_KEY` | Cartesia TTS API key | Optional |
| `ANTHROPIC_API_KEY` | Anthropic API key for Claude models | Optional |
| `REDIS_URL` | Redis connection URL (default `redis://localhost:6379`) | Yes |
| `ENCRYPTION_KEY` | 32-byte Fernet key for provider credentials | Yes |

---

## Multi-Tenancy Model

VoiceDesk enforces strict tenant isolation at every layer:

- **Database**: PostgreSQL Row-Level Security (RLS) policies scope data to the authenticated organization.
- **Runtime**: `SessionContext` (`tenant_id`, `agent_id`, `version_id`, `session_id`) is parsed from server-signed LiveKit room metadata and injected into every RAG and tool call—never derived from LLM arguments.
- **API**: FastAPI dependencies validate JWTs and organization membership (`TenantContext`) before data access.
- **Telemetry**: Redis channels are scoped per tenant (`voicedesk:events:{tenant_id}`).

---

## Agent Templates

| Template | Use Case | Default Tools |
|---|---|---|
| Customer Support | Handle inbound support inquiries | `knowledge_search`, `create_ticket`, `request_callback` |
| Appointment Booking | Schedule appointments with business-hour guards | `knowledge_search`, `book_appointment`, `request_callback` |
| Sales Assistant | Answer product questions & book demos | `knowledge_search`, `book_appointment`, `request_callback` |
| Business Assistant | General receptionist & inquiry routing | `knowledge_search`, `request_callback` |

---

## License

Proprietary — All rights reserved.
