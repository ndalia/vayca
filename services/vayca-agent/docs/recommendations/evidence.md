# Evidence and identity

`PlaceRecord` is the tenant-scoped canonical identity. `PlaceExternalIdentity` maps provider IDs to it. `PlaceEvidenceRecord` stores time-bounded observations, while `PlaceScoreRecord` stores versioned derived scores.

Freshness TTLs are versioned in `recommendation_policies/freshness.json` and
validated at runtime. Expired evidence is rejected before ranking; provider
evidence is persisted as normalized values with its expiry and retention metadata.

Google identities retain only the provider ID and restricted canonical fields. Recommendation candidate rows link to the canonical place and keep a provider-safe snapshot for provenance. A provider duplicate is suppressed only when identity matching is sufficiently strong and unambiguous.
