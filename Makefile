# Homelab Setup Makefile
# Requires: .env file with CONTROL_MACHINE_NAME, WORKER_MACHINE_NAME, BW_CLIENTID, BW_CLIENTSECRET, BW_PASSWORD

.PHONY: help secrets infra deploy

help:
	@echo "Usage:"
	@echo "  make secrets  - Sync secrets from Bitwarden to K8s"
	@echo "  make infra    - Run full infrastructure setup (control plane + workers)"
	@echo "  make deploy   - Apply Kubernetes manifests"
	@echo ""
	@echo "Requires .env file with: CONTROL_MACHINE_NAME, WORKER_MACHINE_NAME, BW_CLIENTID, BW_CLIENTSECRET, BW_PASSWORD"

secrets:
	@test -f .env || (echo "Error: .env file not found" && exit 1)
	@set -a && source .env && set +a && \
		ansible-playbook ansible/playbook.yml --tags secrets -i localhost,

infra:
	@test -f .env || (echo "Error: .env file not found" && exit 1)
	@set -a && source .env && set +a && \
		echo "[control]" > /tmp/homelab-inventory && \
		echo "$${CONTROL_MACHINE_NAME} ansible_user=root" >> /tmp/homelab-inventory && \
		echo "[worker]" >> /tmp/homelab-inventory && \
		echo "$${WORKER_MACHINE_NAME} ansible_user=root tailscale_mtu=1200 node_labels=\"{'homelab.setup/region': 'india', 'homelab.setup/city': 'rishra'}\"" >> /tmp/homelab-inventory && \
		{ [ -z "$${WORKER_PARIS_MACHINE_NAME}" ] || echo "$${WORKER_PARIS_MACHINE_NAME} ansible_user=root binder=true public_address=true node_labels=\"{'homelab.setup/region': 'france', 'homelab.setup/city': 'paris'}\"" >> /tmp/homelab-inventory; } && \
		ansible-playbook ansible/playbook.yml -i /tmp/homelab-inventory --tags infra

deploy:
	kubectl apply -k kubernetes/
