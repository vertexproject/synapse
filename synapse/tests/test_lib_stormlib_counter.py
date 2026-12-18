from unittest import mock

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.const as s_const

import synapse.tests.utils as s_test

class CounterTest(s_test.SynTest):

    async def test_lib_stormlib_counter(self):

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:

                visi = await core.auth.addUser('visi')

                iden = await core.callStorm('return($lib.counter.add(tickets).iden)')
                self.true(s_common.isguid(iden))

                opts = {'vars': {'iden': iden}}

                cdef = await core.callStorm('return($lib.counter.get($iden))', opts=opts)
                self.eq(iden, cdef['iden'])
                self.eq('tickets', cdef['name'])
                self.eq(0, cdef['next'])
                self.eq(core.auth.rootuser.iden, cdef['creator'])
                self.notin('nexsoffs', cdef)

                self.eq('tickets', await core.callStorm('return($lib.counter.get($iden).name)', opts=opts))

                msgs = await core.stormlist('$lib.print($lib.counter.get($iden))', opts=opts)
                self.stormIsInPrint(f'counter: {iden}', msgs)

                # the counter object may be copied
                q = '$l = ([$lib.counter.get($iden)]) $l2 = $lib.copy($l) return($l2.0.iden)'
                self.eq(iden, await core.callStorm(q, opts=opts))

                q = '$c = $lib.counter.get($iden) return($lib.set($c, $c, $lib.counter.get($iden)).size())'
                self.eq(1, await core.callStorm(q, opts=opts))

                q = '$c = $lib.counter.get($iden) return(($c.creator, $c.created, $c.updated, $c.permissions))'
                creator, created, updated, perms = await core.callStorm(q, opts=opts)
                self.eq(core.auth.rootuser.iden, creator)
                self.isinstance(created, int)
                self.eq(created, updated)
                self.eq(cdef['permissions'], perms)

                q = '$c = $lib.counter.get($iden) $c.name = "renamed" return($lib.counter.get($iden).name)'
                self.eq('renamed', await core.callStorm(q, opts=opts))

                q = '$c = $lib.counter.get($iden) return(($c.created, $c.updated))'
                created2, updated2 = await core.callStorm(q, opts=opts)
                self.eq(created, created2)
                self.isinstance(updated2, int)
                self.gt(updated2, updated)

                q = '''
                    $c = $lib.counter.get($iden)
                    $retn = ([$c.value])
                    $retn.append($c.next())
                    $retn.append($c.value)
                    return($retn)
                '''
                self.eq((0, 0, 1), await core.callStorm(q, opts=opts))

                q = '''
                    $c = $lib.counter.get($iden)
                    $c.set(10)
                    $retn = ([$c.value])
                    $retn.append($c.next())
                    $retn.append($c.value)
                    return($retn)
                '''
                self.eq((10, 10, 11), await core.callStorm(q, opts=opts))

                self.eq(-5, await core.callStorm('$c = $lib.counter.get($iden) $c.set("-5") return($c.value)', opts=opts))

                with self.raises(s_exc.BadCast):
                    await core.callStorm('$lib.counter.get($iden).set(woot)', opts=opts)

                with self.raises(s_exc.BadArg):
                    await core.callStorm(f'$lib.counter.get($iden).set({s_const.COUNTER_MAX + 1})', opts=opts)

                with self.raises(s_exc.BadArg):
                    await core.callStorm(f'$lib.counter.get($iden).set({s_const.COUNTER_MIN - 1})', opts=opts)

                await core.callStorm(f'$lib.counter.get($iden).set({s_const.COUNTER_MAX})', opts=opts)
                with self.raises(s_exc.BadState):
                    await core.callStorm('$lib.counter.get($iden).next()', opts=opts)

                with self.raises(s_exc.NoSuchName):
                    await core.callStorm('$c = $lib.counter.get($iden) $c.value = 5', opts=opts)

                with self.raises(s_exc.SchemaViolation):
                    await core.callStorm('$c = $lib.counter.get($iden) $c.name = ""', opts=opts)

                await core.callStorm('$lib.counter.get($iden).set(20)', opts=opts)

                # readonly queries may read but not change counters
                ropts = {'vars': {'iden': iden}, 'readonly': True}
                q = '$c = $lib.counter.get($iden) return(($c.name, $c.value))'
                self.eq(('renamed', 20), await core.callStorm(q, opts=ropts))

                self.len(1, await core.callStorm('$l = ([]) for $c in $lib.counter.list() { $l.append($c.iden) } return($l)', opts=ropts))

                for q in ('$lib.counter.get($iden).next()',
                          '$lib.counter.get($iden).set(1)',
                          '$c = $lib.counter.get($iden) $c.name = newp',
                          '$lib.counter.add(newp)',
                          '$lib.counter.del($iden)'):
                    with self.raises(s_exc.IsReadOnly):
                        await core.callStorm(q, opts=ropts)

                iden2 = await core.callStorm('return($lib.counter.add(other).iden)')
                q = '$l = ([]) for $c in $lib.counter.list() { $l.append($c.iden) } return($l)'
                self.sorteq((iden, iden2), await core.callStorm(q))

                await core.callStorm('$lib.counter.del($iden)', opts={'vars': {'iden': iden2}})
                self.eq((iden,), await core.callStorm(q))

                with self.raises(s_exc.NoSuchIden):
                    await core.callStorm('$lib.counter.get($iden)', opts={'vars': {'iden': iden2}})

                with self.raises(s_exc.NoSuchIden):
                    await core.callStorm('$lib.counter.del($iden)', opts={'vars': {'iden': iden2}})

                with self.raises(s_exc.BadArg):
                    await core.callStorm('$lib.counter.get(newp)')

                with self.raises(s_exc.BadArg):
                    await core.callStorm('$lib.counter.del(newp)')

                # a counter deleted after it was resolved
                q = '$c = $lib.counter.get($iden) $lib.counter.del($iden) return($c.value)'
                iden3 = await core.callStorm('return($lib.counter.add(gone).iden)')
                with self.raises(s_exc.NoSuchIden):
                    await core.callStorm(q, opts={'vars': {'iden': iden3}})

                # perms
                vopts = {'user': visi.iden, 'vars': {'iden': iden, 'visi': visi.iden}}

                await core.callStorm('$lib.counter.get($iden).name', opts=vopts)
                q = '$c = $lib.counter.get($iden) return(($c.iden, $c.name, $c.value, $c.creator))'
                self.eq((iden, 'renamed', 20, core.auth.rootuser.iden), await core.callStorm(q, opts=vopts))

                q = '$c = $lib.counter.get($iden) return(($c.created, $c.updated, $c.permissions))'
                vcreated, vupdated, vperms = await core.callStorm(q, opts=vopts)
                self.eq(created, vcreated)
                self.isinstance(vupdated, int)
                self.eq({core.auth.rootuser.iden: 3}, vperms['users'])

                for q in ('$lib.counter.get($iden).next()',
                          '$lib.counter.get($iden).set(1)',
                          '$c = $lib.counter.get($iden) $c.name = newp',
                          '$lib.counter.get($iden).setPerm($visi, $lib.auth.easyperm.level.admin)',
                          '$lib.counter.del($iden)'):
                    with self.raises(s_exc.AuthDeny):
                        await core.callStorm(q, opts=vopts)

                q = 'return($lib.counter.get($iden).setPerm($user, $lib.auth.easyperm.level.edit))'
                self.true(await core.callStorm(q, opts={'vars': {'iden': iden, 'user': visi.iden}}))

                self.eq(20, await core.callStorm('return($lib.counter.get($iden).next())', opts=vopts))
                q = '$c = $lib.counter.get($iden) $c.name = visi return($c.name)'
                self.eq('visi', await core.callStorm(q, opts=vopts))

                for q in ('$lib.counter.get($iden).set(1)',
                          '$lib.counter.get($iden).setPerm($visi, $lib.auth.easyperm.level.admin)',
                          '$lib.counter.del($iden)'):
                    with self.raises(s_exc.AuthDeny):
                        await core.callStorm(q, opts=vopts)

                # a role grant, and removing it
                role = await core.auth.addRole('ninjas')
                await visi.grant(role.iden)
                q = 'return($lib.counter.get($iden).setPerm($role, $lib.auth.easyperm.level.admin))'
                self.true(await core.callStorm(q, opts={'vars': {'iden': iden, 'role': role.iden}}))
                await core.callStorm('$lib.counter.get($iden).set(30)', opts=vopts)

                perms = await core.callStorm('return($lib.counter.get($iden).permissions)', opts=vopts)
                self.eq(3, perms['roles'][role.iden])
                self.eq(2, perms['users'][visi.iden])

                q = 'return($lib.counter.get($iden).setPerm($role, (null)))'
                self.true(await core.callStorm(q, opts={'vars': {'iden': iden, 'role': role.iden}}))
                cdef = await core.callStorm('return($lib.counter.get($iden))', opts=opts)
                self.notin(role.iden, cdef['permissions']['roles'])
                self.notin(role.iden, await core.callStorm('return($lib.counter.get($iden).permissions.roles)', opts=opts))

                with self.raises(s_exc.AuthDeny):
                    await core.callStorm('$lib.counter.get($iden).set(1)', opts=vopts)

                with self.raises(s_exc.NoSuchIden):
                    await core.callStorm('$lib.counter.get($iden).setPerm($lib.guid(), (1))', opts=opts)

                with self.raises(s_exc.BadArg):
                    await core.callStorm('$lib.counter.get($iden).setPerm($visi, (4))', opts={'vars': {'iden': iden, 'visi': visi.iden}})

                with self.raises(s_exc.BadArg):
                    await core.callStorm('$lib.counter.get($iden).setPerm($visi, (-1))', opts={'vars': {'iden': iden, 'visi': visi.iden}})

                # the props are checked when read, not only when the counter is resolved
                for prop in ('creator', 'created', 'updated', 'permissions'):
                    q = 'return($lib.counter.get($iden).setPerm($user, $lib.auth.easyperm.level.admin))'
                    self.true(await core.callStorm(q, opts={'vars': {'iden': iden, 'user': visi.iden}}))

                    q = f'$c = $lib.counter.get($iden) $c.setPerm($visi, $lib.auth.easyperm.level.deny) return($c.{prop})'
                    with self.raises(s_exc.AuthDeny):
                        await core.callStorm(q, opts=vopts)

                q = 'return($lib.counter.get($iden).setPerm($user, $lib.auth.easyperm.level.admin))'
                self.true(await core.callStorm(q, opts={'vars': {'iden': iden, 'user': visi.iden}}))

                q = '$c = $lib.counter.get($iden) $c.setPerm($visi, $lib.auth.easyperm.level.deny) return($c)'
                with self.raises(s_exc.AuthDeny):
                    await core.callStorm(q, opts=vopts)

                # deny hides the counter
                q = 'return($lib.counter.get($iden).setPerm($user, $lib.auth.easyperm.level.deny))'
                self.true(await core.callStorm(q, opts={'vars': {'iden': iden, 'user': visi.iden}}))

                q = '$l = ([]) for $c in $lib.counter.list() { $l.append($c.iden) } return($l)'
                self.eq((), await core.callStorm(q, opts=vopts))

                with self.raises(s_exc.AuthDeny):
                    await core.callStorm('$lib.counter.get($iden)', opts=vopts)

                # a user may add counters and administers their own
                q = '$c = $lib.counter.add(mine) $c.set(5) return(($c.iden, $c.next(), $c.value))'
                viden, valu, nextvalu = await core.callStorm(q, opts={'user': visi.iden})
                self.eq((5, 6), (valu, nextvalu))

                cdef = await core.callStorm('return($lib.counter.get($iden))', opts={'vars': {'iden': viden}})
                self.eq(visi.iden, cdef['creator'])

                await core.callStorm('$lib.counter.del($iden)', opts={'user': visi.iden, 'vars': {'iden': viden}})

                # admins bypass easyperms
                await visi.setAdmin(True)
                q = '$c = $lib.counter.get($iden) $c.set(40) return($c.next())'
                self.eq(40, await core.callStorm(q, opts=vopts))
                await visi.setAdmin(False)

                await visi.addRule((False, ('counter', 'add')))
                with self.raises(s_exc.AuthDeny):
                    await core.callStorm('$lib.counter.add(newp)', opts={'user': visi.iden})

                self.eq(41, await core.callStorm('return($lib.counter.get($iden).value)', opts=opts))

            # values persist across a restart
            async with self.getTestCore(dirn=dirn) as core:
                q = '$c = $lib.counter.get($iden) return(($c.name, $c.value, $c.next()))'
                self.eq(('visi', 41, 41), await core.callStorm(q, opts={'vars': {'iden': iden}}))

    async def test_lib_stormlib_counter_mirror(self):

        async with self.getTestCluster({'cortex': {'mirrors': 2}}) as clus:

            core = clus.cortex
            core01 = clus.svcs['001.cortex']
            core02 = clus.svcs['002.cortex']

            iden = await core.callStorm('return($lib.counter.add(tickets).iden)')
            await core01.sync()
            await core02.sync()

            opts = {'vars': {'iden': iden}}
            nextq = 'return($lib.counter.get($iden).next())'

            # no sync between calls, the sequence is still gapless
            valus = []
            for _ in range(3):
                for cell in (core, core01, core02):
                    valus.append(await cell.callStorm(nextq, opts=opts))

            self.eq(list(range(9)), valus)

            with mock.patch.object(core, 'getCounterNext', wraps=core.getCounterNext) as nextspy:
                with mock.patch.object(core, 'getCounterValue', wraps=core.getCounterValue) as valuspy:
                    q = '$c = $lib.counter.get($iden) $n = $c.next() return(($n, $c.value))'
                    self.eq((9, 10), await core01.callStorm(q, opts=opts))
                    self.eq(1, nextspy.call_count)
                    self.eq(1, valuspy.call_count)

            await core01.callStorm('$lib.counter.get($iden).set(100)', opts=opts)
            self.eq(100, await core02.callStorm('return($lib.counter.get($iden).value)', opts=opts))
            self.eq(100, await core02.callStorm(nextq, opts=opts))
            self.eq(101, await core.callStorm('return($lib.counter.get($iden).value)', opts=opts))
