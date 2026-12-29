![homelab.setup-logo](homelab.setup_logo.png)

This repository hosts all the playbooks required to deploy and run my homelab. You have to bring your own hardware, Linux operating system, configuration secrets and *data* though.

My homelab is three x64 machines, one of them at home and two rented, that together run one K3s (lightweight Kubernetes) cluster. It began as a single machine. A fourth, for work, stands [apart](#a-machine-apart). Tailscale takes care of all the networking required for administration and deployments, and is the only way to reach most of the apps: they answer on the tailnet alone, under their usual `*.taptappers.club` names. Traefik handles ingress with automatic TLS certificates from Let's Encrypt.

## List of self-hosted applications

| App            | Purpose                                                    | Project homepage                         |
|----------------|------------------------------------------------------------|------------------------------------------|
| MySQL          | Database (common dependency for multiple apps)             | https://dev.mysql.com/downloads/mysql/   |
| PostgreSQL     | Database (for apps that prefer Postgres)                   | https://www.postgresql.org/              |
| Redis          | In-memory cache (sessions, queues)                         | https://redis.io/                        |
| Firefly-III    | Personal finance                                           | https://www.firefly-iii.org/             |
| Bookstack      | Documentation & Diary                                      | https://www.bookstackapp.com/            |
| Vikunja        | Todo list                                                  | https://vikunja.io/                      |
| Nextcloud      | Google Drive alternative                                   | https://nextcloud.com/                   |
| Gramps Web     | Family tree (genealogy)                                    | https://www.grampsweb.org/               |
| Webtrees       | The family tree before Gramps Web                          | https://www.webtrees.net/index.php/en/   |
| Bichon         | Email archive                                              | https://github.com/rustmailer/bichon     |
| Home Assistant | Home automation                                            | https://www.home-assistant.io/           |
| Audiobookshelf | Audiobook server (Audible alternative)                     | https://www.audiobookshelf.org/          |
| Snibox         | Snippets organizer                                         | https://github.com/MohamedElashri/Snibox |
| Memoet         | Spaced-repetition system                                   | https://github.com/memoetapp/memoet      |
| Frigate        | NVR with realtime object detection for IP cameras          | https://frigate.video/                   |
| Synt           | LLM chat archiving                                         | https://github.com/rounakdatta/synt      |
| texas-fold-em  | fold.money refresh-token broker (in-cluster API)           | https://github.com/rounakdatta/texas-fold-em |
| Hugo sites     | Personal static sites (rounak2018 / rounak2020 / rounak2025) | https://gohugo.io/                       |
| eie            | Everything is Everything podcast archive, set as a newspaper (static, served from a tag of its repo) | https://github.com/rounakdatta/eie |
| itineris       | Travel journal: map, timeline, photo wall, stories (public); a creator app with its own Google sign-in | https://github.com/rounakdatta/itineris |
| auth2api       | Local AI gateway                                           | https://github.com/AmazingAng/auth2api   |
| agentfest      | The computer my coding agents work on (Paseo), and its workers | https://github.com/rounakdatta/agentfest |
| telly          | A day's playlists and their stories, from my own listening | https://github.com/rounakdatta/telly     |
| zepp-life-mcp  | My watch's health data, for agents (MCP)                   | https://github.com/rounakdatta/zepp-life-mcp |
| Tower of HN    | Hacker News's front page as a tower you can walk into      | https://github.com/rounakdatta/tower-of-hn.io |
| Baba Is You    | The puzzle game, in a browser                              | https://github.com/rounakdatta/BaBaIsYou |
| bookshelf      | EPUBs for an old iPad                                      | `kubernetes/apps/bookshelf`              |
| applet         | Cloud Android phones that agents drive                     | (private)                                |
| LeZeppLean     | Lyrics on a watch                                          | (private)                                |
| nightwatch     | Watches all of this and serves the status page             | (private)                                |
| Warren         | India residential proxy at pxin.taptappers.club: the hub on the control plane, one exit node on the Rishra worker | https://github.com/doedja/warren |

### Supporting infrastructure

| Component   | Purpose                                            | Project homepage                          |
|-------------|----------------------------------------------------|-------------------------------------------|
| Tinyauth    | Forward-auth SSO via Google OAuth (replaces Authelia) | https://tinyauth.app/                  |
| cert-manager | Automatic TLS certificates from Let's Encrypt    | https://cert-manager.io/                  |
| Velero + Velero-UI | Cluster backups (Kopia-backed, S3-compatible storage) | https://velero.io/                  |
| Keel        | Image update polling + manual approval gate        | https://keel.sh/                          |
| cloudflared | A tunnel for the one site that sits behind Cloudflare | https://github.com/cloudflare/cloudflared |

## Architecture

| Where | What |
|---|---|
| `ansible/` | The machines: `inventory.yml` names them, and `playbook.yml` has a role each for memory, disk, network, k3s, Traefik's doors and the firewall. |
| `kubernetes/` | The cluster: a folder per app in `apps/`, next to `databases/`, `infrastructure/` and `tinyauth/`. `secrets.toml` lists every Secret and where in Bitwarden it comes from. |
| `puffin/` | The same for the machine apart: what its own small cluster runs. |
| `.github/scripts/` | What the workflows run. The same things work from a laptop: `make help`. |

K3s is a lightweight Kubernetes distribution. Traefik (bundled with K3s) handles all ingress routing with automatic TLS via cert-manager and Let's Encrypt, issued over DNS-01 so a certificate never needs the host to be reachable. Tinyauth sits in front of apps as a forward-auth middleware backed by Google OAuth, so any subset of apps can be put behind a single sign-on with one annotation.

Traefik has two front doors (`ansible/roles/traefik`):

- **tailnet** answers only on the control plane's Tailscale address. It is the default: every app is private unless it says otherwise, and an Ingress that names no entrypoint lands here. Its DNS records hold the Tailscale address, so the names stay the same and simply do not answer off the tailnet.
- **websecure** is the public internet, for the few hosts strangers must reach: itineris, eie and the static sites, Nextcloud, Audiobookshelf, bookshelf, telly, LeZeppLean and the Warren proxy (a TCP route on this door, TLS ended here). Each says so, and why, on its Ingress or route.

DNS only says which door a name is behind; the lock is that the public address leads to websecure alone. The second lock is the edge firewall (`ansible/roles/edge-firewall`): on a host's public interface it accepts new connections only for what is public on purpose. In-cluster callers use Service DNS (`<app>.<namespace>.svc.cluster.local`) where they can; one that uses a public name still reaches the right door, because kube-proxy answers for both addresses on every node.

Most third-party apps are inflated from upstream Helm charts via Kustomize's `helmCharts` block, with values overridden in-tree. Apps with no chart of their own use bjw-s `app-template`, a generic chart that takes any image. The charts are **vendored**: each is committed in `charts/` beside its `kustomization.yaml`, so a deploy reads the tree instead of 13 third-party hosts. That is not tidiness: when the bjw-s chart repo started 404ing, one unfetchable chart broke every deploy. `kubernetes/charts.lock` records where each came from and pins its contents. A vendored chart is never edited in place. To move one, change its `version:` and run `make charts`.

### A new app

1. Copy the folder of one like it, such as `kubernetes/apps/snibox` (plain manifests) or `kubernetes/apps/vikunja` (a Helm chart), and name it in `kubernetes/apps/kustomization.yaml`.
2. Pick its door in `ingress.yaml`: `tailnet`, unless strangers must reach it. Its DNS record holds the control plane's address on that door.
3. List its secrets in `kubernetes/secrets.toml`. The workflow "Create a missing Bitwarden secret" makes an item with a random value.
4. With a chart: `make charts`.

### A new machine

1. Install Ubuntu and Tailscale on it, with Tailscale SSH, tagged like the others. The tailnet's policy lets the servers reach each other only on the ports k3s uses.
2. Add it to `ansible/inventory.yml`, under a name it can keep for good. Its tailnet name goes into a variable: in `deploy-infra.yml`, in the repository's secrets, and in `.env`.
3. Run "Deploy infrastructure" for it, or `make infra limit=<name>`.

Pods with a volume stay on the machine that has the volume. Anything else may go there from then on.

### A machine apart

`puffin` is where my coding agents do their work for work. Others can get at the account it is rented with, so it is no node of the cluster. It runs a K3s of its own with one app, and nothing on it can open anything here.

- **Its data is on an encrypted disk** (`ansible/roles/locked-disk`), and only home has the key. After every start K3s waits for it. Home sends it by itself if the provider's log shows that nobody else did anything to the machine. If somebody did, it stays locked and nightwatch tells me; `lend status`, in a chat at home, says who and what, and `lend open --it-was-me` opens it.
- **It borrows.** Home's agentfest stays connected to it and lends it passwords, one at a time, the signed-in browsers and the private sites, and keeps the agents' notes the same on both (dotfiles, `configs/lend`). The browser with my personal sign-ins only after `lend personal 8h`, in a chat at home. When home hangs up, all of that is gone.
- **Nothing on it is the only copy.** Once an hour home takes the commits no remote has, the changed files and the chats. `lend spare restore DIR` has them all again.
- **On the tailnet it is `tag:apart`**, which may reach nothing. Home and the deploys may reach it.
- **Its deploys are jobs of their own**, with nothing in them that opens anything here, since a machine that isn't mine alone could answer them with anything. What they need is in the GitHub environment `puffin`, for `main` only, and on the tailnet they are `tag:ci-apart`, which reaches only this machine. They can't open Bitwarden, so its Secrets go there by hand: `make secrets to=puffin`.
- `puffin/` is `kubernetes/apps/agentfest` with a few patches, so a new version goes to both.

To make one: rent it with a second, empty disk, then "A new machine" above, in the group `apart`. The top of `roles/locked-disk/tasks/main.yml` says how the disk is made. Its key goes into the password store, with what `configs/lend/disk.py` in dotfiles wants to know beside it.

To give it back: `cryptsetup erase` its disk, so that no copy of it can ever be opened, and delete the key. Then the machine can go, and here `puffin/`, the group `apart`, `LEND_*` in agentfest's `values.yaml` and nightwatch's `work-computer` checks. Nothing else depends on it.

## Philosophy

The project was born as a hobby idea to organize knowledge. The core idea is to own the data and build amazing integrations that make everyday easy. As already mentioned, the homelab today hosts financial data lake, documentation & notetaking software, powerful to-do-listing tools, eBook and audiobook readers, file cloud, photo gallery, smart reminder & notification systems and so on!

## Deployment mechanism

A merge to `main` that touches `kubernetes/` deploys it, in a minute or two (`deploy-stuff.yml`). The runner:

1. Joins my Tailscale network. No key is stored: GitHub vouches for each run ([workload identity federation](https://tailscale.com/docs/features/workload-identity-federation)), and Tailscale gives it a short-lived `tag:ci` machine and lets it in over Tailscale SSH.
2. Copies the Secrets from Bitwarden, each one whole or not at all.
3. Renders `kubernetes/` and applies it. No volume is ever deleted with its claim.

What the machines themselves need is Ansible's, and is run by hand (`deploy-infra.yml`). `node-maintenance.yml` has the odd jobs, such as a restart, a disk clean-up or a restore drill, and `cluster-status.yml` a health report.

Every pull request is checked first (`check.yml`). What it would change in the cluster is in that run's summary, as a diff.

The whole setup requires just a few GitHub secrets: `TAILSCALE_CLIENT_ID`, the machine names and Bitwarden credentials. Idempotence is a strict requirement - running the same deployment twice should have no effect.

## Backup mechanism

Application data lives on local-path PVCs, on the disk of the machine the app runs on. Velero (with the Kopia file-system backup plugin) snapshots all PVCs every night and ships the encrypted, deduplicated, incremental chunks to Cloudflare R2 (S3-compatible). Velero-UI gives a web view of backup/restore state.

## Evolution of the host machine

Yeah I'm a [one-machine](https://thume.ca/2023/01/02/one-machine-twitter/) fan.

1. 1GB DigitalOcean droplet
    - The now-archived [repository](https://github.com/rounakdatta/homeserver.setup) used to deploy applications natively (non-containerized) and given memory was limited, very few applications were deployed.
    - Since DO droplets have dedicated IPv4, exposing services publicly was not at all a concern.
2. Raspberry Pi 4
    - The Raspberry Pi performed really well in the initial 3 months of setting up, until summer heat waves spoiled the party.
    - Pis being single-board computers tend to get very hot when overworking.
    - The Pi (ARM) setup was very efficient on power and had an external USB-connected HDD for storage.
    - The Pi ran DietPi - a stripped down Debian-based operating system. With 8GB of memory, it ran a large number of applications really well, although response times were quite high on average.
3. Dell Latitude E6400
    - Migrating to a x64 (AMD64) old laptop was mostly trivial. The Dell machine runs Ubuntu server.
    - CPU, in comparison to the Pi is way more faster and resulted to slightly better response times.
    - Being a laptop, the machine provides battery backup to some extent and also a screen for urgent debugging.
    - However the laptop being decade-old, it tends to heat up a lot and needs active environmental cooling.
4. ASUS Desktop (gaming PC)
    - The second-hand-purchased gaming desktop sports i5 7th generation and 16GB RAM (early 2018 model).
    - Has powerful motherboard with efficient cooling and power unit.
    - Nextcloud, Photoprism, Duplicati performance has clear visible improvements upon migration to this desktop homelab.
5. VM
    - Migrated from Nomad to K3s (lightweight Kubernetes) for better ecosystem support.
    - Tailscale SSH eliminates the need for managing SSH keys.
    - All secrets managed in Bitwarden, synced automatically during deployments.
    - Traefik + cert-manager handles ingress and TLS certificates.
6. Three machines (current)
    - The VM is the control plane. A second one and a machine at home joined it as workers, so that heavy work has somewhere else to go.

## Future scopes

- Photos: Immich (replacing the old PhotoPrism setup)
- RSS reader: Miniflux
- Metric collection and monitoring (Prometheus + Grafana)
- Distributed storage (Longhorn, SeaweedFS) so RWX mounts and PVC migrations stop being a one-machine constraint
