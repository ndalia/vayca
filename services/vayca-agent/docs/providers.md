# Providers

`ProviderRegistry` selects small async protocols so local checks never need
network credentials. Create a [WeatherAPI.com account](https://www.weatherapi.com/signup.aspx)
for `WEATHERAPI_API_KEY`. The flight adapter uses the
[AeroDataBox RapidAPI listing](https://rapidapi.com/aedbx-aedbx/api/aerodatabox),
where the subscription dashboard provides `AERODATABOX_API_KEY` and the host
is `aerodatabox.p.rapidapi.com`.

| Capability       | Default      | V1 behavior                                                                                                                                                                                                         |
| ---------------- | ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Flight           | `fake`       | Returns explicitly configured observations such as UA218. Set `FLIGHT_PROVIDER=aerodatabox` with `AERODATABOX_API_KEY` (RapidAPI gateway) for live dated lookups, or use the existing AirLabs/FlightAware adapters. |
| Weather          | `open-meteo` | No-key global coordinate forecast adapter. Set `WEATHER_PROVIDER=weatherapi` with `WEATHERAPI_API_KEY` for human-readable locations; use `fake` for deterministic offline tests.                                    |
| Search/maps      | `fake`       | Bounded caller-supplied results/route estimates.                                                                                                                                                                    |
| Storage          | `local`      | Private filesystem objects with traversal checks.                                                                                                                                                                   |
| Action execution | `simulated`  | Idempotent accepted result; no external write.                                                                                                                                                                      |

`VAYCA_*_MODEL` values are provider-prefixed LangChain model names for future
planner/fast/extractor/research seams. The deterministic disruption path does
not call a model. Optional LoopMessage, Resend, OpenAI, and LangSmith settings
are ignored unless their adapter/runtime path is configured.

The standalone `MonitorWorker` polls due subscriptions through the selected
flight provider, fingerprints material observation fields, persists each
change, and invokes an optional callback only for a new fingerprint. It is not
started by the FastAPI request handler.

WhatsApp text queries are read-only and sender-scoped. The first configured
WhatsApp sender may use `WHATSAPP_USER_ID` as the bootstrap user; every other
phone number gets a stable tenant-scoped user and `ChannelIdentity`. Messages,
conversations, trips, and provider observations stay under that user and
`WHATSAPP_TENANT_ID`.

Supported MVP queries include `show my itinerary`, `who is on my trip`,
`what is DL681 status`, and `weather for STL`. The same provider-neutral
operations are protected at `GET /v1/flights/status` and `GET /v1/weather`
(`X-Tenant-ID`/`X-User-ID`, plus `X-Internal-API-Key` when configured).
WeatherAPI accepts city, country, postcode, coordinates, and airport IATA
queries; Open-Meteo remains the no-key coordinate weather option.

## Provider seams

The agent/runtime calls `ApplicationCoordinator.get_weather` and
`get_flight_status`, which delegate to `WeatherService` and `FlightService`.
Those services return the VAYCA-owned `WeatherForecast` and `FlightObservation`
contracts and do not expose raw provider payloads. Add another weather adapter
with `WeatherLocationProvider` or another flight adapter with `FlightProvider`,
then register it in `providers/registry.py`.

Weather responses are cached for 15 minutes (current) or 45 minutes
(forecast). Flight responses use 45/20/5 minute windows based on proximity to
departure. The cache is process-local for the MVP; replace `TTLCache` with
Redis when multiple workers need shared quota protection.

Attachment extraction is local-first: RapidOCR reads images through ONNX
Runtime, AnyDoc converts supported PDFs and office documents to Markdown, and
the deterministic reservation parser resolves flight fields and airport time
zones. When `OPENAI_API_KEY` is present, low-confidence results may use the
configured extraction model; set `VAYCA_OPENAI_EXTRACTION_FALLBACK=false` to
keep attachment extraction fully local.
