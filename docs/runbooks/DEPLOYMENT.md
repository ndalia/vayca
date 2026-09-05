# Deployment

Terraform under `infra/terraform` describes Artifact Registry, Cloud Run web/API/worker placeholders, Cloud Tasks, Secret Manager containers, IAM, monitoring, and an optional disabled Cloud SQL module. It does not contain secret values and must not be applied to a real account without an explicit environment target.

```bash
terraform -chdir=infra/terraform/environments/dev fmt -check
terraform -chdir=infra/terraform/environments/dev init
terraform -chdir=infra/terraform/environments/dev validate
terraform -chdir=infra/terraform/environments/dev plan -var-file=terraform.tfvars
```

The GitHub Actions workflow uses workload identity federation placeholders. A real deployment still needs project IDs, provider credentials, secret values, migration approval, and two-tenant authorization evidence. API and worker are separate OCI containers; the current mobile app ships through EAS, not Terraform.
