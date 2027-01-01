# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Repo Is

Ansible playbook for a self-hosted infrastructure on two Ubuntu ARM64 VPSes:

- **`server`** — Hetzner (`server_ip`), the main host: Traefik, Authelia, VPN, all stateful apps.
- **`oracle`** — Oracle Cloud Always Free A1 (`oracle_ip`, 2 OCPU / 12 GB / 200 GB, Frankfurt): heavy tools, n8n, Immich machine learning, downloads, the only Grafana/Prometheus (scrapes both hosts), and Gatus as an external watchdog. It exposes **no public ports**; its services are reached through a tunnel into the server's Traefik (see "Oracle Tunnel").

## Server Access — ALWAYS Use Ansible (MOST IMPORTANT RULE)

**NEVER use raw `ssh` to run commands on the server. ALWAYS go through Ansible.** Use ad-hoc commands for one-off diagnostics:

```bash
# Run a shell command on the server (becomes root automatically)
ansible server -i inventory.yml -e @custom.yml -e @secret.yml \
  --vault-password-file ~/.vault_pass \
  -m ansible.builtin.shell -a 'docker ps' -b

# Use community.docker.docker_container_exec to run inside a container
ansible server -i inventory.yml -e @custom.yml -e @secret.yml \
  --vault-password-file ~/.vault_pass \
  -m community.docker.docker_container_exec \
  -a 'container=amnezia-wg command="awg show"' -b

# Same for the Oracle host
ansible oracle -i inventory.yml -e @custom.yml -e @secret.yml \
  --vault-password-file ~/.vault_pass \
  -m ansible.builtin.shell -a 'docker ps' -b
```

Why: Ansible enforces consistent become/sudo handling, vault decryption, inventory-driven host resolution, and produces structured/idempotent output. Raw SSH bypasses all of that and creates state drift.

## Security Rules

- **NEVER** read `secret.yml` or `~/.vault_pass` — these contain sensitive credentials and must not be sent to the cloud.
- If playbook output contains secret values, do not display them.
- The vault password must never appear in conversation.

## Security Model

Defense-in-depth is split across two layers that must be kept in sync:

- **Hetzner cloud firewall (external layer, managed in Hetzner console, NOT in this repo):**
  - SSH (`22/tcp`) has no rule here, so it is closed to the internet; SSH only works over the VPN (see below). Open ports: 80/443 TCP, 443 UDP, 8443 TCP, 51820 UDP.
  - This is the authoritative SSH restriction. If the firewall is removed or disabled, the server's SSH is exposed.

- **Host iptables (internal layer, managed by `roles/system/templates/iptables.conf`):**
  - Intentionally permissive for SSH (`ssh_allow_cidr: 0.0.0.0/0` in `inventory.yml`) because the Hetzner firewall already gates it.
  - Treat this as a fail-open second layer, not a primary defense.

Ansible reaches the server over the VPN (`ansible_host` = `10.8.6.1`, the `app_network` gateway), which bypasses the Hetzner firewall, so the operator IP need not be allowlisted there. The VPN client routes the server's public IP outside the tunnel, so `server_ip` is unreachable: if the VPN is down, use the Hetzner web console, or temporarily allow your IP for 22/tcp in the Hetzner firewall and pass `-e server_ssh_host=<server_ip>`. Deploying `amnezia_wg` (or anything restarting Docker) over the VPN cuts its own connection; rerun the play if it drops.

When changing SSH exposure, update **both** layers. If the Hetzner firewall is ever removed, tighten `ssh_allow_cidr` in `inventory.yml` to a real CIDR before redeploying.

**Oracle host** — the inverse of Hetzner:

- Host iptables is the **authoritative** layer: the `oracle` host var `iptables_allow_rules` allows only SSH from `operator_ip` and `server_ip` (the latter keeps SSH working while the operator is on the VPN, which exits via the server). Nothing else is open.
- The Oracle VCN Security List (console, not in this repo) should mirror that (22/tcp from the same IPs, no other ingress).
- If `operator_ip` changes, either connect to the VPN first or update `operator_ip` in `custom.yml` from a VPN session and redeploy `--limit oracle --tags system`. Last resort: Oracle console → instance → Console connection.
- The default `ubuntu` / `opc` users are locked out by `AllowUsers {{ username }}`.

### IPv6

IPv6 is disabled at the Hetzner cloud provider layer — the server's Primary
IPv6 has been detached in the console, and all IPv6 sources have been
removed from the cloud firewall rules. As a result:

- No IPv6 traffic is routed to or from the server by Hetzner.
- The VM's OS may still show a stale `inet6 2a01:…` address on `eth0` and a
  v6 link-local default route until the next cloud-init regeneration or
  reboot; this is cosmetic and **not** reachable from the internet.
- Deliberately there is **no `ip6tables` / `ip6tables.conf`** in this repo.
  The `iptables.conf` template covers v4 only. If IPv6 is ever re-attached
  in the Hetzner console, mirror the allowed-ports list to a new
  `ip6tables.conf` drop-in and review `sshd` `AddressFamily` before
  redeploying.

## Running the Playbook

Install dependencies first (once, or when `requirements.yml` changes):

```bash
ansible-galaxy install -r requirements.yml
```

Full deploy:

```bash
ansible-playbook playbook.yml -i inventory.yml -e @custom.yml -e @secret.yml --vault-password-file ~/.vault_pass
```

Deploy specific role(s) by tag:

```bash
ansible-playbook playbook.yml -i inventory.yml -e @custom.yml -e @secret.yml --vault-password-file ~/.vault_pass --tags "traefik,authelia"
```

Lint the project (CI runs the same in `.github/workflows/lint.yml` on every push/PR, tool pins in `.github/requirements-ci.txt`):

```bash
ansible-lint playbook.yml bootstrap.yml
yamllint .
ansible-playbook playbook.yml -i inventory.yml --syntax-check
```

Dry-run (check mode):

```bash
ansible-playbook playbook.yml -i inventory.yml -e @custom.yml -e @secret.yml --vault-password-file ~/.vault_pass --check --tags "<tag>"
```

## Configuration

Before running, two files must exist (both gitignored):

- **`custom.yml`** — copy from `.custom.yml`, fill in `server_ip`, `oracle_ip`, `operator_ip`, `root_host`, `username`, SSH key path, email settings, `force_recreate`, and storage config.
  - **Never put `ansible_host` (or any other per-host connection var) in `custom.yml`/`secret.yml`.** They are passed as extra-vars, which override inventory host vars for *every* host — the Oracle play would silently connect to the Hetzner server.
- **`secret.yml`** — copy from `.secret.yml`, fill in all secrets. Must be `chmod 600` and encrypted with `ansible-vault`.

`ansible.cfg` sets `roles_path = .ansible/roles`, `collections_path = .ansible/collections`, enables `profile_tasks` callback, YAML output format, SSH connection multiplexing, and disables retry files.

`inventory.yml` derives all service subdomains from `root_host` (e.g., `auth.{{ root_host }}`, `password.{{ root_host }}`). Docker data lives under `docker_dir` (default `/opt/docker`). Storage box mounts go under `storagebox_mount_path` (default `/mnt/storagebox`).

## Architecture

### Role Execution Order

`playbook.yml` has two plays: **"Configure the main server"** (`hosts: server`) and **"Configure the Oracle server"** (`hosts: oracle`). Tags are shared, so e.g. `--tags grafana` deploys the exporters on both and Grafana/Prometheus on Oracle; use `--limit server|oracle` to target one.

Main server roles run in this sequence and must be thought of as layers:

1. **Infrastructure base**: `system` → `security` → `dns` → `geerlingguy.docker` → `docker_network` → `docker_proxy`
2. **Security/proxy layer**: `crowdsec` → `traefik` → `redis` → `authelia`
3. **Applications**: all remaining roles (each has its own tag matching its folder name). `tunnel_server` (tag `tunnel`) runs right after `traefik`.

Oracle roles: `system` → `security` → `geerlingguy.docker` → `docker_network` → `docker_proxy` → `tunnel_client` → `convertx` → `web_check` → `changedetection` → `grafana` → `n8n` → `immich_ml` → `downloads` → `dozzle` → `cup` → `backup` (with `gatus` right after `docker_proxy`). Host-specific behaviour comes from host vars in `inventory.yml`: `oracle` has `iptables_allow_rules`, `gatus_external: true`, `cup_agent: true`, `dozzle_agent: true`, `prometheus_peers`, `system_swap_size`, `restic_storagebox_enabled: false` + `restic_r2_prefix: oracle`; `server` has `monitoring_primary: false` (exporters only, no Grafana/Prometheus). Docker uses the default `/var/lib/docker` on both (`docker_data_root` is optional and unset).

External roles (installed to `.ansible/roles/`):

- `geerlingguy.docker`
- `geerlingguy.pip`

External collections (installed to `.ansible/collections/`):

- `community.docker` (>=5.0.0)
- `community.general`
- `community.crypto`
- `ansible.posix`

### Application Roles

All enabled application roles in execution order:

| Role | Tag | Subdomain | Description |
|---|---|---|---|
| `whoami` | whoami | `whoami.{{ root_host }}` | HTTP request debug service |
| `unbound` | unbound | — | Recursive DNS resolver (10.8.4.3) |
| `adguardhome` | adguardhome | `adguard.{{ root_host }}` | DNS ad blocker (10.8.4.2) |
| `amnezia_wg` | amnezia_wg | `vpn.{{ root_host }}` | VPN — official `ghcr.io/wg-easy/wg-easy:15` image running AmneziaWG (AWG 2.0) in userspace; tracked by Cup |
| `mywebsite` | mywebsite | `www.{{ root_host }}` | Personal website |
| `vaultwarden` | vaultwarden | `password.{{ root_host }}` | Password manager |
| `homepage` | homepage | `home.{{ root_host }}` | Dashboard |
| `grafana` | grafana | — | Node Exporter + cAdvisor only (`monitoring_primary: false`); scraped by Oracle's Prometheus through the tunnel |
| `gatus` | gatus | `uptime.{{ root_host }}` | Uptime monitoring (lightweight) |
| `proxy` | proxy | `proxy.{{ root_host }}` | Xray (VLESS+Vision+Reality, TCP 8443) + Hysteria2 (UDP 443) censorship-resistant proxies |
| `ekstre` | ekstre | `ekstre.{{ root_host }}` | Static download/landing page for the Ekstre **desktop** app (nginx, serves `roles/ekstre/files/index.html`; repo `atomdeniz/ekstre-desktop`) |
| `cup` | cup | `cup.{{ root_host }}` | Docker image update checker (web UI dashboard); also shows Oracle's images via its Cup agent (`cup_servers`) |
| `tunnel_server` | tunnel | `tunnel.{{ root_host }}` | chisel server for the Oracle tunnel (Traefik-routed, Oracle-IP-only) |
| `storagebox` | storagebox | — | Hetzner Storage Box CIFS mount |
| `immich` | immich | `photos.{{ root_host }}` | Photo management (own Redis on a compose-private `immich_redis_network`; machine learning runs on Oracle, reached as `immich-machine-learning:3003` via a tunnel-server alias) |
| `it_tools` | it_tools | `dev.{{ root_host }}` | Developer utilities: `ghcr.io/sharevb/it-tools`, the maintained fork (upstream stopped releasing in 2024); review its Renovate bumps, since secrets get pasted into it |
| `dozzle` | dozzle | `dozzle.{{ root_host }}` | Docker log viewer; also shows Oracle's containers via its Dozzle agent (`tunnel-server:13010`, custom mTLS pair generated on the server) |
| `postgres` | postgres | — | PostgreSQL 18 (shared DB for spliit + umami, on `db_network` only; Immich has its own pinned DB) |
| `spliit` | spliit | `spliit.{{ root_host }}` | Expense splitting |
| `umami` | umami | `analytics.{{ root_host }}` | Web analytics |
| `pingvin` | pingvin | `share.{{ root_host }}` | File sharing: Pingvin Share X (`smp46/pingvin-share-x`), the maintained fork of the archived Pingvin Share |
| `wallos` | wallos | `wallos.{{ root_host }}` | Subscription tracker |
| `cloudtab` | cloudtab | `bills.` + `bills-in.{{ root_host }}` | Cloud invoice dashboard (own project, `atomdeniz/cloudtab`): VPN+Authelia on `bills.`; public `bills-in.` only routes `POST /api/ingest/email` (bearer token in `{{ docker_dir }}/cloudtab/.ingest-token`, fed by a Cloudflare Email Worker); on `app_network` for ECB rates + Telegram; SQLite in `restic_sqlite_dumps` |
| `filebrowser` | filebrowser | `files.{{ root_host }}` | FileBrowser Quantum (`gtstef/filebrowser`, the original project was archived Sep 2026): one writable source, `{{ storagebox_mount_path }}/filebrowser`; Authelia proxy auth (`Remote-User`, admins group), password login off; only on `files_network`, since it trusts the header blindly |
| `pr_queue` | pr_queue | `pr.{{ root_host }}` | PR reviewer round-robin queue |
| `razzia` | razzia | `quiz.{{ root_host }}` | Self-hosted Kahoot (Razzia, ex-Rahoot): public player page; `/manager` + manager APIs behind Authelia (`secure-external`, no VPN) on top of `razzia_manager_password`; quizzes/results/media in `{{ docker_dir }}/razzia/config` |
| `backup` | backup | — | Restic backup (daily, 04:30) to Storage Box + an offsite copy in Cloudflare R2 (bucket `restic`, skips Traefik logs); Postgres + Immich DBs via `pg_dumpall`, SQLite DBs (`restic_sqlite_dumps` host var, e.g. Vaultwarden) via the SQLite backup API; `custom.yml` + vault-encrypted `secret.yml` copied into `backup/ansible-config/` (role refuses an unencrypted `secret.yml`); monthly `restic-restore-test` (1st, 06:00) restores the dumps of each repo into a scratch dir + throwaway `--network none` containers and reports to Telegram |
| `archive` | archive | — | Offsite last-resort copy of Immich originals (`upload`, `incoming`, `library`, `profile`) + FileBrowser to AWS S3 Deep Archive (us-east-1, bucket in `archive_bucket`): rclone 1.76 crypt, `copy --size-only` (never deletes), daily 05:00; IAM user `rclone-archive` can list/put/get but not delete, bucket versioning on; failure → Telegram, staleness → Grafana `archive-too-old` |
| `backrest` | backrest | `backup.{{ root_host }}` | Restic web UI for browsing/restoring the backup repo (no plans; prune/check stay in `backup`); restores land in `{{ docker_dir }}/backrest/restore` |
| `crowdsec_web_ui` | crowdsec_web_ui | `crowdsec.{{ root_host }}` | CrowdSec web UI (alerts/decisions, ban/unban) via LAPI machine `crowdsec-web-ui` (password in `{{ docker_dir }}/crowdsec/.web-ui-machine-password`); own login on top of VPN+Authelia |

Oracle host (served through the tunnel, VPN + Authelia like any other VPN-only service):

| Role | Tag | Subdomain | Description |
|---|---|---|---|
| `tunnel_client` | tunnel | — | chisel client; dials `tunnel.{{ root_host }}`, exposes `tunnel_routes`/`tunnel_exports`, imports server metrics |
| `convertx` | convertx | `convertx.{{ root_host }}` | File converter |
| `web_check` | web_check | `web.{{ root_host }}` | Website analysis tool |
| `changedetection` | changedetection | `changes.{{ root_host }}` | Website change monitoring |
| `grafana` | grafana | `grafana.{{ root_host }}` | The only Grafana + Prometheus: scrapes both hosts (server's node_exporter/cAdvisor/Traefik/CrowdSec via `tunnel_imports`), all alert rules → Telegram |
| `immich_ml` | immich | — | Immich machine-learning container (version pin read from `roles/immich/defaults`) |
| `downloads` | downloads | `dl.` + `media.{{ root_host }}` | Link-based media downloader (gallery-dl-server, custom image w/ 7zip auto-extract, own mega.nz + Yandex Disk extractors in `files/` (mega waits out the transfer quota and resumes; a container restart drops the waiting job); `extract.sh` unpacks archives and deletes everything that is not media) + copyparty gallery viewer; media on 15G loop image at `/opt/downloads` — outside backup scope, invisible to FileBrowser/Immich |
| `n8n` | n8n | `n8n.{{ root_host }}` | Workflow automation (runs as the image's uid 1000) |
| `gatus` | gatus | `uptime-oracle.{{ root_host }}` | External uptime monitoring (`gatus_external: true` renders `gatus_external_endpoints` instead of the server list) |
| `dozzle` | dozzle | — | Dozzle in agent mode (`dozzle_agent: true`) behind the read-only `docker_proxy`; mTLS pair copied from the server |
| `cup` | cup | — | Cup in agent mode (`cup_agent: true`: API only, no UI/Telegram); aggregated by the server's Cup |
| `backup` | backup | — | Restic to R2 only (`restic/oracle` prefix, no Storage Box); n8n + Grafana SQLite dumps, Grafana plugins excluded; same monthly restore test |

### Docker Networking

Ten isolated bridge networks are created by the `docker_network` role:

| Network | Subnet | Internal | Purpose |
|---|---|---|---|
| `edge_network` | 10.8.1.0/24 | no | Traefik external entry point |
| `redis_data_network` | 10.8.2.0/24 | yes | Shared Redis, Authelia only |
| `ops_network` | 10.8.3.0/24 | yes | Monitoring (Grafana, Prometheus, cAdvisor) |
| `dns_network` | 10.8.4.0/24 | no | AdGuard (10.8.4.2) + Unbound (10.8.4.3) |
| `app_network` | 10.8.6.0/24 | no | Application services |
| `backup_network` | 10.8.7.0/24 | yes | Backrest (+ Traefik, Gatus), so app containers cannot reach its unauthenticated API |
| `files_network` | 10.8.11.0/24 | yes | FileBrowser (+ Traefik, Gatus): trusts the auth header blindly, kept away from Backrest |
| `socket_network` | 10.8.8.0/24 | yes | `docker_proxy` only (+ Traefik, Homepage, Dozzle, Cup): container inspect exposes every container's env secrets |
| `public_network` | 10.8.9.0/24 | yes | Internet-facing apps (it-tools, pingvin, pr_queue, razzia, ekstre, mywebsite, spliit, umami) + Traefik, Gatus: no reach into `app_network`, no egress |
| `db_network` | 10.8.10.0/24 | yes | Shared `postgres` + its clients (spliit, umami) |

Traefik sits on `edge_network` and `app_network`. Most app containers join `app_network`; a new public (`open-external`/`public-site`) app joins `public_network` instead (with `comparisons: networks: strict`) unless it needs egress or `app_network` services. Immich and Authelia stay on `app_network`. Security/proxy containers join `edge_network`.

### Oracle Tunnel

Oracle has no inbound ports, so it dials out: `tunnel-client` (Oracle) → `https://tunnel.{{ root_host }}` (grey-cloud A record → server IP) → Traefik router `tunnel` (ipAllowList `oracle_ip/32`) → `tunnel-server` (chisel, on `app_network` + `ops_network`). The shared secret is generated on the server at `{{ docker_dir }}/tunnel/.secret` and read by the Oracle play via `delegate_to: server`; the chisel authfile only permits the configured ports/targets.

All tunnel config lives in `inventory.yml`:

- `tunnel_routes` — Oracle services published on the server: `tunnel-server:<port>` → `<container>:<port>` on Oracle. `tunnel_server` renders a Traefik file-provider router per entry (`traefik/data/configs/tunnel.yml`) with `secure-vpn-with-auth@file`.
- `tunnel_exports` — Oracle services the server reaches without Traefik; an optional `alias` adds a network alias to `tunnel-server` (Immich ML: `immich-machine-learning:3003`, so Immich's default ML URL works unchanged). Prometheus is exported as `tunnel-server:13008` for the Homepage widget, Oracle's Cup agent as `tunnel-server:13009`, its Dozzle agent as `tunnel-server:13010`.
- `tunnel_imports` — server endpoints for Oracle's Prometheus (`tunnel-client:19100/18080/18899/16060`).

The tunnel-server authfile is a single-file bind mount, so the role restarts the container when it changes.

Inside the server, reach an Oracle service via `http://tunnel-server:<port>` (Gatus, Homepage widgets).

### Traefik Pattern

Every containerized service exposes itself to Traefik via Docker labels in its Compose template. Traefik configuration lives in `roles/traefik/templates/`. Dynamic config files are mounted into the container. The `docker_proxy` role provides a restricted Docker socket proxy that Traefik uses instead of the raw socket. It lives alone on `socket_network`; only join a container there if it truly needs the Docker API.

### Role Structure Convention

Each custom role under `roles/` follows:

```
roles/<name>/
  defaults/main.yml   # version pins, image names, defaults
  tasks/main.yml      # role logic (creates dirs, renders templates, starts containers)
  templates/          # Jinja2 config files / docker-compose.yml.j2
  handlers/           # role-specific restart handlers (if needed)
```

Global handlers (notify targets used across roles) are in `handlers/main.yml`.

### Comment Style

Keep comments minimal and terse. Prefer one short line explaining *why* over multi-line blocks, and only where the intent is non-obvious. Do not narrate what the code already says. Match the surrounding files' low comment density.

### Disabled Roles

`freqtrade` is commented out in `playbook.yml`. Its role folder still exists and can be re-enabled.

## Adding a New Role

1. Create `roles/<name>/` with the standard structure above.
2. Add version pin in `defaults/main.yml`.
3. Add the role to `playbook.yml` with a matching tag.
4. If the service needs a subdomain, add `<name>_host: "<sub>.{{ root_host }}"` to `inventory.yml`.
5. Join the container to the appropriate Docker network(s) via Compose labels.
6. If the service needs secrets, add them to `.secret.yml` (template) and `secret.yml` (actual, vault-encrypted).

### Mandatory Integration Checklist

Every new role with a subdomain **must** also be added to the following:

0. **Oracle-hosted services:** add an entry to `tunnel_routes` (new unique port) instead of Traefik labels, add the role to the Oracle play, and use `http://tunnel-server:<port>` for Gatus/Homepage.

1. **DNS Registration:**
   - **VPN-only services** (`secure-vpn@file` or `secure-vpn-with-auth@file` middleware) → Add a rewrite entry in `roles/adguardhome/templates/AdGuardHome.yaml.j2` under `filtering.rewrites:` (unquoted, matching the existing entries; the template mirrors AdGuard's own serialization so the role stays idempotent).
   - **Public services** (`open-external@file` middleware) → Add a DNS record in `roles/dns/defaults/main.yml` under `dns_records:`.
   - **Cloudflare-proxied services** (`tls.options: cloudflare-mtls@file`) → also add the host to `traefik_mtls_hosts` in `roles/traefik/defaults/main.yml`, so a down container returns 502 (not 404) and its host keeps the mTLS options (otherwise 421 after recovery).

2. **Gatus Monitoring** → Add an endpoint in `roles/gatus/templates/config.yml.j2` under `endpoints:`. Use internal Docker URL (e.g., `http://<container>:<port>`) when possible.

3. **Homepage Dashboard** → Add a service entry in `roles/homepage/templates/services.yaml` under the appropriate category.

4. **CLAUDE.md Application Table** → Add the role to the Application Roles table above.

5. **Renovate** → Add a custom regex manager for the role's version pin in `renovate.json`.

## Post-Install Steps

After first CrowdSec deploy, enroll the agent on the server:

```bash
docker exec crowdsec cscli console enroll -e context <key>
```

## Other Playbooks

- **`docs/disaster-recovery.md`** — Runbook for rebuilding either host from the restic backups; keep it in sync when backup paths, dumps or IP-bound settings change.
- **`bootstrap.yml`** — Creates the `ansible` user (key + passwordless sudo) on a fresh host via its cloud default user: `ansible-playbook bootstrap.yml -i inventory.yml -e @custom.yml --limit oracle [-e bootstrap_user=ubuntu]`.
