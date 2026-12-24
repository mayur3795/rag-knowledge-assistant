# Phase 12 — Graph Security & Multi-Tenant Isolation

Neo4j Community Edition provides **one default database (`neo4j`) without native per-user RBAC or RLS**. Therefore, Phase 12 enforces **defense-in-depth multi-tenancy** across four independent layers:

```mermaid
flowchart TD
    REQ[Authenticated User Request] --> L1[Layer 1: Supabase Auth + 60s TTL + Disabled-User Block]
    L1 --> L2[Layer 2: Tenant-Scoped Entity IDs<br/>SHA-256 user_id + type + normalized_name]
    L2 --> L3[Layer 3: Parameterized Cypher<br/>user_id checked on every node & relationship]
    L3 --> L4[Layer 4: PostgreSQL RLS Re-Validation<br/>Every graph chunk verified under caller JWT]
    L4 --> RESP[Authorized Evidence Only]
```

## Security Verification Matrix

| # | Security Control | Enforcement Mechanism | Verification |
|---|---|---|---|
| 1 | User A retrieves only own graph | `$user_id` on every node/rel | Live Neo4j `PASS` |
| 2 | User B cannot access User A's graph | Same + distinct `entity_id` hash | Live Neo4j `PASS` |
| 3 | No traversal across users | `ALL(n IN nodes(p) ...)` & `ALL(r IN relationships(p) ...)` | Live Neo4j `PASS` |
| 4 | Identical entity names stay isolated | `make_entity_id()` includes `user_id` | Unit + Live `PASS` |
| 5 | Cannot spoof `user_id` | Derived solely from validated `AuthSession.user_id` | Unit `PASS` |
| 6 | Disabled users / expired sessions blocked | `AuthService.validate_session()` + PG RLS | Unit + Phase 11 `PASS` |
| 7 | Cypher injection prevented | Parameterized queries + static hop allowlist + no user Cypher | Unit + Live `PASS` |
| 8 | Prompt injection neutralized | `sanitize_untrusted_chunk()` + `<chunk>` / `<graph_relationships>` | Unit `PASS` |
| 9 | Deletion preserves other users & shared entities | Orphan check scoped to `user_id` | Live Neo4j `PASS` |
| 10 | Neo4j outage never bypasses auth | Graceful fallback to authenticated Vector RAG | Unit `PASS` |
| 11 | Public exposure prevented | `127.0.0.1:7474` and `127.0.0.1:7687` only | Docker config `PASS` |
| 12 | Secrets protected | Password read from ignored `.env`, `repr=False`, redacted `__str__` | Unit `PASS` |
