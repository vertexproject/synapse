# Synapse Changelog

## v3.10.0 - 2026-12-18

<a id="v3-10-0-model-changes"></a>

### Model Changes

- Updated the `crypto:x509:cert:key` property to also accept `crypto:key:ecdsa`
  values.
- Updated the default display columns of `risk:attack`, `risk:compromise`, and
  `risk:extortion` to show `period.began` and `period.ended` instead of
  `period`.
- Updated the default display columns of `it:app:yara:rule` to `name`,
  `created`, `updated`, `creator:name`, and `text`.
- Added default display columns to authored activity, network flow, hosted file
  and URL, vulnerability exposure, and Sigma, Snort, and Suricata rule and
  match forms.
- Added deconfliction strategies to the `meta:reported` interface and to
  `doc:report`, `entity:contact`, `entity:motive`, `geo:place`, `it:hardware`,
  `it:software`, `ou:org`, `pol:country`, `risk:alert`, and `risk:vulnerable`.

<a id="v3-10-0-features-and-enhancements"></a>

### Features and Enhancements

- Added the `macro.grant` Storm command to set or revoke the permissions
  granted to a user or role on a macro.
- Updated form `display` columns to accept virtual properties, such as `.port`
  or `period.min`.
- Added the AHA `provision:ttl` configuration option, default 24 hours, after
  which unused provisioning and enrollment URLs expire and are removed.
  Existing URLs created before this release are removed on upgrade.
- Added support for Storm service and Telepath API methods to be marked
  readonly safe with `stormfunc(readonly=True)`, allowing them to be called
  from readonly Storm runtimes.
- Added AHA Telepath and HTTP APIs and the `synapse.tools.aha.revoke` tool to
  revoke a TLS certificate by fingerprint, and updated services to reject and
  close Telepath links which use a revoked certificate.
- Added `$lib.counter` Storm library for persistent sequential counters.
- Added the `deconflict` type option for guid forms and included each form's
  effective strategies in the model dictionary.
- Added the `selector` Storm `node:opts` option, which reports the interface or
  form name used to lift, pivot, or walk to each node.

<a id="v3-10-0-bugfixes"></a>

### Bugfixes

- Fixed the default STIX export configuration setting the `account_type` of
  every `inet:service:account` with a platform to `twitter`, rather than to the
  `:name` of the account's platform.
- Fixed the default STIX export configuration writing `null` `user_id` and
  `account_login` values for an `inet:service:account` without `:id` or
  `:username`. An account with neither exports its guid as `user_id`.
- Fixed `$view.merge()` merging deletions from a fork into the parent view when
  the user had a broad add or set permission (`node.prop.set`, `node.tag.add`,
  `node.data.set` or `node.edge.add`) but not the delete permission.
- Fixed `$view.wipeLayer()` removing deletions from a layer when the user had a
  broad delete permission (`node.prop.del`, `node.tag.del`, `node.data.del` or
  `node.edge.del`) but not the add or set permission.
- Fixed `$view.merge()` not applying `node.tag.del.<tag>` rules, including deny
  rules, to tag property deletions the same as when deleting the tag property
  directly.
- Fixed AHA clone URLs remaining usable after a completed clone.
- Fixed `synapse.tools.aha.del` and `$lib.aha.del` leaving the AHA leadership
  term of a service which failed during boot before registering, which made
  later services of its type follow a leader that did not exist.
- Fixed the `divert` command not being allowed in readonly Storm runtimes.
- Fixed calling a Telepath proxy method from a readonly Storm runtime raising
  an `AttributeError` instead of an `IsReadOnly` error.
- Fixed lifting nodes by the `.size` virtual property of an array property
  raising a `NoSuchVirt` error.
- Fixed `$lib.service.get()` not being allowed in readonly Storm runtimes.
- Fixed a Cortex failing to load an extended type or form at startup when it
  was based on, or named in its type options, one which sorted after it.
- Fixed `$lib.model.ext.addForm()` leaving part of an extended form in the data
  model when adding it failed.
- Fixed the message refusing to start a 3.x service on 2.x storage, which
  printed the Synapse version as a tuple.
- Fixed deleting a user not revoking the access of that user's open Telepath
  connections, running Storm queries, and Storm dmons.

<a id="v3-10-0-deprecations"></a>

### Deprecations

- Deprecated the `ssl_opts` argument to `$lib.crypto.jwt.verify()` in favor of
  the new `ssl` argument. It will be removed on or after 2027-02-01.

## v3.9.0 - 2026-12-08

<a id="v3-9-0-automatic-migrations"></a>

### Automatic Migrations

- Added a Cortex storage migration which sets `offline` to `false` on an
  existing Vertex Hub deployment registration.

<a id="v3-9-0-model-changes"></a>

### Model Changes

- Added the `:id` property to `plan:procedure:step`.
- Changed `$lib.infosec.mitre.attack.flow.ingest()` to model attack flows as
  `plan:procedure` nodes with `plan:procedure:step` and `plan:procedure:link`
  nodes, replacing `it:mitre:attack:flow`.
- Added default display columns to the RSA key, X.509 certificate, X.509 signed
  file, email message, hyperlink, Windows registry entry, and note forms.
- Added the `entity:removable`, `inet:service:creatable`, and
  `inet:service:removable` interfaces and the `entity:removed`,
  `inet:service:created`, and `inet:service:removed` forms. Updated
  `inet:service:emote` to implement the `inet:service:object` interface.
- Added default display columns to file mime metadata forms for images,
  documents, LNK files, and executables.
- Added default display columns to file exemplar, subfile, stored, system, and
  archive entry forms, and updated the `file:attachment` default display
  columns.
- Added the `risk:leak -(leaked)> meta:aggregate` edge.
- Added the `:created` property to the `inet:asn` and `inet:asnet` forms.

<a id="v3-9-0-features-and-enhancements"></a>

### Features and Enhancements

- Added the `synapse.tools.storm.pkg.load` tool, which loads a power-up zip
  file saved by `synapse.tools.storm.pkg.pull` into a Cortex.
- Added the `synapse.tools.storm.pkg.pull` tool, which saves a Vertex Hub
  power-up for a deployment as a zip file for transfer to an air-gapped Cortex.
- Added the `vertex.status` command and the `offline` key to the dictionary
  returned by `$lib.vertex.deployment`.
- Added the `--offline` option to `vertex.register` and the `offline` argument
  to `$lib.vertex.register()`, which store a key without contacting the Vertex
  Hub. The `$lib.vertex.packages` functions raise a `BadState` error on an
  offline Cortex.
- Updated guid dictionary constructors so a property given only by virtual
  property keys, such as `period.began`, matches existing nodes on those
  virtual properties rather than the whole value.
- Added `pushs` and `pulls` properties to `layer` objects to view and enable or
  disable Layer push and pull configurations, an `enabled` column to the
  `layer.push.list` and `layer.pull.list` commands, and an `enabled` key to the
  push and pull configs returned by `$layer.get()`.
- Improved performance of normalizing ASCII `inet:fqdn` values (including
  `inet:url` hosts and `inet:email` domains) and of generating their repr
  values.
- Added the `sort` Storm command to order up to 20,000 nodes by a property or
  expression.

<a id="v3-9-0-bugfixes"></a>

### Bugfixes

- Fixed `totalmem` in `getSystemInfo()` reporting available memory instead of
  total memory on Linux hosts without a cgroup memory limit.
- Fixed lifting, filtering, and dereferencing virtual properties, such as
  `:interfaces.size`, on runtime nodes like `syn:interface` and `syn:form`.
- Fixed first boot of a service under AHA only querying the first `aha:servers`
  URL when looking for a leader to clone from.
- Fixed the `min` and `max` commands raising a Python `TypeError` on values of
  different types.
- Fixed triggers owned by a deleted user raising errors on matching writes.
  They are now skipped and the skip is counted in the trigger errors.
- Fixed cloning a layer copying its push and pull configurations. Cloned layers
  no longer inherit the source layer's push or pull configurations.
- Fixed a bug where `$lib.inet.http` requests specifying a field with a SHA256
  hash required only `axon.wput`. They now also require `axon.get`, matching
  `$lib.axon.wput()`.
- Fixed tags beneath a `syn:tag` with `:isnow` set not being redirected when
  the child `syn:tag` already existed or the redirect target was itself
  redirected.

<a id="v3-9-0-improved-documentation"></a>

### Improved documentation

- Removed the mirrored layer section from the admin guide.

<a id="v3-9-0-deprecations"></a>

### Deprecations

- Deprecated the `inet:service:emote` properties provided only by the
  `inet:service:action` interface.

## v3.8.0 - 2026-11-20

<a id="v3-8-0-automatic-migrations"></a>

### Automatic Migrations

- Migrated `inet:url` nodes stored with an invalid value or incorrect
  properties by earlier versions of Synapse. Nodes which cannot be repaired are
  removed and recorded in the `model_3_2_0:nodes` queue.
- Added a model migration which removes `it:cloud:host:parent` values that are
  not `it:host` nodes, saving each one as `_migrated:it:cloud:host:parent` node
  data.
- Added a storage migration which changes the stored deprecation info of
  extended properties to `true` or `false`, according to whether the earlier
  value was truthy, when it is not valid.

<a id="v3-8-0-model-changes"></a>

### Model Changes

- Updated `inet:service:account` and `inet:service:resource` to implement the
  `risk:exploitable` interface.
- Added default display columns to crypto currency, document reference and
  report, motive, file, place, service account and platform, YARA rule, source,
  planning, and country forms.
- Added default display columns to most forms that implement the
  `it:host:event` interface.
- Added `:issuer` and `:issuer:name` properties to the `econ:security` form.
- Updated `econ:lineitem:item` to allow `entity:title` and `mat:spec` values.
- Added the `:family` property to `ou:contest`.
- Updated `biz:rfp` to implement `meta:causal`.
- Added the `risk:theft -(stole)> meta:aggregate` edge.
- Added the `meta:revocable` interface and the `entity:revoked` form. Updated
  `entity:achieved` to implement `meta:revocable`.
- Added the `ou:opening:location` form.
- Added the `file:system:posix:entry` form.
- Added the `:line`, `:offset`, and `:replaced` properties to the
  `inet:service:comment` form.
- Added the `crypto:hash:lm` and `crypto:hash:ntlm` forms.
- Updated the `ou:team` form to implement the `entity:actor` interface.
- Added the `:place:address:state` property to the `geo:locatable` interface.
- Added default display columns to the `entity:goal:financial`,
  `entity:goal:people`, `it:software`, and `risk:attack` forms, and updated the
  default display columns for the `entity:campaign`, `entity:goal`,
  `risk:compromise`, `risk:extortion`, `risk:leak`, and `risk:theft` forms.
- Added default display columns to the `entity:relationship`, `it:hardware`,
  and `meta:cluster` forms, and updated the default display columns for the
  `ind:industry`, `meta:technique`, `risk:mitigation`, and `risk:vuln` forms.
- Added the `it:host:identifier` interface and updated `it:adid` to implement
  it.
- Added the `:phone` property to the `it:sim:card` form.
- Added the `:identifiers` property to the `it:host` form.
- Added the `:client:thread` and `:server:thread` properties to the
  `inet:proto:link` interface.
- Updated the `econ:security` form to implement the `meta:havable` interface.
- Added the `:value` property to the `entity:owned` form.
- Added the `entity:goal:financial` and `entity:goal:people` forms, which
  record the `:target` and `:actual` values of a goal.
- Added the `:models` property to the `tel:mob:tac` form.
- Updated the `doc:contract` form to implement the `econ:budgetable` interface.
- Added the `:recipient` and `:recipient:name` properties to the
  `entity:contributed` form.
- Added the `:country` property to the `transport:sea:vessel` and
  `transport:air:tailnum` forms.
- Added the `meta:observable` interface to the `it:softwarename` form.
- Added `:name` to the `doc:requirement` form.
- Added `:desc` to the `ou:promotable` interface.
- Added the `:memo` property to the `econ:payment` form.
- Added the `:exe` and `:sandbox:file` properties to the `it:exec:command` and
  `it:exec:thread` forms, and the `:sandbox:file` property to the
  `it:exec:proc` form.
- Added the `:exe` and `:sandbox:file` properties to the `it:host:event`
  interface.

<a id="v3-8-0-features-and-enhancements"></a>

### Features and Enhancements

- Improved the performance of parsing ISO 8601 and digit only `time` values.
- Added the `$lib.storm.lint` library and the `storm.lint` command to lint
  Storm code from Storm.
- Added the `$lib.model.migration.s.model_3_2_0` Storm library to list, print,
  and repair nodes quarantined by the 3.2.0 model migration.
- Added support for answering `$lib.input` requests to the Storm CLI. Replies
  are not saved to the Storm CLI history.
- Added the `$lib.input` Storm library to request input from the caller of a
  Storm query.
- Changed Telepath errors to name the remote endpoint, including the address an
  `aha://` URL resolved to. Failed connections now raise `LinkErr` instead of
  `OSError` subclasses, and `$lib.telepath.open` raises it instead of
  `StormRuntimeError`.
- Added an `interface` key to Storm command `cmdinputs` entries to declare the
  interfaces of the nodes a command accepts.
- Added support for JSON Lines (`.jsonl`) manifests to the `stormcov` `--storm-
  manifests` option.
- Added `$lib.view.hook` APIs to manage Storm hooks that run when views are
  created, merged, or deleted.
- Added a repeatable `--manifest` option to `synapse.tools.storm.lint` to lint
  Storm queries listed in JSON or JSON Lines (`.jsonl`) manifests.
- Updated `synapse.tools.cortex.docmodel` to show deprecated properties and
  their scheduled removal.
- Added Cortex HTTP APIs (`/api/v3/vault/*`) and Telepath APIs for listing,
  getting, adding, modifying, and deleting vaults without Storm.
- Added support for a removal date or version on deprecated model properties,
  which is included in the deprecation warning.
- Added a `courses` field to the Storm package schema which allows power-ups to
  embed training content.

<a id="v3-8-0-bugfixes"></a>

### Bugfixes

- Fixed the Cortex permission definitions to declare `graph` and `graph.add`,
  the permissions checked when adding a graph projection.
- Fixed a bug where growing the LMDB map part way through a transaction could
  silently lose rows from earlier batched writes, when the code that made them
  reused its list of rows for a later batch.
- Changed the `$modconf` of an imported Storm module to be read-only, including
  nested dictionaries and lists. Attempting to modify it now raises a
  `StormRuntimeError`. Use `$lib.copy()` to get a mutable copy.
- Fixed Telepath URL reconstruction dropping the brackets around IPv6 hosts and
  not escaping special characters in the user name and password.
- Fixed graceful leadership handoff (`Cell.handoff()`,
  `synapse.tools.service.promote`) diverging the Nexus logs. A write forwarded
  by a mirror that is promoted before it completes now raises `LinkErr` instead
  of hanging.
- Fixed an issue where deleting an extended form or property could cause
  `delnode`, `<- *`, and `$lib.model.ext.delForm()` to fail until the Cortex
  was restarted.
- Fixed `prop:set` triggers accepting a property name that Storm parses as a
  virtual property, such as `inet:fqdn.created`.
- Fixed child forms using the interface definition of a property their parent
  form declares, rather than the parent form declaration.
- Fixed `$lib.model.ext.addFormProp()` and `$lib.model.ext.addTagProp()`
  rejecting names with a part that starts with a digit, such as `_iso:3166`.
  Changed extended prop and tag prop names to reject `.`, and
  `$lib.model.ext.addExtModel()` to check names the same way.
- Fixed an issue where `inet:url` stored the host of Windows WebDAV `file` URLs
  such as `file://1.2.3.4@80/x` or `file://host@SSL@443/x` as `:username`.
- Fixed an issue where `inet:url` did not end the host at a `#`, so an `@` in
  the fragment set the wrong `:host` and `:username`.
- Fixed an issue where `inet:url` dropped the UNC slashes from `file` URLs that
  include a username or password.
- Fixed an issue where `inet:url` accepted URLs with a username or password but
  no host, such as `file://user@/x`.
- Fixed `inet:url` accepting values without a valid scheme, such as
  `//www.example.com/a?u=https://example.org`, and taking `:proto` and the host
  from a URL embedded in the path or query.
- Fixed `inet:url` normalization accepting malformed URLs such as
  `http://///foo.com/x`.
- Fixed `int` types rejecting all-zero strings such as `00`, which prevented
  creating `tel:mob:imei` nodes with an all-zero serial.
- Fixed `@=` filters on time values raising an error when a node had an ongoing
  (`*`) time. They now match the same nodes as the equivalent lift.
- Fixed Storm lifts and filters on ival `.min`, `.max`, and `.duration`
  disagreeing about `?` and `*`. Ordered time comparisons no longer match `?`
  against a known time, and comparing a `time` with `*` no longer raises an
  error.
- Fixed an issue where hour-only offsets, `UTC`/`GMT` prefixed offsets, and
  parenthesized time zone abbreviations in `time` values were ignored instead
  of being applied.
- Fixed an issue where `time` values containing unrecognized text, such as
  `AM`/`PM`, a time zone name like `America/New_York`, or an unpadded date,
  were stored with a wrong value. These now raise a `BadTypeValu` error.
- Fixed layer row APIs and `getPropValues()` returning wrong durations for ival
  values using `?` or `*`, and array lifts on non-unique ival arrays missing
  those nodes.
- Fixed LMDB slabs reopening with a smaller map than their tracked size, which
  caused a stall on the first write after a restart and false `DbOutOfSpace`
  errors for slabs at their `maxsize`.
- Fixed an issue which caused garbage collection cycles to delay cleanup during
  node editing.
- Fixed `$lib.vault.update` storing permissions for users or roles that do not
  exist. It now raises `NoSuchUser` or `NoSuchRole` for a new or changed entry.
- Fixed `$lib.vault.update` overwriting a concurrent change to the vault
  permissions when the update did not change them.
- Updated `$lib.time.format()` and `$lib.time.parse()` to raise a `BadArg`
  error when the format is `(null)`, instead of using the string `None`.
- Fixed missing argument type coercion in Storm APIs such as `$lib.view.get()`,
  `$lib.trigger.get()`, and `$lib.time.format()`, which could raise a Python
  `ValueError` instead of the expected Storm error.
- Fixed `=` lifts and `<=` lifts and filters using a wildcard time value (e.g.
  `:time=2021/05/13*`) also matching the first instant after the wildcard
  window.
- Fixed nondeterministic ordering of the types returned for poly properties.

<a id="v3-8-0-notes"></a>

### Notes

- Updated the minimum allowed version of the `oauthlib` library to 4.0.0.
- Updated the Docker images to Python `3.14.10`.
- Updated the warning for setting a deprecated model property to remove the "or
  using a deprecated type" wording.

<a id="v3-8-0-improved-documentation"></a>

### Improved documentation

- Fixed the data model reference showing an internal type name instead of the
  actual type of nearly every property.
- Clarified in the devops guide which changes are, and are not, flag day
  releases.
- Added documentation for the Cortex `/api/v3/mcp` HTTP API endpoint.

<a id="v3-8-0-deprecations"></a>

### Deprecations

- Deprecated the `entity:contributed:campaign` property in favor of
  `:recipient`. It will be removed on or after 2027-01-01.
- Deprecated `SynTest.asyncraises()` and `SynTest.agenraises()`; use
  `SynTest.raises()` as a context manager instead. They will be removed on
  2026-12-31.
- Deprecated the `it:os:windows:service:exe` and
  `it:os:windows:service:sandbox:file` properties, and the same properties on
  extended model forms that inherit them from the `it:host:exec` interface.
  They will be removed on or after 2027-01-01.

## v3.7.0 - 2026-10-23

<a id="v3-7-0-automatic-migrations"></a>

### Automatic Migrations

- Added a model migration which converts stored `bool` property and tag
  property values to `true`/`false`.

<a id="v3-7-0-model-changes"></a>

### Model Changes

- Added the `tel:txtmesg` form, which extends `inet:service:message` with the
  phone numbers of the sender and recipients.
- Added the `entity:pronoun` type and the `:pronouns` property to the
  `entity:singular` interface.
- Added the `:severity` and `:priority` properties to the `meta:rule` form and
  the `:severity` property to the `base:matched` interface.
- Added the `doc:requirement:type:taxonomy` taxonomy and the
  `doc:requirement:type` property.
- Changed the `bool` type to normalize values to `true`/`false` rather than
  `1`/`0`.

<a id="v3-7-0-features-and-enhancements"></a>

### Features and Enhancements

- Added the `S016` `storm.lint` rule, which reports printing an HTTP response
  or `$lib.axon.wget()` result that includes the request headers.
- Added a `reverse` option to `$lib.model.migration.loop()` to run `onview` for
  child views before their parents.
- Added a `timeout` option to `$lib.task.list()`, `$lib.task.kill()`, and the
  `task.list` and `task.kill` commands.
- Added `$lib.model.migration.loop()` to run Storm migration callbacks across
  every view, and every layer which is not the write layer of a view, warning
  and continuing when one is deleted or read-only.
- Changed the Synapse docker images to drop privileges with `setpriv` and set
  `no_new_privs`, including when the container is started as a non-root user.
  Services in images started as a non-root user can no longer gain privileges
  from file capabilities or setuid binaries. The images no longer include
  `gosu`.
- Storm runtime errors logged by the Cortex no longer include a traceback.
- Added a `storm_lint` tool to the Cortex MCP server which lints a Storm query
  with the configurable Storm linting rules, checking form and property names
  against the Cortex data model.
- Added `pkg.del --uninstall` and `$lib.pkg.del(uninstall=(true))` to run a
  package uninstall routine and remove its variables, state, queues and vaults,
  with `--uninstall-keep` to preserve items. Added `$lib.pkg.status()`.
- Added `$lib.cortex.provides()` to retrieve the packages the Cortex innately
  provides to power-ups.

<a id="v3-7-0-bugfixes"></a>

### Bugfixes

- Fixed `$lib.exit()` in a `$lib.markdown` storm block query ending the query
  that built or refreshed the block.
- Fixed `$lib.markdown` print blocks logging a duplicate error to the Cortex
  log when their query fails.
- Fixed `inet:fqdn` normalization not lowercasing some non-ASCII letters on
  Python 3.14.8 and later.
- Fixed the `--load-pkg` option of `mdstorm-setup` not waiting for package
  `inits` to complete when the package has no `onload`.
- Fixed an issue which caused lifting a form which has child forms by a guid
  constructor dictionary containing nested `$as` keys to raise a `BadTypeValu`
  error.
- Fixed `vault.set.perm` rejecting `--level deny` and naming the wrong option
  in its help examples and in its error when a `--role` is not found.
- Fixed a Storm package's running onload task not being cancelled when the
  package is deleted or re-added.

<a id="v3-7-0-notes"></a>

### Notes

- Updated the allowed versions of the `aiohttp-socks`, `pygments`, and `xxhash`
  libraries.
- Removed `libffi-dev` from the Synapse Docker images.
- Updated the Docker images to Python `3.14.8`.

<a id="v3-7-0-improved-documentation"></a>

### Improved documentation

- Added a Storage Requirements section to the devops guide, and updated the
  deployment guide to match, which documents network filesystems as unsupported
  for service storage and requires the `vm.dirty_expire_centisecs` and
  `vm.dirty_writeback_centisecs` sysctls.
- Added a Storm guide for vaults covering scopes, permissions, how a vault is
  found, and use from privileged modules.

## v3.6.0 - 2026-10-13

<a id="v3-6-0-model-changes"></a>

### Model Changes

- Added the `:funding:type`, `:funding:reloadable`, `:network` and
  `:network:name` properties to the `econ:pay:card` form.
- Added the `entity:authored` form to record an actor authoring an item, such
  as software.
- Updated `meta:story` to display its title, version and creator by default.

<a id="v3-6-0-features-and-enhancements"></a>

### Features and Enhancements

- Added a `--storm-manifests` option to `stormcov` for measuring Storm listed
  in JSON manifests, such as Storm embedded in TypeScript. An entry which names
  a `site` is credited only to the call site its query marks.
- Added the `synapse.tools.storm.lint` tool to lint Storm code.
- Added `class` entries to Storm package `apidefs`, documenting a class a
  module exports and its methods.

<a id="v3-6-0-bugfixes"></a>

### Bugfixes

- Fixed an issue which caused list guid constructors to ignore the
  deconfliction normalization of typed values.
- Fixed an issue which caused `Axon.get()`, `Axon.unpack()`,
  `$lib.axon.read()`, `$lib.axon.unpack()`, and HTTP `Range` downloads from
  `/api/v3/axon/files/by/sha256/<sha256>` to return bytes from the previous
  chunk when the offset was a multiple of 16 MiB.
- Fixed an issue which caused the `inet:ip` unsupported IP version error to
  omit the version.
- Fixed the boot error for an unreachable AHA server to list the configured
  `aha:servers` URLs.
- Fixed `demote()` API calls failing when two mirrors are at the same Nexus
  index, and changed it to try the most current mirror first.

<a id="v3-6-0-improved-documentation"></a>

### Improved documentation

- Updated the `time` section and added a `timeprecision` section to the Storm
  type-specific behavior guide.
- Updated the `aha:promotable` configuration description to say it only
  excludes a service from automatic leader selection during demotion.

## v3.5.0 - 2026-10-08

<a id="v3-5-0-flag-day"></a>

### Flag Day

[What is a flag day?](https://hub.vertex.link/docs/synapse/latest/devopsguide.md#devops-task-flagday)

- The Cortex and Optic must be updated together. The packed node format
  changed, so a mismatched Optic cannot correctly render nodes from the Cortex.
  Code which consumes packed nodes from the raw Storm APIs may also require
  adjustment.

<a id="v3-5-0-model-changes"></a>

### Model Changes

- Added the `:name` property to the `econ:exchange` form.
- Added the `:website` property to the `meta:award` form.
- Added the `biz:listing -(used)> inet:service:platform` edge.
- Added the `:vehicle` property to the `transport:air:telem` form.
- Added the `:deprecated` property to the `doc:document` interface.
- Updated the `it:hardware` form to implement the `meta:reported` interface,
  adding properties such as `:id`, `:names` and `:reporter`.

<a id="v3-5-0-features-and-enhancements"></a>

### Features and Enhancements

- Added `$lib.infosec.cvss.metricsToVect()` to build a normalized CVSS vector
  string from a dictionary of metrics.
- Added the Storm `exec` block, which runs a query once like an `init` block
  without yielding its nodes into the pipeline. `exec` is now a reserved Storm
  keyword and can no longer be used as, or as the first segment of, a command
  name.
- Added the recent commit history of each LMDB slab to the `getDiagInfo()` API
  response.
- Improved performance of `$lib.pkg.has()` by no longer copying the package
  definition.
- Updated `$lib.spooled.set()` to accept typed values.
- Added `$view.insertChildFork()` Storm API to insert a new View between a View
  and all of its child Views.
- Updated the Axon `readlines()` and `csvrows()` APIs to parse files within the
  Axon process rather than spawning a process for each call. A line longer than
  128 MiB now raises a `BadDataValu` error.
- Updated Storm function and method call errors to quote the parameter name.
- Added coverage measurement of Storm embedded in `.py` and `.yaml` files to
  `stormcov` by default.
- Updated Storm objects such as `pipe`, `inet:http:socket` and `crypto:rsa:key`
  to print a readable summary.
- Added a `--split` option to `mdstorm` fences which renders the query as its
  own code block, without the `storm>` prompt, ahead of its output labeled
  `Output:`.
- Added support for declaring a type on Storm function and method parameters
  using `as`, which normalizes the value provided by the caller and raises an
  error when it does not norm.
- Added support for user defined classes in Storm using the `class` and
  `method` keywords, including single inheritance, `__storm_init` and
  `__storm_fini` lifecycle methods, and private `__` prefixed members.
- Updated the Storm CLI and `mdstorm` output to display virtual properties,
  meta properties, and light edge counts. Added a `--hide-edges` flag to the
  `mdstorm` directives.
- Added the `$lib.markdown` Storm library for building and editing markdown
  documents, including blocks whose content comes from a Storm query and which
  can rebuild themselves.

<a id="v3-5-0-bugfixes"></a>

### Bugfixes

- Fixed `$lib.vertex.packages.install` not verifying the code signature of a
  package before installing it.
- Fixed a bug where an exception raised while a mirror applied a forwarded
  write returned the mirror loop's own running frame in its traceback, which
  could stop the mirror loop if the caller cleared the traceback frames.
- Fixed `$lib.auth.roles.get()` and `$lib.auth.users.get()` raising a Python
  error when given a null or non-string iden.
- Fixed an issue which caused `$lib.aha.callPeerApi()` and
  `$lib.aha.callPeerGenr()` to return duplicate results and call each peer
  twice when run against an AHA follower.
- Fixed an issue which caused `$lib.dmon.bump()`, locking or unlocking a user,
  or restarting the Cortex to restart a stopped Storm dmon, which
  `$lib.dmon.stop()` could then no longer stop.
- Fixed an issue which caused AHA mirrors to be missing from the AHA service
  registry and unresolvable by their `aha:name`.
- Fixed `prop:set` triggers on a property firing repeatedly when an interface
  `prop:set` trigger also matched it.
- Fixed duplicate nodes returned when lifting by an interface a form inherits
  through more than one path, and fixed deleting an extended form with such
  interfaces.
- Fixed `mdstorm` adding a trailing blank line to a Storm block whose output
  ended with an empty line.
- Fixed the Storm CLI reporting query execution time in the wrong units.
- Updated `$lib.inet.http` error logs to sanitize URLs.
- Fixed Storm command loading swallowing `CancelledError`.
- Fixed an issue where setting the `precision` virtual property on a `time`
  property whose type sets `ismin` or `ismax` did not truncate the value.
- Fixed `$lib.time.fromunix()` raising uncatchable errors for non-numeric or
  non-finite values; it now raises `BadArg`.
- Fixed `$lib.repr()` raising `BadArg` when passed a node, or a property or tag
  value such as `:seen`.
- Fixed `synapse.utils.stormcov` intermittently dropping all coverage for a
  Storm query.
- Fixed filters which use a full form or property name with a meta property or
  a `type` virtual property.
- Fixed a Cell waiting on AHA provisioning discovery or for a
  `SYN_PROVISION_FOLLOWER` leader logging its warning on every retry instead of
  once every 60 seconds.
- Fixed MCP server sessions expiring after about 3.6 seconds idle instead of
  one hour, and Storm cursors after about 0.3 seconds instead of five minutes.
- Fixed forks of a View returning stale nodes after the View's layers were
  changed with `$view.set(layers, ...)`.
- Fixed `$view.insertParentFork()` allowing a View which is merging to be
  re-parented.
- Fixed `$lib.vars.<name> = $lib.undef` not removing a variable from the parent
  scope when run in a sub-query.
- Fixed documentation content being wrapped in blockquotes, and changed
  generated notes and warnings to use alert blocks.
- Fixed the Axon HTTP upload API starting an upload in the Axon for a request
  which was denied.
- Updated Cortex Storm, Telepath, and HTTP APIs which use the Axon to raise a
  `TimeOut` error after waiting 300 seconds for the Axon, instead of waiting
  indefinitely.
- Fixed the data model docs not listing edges a form gets from its interfaces
  or parent forms.
- Fixed a multi-line `mdstorm --fail` fence failing the doc build with an
  unhandled warning.
- Fixed AHA clone enrollment over unicast provisioning discovery to parent the
  new AHA off the current leader rather than the mirror which received the
  request.
- Fixed provisioning of a service which sets `SYN_PROVISION_HOST` when the AHA
  server it names is a demoted mirror. Multicast discovery requests are still
  serviced only by the leader AHA.
- Updated the packed node to include the missing repr values for its virtual
  properties when the `repr` node option is set.

<a id="v3-5-0-notes"></a>

### Notes

- Removed the deprecated `.value` virtual property.
- Moved the info for a node's own value into a `valuinfo` key in the packed
  node.

<a id="v3-5-0-improved-documentation"></a>

### Improved documentation

- Updated the `duration` section of the Storm type-specific reference to cover
  accepted input formats, special values, and arithmetic behavior.
- Added an Extended Model page to the Storm library documentation with working
  examples for `$lib.model.ext`, and fixed the extended model examples in the
  admin guide.
- Fixed the Extended HTTP API path in the devops guide; it is `/api/ext/*`, not
  `/api/etx/*`.
- Added a `Flag Day Releases` section to the Synapse devops guide.
- Fixed Synapse doc cross-links to Storm libraries and types which displayed
  the raw anchor id as their text.

<a id="v3-5-0-deprecations"></a>

### Deprecations

- Deprecated the `dyncall()` and `dyniter()` Cell and telepath APIs; they will
  be removed on 2027-01-01.

## v3.4.0 - 2026-09-28

<a id="v3-4-0-model-changes"></a>

### Model Changes

- Updated the `it:sec:cwe` form to implement the `meta:observable` interface,
  adding the `:seen` property.
- Added the `auth:apikey` form to model API keys.

<a id="v3-4-0-features-and-enhancements"></a>

### Features and Enhancements

- Added `$lib.pkg.docs.list()` and `$lib.pkg.docs.get()` to read a Storm
  package's documentation.
- Added the `synapse.tools.utils.optimize` tool, which precompiles Python
  bytecode and the Storm grammar parser cache for a Python install, and
  verifies them with `--check`.
- Services in the Docker images now start faster, with their Python code and
  the Storm query parser precompiled.
- `Cortex.getStormDocs()` and `getModelDict()` now cache their results,
  invalidating on the events that change them.
- `pkg.docs` now lists a package's documents and takes a document name (path,
  stem, or title) to display just that one.

<a id="v3-4-0-bugfixes"></a>

### Bugfixes

- Fixed Synapse CLI tools exiting with code 1 for `--help`. They now exit 0 for
  `--help` and 2 for invalid arguments.
- Fixed guid constructors and `$lib.lift.byPropsDict` missing an existing node,
  and creating a duplicate, when a case insensitive property such as `:name`
  differed only in case.

<a id="v3-4-0-notes"></a>

### Notes

- The `ParserExit` exception raised by `synapse.lib.cmd.Parser` now carries its
  exit code in the `exitcode` key instead of `status`.

## v3.3.0 - 2026-09-22

<a id="v3-3-0-model-changes"></a>

### Model Changes

- Added the `proj:project:id` property to record the ID of a project in its
  tasking system.
- Added the `it:exec:pipe:del`, `it:exec:pipe:read`, and `it:exec:pipe:write`
  forms to model named pipe activity.
- Updated the `geo:name` and `entity:name` forms to implement the
  `meta:observable` interface.
- Added the `it:os:windows:task` form to model Windows Scheduled Task entries.

<a id="v3-3-0-features-and-enhancements"></a>

### Features and Enhancements

- Added a `follows` column to `aha.svc.mirror` and `synapse.tools.aha.mirror`
  which displays the service that each mirror group member replicates from.
- The `aha.svc.mirror` command and the `synapse.tools.aha.mirror` tool now
  report the holder of the AHA leadership term, flagging when it is offline or
  is not the service actually running as leader.
- Updated API key generator to use the prefix `syn-`. Existing API keys without
  the `syn-` prefix will continue to function.
- A doc build now writes its own `docs.sha256` manifest, so
  `synapse.tools.storm.pkg.doc` produces the file the build already consulted
  to decide whether a page could be reused.
- Added `--https-ca-dir`, `--https-noverify`, and `--https-proxy` options to
  `synapse.tools.storm.pkg.gen`, so `--push` may target a Cortex HTTP API URL
  with a user API key.
- Updated Storm `lookup` mode to resolve the input tokens it could not scrape
  through the `search` Storm interface.

<a id="v3-3-0-bugfixes"></a>

### Bugfixes

- Fixed an issue with documentation where links pointing to Synapse code and
  example files were pointing to the incorrect branch.
- Fixed a bug where the `stats.countby` Storm command could raise a `TypeError`
  when using `--by-name` to sort a tally which contained a mix of numeric and
  non-numeric values.
- Fixed an issue where `aha.svc.mirror --wait` and `synapse.tools.aha.mirror
  --wait` silently did nothing when the group had no active leader or a member
  was unreachable.
- Fixed an issue where `aha.svc.mirror` and `synapse.tools.aha.mirror` reported
  a mirror group as being in sync when no member of the group responded.
- Fixed an issue where `aha.svc.list --nexus` displayed no nexus offset.
- Fixed an issue where `synapse.tools.aha.mirror` displayed no nexus offset for
  mirror group members.
- Fixed an issue where `aha.svc.mirror` displayed no nexus offset for mirror
  group members.
- Fixed an issue where referencing `#(mytag).precision` raised a `TypeError`
  rather than `NoSuchVirt`, since a tag interval carries only the `.min`,
  `.max`, and `.duration` virtual properties.
- Fixed an issue where filtering nodes by a tag interval virtual property such
  as `+#(mytag).max` raised an error when the inbound nodes did not have the
  tag or the tag had no timestamps.
- Edge walk operations now match nodes whose form inherits from the specified
  form or property.
- Fixed a bug where the Storm `<- *` refs in pivot did not traverse a reference
  made by a virtual property of a node's primary property.
- Fixed an issue where `storm.exec` and `$lib.storm.eval()` did not honor the
  `storm:log` and `storm:log:level` configuration options.
- Fixed a bug where a `synapse.lib.process.spawn()` timeout raised
  `AttributeError` instead of `TimeoutError` if it fired before the subprocess
  started.
- Fixed an issue where removing a tag or tagprop tombstone did not remove the
  tombstones on the parent tags.

<a id="v3-3-0-notes"></a>

### Notes

- Added `synapse.tools.utils.docmanifest`, which reconciles a doc bundle's
  `docs.sha256` against what is on disk without rebuilding it.

<a id="v3-3-0-improved-documentation"></a>

### Improved documentation

- The `acme-hello` example Rapid Power-Up now ships a documentation bundle, and
  the Rapid Power-Up development guide covers how a package's `docs` directory
  is built and stored.

## v3.2.0 - 2026-09-11

<a id="v3-2-0-model-changes"></a>

### Model Changes

- Updated the `biz:product` form to implement the `biz:manufactured` interface,
  which adds the `:model` property.
- Updated the `inet:http:cookie` form to implement the `meta:usable` interface.
- Removed the unused `:univ` property from the `syn:prop` runt form.
- Added the `it:app:sigma:rule` and `it:app:sigma:matched` forms.
- Added the `:edition` property to the `syn:cmd` form, set for a Storm command
  whose definition declares an edition and left unset otherwise.

<a id="v3-2-0-features-and-enhancements"></a>

### Features and Enhancements

- Added the `*min` and `*max` conditional edit operators, which set a property
  to the minimum or maximum of its current and provided values. Supported on
  properties, virtual properties, and tag timestamps.
- Added a Cortex log message when a Storm package is loaded or unloaded,
  including the package name and version as structured log fields.
- Updated the Storm `help` command to format output using Markdown instead of
  RST.
- Added a `$query.text` property to the `storm:query` type to allow retrieving
  the Storm text of an embedded query.
- Added the ability for a Storm library, type, or command to declare the
  edition which provides it, and reported that `edition` from the Cortex APIs
  and the generated Storm reference.
- Added a new Storm API, `$lib.model.migration.fuse()`, to merge one node into
  another node and delete the source node. The two nodes must be the same form
  or one form must inherit from the other. This requires global admin
  permissions and operates on the entire Cortex.
- Added a default `User-Agent` identifying the service and its version to the
  outbound HTTP requests Synapse services make, including Storm's
  `$lib.inet.http` and `$lib.axon.wget`/`wput` calls, JWKS and OAuth token
  fetches, and backup-restore-from-URL downloads. A `User-Agent` supplied by
  the caller takes precedence, and persists across a Storm request forwarded to
  the Axon.
- Added `$lib.inet.http.useragent` to Storm, which returns the Cortex's default
  outbound HTTP `User-Agent` so a caller may build on it rather than replace
  it.
- Updated the default `User-Agent` the Storm `wget` command sends from
  `Chrome/92` to `Chrome/148`. Pass `--headers` to set your own headers, or
  `--no-headers` to skip the command's defaults -- in which case the request
  carries the Cortex's own default `User-Agent`.
- Added line numbers to `mddocs` doc build validation failures.
- Added `$lib.view.get().getTagCount()` to count the tag rows in a View for a
  given tag and optional form.

<a id="v3-2-0-bugfixes"></a>

### Bugfixes

- Fixed a bug where edits in a forked view could fire extra triggers in some
  cases when adding or removing tombstones.
- Storm expression arithmetic on a typed value now operates on the underlying
  value rather than converting it to a `number`, so `/` on an integer type such
  as `time` is integer division. Values stored as `hugenum` still produce a
  `number`.
- Fixed a bug where `$lib.axon.wput()` confirmed only the `axon.get` permission
  before sending a file from the Axon to a caller specified URL. It now also
  requires `axon.wput`, which `$lib.inet.http` requests specifying a field with
  a SHA256 hash already require for the same operation. The `axon.wput`
  permission is now included in the Cortex permission list.
- Fixed a `TypeError` when setting a tag timestamp virtual property on a tag
  which had no timestamps.
- Fixed a bug where a Cortex write which was in flight during a leadership
  change could hang, and could forward locally calculated edits to the new
  leader. Such a write now raises a `BadState` error.
- Fixed a bug where a Cortex write cancelled while its nexus edit was being
  applied could release the nexus lock twice, raising a `RuntimeError` and
  leaving the lock free while the apply was still in flight.
- Fixed the documentation link in the free space warning message.
- Fixed the leading indentation of a Storm command description leaking into its
  rendered `--help` text.
- Fixed a bug in AHA where a service which had already reconnected under a new
  session could be announced and logged as offline, and its cached connection
  torn down, while it was still online.
- Fixed rendering a doubled blank line between Storm commands and after the
  section intro in generated documentation.
- Fixed a bug in `synapse.tools.cortex.layer.dump` where a layer with a single
  unexported node edit reported that there were no edits to export.
- Fixed a bug in `synapse.tools.cortex.layer.dump` where exporting a chunk
  containing a single node edit recorded an incorrect ending offset.
- Fixed mdautodoc prepending an extra blank line to Storm command `--help`
  output in rendered documentation.
- Fixed the `$lib.undef` sentinel having no stable repr, so a Storm command
  declaring it as an argument default renders `$lib.undef` in its help text
  rather than an object address which differed on every run.
- Fixed a bug in `synapse.lib.scrape` where the `it:sec:cve` rule dropped every
  other CVE in a comma- or space-delimited list of CVEs.

<a id="v3-2-0-improved-documentation"></a>

### Improved documentation

- Removed an outdated section from the Devops Guide about migrating to using
  AHA, as Synapse 3 deployments now require using AHA.

<a id="v3-2-0-deprecations"></a>

### Deprecations

- Deprecated the `.value` virtual property. It will be removed on or after
  2026-09-24.

## v3.1.0 - 2026-08-20

<a id="v3-1-0-model-changes"></a>

### Model Changes

- Added `:platform` as a secondary property to `econ:purchase`.
- Added `inet:http:response:cookies` to record the cookies set by an HTTP
  response.
- Updated the `inet:email:header`, `inet:service:message`, and
  `inet:url:redir` forms to implement the `meta:usable` interface.
- Updated the `it:host` form and its subforms to implement the
  `risk:targetable` interface.
- Updated the `crypto:hash:md5`, `crypto:hash:sha1`,
  `crypto:hash:sha256`, `crypto:hash:sha384`, and `crypto:hash:sha512`
  forms to implement the `meta:usable` interface.

<a id="v3-1-0-features-and-enhancements"></a>

### Features and Enhancements

- Updated `$node.pack()` to include virtual property values and the
  `syn.nodes` feed to replay the virtual property values a packed node
  carries, so a value which was set with one is restored with it.
- Updated the `syn.nodes` export to carry virtual property values, so a value
  which was set with one is restored with it when the export is fed back in.

<a id="v3-1-0-bugfixes"></a>

### Bugfixes

- Fixed an issue where a filter which compared a virtual property or a cast
  value could match no nodes when it followed a lift.
- Storm filters and value reads which name a property the inbound node form
  does not declare now consistently raise, including through a `::` pivot.
- Set `ssl.OP_IGNORE_UNEXPECTED_EOF` on service listener SSL contexts, so a
  TLS session which a client abandons without a `close_notify` leaves other
  TLS connections in the service alone.
- Fixed a bug where a View which had a `desc` set could not have a `quorum`
  configured, since the View definition schema did not allow the `desc` key.
- A Storm embed property chain or virtual property name which cannot resolve
  against the data model now raises at query time.

## v3.0.0 - 2026-08-13

<a id="v3-0-0-model-changes"></a>

### Model Changes

- Updated `econ:pricerange` and `econ:pricechange` to normalize their own
  normalized values, which carry the fields they compute alongside the pair
  their constructors accept.

<a id="v3-0-0-features-and-enhancements"></a>

### Features and Enhancements

- Relaxed the Cell storage version requirement to `>=3.0.0,<4.0.0` so that
  storage created by a Synapse `3.x` release may be used by any later `3.x`
  release.

<a id="v3-0-0-bugfixes"></a>

### Bugfixes

- Fixed an Axon issue where deleting a file left its byte offset index rows in
  place, which could cause a subsequent byte range read of the same file to
  return a short or incorrect result.
- Fixed a bug where the `syn.nodes` feed renormalized a tag property value as
  new input rather than as the typed value it is, silently skipping a `comp`
  typed tag property.
- Fixed a bug where `copyto` failed to copy nodes with array properties and
  dropped the virtual property values stored with a tag property value.
- Fixed a bug where a View which had a `desc` set could not have a `quorum`
  configured, since the View definition schema did not allow the `desc` key.

## v3.0.0rc1 - 2026-08-12

<a id="v3-0-0rc1-model-changes"></a>

### Model Changes

- `inet:net` and `inet:cidr` now repr IPv4-mapped IPv6 ranges with the
  embedded IPv4 dotted quad.
- `inet:ip` `:type` is now `private` for addresses in `3fff::/20`.
- `inet:ip` `:type` and `:scope` now classify IPv4-mapped IPv6 addresses
  the same as the IPv4 address they embed.
- Added the it:log:event:host:name property.

<a id="v3-0-0rc1-features-and-enhancements"></a>

### Features and Enhancements

- Synapse container images are now also published to the Vertex Hub registry at
  `hub.vertex.link`, without the `vertexproject/` prefix (e.g.
  `hub.vertex.link/synapse-cortex`).

<a id="v3-0-0rc1-bugfixes"></a>

### Bugfixes

- Fixed a bug where `merge` dropped the virtual property values stored with a
  property or tag property value.
- Fixed a bug where `merge` failed to merge nodes with array properties.
- `$layer.getTombstones()` now yields node ids as integers, matching
  `$layer.getEdgeTombstones()` and `$node.nid`.
- Setting a tagprop virtual property such as `[ +#foo.bar:_baz.precision=day ]`
  now confirms the tag `add` permission.
- `$node.difftags()` now confirms the tag `add` and `del` permissions
  when called with `apply=(true)`.
- `diff --tag` now surfaces tags deleted in the view.
- `$layer.delTombstone()` now returns `true` or `false` as documented,
  and raises `BadArg` for an unknown tombstone type.
- `$layer.delTombstone()` now requires the `add` permission for the value
  the tombstone masks, and may only be called on the write layer of the current
  view.
- A whole node tombstone now clears the part-of-node tombstones it supersedes,
  so a layer push or a merge no longer silently drops them.
- Fixed the `EDIT_PROP_TOMB`, `EDIT_TAG_TOMB`, `EDIT_TAGPROP_TOMB`, and
  `EDIT_NODE_TOMB` layer edits not removing a live value held by the same
  layer, which could leave a point lookup and an index scan disagreeing.
- Fixed a bug where `movenodes` stored a merged tag property value with the
  virtual properties of another layer value.
- Fixed a bug where `$lib.layer.get().setStorNodeProp()` did not record the
  storage type and hidden storage virtual properties of the value it set,
  omitting member type counts and `ival` side indexes.
- Fixed a bug where `movenodes` stored a merged property value with the
  storage type and virtual properties of another layer value, writing property
  index rows which lifts could not find.
- Fixed a bug where growing the LMDB map part way through a nexus transaction
  committed the partially applied writes, which could leave a layer with index
  rows and counts that no storage node or nexus log entry accounted for.
- Fixed a bug where deleting a node which carried edge tombstones decremented
  the live edge counts rather than the tombstone edge count.
- Fixed a bug where setting a tag on a node which did not yet exist in the
  write layer wrote the per-form tag index rows under the wrong abbreviation,
  causing `<form>#<tag>` lifts to miss the node.
- `$lib.crypto.jwt.verify()` now rejects a `jwks_uri` which resolves to an
  IPv6 address embedding a non-global IPv4 address, such as a `64:ff9b::/96`
  NAT64 address for a private host, unless `allowinternal` is set.
- `$lib.inet.ipv6.expand()` now renders IPv4-mapped addresses with the
  embedded IPv4 dotted quad.
- Fixed an issue where a read worker would fail to apply a view or layer change
  made while it was behind the leader, and diverge from it.
- Fixed an issue where the OAuth V2 nexus handlers would attempt a write on a
  read-only Cortex.
- Fixed an issue where recomputing the layers of a forked View would attempt a
  write on a read-only Cortex.
- Fixed the `entity:achieved` default display column
  `achievement::org::name` which referenced a property that does not exist.
  It is now `achievement::issuer::name`.
- Fixed Ival types not persisting or respecting the precision virtual property
  upon setting other virtual properties.

<a id="v3-0-0rc1-notes"></a>

### Notes

- Updated the vendored `email` and `json` modules to the CPython 3.14.7
  release.
- Removed the `mdinclude` mdstorm directive. Every `mdinclude` fence has been
  inlined directly into its page's Markdown source instead of being spliced in
  at build time.
- Updated the vendored `ipaddress` module to the CPython 3.14.7 release.
- Removed Synapse patches for CVE-2024-7592 and CVE-2025-8194 since they were
  for Python versions that are no longer supported.

<a id="v3-0-0rc1-improved-documentation"></a>

### Improved documentation

- The documentation bundle navigation now lists the `v3.0.0b5` and
  `v3.0.0b6` changelog entries.
- Updated the Docker image references in the deployment documentation to use
  the Vertex Hub registry (`hub.vertex.link`).
- Removed the CHANGELOG.md file at the root of the Synapse OSS repository. The
  Synapse changelog can now be found [here](https://github.com/vertexproject/synapse/blob/main/synapse/assets/docs/changelog.md)
  or at the [Vertex Hub](https://hub.vertex.link/docs/synapse/latest/changelog.md).
- Corrected the CLI tool documentation to note that the 2.x top-level
  `synapse.tools.<name>` module paths were removed in Synapse 3.0.0.
- Updated the Kubernetes deployment examples for Synapse 3, including the
  `synapse.tools.service.healthcheck` probe path and the `v3.x.x` image
  tags.

<a id="v3-0-0rc1-deprecations"></a>

### Deprecations

- Removed the `storNodeEditsNoLift()` Layer API. Use `storNodeEdits()`,
  which resolves the edits against the layer before they are applied.

## v3.0.0b6 - 2026-08-11

<a id="v3-0-0b6-improved-documentation"></a>

### Improved documentation

- Rebuilt the Synapse documentation bundle so it includes the `v3.0.0b5`
  changelog.

## v3.0.0b5 - 2026-08-11

<a id="v3-0-0b5-model-changes"></a>

### Model Changes

- A property `became` in the `v2map` model dictionary is now relative to
  the entry form only when it is prefixed with `:`, and may otherwise be a
  full property path.
- Added the `:domain` property to `it:host` to record the authentication
  domain as an `inet:service:platform`.
- Added the `inet:service:message -(about)> *` light edge.
- The `file:subfile:entry` form no longer extends `file:stored:entry` and
  no longer has the `:added`, `:created`, `:modified`, and `:accessed`
  properties. The `file:archive:entry` form now extends `file:stored:entry`
  directly and retains them.
- Added the `file:subfile` interface, implemented by the
  `file:subfile:entry`, `file:archive:entry`, `file:mime:rar:entry`, and
  `file:mime:zip:entry` forms.
- Added the `doc:published` interface to the `meta:story` form.
- Added `it:app:suricata:rule` and `it:app:suricata:matched` forms.
- Added `:extmodel` to the `syn:form`, `syn:type`, and `syn:tagprop`
  runt nodes.

<a id="v3-0-0b5-features-and-enhancements"></a>

### Features and Enhancements

- Added an `advanced` boolean to the Storm package definition, marking a
  package which is delivered by a deployed Storm service rather than installed.
  `synapse.tools.storm.pkg.gen.reqSvcPkgProto()` loads the package a service
  delivers and requires the flag.
- Added the `hide` Storm opt, which removes the message types it names from
  the output message stream. It is the inverse of `show`, and setting both
  raises a `BadArg`.
- Added the `meta` Storm opt. The Cortex does not interpret it; it is echoed
  back verbatim as the `meta` key of the `init` message so a caller can
  correlate a message stream with its own state, and it is recorded on the
  Storm query log entry when `storm:log` is enabled. It is omitted from
  `init` when the opt is not set.
- The Storm query `opts` dictionary is now validated against a JSON schema.
  Only documented opts are accepted; an unknown or wrongly typed opt raises
  `SchemaViolation` rather than being silently ignored. The same schema now
  validates the `stormopts` of a Storm dmon definition.
- The `min` and `max` commands now order values using the ordering defined
  by their type, allowing string properties to be ordered lexically and
  `it:version` properties to be ordered by version rather than raising
  `BadCast`.
- Updated the allowed versions of the `cryptography` library.
- A Cortex leader now retrieves and registers Storm service packages and
  replicates them through the Nexus, so a mirror loads and persists a service
  package without connecting to the service.
- Added the `getStormSvcPkgFile()` Storm service API. A Cortex retrieves the
  files shipped by a service delivered Storm package into its Axon, by path,
  before the package `onload` runs.
- Added support for connecting `synapse.tools.storm` to a Cortex over the
  HTTP API using an `https://<apikey>@host:port/` URL. Added the `--https-
  ca-dir`, `--https-noverify`, and `--https-proxy` options.
- Added `synapse.tools.storm.pkg.publish`, which builds the documentation and
  the Storm package from a YAML prototype, uploads any files it declares, and
  publishes it to the Vertex Hub.
- Added a `files` section to the Storm package format, which ships data files
  alongside a package by SHA256. `synapse.tools.storm.pkg.gen` generates the
  section from the `files` directory beside the package YAML file, walked
  recursively, keyed by each file's path relative to that directory, with each
  entry carrying the `sha256` of its contents. An entry may be declared in
  the package YAML file to carry additional fields for the file it names. The
  files are uploaded when pushing to a Cortex, and installing the package
  downloads them into the Cortex Axon.
- Added support for specifying a permission as either a dotted string or a list
  of permission parts to `$user.allowed()`, `$user.getAllowedReason()` and
  the `auth.user.allowed` command.
- Improved the performance of array property lifts on views with multiple
  layers.
- Added `$lib.vertex.packages.get()` for retrieving package definitions from
  the Vertex Hub without installing them.
- The `synapse.tools.storm.pkg.gen` tool now allows `--save` together with
  `--no-build`, which allows re-signing an already built Storm package with
  `--signas`.
- `synapse.tools.storm.pkg.doc` now builds package docs natively from
  Markdown/mdstorm sources instead of RST/pandoc, dropping the pandoc
  dependency for building package docs.
- Added per-deployment Storm package encryption via the
  `metadata.encryption.deploy` key, built with the `--encrypt-pubkey`
  option of `synapse.tools.storm.pkg.gen` using a deployment's RSA public
  key. A registered Cortex decrypts the package seed with its deployment RSA
  private key on install.
- `mdstorm` gained an `mdinclude` directive (replacing RST
  `include::`/`literalinclude::`) and per-fence `--mock-http` on
  `mdstorm` (for documents with more than one HTTP cassette).
- Added `synapse.tools.storm.pkg.doc`, a Sphinx-free Markdown documentation
  builder which renders a Storm package's `docs/` source tree into
  `files/docs` next to its pkgdef: `mdtoc` fence resolution into a nav tree
  + `metadata.json`, and link/anchor/orphan-page validation.
- Added the `$lib.crypto.jwt` Storm library and `crypto:jwt` object for
  constructing, signing, and verifying JSON Web Tokens (JWTs). Supports the
  `HS*`, `RS*`, `PS*`, and `ES*` algorithms, compact and flattened-JSON
  serialization, registered-claim validation (`exp` / `nbf` / `aud` /
  `iss` / `sub`), and JWK / JWKS keys including fetching a `jwks_uri`
  over HTTPS.
- Added the `$lib.crypto.ecc` library to generate and load ECC keys as
  `crypto:ecc:key` objects which sign and verify bytes.
- Added the `$lib.crypto.rsa` library to generate and load RSA keys as
  `crypto:rsa:key` objects which sign and verify bytes (`pkcs1v15` and
  `pss` padding).
- HTTP APIs now accept a user API key as the HTTP Basic auth username.
- Added encryption for the Storm queries within package modules and commands
  via a new `metadata.encryption` key. `synapse.tools.storm.pkg.gen`
  enables this with the `--encrypt` option. The package `codesign` key has
  moved under a new top-level `metadata` key.
- The Synapse version parser now accepts an optional PEP 440 epoch prefix (for
  example `3!1.2.3`) in version strings, including Storm package `version`
  fields.
- Added the `$lib.vertex` Storm library and the `vertex.register`,
  `vertex.packages.list`, `vertex.packages.versions`, and
  `vertex.packages.install` commands for registering a deployment with the
  Vertex Hub and installing subscription authorized packages.
- Added `synapse.tools.utils.mdstorm`, a Markdown-native Storm-directive
  processor.

<a id="v3-0-0b5-bugfixes"></a>

### Bugfixes

- Fixed the Storm library documentation handling of argument defaults. A list
  of scalar values may now be declared as an argument default, and string
  defaults are now quoted, so values such as `=` no longer render as
  `cmpr==`.
- Fixed an issue where vault secrets could not be read from a Storm package
  module using `asroot:perms` on behalf of a user who only holds read
  permission on the vault.
- Fixed AHA hostname resolution for services which advertise a DNS name. AHA
  connected to a service using the name it was registered under rather than the
  hostname the service advertises, causing a TLS hostname mismatch, and a
  service could not resolve its user certificate when connecting to a service
  whose AHA registered hostname is a DNS name outside of the AHA network, such
  as the AHA service itself via `aha://aha...`.
- All services now commit their dirty slabs after each nexus transaction rather
  than on the periodic slab sync loop, so an unclean shutdown can only leave
  the nexus log one entry ahead of the applied state.
- Set an explicit `websocket_ping_timeout` for the Cell HTTP API to avoid
  Tornado closing slow-but-alive websocket connections under load.
- Fixed heading levels in generated Storm package documentation
  (`docStormpkgMd`) so the Dependencies, Storm Commands, Storm Modules, and
  Endpoints sections nest directly under the page title, allowing the docs
  viewer to generate a table of contents for the page.
- Fixed `mdstorm` adding an extra blank line and unneeded 4-space indentation
  inside rendered fenced code blocks.
- Fixed an issue where a Storm query which raised an exception inside an edit
  block could cause the exception to be logged twice.
- Fixed an issue where a `Daemon` shutdown could log errors for telepath
  calls which were in flight on client link pools.
- Fixed `$user.allowed()`, `$user.getAllowedReason()` and the
  `auth.user.allowed` command reporting an incorrect result when no
  `gateiden` was specified.
- Fixed a bug where a reverse array property lift on a view with multiple
  layers returned nodes in the wrong order.
- Enabled caching of parsed private keys in `CertDir` instead of re-parsing
  the CA key PEM on every certificate signature, and stopped blocking the event
  loop during `AhaCell`/`ProvApi`/`EnrollApi` CSR signing.
- Fixed several issues with graph projections in a view where nodes have been
  deleted. A projection could include light edges from the layers below the
  layer which deleted the node they belong to, and could raise an
  `AttributeError` when one of the existing nodes had been deleted in the
  view.
- Fixed an issue where node data belonging to a node which was deleted in a
  lower layer could be returned by `$node.data.list()` and
  `$node.data.pop()`.
- Fixed a race in `Cell` teardown where the slab could close before the dmon,
  causing a still-streaming generator (eg `AhaCell.getAhaTopo()`) to log an
  unhandled error.
- Fixed ndef references to runt nodes not resolving for wildcard and array
  pivots, such as `syn:form=inet:flow :interfaces -> *`.
- Fixed `CertDir` CRL loading to treat an empty `.crl` envelope as a CA
  with no revocations, and to raise `BadCertBytes` naming the file when a
  `.crl` cannot be loaded.
- Fixed an issue where a nodedata or light edge tombstone edit did not remove
  the live rows in the same layer, causing `$node.data.get()` and
  `$node.data.list()` to disagree.
- Fixed an issue where lifting a tagprop by value could raise a `KeyError`
  when a different tagprop of the same tag was deleted in an upper layer.
- Fixed an issue where a nodedata lift in a view with multiple layers could
  return a node deleted in an upper layer.
- An explicit pivot from a property to a form now normalizes the source value
  as the destination type when the property does not reference that form, which
  allows pivoting between disparate types which share values. Previously such a
  pivot returned no nodes.
- Fixed an issue where an edge deleted in a forked view could still be returned
  by edge walks, `getEdges()` and node exports.
- Fixed several errors logged during teardown when a caller bails out early on
  an Axon `readlines()` or `csvrows()` generator.
- Fixed mdstorm's mdstorm-setup Cortex boot to resolve axon/jsonstor peers via
  an ephemeral AHA network (matching rstorm), instead of a bare cell with no
  peers, so package onload hooks using `$lib.axon`/`$lib.jsonstor` complete
  correctly.
- Fixed `docStormpkg`/`docStormpkgMd`/mdstorm's `--load-pkg` requiring a
  package's declared doc build artifacts to exist on disk when they are
  unrelated to the operation being performed.
- Fixed storm command argument parsing where some values would incorrectly be
  parsed as multiple arguments or terminate the argument list.
- Allowed the `crypto:hash:ssdeep` type to accept empty hash segments, such
  as the empty-file hash `3::`.
- The `it:version` type now supports version-aware ordering and range
  comparisons (>=, <=, >, <, and range=) that follow PEP 440 and SemVer 2.0.0
  precedence, including pre-release, epoch, and dev/post handling (e.g.
  1.0.0-alpha sorts below 1.0.0). The `it:semver` type now retains pre-
  release information for ordering instead of discarding it, so pre-releases
  sort correctly (1.0.0-alpha < 1.0.0-beta < 1.0.0).

<a id="v3-0-0b5-notes"></a>

### Notes

- Removed the internal `_loginfo` Storm opt. The cron and extended HTTP API
  identifiers it carried now ride in the `meta` opt, recorded as a nested key
  rather than merged, so a caller cannot supply a field which reads as the
  Cortex own.
- Each value within a packed node `props`, `tags` and `tagprops` is now a
  two element envelope, `[<valu>, <info>]`, where the info dict may carry a
  `t` type name, an `r` repr and a `v` dict of virtual property
  envelopes. The `reprs` and `tagpropreprs` dictionaries and the flattened
  `<name>.type`, `<name>.<virt>` and `<name>.size` keys are removed. An
  array property value is a list of member envelopes. A `.nodes` file
  exported by an earlier build carries the old shape and must be re-exported.
- The `show` Storm opt now filters every message type, including `init`,
  `fini` and `err` which were previously sent regardless. An empty list now
  sends no messages rather than disabling filtering. A `show` list which
  omits `err` will silently discard query errors.
- The `task` Storm opt is now honored or rejected rather than silently
  dropped. Asking for an iden already in use by a running task, or asking for
  one from a runtime which is already promoted under a different iden, now
  raises `BadArg` as documented.
- A Storm service is now identified by its cell type. It must be added under
  the cell type name it reports, that name is unique for a Cortex, and
  `service.del` takes it. The service iden is removed, along with the
  `svciden` key in the Storm package definition schema and
  `commands[].cmdconf`, the `syn:cmd:svciden` property, and the
  `$modconf.svciden` and `$cmdconf.svciden` variables. `$lib.pkg.get()`
  and `$lib.pkg.list()` report the providing service as `svcname`.
- A Storm service now delivers exactly one Storm package. `_storm_svc_pkgs`
  is replaced by `_storm_svc_pkg`, and `getStormSvcInfo()`,
  `_storm_svc_name` and `_storm_svc_vers` are removed in favor of the cell
  type and the cell `VERSION`.
- The HTTP API error codes now match the `synapse.exc` classes raised by the
  equivalent Telepath and Storm APIs. `DupUser` is now `DupUserName`,
  `DupRole` is now `DupRoleName`, `NotAuthenticated` is now `AuthDeny`,
  `MissingField` is now `SchemaViolation`, and `BadHttpParam` is now
  `BadArg`. The `NotAuthenticated`, `BadHttpParam`, and `MissingField`
  exceptions have been removed from `synapse.exc`.
- `$user.allowed()` and `$user.getAllowedReason()` now use the permission's
  registered default when no `default` is specified, matching permission
  enforcement.
- The `--push` option of `storm.pkg.gen` no longer accepts a PkgRepo URL.
  Storm packages are published to the Vertex Hub over HTTP.
- Updated the Vertex Project CA certificates shipped in `synapse/data/certs`
  for 3.0.0. Storm packages signed by the retired `The Vertex Project
  Intermediate CA 00` no longer verify.
- Node exports now emit the edges of each node, and the edge metadata, in a
  deterministic order.
- The Storm package definition schema now rejects unknown keys. A typo or stray
  key raises a `SchemaViolation` at `reqValidPkgdef` time rather than being
  silently ignored. The `modconf`, `cmdconf`, `queryopts`, vault
  `schema`, and `optic` values continue to allow arbitrary keys.
- Storm command argument lists are now terminated only by `|`, `}`, or end
  of query.

<a id="v3-0-0b5-improved-documentation"></a>

### Improved documentation

- Updated the Synapse glossary to reflect the 3.x data model and Storm
  behavior, and added a `NID` entry.
- Documented the `it:domain` removal and the `file:bytes` executable
  metadata move to `file:mime:exe` in the 3.0.0 changes.
- Corrected the Storm API guide: removed the `mirror` opt which no longer
  exists, documented the `readpool` opt, the `nexsoffs` key of the `fini`
  message and the `time` key of the `edits` message, and fixed a `show`
  opt example which named a message type that does not exist.
- Built the `synapse` docs bundle via the new `synapse.tools.utils.doc`
  tool, and moved its docroot from `docs/` to `docs/synapse/`. Absolute
  cross-bundle doc links to `synapse` drop the redundant `synapse/` path
  segment.
- Added a single-file `docker compose` orchestration example to the Synapse
  deployment guide, and documented creating a Cortex user, generating a user
  API key, and connecting the Storm CLI over HTTPS.
- Switched mdstorm's rendered Storm output to the `stormdoc` fenced code
  block language (not `text`), keeping `storm` free for future Storm syntax
  highlighting.
- Rewrote `docs/Makefile` to build the docs bundle via
  `synapse.tools.utils.doc` instead of Sphinx.
- Converted all Synapse OSS documentation (`docs/`, `README`) from
  reStructuredText to Markdown, replacing the Sphinx build.

<a id="v3-0-0b5-deprecations"></a>

### Deprecations

- Removed the `synapse.tools.utils.autodoc` documentation tool. Use
  `synapse.tools.utils.mdstorm`, `synapse.tools.storm.pkg.doc`, and
  `synapse.tools.utils.doc`.
- Renamed the `node:edits` Storm message type to `edits`. The message
  payload is unchanged.
- Renamed the `show:storage` sub-key of the `node:opts` Storm opt to
  `storage`, matching the packed node key it populates.
- Removed the `verbs` sub-key of the `node:opts` Storm opt. A packed node
  now always carries the `n1verbs` and `n2verbs` light edge verb counts.
- Removed the `editformat` Storm opt and the `node:edits:count` message
  type it produced. Use the `show` opt to omit `edits` messages from the
  message stream.
- Removed the `count` key from the `edits` message. It counted the edits
  the layer returned rather than the edits carried by the message, and its only
  consumer was the removed `editformat` opt. Sum the per node edit lists to
  count them.
- Moved the `nexsoffs` and `nexstimeout` Storm opts under a single
  `nexus` opt as `offset` and `timeout`.
- Removed the deprecated `forms` key from Storm package command definitions,
  along with the `cmdformhints` schema definition it referenced. Use
  `cmdinputs` instead.
- Removed the unused modules `synapse.lib.encoding`, `synapse.lib.ingest`,
  `synapse.lib.interval`, `synapse.lib.ratelimit`,
  `synapse.lib.slaboffs`, `synapse.lookup.iso3166`, and
  `synapse.mindmeld`. Removed ten exceptions which were never raised from
  `synapse.exc`: `BadCtorType`, `DupIndx`, `ModAlreadyLoaded`,
  `NoSuchAct`, `NoSuchDecoder`, `NoSuchEncoder`, `NoSuchLift`,
  `NoSuchOpt`, `PathExists`, and `StepTimeout`. Removed the ignored
  `outp` argument from `Cell.initFromArgv()` and `Cell.execmain()`.
- Removed `$lib.cell.hotFixesApply()`, `$lib.cell.hotFixesCheck()`, and the
  Storm hotfix ladder they ran. The `cortex:runtime:stormfixes` global is no
  longer set on a new Cortex.
- Removed the Storm `reindex` command. It was a no-op reserved for future use
  that only emitted a warning, and has no replacement.
- Removed the `aha:svcinfo` Cell configuration option.
- The `/api/v3/storm` HTTP API now always streams newline delimited JSON and
  the `stream` option has been removed.
- Removed the Storm package definition schema `docs` key. A Storm package no
  longer carries inline `docs` in its package definition; its documentation
  is published to the Vertex Hub documentation viewer instead.
- Removed the Storm service `add` and `del` event hooks (
  `_storm_svc_evts` ). Use the Storm package `onload` and `inits`
  sections.
- Removed the `rstorm` RST documentation pre-processor
  (`synapse.lib.rstorm` and `synapse.tools.utils.rstorm`) and the Sphinx
  build dependencies. Use `synapse.tools.utils.mdstorm`,
  `synapse.tools.storm.pkg.doc`, and `synapse.tools.utils.doc`.
- Removed the `inaugural` Cell configuration option.

## v3.0.0b4 - 2026-07-24

<a id="v3-0-0b4-model-changes"></a>

### Model Changes

- Removed the `pol:election:time` property in favor of the `:period` property from the `base:activity` interface.
- Removed the `:loaded` and `:unloaded` properties from `it:exec:lib:load` and added the `it:exec:lib:unload` form to model library unload events.
- Replaced the per-def `prevnames` model key with a bundled v2-to-v3 model name map, exposed in the model dictionary as `v2map`.
- Comp type fields must reference a named type; inline `(type, opts)` field definitions are no longer supported.
- `inet:http:param:name` is now a `text` type (case-insensitive, case-preserving) instead of `str:lower`.

<a id="v3-0-0b4-features-and-enhancements"></a>

### Features and Enhancements

- The AHA service now registers itself in its own service registry and is included in the AHA service lists.

- Moved Storm package API endpoint definitions from a per-module `modconf.endpoints` key to a schema'd top-level `endpoints` key on the package definition.

- Renamed the `istype()` method on Storm typed values to `is()` for consistency with `$node.is()`.

- The type name in a Storm `<value> as <type>` cast may now be a format string. For example:

  ```text
  $valu as `crypto:{$kind}`
  ```

- The Storm `<value> as <type>` cast may now be applied to individual elements inside a value list.

- Added the `SynTest.getTestCluster()` test helper and `TestCluster` class for booting a set of services on a single AHA network.

## v3.0.0b3 - 2026-07-17

<a id="v3-0-0b3-model-changes"></a>

### Model Changes

- Removed the `it:exec:proc:cmd:history` property.
- Renamed the `it:cmd:history` form to `it:exec:command`, added the `it:host:activity` interface, and removed the `:time` property.
- Added the `it:exec:command:output` property to record the output of a command.
- Removed the `pol:country:iso:3166:alpha3` and `pol:country:iso:3166:numeric3` properties in favor of `pol:country:codes`.
- Added the `it:os:posix:cron` form to model cron job entries configured on a host.
- Removed the `risk:attack:compromise`, `risk:extortion:compromise`, and `risk:outage:attack` properties.
- Added the `inet:http:request:fetch` property to record the `it:exec:fetch` event which caused the HTTP request.

<a id="v3-0-0b3-features-and-enhancements"></a>

### Features and Enhancements

- All Synapse services booting from 3.0.0b3 must use fresh storage. Booting from v3.0.0b2 versions of service storage is not supported, and services will fail to boot.
- Added `__slots__` to the `Node` and `Path` runtime classes to reduce per-instance memory overhead.
- Added support for Storm package `modules` entries to load their Storm from a Python package asset (via `package` and `path`) or a file (via `path`), and removed the `external_modules` package definition section which those keys replace. Modules loaded this way are no longer automatically prefixed with the package name and must specify their fully qualified `name`.
- Removed the cell drive spawn IO worker. The cell drive now always runs in-process.
- Storm package autodoc now renders a `Dependencies` section from the package's `dependencies`.
- The `Cell.initBackupStream()` fini message now reports `rawsize`, the uncompressed size of the backup archive contents.
- Reduced the maximum length of indexed UTF8 values in Cortex layers to 64 bytes.
- `Cell.initBackupStream()` now generates the backup archive directly from the live LMDB slabs and streams it as a zip, without staging a full copy of the service on local disk. Removed the Cell `backup:dir` configuration option.
- Added the `Cell.initBackupStream()` API which takes a live backup and streams it as typed `(type, info)` messages (`init`/`data`/`fini`/`err`), and retooled `synapse.tools.service.backup` to accept either a directory (offline copy) or a telepath URL (live backup via `initBackupStream()`).
- Renamed `promote()`'s `graceful` argument to `force` and flipped the default so a bare `promote()` call performs a safe, coordinated leadership handoff. Pass `force=True` (or `service.promote --failure`) to unilaterally promote without contacting the current leader; doing so while the old leader is still reachable will very likely render it unusable and require a restore from backup.
- Added `cmpr`, `limit`, and `type` arguments to `$lib.view.getPropValues()` and `cmpr` and `type` arguments to `getPropCount()` for prefix (`^=`) listing and counting of property values.
- Removed the `synapse_version` pkgdef field. A package's Synapse version requirement is now expressed as a reserved `synapse` entry in the new `dependencies` dict. Added `title` and `conflicts` pkgdef fields. Unmet non-optional dependencies now raise an error when a Storm package is loaded, rather than only logging.
- Added the `$lib.vault.type` Storm library for registering versioned vault type schemas that validate vault data, with automatic migration on version bumps.
- Removed the AHA service pool and Storm query mirror pool features, including the `aha.pool.*` and `cortex.storm.pool.*` Storm commands, the cron job `--pool` option, and the `pool` flag from the Extended HTTP API configuration.

<a id="v3-0-0b3-bugfixes"></a>

### Bugfixes

- `SYN_PROVISION_FOLLOWER` is now parsed with `envbool`, so values of `0` or `false` disable follower provisioning instead of enabling it.
- Converted the Storm `auth:user` type `roles()` method into a dynamically generated `roles` property.
- `synapse.lib.logging.watch` called with `last=0` now streams only new records instead of replaying all previously stored logs.
- Fixed `rstorm.getCell()` raising `AttributeError` for rstorm ctors that are not real Cell subclasses (e.g. doc-only test doubles with a custom `anit()`).
- Fixed several JSON Schema definitions in `synapse.lib.schemas` that used non-standard keywords (`minLen`, `minlen`, `minval`) which were silently ignored, so the intended length/range constraints were not enforced. As a result, Extended HTTP API method handlers (`methods.get`, `methods.post`, etc.) must now be non-empty Storm queries.
- Changed the AHA service to require the `dns:name` (`SYN_AHA_DNS_NAME`) option and fail to start without it.
- `synapse.tools.axon.get` no longer leaves an empty file behind when a file fetch fails.
- Fixed a confusing error message when lifting an array property with a bare scalar value (e.g. `syn:prop:type=ival`); the error now points to the array element lift syntax (`syn:prop:type*[=ival]`) instead of an internal implementation detail, and no longer leaks a raw Python TypeError for the `~=` and `^=` comparators.

<a id="v3-0-0b3-notes"></a>

### Notes

- Removed the `synapse.telepath.Client` class; use `synapse.telepath.ClientV2`.
- Feature-flag values advertised in a Cell's Telepath `features` dict (e.g. `stormservice`) are now PEP 440 version strings (e.g. `'1.0.0'`) instead of bare integers, and `Proxy._hasTeleFeat()` compares them via `synapse.lib.version.matches()` instead of integer `>=`.
- Backups streamed via `Cell.initBackupStream()` are now zip archives rather than gzipped tarballs.
- Removed Telepath feature flags (`tellready`, `dynmirror`, `tasks`, `shutdowndrain`, `getAhaSvcsByIden`, `unpack`, `callpeers`) that have been unconditionally present on every 3.x Cell/Axon/AHA service since the Synapse 3.x major-version handshake makes them unreachable by any older peer. The corresponding feature-absent code paths were also removed, including the `feats` gate on `Cell.getAhaProxy()`/`callPeerApi()`/`callPeerGenr()` and the pre-connect check in `synapse.tools.aha.mirror`. Optic's cross-mirror `sendStoryMesg`/`sendUIMessage` peer fan-out (`synmods/optic/app.py`), which used the `callpeers` flag, is now unconditional.
- Removed the `runBackup`, `getBackups`, `getBackupInfo`, `delBackup`, `iterBackupArchive`, and `iterNewBackupArchive` Cell APIs, the `$lib.backup` and `$lib.cell.getBackupInfo()` Storm APIs, and the `synapse.tools.service.livebackup` tool in favor of `initBackupStream()`.
- Changed the AHA service to always start its provisioning listener now that `dns:name` is required. As such, `aha:name` and `aha:network` are no longer used to do implicit `dns:name` resolution.

<a id="v3-0-0b3-improved-documentation"></a>

### Improved documentation

- Removed Synapse 2.x.x model updates section from Synapse docs.
- Removed Python API section from Synapse docs.

## v3.0.0b2 - 2026-07-11

<a id="v3-0-0b2-model-changes"></a>

### Model Changes

- Updated the `ival` type repr to return a `<min> - <max>` string rather than a tuple of the min and max time reprs. Max-fill time bounds now collapse their filled tail into a `*` (e.g. `2025-12-31*`). The `ival` type also norms these repr forms back to the same value.
- Added the `meta:story` form to record a story document authored in markdown.
- Updated the `file:base`, `file:bytes`, `file:attachment`, `inet:fqdn`, `inet:ip`, `inet:url`, `inet:email`, `inet:email:message`, `inet:urlfile`, `inet:service:platform`, and `it:cmd` forms to implement the `meta:usable` interface.
- Added the `risk:loss` interface and `risk:loss:life`, `risk:loss:data`, and `risk:loss:funds` forms to record aggregate losses.
- Added the `it:exec:proc:parent` property to record the parent process which created a process.
- Array properties are now declared with the element type in the property typedef and the array container opts (`uniq`/`sorted`/`split`) under an `array` key in the property info dictionary. The `array` type is a prop-only structural container and may no longer be used as the base for a named type.
- Removed the `int:min0`, `int:min1`, and `byte:flags` types. Affected properties now use the `size`, `uint8`, or `uint32` types.
- Added the `size` type for non-negative sizes and counts, and the fixed-width integer types `int8`, `int16`, `int32`, `int64`, `uint8`, `uint16`, `uint32`, and `uint64`.
- Removed the unused `daterange` type.
- Added the `activity`, `activity:day`, and `reported` ival types.
- Inline type opts are no longer permitted on properties; a property must reference a named type. A property that needs custom normalization opts (`regex`, `enums`, `names`, `precision`, ...) must be declared once as a named type and referenced by name.

<a id="v3-0-0b2-features-and-enhancements"></a>

### Features and Enhancements

- All Synapse services booting from 3.0.0b2 must use fresh storage. Booting from v3.0.0b1 versions of service storage is not supported, and services will fail to boot.
- Grouped Storm command `endpoints` help output by base URL.
- The `synapse.tools.aha.list` tool now takes an optional `--url` ( defaulting to the local AHA cell) instead of a required positional URL argument.
- Add the `synapse.tools.aha.del` tool to remove a service entry from the AHA registry.
- Renamed the Storm command `endpoints` `host` key to `url` to match the `modconf.endpoints` shape.
- Added an `Endpoints` section to generated Storm package documentation, listing each module's `modconf.endpoints` grouped by resolved base URL.
- The AHA service `aha:network` configuration option now defaults to `syn`.
- Synapse service docker containers now drop privileges to the `synuser` user (UID `999`) via `gosu` at startup when started as `root`, adjusting ownership of `/vertex/storage` before launching the service.
- Add the `SYN_PROVISION_FOLLOWER` environment variable to force an inaugural service to deploy as a follower of an existing leader of its type, including auto-enrolling an AHA server as a clone via multicast discovery.
- An active Cortex now discovers Storm services registered with AHA and automatically adds previously unknown ones using `aha://<type>...` URLs.
- Added a `telepath:port` configuration option to specify the telepath listening port while inheriting the provisioned hostname and CA.
- Added AHA managed leadership terms per service type to dynamically determine the leader on boot and enforce forced promotion retirement. Mirrors now follow the current AHA determined leader dynamically. Removed the cell `mirror` configuration option and added a `parent` option which explicitly overrides the AHA determined leader with a fixed upstream telepath URL.
- Added a unified `AhaClient` that tracks AHA service topology in near real-time via the new `getAhaTopo()` API and is now used by every service that connects to AHA.
- The Cortex `axon` and `jsonstor` configuration options have been removed. When deployed on an AHA network the Axon and JsonStor are located by service type via AHA; a standalone Cortex continues to use its embedded services.
- Added support for automatic AHA service provisioning via the `SYN_PROVISION_SECRET` environment variable, with the optional `SYN_PROVISION_HOST` environment variable to send discovery directly to a specific AHA host.
- AHA now enforces service type uniqueness: only one instance of a service type may register with an AHA deployment. Added `getAhaSvcByType` and `getAhaSvcsByType` APIs and `aha://<svctype>...` URL resolution.
- Added the `celltype` class variable used to set the service type reported in cell info, and normalized the AHA and JSONStor service types to `aha` and `jsonstor`.

<a id="v3-0-0b2-bugfixes"></a>

### Bugfixes

- Reading your own API key metadata (`getApiKey`/`listApiKeys`) no longer requires the `auth.self.set.apikey` permission.
- Getting, modifying, or deleting a user's API key by iden now checks the permission against the key's owner, requiring `auth.user.set.apikey` for another user's keys. Only API key metadata (such as the name) was accessible this way; no secret key material was ever disclosed.
- Fixed `trigger.mod` incorrectly advertising `--form`/`--tag`/`--prop`, which are not editable trigger properties.
- Fixed a bug where `ival` tag timestamps were displayed as raw storage values instead of in the human-friendly repr format used for `ival` properties.

<a id="v3-0-0b2-notes"></a>

### Notes

- Services run from Docker containers now use structured logging by default.
- Updated the pinned version of the `msgpack` library to `>=1.2.1,<1.3.0`.

## v3.0.0b1 - 2026-06-30

<a id="v3-0-0b1-model-changes"></a>

### Model Changes

- Added new structural forms including `doc:reference`, protocol handshake forms, and the `ind:*` industry model.
- Edge verbs are now validated against the datamodel. Custom edge verbs must now be defined as extended model elements.
- Renamed many forms and properties (for example `ps:contact` to `entity:contact`, `media:news` to `doc:report`, and `hash:*` to `crypto:hash:*`).
- Replaced the `inet:web:*` forms with the `inet:service:*` platform and account model.
- Timestamps are now microseconds since epoch (previously milliseconds) and the time repr is now ISO-8601.
- Added virtual properties: computed sub-values of a property, or context bundled with the value (such as the currency of a price), that can be lifted, filtered, and pivoted.
- Added form inheritance and additional interfaces to the data model. (subforms).
- Merged the `inet:ipv4` and `inet:ipv6` forms into a single `inet:ip` form whose system value is a `(version, integer)` tuple.

<a id="v3-0-0b1-features-and-enhancements"></a>

### Features and Enhancements

- `$lib.view.list()` and `$lib.layer.list()` now only include views and layers the user can read. `$lib.view.get()` and `$lib.layer.get()` raise `NoSuchView` / `NoSuchIden` for an iden the user cannot read, rather than returning it.
- Added the `$as` key to dictionary guid constructors to name the form to build when a property type can resolve to more than one form.
- `cron.add` now takes a positional period string. Added a `cron.cleanup` command and an at-job `completed` flag.
- Storm macros now use the easy-permission model and are managed with the `macro.grant` command.
- Added the `$lib.file.frombytes()` and `$lib.file.fromhex()` APIs, new `$lib.lift` helpers, `$lib.cortex` Node ID helpers, and `$lib.pkg.state()`.
- Node edits are now deconflicted before being written to the Nexus log, reducing storage utilization.
- Layers now index nodes by an integer Node ID (NID) instead of a BUID, reducing index size and improving lift performance.
- Added tombstones, which allow deleting nodes and parts of nodes within a forked view and applying the deletions to the parent on merge. Deleted nodes are surfaced via the new `syn:deleted` runt node.
- Tag glob wildcards now match zero-length segments.
- Added inline value casting with the `as` clause, and support for multi-target and virtual-property pivots.
- Added the `in` and `not in` membership operators to Storm.
- Updated the default log timestamp format to ISO-8601 UTC with microsecond precision (for example `2026-02-13T10:38:24.545123Z`) for both structured and unstructured log output. Timestamps produced via `SYN_LOG_DATEFORMAT` are now rendered in UTC and support the `%f` directive for microsecond precision.

<a id="v3-0-0b1-notes"></a>

### Notes

- Synapse version reporting now uses PEP 440 strings: `synapse.version` is a string (previously an integer tuple), `synapse.lib.version.verstring` is removed, `getCellInfo()` no longer includes `verstring`, and `$lib.version.synapse` returns a string.
- Removed the `BadOperArg` exception class. Many Storm input-validation failures that raised `StormRuntimeError` in 2.x now raise `BadArg`.
- Permissions for setting or deleting a node property have been updated to no longer support full property path (`node.prop.set.<form>:<prop>`); only the modern form is checked (`node.prop.set.<form>.<prop>`).
- Permission changes: granular extended-model permissions collapsed to `model.admin`, `view.fork` is no longer granted by default, and `node.data.pop` was renamed to `node.data.del`.
- Cortex feed ingest now uses a single packed-node format and `addFeedData` no longer takes a format name.
- Removed the `cmdr` and `cellauth` tools and reorganized the command-line tools into namespaced subpackages.
- Removed Cortex Core modules and the `modules` config option, the layer `upstream` and `mirror` options, and the `syn:cron` and `syn:trigger` runt nodes.
- Removed several out dated Storm libraries and accessors, including the `$lib.bytes` Axon proxies, `$lib.user`, `$lib.vars`, `$lib.str`, and `$lib.true` / `$lib.false` / `$lib.null` (use bare literals).
- The HTTP API endpoints moved from the `/api/v1/` prefix to `/api/v3/`.
- Storm query `opts` changed: the node-output options `repr`, `links`, and `show:storage` moved under `node:opts`, `idens` was replaced by `nids`, and `opts` is now keyword-only on the Telepath Storm APIs.
- The minimum supported Python version is now 3.14.
- Synchronous Telepath usage is no longer supported; proxies are async-only.
