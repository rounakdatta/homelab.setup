# What the workflows do, from a laptop on the tailnet. `infra` and `secrets` read .env (see
# .env.example); `deploy` and `plan` use the cluster kubectl points at: check that first.

SHELL := bash
env = set -a && source .env && set +a

.PHONY: help infra secrets deploy plan charts

help:
	@echo "make infra      set the machines up (ansible/); tags=node-tuning, limit=vizerizz for a part of it"
	@echo "make secrets    fill the cluster's Secrets from Bitwarden (kubernetes/secrets.toml)"
	@echo "make deploy     apply kubernetes/"
	@echo "make plan       ask the cluster what that would change, and change nothing"
	@echo "make charts     after changing a chart's version: fetch it, drop the old one, renew charts.lock"

infra:
	@$(env) && cd ansible && ansible-playbook playbook.yml --tags "$(or $(tags),all)" --limit "$(or $(limit),all)"

secrets:
	@$(env) && .github/scripts/sync-secrets.py

deploy:
	@.github/scripts/deploy.py

plan:
	@.github/scripts/deploy.py --dry-run

charts:
	@.github/scripts/charts-lock.py --write
