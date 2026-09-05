# VAYCA infrastructure

Terraform/OpenTofu-compatible modules describe the portable backend foundation. The current product deploys the API and worker; a future promo site/web mode can add a web Cloud Run service without changing the mobile/API boundary. Secret values are never committed.

Each environment is isolated under `environments/dev`, `staging`, and `prod`. Copy `terraform.tfvars.example` to an ignored `terraform.tfvars`, configure remote state, then run `fmt`, `init`, `validate`, and an explicitly approved `plan`/`apply`.

The GKE Autopilot sandbox for the Python WhatsApp agent lives under
`environments/sandbox`; its default region is `us-west1` and it creates only
the cluster, registry, network, identities, and empty Secret Manager
containers described in [docs/DEPLOY_GCP.md](../../docs/DEPLOY_GCP.md).
