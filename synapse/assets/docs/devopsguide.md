

<a id="devopsguide"></a>

# Synapse Devops Guide

## Overview

### Docker Images

Each Synapse service is distributed as a `docker` image which contains all the dependencies required to run the service. For the open-source Synapse images, the tag `:v3.x.x` will always be present on the most recent supported release. Image names are specified in each service specific section below.

Synapse services **require persistent storage**. Each `docker` container expects persistent storage to be available within the directory `/vertex/storage` which should be a persistent mapped volume. Only one container may run from a given volume at a time.

### cell.yaml

Each Synapse service has one configuration file, `cell.yaml`, which is located in the service storage directory, typically `/vertex/storage/cell.yaml` in the `docker` images. Configuration options are specified in YAML format using the same syntax as their documentation, for example:

```text
aha:name: cortex
aha:network: loop.vertex.local
```

### Environment Variables

Synapse services may also be configured using environment variables specified in their documentation. The value will be parsed as a YAML value to allow structured data to be specified via environment variables and then subject to normal configuration schema validation.

### HTTPS Certificates

Synapse services that expose HTTPS APIs will automatically generate a self-signed certificate and key if they are not found at `sslcert.pem` and `sslkey.pem` in the service storage directory. At any time, you can replace these self-signed files with a certificate and key generated using [utils.easycert](userguides/syn_tools_utils_easycert.md#syn-tools-utils-easycert) or generated and signed by an external CA.

## Common Devops Tasks

<a id="devops-task-backup"></a>

### Generating a Backup

> [!NOTE]
> If you are a Synapse Enterprise customer you should deploy the [Synapse-Enterprise-Backup](/docs/synapse-enterprise-backup/latest/) Advanced Power-Up.

It is strongly recommended that users schedule regular backups of all services deployed within their Synapse ecosystem. Each service can be backed up using the `synapse.tools.service.backup` tool, which accepts either a directory (an **offline** backup of a stopped service) or a telepath URL (a **live** backup of a running service).

For a production deployment similar to the one described in the [Synapse Deployment Guide](deploymentguide.md#deploymentguide) you can easily run the backup tool by executing a shell **inside** the docker container. For example, if we were generating a live backup of the Cortex we would:

```text
cd /srv/syn/000.cortex
docker compose exec 000.cortex /bin/bash
```

And from the shell executed within the container, point the tool at the running service's telepath URL and a destination archive path:

```text
python -m synapse.tools.service.backup cell:///vertex/storage /vertex/storage/backups/20220422094622.tar.gz
```

This streams a transactionally consistent, compressed backup archive to the specified path:

```text
/vertex/storage/backups/20220422094622.tar.gz
```

Once the backup archive is generated you may exit the docker shell and the backup will be accessible from the **host** file system as:

```text
/srv/syn/000.cortex/storage/backups/20220422094622.tar.gz
```

At this point it is safe to use standard tools like `mv` and `scp` on the backup archive:

```text
mv /srv/syn/000.cortex/storage/backups/20220422094622.tar.gz /nfs/backups/000.cortex/
```

> [!NOTE]
> Passing a telepath URL to `synapse.tools.service.backup` streams a transactionally consistent backup from the running service.

> [!NOTE]
> When taking a live backup of a service, the service stages a transient copy locally under its `tmp` directory while streaming the archive. This may take up storage space equal to the current size of the service. If the volume backing `/vertex/storage` reaches a maximum capacity, the backup process will fail.
>
> To avoid this from being an issue, when using the default configuration, make sure services do not exceed 50% of their storage utilization. For example, a Cortex that has a size of 32GB of utilized space may take up 32GB during a backup. The volume backing `/vertex/storage` should be at least 64GB in size to avoid issues taking backups.

It is also worth noting that the newly created backup is a defragmented / optimized copy of the databases. We recommend occasionally scheduling a maintenance window to create a "cold backup" using the offline `synapse.tools.service.backup` command with the service offline and deploy the backup copy when bringing the service back online. Regularly performing this "restore from cold backup" procedure can dramatically improve performance and resource utilization.

<a id="devops-task-restore"></a>

### Restoring a Backup

In the hopefully unlikely event that you need to restore a **Synapse** service from a backup the process is fairly simple. For a production deployment similar to the one described in [Synapse Deployment Guide](deploymentguide.md#deploymentguide) and assuming we moved the backup file as described in [Generating a Backup](devopsguide.md#devops-task-backup):

```text
cd /srv/syn/000.cortex
docker compose down
mv storage storage.broken
cp -R /nfs/backups/000.cortex/20220422094622 storage
docker compose up -d
```

Then you can tail the logs to ensure the service is fully restored:

```text
cd /srv/syn/000.cortex
docker compose logs -f
```

<a id="devops-task-promote"></a>

### Promoting a Mirror

> [!NOTE]
> To gracefully promote a mirror to being the leader, your deployment must include AHA based service discovery as well as use TLS client-certificates for service authentication.

To gracefully promote a mirror which was deployed in a similar fashion to the one described in [Synapse Deployment Guide](deploymentguide.md#deploymentguide) you can use the built-in promote tool `synapse.tools.service.promote`. Begin by executing a shell within the mirror container:

```text
cd /srv/syn/001.cortex
docker compose exec 001.cortex /bin/bash
```

And from the shell executed within the container:

```text
python -m synapse.tools.service.promote
```

Once completed, the previous leader will now be configured as a follower of the newly promoted leader.

> [!WARNING]
> If you are promoting the follower due to a catastrophic failure of the previous leader, you may use the command `synapse.tools.service.promote --failure` to force promotion despite not being able to carry out a graceful handoff. This does **not** coordinate with the previous leader in any way. If the previous leader is actually still alive and reachable, both services will now believe they are the leader ( a "split-brain" ), and the old service **will very likely become unusable**: it will detect a leadership schism the next time it tries to communicate and will require a full restore from backup to rejoin the cluster. Only use `--failure` once you have confirmed the previous leader is offline, and it is **critical that you not bring the previous leader back online** once this has been done. To regain redundancy, deploy a new mirror using the AHA provisioning process described in the [Synapse Deployment Guide](deploymentguide.md#deploymentguide).

<a id="devops-task-update"></a>

### Updating Services

Updating a Synapse service requires pulling the newest docker image and restarting the container. For Synapse services which have mirrors deployed, you must ensure that the mirrors are updated first so that any newly introduced change messages can be consumed. If you are using a mirrors-of-mirrors tree topology, the update should be deployed in a "leafs first" order.

> [!NOTE]
> A service mirror will enter into read-only mode if they detect that their leader is a higher version than they are.

Continuing with our previous example from the [Synapse Deployment Guide](deploymentguide.md#deploymentguide) we would update the mirror `001.cortex` first:

```text
cd /srv/syn/001.cortex
docker compose pull
docker compose down
docker compose up -d
```

After ensuring that the mirror has come back online and is fully operational, we will update the leader which may include a [Data Migration](devopsguide.md#datamigration) while it comes back online:

```text
cd /srv/syn/000.cortex
docker compose pull
docker compose down
docker compose up -d
```

> [!NOTE]
> Once a Synapse service update has been deployed, you may **NOT** revert to a previous version! Reverting services to prior versions is not supported.

<a id="datamigration"></a>

#### Data Migration

When a Synapse release contains a data migration for a part of the Synapse data model, the Changelog will indicate what component is being migrated and why. This will be made under the `Automated Migrations` header, at the top of the changelog.

Automatic data model migrations may cause additional load on the on the first boot of the version, as the migrations are run in the background. When beginning a data migration, a WARNING level log message will be printed for each stage of the migration:

```text
beginning model migration -> (0, 2, 8)
```

Once complete, a WARNING level log message will be issued:

```text
...model migrations complete!
```

A migration which repairs nodes stored with invalid values may not be able to repair all of them. Those nodes are
removed and recorded in a Cortex queue named for the migration, such as `model_3_2_0:nodes`, along with their
properties, tags, node data, light edges, the tombstones each layer held for them, and the nodes which referenced
them. A global admin may review them with that migration's Storm library, such as
`$lib.model.migration.s.model_3_2_0.listNodes()` and `printNode()`, and re-create one with a corrected value using
`repairNode()`.

A migration which removes a property value of a type the property no longer accepts saves it as node data on the
node it was removed from, named for the property, such as `_migrated:it:cloud:host:parent`.

> [!NOTE]
> Please ensure you have a tested backup available before applying these updates.

Synapse Services may have additional data migrations applied during updates as well. These will always be noted in the Changelog for an individual service.

<a id="devops-task-flagday"></a>

#### Flag Day Releases

A flag day release requires special attention before it is deployed, such as updating multiple services at the same time or in a specific order. Deploying one without following the documented steps may leave services unable to communicate with each other.

A release is a flag day release when it includes any of the following:

- A breaking API change, such as renaming or removing an argument, method, or route that callers depend on.
- A backward incompatible change between services, where an updated service can not work with an older peer.
- A change that requires multiple services to be updated at the same time or in a specific order.

The following are **not** flag day changes:

- Bugfixes.
- A feature or fix that only requires a newer minimum version of a dependency, such as a Power-Up that requires a newer Cortex.
- The removal of functionality that has already gone through the [deprecation](devopsguide.md#devops-deprecation-warnings) notification cycle.

The Changelog for a flag day release has a `Flag Day` section at the top which describes what needs to be done. Before updating, read the `Flag Day` section and follow the steps it lists. See [Update Sequencing](devopsguide.md#update-sequencing) for the general order in which services should be updated.

> [!NOTE]
> Please ensure you have a tested backup available before applying these updates.

<a id="modelflagday"></a>

#### Model Flag Day

A Model Flag Day is a type of [flag day release](devopsguide.md#devops-task-flagday). Periodically, a Synapse release will include small, but technically backward incompatible, changes to the data model. All such migrations will include a `Model Flag Day` heading in the Changelog with a detailed description of each change to the data model. Additionally, the release will execute an in-place migration to modify data to confirm with model updates. If necessary, any data that can not be migrated automatically will be saved to a location documented within the detailed description.

When we release a Synapse version containing a `Model Flag Day` update, we will simultaneously release updates to any effected Power-Ups.

Examples of potential `Model Flag Day` changes:

- Removing a previously deprecated property
- Specifying a more specific type for a property to allow pivoting
- Tightening type normalization constraints of a property

It is **highly** recommended that production deployments have a process for testing custom storm code in a staging environment to help identify any tweaks that may be necessary due to the updated data model.

> [!NOTE]
> Please ensure you have a tested backup available before applying these updates.

<a id="devops-task-low-downtime-updates"></a>

#### Low Downtime Updates

For services that are deployed in a mirror configuration, service upgrades can be performed with minimal downtime.

1.  Update the service mirrors.
2.  Use the Synapse `synapse.tools.service.promote` tool to promote a service as a mirror. This will start any data migrations which need to happen. Cortex data model migrations will be checked and executed as well.
3.  Update the old service leader.

Continuing with our previous example from the [Synapse Deployment Guide](deploymentguide.md#deploymentguide) we would update the mirror `001.cortex` first:

```text
cd /srv/syn/001.cortex
docker compose pull
docker compose down
docker compose up -d
```

Then we would promote the mirror to being a leader. This promotion will also start any data migrations that need to be performed:

```text
cd /srv/syn/001.cortex
docker compose exec 001.cortex python -m synapse.tools.service.promote
```

After the promotion is completed, the previous leader can be updated. Since it is now mirroring `001.cortex`, it will start to replicate any changes from the leader once it comes online, including any data migrations that are being performed:

```text
cd /srv/syn/000.cortex
docker compose pull
docker compose down
docker compose up -d
```

Restarting the old leader ensures that any services previously talking to `aha://cortex...` will automatically reconnect to the new leader.

#### Update Sequencing

> [!NOTE]
> Some of the services mentioned here are part of our commercial offering.

When deploying updates, we suggest deploying updates to the entire ecosystem in the following order:

1.  AHA, Axon, and the JSONStor services:

    This order ensures that the AHA service, Axon, and JSONStor services are all updated first.

2.  Cortex:

    Next, the Cortex should be updated. It may use new or updated APIs from the previous services.

3.  Search and Metrics services:

    The Search and Metrics updates, in turn, may use new or updated APIs from the Cortex.

4.  Optic:

    The Optic service may use new or updated APIs from the previous services. Optic has its own version requirements for communicating with the Cortex and will not work if that version requirement is unmet.

5.  Any remaining Advanced Power-Ups:

    Remaining Advanced Power-Ups would provide new or updated functionality to other services.

6.  Any Rapid Power-Ups:

    Some Rapid Power-Ups may integrate with Advanced Power-Ups to provide additional functionality. Having the Advanced Power-Ups updated ensures that any optional dependencies that the Rapid Power-Ups may have would be met.

#### Updating Rapid Power-Ups

When updating Rapid Power-Ups, the `vertex.packages.install` command can be used to upgrade an individual package to its latest version, and `vertex.packages.list` shows the versions currently available to your deployment.

If you are using the Optic UI for managing Rapid Power-Ups, you can use it to review available upgrades and review their changelogs prior to upgrading. It can also be used to update all available Rapid Power-Ups for you at once.

#### Release Cadence

Vertex does not follow a strict release cadence for Synapse, Advanced Power-Ups, or Rapid Power-Ups. As we develop new functionality and address issues, we will release new versions of Synapse and Power-Ups on an as-needed basis. We recommend that users and organizations adopt an upgrade cycle that works for their operational needs.

<a id="devops-task-logging"></a>

### Configure Logging

Synapse services support controlling log verbosity via the `SYN_LOG_LEVEL` environment variable. The following values may be used: `CRITCAL`, `ERROR`, `WARNING`, `INFO`, and `DEBUG`. For example:

```text
SYN_LOG_LEVEL=INFO
```

By default, Synapse containers will emit JSON structured logging output suitable for ingest and indexing. These structured logs are designed to be easy to ingest into third party log collection platforms. They contain the log message, level, time, and metadata about where the log message came from. The structure contains the following keys:

`service`

:   The full AHA service name is present when the service is registered with AHA. Logs from early in the boot process of a service may not have this field populated.

`message`

:   The log message text.

`logger`

:   Metadata about the logger which created the log message.

`time`

:   Timestamp when the log message was emitted. By default this is an ISO-8601 UTC timestamp with microsecond precision and a `Z` suffix (for example `2026-02-13T10:38:24.545123Z`).

`user` and `username`

:   User information appears at the top level of each log entry when an authenticated user context is active.

`params`

:   Extra log metadata which recorded with the logging call. This includes additional data about the log event, represented in a structured way for inspection.

`error`

:   Exception information is recorded under the `error` key (previously this was `err`). The `error` object contains a `code` (exception class name), `traceback` (list of frames), `mesg` (human-readable message), and an `info` dictionary for `SynErr` subclasses. Chained exceptions are included via `cause` and `context` sub-keys, corresponding to the Python `__cause__` and `__context__` attributes on Exception classes. Exception groups are included via a `group` list.

The following is an example of a the log event for a user executing a Storm query:

```text
{
  "service": "000.cortex.synapse",
  "message": "Executing storm query {[inet:asn=1234]} as [someUsername]",
  "logger": {
    "name": "synapse.storm",
    "func": "_logStormQuery",
    "process": "MainProcess",
    "thread": "MainThread"
  },
  "level": "INFO",
  "time": "2026-02-13T10:38:24.545123Z",
  "user": "e3532bc88fa66afb592e6a1474a98675",
  "username": "someUsername",
  "params": {  # Param
    "mode": "storm",
    "view": "715a5c9ae37e4045795ea3f3cabb44fb",
    "text": "[inet:asn=1234]",
    "hash": "ef94e89eb3bc309a40242876f6c5f296"
  }
}
```

While a human friendly `message` key is present, the `params` captures additional structured data, such as the raw query text and the view that the query was executed in.

The following error example shows an example of a exception raised during the execution of a Storm query. The execption `info` is present, showing the `key=valu` data that was captured; and the query text is also captured in `params` by the this particular error handler. :

```text
{
  "service": "000.cortex.synapse",
  "message": "Error during storm execution for { $lib.raise(Newp, 'ruh roh', key=valu) }",
  "logger": {
    "name": "synapse.lib.view",
    "func": "runStorm",
    "process": "MainProcess",
    "thread": "MainThread"
  },
  "level": "ERROR",
  "time": "2026-02-13T11:24:06.853214Z",
  "user": "e3532bc88fa66afb592e6a1474a98675",
  "username": "someUsername"
  "error": {
    "code": "StormRaise",
    "traceback": [
      ... list of traceback frames ...
      [
        "/home/epiphyte/PycharmProjects/synapse/synapse/lib/stormtypes.py",
        1751,
        "_raise",
        "raise s_exc.StormRaise(**info)"
      ]
    ],
    "info": {
      "key": "valu",
      "errname": "Newp",
      ... additional error information ...
      }
    },
    "mesg": "ruh roh"
  },
  "params": {
    "text": "$lib.raise(Newp, 'ruh roh', key=valu)",
  }
}
```

To disable this structed logging, specify the following environment variable to the `docker` container running the service:

```text
SYN_LOG_STRUCT=false
```

Custom date formatting strings can also be provided by setting the `SYN_LOG_DATEFORMAT` string. This is expected to be a [strftime](https://docs.python.org/3/library/time.html#time.strftime) format string. The following shows an example of setting this value:

```text
SYN_LOG_DATEFORMAT="%d%m%Y %H:%M:%S"
```

produces the following output:

```text
28062021 15:48:01 [INFO] log level set to DEBUG [common.py:setlogging:MainThread:MainProcess]
```

This will also be used to format the `time` key used for structured logging.

Timestamps formatted via `SYN_LOG_DATEFORMAT` are rendered in UTC, consistent with the default timestamp format. Include a `%z` (for example `+0000`) or `%Z` (for example `UTC`) directive in the format string if an explicit timezone indicator is desired. Sub-second precision is available via the `%f` directive (microseconds), for example `SYN_LOG_DATEFORMAT="%Y-%m-%dT%H:%M:%S.%fZ"`.

<a id="devops-task-diskfree"></a>

### Configure Free Space Requirement

To avoid the risk of data corruption due to lack of disk space, Synapse services periodically check the amount of free space available and will switch to read-only mode if they are below a minimum threshold. This threshold can be controlled via the `limit:disk:free` configuration option, and is set to 5% free space by default.

If the available free space goes below the minimum threshold, the service will continue the free space checks and re-enable writes if the available space returns above the threshold.

<a id="devops-task-storage"></a>

### Storage Requirements

A Synapse service's storage directory must meet the following requirements:

- The storage directory must be a local filesystem on a block device attached to exactly one host.
- Network filesystems such as NFS (including AWS EFS), CephFS, and SMB/CIFS are unsupported.
- Writes acknowledged to the host must be durable and must not be reordered. Any write cache between the service and its block device must not acknowledge a write before it is persisted. Configurations to check include Ceph RBD volumes with the RBD client cache enabled, Azure managed disks with `ReadWrite` host caching, and any hypervisor, host, or storage controller write cache that does not honor flush requests.
- The `vm.dirty_expire_centisecs=20` and `vm.dirty_writeback_centisecs=20` settings are required. See [Performance Tuning](devopsguide.md#devops-task-performance) for how to set them.
- Backups and archives may be copied to network storage, but a service's storage directory must not be on it.

> [!IMPORTANT]
> Network filesystems are **unsupported** for a Synapse service's storage directory.

<a id="devops-task-performance"></a>

### Performance Tuning

Performance tuning Synapse services is very similar to performance tuning other database systems like PostgreSQL or MySQL. Recommendations for good performance for other database systems may also apply to Synapse services. Database systems run best when given as much RAM as possible. Under **ideal** circumstances, the amount of RAM exceeds the total database storage size.

Minimizing storage latency is important for a high performance Synapse service. Locating the storage volume on a mechanical hard drive is **strongly** discouraged. Network filesystems are unsupported for service storage; see [Storage Requirements](devopsguide.md#devops-task-storage).

The default settings of most Linux-based operating systems are not set for ideal performance.

Consider setting the following Linux system variables. These can be set via /etc/sysctl.conf, the sysctl utility, or writing to the /proc/sys file system. The `vm.dirty_expire_centisecs` and `vm.dirty_writeback_centisecs` settings are **required** (see [Storage Requirements](devopsguide.md#devops-task-storage)).

`vm.swappiness=10`

:   Reduce preference for kernel to swap out memory-mapped files.

`vm.dirty_expire_centisecs=20`

:   **Required.** Define "old" data to be anything changed more than 200 ms ago.

`vm.dirty_writeback_centisecs=20`

:   **Required.** Accelerate writing "old" data back to disk.

`vm.dirty_background_ratio=2`

:   This is expressed as a percentage of total RAM in the system. After the total amount of dirty memory exceeds this threshold, the kernel will begin writing it to disk in the background. We want this low to maximize storage I/O throughput utilization.

:   This value is appropriate for systems with 128 GiB RAM. For systems with less RAM, this number should be larger, for systems with more, this number may be smaller.

`vm.dirty_ratio=4`

:   This is expressed as a percentage of total RAM in the system. After the total amount of dirty memory exceeds this threshold, all writes will become synchronous, which means the Cortex will "pause" waiting for the write to complete. To avoid large sawtooth-like behavior, this value should be low.

:   This value is appropriate for systems with 128 GiB RAM. For systems with less RAM, this number should be larger, for systems with more, this number may be smaller.

:   This setting is particularly important for systems with lots of writing (e.g. making new nodes), lots of RAM, and relatively slow storage.

<a id="devops-task-onboot-optimize"></a>

### Optimize Databases

As noted in [Generating a Backup](devopsguide.md#devops-task-backup), restoring a service from a backup will result in the service having a defragmented / optimized copy of its databases. An alternative method for optimizing the databases in place is by using the `onboot:optimize` configuration option. Setting `onboot:optimize` to `true` will delay startup to optimize LMDB databases during boot to recover free space and increase performance. Depending on the amount of activity since the last time the databases were optimized, this process may take a significant amount of time. To reduce downtime during this process, deployments with mirrors are encouraged to use a strategy like that described in [Low Downtime Updates](devopsguide.md#devops-task-low-downtime-updates) to first optimize a mirror, then promote that mirror to being the leader and optimizing the old service leader.

After the optimization process is completed, the `onboot:optimize` option can be set back to `false`. It is not necessary to optimize the databases on every boot of a service, but regularly scheduling an optimization pass based on the write activity of the service will help ensure optimal performance.

When an optimization is performed, the service records the time and directory size before and after the optimization. This information is available in the `optimized` key of the dictionary returned by `getCellInfo()` and persists across restarts.

> [!NOTE]
> During the optimization process, the service will make an optimized copy of each LMDB database used by the service which will then be atomically swapped into place of the existing database. As a result, an amount of free space equal to the size of the largest database will be required during the optimization.

> [!NOTE]
> Though not encouraged, it is safe to shutdown a service during the optimization process. Progress on the LMDB database being optimized at the time of shutdown will be lost.

> [!NOTE]
> The optimization process runs before the service has bound its listeners, so healthcheck probes will fail for the entire duration of the optimization. In orchestrated deployments (e.g. Kubernetes), a liveness or readiness probe with too short a failure window can terminate the service mid-optimization. See the Healthchecks guidance in [Example Deployment](devopsguide.md#orch-kubernetes-deployment) for recommended probe settings.

<a id="devops-task-users"></a>

### Managing Users and Roles

#### Adding Users

Managing users and service accounts in the Synapse ecosystem is most easily accomplished using the `moduser` tool executed from **within** the service `docker` container. In this example we add the user `visi` as an admin user to the Cortex by running the following command from **within the Cortex container**:

```text
python -m synapse.tools.service.moduser --add --admin visi
```

If the deployment is using AHA and TLS client certificates and the user will be connecting via the Telepath API using the [storm](userguides/syn_tools_storm.md#syn-tools-storm) CLI tool, will also need to provision a user TLS certificate for them. This can be done using the `synapse.tools.aha.provision.user` command from **within the AHA container**:

```text
python -m synapse.tools.aha.provision.user visi
```

Which will produce output similar to:

```text
one-time use URL: ssl://aha.<yournetwork>:27272/<guid>?certhash=<sha256>
```

> [!NOTE]
> The enrollment URL may only be used once. It should be given to the user using a secure messaging system to prevent an attacker from using it before the user. An unused provisioning or enrollment URL expires 24 hours after it is created; set the AHA `provision:ttl` configuration option to change that duration in seconds.

Once the one-time enrollment URL has been passed along to the user, the **user must run an enrollment command** to configure their environment to use the AHA server and generate a user certificate from the host they will be using to run the Storm CLI:

```text
python -m synapse.tools.aha.enroll ssl://aha.<yournetwork>:27272/<guid>?certhash=<sha256>
```

Once they are enrolled, the user can connect using the Telepath URL `aha://cortex.<yournetwork>`:

```text
python -m synapse.tools.storm aha://cortex.<yournetwork>
```

<a id="devops-task-users-password"></a>

#### Managing Password Policies

Services can be configured with password policies. These can be used to define the complexity of a password, the number of allowed login attempts, and the number of previous passwords to check against. This is configured by setting the `auth:passwd:policy` configuration value for the service, with the desired policy settings. The policy object accepts the following keys:

`attempts`

:   Maximum number of incorrect attempts before locking user account. This is an integer value.

`previous`

:   Number of previous passwords to disallow. This is an integer value.

`complexity`

:   The complexity key must be set to an object. It can have the following keys:

    `length`

    :   Minimum password character length. This is an integer value with a minimum value of 1.

    `sequences`

    :   Maximum sequence length in a password. Sequences can be letters or numbers, forward or reverse. This is an integer value with a minimum value of 2.

    `upper:count`

    :   The minimum number of uppercase characters required in password. This is an integer value.

    `upper:valid`

    :   All valid uppercase characters. This defaults to a string of uppercase ASCII characters. This can be set to a null value to disable any checking of the uppercase characters rules.

    `lower:count`

    :   The minimum number of lowercase characters required in password. This is an integer value.

    `lower:valid`

    :   All valid lowercase characters. This defaults to a string of lowercase ASCII characters. This can be set to a null value to disable any checking of the lowercase character rules.

    `special:count`

    :   The minimum number of special characters required in password. This is an integer value.

    `special:valid`

    :   All valid special characters. This defaults to a string of ASCII punctuation characters. This can be set to a null value to disable any checking of the special characters rules.

    `number:count`

    :   The minimum number of digit characters required in password. This is an integer value.

    `number:valid`

    :   All valid digit characters. This defaults to a string of ASCII number characters. This can be set to a null value to disable any checking of the number character rules.

The following example shows setting a password policy on the Cortex with the following policy:

- Maximum of three failed password login attempts before locking.

- Keep the previous two passwords to prevent password reuse.

- Complexity rules:

  - Require at least 12 total characters.
  - Disallow sequences of more than 3 characters in a row.
  - Require at least two uppercase characters.
  - Require at least two lowercase characters.
  - Specify a custom set of lowercase characters to check against (ASCII & some unicode characters).
  - Require at least two special characters.
  - Require at least two numbers.

The following Compose file shows using the policy:

```yaml
services:
  000.cortex:
    user: "999"
    image: hub.vertex.link/synapse-cortex:v3.x.x
    network_mode: host
    restart: unless-stopped
    volumes:
        - ./storage:/vertex/storage
    environment:
        SYN_CORTEX_AUTH_PASSWD_POLICY: '{"complexity": {"length": 12, "sequences": 3, "upper:count": 2, "lower:count": 2, "lower:valid": "abcdefghijklmnopqrstuvwxyz", "special:count": 2, "number:count": 2}, "attempts": 3, "previous": 2}'
```

Attempting to set a user password which fails to meet the complexity requirements would produce an error:

```stormdoc
storm> auth.user.mod lowuser --passwd hehe
ERROR: Cannot change password due to the following policy violations:
  - Password must be at least 12 characters.
  - Password must contain at least 2 uppercase characters, 0 found.
  - Password must contain at least 2 special characters, 0 found.
  - Password must contain at least 2 digit characters, 0 found.
complete. 0 nodes in 0.146 sec (0/sec).
```

<a id="devops-task-aha-revoke"></a>

### AHA Certificate Revocation

If a TLS certificate issued by AHA is compromised or no longer trusted, an AHA admin may revoke it. Services registered with AHA refuse Telepath links which use a revoked certificate, and close any existing incoming or outgoing links which use it. A client whose link is closed is refused when it reconnects. Each service checks its own stored revocations when a link is made.

A service checks the client certificates presented to it, and the server certificates presented to it when it connects to:

- AHA, including the AHA lookups for `aha://` URLs.
- Its leader when it is a mirror, and the services it connects to during a promotion, handoff, or demotion.
- The Axon, JsonStor, or Cortex it uses.
- The Storm services, layer push or pull URLs, `$lib.telepath.open()` URLs, and cron job affinity services of a Cortex.
- The services which AHA connects to, and the AHA it follows or registers with.

A certificate is identified by the lowercase hex SHA256 hash of its DER bytes. This is the `openssl` SHA256 fingerprint with the colons removed and lowercased:

```text
openssl x509 -in visi@<yournetwork>.crt -noout -fingerprint -sha256 | cut -d= -f2 | tr -d : | tr A-F a-f
```

A certificate may be revoked using the [aha.revoke](userguides/syn_tools_aha_revoke.md#syn-tools-aha_revoke) tool from **within the AHA container**, either by its hash or by giving `--cert` the path to a PEM or DER certificate file to compute the hash from. The `--reason` option records why it was revoked, in at most 1024 characters, and `--list` prints the revoked certificates:

```text
python -m synapse.tools.aha.revoke --reason "key compromise" <sha256>
python -m synapse.tools.aha.revoke --cert /path/to/visi@<yournetwork>.crt
python -m synapse.tools.aha.revoke --list
```

A certificate may also be revoked using the AHA `revokeAhaCert()` Telepath API, or the [/api/v3/aha/certs/revoke](httpapi.md#apiv3ahacertsrevoke) HTTP API. The revoked certificates may be listed using the [/api/v3/aha/certs/revoked](httpapi.md#apiv3ahacertsrevoked) HTTP API, or on any service using the `getRevokedCerts()` Telepath API. All of these APIs require an admin user.

AHA records each revocation in its Nexus log, so it is replicated to AHA mirrors, and sends it to every service registered with AHA. Each service persists the revocations it receives, so they still apply when AHA is unreachable, and a service which was offline receives any revocations it missed when it reconnects to AHA.

AHA chains the revocation messages it sends by hash, and each service stores the messages it has received. When a service reconnects, it gives AHA the hash of the last message it received and AHA sends the messages after it. If AHA was restored from an older backup and does not have that message, the service steps back through its stored messages until it finds one which AHA has, and receives the revocations AHA made after it. An AHA mirror which does not have the message first catches up with its leader, so the service only steps back when the leader does not have it. Revocations which the restored AHA does not have remain in effect on the services which received them, but are not sent to other services, so the service logs a warning for each one and they should be revoked again on AHA.

> [!WARNING]
> Revocation is permanent. A revoked certificate cannot be restored, so a replacement certificate must be provisioned for the user or service.

### Deployment Options

The following are some additional deployment options not covered in the [Synapse Deployment Guide](deploymentguide.md#deploymentguide).

> [!NOTE]
> These examples assume the reader has reviewed and understood the Synapse Deployment Guide.

#### Telepath Listening Port

If you need to deploy a service with Telepath listening on a specific port, set the `telepath:port` config option. This overrides the port AHA would otherwise assign during provisioning while inheriting the provisioned hostname and CA. This example deploys an Axon with its Telepath listener on port 30001.

Create the container directory:

```text
mkdir -p /srv/syn/001.axon/storage
chown -R 999 /srv/syn/001.axon/storage
```

Create the `/srv/syn/001.axon/docker-compose.yaml` file with contents:

```yaml
services:
  001.axon:
    user: "999"
    image: hub.vertex.link/synapse-axon:v3.x.x
    network_mode: host
    restart: unless-stopped
    volumes:
        - ./storage:/vertex/storage
    environment:
        # disable HTTPS API for now to prevent port collisions
        - SYN_AXON_HTTPS_PORT=null
        - SYN_AXON_TELEPATH_PORT=30001
        - SYN_PROVISION_SECRET=<shared-secret>
```

After starting the service, the Axon will bind its Telepath listening port to 30001. This can be confirmed in the `dmon listening` line of the service startup logs.

#### HTTPS Listening Port

If you need to deploy a service with its HTTPS API listening on a specific port, set the `https:port` config option. This example deploys a Cortex with its HTTPS listener on port 8443.

Create the container directory:

```text
mkdir -p /srv/syn/002.cortex/storage
chown -R 999 /srv/syn/002.cortex/storage
```

Create the `/srv/syn/002.cortex/docker-compose.yaml` file with contents:

```yaml
services:
  002.cortex:
    user: "999"
    image: hub.vertex.link/synapse-cortex:v3.x.x
    network_mode: host
    restart: unless-stopped
    volumes:
        - ./storage:/vertex/storage
    environment:
        - SYN_CORTEX_HTTPS_PORT=8443
        - SYN_PROVISION_SECRET=<shared-secret>
```

After starting the service, the Cortex will bind its HTTPS listening port to 8443.

<a id="devops-task-nexustrim"></a>

### Trimming the Nexus Log

The Nexus log can be trimmed to reduce the storage size of any Synapse Service that has Nexus logging enabled. This is commonly done before taking backups to reduce to their size.

For a Cortex **without** any mirrors, this is best accomplished in Storm via the following query:

```storm
$lib.cell.trimNexsLog()
```

The Storm API call will rotate the Nexus log and then delete the older entries.

If the Cortex is mirrored, a list of Telepath URLs of all mirrors must be provided. This ensures that all mirrors have rotated their Nexus logs before the cull operation is executed.

> [!WARNING]
> If this list is omitted, or incorrect, the mirrors may become de-synchronized which will require a re-deployment from a backup of the upstream.

The Telepath URLs can be provided to the Storm API as follows:

```storm
$mirrors = ("aha://001.cortex...", "aha://002.cortex...")
$lib.cell.trimNexsLog(consumers=$mirrors)
```

<a id="devops-deprecation-warnings"></a>

### Viewing Deprecation Warnings

When functionality in Synapse is deprecated, it is marked with a library function to note that it is deprecated. When the deprecated functionality is invoked, it will log a warning message that the deprecated function has been utilized.

For example, if a HTTP caller uses the `api/v3/example` API, it would log the following message:

```text
2025-11-18 10:31:33,100 [WARNING] "HTTP API /api/v3/example" is deprecated in 3.x and will be removed in 4.0.0 [common.py:deprecated:MainThread:MainProcess]
```

Instances of these messages would indicate that there is a process or user that is utilizing this deprecated functionality. This may require updating Synapse components ( such as Rapid Power-Ups ) or working with users to remove the usage of deprecated functionality.

These logs are cached so that they should generally only log once per the lifetime of a given process.

### Entrypoint Hooking

Synapse service containers provide two ways that users can modify the container startup process, in order to execute their own scripts or commands.

The first way to modify the startup process is using a script that executes before services start. This can be configured by mapping in a file at `/vertex/boothooks/preboot.sh` and making sure it is marked as an executable. If this file is present, the script will be executed prior to booting the service. If this does not return `0`, the container will fail to start up.

One example for using this hook is to use `certbot` to create HTTPS certificates for a Synapse service. This example assumes the Cortex is running as root, so that certbot can bind port 80 to perform the `http-01` challenge. Non-root deployments may require additional port mapping for a given deployment.

Create a boothooks directory:

```text
mkdir -p /srv/syn/000.cortex/bookhooks
```

Copy the following script to `/srv/syn/cortex/bookhooks/preboot.sh` and use `chmod` to mark it as an executable file:

```bash
#!/bin/bash

# Certbot preboot example
# Author: william.gibb@vertex.link

# This script is an example of using Let's Encrypt certbot tool to generate
# an HTTPS certificate for a Synapse service.
#
# This creates and stores a Python venv in the
# /vertex/storage/preboot/letsencrypt/venv directory, so the certbot
# tool is installed once in a separate python environment, and cached in
# a mapped volume.
#
# Once the venv is setup, certbot is used to create and potentially renew
# an HTTPS certificate. This certificate and private key are then copied to
# the locations in /vertex/storage where Synapse services assume they will
# find the HTTPS keys.
#
# certbot does use a random backoff timer when performing a renewal. There may
# be a random delay when starting a service when the certificate needs to be
# renewed.
#
# Required Environment variables:
#
# CERTBOT_HOSTNAME - the hostname that certbot will generate a certificate for.
# CERTBOT_EMAIL - the email address used with certbot.
#
# Optional Environment variables:
#
# CERTBOT_ARGS - additional args passed to the "certbot certonly" and
#   "certbot renew" commands.
#

# set -x # echo commands
set -e # exit on nonzero

BASEDIR=/vertex/preboot
DSTKEY=/vertex/storage/sslkey.pem
DSTCRT=/vertex/storage/sslcert.pem

if [ -z ${CERTBOT_HOSTNAME} ]; then
    echo "CERTBOT_HOSTNAME env var is unset"
    exit 1
fi

if [ -z ${CERTBOT_EMAIL} ]; then
    echo "CERTBOT_EMAIL env var is unset"
    exit 1
fi

LEDIR=$BASEDIR/letsencrypt

CONFDIR=$LEDIR/conf
LOGSDIR=$LEDIR/logs
WORKDIR=$LEDIR/work
VENV=$LEDIR/venv

mkdir -p $LOGSDIR
mkdir -p $CONFDIR
mkdir -p $WORKDIR

CERTBOT_DIR_ARGS=" --work-dir ${WORKDIR} --logs-dir=${LOGSDIR} --config-dir=${CONFDIR} "

KEYFILE="${CONFDIR}/live/${CERTBOT_HOSTNAME}/privkey.pem"
CERTFILE="${CONFDIR}/live/${CERTBOT_HOSTNAME}/fullchain.pem"

# Create a python venv, activate it, and install certbot and supporting tools.
if [ ! -d $VENV ]; then
    echo "Creating venv and installing certbot"
    python3 -m venv --without-pip --copies $VENV

    . $VENV/bin/activate

    python3 -c "import urllib.request as ur; ur.urlretrieve('https://bootstrap.pypa.io/get-pip.py', '/tmp/get-pip.py')"
    python3 /tmp/get-pip.py  # installs pip, wheel, setuptools
    python3 -m pip install --no-cache-dir "certbot==2.6.0"

else

    echo "Activating venv"
    . $VENV/bin/activate

fi

if [ ! -f ${KEYFILE} ]; then

    certbot -n ${CERTBOT_DIR_ARGS} certonly --agree-tos --email ${CERTBOT_EMAIL} --standalone -d ${CERTBOT_HOSTNAME} ${CERTBOT_ARGS:-}

    if [ $? -ne 0 ]; then
        echo "Error running certbot"
        exit 1
    fi

fi

certbot -n ${CERTBOT_DIR_ARGS} renew --standalone ${CERTBOT_ARGS:-}

if [ $? -ne 0 ]; then
    echo "Error checking certificate renewal"
    exit 1
fi

echo "Copying certificates"

cp ${KEYFILE} ${DSTKEY}
cp ${CERTFILE} ${DSTCRT}

echo "Done setting up HTTPS certificates"
```

That directory will be mounted at `/vertex/boothooks`. The following Compose file shows mounting that directory into the container and setting environment variables for the script to use:

```yaml
services:
  000.cortex:
    image: hub.vertex.link/synapse-cortex:v3.x.x
    network_mode: host
    restart: unless-stopped
    volumes:
        - ./storage:/vertex/storage
        - ./boothooks:/vertex/boothooks
    environment:
        SYN_LOG_LEVEL: "DEBUG"
        SYN_CORTEX_STORM_LOG: "true"
        SYN_PROVISION_SECRET: "<shared-secret>"
        CERTBOT_HOSTNAME: "cortex.acme.corp"
        CERTBOT_EMAIL: "user@acme.corp"
```

When started, the container will attempt to run the script before starting the Cortex service.

The second way to modify a container startup process is running a script concurrently to the service. This can be set by mapping in a file at `/vertex/boothooks/concurrent.sh`, also as an executable file. If this file is present, the script is executed as a backgrounded task prior to starting up the Synapse service. This script would be stopped when the container is stopped.

> [!NOTE]
> If a volume is mapped into `/vertex/boothooks/` it will not be included in any backups made by a Synapse service using the backup APIs. Making backups of any data persisted in these locations is the responsibility of the operator configuring the container.

### Configure Custom CA Certificates for HTTP Requests

The Cortex and Axon can be configured to use additional CA certificates when making HTTP requests via Storm. To do this, you need to provide the certificates (in PEM format only) to the Cortex in a directory on disk, and then configure the Cortex to look up that directory via the `tls:ca:dir` configuration option.

The following Compose file shows an example using this option with the Cortex.

```yaml
services:
  000.cortex:
    user: "999"
    image: hub.vertex.link/synapse-cortex:v3.x.x
    network_mode: host
    restart: unless-stopped
    volumes:
        - ./storage:/vertex/storage
        - ./tls-ca-certs:/vertex/tls-ca-certs
    environment:
        SYN_CORTEX_TLS_CA_DIR: /vertex/tls-ca-certs
```

> [!NOTE]
> CA certificates provided via the `tls:ca:dir` configuration option MUST include the full chain of certificates all the way up to the root. Providing only partial CA chains may result in verification failures.
>
> This chain should start with the specific certificate for the principal who "is" the client or server, and then the certificate for the issuer of that certificate, and then the certificate for the issuer of that certificate, and so on up the chain until you get to a certificate which is self-signed, that is, a certificate which has the same subject and issuer, sometimes called a root certificate.

#### Configure Custom CA Certificates with Kubernetes

To configure custom CA certificates with kubernetes, do the following:

1.  Create a config map from your CA certificate files.

    The example has a pre-created root CA and an intermediate CA certificate in PEM format:

    ```text
    $ ls -l ./cas
    total 8
    -rw-rw-r-- 1 user user 1708 Feb 14 19:19 intermediate.crt
    -rw-rw-r-- 1 user user 1696 Feb 14 19:19 root.crt

    $ kubectl create configmap tls-ca-certs --from-file ./cas
    configmap/tls-ca-certs created

    $ kubectl describe configmap tls-ca-certs
    Name:         tls-ca-certs
    Namespace:    default
    Labels:       <none>
    Annotations:  <none>
    ```

    Example Data:

    ```text
    intermediate.crt:

    -----BEGIN CERTIFICATE-----
    MIIEwTCCAqmgAwIBAgIRALMB8pwt2Ivp29Ij5DqnPfYwDQYJKoZIhvcNAQELBQAw
    <snip certificate body ...>
    5haPeH+7M+DxEhwanIcfBXNY/7Xn
    -----END CERTIFICATE-----

    root.crt:

    -----BEGIN CERTIFICATE-----
    MIIEuDCCAqCgAwIBAgIQY7KrFPXtwpWTYfCA2pktSjANBgkqhkiG9w0BAQsFADAP
    <snip certificate body ...>
    i03ynl21g6erwz0c
    -----END CERTIFICATE-----
    ```

2.  Add the `volume`, `volumeMount`, and `environment` variables to the Cortex. You may need to specify permissions on your certificates as needed, as long as they are readable by your Cortex user, that is fine.

    Example volume:

    ```text
    - name: tls-ca-certs
      configMap:
        name: tls-ca-certs
    ```

    Example volumeMount:

    ```text
    - mountPath: /vertex/tls-ca-certs
      name: tls-ca-certs
    ```

    Example environment variable:

    ```text
    - name: SYN_CORTEX_TLS_CA_DIR
      value: "/vertex/tls-ca-certs/"
    ```

3.  Verify the TLS certificates were loaded by making an HTTPS request in Storm.

    ```storm
    $lib.print($lib.inet.http.get(<URL TO SERVER WITH CUSTOM CERTIFICATES>))
    ```

    On success, you should see an `inet:http:resp` with code 200 and reason OK:

    ```stormdoc
    inet:http:resp: {'code': 200, 'reason': 'OK', 'headers': ... }
    ```

    If the TLS CA certificates are not being loaded properly, a response similar to the following will be seen:

    ```stormdoc
    inet:http:resp: {'code': -1, 'reason': "Exception occurred during request: ClientConnectorCertificateError ...", ...}
    ```

In this example, the volume with the configmap contains symlinks which are treated as directories. When the SSLContext is created with those additional files, Synapse attempts to load the directory, will fail and then log an exception. This does not stop the SSLContext from being created with the additonal CA files.

> [!NOTE]
> For the Axon, the wget and wput API functionality can also be configured to use a TLS directory for loading additional certificates. The configuration is similar to the Cortex, but uses the `SYN_AXON_TLS_CA_DIR` environment variable.

### Outbound HTTP User-Agent

Every Synapse service sends a default `User-Agent` header on the outbound HTTP(S) requests it
makes -- Storm's `$lib.inet.http` APIs, `$lib.axon.wget`/`$lib.axon.wput`, JWKS and OAuth token
fetches, and backup-restore-from-URL downloads. The default identifies the service and its
version, for example `Synapse-Cortex/3.1.0 (Synapse/3.1.0; https://vertex.link)`.

A `User-Agent` supplied by the caller always takes precedence over the default, regardless of
casing (`User-Agent`, `user-agent`, etc. are all recognized). This matters in particular for
`$lib.axon.wget` and `$lib.axon.wput`: when Storm supplies no `User-Agent`, the request sent to
the Axon carries the *Cortex's* default rather than the Axon's, so a Storm-initiated fetch has
one consistent origin identity regardless of which service actually sends the request. A caller-set
`User-Agent` persists across that hop unchanged.

### Axon Blob Export and Import

For situations where an organization needs to synchronize Axon blobs between two Axons that do not connect directly to each other, due to network segmentation as an example, there are command line tools available to export blobs from a source Axon and then import those blobs into a different Axon. For Axons that can communicate directly, the `synapse.tools.axon.copy` tool should be used for live synchronization.

- `synapse.tools.axon.dump`: Export blobs from a specified Axon into one or more tar.gz archive files.
- `synapse.tools.axon.load`: Import blobs from one or more tar.gz archive files into a specified Axon.

In these situations, an export is created using `synapse.tools.axon.dump`. The output of this tool is one or more tar.gz archive files that can then be manually copied over to the destination Axon environment. Once the files have been copied, the `synapse.tools.axon.load` tool can be used to import them into the destination Axon.

> [!NOTE]
> The `synapse.tools.axon.dump` export tool creates a state tracking YAML file for recording the next expected offset from the Axon that was exported. The state tracking file allows the export tool to create incremental exports from the time of the last execution without requiring the offset to be separately tracked. By default, the state tracking file is saved in the output directory with name `<celliden>.yaml`.

#### Export blobs from an Axon

Exporting blobs from an Axon can be done with the `synapse.tools.axon.dump` command:

```text
python -m synapse.tools.axon.dump --url <axonurl> <outputdir>
```

When running the export tool from within the Axon container, the `--url` option does not need to be provided as it will default to the local service.

#### Import blobs into an Axon

Importing blobs into an Axon can be done with the `synapse.tools.axon.load` command:

```text
python -m synapse.tools.axon.load <axonurl> <archive1.tar.gz> [<archive2.tar.gz> ...]
```

The import tool will automatically process the provided tar.gz archive files, so there is no need to import them one at a time or specify them in a particular order.

### Copying node edits between Cortexes

For situations where an organization may want to synchronize node edits between two unconnected (no direct network connection) Cortexes, there are command line tools available to export nodes edits from a layer on the source Cortex and then import those same edits into a layer on a different Cortex.

- `synapse.tools.cortex.layer.dump`: Export node edits from a specified layer on a Cortex.
- `synapse.tools.cortex.layer.load`: Import node edits to a specified layer on a Cortex.

In these situations, an export would be created using `synapse.tools.cortex.layer.dump`. The output of this tool is one or more export files that can then be manually copied over to the destination Cortex environment. Once the files have been copied, the `synapse.tools.cortex.layer.load` tool can be used to import them into the destination Cortex.

> [!NOTE]
> The `synapse.tools.cortex.layer.dump` export tool creates a state tracking YAML file for recording the next expected offset from the layer that was exported. The state tracking files allows the export tool to create incremental exports from the time of the last execution without requiring the offset to be separately tracked.
>
> The filename for the state tracking file is automatically saved in the output directory and follows the name `<celliden>.<layriden>.yaml` but an alternate path can be specified using the `--statefile` command line option.

#### Export node edits from a Cortex

Exporting node edits from a layer can be done with the `synapse.tools.cortex.layer.dump` command:

```text
python -m synapse.tools.cortex.layer.dump --url <cortexurl> <layriden> <outdir>
```

When running the export tool from within the Cortex container, the `--url` option does not need to be provided as it will default to the local service.

#### Import node edits into a Cortex

Importing node edits into a layer can be done with the `synapse.tools.cortex.layer.load` command:

```text
python -m synapse.tools.cortex.layer.load <layriden> <nodeedits file(s)...>
```

The import tool will automatically order the node edit files based on starting offset so there is no need to import them one at a time or specify them in a particular order.

## Synapse Services

<a id="devops-svc-ahacell"></a>

### AHA

The AHA service provides service discovery, provisioning, graceful mirror promotion, and certificate authority services to the other Synapse services. For a step-by-step guide to deploying an AHA instance, see the [Synapse Deployment Guide](deploymentguide.md#deploymentguide). We will use `<yournetwork>` to specify locations where the value should be replaced with your chosen AHA network name.

Docker Image: `hub.vertex.link/synapse-aha:v3.x.x`

**Configuration**

A typical AHA deployment requires some initial configuration options. At a minimum, you must specify the following, where `<yourdnsname>` is a DNS name which resolves to the AHA service from every service which will use it:

```text
aha:network: <yournetwork>
dns:name: <yourdnsname>
```

AHA generates a host certificate for the `dns:name` and listens using it, so no `dmon:listen` is required. The AHA service also names itself automatically within its own network, so `aha:name` is not required either.

AHA listens for provisioning requests on port 27272 by default. To bind that listener differently, specify it explicitly:

```text
provision:listen: ssl://0.0.0.0:27272?hostname=<yourdnsname>
```

> [!NOTE]
> The network connection from a Synapse service to the AHA service must NOT be passing through a Network Adress Translation (NAT) device.

For the full list supported options, see the [AHA Configuration Options](devopsguide.md#autodoc-conf-aha).

**Using AHA with Custom Client Code**

Loading the known AHA resolvers for use with custom python clients can be easily accomplished using the `withTeleEnv()` context manager:

```text
import sys
import asyncio

import synapse.telepath as s_telepath

async def main(argv):

    # This context manager loads telepath.yaml
    async with s_telepath.withTeleEnv():

        async with await s_telepath.openurl(argv[0]) as proxy:

            # call service provided telepath APIs

            info = await proxy.getCellInfo()
            print(repr(info))

    return 0

sys.exit(asyncio.run(main(sys.argv[1:]))))
```

<a id="devops-svc-axon"></a>

### Axon

> [!NOTE]
> If you are a Synapse Enterprise customer you should consider deploying the [Synapse-Enterprise-Axon](/docs/synapse-enterprise/latest/deploymentguide.md#deploy-axon-service).

The Axon service provides binary / blob storage inside of the Synapse ecosystem. Binary objects are indexed based on the SHA-256 hash so that storage of the same set of bytes is not duplicated. The Axon exposes a set of Telepath / HTTP APIs that can be used to upload, download, and check for the existence of a binary blob. For a step-by-step guide to deploying an Axon, see the [Synapse Deployment Guide](deploymentguide.md#deploymentguide).

Docker Image: `hub.vertex.link/synapse-axon:v3.x.x`

> [!NOTE]
> For ease of use in simple deployments, the Cortex contains an embedded Axon instance. For production deployments it is **highly** recommended that you install it as a separated service to help distribute load and allow direct access by other Advanced Power-Ups.

**Configuration**

A typical Axon deployment does not require any additional configuration. For the full list supported options, see the [Axon Configuration Options](devopsguide.md#autodoc-conf-axon).

**Permissions**

*axon*

:   Controls access to all `axon.*` permissions.

*axon.get*

:   Controls access to retrieve a binary blob from the Axon based on the SHA256 hash.

*axon.has*

:   Controls access to check if bytes are present and return sizes based on the SHA256 hash.

*axon.upload*

:   Controls access to upload a binary blob to the Axon.

*axon.wput*

:   Controls access to push a binary blob from the Axon to a URL.

For example, to allow the user `visi` to upload, download, and confirm files you would execute the following command from **inside the Axon container**:

```text
python -m synapse.tools.service.moduser --add visi --allow axon
```

<a id="devops-svc-jsonstorcell"></a>

### JSONStor

The JSONStor is a utility service that provides a mechanism for storing and retrieving arbitrary JSON objects using a hierarchical naming system. It is commonly used to store user preferences, cache API query responses, and hold data that is not part of the [Data Model](userguides/data_model.md#userguide_datamodel). For an example of deploying a JSONStor, see the [Synapse Deployment Guide](deploymentguide.md#deploymentguide).

Docker Image: `hub.vertex.link/synapse-jsonstor:v3.x.x`

> [!NOTE]
> For ease of use in simple deployments, the Cortex contains an embedded JSONStor instance. For production deployments it is **highly** recommended that you install it as a separated service to help distribute load and allow direct access by other Advanced Power-Ups.

**Configuration**

A typical JSONStor deployment does not require any additional configuration. For the full list supported options, see the [JSONStor Configuration Options](devopsguide.md#autodoc-conf-jsonstor).

<a id="devops-svc-cortex"></a>

### Cortex

A Cortex is the [hypergraph](https://en.wikipedia.org/wiki/Hypergraph) database and main component of the Synapse service architecture. The Cortex is also where the Storm query language runtimes and execute where all automation and enrichment occurs. For a step-by-step guide to deploying a Cortex, see the [Synapse Deployment Guide](deploymentguide.md#deploymentguide).

Docker Image: `hub.vertex.link/synapse-cortex:v3.x.x`

**Configuration**

Many of the configurations and permissions managed within the Cortex are the responsibility of the global admin rather than the devops team. See the [Synapse Admin Guide](adminguide.md#adminguide) for details on global admin tasks and details.

The Cortex can be configured to log Storm queries executed by users. This is done by setting the `storm:log` and `storm:log:level` configuration options. The `storm:log:level` option may be one of `DEBUG`, `INFO` , `WARNING`, `ERROR`, `CRITICAL` This allows an organization to set what log level their Storm queries are logged at.

When enabled, the log message contains the query text and username:

```text
2021-06-28 16:17:55,775 [INFO] Executing storm query {inet:ip=1.2.3.4} as [root] [cortex.py:_logStormQuery:MainThread:MainProcess]
```

When structured logging is also enabled for a Cortex, the query text, username, and user iden are included as individual fields in the logged message as well:

```json
{
  "message": "Executing storm query {inet:ip=1.2.3.4} as [root]",
  "logger": {
    "name": "synapse.storm",
    "process": "MainProcess",
    "filename": "cortex.py",
    "func": "_logStormQuery"
  },
  "level": "INFO",
  "time": "2021-06-28 16:18:47,232",
  "text": "inet:ip=1.2.3.4",
  "username": "root",
  "user": "3189065f95d3ab0a6904e604260c0be2"
}
```

This logging does interplay with the underlying log configuration ( [Configure Logging](devopsguide.md#devops-task-logging) ). The `storm:log:level` value must be greater than or equal to the `SYN_LOG_LEVEL`, otherwise the Storm log will not be emitted.

For the full list supported options, see the [Cortex Configuration Options](devopsguide.md#autodoc-conf-cortex).

<a id="devops-svc-cortex-ext-http"></a>

#### Extended HTTP API

The Cortex can be configured ( via Storm ) to service custom HTTP API endpoints. These user defined endpoints execute Storm code in order to generate responses. This allows creating custom HTTP API responses or URL paths which may meet custom needs.

These endpoints have a base URL of `/api/ext/`. Additional path components in a request are used to resolve which API definition is used to handle the response.

The Storm queries which implement these endpoints will have a `$request` object ( see [`http:api:request`](stormtypes_prims.md#stormprims-http-api-request-f527) ) added to them. This object is used to send custom data back to the caller. This object contains helpers to access the request data, as well as functions to send data back to the caller.

> [!NOTE]
> Several examples show [curl](https://curl.se/) and [jq](https://github.com/jqlang/jq) being used to access endpoints or process data. These tools are not required in order to interact with the Extended HTTP API.

##### A Simple Example

The following simple example shows adding an API endpoint and setting the `GET` method on it that just returns a simple message embedded in a dictionary:

```storm
$api = $lib.cortex.httpapi.add('demo/path00')
$api.methods.get = ${
    $mesg=`Hello! I am a request made to {$request.path}`
    $headers = ({"Some": "Value"})
    $body = ({"mesg": $mesg})
    $request.reply(200, headers=$headers, body=$body)
 }
```

When accessing that HTTP API endpoint on the Cortex, the response data has the status code, custom headers, and custom body in the reponse:

```text
$ curl -D - -sku "root:root" "https://127.0.0.1:4443/api/ext/demo/path00"
HTTP/1.1 200 OK
Content-Type: application/json; charset=utf8"
Date: Tue, 17 Oct 2023 16:21:32 GMT
Some: value
Content-Length: 53

{"mesg": "Hello! I am a request made to demo/path00"}
```

The `$request.reply()` method automatically will convert primitive objects into a JSON response, enabling rapid development of JSON based API endpoints.

##### Accessing Request Data

The `$request` object has information available about the request itself. The following API example shows access to all of that request data, and echoes it back to the caller:

```storm
$api = $lib.cortex.httpapi.add('demo/([a-z0-9]*)')
$api.methods.post = ${
    $body = ({
        "method": $request.method,        // The HTTP method
        "headers": $request.headers,      // Any request headers
        "params": $request.params,        // Any requets parameters
        "uri": $request.uri,              // The full URI requested
        "path": $request.path,            // The path component after /api/ext/
        "args": $request.args,            // Any capture groups matched from the path.
        "client": $request.client,        // Requester client IP
        "iden": $request.api.iden,        // The iden of the HTTP API handling the request
        "nbyts": $lib.len($request.body), // The raw body is available as bytes
    })
    try {
        $body.json = $request.json        // Synapse will lazily load the request body as json upon access
    } catch StormRuntimeError as err {    // But it may not be json!
        $body.json = 'err'
    }
    $headers = ({'Echo': 'hehe!'})
    $request.reply(200, headers=$headers, body=$body)
}
```

Accessing that endpoint shows that request information is echoed back to the caller:

```text
$ curl -sku "root:secret" -XPOST -d '{"some":["json", "items"]}' "https://127.0.0.1:4443/api/ext/demo/ohmy?hehe=haha" | jq
{
  "method": "POST",
  "headers": {
    "host": "127.0.0.1:4443",
    "authorization": "Basic cm9vdDpzZWNyZXQ=",
    "user-agent": "curl/7.81.0",
    "accept": "*/*",
    "content-length": "26",
    "content-type": "application/x-www-form-urlencoded"
  },
  "params": {
    "hehe": "haha"
  },
  "uri": "/api/ext/demo/ohmy?hehe=haha",
  "path": "demo/ohmy",
  "args": [
    "ohmy"
  ],
  "client": "127.0.0.1",
  "iden": "50cf80d0e332a31608331490cd453103",
  "nbyts": 26,
  "json": {
    "some": [
      "json",
      "items"
    ]
  }
}
```

The `$request.headers` are accessed in a case-insensitive manner. `$request.parameters` are case sensitive. The following example shows that:

```storm
$api = $lib.cortex.httpapi.get(50cf80d0e332a31608331490cd453103)
$api.methods.get = ${
    $body=({
        "ua":   $request.headers."UseR-AGent",  // case insensitive match on the User-Agent string
        "hehe": $request.params.hehe,
        "HEHE": $request.params.HEHE,
    })
    $request.reply(200, body=$body)
}
```

The output of that endpoint:

```text
$ curl -s -k -u "root:secret" "https://127.0.0.1:4443/api/ext/demo/casemath?hehe=haha&HEHE=uppercase"  | jq
{
  "ua": "curl/7.81.0",
  "hehe": "haha",
  "HEHE": "uppercase"
}
```

> [!NOTE]
> Request headers and parameters are flattened into a single key / value mapping. Duplicate request headers or parameters are not exposed in the `$request` object.

##### Managing HTTP APIs

When creating an Extended HTTP API, the request path must be provided. This path component is matched against any path components after `/api/ext/*` when determining which API endpoint will service the request. The API endpoints are matched in order, comparing their `path` against the requested path using a case sensitive [fullmatch](https://docs.python.org/3/library/re.html#re.fullmatch) regular expression comparison. Newly created API endpoints are added to the end of the list for matching. It is best for these endpoints to be ordered from most specific to least specific.

To list the registered APIs, their order, and path information, use the `cortex.httpapi.list` command:

```stormdoc
storm> cortex.httpapi.list
 order | iden                             | owner                | auth  | runas  | path
=======|==================================|======================|=======|========|======
0      | 50cf80d0e332a31608331490cd453103 | root                 | true  | owner  | demo/([a-z0-9]*)
1      | 586311d3a7a26d6138bdc07169e4cde5 | root                 | true  | owner  | demo/path00
2      | 1896bda5dbd97615ee553059079620ba | root                 | true  | owner  | demo/path01
3      | daaf33e23b16540acdc872fee2de1b61 | root                 | true  | owner  | something/Else
```

In this example, there are four items listed. The `path` of the first item will match the paths for the second and third items. The index for the first item needs to be moved using the `cortex.httpapi.index` commmand. That command allows users to change the order in which the API endpoints are matched:

```stormdoc
storm> cortex.httpapi.index 50cf80d0e332a31608331490cd453103 3
Set HTTP API 50cf80d0e332a31608331490cd453103 to index 3

storm> cortex.httpapi.list
 order | iden                             | owner                | auth  | runas  | path
=======|==================================|======================|=======|========|======
0      | 586311d3a7a26d6138bdc07169e4cde5 | root                 | true  | owner  | demo/path00
1      | 1896bda5dbd97615ee553059079620ba | root                 | true  | owner  | demo/path01
2      | daaf33e23b16540acdc872fee2de1b61 | root                 | true  | owner  | something/Else
3      | 50cf80d0e332a31608331490cd453103 | root                 | true  | owner  | demo/([a-z0-9]*)
```

The endpoints in the example are now checked in a "more specific" to "least specific" order.

The path of an endpoint can also be changed. This can be done by assigning a new value to the `path` attribute on the `http:api` object in Storm:

```stormdoc
storm> $api=$lib.cortex.httpapi.get(1896bda5dbd97615ee553059079620ba) $api.path="demo/mynew/path"
complete. 0 nodes in 0.008 sec (0/sec).

storm> cortex.httpapi.list
 order | iden                             | owner                | auth  | runas  | path
=======|==================================|======================|=======|========|======
0      | 586311d3a7a26d6138bdc07169e4cde5 | root                 | true  | owner  | demo/path00
1      | 1896bda5dbd97615ee553059079620ba | root                 | true  | owner  | demo/mynew/path
2      | daaf33e23b16540acdc872fee2de1b61 | root                 | true  | owner  | something/Else
3      | 50cf80d0e332a31608331490cd453103 | root                 | true  | owner  | demo/([a-z0-9]*)
```

The path components which match each regular expression capture group in the `path` will be set in the `$request.args` data. An endpoint can capture multiple args this way:

```storm
// Set the echo API handler defined earlier to have a path which has multiple capture groups
$api = $lib.cortex.httpapi.get(50cf80d0e332a31608331490cd453103)
$api.path="demo/([a-z0-9]+)/(.*)"
```

The capture groups are then available:

```text
$ curl -sku "root:secret" -XPOST "https://127.0.0.1:4443/api/ext/demo/foobar1/AnotherArgument/inTheGroup"  | jq '.args'
[
  "foobar1",
  "AnotherArgument/inTheGroup"
]
```

> [!NOTE]
> The Cortex does not make any attempt to do any inspection of path values which may conflict between the endpoints. This is because the paths for a given endpoint may be changed, they can contain regular expressions, and they may have their resolution order changed. Cortex users are responsible for configuring their endpoints with correct paths and order to meet their use cases.

The Extended HTTP APIs can also be given a name and a description. The following shows setting the `name` and `desc` fields, and then showing the details of the API using `cortex.httpapi.stat`. This command shows detailed information about the Extended HTTP API endpoint:

```stormdoc
$api = $lib.cortex.httpapi.get(50cf80d0e332a31608331490cd453103)
$api.name="demo wildcard"
$api.desc='''This API endpoint is a wildcard example. It has a GET method and a POST method available.'''

// Stat output
storm> cortex.httpapi.stat 50cf80d0e332a31608331490cd453103
Iden: 50cf80d0e332a31608331490cd453103
Creator: root (b13c21813628ac4464b78b5d7c55cd64)
Created: 2023-10-18T14:02:52.070Z
Updated: 2023-10-18T14:07:29.448Z
Path: demo/([a-z0-9]+)/(.*)
Owner: root (b13c21813628ac4464b78b5d7c55cd64)
Runas: owner
View: default (a1877dd028915d90862e35e24b491bfc)
Readonly: false
Authenticated: true
Name: demo wildcard
Description: This API endpoint is a wildcard example. It has a GET method and a POST method available.

No user permissions are required to run this HTTP API endpoint.
The handler defines the following HTTP methods:
Method: POST
$body = ({
            "method": $request.method,        // The HTTP method
            "headers": $request.headers,      // Any request headers
            "params": $request.params,        // Any requets parameters
            "uri": $request.uri,              // The full URI requested
            "path": $request.path,            // The path component after /api/ext/
            "args": $request.args,            // Any capture groups matched from the path.
            "client": $request.client,        // Requester client IP
            "iden": $request.api.iden,        // The iden of the HTTP API handling the request
            "nbyts": $lib.len($request.body), // The raw body is available as bytes
        })
        try {
            $body.json = $request.json        // Synapse will lazily load the request body as json upon access
        } catch StormRuntimeError as err {    // But it may not be json!
            $body.json = 'err'
        }
        $headers = ({'Echo': 'hehe!'})
        $request.reply(200, headers=$headers, body=$body)

Method: GET
$body=({
            "ua":   $request.headers."UseR-AGent",  // case insensitive match on the User-Agent string
            "hehe": $request.params.hehe,
            "HEHE": $request.params.HEHE,
        })
        $request.reply(200, body=$body)

No vars are set for the handler.
```

##### Supported Methods

The endpoints support the following HTTP Methods:

- `GET`
- `PUT`
- `HEAD`
- `POST`
- `PATCH`
- `DELETE`
- `OPTIONS`

The logic which implements these methods is set via Storm. The following example shows setting two simple methods for a given endpoint:

```storm
$api = $lib.cortex.httpapi.get(586311d3a7a26d6138bdc07169e4cde5)
$api.methods.get = ${ $request.reply(200, headers=({"X-Method": "GET"}))
$api.methods.put = ${ $request.reply(200, headers=({"X-Method": "PUT"}))
```

These methods can be removed as well by assigning `$lib.undef` to the value:

```storm
// Remove the GET method
$api = $lib.cortex.httpapi.get(586311d3a7a26d6138bdc07169e4cde5)
$api.methods.put = $lib.undef
```

Users are not required to implement their methods in any particular styles or conventions. The only method specific restriction on the endpoint logic is for the `HEAD` method. Any body content that is sent in response to the `HEAD` method will not be transmitted to the requester. This body content will be omitted from being transmitted without warning or error.

A request which is made with for method that a matching handler does not implement will return an HTTP 405 error.

##### Authentication, Permissions, and Users

Since the endpoints are executed by running Storm queries to generate responses, Synapse must resolve the associated [User](glossary.md#gloss-user) and a [View](glossary.md#gloss-view) which will be used to run the query. There are a few important properties of the endpoints that users configuring them must be aware of.

**owner**

By default, the user that creates an endpoint is marked as the `owner` for that endpoint. This is the default user that will execute the Storm queries which implement the HTTP Methods. This value can be changed by setting the `.owner` property on the endpoint object to a different User.

A user marked as the `owner` of an endpoint does not have any permissions granted that allows them to edit the endpoint.

**view**

The View that an Extended HTTP API endpoint is created in is recorded as the View that the Storm endpoints are executed in. This View can be changed by assigning the `.view` property on the endpoint object to a different View.

**authenticated**

By default, the endpoints require the requester to have an authenticated session. Information about API authentication can be found at [Authentication](httpapi.md#http-api-authentication). This authentication requirement can be disabled by setting the `.authenticated` property on the endpoint object to `(false)`. That will allow the endpoint to be resolved without presenting any sort of authentication information.

**runas**

By default, the Storm logic is run by the user that is marked as the `owner`. Endpoints can instead be configured to run as the authenticated user by setting the `.runas` property on the HTTP API object to `user`. In order to change the behavior to executing the queries as the owner, the value should be set to `owner`.

When an endpoint is configured with `runas` set to `user` and `authenticated` to `(false)` any calls to that API will be executed as the `owner`.

This allows creating endpoints that run in one of three modes:

- Authenticated & runs as the Owner
- Authenticated & runs as the User
- Unauthenticated & runs as the Owner

These three modes can be demonstrated by configuring endpoints that will echo back the current user:

```storm
// Create a query object that we will use for each handler
$echo=${ $request.reply(200, body=$lib.auth.users.get().name) }

// Create the first endpoint with a default configuration.
$api0 = $lib.cortex.httpapi.add('demo/owner')
$api0.methods.get=$echo

// Create the second endpoint which runs its logic as the requester.
$api1 = $lib.cortex.httpapi.add('demo/user')
$api1.runas=user
$api1.methods.get=$echo

// Create the third endpoint which does not require authentication.
$api2 = $lib.cortex.httpapi.add('demo/noauth')
$api2.authenticated=(false)  // Disable authentication
$api2.methods.get=$echo
```

Accessing those endpoints with different users gives various results:

```text
# The demo/owner endpoint runs as the owner
$ curl -sku "root:secret" "https://127.0.0.1:4443/api/ext/demo/owner"  | jq
"root"

$ curl -sku "lowuser:demo" "https://127.0.0.1:4443/api/ext/demo/owner"  | jq
"root"

# The demo/user endpoint runs as the requester
$ curl -sku "root:secret" "https://127.0.0.1:4443/api/ext/demo/user"  | jq
"root"

$ curl -sku "lowuser:demo" "https://127.0.0.1:4443/api/ext/demo/user"  | jq
"lowuser"

# The demo/noauth endpoint runas the owner
$ curl -sk "https://127.0.0.1:4443/api/ext/demo/noauth"  | jq
"root"
```

If the owner or an authenticated user does not have permission to execute a Storm query in the configured View, or if the endpoints' View is deleted from the Cortex, this will raise a fatal error and return an HTTP 500 error. Once a query has started executing, regular Storm permissions apply.

Endpoints can also have permissions defined for them. This allows locking down an endpoint such that while a user may still have access to the underlying view, they may lack the specific permissions required to execute the endpoint. These permissions are checked against the authenticated user, and not the endpoint owner. The following example shows setting a single permission on one of our earlier endpoints:

```storm
$api=$lib.cortex.httpapi.get(bd4679ab8e8a1fbc030b46e275ddba96)
$api.perms=(your.custom.permission,)
```

Accessing it as a user without the specified permission generates an `AuthDeny` error:

```text
$ curl -sku "lowuser:demo" "https://127.0.0.1:4443/api/ext/demo/owner"  | jq
{
  "status": "err",
  "code": "AuthDeny",
  "mesg": "User (lowuser) must have permission your.custom.permission"
}
```

The user can have that permission granted via Storm:

```stormdoc
storm> auth.user.addrule lowuser your.custom.permission
Added rule your.custom.permission to user lowuser.
```

Then the endpoint can be accessed:

```text
$ curl -sku "lowuser:demo" "https://127.0.0.1:4443/api/ext/demo/owner"  | jq
"root"
```

For additional information about managing user permissions, see [Create and Manage Users and Roles](adminguide.md#admin_create_users_roles).

> [!NOTE]
> When the Optic UI is used to proxy the `/api/ext` endpoint, authentication must be done using Optic's login endpoint. Basic auth is not available.

##### Readonly Mode

The Storm queries for a given handler may be executed in a `readonly` runtime. This is disabled by default. This can be changed by setting the `readonly` attribute on the `http:api` object:

```storm
// Enable the Storm queries to be readonly
$api = $lib.cortex.httpapi.get($yourIden)
$api.readonly = (true)
```

##### Endpoint Variables

User defined variables may be set for the queries as well. These variables are mapped into the runtime for each method. This can be used to provide constants or other information which may change, without needing to alter the underlying Storm code which defines a method. These can be read ( or removed ) by altering the `$api.vars` dictionary. This is an example of using a variable in a query:

```storm
// Set a variable that a method uses:

$api = $lib.cortex.httpapi.get($yourIden)
$api.methods.get = ${
    $mesg = `There are {$number} things available!`
    $request.reply(200, body=({"mesg": $mesg})
}
$api.vars.number = (5)
```

When executing this method, the JSON response would be the following:

```json
{"mesg": "There are 5 things available!"}
```

If `$api.vars.number = "several"` was executed, the JSON response would now be the following:

```json
{"mesg": "There are several things available!"}
```

Variables can be removed by assigning `$lib.undef` to them:

```storm
$api = $lib.cortex.httpapi.get($yourIden)
$api.vars.number = $lib.undef
```

##### Sending Custom Responses

Responses can be made which are not JSON formatted. The `$request.reply()` method can be used to send raw bytes. The user must provide any appropriate headers alongside their request.

**HTML Example**

The following example shows an endpoint which generates a small amount of HTML. It uses an HTML template stored in in the method `vars`. This template has a small string formatted in it, converted to bytes, and then the headers are set. The end result can be then rendered in a web browser:

```storm
$api = $lib.cortex.httpapi.add('demo/html')
$api.vars.template = '''<!DOCTYPE html>
<html>
<body>
<h1>A Header</h1>
<p>{mesg}</p>
</body>
</html>'''
$api.methods.get = ${
    $duration = $lib.model.type(duration).repr($lib.cell.uptime().uptime)
    $mesg = `The Cortex has been up for {$duration}`
    $html = $template.format(mesg=$mesg)
    $buf = $html.encode()
    $headers = ({
        "Content-Type": "text/html",
        "Content-Length": `{$lib.len($buf)}`
    })
    $request.reply(200, headers=$headers, body=$buf)
}
```

Accessing this endpoint with `curl` shows the following:

```text
$ curl -D - -sku "root:secret" "https://127.0.0.1:4443/api/ext/demo/html"
HTTP/1.1 200 OK
Content-Type: text/html
Date: Wed, 18 Oct 2023 14:07:47 GMT
Content-Length: 137

<!DOCTYPE html>
<html>
<body>
<h1>A Header</h1>
<p>The Cortex has been up for 1D 00:59:12.704</p>
</body>
</html>f
```

**Streaming Examples**

The `http:request` object has methods that allow a user to send the response code, headers and body separately. One use for this is to create a streaming response. This can be used when the total response size may not be known or to avoid incurring memory pressure on the Cortex when computing results.

The following examples generates some JSONLines data:

```storm
$api = $lib.cortex.httpapi.add('demo/jsonlines')
$api.methods.get = ${
    $request.sendcode(200)
    // This allows a browser to view the response
    $request.sendheaders(({"Content-Type": "text/plain; charset=utf8"}))
    $values = ((1), (2), (3))
    for $i in $values {
        $data = ({'i': $i})
        $body=`{$lib.json.save($data)}\n`
        $request.sendbody($body.encode())
    }
}
```

Accessing this endpoint shows the JSONLines rows sent back:

```text
$ curl -D - -sku "root:secret" "https://127.0.0.1:4443/api/ext/demo/jsonlines"
HTTP/1.1 200 OK
Content-Type: text/plain; charset=utf8
Date: Wed, 18 Oct 2023 14:31:29 GMT
 nosniff
Transfer-Encoding: chunked

{"i": 1}
{"i": 2}
{"i": 3}
```

In a similar fashion, a CSV can be generated. This example shows an integer and its square being computed:

```storm
$api = $lib.cortex.httpapi.add('demo/csv')
$api.methods.get = ${
    $request.sendcode(200)
    $request.sendheaders(({"Content-Type": "text/csv"}))

    // Header row
    $header="i, square\n"
    $request.sendbody($header.encode())

    $n = 10  // Number of rows to compute
    for $i in $lib.range($n) {
        $square = ($i * $i)
        $body = `{$i}, {$square}\n`
        $request.sendbody($body.encode())
    }
}
```

Accessing this shows the CSV content being sent back:

```text
$ curl -D - -sku "root:secret" "https://127.0.0.1:4443/api/ext/demo/csv"
HTTP/1.1 200 OK
Content-Type: text/csv
Date: Wed, 18 Oct 2023 14:43:37 GMT
Transfer-Encoding: chunked

i, square
0, 0
1, 1
2, 4
3, 9
4, 16
5, 25
6, 36
7, 49
8, 64
9, 81
```

When using the `sendcode()`, `sendheaders()`, and `sendbody()` APIs the order in which they are called does matter. The status code and headers can be set at any point before sending body data. They can even be set multiple times if the response logic needs to change a value it previously set.

Once the body data has been sent, the status code and headers will be sent to the HTTP client and cannot be changed. Attempting to change the status code or send additional headers will have no effect. This will generate a warning message on the Cortex.

The **minimum** data that the Extended HTTP API requires for a response to be considered valid is setting the status code. If the status code is not set by an endpoint, or if body content is sent prior to setting the endpoint, then an HTTP 500 status code will be sent to the caller.

##### Messages and Error Handling

Messages sent out of the Storm runtime using functions such as `$lib.print()`, `$lib.warn()`, or `$lib.fire()` are not available to HTTP API callers. The `$lib.log` Storm library can be used for doing out of band logging of messages that need to be generated while handling a response.

A Storm query which generates an error which tears down the Storm runtime with an `err` message will result in an HTTP 500 response being sent. The error will be encoded in the Synapse HTTP API error convention documented at [HTTP/REST API Conventions](httpapi.md#http-api-conventions).

For example, if the previous example where the handler sent a `mesg` about the `$number` of things available was run after the variable `$number` was removed, the code would generate the following response body:

```json
{"status": "err", "code": "NoSuchVar", "mesg": "Missing variable: number"}
```

Custom error handling of issues that arise inside of the Storm query execution can be handled with the [Try...Catch Statement](userguides/storm_adv_control.md#flow-try-catch). This allows a user to have finer control over their error codes, headers and error body content.

> [!NOTE]
> The HTTP 500 response will not be sent if there has already been body data send by the endpoint.

## Devops Details

### Orchestration

<a id="orch-kubernetes"></a>

#### Kubernetes

A popular option for Orchestration is Kubernetes. Kubernetes is an open-source system for automating the deployment, scaling and management of containerized applications. Synapse does work in Kubernetes environments.

> [!NOTE]
> If you are using these examples to get started with Synapse on Kubernetes, you may need to adapt them to meet operational needs for your environment.

<a id="orch-kubernetes-deployment"></a>

##### Example Deployment

The following examples walk through deploying an example Synapse deployment ( based on [Synapse Deployment Guide](deploymentguide.md#deploymentguide) ), but inside of a managed Kubernetes cluster managed by Digital Ocean. This deployment makes a few assumptions:

Synapse Deployment Guide

:   This guide assumes a familiarity with the Synapse deployment guide. Concepts covered there are not repeated here.

namespace

:   These examples use the Kubernetes `default` namespace.

PersistentVolumeClaim

:   These examples use PersistentVolumeClaim (PVC) to create a persistent storage location. All Synapse services assume they have some persistent storage to read and write to. This example uses the `storageClass` of `do-block-storage`. You may need to alter these examples to provide a `storageClass` that is appropriate for your environment. The `storageClass` must provision block storage attached to a single node, and claims must use the `ReadWriteOnce` access mode. `ReadWriteMany` and NFS-backed storage classes are unsupported for service storage (see [Storage Requirements](devopsguide.md#devops-task-storage)).

AHA naming

:   In Kubernetes, we rely on the default naming behavior for services to find the AHA service via DNS. The AHA service uses a naming convention starting with `aha` followed by a two-digit number (e.g., `aha00`) to support multiple instances. The service's DNS name is configured using the required `SYN_AHA_DNS_NAME` environment variable, which follows the pattern `<service-name>.<namespace>.svc.cluster.local`. For example, with the default namespace, the DNS name would be `aha00.default.svc.cluster.local`. The AHA service will fail to start if `SYN_AHA_DNS_NAME` is not set. It will automatically bind on `0.0.0.0` since we cannot bind the DNS label provided by Kubernetes prior to the Pod running AHA being available. The `SYN_AHA_AHA_NETWORK` value can be set to any desired Certificate Authority name (e.g., `dev.synapse`) and is used for SSL certificate validation between Synapse services.

###### AHA

The following `aha.yaml` can be used to deploy an AHA service.

```yaml
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: example-aha00
  labels:
    app.kubernetes.io/name: "aha00"
    app.kubernetes.io/instance: "aha00"
    app.kubernetes.io/version: "v3.x.x"
    app.kubernetes.io/component: "aha"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  accessModes:
  - ReadWriteOnce
  resources:
    requests:
      storage: 10Gi
  storageClassName: do-block-storage
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: aha00
  labels:
    app.kubernetes.io/name: "aha00"
    app.kubernetes.io/instance: "aha00"
    app.kubernetes.io/version: "v3.x.x"
    app.kubernetes.io/component: "aha"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: "aha00"
      app.kubernetes.io/instance: "aha00"
      app.kubernetes.io/version: "v3.x.x"
      app.kubernetes.io/component: "aha"
      app.kubernetes.io/part-of: "synapse"
      environment: "dev"
  strategy:
    type: Recreate
  template:
    metadata:
      labels:
        app.kubernetes.io/name: "aha00"
        app.kubernetes.io/instance: "aha00"
        app.kubernetes.io/version: "v3.x.x"
        app.kubernetes.io/component: "aha"
        app.kubernetes.io/part-of: "synapse"
        environment: "dev"
    spec:
      securityContext:
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: example-aha00
      containers:
      - name: aha00
        image: hub.vertex.link/synapse-aha:v3.x.x
        env:
          - name: SYN_LOG_LEVEL
            value: DEBUG
          - name: SYN_LOG_STRUCT
            value: "false"
          - name: SYN_AHA_DNS_NAME
            value: aha00.default.svc.cluster.local
          - name: SYN_AHA_AHA_NETWORK
            value: dev.synapse
          - name: SYN_AHA_HTTPS_PORT
            value: "null"
          - name: SYN_PROVISION_SECRET
            valueFrom:
              secretKeyRef:
                name: synapse-provision
                key: secret
        volumeMounts:
          - mountPath: /vertex/storage
            name: data
        imagePullPolicy: Always
        startupProbe:
          failureThreshold: 2147483647
          timeoutSeconds: 20
          periodSeconds: 20
          exec:
            command: ['python', '-m', 'synapse.tools.service.healthcheck', '-c', 'cell:///vertex/storage']
        readinessProbe:
          failureThreshold: 2
          initialDelaySeconds: 20
          timeoutSeconds: 20
          periodSeconds: 20
          exec:
            command: ['python', '-m', 'synapse.tools.service.healthcheck', '-c', 'cell:///vertex/storage']
      restartPolicy: Always
---
apiVersion: v1
kind: Service
metadata:
  name: aha00
  labels:
    app.kubernetes.io/name: "aha00"
    app.kubernetes.io/instance: "aha00"
    app.kubernetes.io/version: "v3.x.x"
    app.kubernetes.io/component: "aha"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/instance: aha00
    environment: "dev"
  ports:
    - port: 27492
      protocol: TCP
      name: telepath
    - port: 27272
      protocol: TCP
      name: provisioning
    - port: 27272
      protocol: UDP
      name: discovery
```

This can be deployed via `kubectl apply`. That will create the PVC, deployment, and service.

```text
$ kubectl apply -f aha.yaml
persistentvolumeclaim/example-aha00 created
deployment.apps/aha00 created
service/aha00 created
```

You can see the startup logs as well:

```text
$ kubectl logs -l app.kubernetes.io/instance=aha00
2025-03-12 20:30:49,620 [INFO] log level set to DEBUG [common.py:setlogging:MainThread:MainProcess]
2025-03-12 20:30:49,620 [INFO] Starting aha version 2.202.0, Synapse version: 2.202.0 [cell.py:initFromArgv:MainThread:MainProcess]
2025-03-12 20:30:49,621 [DEBUG] Set config valu from envar: [SYN_AHA_DNS_NAME] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:30:49,621 [DEBUG] Set config valu from envar: [SYN_AHA_HTTPS_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:30:49,621 [DEBUG] Set config valu from envar: [SYN_AHA_AHA_NETWORK] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:30:49,637 [INFO] Adding CA certificate for dev.synapse [aha.py:initServiceRuntime:MainThread:MainProcess]
2025-03-12 20:30:49,637 [INFO] Generating CA certificate for dev.synapse [aha.py:genCaCert:MainThread:MainProcess]
2025-03-12 20:30:49,782 [INFO] Adding user certificate for root@dev.synapse [aha.py:_genUserCert:MainThread:MainProcess]
2025-03-12 20:30:50,654 [INFO] dmon listening: ssl://0.0.0.0?hostname=aha00.default.svc.cluster.local&ca=dev.synapse [cell.py:_bindDmonListen:MainThread:MainProcess]
2025-03-12 20:30:50,656 [INFO] provision listening: ssl://0.0.0.0:27272?hostname=aha00.default.svc.cluster.local [aha.py:initServiceNetwork:MainThread:MainProcess]
2025-03-12 20:30:50,657 [INFO] ...aha API (telepath): ssl://0.0.0.0?hostname=aha00.default.svc.cluster.local&ca=dev.synapse [cell.py:initFromArgv:MainThread:MainProcess]
2025-03-12 20:30:50,657 [INFO] ...aha API (https): disabled [cell.py:initFromArgv:MainThread:MainProcess]
```

All services in this deployment share a single provisioning secret. When a service boots with this secret configured, it discovers the AHA service and provisions itself automatically. The secret is stored as a Kubernetes Secret named `synapse-provision` and referenced by each deployment. Create it once with the following command, using a strong shared secret of your choosing:

```text
$ kubectl create secret generic synapse-provision --from-literal=secret=<shared-secret>
```

The same secret is configured on the AHA service and on every service via the `SYN_PROVISION_SECRET` environment variable. Because Kubernetes pods cannot use multicast discovery, each service also sets the `SYN_PROVISION_HOST` environment variable to the AHA service DNS name (`aha00.default.svc.cluster.local`) so that the discovery request is sent directly to the AHA service.

###### Axon

The following `axon.yaml` can be used as the basis to deploy an Axon service.

```yaml
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: example-axon00
  labels:
    app.kubernetes.io/name: "axon"
    app.kubernetes.io/instance: "axon00"
    app.kubernetes.io/version: "v3.x.x"
    app.kubernetes.io/component: "axon"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  accessModes:
  - ReadWriteOnce
  resources:
    requests:
      storage: 10Gi
  storageClassName: do-block-storage
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: axon00
  labels:
    app.kubernetes.io/name: "axon"
    app.kubernetes.io/instance: "axon00"
    app.kubernetes.io/version: "v3.x.x"
    app.kubernetes.io/component: "axon"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: "axon"
      app.kubernetes.io/instance: "axon00"
      app.kubernetes.io/version: "v3.x.x"
      app.kubernetes.io/component: "axon"
      app.kubernetes.io/part-of: "synapse"
      environment: "dev"
  strategy:
    type: Recreate
  template:
    metadata:
      labels:
        app.kubernetes.io/name: "axon"
        app.kubernetes.io/instance: "axon00"
        app.kubernetes.io/version: "v3.x.x"
        app.kubernetes.io/component: "axon"
        app.kubernetes.io/part-of: "synapse"
        environment: "dev"
    spec:
      securityContext:
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: example-axon00
      containers:
      - name: axon
        image: hub.vertex.link/synapse-axon:v3.x.x
        env:
          - name: SYN_LOG_LEVEL
            value: DEBUG
          - name: SYN_LOG_STRUCT
            value: "false"
          - name: SYN_PROVISION_SECRET
            valueFrom:
              secretKeyRef:
                name: synapse-provision
                key: secret
          - name: SYN_PROVISION_HOST
            value: "aha00.default.svc.cluster.local"
          - name: SYN_AXON_HTTPS_PORT
            value: "null"
        volumeMounts:
          - mountPath: /vertex/storage
            name: data
        imagePullPolicy: Always
        startupProbe:
          failureThreshold: 2147483647
          timeoutSeconds: 20
          periodSeconds: 20
          exec:
            command: ['python', '-m', 'synapse.tools.service.healthcheck', '-c', 'cell:///vertex/storage']
        readinessProbe:
          failureThreshold: 2
          initialDelaySeconds: 20
          timeoutSeconds: 20
          periodSeconds: 20
          exec:
            command: ['python', '-m', 'synapse.tools.service.healthcheck', '-c', 'cell:///vertex/storage']
      restartPolicy: Always
```

The service auto-provisions against AHA on its first boot using the shared secret configured above; it registers as `000.axon.dev.synapse`.

This can then be deployed via `kubectl apply`:

```text
$ kubectl apply -f axon.yaml
persistentvolumeclaim/example-axon00 created
deployment.apps/axon00 created
```

You can see the Axon logs as well. These show provisioning and listening for traffic:

```text
$ kubectl logs -l app.kubernetes.io/instance=axon00
2025-03-12 20:31:56,904 [INFO] log level set to DEBUG [common.py:setlogging:MainThread:MainProcess]
2025-03-12 20:31:56,904 [INFO] Starting axon version 2.202.0, Synapse version: 2.202.0 [cell.py:initFromArgv:MainThread:MainProcess]
2025-03-12 20:31:56,904 [DEBUG] Set config valu from envar: [SYN_AXON_HTTPS_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:31:56,904 [DEBUG] Set config valu from envar: [SYN_PROVISION_SECRET] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:31:56,904 [DEBUG] Set config valu from envar: [SYN_PROVISION_HOST] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:31:56,904 [INFO] Provisioning axon from AHA service. [cell.py:_bootCellProv:MainThread:MainProcess]
2025-03-12 20:31:56,937 [DEBUG] Set config valu from envar: [SYN_AXON_HTTPS_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:31:58,273 [INFO] Done provisioning axon AHA service. [cell.py:_bootCellProv:MainThread:MainProcess]
2025-03-12 20:31:58,334 [INFO] dmon listening: ssl://0.0.0.0:0?hostname=000.axon.dev.synapse&ca=dev.synapse [cell.py:_bindDmonListen:MainThread:MainProcess]
2025-03-12 20:31:58,335 [INFO] ...axon API (telepath): ssl://0.0.0.0:0?hostname=000.axon.dev.synapse&ca=dev.synapse [cell.py:initFromArgv:MainThread:MainProcess]
2025-03-12 20:31:58,335 [INFO] ...axon API (https): disabled [cell.py:initFromArgv:MainThread:MainProcess]
```

The hostname `000.axon.dev.synapse` seen in the logs is **not** a DNS label in Kubernetes. That is an internal label used by the service to resolve SSL certificates that it provisioned with the AHA service, and as the name that it uses to register with the AHA service.

###### JSONStor

The following `jsonstor.yaml` can be used as the basis to deploy a JSONStor service.

```yaml
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: example-jsonstor00
  labels:
    app.kubernetes.io/name: "jsonstor"
    app.kubernetes.io/instance: "jsonstor00"
    app.kubernetes.io/version: "v3.x.x"
    app.kubernetes.io/component: "jsonstor"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  accessModes:
  - ReadWriteOnce
  resources:
    requests:
      storage: 10Gi
  storageClassName: do-block-storage
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: jsonstor00
  labels:
    app.kubernetes.io/name: "jsonstor"
    app.kubernetes.io/instance: "jsonstor00"
    app.kubernetes.io/version: "v3.x.x"
    app.kubernetes.io/component: "jsonstor"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: "jsonstor"
      app.kubernetes.io/instance: "jsonstor00"
      app.kubernetes.io/version: "v3.x.x"
      app.kubernetes.io/component: "jsonstor"
      app.kubernetes.io/part-of: "synapse"
      environment: "dev"
  strategy:
    type: Recreate
  template:
    metadata:
      labels:
        app.kubernetes.io/name: "jsonstor"
        app.kubernetes.io/instance: "jsonstor00"
        app.kubernetes.io/version: "v3.x.x"
        app.kubernetes.io/component: "jsonstor"
        app.kubernetes.io/part-of: "synapse"
        environment: "dev"
    spec:
      securityContext:
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: example-jsonstor00
      containers:
      - name: jsonstor
        image: hub.vertex.link/synapse-jsonstor:v3.x.x
        env:
          - name: SYN_LOG_LEVEL
            value: DEBUG
          - name: SYN_LOG_STRUCT
            value: "false"
          - name: SYN_PROVISION_SECRET
            valueFrom:
              secretKeyRef:
                name: synapse-provision
                key: secret
          - name: SYN_PROVISION_HOST
            value: "aha00.default.svc.cluster.local"
          - name: SYN_JSONSTOR_HTTPS_PORT
            value: "null"
        volumeMounts:
          - mountPath: /vertex/storage
            name: data
        imagePullPolicy: Always
        startupProbe:
          failureThreshold: 2147483647
          timeoutSeconds: 20
          periodSeconds: 20
          exec:
            command: ['python', '-m', 'synapse.tools.service.healthcheck', '-c', 'cell:///vertex/storage']
        readinessProbe:
          failureThreshold: 2
          initialDelaySeconds: 20
          timeoutSeconds: 20
          periodSeconds: 20
          exec:
            command: ['python', '-m', 'synapse.tools.service.healthcheck', '-c', 'cell:///vertex/storage']
      restartPolicy: Always
```

The service auto-provisions against AHA on its first boot using the shared secret configured above; it registers as `000.jsonstor.dev.synapse`.

This can then be deployed via `kubectl apply`:

```text
$ kubectl apply -f jsonstor.yaml
persistentvolumeclaim/example-jsonstor00 created
deployment.apps/jsonstor00 created
```

You can see the JSONStor logs as well. These show provisioning and listening for traffic:

```text
$ kubectl logs -l app.kubernetes.io/instance=jsonstor00
2025-03-12 20:32:29,606 [INFO] log level set to DEBUG [common.py:setlogging:MainThread:MainProcess]
2025-03-12 20:32:29,607 [INFO] Starting jsonstor version 2.202.0, Synapse version: 2.202.0 [cell.py:initFromArgv:MainThread:MainProcess]
2025-03-12 20:32:29,607 [DEBUG] Set config valu from envar: [SYN_JSONSTOR_HTTPS_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:32:29,607 [DEBUG] Set config valu from envar: [SYN_PROVISION_SECRET] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:32:29,607 [DEBUG] Set config valu from envar: [SYN_PROVISION_HOST] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:32:29,607 [INFO] Provisioning jsonstor from AHA service. [cell.py:_bootCellProv:MainThread:MainProcess]
2025-03-12 20:32:29,640 [DEBUG] Set config valu from envar: [SYN_JSONSTOR_HTTPS_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:32:30,570 [INFO] Done provisioning jsonstor AHA service. [cell.py:_bootCellProv:MainThread:MainProcess]
2025-03-12 20:32:30,633 [INFO] dmon listening: ssl://0.0.0.0:0?hostname=000.jsonstor.dev.synapse&ca=dev.synapse [cell.py:_bindDmonListen:MainThread:MainProcess]
2025-03-12 20:32:30,635 [INFO] ...jsonstor API (telepath): ssl://0.0.0.0:0?hostname=000.jsonstor.dev.synapse&ca=dev.synapse [cell.py:initFromArgv:MainThread:MainProcess]
2025-03-12 20:32:30,635 [INFO] ...jsonstor API (https): disabled [cell.py:initFromArgv:MainThread:MainProcess]
```

The hostname `000.jsonstor.dev.synapse` seen in the logs is **not** a DNS label in Kubernetes. That is an internal label used by the service to resolve SSL certificates that it provisioned with the AHA service, and as the name that it uses to register with the AHA service.

###### Cortex

The following `cortex.yaml` can be used as the basis to deploy the Cortex.

```yaml
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: example-cortex00
  labels:
    app.kubernetes.io/name: "cortex"
    app.kubernetes.io/instance: "cortex00"
    app.kubernetes.io/version: "v3.x.x"
    app.kubernetes.io/component: "cortex"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  accessModes:
  - ReadWriteOnce
  resources:
    requests:
      storage: 10Gi
  storageClassName: do-block-storage
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cortex00
  labels:
    app.kubernetes.io/name: "cortex"
    app.kubernetes.io/instance: "cortex00"
    app.kubernetes.io/version: "v3.x.x"
    app.kubernetes.io/component: "cortex"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: "cortex"
      app.kubernetes.io/instance: "cortex00"
      app.kubernetes.io/version: "v3.x.x"
      app.kubernetes.io/component: "cortex"
      app.kubernetes.io/part-of: "synapse"
      environment: "dev"
  strategy:
    type: Recreate
  template:
    metadata:
      labels:
        app.kubernetes.io/name: "cortex"
        app.kubernetes.io/instance: "cortex00"
        app.kubernetes.io/version: "v3.x.x"
        app.kubernetes.io/component: "cortex"
        app.kubernetes.io/part-of: "synapse"
        environment: "dev"
    spec:
      securityContext:
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: example-cortex00
      containers:
      - name: cortex
        image: hub.vertex.link/synapse-cortex:v3.x.x
        env:
          - name: SYN_LOG_LEVEL
            value: DEBUG
          - name: SYN_LOG_STRUCT
            value: "false"
          - name: SYN_PROVISION_SECRET
            valueFrom:
              secretKeyRef:
                name: synapse-provision
                key: secret
          - name: SYN_PROVISION_HOST
            value: "aha00.default.svc.cluster.local"
          - name: SYN_CORTEX_TELEPATH_PORT
            value: "27492"
          - name: SYN_CORTEX_HTTPS_PORT
            value: "null"
          - name: SYN_CORTEX_STORM_LOG
            value: "true"
        volumeMounts:
          - mountPath: /vertex/storage
            name: data
        imagePullPolicy: Always
        startupProbe:
          failureThreshold: 2147483647
          timeoutSeconds: 20
          periodSeconds: 20
          exec:
            command: ['python', '-m', 'synapse.tools.service.healthcheck', '-c', 'cell:///vertex/storage']
        readinessProbe:
          failureThreshold: 2
          initialDelaySeconds: 20
          timeoutSeconds: 20
          periodSeconds: 20
          exec:
            command: ['python', '-m', 'synapse.tools.service.healthcheck', '-c', 'cell:///vertex/storage']
      restartPolicy: Always
---
apiVersion: v1
kind: Service
metadata:
  name: cortex
  labels:
    app.kubernetes.io/name: "cortex"
    app.kubernetes.io/instance: "cortex00"
    app.kubernetes.io/version: "v3.x.x"
    app.kubernetes.io/component: "cortex"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/instance: cortex00
    environment: "dev"
  ports:
    - port: 27492
      protocol: TCP
      name: telepath
```

The service auto-provisions against AHA on its first boot using the shared secret configured above; it registers as `000.cortex.dev.synapse`. The Cortex uses a fixed Telepath listening port of `27492` so that we can later use port-forwarding to access the Cortex service. This port is set via the `SYN_CORTEX_TELEPATH_PORT` environment variable in `cortex.yaml`. The `telepath:port` option overrides the port AHA would otherwise assign during provisioning while inheriting the provisioned hostname and CA, so the Cortex binds this static port.

This can then be deployed via `kubectl apply`:

```text
$ kubectl apply -f cortex.yaml
persistentvolumeclaim/example-cortex00 created
deployment.apps/cortex00 created
service/cortex created
```

You can see the Cortex logs as well. These show provisioning and listening for traffic, as well as the connection being made to the Axon and JSONStor services:

```text
$ kubectl logs -l app.kubernetes.io/instance=cortex00
2025-03-12 20:33:52,998 [INFO] log level set to DEBUG [common.py:setlogging:MainThread:MainProcess]
2025-03-12 20:33:52,998 [INFO] Starting cortex version 2.202.0, Synapse version: 2.202.0 [cell.py:initFromArgv:MainThread:MainProcess]
2025-03-12 20:33:52,998 [DEBUG] Set config valu from envar: [SYN_CORTEX_STORM_LOG] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:33:52,998 [DEBUG] Set config valu from envar: [SYN_CORTEX_HTTPS_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:33:52,998 [DEBUG] Set config valu from envar: [SYN_CORTEX_TELEPATH_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:33:52,998 [DEBUG] Set config valu from envar: [SYN_PROVISION_SECRET] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:33:52,998 [DEBUG] Set config valu from envar: [SYN_PROVISION_HOST] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:33:52,998 [INFO] Provisioning cortex from AHA service. [cell.py:_bootCellProv:MainThread:MainProcess]
2025-03-12 20:33:53,030 [DEBUG] Set config valu from envar: [SYN_CORTEX_STORM_LOG] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:33:53,030 [DEBUG] Set config valu from envar: [SYN_CORTEX_HTTPS_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:33:53,030 [DEBUG] Set config valu from envar: [SYN_CORTEX_TELEPATH_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2025-03-12 20:33:55,169 [INFO] Done provisioning cortex AHA service. [cell.py:_bootCellProv:MainThread:MainProcess]
2025-03-12 20:33:55,533 [WARNING] Detected 255 deprecated properties unlocked and not in use, recommend locking (https://v.vtx.lk/deprlock). [cortex.py:_warnDeprLocks:MainThread:MainProcess]
2025-03-12 20:33:55,660 [INFO] dmon listening: ssl://0.0.0.0:27492?hostname=000.cortex.dev.synapse&ca=dev.synapse [cell.py:_bindDmonListen:MainThread:MainProcess]
2025-03-12 20:33:55,661 [INFO] ...cortex API (telepath): ssl://0.0.0.0:27492?hostname=000.cortex.dev.synapse&ca=dev.synapse [cell.py:initFromArgv:MainThread:MainProcess]
2025-03-12 20:33:55,661 [INFO] ...cortex API (https): disabled [cell.py:initFromArgv:MainThread:MainProcess]
2025-03-12 20:33:55,664 [DEBUG] Connected to remote axon [cortex.py:onlink:MainThread:MainProcess]
2025-03-12 20:33:55,697 [DEBUG] Connected to remote jsonstor [cortex.py:onlink:MainThread:MainProcess]
```

The hostname `000.cortex.dev.synapse` seen in the logs is **not** a DNS label in Kubernetes. That is an internal label used by the service to resolve SSL certificates that it provisioned with the AHA service, and as the name that it uses to register with the AHA service.

###### CLI Tooling Example

Synapse services and tooling assumes that IP and Port combinations registered with the AHA service are reachable. This example shows a way to connect to the Cortex from **outside** of the Kubernetes cluster without resolving service information via AHA. Communication between services inside of the cluster does not need to go through these steps. This does assume that your local environment has the Python synapse package available.

First add a user to the Cortex:

```text
$ kubectl exec -it deployment/cortex00 -- python -m synapse.tools.service.moduser --add --admin true visi
Adding user: visi
...setting admin: true
```

Then we need to generate a user provisioning URL:

```text
$ kubectl exec -it deployment/aha00 -- python -m synapse.tools.aha.provision.user visi
one-time use URL: ssl://aha00.default.svc.cluster.local:27272/95e9d45d9b0f0b259026f6044a26f1de?certhash=e88f51ea894c9606fd610c4d46a46026fd25575d7f9851ea8b0ade4963207591
```

Port-forward the AHA provisioning service to your local environment:

```text
$ kubectl port-forward service/aha00 27272:provisioning
```

Run the enroll tool to create a user certificate pair and have it signed by the AHA service. We replace the service DNS name of `aha00.default.svc.cluster.local` with `localhost` in this example.

```text
$ python -m synapse.tools.aha.enroll ssl://localhost:27272/95e9d45d9b0f0b259026f6044a26f1de?certhash=e88f51ea894c9606fd610c4d46a46026fd25575d7f9851ea8b0ade4963207591
Saved CA certificate: /home/visi/.syn/certs/cas/dev.synapse.crt
Saved user certificate: /home/visi/.syn/certs/users/visi@dev.synapse.crt
Updating known AHA servers
```

The AHA service port-forward can be disabled, and replaced with a port-forward for the Cortex service:

```text
kubectl port-forward service/cortex 27492:telepath
```

Then connect to the Cortex via the Storm CLI, using the URL `ssl://visi@localhost:27492/?hostname=000.cortex.dev.synapse`.

```stormdoc
$ python -m synapse.tools.storm "ssl://visi@localhost:27492/?hostname=000.cortex.dev.synapse"

Welcome to the Storm interpreter!

Local interpreter (non-storm) commands may be executed with a ! prefix:
    Use !quit to exit.
    Use !help to see local interpreter commands.

storm>
```

The Storm CLI tool can now be used to run Storm commands. We can validate our work from earlier by running the Storm command `aha.svc.list` to list the services that are registered with the AHA service:

```stormdoc
storm> aha.svc.list
Name                                          Leader Online Ready Host            Port
000.axon.dev.synapse                          true   true   true  10.244.0.10     38417
000.cortex.dev.synapse                        true   true   true  10.244.0.12     27492
000.jsonstor.dev.synapse                      true   true   true  10.244.0.11     45681
axon.dev.synapse                              true   true   true  10.244.0.10     38417
cortex.dev.synapse                            true   true   true  10.244.0.12     27492
jsonstor.dev.synapse                          true   true   true  10.244.0.11     45681
```

###### Commercial Components

For Synapse-Enterprise users, deploying commercial components can follow a similar pattern. The following is an example of deploying Optic, the Synapse User Interface, as it is a common part of a Synapse deployment. This enables users to interact with Synapse via a web browser, instead of using the CLI tools. This example shows accessing the service via a port-forward. This example does not contain the full configuration settings you will need for a production deployment of Optic, please see [Synapse User Interface](user_interface.md#synapse-ui) for more information.

> [!NOTE]
> Optic is available as a part of the **Synapse Enterprise** commercial offering. This example assumes that the Kubernetes cluster has a valid `imagePullSecret` named `regcred` which can access commercial images.

The following `optic.yaml` can be used as the basis to deploy Optic.

```yaml
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: example-optic00
  labels:
    app.kubernetes.io/name: "optic"
    app.kubernetes.io/instance: "optic00"
    app.kubernetes.io/version: "v3-1.x.x"
    app.kubernetes.io/component: "optic"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  accessModes:
  - ReadWriteOnce
  resources:
    requests:
      storage: 10Gi
  # You will need to use an appropriate storageClassName for your cluster.
  storageClassName: do-block-storage
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: optic00
  labels:
    app.kubernetes.io/name: "optic"
    app.kubernetes.io/instance: "optic00"
    app.kubernetes.io/version: "v3-1.x.x"
    app.kubernetes.io/component: "optic"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: "optic"
      app.kubernetes.io/instance: "optic00"
      app.kubernetes.io/version: "v3-1.x.x"
      app.kubernetes.io/component: "optic"
      app.kubernetes.io/part-of: "synapse"
      environment: "dev"
  strategy:
    type: Recreate
  template:
    metadata:
      labels:
        app.kubernetes.io/name: "optic"
        app.kubernetes.io/instance: "optic00"
        app.kubernetes.io/version: "v3-1.x.x"
        app.kubernetes.io/component: "optic"
        app.kubernetes.io/part-of: "synapse"
        environment: "dev"
    spec:
      securityContext:
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: example-optic00
      containers:
      - name: optic
        image: hub.vertex.link/synapse-enterprise-optic:v3-1.x.x
        securityContext:
          readOnlyRootFilesystem: true
        env:
          - name: SYN_LOG_LEVEL
            value: DEBUG
          - name: SYN_LOG_STRUCT
            value: "false"
          - name: SYN_PROVISION_SECRET
            valueFrom:
              secretKeyRef:
                name: synapse-provision
                key: secret
          - name: SYN_PROVISION_HOST
            value: "aha00.default.svc.cluster.local"
          - name: SYN_OPTIC_HTTPS_PORT
            value: "4443"
        volumeMounts:
          - mountPath: /vertex/storage
            name: data
        imagePullPolicy: Always
        startupProbe:
          failureThreshold: 2147483647
          timeoutSeconds: 20
          periodSeconds: 20
          exec:
            command: ['python', '-m', 'synapse.tools.service.healthcheck', '-c', 'cell:///vertex/storage']
        readinessProbe:
          failureThreshold: 2
          initialDelaySeconds: 20
          timeoutSeconds: 20
          periodSeconds: 20
          exec:
            command: ['python', '-m', 'synapse.tools.service.healthcheck', '-c', 'cell:///vertex/storage']
      restartPolicy: Always
      imagePullSecrets:
        - name: "regcred"
---
apiVersion: v1
kind: Service
metadata:
  name: optic
  labels:
    app.kubernetes.io/name: "optic"
    app.kubernetes.io/instance: "optic00"
    app.kubernetes.io/version: "v3-1.x.x"
    app.kubernetes.io/component: "optic"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: optic
    environment: "dev"
  ports:
    - port: 4443
      protocol: TCP
      name: https
```

The service auto-provisions against AHA on its first boot using the shared secret configured above; it registers as `000.optic.dev.synapse`.

This can then be deployed via `kubectl apply`:

```text
$ kubectl apply -f optic.yaml
persistentvolumeclaim/example-optic00 created
deployment.apps/optic00 created
service/optic created
```

You can see the Optic logs as well. These show provisioning and listening for traffic, as well as the connection being made to the Axon, Cortex, and JSONStor services:

```text
$ kubectl logs --tail 30 -l app.kubernetes.io/instance=optic00
2023-03-08 17:32:40,149 [INFO] log level set to DEBUG [common.py:setlogging:MainThread:MainProcess]
2023-03-08 17:32:40,151 [DEBUG] Set config valu from envar: [SYN_OPTIC_HTTPS_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2023-03-08 17:32:40,152 [DEBUG] Set config valu from envar: [SYN_PROVISION_SECRET] [config.py:setConfFromEnvs:MainThread:MainProcess]
2023-03-08 17:32:40,152 [DEBUG] Set config valu from envar: [SYN_PROVISION_HOST] [config.py:setConfFromEnvs:MainThread:MainProcess]
2023-03-08 17:32:40,153 [INFO] Provisioning optic from AHA service. [cell.py:_bootCellProv:MainThread:MainProcess]
2023-03-08 17:32:40,265 [DEBUG] Set config valu from envar: [SYN_OPTIC_HTTPS_PORT] [config.py:setConfFromEnvs:MainThread:MainProcess]
2023-03-08 17:32:45,181 [INFO] Done provisioning optic AHA service. [cell.py:_bootCellProv:MainThread:MainProcess]
2023-03-08 17:32:45,247 [INFO] optic wwwroot: /usr/local/lib/python3.10/dist-packages/optic/site [app.py:initServiceStorage:MainThread:MainProcess]
2023-03-08 17:32:45,248 [WARNING] Waiting for remote jsonstor... [app.py:initJsonStor:MainThread:MainProcess]
2023-03-08 17:32:45,502 [INFO] Connected to JsonStor at [aha://jsonstor...] [app.py:initJsonStor:MainThread:MainProcess]
2023-03-08 17:32:45,504 [INFO] Waiting for connection to Cortex [app.py:_initOpticCortex:MainThread:MainProcess]
2023-03-08 17:32:45,599 [INFO] Connected to Cortex at [aha://cortex...] [app.py:_initOpticCortex:MainThread:MainProcess]
2023-03-08 17:32:45,930 [INFO] Connected to Axon at [aha://axon...] [app.py:onaxonlink:MainThread:MainProcess]
2023-03-08 17:32:45,937 [DEBUG] Email settings/server not configured or invalid. [app.py:initEmailApis:asyncio_0:MainProcess]
2023-03-08 17:32:45,975 [INFO] dmon listening: ssl://0.0.0.0:0?hostname=000.optic.dev.synapse&ca=dev.synapse [cell.py:initServiceNetwork:MainThread:MainProcess]
2023-03-08 17:32:45,976 [WARNING] NO CERTIFICATE FOUND! generating self-signed certificate. [cell.py:addHttpsPort:MainThread:MainProcess]
2023-03-08 17:32:47,773 [INFO] https listening: 4443 [cell.py:initServiceNetwork:MainThread:MainProcess]
2023-03-08 17:32:47,773 [INFO] ...optic API (telepath): ssl://0.0.0.0:0?hostname=000.optic.dev.synapse&ca=dev.synapse [cell.py:initFromArgv:MainThread:MainProcess]
2023-03-08 17:32:47,773 [INFO] ...optic API (https): 4443 [cell.py:initFromArgv:MainThread:MainProcess]
```

Once Optic is connected, we will need to set a password for the user we previously created in order to log in. This can be done via `kubectl exec`, setting the password for the user on the Cortex:

```text
$ kubectl exec -it deployment/cortex00 -- python -m synapse.tools.service.moduser --passwd secretPassword visi
Modifying user: visi
...setting passwd: secretPassword
```

Enable a port-forward to connect to the Optic service:

```text
$ kubectl port-forward service/optic 4443:https
```

You can then use a Chrome browser to navigate to `https://localhost:4443` and you should be prompted with an Optic login screen. You can enter your username and password ( `visi` and `secretPassword` ) in order to login to Optic.

##### Practical Considerations

The following items should be considered for Kubernetes deployments intended for production use cases:

Healthchecks

:   These examples use large `startupProbe` failure values. Vertex recommends these large values, since service updates may have automatic data migrations which they perform at startup, and services booted with `onboot:optimize` (see [Optimize Databases](devopsguide.md#devops-task-onboot-optimize)) will delay startup to optimize their databases. Both of these will be performed before a service has enabled any listeners which would respond to healthcheck probes. The large value prevents a service from being terminated prior to a long running data migration or database optimization completing.

Ingress and Load Balancing

:   The use of `kubectl port-forward` may not be sustainable in a production environment. It is common to use a form of ingress controller or load balancer for external services to reach services such as the Cortex or Optic applications. It is common for the Optic UI or the Cortex HTTP API to be exposed to end users since that often has a simpler networking configuration than exposing Telepath services on AHA and the Cortex.

Log aggregation

:   Many Kubernetes clusters may perform some sort of log aggregation for the containers running in them. If your log aggregation solution can parse JSON formatted container logs, you can set the `SYN_LOG_STRUCT` environment variable to `"true"` to enable structured log output. See [Configure Logging](devopsguide.md#devops-task-logging) for more information about that option.

Node Selectors

:   These examples do not use any node selectors to bind pods to specific nodes or node types. Node selectors on the podspec can be used to constrain different services to different types of nodes. For example, they can be used to ensure the Cortex is deployed to a node which has been provisioned as a high memory node for that purpose.

PVC

:   The previous examples used relatively small volume claim sizes for demonstration purposes. A `storageClass` which can be dynamically resized will be helpful in the event of needing to grow the storage used by a deployment. This is a common feature for managed Kubernetes instances.

<a id="orch-kubernetes-sysctl"></a>

##### Performance Tuning in Kubernetes

It is common for Kubernetes to be executed in a managed environment, where an operator may not have direct access to the underlying hosts. In that scenario, applying the system configurations detailed in [Performance Tuning](devopsguide.md#devops-task-performance) may be difficult. The following example shows a DaemonSet which runs a privileged pod, that ensures that the desired `sysctl` values are set on the host. You may need to modify this to meet any requirements which are specific to your deployment.

The following `sysctl.yaml` can be used as the basis to deploy these modifications.

```yaml
apiVersion: "apps/v1"
kind: "DaemonSet"
metadata:
  name: "setsysctl"
  labels:
    app.kubernetes.io/name: "sysctl"
    app.kubernetes.io/instance: "sysctl"
    app.kubernetes.io/version: "1.36.0-glibc"
    app.kubernetes.io/component: "sysctl"
    app.kubernetes.io/part-of: "synapse"
    environment: "dev"
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: "sysctl"
      app.kubernetes.io/instance: "sysctl"
      app.kubernetes.io/version: "1.36.0-glibc"
      app.kubernetes.io/component: "sysctl"
      app.kubernetes.io/part-of: "synapse"
      environment: "dev"
  template:
    metadata:
      labels:
        app.kubernetes.io/name: "sysctl"
        app.kubernetes.io/instance: "sysctl"
        app.kubernetes.io/version: "1.36.0-glibc"
        app.kubernetes.io/component: "sysctl"
        app.kubernetes.io/part-of: "synapse"
        environment: "dev"
    spec:
      containers:
      - name: "apply-sysctl"
        image: "busybox:1.36.0-glibc"  # A glibc based busybox
        securityContext:
          privileged: true
        command:
        - "/bin/sh"
        - "-c"
        - |
          set -o errexit
          set -o xtrace
          while sysctl -w vm.swappiness=10 vm.dirty_expire_centisecs=20 vm.dirty_writeback_centisecs=20 vm.dirty_background_ratio=2 vm.dirty_ratio=4
          do
            sleep 600s
          done
```

This can be deployed via `kubectl apply`. That will create the DaemonSet for you.

```text
$ kubectl apply -f sysctl.yaml
daemonset.apps/setsysctl created
```

You can see the sysctl pods by running the following command:

```text
$ kubectl get pods -l app.kubernetes.io/component=sysctl -o wide
```

<a id="autodoc-conf-aha"></a>

### AHA Configuration Options

<a id="conf-aha-admin"></a>

#### aha:admin

An AHA client certificate CN to register as a local admin user.

**Type**

`string`

**Environment Variable**

`SYN_AHA_AHA_ADMIN`

<a id="conf-aha-name"></a>

#### aha:name

The name of the cell service in the aha service registry.

**Type**

`string`

**Environment Variable**

`SYN_AHA_AHA_NAME`

<a id="conf-aha-network"></a>

#### aha:network

The AHA service network.

**Type**

`string`

**Default Value**

`'syn'`

**Environment Variable**

`SYN_AHA_AHA_NETWORK`

<a id="conf-aha-promotable"></a>

#### aha:promotable

Set to false to exclude this service from automatic leader selection when the leader demotes, including during a graceful shutdown. It does not prevent an explicit promotion.

**Type**

`boolean`

**Default Value**

`True`

**Environment Variable**

`SYN_AHA_AHA_PROMOTABLE`

<a id="conf-aha-provision"></a>

#### aha:provision

The telepath URL of the aha provisioning service.

**Type**

`['string', 'array']`

**Environment Variable**

`SYN_AHA_AHA_PROVISION`

<a id="conf-aha-servers"></a>

#### aha:servers

A list of telepath URLs for the aha service registry.

**Type**

`array`

**Environment Variable**

`SYN_AHA_AHA_SERVERS`

<a id="conf-auth-anon"></a>

#### auth:anon

Allow anonymous telepath access by mapping to the given user name.

**Type**

`string`

**Environment Variable**

`SYN_AHA_AUTH_ANON`

<a id="conf-auth-passwd"></a>

#### auth:passwd

Set to <passwd> (local only) to bootstrap the root user password.

**Type**

`string`

**Environment Variable**

`SYN_AHA_AUTH_PASSWD`

<a id="conf-auth-passwd-policy"></a>

#### auth:passwd:policy

Specify password policy/complexity requirements.

**Type**

`object`

**Environment Variable**

`SYN_AHA_AUTH_PASSWD_POLICY`

<a id="conf-clone"></a>

#### clone

Bootstrap a clone from the AHA clone URL.

**Type**

`['string', 'null']`

**Environment Variable**

`SYN_AHA_CLONE`

<a id="conf-dmon-listen"></a>

#### dmon:listen

A config-driven way to specify the telepath bind URL.

**Type**

`['string', 'null']`

**Environment Variable**

`SYN_AHA_DMON_LISTEN`

<a id="conf-dns-name"></a>

#### dns:name

The registered DNS name used to reach the AHA service. This is required.

**Type**

`string`

**Environment Variable**

`SYN_AHA_DNS_NAME`

<a id="conf-health-sysctl-checks"></a>

#### health:sysctl:checks

Enable sysctl parameter checks and warn if values are not optimal.

**Type**

`boolean`

**Default Value**

`True`

**Environment Variable**

`SYN_AHA_HEALTH_SYSCTL_CHECKS`

<a id="conf-https-headers"></a>

#### https:headers

Headers to add to all HTTPS server responses.

**Type**

`object`

**Environment Variable**

`SYN_AHA_HTTPS_HEADERS`

<a id="conf-https-parse-proxy-remoteip"></a>

#### https:parse:proxy:remoteip

Enable the HTTPS server to parse X-Forwarded-For and X-Real-IP headers to determine requester IP addresses.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_AHA_HTTPS_PARSE_PROXY_REMOTEIP`

<a id="conf-https-port"></a>

#### https:port

A config-driven way to specify the HTTPS port.

**Type**

`['integer', 'null']`

**Environment Variable**

`SYN_AHA_HTTPS_PORT`

<a id="conf-limit-disk-free"></a>

#### limit:disk:free

Minimum disk free space percentage before setting the cell read-only.

**Type**

`['integer', 'null']`

**Default Value**

`5`

**Environment Variable**

`SYN_AHA_LIMIT_DISK_FREE`

<a id="conf-max-users"></a>

#### max:users

Maximum number of users allowed on system, not including root or locked/archived users (0 is no limit).

**Type**

`integer`

**Default Value**

`0`

**Environment Variable**

`SYN_AHA_MAX_USERS`

<a id="conf-nexslog-en"></a>

#### nexslog:en

Record all changes to a stream file on disk.  Required for mirroring (on both sides).

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_AHA_NEXSLOG_EN`

<a id="conf-onboot-optimize"></a>

#### onboot:optimize

Delay startup to optimize LMDB databases during boot to recover free space and increase performance. This may take a while.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_AHA_ONBOOT_OPTIMIZE`

<a id="conf-parent"></a>

#### parent

A telepath URL of our upstream/parent. This overrides AHA selection.

**Type**

`['string', 'null']`

**Environment Variable**

`SYN_AHA_PARENT`

<a id="conf-provision-listen"></a>

#### provision:listen

A telepath URL for the AHA provisioning listener.

**Type**

`['string', 'null']`

**Environment Variable**

`SYN_AHA_PROVISION_LISTEN`

<a id="conf-provision-ttl"></a>

#### provision:ttl

The number of seconds an unused provisioning or enrollment URL remains valid.

**Type**

`integer`

**Default Value**

`86400`

**Environment Variable**

`SYN_AHA_PROVISION_TTL`

<a id="conf-safemode"></a>

#### safemode

Boot the service in safe-mode.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_AHA_SAFEMODE`

<a id="conf-telepath-port"></a>

#### telepath:port

A config-driven way to specify the telepath listening port while inheriting the provisioned hostname and CA. Takes precedence over the port in dmon:listen.

**Type**

`['integer', 'null']`

**Environment Variable**

`SYN_AHA_TELEPATH_PORT`

<a id="autodoc-conf-axon"></a>

### Axon Configuration Options

<a id="conf-aha-admin"></a>

#### aha:admin

An AHA client certificate CN to register as a local admin user.

**Type**

`string`

**Environment Variable**

`SYN_AXON_AHA_ADMIN`

<a id="conf-aha-name"></a>

#### aha:name

The name of the cell service in the aha service registry.

**Type**

`string`

**Environment Variable**

`SYN_AXON_AHA_NAME`

<a id="conf-aha-network"></a>

#### aha:network

The AHA service network.

**Type**

`string`

**Environment Variable**

`SYN_AXON_AHA_NETWORK`

<a id="conf-aha-promotable"></a>

#### aha:promotable

Set to false to exclude this service from automatic leader selection when the leader demotes, including during a graceful shutdown. It does not prevent an explicit promotion.

**Type**

`boolean`

**Default Value**

`True`

**Environment Variable**

`SYN_AXON_AHA_PROMOTABLE`

<a id="conf-aha-provision"></a>

#### aha:provision

The telepath URL of the aha provisioning service.

**Type**

`['string', 'array']`

**Environment Variable**

`SYN_AXON_AHA_PROVISION`

<a id="conf-aha-servers"></a>

#### aha:servers

A list of telepath URLs for the aha service registry.

**Type**

`array`

**Environment Variable**

`SYN_AXON_AHA_SERVERS`

<a id="conf-auth-anon"></a>

#### auth:anon

Allow anonymous telepath access by mapping to the given user name.

**Type**

`string`

**Environment Variable**

`SYN_AXON_AUTH_ANON`

<a id="conf-auth-passwd"></a>

#### auth:passwd

Set to <passwd> (local only) to bootstrap the root user password.

**Type**

`string`

**Environment Variable**

`SYN_AXON_AUTH_PASSWD`

<a id="conf-auth-passwd-policy"></a>

#### auth:passwd:policy

Specify password policy/complexity requirements.

**Type**

`object`

**Environment Variable**

`SYN_AXON_AUTH_PASSWD_POLICY`

<a id="conf-dmon-listen"></a>

#### dmon:listen

A config-driven way to specify the telepath bind URL.

**Type**

`['string', 'null']`

**Environment Variable**

`SYN_AXON_DMON_LISTEN`

<a id="conf-health-sysctl-checks"></a>

#### health:sysctl:checks

Enable sysctl parameter checks and warn if values are not optimal.

**Type**

`boolean`

**Default Value**

`True`

**Environment Variable**

`SYN_AXON_HEALTH_SYSCTL_CHECKS`

<a id="conf-http-proxy"></a>

#### http:proxy

An aiohttp-socks compatible proxy URL to use in the wget API.

**Type**

`string`

**Environment Variable**

`SYN_AXON_HTTP_PROXY`

<a id="conf-https-headers"></a>

#### https:headers

Headers to add to all HTTPS server responses.

**Type**

`object`

**Environment Variable**

`SYN_AXON_HTTPS_HEADERS`

<a id="conf-https-parse-proxy-remoteip"></a>

#### https:parse:proxy:remoteip

Enable the HTTPS server to parse X-Forwarded-For and X-Real-IP headers to determine requester IP addresses.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_AXON_HTTPS_PARSE_PROXY_REMOTEIP`

<a id="conf-https-port"></a>

#### https:port

A config-driven way to specify the HTTPS port.

**Type**

`['integer', 'null']`

**Environment Variable**

`SYN_AXON_HTTPS_PORT`

<a id="conf-limit-disk-free"></a>

#### limit:disk:free

Minimum disk free space percentage before setting the cell read-only.

**Type**

`['integer', 'null']`

**Default Value**

`5`

**Environment Variable**

`SYN_AXON_LIMIT_DISK_FREE`

<a id="conf-max-bytes"></a>

#### max:bytes

The maximum number of bytes that can be stored in the Axon.

**Type**

`integer`

**Environment Variable**

`SYN_AXON_MAX_BYTES`

<a id="conf-max-count"></a>

#### max:count

The maximum number of files that can be stored in the Axon.

**Type**

`integer`

**Environment Variable**

`SYN_AXON_MAX_COUNT`

<a id="conf-max-users"></a>

#### max:users

Maximum number of users allowed on system, not including root or locked/archived users (0 is no limit).

**Type**

`integer`

**Default Value**

`0`

**Environment Variable**

`SYN_AXON_MAX_USERS`

<a id="conf-nexslog-en"></a>

#### nexslog:en

Record all changes to a stream file on disk.  Required for mirroring (on both sides).

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_AXON_NEXSLOG_EN`

<a id="conf-onboot-optimize"></a>

#### onboot:optimize

Delay startup to optimize LMDB databases during boot to recover free space and increase performance. This may take a while.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_AXON_ONBOOT_OPTIMIZE`

<a id="conf-safemode"></a>

#### safemode

Boot the service in safe-mode.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_AXON_SAFEMODE`

<a id="conf-telepath-port"></a>

#### telepath:port

A config-driven way to specify the telepath listening port while inheriting the provisioned hostname and CA. Takes precedence over the port in dmon:listen.

**Type**

`['integer', 'null']`

**Environment Variable**

`SYN_AXON_TELEPATH_PORT`

<a id="conf-tls-ca-dir"></a>

#### tls:ca:dir

An optional directory of CAs which are added to the TLS CA chain for wget and wput APIs.

**Type**

`string`

**Environment Variable**

`SYN_AXON_TLS_CA_DIR`

<a id="autodoc-conf-jsonstor"></a>

### JSONStor Configuration Options

<a id="conf-aha-admin"></a>

#### aha:admin

An AHA client certificate CN to register as a local admin user.

**Type**

`string`

**Environment Variable**

`SYN_JSONSTOR_AHA_ADMIN`

<a id="conf-aha-name"></a>

#### aha:name

The name of the cell service in the aha service registry.

**Type**

`string`

**Environment Variable**

`SYN_JSONSTOR_AHA_NAME`

<a id="conf-aha-network"></a>

#### aha:network

The AHA service network.

**Type**

`string`

**Environment Variable**

`SYN_JSONSTOR_AHA_NETWORK`

<a id="conf-aha-promotable"></a>

#### aha:promotable

Set to false to exclude this service from automatic leader selection when the leader demotes, including during a graceful shutdown. It does not prevent an explicit promotion.

**Type**

`boolean`

**Default Value**

`True`

**Environment Variable**

`SYN_JSONSTOR_AHA_PROMOTABLE`

<a id="conf-aha-provision"></a>

#### aha:provision

The telepath URL of the aha provisioning service.

**Type**

`['string', 'array']`

**Environment Variable**

`SYN_JSONSTOR_AHA_PROVISION`

<a id="conf-aha-servers"></a>

#### aha:servers

A list of telepath URLs for the aha service registry.

**Type**

`array`

**Environment Variable**

`SYN_JSONSTOR_AHA_SERVERS`

<a id="conf-auth-anon"></a>

#### auth:anon

Allow anonymous telepath access by mapping to the given user name.

**Type**

`string`

**Environment Variable**

`SYN_JSONSTOR_AUTH_ANON`

<a id="conf-auth-passwd"></a>

#### auth:passwd

Set to <passwd> (local only) to bootstrap the root user password.

**Type**

`string`

**Environment Variable**

`SYN_JSONSTOR_AUTH_PASSWD`

<a id="conf-auth-passwd-policy"></a>

#### auth:passwd:policy

Specify password policy/complexity requirements.

**Type**

`object`

**Environment Variable**

`SYN_JSONSTOR_AUTH_PASSWD_POLICY`

<a id="conf-dmon-listen"></a>

#### dmon:listen

A config-driven way to specify the telepath bind URL.

**Type**

`['string', 'null']`

**Environment Variable**

`SYN_JSONSTOR_DMON_LISTEN`

<a id="conf-health-sysctl-checks"></a>

#### health:sysctl:checks

Enable sysctl parameter checks and warn if values are not optimal.

**Type**

`boolean`

**Default Value**

`True`

**Environment Variable**

`SYN_JSONSTOR_HEALTH_SYSCTL_CHECKS`

<a id="conf-https-headers"></a>

#### https:headers

Headers to add to all HTTPS server responses.

**Type**

`object`

**Environment Variable**

`SYN_JSONSTOR_HTTPS_HEADERS`

<a id="conf-https-parse-proxy-remoteip"></a>

#### https:parse:proxy:remoteip

Enable the HTTPS server to parse X-Forwarded-For and X-Real-IP headers to determine requester IP addresses.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_JSONSTOR_HTTPS_PARSE_PROXY_REMOTEIP`

<a id="conf-https-port"></a>

#### https:port

A config-driven way to specify the HTTPS port.

**Type**

`['integer', 'null']`

**Environment Variable**

`SYN_JSONSTOR_HTTPS_PORT`

<a id="conf-limit-disk-free"></a>

#### limit:disk:free

Minimum disk free space percentage before setting the cell read-only.

**Type**

`['integer', 'null']`

**Default Value**

`5`

**Environment Variable**

`SYN_JSONSTOR_LIMIT_DISK_FREE`

<a id="conf-max-users"></a>

#### max:users

Maximum number of users allowed on system, not including root or locked/archived users (0 is no limit).

**Type**

`integer`

**Default Value**

`0`

**Environment Variable**

`SYN_JSONSTOR_MAX_USERS`

<a id="conf-nexslog-en"></a>

#### nexslog:en

Record all changes to a stream file on disk.  Required for mirroring (on both sides).

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_JSONSTOR_NEXSLOG_EN`

<a id="conf-onboot-optimize"></a>

#### onboot:optimize

Delay startup to optimize LMDB databases during boot to recover free space and increase performance. This may take a while.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_JSONSTOR_ONBOOT_OPTIMIZE`

<a id="conf-safemode"></a>

#### safemode

Boot the service in safe-mode.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_JSONSTOR_SAFEMODE`

<a id="conf-telepath-port"></a>

#### telepath:port

A config-driven way to specify the telepath listening port while inheriting the provisioned hostname and CA. Takes precedence over the port in dmon:listen.

**Type**

`['integer', 'null']`

**Environment Variable**

`SYN_JSONSTOR_TELEPATH_PORT`

<a id="autodoc-conf-cortex"></a>

### Cortex Configuration Options

<a id="conf-aha-admin"></a>

#### aha:admin

An AHA client certificate CN to register as a local admin user.

**Type**

`string`

**Environment Variable**

`SYN_CORTEX_AHA_ADMIN`

<a id="conf-aha-name"></a>

#### aha:name

The name of the cell service in the aha service registry.

**Type**

`string`

**Environment Variable**

`SYN_CORTEX_AHA_NAME`

<a id="conf-aha-network"></a>

#### aha:network

The AHA service network.

**Type**

`string`

**Environment Variable**

`SYN_CORTEX_AHA_NETWORK`

<a id="conf-aha-promotable"></a>

#### aha:promotable

Set to false to exclude this service from automatic leader selection when the leader demotes, including during a graceful shutdown. It does not prevent an explicit promotion.

**Type**

`boolean`

**Default Value**

`True`

**Environment Variable**

`SYN_CORTEX_AHA_PROMOTABLE`

<a id="conf-aha-provision"></a>

#### aha:provision

The telepath URL of the aha provisioning service.

**Type**

`['string', 'array']`

**Environment Variable**

`SYN_CORTEX_AHA_PROVISION`

<a id="conf-aha-servers"></a>

#### aha:servers

A list of telepath URLs for the aha service registry.

**Type**

`array`

**Environment Variable**

`SYN_CORTEX_AHA_SERVERS`

<a id="conf-auth-anon"></a>

#### auth:anon

Allow anonymous telepath access by mapping to the given user name.

**Type**

`string`

**Environment Variable**

`SYN_CORTEX_AUTH_ANON`

<a id="conf-auth-passwd"></a>

#### auth:passwd

Set to <passwd> (local only) to bootstrap the root user password.

**Type**

`string`

**Environment Variable**

`SYN_CORTEX_AUTH_PASSWD`

<a id="conf-auth-passwd-policy"></a>

#### auth:passwd:policy

Specify password policy/complexity requirements.

**Type**

`object`

**Environment Variable**

`SYN_CORTEX_AUTH_PASSWD_POLICY`

<a id="conf-dmon-listen"></a>

#### dmon:listen

A config-driven way to specify the telepath bind URL.

**Type**

`['string', 'null']`

**Environment Variable**

`SYN_CORTEX_DMON_LISTEN`

<a id="conf-health-sysctl-checks"></a>

#### health:sysctl:checks

Enable sysctl parameter checks and warn if values are not optimal.

**Type**

`boolean`

**Default Value**

`True`

**Environment Variable**

`SYN_CORTEX_HEALTH_SYSCTL_CHECKS`

<a id="conf-http-proxy"></a>

#### http:proxy

An aiohttp-socks compatible proxy URL to use Storm HTTP API.

**Type**

`string`

**Environment Variable**

`SYN_CORTEX_HTTP_PROXY`

<a id="conf-https-headers"></a>

#### https:headers

Headers to add to all HTTPS server responses.

**Type**

`object`

**Environment Variable**

`SYN_CORTEX_HTTPS_HEADERS`

<a id="conf-https-parse-proxy-remoteip"></a>

#### https:parse:proxy:remoteip

Enable the HTTPS server to parse X-Forwarded-For and X-Real-IP headers to determine requester IP addresses.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_CORTEX_HTTPS_PARSE_PROXY_REMOTEIP`

<a id="conf-https-port"></a>

#### https:port

A config-driven way to specify the HTTPS port.

**Type**

`['integer', 'null']`

**Environment Variable**

`SYN_CORTEX_HTTPS_PORT`

<a id="conf-layers-cache-size"></a>

#### layers:cache:size

Default nid cache size for new layers.

**Type**

`['integer', 'null']`

**Default Value**

`None`

**Environment Variable**

`SYN_CORTEX_LAYERS_CACHE_SIZE`

<a id="conf-limit-disk-free"></a>

#### limit:disk:free

Minimum disk free space percentage before setting the cell read-only.

**Type**

`['integer', 'null']`

**Default Value**

`5`

**Environment Variable**

`SYN_CORTEX_LIMIT_DISK_FREE`

<a id="conf-max-nodes"></a>

#### max:nodes

Maximum number of nodes which are allowed to be stored in a Cortex.

**Type**

`integer`

**Environment Variable**

`SYN_CORTEX_MAX_NODES`

<a id="conf-max-users"></a>

#### max:users

Maximum number of users allowed on system, not including root or locked/archived users (0 is no limit).

**Type**

`integer`

**Default Value**

`0`

**Environment Variable**

`SYN_CORTEX_MAX_USERS`

<a id="conf-nexslog-en"></a>

#### nexslog:en

Record all changes to a stream file on disk.  Required for mirroring (on both sides).

**Type**

`boolean`

**Default Value**

`True`

**Environment Variable**

`SYN_CORTEX_NEXSLOG_EN`

<a id="conf-onboot-optimize"></a>

#### onboot:optimize

Delay startup to optimize LMDB databases during boot to recover free space and increase performance. This may take a while.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_CORTEX_ONBOOT_OPTIMIZE`

<a id="conf-parent"></a>

#### parent

A telepath URL of our upstream/parent. This overrides AHA selection.

**Type**

`['string', 'null']`

**Environment Variable**

`SYN_CORTEX_PARENT`

<a id="conf-safemode"></a>

#### safemode

Enable safe-mode which disables crons, triggers, dmons, Storm package onload handlers, and view merge tasks.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_CORTEX_SAFEMODE`

<a id="conf-storm-interface-scrape"></a>

#### storm:interface:scrape

Enable Storm scrape interfaces when using $lib.scrape APIs.

**Type**

`boolean`

**Default Value**

`True`

**Environment Variable**

`SYN_CORTEX_STORM_INTERFACE_SCRAPE`

<a id="conf-storm-log"></a>

#### storm:log

Log Storm queries via system logger.

**Type**

`boolean`

**Default Value**

`False`

**Environment Variable**

`SYN_CORTEX_STORM_LOG`

<a id="conf-storm-log-level"></a>

#### storm:log:level

Logging log level to emit Storm logs at.

**Type**

`['integer', 'string']`

**Default Value**

`'INFO'`

**Environment Variable**

`SYN_CORTEX_STORM_LOG_LEVEL`

<a id="conf-telepath-port"></a>

#### telepath:port

A config-driven way to specify the telepath listening port while inheriting the provisioned hostname and CA. Takes precedence over the port in dmon:listen.

**Type**

`['integer', 'null']`

**Environment Variable**

`SYN_CORTEX_TELEPATH_PORT`

<a id="conf-tls-ca-dir"></a>

#### tls:ca:dir

An optional directory of CAs which are added to the TLS CA chain for Storm HTTP API calls.

**Type**

`string`

**Environment Variable**

`SYN_CORTEX_TLS_CA_DIR`
