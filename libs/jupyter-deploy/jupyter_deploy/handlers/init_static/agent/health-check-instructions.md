The `health` command aggregates the status of the full deployment stack: the cluster
control plane, the load balancer target health, the storage, the platform components, the
images, and the end-to-end connection.

```bash
# run all health checks
jd health

# narrow to a single layer
jd health --cluster
jd health --load-balancer
jd health --storage
jd health --components
jd health --images
jd health --connection

# machine-readable output
jd health --json
```
