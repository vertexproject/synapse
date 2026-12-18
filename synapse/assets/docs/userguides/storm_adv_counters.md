<a id="storm-adv-counters"></a>

# Storm Reference - Advanced - Counters

A counter is a named integer stored in the Cortex that hands out sequential numbers, such as ticket or case numbers. Each call to `next()` returns the current value of the counter and advances it by one, so no two callers get the same number unless `set()` moves the counter back. Counters are managed with [`$lib.counter`](../stormtypes_libs.md#stormlibs-lib-counter), which returns a [`counter`](../stormtypes_prims.md#stormprims-counter-f527) object.

<a id="storm-counters-use"></a>

## Using a Counter

[`$lib.counter.add()`](../stormtypes_libs.md#stormlibs-lib-counter-add) creates a counter which starts at 0. A counter is looked up later by its `iden` with [`$lib.counter.get()`](../stormtypes_libs.md#stormlibs-lib-counter-get). The `name` of a counter is a label for people and need not be unique.

The `value` of a counter is the number the next call to `next()` returns. Reading it does not change the counter. Use [`$counter.set()`](../stormtypes_prims.md#stormprims-counter-set) to change the value the next call to `next()` returns. Setting a value at or below one already issued makes `next()` return those numbers again.

```stormdoc
storm> $counter = $lib.counter.add(tickets)
$lib.print(`value: {$counter.value}`)

$lib.print(`next: {$counter.next()}`)
$lib.print(`next: {$counter.next()}`)
$lib.print(`value: {$counter.value}`)

$counter.set(100)
$lib.print(`next: {$counter.next()}`)
value: 0
next: 0
next: 1
value: 2
next: 100
```

[`$lib.counter.list()`](../stormtypes_libs.md#stormlibs-lib-counter-list) yields the counters the calling user may read, and [`$lib.counter.del()`](../stormtypes_libs.md#stormlibs-lib-counter-del) deletes one.

```stormdoc
storm> for $counter in $lib.counter.list() {
    $lib.print(`{$counter.name}: {$counter.value}`)
    $lib.counter.del($counter.iden)
}
tickets: 101
```

On a mirror, `next()` and `value` are always answered by the leader, so callers on the leader and on every mirror share one sequence and never receive the same number unless `set()` moves the counter back.

<a id="storm-counters-perms"></a>

## Permissions

The `counter.add` permission controls who may add a counter, and is allowed by default. Access to each counter is controlled with the permission levels in [`$lib.auth.easyperm.level`](../stormtypes_libs.md#stormlibs-lib-auth-easyperm):

| Level | Value | Allows |
|-------|-------|--------|
| `deny` | 0 | Nothing. |
| `read` | 1 | Getting and listing the counter, and reading its `name`, `value`, `creator`, `created`, `updated` and `permissions`. |
| `edit` | 2 | Everything in `read`, plus calling `next()` and renaming the counter. |
| `admin` | 3 | Everything in `edit`, plus `set()`, changing the counter permissions, and deleting it. |

The user who adds a counter has `admin` on it, and every other user has `read`. Grant `edit` to the users or roles that should take numbers from the counter with [`$counter.setPerm()`](../stormtypes_prims.md#stormprims-counter-setPerm), which requires `admin` on the counter. Pass `(null)` as the level to remove a permission. A user who is an admin of the Cortex may do everything to every counter.

```stormdoc
storm> $counter = $lib.counter.add(cases)
$counter.setPerm($lib.auth.roles.byname(analysts).iden, $lib.auth.easyperm.level.edit)
```
