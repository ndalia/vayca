# Evidence and identity

`PlaceRecord` is the tenant-scoped canonical identity. `PlaceExternalIdentity` maps provider IDs to it. `PlaceEvidenceRecord` stores time-bounded observations, while `PlaceScoreRecord` stores versioned derived scores.

Google identities retain only the provider ID and restricted canonical fields. Recommendation candidate rows link to the canonical place and keep a provider-safe snapshot for provenance. A provider duplicate is suppressed only when identity matching is sufficiently strong and unambiguous.
