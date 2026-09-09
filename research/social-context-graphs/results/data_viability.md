# Social Context Graph data viability

- Source: `epinions`
- Dataset fingerprint: `744dc6b37af846524b3db74dff7e5c74e5d454483b9e74665fb5531bfd082d58`
- Run: `20260909T032644Z-744dc6b3`

## Dataset health

22164 users, 296277 items, 922267 interactions, 355813 explicit social edges, and 27 domains.
Median ratings per user: 19.0; median social degree: 7.0.

## Domain coverage

| Domain                     | Ratings | Users | Social users |
| -------------------------- | ------: | ----: | -----------: |
| books                      |  102957 | 10731 |          841 |
| business_technology        |    6562 |  2463 |          140 |
| cars_motorsports           |   22926 |  8857 |          293 |
| computer_hardware          |   33218 |  9198 |          527 |
| computers_internet         |     269 |   205 |            4 |
| education                  |    5475 |  3114 |           42 |
| electronics                |   45459 | 11385 |          653 |
| games                      |   45730 |  8169 |         1072 |
| gifts                      |     808 |   564 |            4 |
| home_garden                |   45113 |  8074 |          649 |
| hotels_travel              |   61503 | 10660 |         1419 |
| kids_family                |   85113 |  8606 |         1790 |
| magazines_newspapers       |   12383 |  4980 |          533 |
| media                      |    6830 |  3287 |          761 |
| movies                     |  167263 | 14180 |         3541 |
| music                      |   85419 |  9010 |          708 |
| musical_instruments        |    3300 |   747 |            7 |
| online_stores_services     |   41561 | 10672 |         3023 |
| personal_finance           |    8739 |  4342 |          622 |
| pets                       |   10969 |  2698 |          154 |
| photo_optics               |       2 |     2 |            0 |
| preview_categories         |      24 |    21 |            0 |
| restaurants_gourmet        |   48112 |  8376 |         1545 |
| software                   |    5947 |  3251 |          279 |
| sports_outdoors            |   21019 |  5022 |          194 |
| websites_internet_services |     479 |   331 |           64 |
| wellness_beauty            |   55087 |  7209 |          686 |

## Social overlap

Pair counts by domain and minimum commonly rated items:

```json
{
  "books": {
    "10": 8,
    "2": 146,
    "3": 66,
    "5": 22
  },
  "business_technology": {
    "10": 0,
    "2": 6,
    "3": 4,
    "5": 1
  },
  "cars_motorsports": {
    "10": 0,
    "2": 5,
    "3": 2,
    "5": 0
  },
  "computer_hardware": {
    "10": 0,
    "2": 12,
    "3": 0,
    "5": 0
  },
  "computers_internet": {
    "10": 0,
    "2": 0,
    "3": 0,
    "5": 0
  },
  "education": {
    "10": 0,
    "2": 0,
    "3": 0,
    "5": 0
  },
  "electronics": {
    "10": 0,
    "2": 21,
    "3": 0,
    "5": 0
  },
  "games": {
    "10": 13,
    "2": 205,
    "3": 73,
    "5": 29
  },
  "gifts": {
    "10": 0,
    "2": 0,
    "3": 0,
    "5": 0
  },
  "home_garden": {
    "10": 11,
    "2": 114,
    "3": 72,
    "5": 47
  },
  "hotels_travel": {
    "10": 4,
    "2": 253,
    "3": 82,
    "5": 22
  },
  "kids_family": {
    "10": 4,
    "2": 893,
    "3": 342,
    "5": 71
  },
  "magazines_newspapers": {
    "10": 5,
    "2": 81,
    "3": 26,
    "5": 10
  },
  "media": {
    "10": 0,
    "2": 91,
    "3": 19,
    "5": 3
  },
  "movies": {
    "10": 172,
    "2": 2010,
    "3": 1020,
    "5": 451
  },
  "music": {
    "10": 27,
    "2": 189,
    "3": 104,
    "5": 59
  },
  "musical_instruments": {
    "10": 0,
    "2": 1,
    "3": 0,
    "5": 0
  },
  "online_stores_services": {
    "10": 24,
    "2": 1342,
    "3": 428,
    "5": 110
  },
  "personal_finance": {
    "10": 1,
    "2": 60,
    "3": 13,
    "5": 5
  },
  "pets": {
    "10": 1,
    "2": 26,
    "3": 10,
    "5": 2
  },
  "restaurants_gourmet": {
    "10": 54,
    "2": 792,
    "3": 366,
    "5": 145
  },
  "software": {
    "10": 0,
    "2": 5,
    "3": 1,
    "5": 0
  },
  "sports_outdoors": {
    "10": 0,
    "2": 4,
    "3": 0,
    "5": 0
  },
  "websites_internet_services": {
    "10": 0,
    "2": 5,
    "3": 2,
    "5": 0
  },
  "wellness_beauty": {
    "10": 10,
    "2": 199,
    "3": 91,
    "5": 37
  }
}
```

## Cross-domain evidence

Pair counts where the absolute affinity gap meets each threshold:

```json
{
  "10": {
    "0.2": 9,
    "0.3": 7,
    "0.4": 6,
    "0.5": 1
  },
  "2": {
    "0.2": 373,
    "0.3": 223,
    "0.4": 149,
    "0.5": 100
  },
  "3": {
    "0.2": 138,
    "0.3": 103,
    "0.4": 68,
    "0.5": 48
  },
  "5": {
    "0.2": 51,
    "0.3": 36,
    "0.4": 25,
    "0.5": 16
  }
}
```

## Temporal coverage

922267 interactions have timestamps (100.0%); range: 931158000 to 1304924400.

## Ego-world availability

Qualifying deterministic ego worlds: 298.

## Benchmark potential

```json
{
  "answer_distribution": {
    "Ari": 17,
    "Daniel": 7,
    "INSUFFICIENT_EVIDENCE": 47,
    "Jordan": 10,
    "Leah": 16,
    "Maya": 11,
    "Morgan": 20,
    "Noah": 14,
    "Person 13": 11,
    "Person 14": 15,
    "Person 15": 14,
    "Person 16": 3,
    "Priya": 7,
    "Riley": 20,
    "Sam": 7,
    "Taylor": 16
  },
  "answer_position_distribution": {
    "0": 61,
    "1": 92,
    "2": 82
  },
  "by_question_type": {
    "abstention": 47,
    "cross_domain": 18,
    "domain_affinity": 170
  },
  "by_split": {
    "dev": 26,
    "test": 32,
    "train": 177
  },
  "domain_distribution": {
    "books": 13,
    "business_technology": 2,
    "games": 5,
    "home_garden": 12,
    "hotels_travel": 9,
    "kids_family": 34,
    "media": 2,
    "movies": 61,
    "music": 8,
    "online_stores_services": 31,
    "personal_finance": 1,
    "restaurants_gourmet": 38,
    "wellness_beauty": 19
  },
  "insufficient_evidence_ratio": 0.2,
  "name_distribution": {
    "Ari": 37,
    "Daniel": 12,
    "HIGH": 47,
    "Jordan": 11,
    "LOW": 47,
    "Leah": 29,
    "Maya": 21,
    "Morgan": 39,
    "Noah": 30,
    "Person 13": 26,
    "Person 14": 29,
    "Person 15": 23,
    "Person 16": 13,
    "Priya": 18,
    "Riley": 39,
    "Sam": 11,
    "Taylor": 38
  },
  "split_names": ["dev", "test", "train"],
  "total_questions": 235,
  "world_count": 122
}
```

## Recommendation

**GO** — this result is based on the measured statistics above. The committed Phase I fixture is synthetic; run the same pipeline after placing real Epinions files to make a dataset-level decision.
