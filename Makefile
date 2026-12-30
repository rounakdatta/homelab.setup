# What the workflows do, from a laptop on the tailnet. `infra` and `secrets` read .env (see
# .env.example). All but `infra` use the cluster kubectl points at, once it proves to be this one.

SHELL := bash
env = set -a && source .env && set +a
ours = { kubectl get node kanmani > /dev/null || { echo "kubectl does not point at the homelab"; exit 1; }; }

.PHONY: help infra secrets deploy plan charts

help:
	@echo "make infra      set the machines up (ansible/); tags=node-tuning, limit=vizerizz for a part of it. The machine apart: limit=puffin"
	@echo "make secrets    fill the cluster's Secrets from Bitwarden (kubernetes/secrets.toml). Those of the machine apart: to=puffin"
	@echo "make deploy     apply kubernetes/"
	@echo "make plan       ask the cluster what that would change, and change nothing"
	@echo "make charts     after changing a chart's version: fetch it, drop the old one, renew charts.lock"

infra:
	@$(env) && cd ansible && ansible-playbook playbook.yml --tags "$(or $(tags),all)" --limit "$(or $(limit),all:!apart)"

secrets:
	@$(if $(to),,$(ours) && )$(env) && .github/scripts/sync-secrets.py $(to)

deploy:
	@$(ours) && .github/scripts/deploy.py

plan:
	@$(ours) && .github/scripts/deploy.py --dry-run

charts:
	@.github/scripts/charts-lock.py --write
