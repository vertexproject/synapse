import synapse.exc as s_exc
import synapse.common as s_common

import synapse.telepath as s_telepath
import synapse.tests.utils as s_t_utils
import synapse.tools.service.backup as s_tools_backup

class TrigTest(s_t_utils.SynTest):

    async def test_trigger_async_base(self):

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:

                await core.stormlist('trigger.add node:add --async --form inet:ip { [+#foo] $lib.queue.gen(foo).put($node.nid) }')

                await core.callStorm('[ inet:ip=1.2.3.4 ]')

                msgs = await core.stormlist('trigger.list')
                self.stormIsInPrint('Y    Y       node:add   inet:ip', msgs)

                self.nn(await core.callStorm('return($lib.queue.gen(foo).pop(wait=(true)))'))
                nodes = await core.nodes('inet:ip=1.2.3.4')
                self.nn(nodes[0].get('#foo'))

                # test dynamically updating the trigger async to off
                await core.stormlist('$lib.view.get().triggers.0.async = (false)')
                nodes = await core.nodes('[ inet:ip=5.5.5.5 ]')
                self.nn(nodes[0].get('#foo'))
                self.nn(await core.callStorm('return($lib.queue.gen(foo).pop(wait=(true)))'))

                # reset the trigger to async...
                await core.stormlist('$lib.view.get().triggers.0.async = (true)')

                # kill off the async consumer and queue up some requests
                # to test persistance and proper resuming...
                await core.view.finiTrigTask()

                trigiden = await core.callStorm('return($lib.view.get().triggers.0.iden)')
                self.nn(trigiden)

                await core.view.addTrigQueue({'nid': 1, 'trig': trigiden})
                await core.view.addTrigQueue({'nid': 1, 'trig': s_common.guid()})

                nodes = await core.nodes('[ inet:ip=9.9.9.9 ]')
                self.none(nodes[0].get('#foo'))
                self.none(await core.callStorm('return($lib.queue.gen(foo).pop())'))

                q = '''$u=$lib.auth.users.get($auto.opts.user)
                $s=`f={$auto.opts.form} v={$auto.opts.valu} u={$u.name}`
                $lib.log.info($s) [ test:guid="*" +#nodeadd]'''
                tdef = {'cond': 'node:add', 'form': 'test:str', 'storm': q}
                await core.view.addTrigger(tdef)
                with self.getLoggerStream('synapse.storm.log') as stream:
                    await core.nodes('[ test:str=foo ]')
                    await stream.expect('f=test:str v=foo u=root', timeout=12)

                self.len(1, await core.nodes('test:guid#nodeadd'))
                unfo = await core.addUser('someuser')
                await core.setUserAdmin(unfo.get('iden'), True)
                with self.getLoggerStream('synapse.storm.log') as stream:
                    await core.nodes('[ test:str=bar ]', opts={'user': unfo.get('iden')})
                    await stream.expect('f=test:str v=bar u=someuser', timeout=12)

                self.len(2, await core.nodes('test:guid#nodeadd'))

            async with self.getTestCore(dirn=dirn) as core:

                self.nn(await core.callStorm('return($lib.queue.gen(foo).pop(wait=(true)))'))
                nodes = await core.nodes('inet:ip=9.9.9.9')
                self.nn(nodes[0].get('#foo'))
                self.none(core.view.trigqueue.last())

                # lets fork a view and hamstring it's trigger queue and make sure we can't merge
                viewiden = await core.callStorm('return($lib.view.get().fork().iden)')

                view = core.getView(viewiden)
                await view.finiTrigTask()

                opts = {'view': viewiden}
                await core.stormlist('trigger.add node:add --async --form inet:ip { [+#foo] $lib.queue.gen(foo).put($node.nid) }', opts=opts)
                nodes = await core.nodes('[ inet:ip=123.123.123.123 ]', opts=opts)

                with self.raises(s_exc.CantMergeView):
                    await core.nodes('$lib.view.get().merge()', opts=opts)

                await core.nodes('$lib.view.get().merge(force=(true))', opts=opts)
                self.true(await view.waitfini(timeout=5))

                # merge ends with delView + delLayer removing the fork
                self.none(core.getView(viewiden))

    async def test_trigger_async_mirror(self):

        with self.getTestDir() as dirn:

            path00 = s_common.gendir(dirn, 'core00')
            path01 = s_common.gendir(dirn, 'core01')

            async with self.getTestCore(dirn=path00) as core00:
                await core00.stormlist('trigger.add node:add --async --form inet:ip { [+#foo] $lib.queue.gen(foo).put($node.nid) }')

                await core00.view.finiTrigTask()
                await core00.nodes('[ inet:ip=1.2.3.4 ]')

            s_tools_backup.backup(path00, path01)

            async with self.getTestCore(dirn=path00) as core00:

                url = core00.getLocalUrl()
                core01conf = {'parent': url}
                async with self.getTestCore(dirn=path01, conf=core01conf) as core01:
                    # ensure sync by forcing node construction
                    await core01.nodes('[ou:org=*]')
                    self.nn(await core00.callStorm('return($lib.queue.gen(foo).pop(wait=(true)))'))
                    self.none(await core00.callStorm('return($lib.queue.gen(foo).pop())'))

                    await core01.nodes('[inet:ip=8.8.8.8]')
                    self.nn(await core01.callStorm('return($lib.queue.gen(foo).pop(wait=(true)))'))
                    self.none(await core00.callStorm('return($lib.queue.gen(foo).pop())'))
                    self.none(await core01.callStorm('return($lib.queue.gen(foo).pop())'))

                    self.nn(core00.view.trigtask)
                    self.none(core01.view.trigtask)

    async def test_trigger_recursion(self):
        async with self.getTestCore() as core:
            tdef = {'cond': 'node:add', 'form': 'test:guid', 'storm': '[ test:guid="*" ]'}
            await core.view.addTrigger(tdef)
            with self.raises(s_exc.RecursionLimitHit):
                await core.nodes('[ test:guid="*" ]')

    async def test_modification_persistence(self):

        with self.getTestDir() as fdir:

            async with self.getTestCore(dirn=fdir) as core:
                iden = s_common.guid()
                tdef = {'cond': 'node:add', 'form': 'inet:ip', 'storm': '[test:int=1] | testcmd'}
                await core.view.addTrigger(tdef)

                triggers = await core.view.listTriggers()
                self.eq(triggers[0][1].tdef['storm'], '[test:int=1] | testcmd')

                iden = triggers[0][0]
                await core.view.setTriggerInfo(iden, {'storm': '[test:int=2 :name=4] | testcmd'})
                triggers = await core.view.listTriggers()
                self.eq(triggers[0][1].tdef['storm'], '[test:int=2 :name=4] | testcmd')

                # Sad cases
                with self.raises(s_exc.BadSyntax):
                    await core.view.setTriggerInfo(iden, {'storm': ' | | badstorm '})

                with self.raises(s_exc.NoSuchIden):
                    await core.view.setTriggerInfo('deadb33f', {'storm': 'test:innt'})

    async def test_trigger_basics(self):

        async with self.getTestCoreAndProxy() as (core, prox):

            view = core.view

            # node:add case
            q = '''$u=$lib.auth.users.get($auto.opts.user)
            $s=`f={$auto.opts.form} v={$auto.opts.valu} u={$u.name}`
            $lib.log.info($s) [ test:guid="*" +#nodeadd]'''
            tdef = {'cond': 'node:add', 'form': 'test:str', 'storm': q}
            await view.addTrigger(tdef)
            with self.getLoggerStream('synapse.storm.log') as stream:
                await core.nodes('[ test:str=foo ]')
                await stream.expect('f=test:str v=foo u=root', timeout=6)
            self.len(1, await core.nodes('test:guid#nodeadd'))

            # node:del case
            tdef = {'cond': 'node:del', 'storm': '[ test:guid="*" +#nodedel ]', 'form': 'test:str'}
            await view.addTrigger(tdef)
            await core.nodes('test:str=foo | delnode')
            self.len(1, await core.nodes('test:guid#nodedel'))

            # tag:add case
            tdef = {'cond': 'tag:add', 'storm': '[ test:guid="*" +#tagadd]', 'tag': 'footag'}
            await view.addTrigger(tdef)
            await core.nodes('[ test:str=foo +#footag ]')
            self.len(1, await core.nodes('test:guid#tagadd'))

            # tag:add globbing and storm var
            tdef = {'cond': 'tag:add',
                    'storm': '$lib.log.info($auto.opts.tag) [ +#count test:str=$auto.opts.tag ]',
                    'tag': 'a.*.c'}
            await view.addTrigger(tdef)
            await core.nodes('[ test:str=foo +#a.b ]')
            with self.getLoggerStream('synapse.storm.log') as stream:
                await core.nodes('[ test:str=foo +#a.b.c ]')
                await stream.expect('a.b.c', timeout=6)

            await core.nodes('[ test:str=foo +#a.b.ccc ]')
            self.len(1, await core.nodes('#count'))
            self.len(1, await core.nodes('test:str=a.b.c'))

            tdef = {'cond': 'tag:add', 'storm': '[ +#count test:str=$auto.opts.tag ]', 'tag': 'foo.**.baz'}
            await view.addTrigger(tdef)
            await core.nodes('[ test:str=foo +#foo.1.2.3.baz ]')
            self.len(1, await core.nodes('test:str=foo.1.2.3.baz'))

            # tag:del case
            tdef = {'cond': 'tag:del', 'storm': '[ test:guid="*" +#tagdel ]', 'tag': 'footag'}
            await view.addTrigger(tdef)
            await core.nodes('test:str=foo [ -#footag ]')
            self.len(1, await core.nodes('test:guid#tagdel'))

            # Form/tag add
            tdef = {'cond': 'tag:add', 'storm': '[ test:guid="*" +#formtagadd]', 'tag': 'bartag',
                    'form': 'test:str'}
            await view.addTrigger(tdef)
            await core.nodes('[ test:str=foo +#bartag ]')
            self.len(1, await core.nodes('test:guid#formtagadd'))

            # Wrong form/right tag add doesn't fire
            await core.nodes('test:int=5 | delnode')
            self.len(0, await core.nodes('test:int=5'))
            await core.nodes('[ test:auto=1 +#bartag ]')
            self.len(0, await core.nodes('test:int=5'))

            # Right form/wrong tag add doesn't fire
            await core.nodes('[ test:str=bar +#footag ]')
            self.len(0, await core.nodes('test:int=5'))

            # Prop set
            q = '''$s=`pf={$auto.opts.propfull} pn={$auto.opts.propname}` $lib.log.info($s)
            [ test:guid="*" +#propset ]'''
            tdef = {'cond': 'prop:set',
                    'storm': q,
                    'prop': 'test:type10:intprop'}
            await view.addTrigger(tdef)
            await core.nodes('[ test:type10=1 ]')
            with self.getLoggerStream('synapse.storm.log') as stream:
                await core.nodes('[ test:type10=1 :intprop=25 ]')
                await stream.expect('pf=test:type10:intprop pn=intprop', timeout=6)
            self.len(1, await core.nodes('test:guid#propset'))

            # Test re-setting doesn't fire
            await core.nodes('test:int=6 | delnode')
            await core.nodes('[ test:type10=1 :intprop=25 ]')
            self.len(0, await core.nodes('test:int=6'))

            # Add trigger with iden
            iden = s_common.guid()
            tdef0 = {'cond': 'node:add', 'storm': '[ +#withiden ]', 'form': 'test:int', 'iden': iden}
            pdef0 = await view.addTrigger(tdef0)
            self.nn(await view.getTrigger(iden))
            await core.nodes('[ test:int=77 ]')
            self.len(1, await core.nodes('test:int#withiden'))

            # iden embedded in vars
            q = '+test:str~=log $s=`test {$auto.type} {$auto.iden}` $lib.log.info($s, ({"iden": $auto.iden}))'
            tdef = {'cond': 'node:add', 'form': 'test:str', 'storm': q}
            await view.addTrigger(tdef)
            with self.getLoggerStream('synapse.storm.log') as stream:
                await core.nodes('[ test:str=logit ]')
                await stream.expect(f'test trigger {tdef.get("iden")}', timeout=6)

            msgs = stream.jsonlines()
            self.true(len([m for m in msgs if m['params'].get('iden') == tdef.get('iden')][0]))

            # Attempting to add trigger with existing iden raises
            with self.raises(s_exc.DupIden):
                tdef = {'cond': 'node:add', 'storm': '[ +#dupiden ]', 'form': 'test:int', 'iden': iden}
                await view.addTrigger(tdef)
            self.eq(pdef0.get('storm'), (await view.getTrigger(iden)).tdef.get('storm'))

            with self.raises(s_exc.DupIden):
                tdef = {'cond': 'node:add', 'storm': '[ +#dupiden ]', 'form': 'test:int', 'iden': view.iden}
                await view.addTrigger(tdef)

            with self.raises(s_exc.NoSuchIden):
                await view.delTrigger(view.iden)
            self.nn(core.auth.getAuthGate(view.iden))

            # Bad trigger parms
            with self.raises(s_exc.SchemaViolation):
                await view.addTrigger({'cond': 'nocond', 'storm': 'test:int=4', 'form': 'test:str'})

            with self.raises(s_exc.BadSyntax):
                await view.addTrigger({'cond': 'node:add', 'storm': ' | | badstorm ', 'form': 'test:str'})

            with self.raises(s_exc.BadOptValu):
                await view.addTrigger({'cond': 'node:add', 'storm': 'test:int=4', 'form': 'test:str', 'tag': 'foo'})

            with self.raises(s_exc.SchemaViolation):
                await view.addTrigger({'cond': 'prop:set', 'storm': 'test:int=4', 'form': 'test:str', 'prop': 'foo'})

            with self.raises(s_exc.SchemaViolation):
                await view.addTrigger({'cond': 'prop:set', 'storm': 'test:int=4', 'prop': 'test:str.hehe'})

            with self.raises(s_exc.SchemaViolation):
                await view.addTrigger({'cond': 'tag:add', 'storm': '[ +#count test:str=$tag ]'})

            with self.raises(s_exc.BadOptValu):
                tdef = {'cond': 'tag:add', 'storm': '[ +#count test:str=$tag ]', 'tag': 'foo', 'prop': 'test:str'}
                await view.addTrigger(tdef)

            with self.raises(s_exc.SchemaViolation):
                await view.addTrigger({'cond': 'node:add', 'storm': 'test:int=4', 'form': 'test:str', 'iden': 'foo'})

            # bad tagmatch
            with self.raises(s_exc.SchemaViolation):
                await view.addTrigger({'cond': 'tag:add', 'storm': '[ +#count test:str=$tag ]', 'tag': 'foo&baz'})

            # View iden mismatch
            trigiden = s_common.guid()
            viewiden = s_common.guid()
            tdef = {'iden': trigiden, 'cond': 'node:add', 'storm': 'test:int=4', 'form': 'test:int', 'view': viewiden}
            await view.addTrigger(tdef)
            trigger = await view.getTrigger(trigiden)
            self.eq(trigger.get('view'), view.iden)
            with self.raises(s_exc.BadArg) as exc:
                await view.setTriggerInfo(trigiden, {'view': viewiden})
            self.eq(exc.exception.get('mesg'), 'Trigger property is not editable: view')
            await view.delTrigger(trigiden)

            # Trigger list
            triglist = await view.listTriggers()
            self.len(10, triglist)

            # Delete not a trigger
            with self.raises(s_exc.NoSuchIden):
                await view.delTrigger('foo')

            # Delete trigger
            iden = [iden for iden, r in triglist if r.tdef['cond'] == 'prop:set'][0]
            await core.nodes('test:int=6 | delnode')
            await view.delTrigger(iden)

            # The deleted trigger shall not fire
            await core.nodes('[ test:type10=3 :intprop=25 ]')
            self.len(0, await core.nodes('test:int=6'))

            with self.raises(s_exc.NoSuchIden):
                await view.delTrigger(b'badiden')

            # Mod trigger

            iden = [iden for iden, r in triglist if r.tdef['cond'] == 'tag:add' and r.tdef.get('form') == 'test:str'][0]

            await view.setTriggerInfo(iden, {'storm': '[ test:int=42 ]'})
            await core.nodes('[ test:str=foo4 +#bartag ]')
            self.len(1, await core.nodes('test:int=42'))

            # a trigger's condition (form/tag/prop) is baked into the view's dispatch
            # tables at add time and is not a "dynamic" field -- attempting to edit it
            # must fail cleanly, not with an internal-sounding key-name error.
            with self.raises(s_exc.BadArg) as exc:
                await view.setTriggerInfo(iden, {'form': 'test:int'})
            self.eq(exc.exception.get('mesg'), 'Trigger property is not editable: form')

            with self.raises(s_exc.BadArg) as exc:
                await view.setTriggerInfo(iden, {'tag': 'newtag'})
            self.eq(exc.exception.get('mesg'), 'Trigger property is not editable: tag')

            with self.raises(s_exc.BadArg) as exc:
                await view.setTriggerInfo(iden, {'prop': 'test:str:tick'})
            self.eq(exc.exception.get('mesg'), 'Trigger property is not editable: prop')

            opts = {'vars': {'iden': iden}}
            with self.raises(s_exc.BadArg):
                await core.callStorm('$lib.trigger.mod($iden, ({"form": "test:int"}))', opts=opts)

            # trigger.mod no longer advertises --form/--tag/--prop (they never worked); they
            # are now rejected as unrecognized options before the backend is ever reached.
            msgs = await core.stormlist(f'trigger.mod --form test:int {iden}')
            self.stormIsInErr('Expected', msgs)

            # the remaining documented flags still apply cleanly
            msgs = await core.stormlist(f'trigger.mod --name renamed --enabled (false) {iden}')
            self.stormHasNoWarnErr(msgs)
            trig = await view.getTrigger(iden)
            self.eq(trig.get('name'), 'renamed')
            self.false(trig.get('enabled'))
            await view.setTriggerInfo(iden, {'enabled': True})

            # Delete a tag:add
            iden2 = [iden for iden, r in triglist if r.tdef['cond'] == 'tag:add' and r.tdef.get('form') is None][0]
            await view.delTrigger(iden2)

            # A rando user can't manipulate triggers

            user = await core.auth.addUser('fred')
            await user.setPasswd('fred')

            url = core.getLocalUrl()

            async with await s_telepath.openurl(url, user='fred') as fred:
                # Trigger list other user
                self.len(0, await fred.callStorm('return ($lib.trigger.list())'))

                with self.raises(s_exc.AuthDeny):
                    tdef = {'cond': 'node:add', 'storm': '[ test:int=1 ]', 'form': 'test:str'}
                    opts = {'vars': {'tdef': tdef}}
                    q = 'return ($lib.trigger.add($tdef))'
                    await fred.callStorm(q, opts=opts)

                # Delete trigger auth failure
                with self.raises(s_exc.BadArg):
                    await fred.callStorm(f'$lib.trigger.del({iden})')

                # Mod trigger auth failure
                opts = {'vars': {'iden': iden}}
                with self.raises(s_exc.BadArg):
                    await fred.callStorm('$lib.trigger.mod($iden, "{#foo}")', opts=opts)

            # additional NoSuchIden failures
            with self.raises(s_exc.NoSuchIden):
                await view.getTrigger('newp')

            with self.raises(s_exc.NoSuchIden):
                await view.delTrigger('newp')

            with self.raises(s_exc.NoSuchIden):
                await view.setTriggerInfo('newp', {'enabled': True})

            # mop up some coverage
            msgs = await core.stormlist('trigger.add tag:del --form inet:ip --tag zoinks { [+#bar] }')
            self.stormHasNoWarnErr(msgs)

            msgs = await core.stormlist('trigger.add tag:del --tag zoinks.* { [+#faz] }')
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('[ inet:ip=1.2.3.4 +#zoinks.foo -#zoinks ]')

            self.len(1, nodes)
            self.nn(nodes[0].getTag('bar'))
            self.nn(nodes[0].getTag('faz'))

            # triggers fire normally even when enterMigrationMode() is active
            await core.nodes('[inet:fqdn=vertex.link +#foo]')
            async with core.enterMigrationMode():
                await core.nodes('inet:fqdn=vertex.link [ +#bar -#foo ]')

    async def test_trigger_delete(self):

        async with self.getTestCore() as core:

            tdef0 = {'cond': 'node:add', 'form': 'test:guid', 'storm': '[test:str=add]'}
            tdef1 = {'cond': 'node:del', 'form': 'test:guid', 'storm': '[test:str=del]'}
            tdef2 = {'cond': 'prop:set', 'prop': 'test:guid:tick', 'storm': '[test:str=set]'}

            tdef0 = await core.view.addTrigger(tdef0)
            tdef1 = await core.view.addTrigger(tdef1)
            tdef2 = await core.view.addTrigger(tdef2)

            await core.nodes('[test:guid="*" :tick=2015] | delnode')
            self.len(3, await core.nodes('test:str'))

            await core.view.delTrigger(tdef0.get('iden'))
            await core.view.delTrigger(tdef1.get('iden'))
            await core.view.delTrigger(tdef2.get('iden'))

            await core.nodes('test:str | delnode')
            await core.nodes('[test:guid="*" :tick=2015] | delnode')

            self.len(0, await core.nodes('test:str'))

    async def test_trigger_tag_globs(self):

        async with self.getTestCore() as core:

            root = await core.auth.getUserByName('root')

            tdef = {'iden': '1', 'user': root.iden, 'cond': 'tag:add', 'storm': '$lib.queue.byname(foo).put(count0)',
                    'tag': 'foo.*.bar', 'enabled': True}
            trig1 = await core.view.triggers.load(tdef)

            tdef = {'iden': '2', 'user': root.iden, 'cond': 'tag:del', 'storm': '$lib.queue.byname(foo).put(count1)',
                    'tag': 'baz.*.faz', 'form': 'test:guid', 'enabled': True}
            trig2 = await core.view.triggers.load(tdef)

            await core.nodes('$lib.queue.add(foo)')

            async def popNextFoo():
                return await core.callStorm('''
                    return ($lib.queue.byname(foo).pop().index(1))
                ''')

            await core.nodes('[ test:guid="*" +#foo.asdf.bar ]')
            await core.nodes('[ test:guid="*" +#baz.asdf.faz ]')
            await core.nodes('#baz.asdf.faz [ -#baz.asdf.faz ]')

            self.eq('count0', await popNextFoo())
            self.eq('count1', await popNextFoo())

            core.view.triggers.pop(trig1.iden)
            core.view.triggers.pop(trig2.iden)

            await core.nodes('test:guid | delnode')

            # Triggers don't fire after they've been deleted

            await core.nodes('[ test:guid="*" +#foo.asdf.bar ]')
            await core.nodes('[ test:guid="*" +#baz.asdf.faz ]')

            await core.nodes('#baz.asdf.faz [ -#baz.asdf.faz ]')

            self.eq(0, await core.callStorm('return ($lib.queue.byname(foo).size())'))

    async def test_trigger_running_perms(self):

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:
                visi = await core.auth.addUser('visi')
                visiiden = visi.iden

                # Verify that triggers are run as user
                tdef = {'cond': 'node:add', 'form': 'test:str', 'storm': '[ test:guid="*" +#nodeadd]', 'user': visi.iden}
                await core.view.addTrigger(tdef)
                await core.nodes('[ test:str=foo ]')
                self.len(0, await core.nodes('test:guid#nodeadd'))

                await visi.addRule((True, ('node', 'tag', 'add')))
                await visi.addRule((True, ('node', 'add')))
                await core.nodes('[ test:str=foo2 ]')
                self.len(1, await core.nodes('test:guid#nodeadd'))

                # If the user is locked, the trigger doesn't run
                await visi.setLocked(True)
                await core.nodes('[ test:str=foo3 ]')
                self.len(1, await core.nodes('test:guid#nodeadd'))

                # A form agnostic tag:add trigger owned by visi, followed by one owned by root
                orphan = s_common.guid()
                tdef = {'cond': 'tag:add', 'tag': 'orphan', 'storm': '[ +#visifired ]', 'user': visiiden, 'iden': orphan}
                await core.view.addTrigger(tdef)

                tdef = {'cond': 'tag:add', 'tag': 'orphan', 'storm': '[ +#rootfired ]', 'user': core.auth.rootuser.iden}
                await core.view.addTrigger(tdef)

                # Queued after the orphan, so draining it shows the orphan was processed
                tdef = {'cond': 'tag:add', 'tag': 'orphan', 'async': True, 'user': core.auth.rootuser.iden,
                        'storm': '$lib.queue.gen(orphans).put($node.repr())'}
                await core.view.addTrigger(tdef)

                await visi.setLocked(False)
                nodes = await core.nodes('[ test:str=pre +#orphan ]')
                self.nn(nodes[0].getTag('visifired'))
                self.nn(nodes[0].getTag('rootfired'))
                self.nn(await core.callStorm('return($lib.queue.gen(orphans).pop(wait=(true)))'))

                newb = await core.auth.addUser('newb')
                await newb.addRule((True, ('node', 'add')))
                await newb.addRule((True, ('node', 'tag', 'add')))

                # Deleting a user leaves its triggers behind
                await core.auth.delUser(visiiden)
                self.none(core.auth.user(visiiden))

            async with self.getTestCore(dirn=dirn) as core:

                # The trigger is loaded after its user was deleted
                self.none(core.auth.user(visiiden))
                newbopts = {'user': (await core.auth.getUserByName('newb')).iden}

                with self.getLoggerStream('synapse.lib.trigger') as stream:

                    # Writes never raise, and every node in the query is written
                    nodes = await core.nodes('[ test:str=a test:str=b +#orphan ]', opts=newbopts)
                    self.len(2, nodes)
                    for node in nodes:
                        self.none(node.getTag('visifired'))
                        self.nn(node.getTag('rootfired'))

                    # The trigger owned by root after the orphan still fires
                    nodes = await core.nodes('[ test:str=c test:str=d +#orphan ]')
                    self.len(2, nodes)
                    for node in nodes:
                        self.nn(node.getTag('rootfired'))

                    stream.seek(0)
                    data = stream.read()

                # The warning is logged once per trigger (the tag:add and node:add ones), without a traceback
                self.eq(1, data.count(f'(trigger {orphan})'))
                self.eq(2, data.count('does not exist'))
                self.notin('Traceback', data)

                # The skip is visible in the trigger info
                pack = core.view.triggers.get(orphan).pack()
                self.eq(visiiden, pack['user'])
                self.none(pack.get('username'))
                self.eq(4, pack['errcount'])
                self.isin('does not exist', pack['lasterrs'][-1])

                # The node:add trigger of the deleted user was skipped for every node written
                nodeadd = [t for _, t in core.view.triggers.list() if t.get('cond') == 'node:add'][0]
                self.eq(4, nodeadd.errcount)
                await core.nodes('test:str=a | delnode')
                self.len(0, await core.nodes('test:str=a'))

                # An async trigger of a deleted user does not break writes
                await core.view.setTriggerInfo(orphan, {'async': True})
                nodes = await core.nodes('[ test:str=e +#orphan ]', opts=newbopts)
                self.nn(nodes[0].getTag('rootfired'))

                # The root trigger is queued after the orphan, so the orphan has been processed once it puts
                for _ in range(5):
                    item = await core.callStorm('return($lib.queue.gen(orphans).pop(wait=(true)))')
                    if item[1] == 'e':
                        break

                self.eq('e', item[1])
                self.eq(5, core.view.triggers.get(orphan).errcount)

                # A view merge is not stalled by the orphaned trigger
                viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
                opts = {'view': viewiden}
                await core.nodes('[ test:str=merged +#orphan ]', opts=opts)

                view = core.getView(viewiden)
                await core.nodes('$lib.view.get().merge()', opts=opts)
                self.true(await view.waitfini(timeout=10))
                self.none(core.getView(viewiden))

                nodes = await core.nodes('test:str=merged')
                self.len(1, nodes)
                self.nn(nodes[0].getTag('rootfired'))

    async def test_trigger_perms(self):

        async with self.getTestCore() as core:

            visi = await core.auth.addUser('visi')
            newb = await core.auth.addUser('newb')

            await visi.addRule((True, ('node', 'tag', 'add', 'foo')))

            async with core.getLocalProxy(user='visi') as proxy:

                with self.raises(s_exc.AuthDeny):
                    tdef = {'cond': 'node:add', 'form': 'inet:ip', 'storm': '[ +#foo ]'}
                    await proxy.callStorm('return ($lib.trigger.add($tdef).get(iden))', opts={'vars': {'tdef': tdef}})

                await visi.addRule((True, ('trigger', 'add')))

                tdef = {'cond': 'node:add', 'form': 'inet:ip', 'storm': '[ +#foo ]'}
                opts = {'vars': {'tdef': tdef}}
                trig = await proxy.callStorm('return ($lib.trigger.add($tdef))', opts=opts)
                iden0 = trig['iden']

                iden1 = s_common.guid()
                tdef = {'cond': 'node:add', 'form': 'inet:ip', 'storm': '[ +#foo ]', 'iden': iden1}
                opts = {'vars': {'tdef': tdef}}
                trig = await proxy.callStorm('return ($lib.trigger.add($tdef))', opts=opts)

                nodes = await core.nodes('[ inet:ip=1.2.3.4 ]')
                self.nn(nodes[0].get('#foo'))

                await proxy.storm('$lib.trigger.del($iden)', opts={'vars': {'iden': iden1}}).list()

            trigs = await core.view.listTriggers()
            trigiden = trigs[0][0]
            self.eq(trigiden, iden0)

            async with core.getLocalProxy(user='newb') as proxy:

                await newb.addRule((True, ('trigger', 'get')))
                with self.raises(s_exc.AuthDeny):
                    await proxy.callStorm('$lib.trigger.del($iden)', opts={'vars': {'iden': trigs[0][0]}})

                with self.raises(s_exc.AuthDeny):
                    opts = {'vars': {'iden': trigiden}}
                    await proxy.callStorm('$lib.trigger.get($iden).enabled = (false)', opts=opts)

                await newb.addRule((True, ('trigger', 'set')))
                opts = {'vars': {'iden': trigiden}}
                await proxy.callStorm('$lib.trigger.get($iden).enabled = (false)', opts=opts)

                await newb.addRule((True, ('trigger', 'del')))
                await proxy.callStorm('$lib.trigger.del($iden)', opts={'vars': {'iden': trigiden}})

            # If the trigger owner loses read perms on the trigger's view, it doesn't fire.
            # Regression test:  it also doesn't stop the pipeline/raise an exception
            await visi.addRule((False, ('view', 'read')), gateiden=core.view.iden)
            await newb.addRule((True, ('node', 'add')))
            async with core.getLocalProxy(user='newb') as proxy:
                self.eq(0, await proxy.count('[inet:ip = ([4, 99]) ] +#foo'))

    async def test_trigger_set_user(self):

        async with self.getTestCore() as core:

            derp = await core.auth.addUser('derp')

            # This is so we can later update the trigger in a view other than the one which it was created
            viewiden = await core.callStorm('$view = $lib.view.get().fork() return($view.iden)')
            inview = {'view': viewiden}

            tdef = {'cond': 'node:add', 'form': 'inet:ip', 'storm': '[ +#foo ]'}
            opts = {'vars': {'tdef': tdef}}

            trig = await core.callStorm('return ($lib.trigger.add($tdef))', opts=opts)
            self.eq(trig.get('user'), core.auth.rootuser.iden)

            nodes = await core.nodes('[ inet:ip=1.2.3.4 ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('foo'))

            opts = {'vars': {'iden': trig.get('iden'), 'derp': derp.iden}}
            await core.callStorm('$lib.trigger.get($iden).user = $derp', opts=opts | inview)

            nodes = await core.nodes('[ inet:ip=8.8.8.8 ]')
            self.len(1, nodes)
            self.none(nodes[0].getTag('foo'))

            trig = await core.callStorm('return ($lib.trigger.get($iden))', opts=opts)
            self.eq(trig.get('user'), derp.iden)

    async def test_trigger_edges(self):
        async with self.getTestCore() as core:
            view = await core.callStorm('return ($lib.view.get().fork().iden)')

            with self.raises(s_exc.SchemaViolation):
                await core.nodes('''
                $tdef = ({
                    'cond':'edge:add',
                    'form':'test:int',
                    'storm':'[+#asdfasdf]'
                })
                $lib.trigger.add($tdef)
            ''')

            with self.raises(s_exc.SchemaViolation):
                await core.nodes('''
                $tdef = ({
                    'cond':'edge:add',
                    'form':'test:int',
                    'storm':'[+#asdfasdf]',
                    'verb':null
                })
                $lib.trigger.add($tdef)
            ''')

            # edge:add
            tdef = {
                'cond': 'edge:add',
                'verb': 'refs',
                'storm': '[ +#neato ] | spin | yield $auto.opts.n2nid | [ +#other ] | [ <(seen)+ { [ meta:source=* :name=$auto.opts.verb ] } ]',
                'view': view,
            }
            await core.nodes('$lib.trigger.add($tdef)', opts={'vars': {'tdef': tdef}}) # only verb

            opts = {'view': view}

            await core.nodes('trigger.add edge:add --verb refs --form test:int { [ +#burrito ] }', opts=opts)   # n1 + edge
            await core.nodes('trigger.add edge:add --verb refs --n2form test:int { [ +#ping ]}', opts=opts)  # edge + n2
            await core.nodes('trigger.add edge:add --verb refs --form test:int --n2form test:int { [ +#pong ]}', opts=opts)  # n1 + verb + n2

            await core.nodes('[ test:str=foo <(refs)+ { [ test:str=bar ] } ]', opts=opts)  # fire the verb-only trigger
            await core.nodes('[ test:int=123 +(refs)> { [ test:str=biz ] } ]', opts=opts)  # fire the n1 trigger and the verb trigger
            await core.nodes('[ test:int=456 <(refs)+ { [ test:str=baz ] } ]', opts=opts)  # fire the n2 trigger and the verb trigger
            await core.nodes('[ test:int=789 +(refs)> { [ test:int=0 ] } ]', opts=opts) # FIRE ALL THE CANNONS

            await core.nodes('[ test:int=9876 +(refs)> { [ test:int=54321 ]}]', opts=opts)  # explicitly hit the cache

            node = await core.nodes('test:int=0', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('other'))

            node = await core.nodes('test:int=123', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('neato'))
            self.nn(node[0].getTag('burrito'))

            node = await core.nodes('test:int=456', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('other'))

            node = await core.nodes('test:int=789', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('neato'))
            self.nn(node[0].getTag('burrito'))
            self.nn(node[0].getTag('ping'))
            self.nn(node[0].getTag('pong'))

            node = await core.nodes('test:str=foo', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('other'))

            node = await core.nodes('test:str=bar', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('neato'))

            node = await core.nodes('test:str=biz', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('other'))

            node = await core.nodes('test:str=baz', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('ping'))
            self.nn(node[0].getTag('neato'))

            node = await core.nodes('test:int=9876', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('neato'))
            self.nn(node[0].getTag('burrito'))
            self.nn(node[0].getTag('ping'))
            self.nn(node[0].getTag('pong'))

            # invalidate the cache
            await core.nodes('trigger.add edge:add --verb refs --form test:int --n2form test:int { [ +#invalid ]}', opts=opts)  # n1 + verb + n2

            node = await core.nodes('[test:int=2468 <(refs)+ { [test:int=1357] }]', opts=opts)
            self.none(node[0].getTag('invalid'))

            node = await core.nodes('test:int=1357', opts=opts)
            self.nn(node[0].getTag('invalid'))

            nodes = await core.nodes('meta:source:name=refs -(seen)> *', opts=opts)  # collates all the n2 nodes
            ndefs = set([
                ('test:int', 0),
                ('test:int', 456),
                ('test:str', 'foo'),
                ('test:str', 'biz'),
                ('test:int', 54321),
                ('test:int', 2468)
            ])
            self.eq(ndefs, set([n.ndef for n in nodes]))

            trigs = await core.callStorm('return($lib.trigger.list())', opts=opts)
            self.len(5, trigs)
            n2 = 0
            for trig in trigs:
                self.eq(trig.get('verb'), 'refs')
                if trig.get('n2form') is not None:
                    n2 += 1
            self.eq(n2, 3)

            await core.nodes('for $trig in $lib.trigger.list() { $lib.trigger.del($trig.iden) }', opts=opts)
            self.len(0, await core.callStorm('return($lib.trigger.list())', opts=opts))

            # edge:del triggers
            await core.nodes('trigger.add edge:del --verb refs  { [ +#cookies ] | spin | yield $auto.opts.n2nid | [ +#milk ] }', opts=opts)  # only edge
            await core.nodes('trigger.add edge:del --verb refs --form test:int { [ +#cupcake ] }', opts=opts) # n1 form + edge
            await core.nodes('trigger.add edge:del --verb refs --n2form test:int { [ +#icecream ] }', opts=opts) # edge + n2 form
            await core.nodes('trigger.add edge:del --verb refs --form test:int --n2form test:int { [ +#croissant ] }', opts=opts) # n1 form + verb + n2 form

            await core.nodes('test:str=foo [ <(refs)- { test:str=bar }]', opts=opts)  # fire the verb-only trigger
            await core.nodes('test:int=123 | edges.del *', opts=opts)  # fire the n1 trigger and verb trigger
            await core.nodes('test:int=456 | edges.del refs --n2', opts=opts)  # fire the n2 trigger and verb trigger
            await core.nodes('test:int=789 [ -(refs)> { test:int=0 } ]', opts=opts)  # fire everything

            await core.nodes('test:int=9876 [ -(refs)> { test:int=54321 } ]', opts=opts)  # explicitly hit the cache

            node = await core.nodes('test:int=0', opts=opts)
            self.nn(node[0].getTag('milk'))

            node = await core.nodes('test:int=123', opts=opts)
            self.nn(node[0].getTag('cupcake'))
            self.nn(node[0].getTag('cookies'))

            # test:int=456 won't have anything on it, but test:str=baz will
            node = await core.nodes('test:int=789', opts=opts)
            self.nn(node[0].getTag('cookies'))
            self.nn(node[0].getTag('icecream'))
            self.nn(node[0].getTag('croissant'))
            self.nn(node[0].getTag('cupcake'))

            node = await core.nodes('test:str=foo', opts=opts)
            self.nn(node[0].getTag('milk'))

            node = await core.nodes('test:str=bar', opts=opts)
            self.nn(node[0].getTag('cookies'))

            node = await core.nodes('test:str=biz', opts=opts)
            self.nn(node[0].getTag('milk'))

            node = await core.nodes('test:str=baz', opts=opts)
            self.nn(node[0].getTag('cookies'))
            self.nn(node[0].getTag('icecream'))

            node = await core.nodes('test:int=9876', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('cookies'))
            self.nn(node[0].getTag('icecream'))
            self.nn(node[0].getTag('croissant'))
            self.nn(node[0].getTag('cupcake'))

            await core.nodes('trigger.add edge:del --verb refs --form test:int --n2form test:int { [ +#scone ] }', opts=opts) # n1 form + verb + n2 form
            node = await core.nodes('test:int=1357 | [ -(refs)> { test:int=2468 } ]', opts=opts)
            self.nn(node[0].getTag('scone'))

            trigs = await core.callStorm('return($lib.trigger.list())', opts=opts)
            self.len(5, trigs)
            n2 = 0
            for trig in trigs:
                self.eq(trig.get('verb'), 'refs')
                if trig.get('n2form') is not None:
                    n2 += 1
            self.eq(n2, 3)

            # make a pair of nodes in the base view, then the edge in the forked, and rip out one of the nodes
            await core.nodes('[test:int=21701 test:int=23209]')
            await core.nodes('test:int=21701 | [ <(refs)+ { test:int=23209 } ]', opts=opts)
            await core.nodes('test:int=21701 | delnode')

            await core.nodes('test:int=23209 | edges.del *', opts=opts)
            node = await core.nodes('test:int=23209', opts=opts)
            self.len(1, node)
            self.nn(node[0].getTag('cookies'))
            self.nn(node[0].getTag('cupcake'))
            # the other two edge:del triggers cannot run because we can't get to n2 anymore

            msgs = await core.stormlist('trigger.list --all')
            self.stormIsInPrint('edge:del   * -(refs)> *', msgs)
            self.stormIsInPrint('edge:del   test:int -(refs)> *', msgs)
            self.stormIsInPrint('edge:del   * -(refs)> test:int', msgs)
            self.stormIsInPrint('edge:del   test:int -(refs)> test:int', msgs)

            await core.nodes('for $trig in $lib.trigger.list() { $lib.trigger.del($trig.iden) }', opts=opts)
            self.len(0, await core.callStorm('return($lib.trigger.list())', opts=opts))

    async def test_trigger_edge_globs(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'verbs': (
                '_foo:beep:boop',
                '_foo:bar:baz',
                '_foo:bar',
                '_see.saw',
                '_ready',
                '_nope',
                '_note',
                '_notes'
            )}}

            await core.nodes('for $verb in $verbs { $lib.model.ext.addEdge(*, $verb, *, ({})) }', opts=opts)

            await core.nodes('trigger.add edge:add --verb _foo* { [ +#foo ] | spin | yield $auto.opts.n2nid | [+#other] }')
            await core.nodes('trigger.add edge:add --verb _see* --form test:int { [ +#n1 ] }')
            await core.nodes('trigger.add edge:add --verb _r* --n2form test:int { [ +#n2 ] }')
            await core.nodes('trigger.add edge:add --verb _no** --form test:int --n2form test:str { [ +#both ] }')

            async with core.enterMigrationMode():
                nodes = await core.nodes('[test:int=123 +(_foo:beep:boop)> { [test:str=neato] }]')
                self.len(1, nodes)
                self.nn(nodes[0].getTag('foo'))

            nodes = await core.nodes('[test:int=123 +(_foo:bar:baz)> { [test:str=neato] }]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('foo'))

            nodes = await core.nodes('test:str=neato')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('other'))

            nodes = await core.nodes('[test:str=stuff +(_see.saw)> { test:str=neato } ]')
            self.len(1, nodes)
            self.none(nodes[0].getTag('n1'))

            nodes = await core.nodes('[test:int=456 +(_see.saw)> { test:str=neato } ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('n1'))

            nodes = await core.nodes('[test:str=neato +(_ready)> { [ test:str=burrito ] } ]')
            self.len(1, nodes)
            self.none(nodes[0].getTag('n2'))

            nodes = await core.nodes('[test:int=456 +(_ready)> { test:int=123 } ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('n2'))

            nodes = await core.nodes('[test:int=789 +(_nope)> { test:int=123 } ]')
            self.len(1, nodes)
            self.none(nodes[0].getTag('both'))

            nodes = await core.nodes('[test:int=789 +(_nope)> { test:str=burrito } ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('both'))

            await core.nodes('trigger.add edge:add --verb _not* --form test:int --n2form test:str { [ +#cache.destroy ] }')

            nodes = await core.nodes('[test:int=135 +(_note)> { [ test:str=koolaidman ] } ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('both'))
            self.nn(nodes[0].getTag('cache.destroy'))

            await core.nodes('for $trig in $lib.trigger.list() { $lib.trigger.del($trig.iden) }')
            self.len(0, await core.callStorm('return($lib.trigger.list())'))

            nodes = await core.nodes('[test:int=12345 +(_note)> { [ test:str=scrambledeggs ] } ]')
            self.len(1, nodes)
            self.len(0, nodes[0].getTags())

            nodes = await core.nodes('[test:int=9876 +(_foo:bar)> { test:str=neato }]')
            self.len(1, nodes)
            self.none(nodes[0].getTag('foo'))

            await core.nodes('trigger.add edge:del --verb _foo* { [ +#del.none ] | spin | yield $auto.opts.n2nid | [+#del.other] }')
            await core.nodes('trigger.add edge:del --verb _see* --form test:int { [ +#del.one ] }')
            await core.nodes('trigger.add edge:del --verb _r* --n2form test:int { [ +#del.two ] }')
            await core.nodes('trigger.add edge:del --verb _no** --form test:int --n2form test:str { [ +#del.all ] }')

            async with core.enterMigrationMode():
                nodes = await core.nodes('test:int=123 | [ -(_foo:beep:boop)> { test:str=neato } ]')
                self.len(1, nodes)
                self.nn(nodes[0].getTag('del.none'))

            nodes = await core.nodes('test:int=123 | [ -(_foo:bar:baz)> { test:str=neato } ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('del.none'))

            nodes = await core.nodes('test:str=neato')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('del.other'))

            nodes = await core.nodes('test:int=456 | [ -(_see.saw)> {test:str=neato} ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('del.one'))

            nodes = await core.nodes('test:int=456 | [ -(_ready)> {test:int=123}]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('del.two'))

            nodes = await core.nodes('test:int=789 | [ -(_nope)> { test:int=123 } ]')
            self.len(1, nodes)
            self.none(nodes[0].getTag('del.all'))

            nodes = await core.nodes('test:int=789 | [ -(_nope)> { test:str=burrito } ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('del.all'))

            await core.nodes('trigger.add edge:del --verb _no** --form test:int --n2form test:str { [ +#cleanup ] }')

            nodes = await core.nodes('test:int=12345 | [ -(_note)> { test:str=scrambledeggs } ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('cleanup'))
            self.nn(nodes[0].getTag('del.all'))

            view = await core.callStorm('return ($lib.view.get().fork().iden)')
            opts = {'view': view}
            await core.nodes('trigger.add edge:del --verb _no** --form test:str { [ +#coffee ] }', opts=opts)
            await core.nodes('trigger.add edge:del --verb _no** --form test:str --n2form test:str { [ +#oeis.a000668 ] }', opts=opts)

            await core.nodes('[test:str=mersenne test:str=prime]')
            await core.nodes('test:str=mersenne [ +(_notes)> { test:str=prime } ]', opts=opts)
            await core.nodes('test:str=prime | delnode')
            node = await core.nodes('test:str=mersenne | edges.del *', opts=opts)
            self.len(1, node)
            self.len(3, node[0].getTags())
            self.nn(node[0].getTag('coffee'))
            self.nn(node[0].getTag('oeis.a000668'))

            await core.nodes('for $trig in $lib.trigger.list() { $lib.trigger.del($trig.iden) }')
            self.len(0, await core.callStorm('return($lib.trigger.list())'))

    async def test_trigger_no_edits(self):

        async with self.getTestCore() as core:

            tdef = {'cond': 'node:add', 'storm': '[ test:int=1 ]', 'form': 'test:str'}
            opts = {'vars': {'tdef': tdef}}
            q = 'return ($lib.trigger.add($tdef))'
            node = await core.callStorm(q, opts=opts)
            opts = {'vars': {'iden': node.get('iden')}}
            ret = await core.callStorm('return($lib.trigger.mod($iden, ({})))', opts=opts)
            self.eq(ret, node.get('iden'))

    async def test_trigger_interface(self):

        async with self.getTestCore() as core:

            tdef = {'cond': 'prop:set', 'storm': '[ test:int=1 ]', 'prop': 'test:interface:size'}
            opts = {'vars': {'tdef': tdef}}
            q = 'return ($lib.trigger.add($tdef))'
            node = await core.callStorm(q, opts=opts)

            tdef = {'cond': 'prop:set', 'storm': '[ test:int=2 ]', 'prop': 'inet:proto:request:client'}
            opts = {'vars': {'tdef': tdef}}
            node = await core.callStorm(q, opts=opts)

            tdef = {'cond': 'prop:set', 'storm': '[ test:str=`iface:{$lib.guid()}` ]', 'prop': 'test:interface:size'}
            opts = {'vars': {'tdef': tdef}}
            node = await core.callStorm(q, opts=opts)

            tdef = {'cond': 'prop:set', 'storm': '[ test:str=`prop:{$lib.guid()}` ]', 'prop': 'test:hasiface:size'}
            opts = {'vars': {'tdef': tdef}}
            node = await core.callStorm(q, opts=opts)

            self.len(0, await core.nodes('test:int'))

            await core.nodes('[ test:hasiface=iface1 :size=10 ]')
            nodes = await core.nodes('test:int')
            self.len(1, nodes)
            self.eq(1, nodes[0].valu())

            await core.nodes('[ test:hasiface=iface2 :client=1.2.3.4 ]')
            nodes = await core.nodes('test:int')
            self.len(2, nodes)
            self.eq(2, nodes[1].valu())

            self.len(1, await core.nodes('test:str^=iface:'))
            self.len(1, await core.nodes('test:str^=prop:'))

            await core.nodes('test:hasiface=iface1 [ :size=20 ]')
            self.len(2, await core.nodes('test:str^=iface:'))
            self.len(2, await core.nodes('test:str^=prop:'))

    async def test_trigger_feed_data(self):
        podes = []

        async with self.getTestCore() as core0:

            node1 = (await core0.nodes('[ test:int=1 ]'))[0]
            await node1.setData('foo', 'bar')
            pack = node1.pack()
            pack[1]['nodedata'] = {'foo': 'bar'}
            podes.append(pack)

            node2 = (await core0.nodes('[ test:int=2 ] | [ +(refs)> { test:int=1 } ]'))[0]
            pack = node2.pack()
            pack[1]['edges'] = (('refs', node1.ndef), )
            podes.append(pack)

            node3 = (await core0.nodes('[ test:int=3 ]'))[0]
            podes.append(node3.pack())

            node = (await core0.nodes('[ test:int=4 ]'))[0]
            pack = node.pack()
            podes.append(pack)

        async with self.getTestCore() as core1:

            q = '''$u=$lib.auth.users.get($auto.opts.user)
                    $s=`f={$auto.opts.form} v={$auto.opts.valu} u={$u.name}`
                    $lib.log.info($s) [ test:guid="*" +#nodeadd]'''
            tdef = {'cond': 'node:add', 'form': 'test:str', 'storm': q}
            await core1.view.addTrigger(tdef)
            tdef = {'cond': 'node:add', 'form': 'test:int', 'storm': q}
            await core1.view.addTrigger(tdef)

            with self.getLoggerStream('synapse.storm.log') as stream:
                await core1.addFeedData(podes)
                await stream.expect('f=test:int v=1 u=root', timeout=6)
                await stream.expect('f=test:int v=2 u=root', timeout=6)
                await stream.expect('f=test:int v=3 u=root', timeout=6)
                await stream.expect('f=test:int v=4 u=root', timeout=6)
            self.len(4, await core1.nodes('test:guid#nodeadd'))
