# Infra

Terraform/AWS deployment is not part of this initial scaffold. When it's built, it
will follow this ecosystem's standard pattern — Terraform-managed AWS infrastructure
(EC2 + Caddy) brought up on demand for an actual client call and torn down again
afterward, rather than kept running continuously.
