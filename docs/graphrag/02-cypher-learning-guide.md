# Phase 12 — Cypher Learning Guide (Progressive Reference)

All queries below use **isolated synthetic IDs** (`phase12_test_user_a`) and parameterized `$variables` so you can learn Cypher safely without touching real user documents.

> **Security Rule:** Production code in `src/graph/graph_repository.py` uses **strictly parameterized Cypher** and never accepts user-supplied or LLM-generated Cypher.

## 1. Basic Cypher (`CREATE`, `MATCH`, `MERGE`, `RETURN`, `WHERE`, `SET`, `DELETE`)

### `MERGE` (idempotent node creation — used everywhere in this repo)
```cypher
MERGE (e:Entity {user_id: $user_id, entity_id: $entity_id})
SET e.canonical_name = $name,
    e.normalized_name = $norm,
    e.entity_type = $type
RETURN e.entity_id, e.canonical_name;
```

### `MATCH` + `WHERE` + `RETURN`
```cypher
MATCH (e:Entity {user_id: $user_id})
WHERE e.entity_type = 'TECHNOLOGY'
RETURN e.canonical_name AS name, e.entity_type AS type
LIMIT 10;
```

### `DELETE` vs `DETACH DELETE`
```cypher
// Removes only synthetic demo nodes owned by a test tenant
MATCH (n {user_id: 'phase12_test_user_a'})
DETACH DELETE n;
```

## 2. Intermediate Cypher (`WITH`, `OPTIONAL MATCH`, `ORDER BY`, `LIMIT`, Aggregations, Variable-Length Paths)

### Aggregation with `count()` and `ORDER BY`
```cypher
MATCH (d:Document {user_id: $user_id})-[:HAS_CHUNK]->(c:Chunk {user_id: $user_id})
RETURN d.file_name AS file, count(c) AS chunk_count
ORDER BY chunk_count DESC
LIMIT 20;
```

### `OPTIONAL MATCH` (include documents even before chunks finish indexing)
```cypher
MATCH (d:Document {user_id: $user_id})
OPTIONAL MATCH (d)-[:HAS_CHUNK]->(c:Chunk {user_id: $user_id})
RETURN d.file_name, count(c) AS chunks;
```

### Bounded Variable-Length Path Traversal (2-hop multi-hop)
```cypher
MATCH p = (start:Entity {user_id: $user_id})-[:RELATES_TO*1..2]-(neighbor:Entity {user_id: $user_id})
WHERE start.entity_id IN $entity_ids
  AND ALL(n IN nodes(p) WHERE n.user_id = $user_id)
  AND ALL(rel IN relationships(p) WHERE rel.user_id = $user_id)
WITH p, relationships(p) AS rels
RETURN
  [n IN nodes(p) | n.canonical_name] AS entity_names,
  [rel IN rels | rel.relationship_type] AS rel_types,
  length(p) AS hop_count
ORDER BY hop_count ASC
LIMIT 20;
```

## 3. Advanced Cypher (Constraints, Indexes, `EXPLAIN`, `PROFILE`, Query Optimization)

### Constraints & Indexes (applied by `src/graph/graph_schema.py`)
```cypher
CREATE CONSTRAINT entity_id_unique IF NOT EXISTS
FOR (e:Entity) REQUIRE e.entity_id IS UNIQUE;

CREATE INDEX entity_user_norm_idx IF NOT EXISTS
FOR (e:Entity) ON (e.user_id, e.normalized_name);
```

### Inspecting Query Plans
```cypher
EXPLAIN
MATCH (e:Entity {user_id: 'phase12_test_user_a', normalized_name: 'orion'})
RETURN e;

PROFILE
MATCH p = (s:Entity {user_id: 'phase12_test_user_a'})-[:RELATES_TO*1..2]-(t:Entity {user_id: 'phase12_test_user_a'})
RETURN count(p);
```

## 4. Practical Exercises (Run via `scripts/verify_neo4j_graphrag.py`)

1. **Exercise 1:** Insert `Orion`, `pgvector`, and `PostgreSQL` under `phase12_test_user_a` and link them with `USES` and `DEPENDS_ON`. **Expected:** 2-hop query returns `Orion-[USES]->pgvector-[DEPENDS_ON]->PostgreSQL`.
2. **Exercise 2:** Insert a second `Orion` under `phase12_test_user_b` linked to `Project Obsidian`. **Expected:** User A's queries never return `Project Obsidian` because `entity_id` hashes include `user_id`.
3. **Exercise 3:** Delete `DOC_A2` (which mentions `Orion` and `Northstar Labs`). **Expected:** Orphan `Northstar Labs` is removed, shared `Orion` stays intact, and User B is untouched.
