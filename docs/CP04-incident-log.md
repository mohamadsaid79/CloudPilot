# CP-04 - Monitoring and Telegram Alerts

## Team Member
Walid Ahmed Ragab

## Responsibility
Monitoring service availability, documenting incidents
and verifying Telegram notifications.

## Monitoring Objectives
- Monitor application availability.
- Detect service failures.
- Verify recovery notifications.
- Record downtime and recovery events.
- Check for duplicate alerts.

## Incident Log

Based on the OpenStack lab test conducted on
December 27, 2026.

| Parameter | Value |
|-----------|-------|
| Server | web-01 |
| Failure Time | 17:58:14 |
| Recovery Time | 17:58:46 |
| Observed Downtime | 32 seconds |
| Backup Server | web-02 |
| Complete Service Outage | No |
| Telegram Delivery | Pending verification |

## Testing Procedure

1. Verify that both servers are operational.
2. Stop the application on one test server.
3. Check the monitoring dashboard.
4. Verify the Telegram failure notification.
5. Restart the application.
6. Verify the recovery notification.
7. Record the incident duration.

## Expected Results

- Automatic detection of service failures.
- Telegram notifications for failure and recovery.
- Continued availability through the healthy server.
- Accurate incident logging.

## Test Status

Application failover was verified in the existing
OpenStack lab report.

Live Telegram notification delivery still requires
verification.

## Reference

[OpenStack Live Test Report](openstack/reports/live-test.md)
