# Quarry on Oracle Resource Manager

This stack prepares one new `quarry-a1` VM in Hyderabad AD-1. It looks up
`quarry-vcn` and its `quarry-public` subnet in the chosen compartment. It
leaves existing instances, disks, network rules and DNS alone. The new
host gets a public IPv4 address and inherits the subnet rules.

## Package and plan

1. Check the tenancy's [Always Free allowance](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm),
   remaining A1 capacity and combined boot and block storage. The defaults
   request **2 OCPUs, 12 GB RAM and a 50 GB boot disk**. Choose a smaller
   `ocpus` or `memory_in_gbs` value if needed. The stack checks the home
   region and network, but cannot guarantee capacity or zero charges.
2. Check that the subnet permits SSH from your current administrator IP.
   From the repository root, use Python 3 and OpenSSH with the public key
   you use for Quarry. For example, run this in PowerShell.

   ```powershell
   python deploy/oci/package.py --public-key "$HOME/.ssh/id_ed25519.pub"
   ```

3. In [Hyderabad Resource Manager](https://cloud.oracle.com/resourcemanager/stacks?region=ap-hyderabad-1),
   open **quarry-oci-a1** in Quarry's compartment. Reuse the existing stack
   after a capacity error. Only upload `build/quarry-oci.zip` when creating
   the stack for the first time or updating the configuration. Use Terraform
   1.5.x, leave automatic apply off and run **Plan**. Before the first launch,
   expect **1 add, 0 changes, 0 removals**.
   Confirm `VM.Standard.A1.Flex` and the latest compatible
   [Ubuntu 24.04 Minimal aarch64 image](https://docs.oracle.com/en-us/iaas/images/ubuntu-2404/).
   Apply only the reviewed plan. A successful plan does not reserve capacity.
   If Oracle reports `Out of host capacity`, check the stack's resources and
   run a fresh plan once capacity returns.

## Recheck 12 GB capacity

In Oracle Cloud Shell, run the following in Bash. It requests a capacity
report for the default size across all Hyderabad fault domains. It does
not launch a VM or reserve a host.

```bash
region=ap-hyderabad-1
tenant=$(awk -F= '/^[[:space:]]*tenancy[[:space:]]*=/ {gsub(/[[:space:]]/,"",$2); print $2; exit}' "$OCI_CLI_CONFIG_FILE")
ad=$(oci iam availability-domain list --region "$region" --compartment-id "$tenant" --query 'data[0].name' --raw-output)
oci compute compute-capacity-report create --region "$region" \
  --compartment-id "$tenant" --availability-domain "$ad" \
  --shape-availabilities '[{"instanceShape":"VM.Standard.A1.Flex","instanceShapeConfig":{"ocpus":2,"memoryInGBs":12}}]' \
  --query 'data."shape-availabilities"[]."availability-status"'
```

## Recover or migrate the Micro

Quarry was restored on a replacement x86 Micro using the original 47 GB
`quarry (Boot Volume)` on December 22, 2026. This is the live system disk.
The separate full backup `quarry-before-a1-20261222` predates the restore.
Use a fresh snapshot for future migrations so that later writes are included.

- For an x86 recovery, [launch a compatible VM from a detached boot
  volume](https://docs.oracle.com/en-us/iaas/Content/Compute/Tasks/launchinginstance.htm)
  in Hyderabad AD-1. Check the subnet's SSH source address first. Services
  and scheduled jobs may start automatically on the recovered host.
- For Arm, boot the new Ubuntu image. Stop writes and scheduled jobs on
  the Micro before taking the final snapshot. [Attach a restored copy as a data
  volume](https://docs.oracle.com/en-us/iaas/Content/Block/Concepts/bootvolumes.htm)
  and read it without formatting it. Restore the SQLite data directory
  (including any WAL files), the original production environment and keys,
  and the proxy configuration. Use native Arm images for the containers.

## Before switching traffic

Connect as `ubuntu` to the `public_ip` output. Run `sudo cloud-init status --wait`,
`uname -m`, `free -h` and `sudo docker compose version`. Cloud-init installs
Docker and Compose. It leaves application startup for the migration.

Follow the [production runbook](../../docs/production.md) and
[backup procedure](../../docs/product/05-Deployment-and-Operations.md#7-backup-and-restore).
Keep the database, encryption keys and environment outside Terraform. Verify
the database, app readiness and HTTPS on the new host before pointing DNS
at its new IP. Run only one active scheduler.
