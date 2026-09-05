# Lightweight threat model

| Threat                           | Boundary                      | Current mitigation                                                                                                                                           |
| -------------------------------- | ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Unauthorized trip access / IDOR  | API repository                | Every private read/mutation checks authenticated `ownerUserId` and `tenantId`; client IDs are not trusted.                                                   |
| Public/private media confusion   | ObjectStore/public projection | Raw and published object keys are separate; public responses contain only published trip data.                                                               |
| Malicious uploads                | Import API                    | Count/body limits, MIME fields, bounded derivatives, sanitized object-key helpers; production magic-number scanning remains a release gate.                  |
| Duplicate job delivery           | Job state                     | Idempotency key records and stable job IDs; worker contract is idempotent and stage-based.                                                                   |
| Model hallucination              | Reconstruction domain         | Metadata-first, evidence IDs on stops, confidence/uncertainty fields, explicit human gap confirmation, strict Zod parse.                                     |
| Sensitive screenshot publication | Publication                   | Screenshots remain evidence by default; publication preview warns about booking numbers/barcodes/hotel/home details. Detection is not claimed perfect.       |
| Stolen mobile session            | Client/auth                   | Session material uses SecureStore; logout revokes local token at the API boundary; real Better Auth cookie/provider wiring is a production integration gate. |
| Abuse/cost amplification         | API/worker                    | Rate limit plugin, import cap 120, AI image cap 24, bounded worker stages, mock mode by default.                                                             |

Production release requires real Postgres authorization tests with at least two tenants, magic-link delivery, object-store presign/magic-number validation, secret-backed auth, and a real malware scanning decision.
