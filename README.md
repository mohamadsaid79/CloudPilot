# CloudPilot

**[دليل الفريق بالعربي — تجهيز OpenStack وتشغيل الموقع والداشبورد](SETUP-AR.md)**

**Live dashboard.** Overview, Traffic, Servers, Incidents and Reports separate Nova power states from HAProxy health. For an existing managed lab, run `bash setup.sh --metrics` on the Ubuntu host (brief proxy restart on first enable), keep the printed SSH tunnel open and run `python -m backend.run_nova --lab` on the dashboard computer. See [the team guide](SETUP-AR.md) for ports and setup. Standard mode opens Servers without HAProxy. Use the theme switch to save a light or dark preference.

Counts reflect HTTP 2xx/3xx vs 4xx/5xx since the current proxy started. Server shares exclude proxy-generated errors. Recovery measures observed HAProxy DOWN to UP transitions. A pool outage means no healthy backend. Export before closing the dashboard process (150 samples, 100 incidents in memory). CSV covers traffic and incidents, JSON includes Nova, and Print supports Save as PDF.

On the Ubuntu lab host, use `bash setup.sh --check` before deployment. Read the guide for the isolated DevStack network option. Only one operator should provision each shared lab.

**OpenStack access is required for live data.** CloudPilot shows the virtual machines in your OpenStack project. Each teammate runs a dashboard on their own computer. The dashboard authenticates with Keystone and reads instance details from Nova every five seconds. It never starts sample servers or substitutes demo data during outages.

**[Set up your dashboard on Windows or Linux](docs/local-demo.md)** · [OpenStack deployment](infra/README.md) · [Contributing](CONTRIBUTING.md) · [Tasks](https://github.com/mohamadsaid79/CloudPilot/issues) · [Pull requests](https://github.com/mohamadsaid79/CloudPilot/pulls)

**[Website templates](sites/README.md)** — choose from three static sites when creating a new managed load balancer, or add your own version-controlled template.

**[Self-healing and multi-site tests](docs/self-healing.md)** — explicitly enroll lab VMs and measure each website’s own listener.

## What each teammate needs

- **Cloud access.** Use your own running OpenStack lab or connect to the team's shared project over an approved private network. A shared project lets all four teammates see the same VMs. Each person needs their own reader application credential.
- **A dashboard runtime.** Choose Git and Python 3.12, or Git and Docker Compose. Both options require reachable Keystone and Nova endpoints. Installing Docker alone does not provide OpenStack.
- **The right checkout.** Use `develop` for the integrated version. Keep your task branch separate. The [setup guide](docs/local-demo.md) includes a fresh clone and update commands.

> The example `192.168.56.10` belongs to one VirtualBox host-only lab. Copying that address to another laptop does not connect it to the lab. Ask Omar for the shared endpoint or use your own lab address.

## What the dashboard tells us

Open [the dashboard](http://127.0.0.1:8080) after setup. If Nova returns `ACTIVE`, the VM is running. If Nova returns `SHUTOFF`, the VM is stopped. When OpenStack becomes unreachable, CloudPilot clears the current cards and marks VM states unknown. The chart measures Nova inventory request time.

## How we will test high availability

`setup.sh` serves the demo UI on Nova instances behind host HAProxy. The separate Docker and Octavia deployment is an alternative. In a [controlled web-02 failure test](docs/openstack/reports/retry-failover.md), the client recorded 100 HTTP 200 responses in 100 attempts with retries enabled. A VM can be `ACTIVE` while its web application is down. Follow the [HAProxy test](SETUP-AR.md) or the [Docker and Octavia procedure](infra/README.md) for the deployment you chose.

[CP-01](https://github.com/mohamadsaid79/CloudPilot/issues/1) tracks whether the project also requires a redundant OpenStack control plane.

## Team checklist

| Owner | First check after setup | Working area |
|---|---|---|
| Mohamad | Compare the IDs and states at `/api/openstack/servers` with the same project in Horizon. | `backend/`, [HA scope](https://github.com/mohamadsaid79/CloudPilot/issues/1) |
| Emad | Check that the cards match the API and clear on disconnect. Test the web application's health endpoint separately. | `frontend/`, [demo](https://github.com/mohamadsaid79/CloudPilot/issues/2) |
| Omar | Verify each teammate can reach Keystone and Nova. Prepare two instances and the load balancer for the HA test. | [Infrastructure](https://github.com/mohamadsaid79/CloudPilot/issues/3) |
| Waleed | Record the timing of a controlled service failure and its Telegram alert once monitoring is configured. | [Monitoring](https://github.com/mohamadsaid79/CloudPilot/issues/4) |

Use the [contribution workflow](CONTRIBUTING.md) for task branches and pull requests into `develop`.

## Schedule

| Target dates | Goal | Tasks |
|---|---|---|
| Dec 26–28, 2026 | Run two instances and prepare monitoring | CP-01–08 |
| Dec 29, 2026 – Jan 3, 2027 | Integrate load balancing and alerts, then test failover | CP-09–14 |
| Jan 4–9, 2027 | Analyze results, prepare the report and presentation, and submit | CP-15–20 |

If two instances or Octavia are unavailable, report the blocker in [CP-03](https://github.com/mohamadsaid79/CloudPilot/issues/3) by December 28. Confirm the submission deadline with the professor before relying on the January schedule.
