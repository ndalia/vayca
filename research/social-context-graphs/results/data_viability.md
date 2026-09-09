# Social Context Graph data viability

- Source: `synthetic_fixture`
- Dataset fingerprint: `3b4cfcadd94275ff3bf4f1c059f54e07d01993a042e292acaae839b6060faf86`
- Run: `20260909T024806Z-3b4cfcad`

## Dataset health

5 users, 24 items, 112 interactions, 20 explicit social edges, and 3 domains.
Median ratings per user: 24.0; median social degree: 4.0.

## Domain coverage

| Domain | Ratings | Users | Social users |
|---|---:|---:|---:|
| books | 32 | 4 | 4 |
| electronics | 40 | 5 | 5 |
| restaurants | 40 | 5 | 5 |

## Social overlap

Pair counts by domain and minimum commonly rated items:

```json
{
  "books": {
    "10": 0,
    "2": 6,
    "3": 6,
    "5": 6
  },
  "electronics": {
    "10": 0,
    "2": 10,
    "3": 10,
    "5": 10
  },
  "restaurants": {
    "10": 0,
    "2": 10,
    "3": 10,
    "5": 10
  }
}
```

## Cross-domain evidence

Pair counts where the absolute affinity gap meets each threshold:

```json
{
  "10": {
    "0.2": 0,
    "0.3": 0,
    "0.4": 0,
    "0.5": 0
  },
  "2": {
    "0.2": 7,
    "0.3": 6,
    "0.4": 6,
    "0.5": 6
  },
  "3": {
    "0.2": 7,
    "0.3": 6,
    "0.4": 6,
    "0.5": 6
  },
  "5": {
    "0.2": 7,
    "0.3": 6,
    "0.4": 6,
    "0.5": 6
  }
}
```

## Temporal coverage

112 interactions have timestamps (100.0%); range: 1230768000 to 1231782800.

## Ego-world availability

Qualifying deterministic ego worlds: 4.

## Benchmark potential

```json
{
  "answer_distribution": {
    "Daniel": 6,
    "INSUFFICIENT_EVIDENCE": 4,
    "Maya": 9,
    "Priya": 4
  },
  "answer_position_distribution": {
    "0": 8,
    "1": 11,
    "2": 4
  },
  "by_question_type": {
    "abstention": 4,
    "cross_domain": 8,
    "domain_affinity": 11
  },
  "by_split": {
    "dev": 6,
    "test": 6,
    "train": 11
  },
  "domain_distribution": {
    "books": 12,
    "electronics": 8,
    "restaurants": 3
  },
  "insufficient_evidence_ratio": 0.17391304347826086,
  "name_distribution": {
    "Daniel": 12,
    "HIGH": 4,
    "LOW": 4,
    "Maya": 16,
    "Priya": 10
  },
  "split_names": [
    "dev",
    "test",
    "train"
  ],
  "total_questions": 23,
  "world_count": 4
}
```

## Recommendation

**PROMISING BUT NEEDS ADJUSTMENT** — this result is based on the measured statistics above. The committed Phase I fixture is synthetic; run the same pipeline after placing real Epinions files to make a dataset-level decision.
