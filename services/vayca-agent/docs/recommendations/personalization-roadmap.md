# Personalization boundary

Explicit trip preferences and bounded trip DNA are inputs to the request, not hidden ranking overrides. The current pipeline records which preference keys were used. Future personalization should add typed, consented signals through `PersonalizationProvider`, with provenance and tenant/user scope, then evaluate lift against the route golden set and cold-start precision before enabling it.

Social or friend-derived signals must remain opt-in and separate from global quality. They must never override hard constraints or replace source evidence.
