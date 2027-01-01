# Configurable Linux lab self-healing and multi-site tests

Self-healing is an explicit opt-in, not a policy to restart every Nova VM. The
existing project scope, exact UUID and VM-name checks, live mode, pause file,
manual stop protection, two consecutive fresh ACTIVE and SHUTOFF observations,
and five-minute cooldown remain enforced.

## Enroll VMs

Open **Self-Healing** in the signed-in dashboard. Find an ACTIVE lab VM, choose
**Enable self-healing**, and confirm its name. Enrollment is saved to the local
ignored `.env`; no VM is started or restarted by this action. The worker detects
the changed allowlist on fresh inventory, without a dashboard restart. Use
**Remove enrollment** to opt out, including if a VM was deleted or renamed.
The page shows whether recovery is paused, live control is disabled, or Nova is
unavailable. Enrolled means eligible, not necessarily armed or HTTP healthy.

Alternatively, edit your local, ignored `.env` file. Specify a JSON object of the exact Nova
UUIDs and names (replace these sample values with your actual IDs and names):

```dotenv
CLOUDPILOT_SELF_HEAL_TARGETS='{"11111111-1111-4111-8111-111111111111":"coffee-01","22222222-2222-4222-8222-222222222222":"coffee-02"}'
```

This **replaces** the legacy two-VM allowlist when set. Include the original
VMs too if you intend to keep their recovery enabled. An empty object (`{}`)
disables all automatic starts; missing or blank retains the original lab pair.
Invalid JSON or IDs fail closed. Only explicitly selected lab VMs in the
configured OpenStack project are eligible. Never include data-bearing or
production workloads merely for a power-loss exercise.

Restart CloudPilot, check the log for the number of configured VMs, and allow
at least two fresh consecutive ACTIVE inventory snapshots before testing.
Changing the allowlist resets observation history. Use the read-only check:

```sh
.venv/bin/python CloudPilot-SelfHealing.py check
```

Use `CloudPilot-SelfHealing.py pause` before maintenance and `resume` only when
you intentionally want recovery re-enabled. Restarting the dashboard does
not erase the pause file.

## Test an individual website

```sh
.venv/bin/python tests/cloudpilot_tests.py
```

Traffic tests offer a choice of configured website/listener (including the
managed ports 9200–9299). The VM outage tests only offer listeners that contain
the selected VM; they check all of its pools and revalidate the selected
membership before dispatch. Every CSV/JSON run measures the selected shared
endpoint, and the JSON records the URL. The last healthy, non-draining member
protection is unchanged. Do not bypass that guard: wait until both Coffee
House members show UP before testing one of them.

Test 3 abruptly powers off the selected disposable VM (risk of data loss);
the test script itself never starts a VM. Use a controlled app-stop exercise
or test 1 for a graceful shutdown rather than testing an abrupt cut on
valuable data. Verify the peer remains UP and the restarted member returns
to UP; Nova ACTIVE alone is not application recovery.
