# Website templates

CloudPilot now includes three fictional, self-contained static sites:

- [Cloud Studio](cloud-studio/index.html) — technology and hosting.
- [Juniper Coffee House](coffee-house/index.html) — sample menu and opening hours.
- [Fieldwork](creative-portfolio/index.html) — creative portfolio.

Open any `index.html` locally to preview it. To deploy to the actual lab, the
dashboard uses the installed catalog, not arbitrary URLs or shell commands.

## Deploy a website to new VMs

1. Update your CloudPilot checkout and run `python infra/install_pools.py` on the
   dashboard computer with access to the existing Ubuntu host. It packages the
   version-controlled templates and installs the root-owned catalog alongside
   the restricted agent. Restart the dashboard. The original listener stays
   configured as before; do the agent upgrade in a maintenance window.
2. In **Servers**, prepare one or more fresh Ubuntu VMs with `cloudpilot-key`,
   Floating IPs, non-interactive sudo, and verified Nova SSH host identities.
   Ensure the lab's security group allows TCP 22 and the selected unprivileged
   web port (default 8001) from the lab host; use the existing `cloudpilot-web`
   policy as appropriate. Do not choose an already deployed pool member.
3. Open **Load Balancers → New**. Enter a company and site name, pick a
   **Website template**, select the fresh VM(s), and keep the health check
   path as `/health`.
4. Review the chosen template, its checksum and the target IPs. Apply using
   live mode. The agent installs the same static bundle on every target,
   verifies the VM identity, checksum, exact index response and health
   endpoint, and only then enables routing on the new managed listener
   (ports 9200–9299). Open the listener using the dashboard.
5. To add replicas to an existing pool, use the original **Auto Deploy** flow:
   it clones from a healthy member so all replicas still serve the same site.

Selecting different websites on different members of **one** HA pool is not
supported: requests and failover would otherwise show different content.
Create separate pools for separate websites. The original site and existing
listeners cannot be changed by template selection. Removing or replacing an
existing website is intentionally not supported; deploy to a fresh target.
If a deployment fails after preparing some guests, inspect their state before
retrying. Listener rollback does not remove guest files. A successful exact
retry is allowed by the existing guest protection checks.

## Add a site to Git

Create `sites/<slug>/index.html` with your public static assets under the same
folder, then add the slug, name and description to `sites/catalog.json`.
Names use lowercase letters, digits and hyphens. Up to 512 static assets and
8 MiB per site are allowed; symlinks, executables, private files and unsafe
paths are rejected. Do not commit credentials or send user-supplied code to the
host agent. Run the installer again after pulling the approved Git changes to
refresh the catalog. Templates never execute arbitrary commands on the VM.

## Offline validation

```sh
python -m unittest discover -s tests -p 'test_*.py' -v
node --test tests/*.cjs
```

Tests validate catalog packaging, checksums, preview binding, fresh VM safeguards
and mock guest verification. They do not replace a live OpenStack lab deployment.
