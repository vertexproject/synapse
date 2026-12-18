import gc
import asyncio
import weakref
import textwrap
import urllib.parse as u_parse
import unittest.mock as mock

import synapse.exc as s_exc
import synapse.common as s_common
import synapse.cortex as s_cortex
import synapse.telepath as s_telepath
import synapse.datamodel as s_datamodel

import synapse.lib.base as s_base
import synapse.lib.coro as s_coro
import synapse.lib.json as s_json
import synapse.lib.time as s_time
import synapse.lib.layer as s_layer
import synapse.lib.storm as s_storm
import synapse.lib.editor as s_editor
import synapse.lib.httpapi as s_httpapi
import synapse.lib.msgpack as s_msgpack
import synapse.lib.version as s_version
import synapse.lib.stormtypes as s_stormtypes

import synapse.tests.utils as s_t_utils
from synapse.tests.utils import alist

import synapse.tools.service.backup as s_tools_backup

class StormTest(s_t_utils.SynTest):

    async def test_lib_storm_jsonexpr(self):
        async with self.getTestCore() as core:

            # test a pure const for the msgpack optimization
            retn = await core.callStorm('return((["foo"]))')
            self.eq(retn, ('foo',))

            # test a dynamic multi-entry list
            retn = await core.callStorm('$foo = "foo" return(([$foo, $foo, $foo]))')
            self.eq(retn, ('foo', 'foo', 'foo'))

            retn = await core.callStorm('return(({"foo": "bar", "baz": 10}))')
            self.eq(retn, {'foo': 'bar', 'baz': 10})

            retn = await core.callStorm('$foo=foo $bar=bar return(({$foo: $bar, "baz": 10}))')
            self.eq(retn, {'foo': 'bar', 'baz': 10})

            retn = await core.callStorm('return(({"foo": "bar", "baz": 0x10}))')
            self.eq(retn, {'foo': 'bar', 'baz': 16})

            retn = await core.callStorm('''
                $list = (["foo"])
                $list.append(bar)
                return($list)
            ''')
            self.eq(retn, ('foo', 'bar'))

            retn = await core.callStorm('''
                $dict = ({"foo": "bar"})
                $dict.baz = (10)
                return($dict)
            ''')
            self.eq(retn, {'foo': 'bar', 'baz': 10})

            retn = await core.callStorm('return(([]))')
            self.eq(retn, ())

            retn = await core.callStorm('return((["foo",]))')
            self.eq(retn, ('foo',))

            retn = await core.callStorm('return((["foo" , ]))')
            self.eq(retn, ('foo',))

            retn = await core.callStorm('return(({}))')
            self.eq(retn, {})

            retn = await core.callStorm('return(({"foo": "bar", "baz": 10,}))')
            self.eq(retn, {'foo': 'bar', 'baz': 10})

            retn = await core.callStorm('return(({"foo": "bar", "baz": 10 , }))')
            self.eq(retn, {'foo': 'bar', 'baz': 10})

            q = '''
            $foo = ({"bar": ${[inet:fqdn=foo.com]}})
            for $n in $foo.bar { return($n.repr()) }
            '''
            retn = await core.callStorm(q)
            self.eq(retn, 'foo.com')

            q = '''
            $foo = ([${[inet:fqdn=foo.com]}])
            for $n in $foo.0 { return($n.repr()) }
            '''
            retn = await core.callStorm(q)
            self.eq(retn, 'foo.com')

            with self.raises(s_exc.BadSyntax):
                await core.callStorm('return((["foo" "foo"]))')

            with self.raises(s_exc.BadSyntax):
                await core.callStorm('return((["foo", "foo", ,]))')

            with self.raises(s_exc.BadSyntax):
                await core.callStorm('return(({"foo": "bar" "baz": 10}))')

            with self.raises(s_exc.BadSyntax):
                await core.callStorm('return(({"foo": "bar", "baz": 10, ,}))')

            with self.raises(s_exc.BadSyntax):
                await core.callStorm('return(({"foo": "bar", "baz": foo}))')

            # float and negative number literals in JSON expressions
            retn = await core.callStorm('return(([4.5, 5.6]))')
            self.eq(retn, (4.5, 5.6))

            retn = await core.callStorm('return(([-4, 8]))')
            self.eq(retn, (-4, 8))

            retn = await core.callStorm('return(([-4.349, 40.435]))')
            self.eq(retn, (-4.349, 40.435))

            retn = await core.callStorm('return(({"x": 4.5, "y": -5.6}))')
            self.eq(retn, {'x': 4.5, 'y': -5.6})

            retn = await core.callStorm('return(([0xFF, 0x10]))')
            self.eq(retn, (255, 16))

            # parenthesized number expressions (dollarexpr) inside JSON collections
            retn = await core.callStorm('return(([(-4.349), (40.435)]))')
            self.eq(retn, (-4.349, 40.435))

            # setting a data-typed property with float coordinates
            async with self.getTestCore() as core2:
                await core2.callStorm('[ geo:place=(test,) :geojson=({ "type": "Point", "coordinates": [4.5, 5.6] }) ]')
                await core2.callStorm('[ geo:place=(test,) :geojson=({ "type": "Point", "coordinates": [-4, 8] }) ]')
                await core2.callStorm('[ geo:place=(test,) :geojson=({ "type": "Point", "coordinates": [(-4.349), (40.435)] }) ]')

    async def test_lib_storm_triplequote(self):
        async with self.getTestCore() as core:
            retn = await core.callStorm("""
            return($lib.yaml.load('''
                foo: bar
                baz:
                    - hehe's
                    - haha's
            '''))
            """)
            self.eq(retn, {'foo': 'bar', 'baz': ("hehe's", "haha's")})

            self.eq(''' '"lol"' ''', await core.callStorm("""return(''' '"lol"' ''')"""))

            retn = await core.callStorm("""return(('''foo bar''', '''baz faz'''))""")
            self.eq(retn, ('foo bar', 'baz faz'))
            self.eq("'''", await core.callStorm("""return("'''")"""))

    async def test_lib_storm_formatstring(self):
        async with self.getTestCore() as core:

            msgs = await core.stormlist('''
                [(inet:ip=0.0.0.0 :asn=5 +#foo)
                 (inet:ip=1.1.1.1 :asn=6 +#foo=((3),(4)))]

                $lib.print(`ip={$node.repr()} asn={:asn} foo={#foo} {:asn=5}`)
            ''')
            self.stormIsInPrint('ip=0.0.0.0 asn=5 foo=null true', msgs)
            self.stormIsInPrint("ip=1.1.1.1 asn=6 foo=1970-01-01T00:00:00.000003Z - 1970-01-01T00:00:00.000004Z false", msgs)

            retn = await core.callStorm('''
                $foo = mystr
                return(`format string \\`foo=\\{$foo}\\` returns foo={$foo}`)
            ''')
            self.eq('format string `foo={$foo}` returns foo=mystr', retn)

            self.eq('', await core.callStorm('return(``)'))

            retn = await core.callStorm('''
                $foo=(2)
                function test(x, y) { return(($x+$y)) }

                return(`valu={(1)+$foo+$test(3,(4+$foo))}`)
            ''')
            self.eq('valu=12', retn)

            retn = await core.callStorm('''
                $foo=(2)
                function test(x, y) { return(($x+$y)) }

                return(`valu={(1)+$foo+$test(0x03,(4+$foo))}`)
            ''')
            self.eq('valu=12', retn)

            q = "$hehe=({'k': 'v'}) $fs=`{$hehe}56` return((`{$hehe}56`, $fs))"
            retn = await core.callStorm(q)
            self.eq("{'k': 'v'}56", retn[0])
            self.eq(retn[0], retn[1])

            retn = await core.callStorm('''$foo=bar $baz=faz return(`foo={$foo}
            baz={$baz}
            `)''')
            self.eq(retn, '''foo=bar
            baz=faz
            ''')

            self.eq("foo 'bar'", await core.callStorm("$foo=bar return(`foo '{$foo}'`)"))
            self.eq(r"\'''''bar'''", await core.callStorm(r"$foo=bar return(`\\'\''''{$foo}'''`)"))
            self.eq(r"\bar", await core.callStorm(r"$foo=bar return(`\\{$foo}`)"))
            self.eq(r"\`bar", await core.callStorm(r"$foo=bar return(`\\\`{$foo}`)"))
            self.eq(r"\{bar", await core.callStorm(r"$foo=bar return(`\\\{{$foo}`)"))
            self.eq(r"foo\bar", await core.callStorm(r"$foo=foo $bar=bar return(`{$foo}\\{$bar}`)"))
            self.eq(r"foo \bar", await core.callStorm(r"$foo=foo $bar=bar return(`{$foo} \\{$bar}`)"))

            with self.raises(s_exc.BadSyntax):
                await core.callStorm(r"$foo=bar return(`\\{{$foo}`)")

    async def test_lib_storm_emit(self):
        async with self.getTestCore() as core:
            self.eq(('foo', 'bar'), await core.callStorm('''
                function generate() {
                    emit foo
                    emit bar
                }
                function makelist() {
                    $retn = ()
                    for $item in $generate() { $retn.append($item) }
                    return($retn)
                }
                return($makelist())
            '''))

            self.eq(('vertex.link', 'woot.com'), await core.callStorm('''
                function generate() {
                    [ inet:fqdn=vertex.link inet:fqdn=woot.com ]
                    emit $node.repr()
                }
                function makelist() {
                    $retn = ()
                    for $item in $generate() { $retn.append($item) }
                    return($retn)
                }
                return($makelist())
            '''))

            msgs = await core.stormlist('''
                function generate() {
                    emit foo
                    $lib.raise(omg, omg)
                }
                for $item in $generate() { $lib.print($item) }
            ''')
            self.stormIsInPrint('foo', msgs)
            self.len(1, [m for m in msgs if m[0] == 'err' and m[1][0] == 'StormRaise'])

            msgs = await core.stormlist('''
                function generate(items) {
                    for $item in $items {
                        if ($item = "woot") { stop }
                        emit $item
                    }
                }
                for $item in $generate((foo, woot, bar)) { $lib.print($item) }
            ''')
            self.stormIsInPrint('foo', msgs)
            self.stormNotInPrint('woot', msgs)
            self.stormNotInPrint('bar', msgs)

            msgs = await core.stormlist('''
                function generate(items) {
                    for $item in $items {
                        [ it:dev:str=$item ]
                        if ($node.repr() = "woot") { stop }
                        emit $item
                    }
                }
                for $item in $generate((foo, woot, bar)) { $lib.print($item) }
            ''')
            self.stormIsInPrint('foo', msgs)
            self.stormNotInPrint('woot', msgs)
            self.stormNotInPrint('bar', msgs)

            nodes = await core.nodes('''
                function generate(items) {
                    for $item in $items {
                        if ($item = "woot") { stop }
                        [ it:dev:str=$item ]
                    }
                }
                yield $generate((foo, woot, bar))
            ''')
            self.len(1, nodes)
            self.eq('foo', nodes[0].ndef[1])

            msgs = await core.stormlist('''
                function generate() {
                    for $i in $lib.range(3) {
                        $lib.print(`inner {$i}`)
                        emit $i
                    }
                }
                for $i in $generate() {
                    $lib.print(`outer {$i}`)
                    for $_ in $lib.range(5) {}
                    break
                }
            ''')
            prnt = [m[1]['mesg'] for m in msgs if m[0] == 'print']
            self.eq(prnt, ['inner 0', 'outer 0'])

            # Emit outside an emitter function raises a runtime error with posinfo
            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes('emit foo')
            self.nn(cm.exception.get('highlight'))

            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes('[test:str=emit] emit foo')
            self.nn(cm.exception.get('highlight'))

            # stop cannot cross function boundaries
            q = '''
            function inner(v) {
                if ( $v = 2 ) {
                    stop
                }
                return ( $v )
            }
            function outer(n) {
                for $i in $lib.range($n) {
                    emit $inner($i)
                }
            }
            $N = (5)
            for $valu in $outer($N) {
                $lib.print(`{$valu}/{$N}`)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('1/5', msgs)
            self.stormNotInPrint('2/5', msgs)
            self.stormIsInErr('function inner - Generator control statement "stop" used outside of a generator '
                              'function.',
                              msgs)

            # The function exception raised can be caught.
            q = '''
            function inner(v) {
                if ( $v = 2 ) {
                    stop
                }
                return ( $v )
            }
            function outer(n) {
                for $i in $lib.range($n) {
                    emit $inner($i)
                }
            }
            $N = (5)
            try {
                for $valu in $outer($N) {
                    $lib.print(`{$valu}/{$N}`)
                }
            } catch StormRuntimeError as err {
                $lib.print(`caught: {$err.mesg}`)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('1/5', msgs)
            self.stormNotInPrint('2/5', msgs)
            self.stormIsInPrint('caught: function inner - Generator control statement "stop" used outside of a'
                                ' generator function.',
                                msgs)

            # Outside a function, StopStorm is caught and converted into a StormRuntimeError for the message stream.
            # Since this is tearing down the runtime, it cannot be caught.
            q = '''
            $N = (5)
            for $j in $lib.range($N) {
                if ($j = 2) {
                    stop
                }
                $lib.print(`{$j}/{$N}`)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('1/5', msgs)
            self.stormNotInPrint('2/5', msgs)
            self.stormIsInErr('Generator control statement "stop" used outside of a generator function.',
                              msgs)
            errname = [m[1][0] for m in msgs if m[0] == 'err'][0]
            self.eq(errname, 'StormRuntimeError')

            q = '''
            $N = (5)
            try {
                for $j in $lib.range($N) {
                    if ($j = 2) {
                        stop
                    }
                    $lib.print(`{$j}/{$N}`)
                }
            } catch StormRuntimeError as err {
                $lib.print(`caught: {$err.mesg}`)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('1/5', msgs)
            self.stormNotInPrint('2/5', msgs)
            self.stormNotInPrint('caught:', msgs)
            self.stormIsInErr('Generator control statement "stop" used outside of a generator function.',
                              msgs)

            # Mixing a Loop control flow statement in an emitter to stop its processing
            # will be converted into a catchable StormRuntimeError
            q = '''
            function inner(n) {
                emit $n
                $n = ( $n + 1 )
                emit $n
                $n = ( $n + 1 )
                if ( $n >= 2 ) {
                    break
                }
                emit $n
            }
            $N = (0)
            try {
                for $valu in $inner($N) {
                    $lib.print(`got {$valu}`)
                }
            } catch StormRuntimeError as err {
                $lib.print(`caught: {$err.mesg}`)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('got 1', msgs)
            self.stormNotInPrint('got 2', msgs)
            self.stormIsInPrint('caught: function inner - Loop control statement "break" used outside of a loop.',
                                msgs)

    async def test_lib_storm_intersect(self):
        async with self.getTestCore() as core:
            await core.nodes('''
                [(ou:org=* :names=(foo, bar))]
                [(ou:org=* :names=(foo, baz))]
                [(ou:org=* :names=(foo, hehe))]
            ''')
            nodes = await core.nodes('ou:org | intersect { -> entity:name }', opts={'readonly': True})
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'foo')

            msgs = await core.stormlist('ou:org $foo=$node.value | intersect $foo')
            self.stormIsInErr('intersect arguments must be runtsafe', msgs)

            with self.raises(s_exc.IsReadOnly) as exc:
                await core.nodes('ou:org | intersect { [ou:org=*] }', opts={'readonly': True})
            self.eq(exc.exception.get('mesg'), 'Storm runtime is in readonly mode, cannot create or edit nodes and other graph data.')

    async def test_lib_storm_trycatch(self):

        async with self.getTestCore() as core:
            self.eq(1, await core.callStorm('''
                try {
                    $lib.raise(FooBar, "Foo that bars!", baz=faz)
                    return((0))
                } catch FooBar as err {
                    return((1))
                }
            '''))

            self.eq(1, await core.callStorm('''
                try {
                    $lib.raise(FooBar, "Foo that bars!", baz=faz)
                    return((0))
                } catch (FooBar, BazFaz) as err {
                    return((1))
                } catch * as err {
                    return((2))
                }
            '''))

            self.eq('Gronk', await core.callStorm('''
                try {
                    $lib.raise(Gronk, "Foo that bars!", baz=faz)
                    return((0))
                } catch (FooBar, BazFaz) as err {
                    return((1))
                } catch * as err {
                    return($err.name)
                }
            '''))

            self.eq('Foo', await core.callStorm('''
                try {
                    $lib.telepath.open($url).callStorm("$lib.raise(Foo, bar, hehe=haha)")
                } catch Foo as err {
                    return($err.name)
                }
            ''', opts={'vars': {'url': core.getLocalUrl()}}))

            msgs = await core.stormlist('''
                [ inet:fqdn=vertex.link ]
                try {
                    [ :lolz = 10 ]
                } catch * as err {
                    $lib.print($err.name)
                }
            ''')
            self.stormIsInPrint('NoSuchProp', msgs)
            self.len(1, [m for m in msgs if m[0] == 'node'])

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('''
                    [ inet:fqdn=vertex.link ]
                    try {
                        [ :lolz = 10 ]
                    } catch FooBar as err {}
                ''')

            with self.raises(s_exc.NoSuchForm):
                await core.nodes('''
                    try {
                        [ hurr:durr=vertex.link ]
                    } catch FooBar as err {}
                ''')

            # We will do lookups with the Raises command to raise the proper synerr
            with self.raises(s_exc.NoSuchForm):
                await core.nodes('''
                    try {
                        $lib.raise(NoSuchForm, 'mesg here')
                    } catch FooBar as err {}
                ''')

            # We punch through the errname in the exception
            with self.raises(s_exc.StormRaise) as cm:
                await core.nodes('''
                    try {
                        $lib.raise(NoSuchExceptionNewpers, 'mesg here')
                    } catch FooBar as err {}
                ''')
            self.eq(cm.exception.errname, 'NoSuchExceptionNewpers')
            self.eq(cm.exception.get('errname'), 'NoSuchExceptionNewpers')

            self.len(1, await core.nodes('''
                [ inet:fqdn=vertex.link ]
                try {
                    $lib.print($node.repr())
                } catch FooBar as err {
                    $lib.print(FooBar)
                }
            '''))

            self.len(1, await core.nodes('''
                try {
                    [ inet:fqdn=vertex.link ]
                } catch FooBar as err {
                    $lib.print(FooBar)
                }
            '''))

            self.len(1, await core.nodes('''
                try {
                    $lib.raise(FooBar, foobar)
                } catch FooBar as err {
                    [ inet:fqdn=vertex.link ]
                }
            '''))

            self.len(2, await core.nodes('''
                [ inet:fqdn=woot.link ]
                try {
                    $lib.raise(FooBar, foobar)
                } catch FooBar as err {
                    [ inet:fqdn=vertex.link ]
                }
            '''))

            # Nesting works
            q = '''
            $lib.print('init')
            try {
                $lib.print('nested try catch')
                try {
                    $lib.print('nested raise')
                    $lib.raise($errname, mesg='inner error!')
                } catch foo as err {
                    $lib.print(`caught foo e={$err}`)
                    if $innerRaise {
                        $lib.raise($innererrname, mesg='inner error!')
                    }
                }
                $lib.print('no foo err!')
            } catch bar as err {
                $lib.print(`caught bar e={$err}`)
            }
            $lib.print('fin')'''
            msgs = await core.stormlist(q, {'vars': {'errname': 'foo', 'innererrname': '', 'innerRaise': False, }})
            self.stormIsInPrint('caught foo', msgs)
            self.stormNotInPrint('caught bar', msgs)
            self.stormIsInPrint('fin', msgs)

            msgs = await core.stormlist(q, {'vars': {'errname': 'bar', 'innererrname': '', 'innerRaise': False, }})
            self.stormNotInPrint('caught foo', msgs)
            self.stormIsInPrint('caught bar', msgs)
            self.stormIsInPrint('fin', msgs)

            msgs = await core.stormlist(q, {'vars': {'errname': 'baz', 'innererrname': '', 'innerRaise': False, }})
            self.stormNotInPrint('caught foo', msgs)
            self.stormNotInPrint('caught bar', msgs)
            self.stormNotInPrint('fin', msgs)

            # We can also raise inside of a catch block
            msgs = await core.stormlist(q, {'vars': {'errname': 'foo', 'innererrname': 'bar', 'innerRaise': True, }})
            self.stormIsInPrint('caught foo', msgs)
            self.stormIsInPrint('caught bar', msgs)
            self.stormIsInPrint('fin', msgs)

            msgs = await core.stormlist(q, {'vars': {'errname': 'foo', 'innererrname': 'baz', 'innerRaise': True, }})
            self.stormIsInPrint('caught foo', msgs)
            self.stormNotInPrint('caught bar', msgs)
            self.stormNotInPrint('fin', msgs)

            # The items in the catch list must be a str or list of iterables.
            # Anything else raises a Storm runtime error
            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('''
                try {
                    $lib.raise(foo, test)
                } catch (true) as err{
                    $lib.print('caught')
                }
                ''')

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('''
                try {
                    $lib.raise(foo, test)
                } catch (1) as err {
                    $lib.print('caught')
                }
                ''')

            # A list of mixed objects works
            msgs = await core.stormlist('''
            try {
                $lib.raise(foo, test)
            } catch (1, true, foo) as err {
                $lib.print(`caught err={$err}`)
            }
            ''')
            self.stormIsInPrint('caught err=', msgs)

            # Non-runtsafe Storm works without inbound nodes
            msgs = await core.stormlist('''
            try {
                [ inet:ip=([4, 0]) ]
                $lib.raise(foo, $node.repr())
            } catch * as err {
                $lib.print($err.mesg)
            }
            ''')
            self.stormIsInPrint('0.0.0.0', msgs)

            # info must be json safe
            with self.raises(s_exc.MustBeJsonSafe):
                await core.callStorm('$x="foo" $x=$x.encode() $lib.raise(foo, test, bar=$x)')

    async def test_storm_ifcond_fix(self):

        async with self.getTestCore() as core:
            msgs = await core.stormlist('''
                [ inet:fqdn=vertex.link inet:fqdn=foo.com inet:fqdn=bar.com ]

                function stuff(x) {
                  if ($x.0 = "vertex.link") {
                      return((1))
                  }
                  return((0))
                }

                $alerts = ()
                { $alerts.append($node.repr()) }

                $bool = $stuff($alerts)

                if $bool { $lib.print($alerts) }

                | spin
            ''')
            self.stormNotInPrint('foo.com', msgs)

    async def test_lib_storm_basics(self):
        # a catch-all bucket for simple tests to avoid cortex construction
        async with self.getTestCore() as core:

            with self.raises(s_exc.NoSuchVar):
                await core.nodes('inet:ip=$ipv4')

            with self.raises(s_exc.BadArg):
                await core.nodes('$lib.print(newp)', opts={'vars': {123: 'newp'}})

            # test that runtsafe vars stay runtsafe
            msgs = await core.stormlist('$foo=bar $lib.print($foo) if $node { $foo=$node.value }')
            self.stormIsInPrint('bar', msgs)

            # test storm background command
            await core.nodes('''
                $x = foo
                $lib.queue.add($x)
                function stuff() {
                    [inet:ip=1.2.3.4]
                    background {
                        [it:dev:str=haha]
                        fini{
                            $lib.queue.byname($x).put(hehe)
                        }
                    }
                }
                yield $stuff()
            ''')
            self.eq((0, 'hehe'), await core.callStorm('return($lib.queue.byname(foo).get())'))

            await core.nodes('''$lib.queue.gen(bar)
            background ${ $lib.queue.byname(bar).put(haha) }
            ''')
            self.eq((0, 'haha'), await core.callStorm('return($lib.queue.byname(bar).get())'))

            await core.nodes('$foo = (foo,) background ${ $foo.append(bar) $lib.queue.byname(bar).put($foo) }')
            self.eq((1, ['foo', 'bar']), await core.callStorm('return($lib.queue.byname(bar).get(1))'))

            await core.nodes('$foo = ([["foo"]]) background ${ $foo.0.append(bar) $lib.queue.byname(bar).put($foo) }')
            self.eq((2, [['foo', 'bar']]), await core.callStorm('return($lib.queue.byname(bar).get(2))'))

            with self.raises(s_exc.StormRuntimeError):
                await core.nodes('[ ou:org=*] $text = $node.repr() | background $text')

            with self.raises(s_exc.NoSuchVar):
                await core.nodes('background { $lib.print($foo) }')

            await core.nodes('background ${ $foo=test $lib.print($foo) }')

            await core.nodes('background { $lib.time.sleep(4) }')
            task = await core.callStorm('for $t in $lib.task.list() { if $t.info.background { return($t) } }')
            self.nn(task)
            self.none(task['info'].get('opts'))
            self.eq(core.view.iden, task['info'].get('view'))

            # test $lib.exit() and the StormExit handlers
            msgs = [m async for m in core.view.storm('$lib.exit()')]
            self.eq(msgs[-1][0], 'fini')

            # test that the view command functions correctly
            iden = s_common.guid()
            view0 = await core.callStorm('return($lib.view.get().fork().iden)')
            with self.raises(s_exc.NoSuchVar):
                opts = {'vars': {'view': view0}}
                await core.nodes('view.exec $view { [ ou:org=$iden] }', opts=opts)

            opts = {'vars': {'view': view0, 'iden': iden}}
            self.len(0, await core.nodes('view.exec $view { [ ou:org=$iden] }', opts=opts))

            opts = {'view': view0, 'vars': {'iden': iden}}
            self.len(1, await core.nodes('ou:org=$iden', opts=opts))

            # check safe per-node execution of view.exec
            view1 = await core.callStorm('return($lib.view.get().fork().iden)')
            opts = {'vars': {'view': view1}}
            # lol...
            self.len(1, await core.nodes('''
                [ ou:org=$view :name="[ inet:ip=1.2.3.4 ]" ]
                $foo=$node.repr() $bar=:name
                | view.exec $foo $bar
            ''', opts=opts))

            self.len(1, await core.nodes('inet:ip=1.2.3.4', opts={'view': view1}))

            self.len(0, await core.nodes('$x = (null) if ($x and $x > 20) { [ entity:contact=* ] }'))
            self.len(1, await core.nodes('$x = (null) if (true or $x > 20) { [ entity:contact=* ] }'))

            visi = await core.auth.addUser('visi')
            await visi.setPasswd('secret')
            opts = {'user': visi.iden}

            pkg0 = {
                'name': 'foopkg',
                'version': '0.0.1',
                'modules': (
                    {
                        'name': 'foo.bar',
                        'storm': '''
                            function lol() {
                                [ ou:org=* ]
                                return($node.nid)
                            }
                        ''',
                        'asroot:perms': [['foopkg', 'foo', 'bar']],
                    },
                    {
                        'name': 'foo.baz',
                        'storm': 'function lol() { [ ou:org=* ] return($node.nid) }',
                    },
                )
            }

            emptypkg = {
                'name': 'emptypkg',
                'modules': ({'name': 'emptymod'},),
            }

            strverpkg = {
                'name': 'strvers',
                'version': '0.0.1',
                'modules': ({'name': 'strvers', 'storm': ''},),
                'configvars': (
                    {
                        'name': 'foo',
                        'varname': 'foo',
                        'desc': 'foo desc',
                        'scopes': ['self'],
                        'type': 'inet:fqdn',
                    },
                    {
                        'name': 'bar',
                        'varname': 'bar',
                        'desc': 'bar desc',
                        'scopes': ['global'],
                        'type': ['inet:fqdn', ['str', 'inet:url']],
                    },
                )
            }
            core.loadStormPkg(emptypkg)
            await core.addStormPkg(strverpkg)

            core.loadStormPkg(pkg0)

            await core.nodes('$lib.import(foo.baz)', opts=opts)
            await core.nodes('$lib.import(foo.baz, reqvers="==0.0.1")', opts=opts)
            await core.nodes('$lib.import(foo.baz, reqvers=">=0.0.1")', opts=opts)
            await core.nodes('$lib.import(strvers, reqvers="==0.0.1")', opts=opts)

            with self.raises(s_exc.NoSuchName):
                await core.nodes('$lib.import(emptymod, reqvers=">=0.0.1")', opts=opts)

            with self.raises(s_exc.NoSuchName):
                await core.nodes('$lib.import(foo.baz, reqvers=">=0.0.2")', opts=opts)

            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.import(foo.bar)', opts=opts)

            with self.raises(s_exc.AuthDeny):
                await core.nodes('$lib.import(foo.baz).lol()', opts=opts)

            await visi.addRule((True, ('foopkg', 'foo', 'bar')))
            self.len(1, await core.nodes('yield $lib.import(foo.bar).lol()', opts=opts))

            # Runtime.dyncall/dyniter enforce gatekeys unless running asroot
            await core.setStormVar('dynvar', 'woot')

            gatekeys = ((visi.iden, ('newp',), None),)
            calltodo = s_common.todo('getCellIden')
            itertodo = s_common.todo('itemsStormVar')

            query = await core.getStormQuery('')
            async with core.getStormRuntime(query, opts=opts) as runt:

                with self.raises(s_exc.AuthDeny):
                    await runt.dyncall('cortex', calltodo, gatekeys=gatekeys)

                with self.raises(s_exc.AuthDeny):
                    await alist(runt.dyniter('cortex', itertodo, gatekeys=gatekeys))

                slib = s_stormtypes.Lib(runt)

                with self.raises(s_exc.AuthDeny):
                    await slib.dyncall('cortex', calltodo, gatekeys=gatekeys)

                with self.raises(s_exc.AuthDeny):
                    await alist(slib.dyniter('cortex', itertodo, gatekeys=gatekeys))

                runt.asroot = True

                self.eq(core.iden, await runt.dyncall('cortex', calltodo, gatekeys=gatekeys))
                self.isin(('dynvar', 'woot'), await alist(runt.dyniter('cortex', itertodo, gatekeys=gatekeys)))

                self.eq(core.iden, await slib.dyncall('cortex', calltodo, gatekeys=gatekeys))
                self.isin(('dynvar', 'woot'), await alist(slib.dyniter('cortex', itertodo, gatekeys=gatekeys)))

            # Call a non-existent function on the lib
            msgs = await core.stormlist('$mod = $lib.import(foo.bar) $lib.print($mod) $mod.newp()')
            self.stormIsInPrint('Imported Module foo.bar', msgs)
            self.stormIsInErr('Cannot find name [newp]', msgs)

            self.eq(s_version.commit, await core.callStorm('return($lib.version.commit)'))
            self.eq(s_version.version, await core.callStorm('return($lib.version.synapse)'))
            self.true(await core.callStorm('return($lib.version.matches($lib.version.synapse, ">=2.9.0"))'))
            self.false(await core.callStorm('return($lib.version.matches($lib.version.synapse, ">0.0.1,<2.0"))'))
            # matches also accepts a list for backward compatibility
            self.true(await core.callStorm('return($lib.version.matches($lib.version.synapse.split("."), ">=2.9.0"))'))

            # check that the feed API uses toprim
            email = await core.callStorm('''
                $iden = $lib.guid()
                $props = ({"email": ["visi@vertex.link", {"t": "inet:email"}]})
                $lib.feed.ingest((
                    ( (entity:contact, $iden), ({"props": $props})),
                ))
                entity:contact=$iden
                return(:email)
            ''')
            self.eq(email, 'visi@vertex.link')

            email = await core.callStorm('''
                $iden = $lib.guid()
                $props = ({"email": ["visi@vertex.link", {"t": "inet:email"}]})
                yield $lib.feed.genr((
                    ( (entity:contact, $iden), ({"props": $props})),
                ))
                return(:email)
            ''')
            self.eq(email, 'visi@vertex.link')

            # test for $lib.queue.gen()
            self.eq(0, await core.callStorm('return($lib.queue.gen(woot).size())'))
            # and again to test *not* creating it...
            self.eq(0, await core.callStorm('return($lib.queue.gen(woot).size())'))

            self.eq({'foo': 'bar'}, await core.callStorm('return(({    "foo"    :    "bar"   }))'))

            ddef0 = await core.callStorm('return($lib.dmon.add(${ $lib.queue.gen(hehedmon).put(lolz) $lib.time.sleep(10) }, name=hehedmon))')
            ddef1 = await core.callStorm('return($lib.dmon.get($iden))', opts={'vars': {'iden': ddef0.get('iden')}})
            self.none(await core.callStorm('return($lib.dmon.get(newp))'))

            tasks = [t for t in core.boss.tasks.values() if t.name == 'storm:dmon']
            self.true(len(tasks) == 1 and tasks[0].info.get('view') == core.view.iden)

            self.eq(ddef0['iden'], ddef1['iden'])

            self.eq((0, 'lolz'), await core.callStorm('return($lib.queue.gen(hehedmon).get(0))'))

            task = core.stormdmons.getDmon(ddef0['iden']).task
            self.true(await core.callStorm('return($lib.dmon.bump($iden))', opts={'vars': {'iden': ddef0['iden']}}))
            self.ne(task, core.stormdmons.getDmon(ddef0['iden']).task)

            self.true(await core.callStorm('return($lib.dmon.stop($iden))', opts={'vars': {'iden': ddef0['iden']}}))
            self.none(core.stormdmons.getDmon(ddef0['iden']).task)
            self.false(await core.callStorm('return($lib.dmon.get($iden).enabled)', opts={'vars': {'iden': ddef0['iden']}}))
            self.false(await core.callStorm('return($lib.dmon.stop($iden))', opts={'vars': {'iden': ddef0['iden']}}))
            self.eq('stopped', await core.callStorm('return($lib.dmon.get($iden).status)', opts={'vars': {'iden': ddef0['iden']}}))

            self.false(await core.callStorm('return($lib.dmon.bump($iden))', opts={'vars': {'iden': ddef0['iden']}}))
            self.none(core.stormdmons.getDmon(ddef0['iden']).task)
            self.false(await core.callStorm('return($lib.dmon.get($iden).enabled)', opts={'vars': {'iden': ddef0['iden']}}))

            async with core.getLocalProxy() as proxy:
                self.false(await proxy.bumpStormDmon(ddef0['iden']))
                self.none(core.stormdmons.getDmon(ddef0['iden']).task)

            self.true(await core.callStorm('return($lib.dmon.start($iden))', opts={'vars': {'iden': ddef0['iden']}}))
            self.nn(core.stormdmons.getDmon(ddef0['iden']).task)
            self.true(await core.callStorm('return($lib.dmon.get($iden).enabled)', opts={'vars': {'iden': ddef0['iden']}}))
            self.false(await core.callStorm('return($lib.dmon.start($iden))', opts={'vars': {'iden': ddef0['iden']}}))

            self.false(await core.callStorm('return($lib.dmon.bump(newp))'))
            self.false(await core.callStorm('return($lib.dmon.stop(newp))'))
            self.false(await core.callStorm('return($lib.dmon.start(newp))'))

            self.eq((1, 'lolz'), await core.callStorm('return($lib.queue.gen(hehedmon).get(1))'))

            async with core.getLocalProxy() as proxy:
                self.nn(await proxy.getStormDmon(ddef0['iden']))
                self.true(await proxy.bumpStormDmon(ddef0['iden']))
                self.true(await proxy.disableStormDmon(ddef0['iden']))
                self.true(await proxy.enableStormDmon(ddef0['iden']))
                self.false(await proxy.bumpStormDmon('newp'))
                self.false(await proxy.disableStormDmon('newp'))
                self.false(await proxy.enableStormDmon('newp'))

            await core.callStorm('[ inet:ip=11.22.33.44 :asn=56 inet:asn=99]')
            await core.callStorm('[ ps:person=* +#foo ]')

            view, layr = await core.callStorm('$view = $lib.view.get().fork() return(($view.iden, $view.layers.0.iden))')

            opts = {'view': view}
            self.len(0, await core.callStorm('''
                $list = ()
                $layr = $lib.view.get().layers.0
                for $item in $layr.getStorNodes() {
                    $list.append($item)
                }
                return($list)''', opts=opts))

            await core.addTagProp('_score', ('int', {}), {})
            await core.callStorm('[ inet:ip=11.22.33.44 :asn=99 inet:fqdn=55667788.link +#foo=2020 +#foo:_score=100]', opts=opts)
            await core.callStorm('inet:ip=11.22.33.44 $node.data.set(foo, bar)', opts=opts)
            await core.callStorm('inet:ip=11.22.33.44 [ +(refs)> { inet:asn=99 } ]', opts=opts)

            sodes = await core.callStorm('''
                $list = ()
                $layr = $lib.view.get().layers.0
                for $item in $layr.getStorNodes() {
                    $list.append($item)
                }
                return($list)''', opts=opts)
            self.len(3, sodes)

            ipv4 = await core.callStorm('''
                $list = ()
                $layr = $lib.view.get().layers.0
                for ($buid, $sode) in $layr.getStorNodes() {
                    yield $buid
                }
                +inet:ip
                return($node.repr())''', opts=opts)
            self.eq('11.22.33.44', ipv4)

            sodes = await core.callStorm('inet:ip=11.22.33.44 return($node.getStorNodes())', opts=opts)
            self.eq((1577836800000000, 1577836800000001, 1), sodes[0]['tags']['foo'])
            self.eq((('inet:asn', 99), 16393, None), sodes[0]['props']['asn'])
            self.eq(((4, 185999660), 26, None), sodes[1]['valu'])
            self.eq((('str:lower', 'unicast'), 16385, None), sodes[1]['props']['type'])
            self.eq((('inet:asn', 56), 16393, None), sodes[1]['props']['asn'])

            nodes = await core.nodes('[inet:ip=11.22.33.44 +#bar:_score=200]')

            bylayer = await core.callStorm('inet:ip=11.22.33.44 return($node.getByLayer())', opts=opts)
            self.ne(bylayer['ndef'], layr)
            self.eq(bylayer['props']['asn'], layr)
            self.eq(bylayer['tags']['foo'], layr)
            self.ne(bylayer['props']['type'], layr)
            self.eq(bylayer['tagprops']['foo']['_score'], layr)
            self.ne(bylayer['tagprops']['bar']['_score'], layr)

            ipnid = s_common.ehex(nodes[0].nid)

            msgs = await core.stormlist('inet:ip=11.22.33.44 | merge', opts=opts)
            self.stormIsInPrint(f'{ipnid} inet:ip:asn = 99', msgs)
            self.stormIsInPrint(f"{ipnid} inet:ip#foo = 2020-01-01T00:00:00Z - 2020-01-01T00:00:00.000001Z", msgs)
            self.stormIsInPrint(f'{ipnid} inet:ip#foo:_score = 100', msgs)
            self.stormIsInPrint(f"{ipnid} inet:ip DATA foo = 'bar'", msgs)
            self.stormIsInPrint(f'{ipnid} inet:ip +(refs)>', msgs)

            msgs = await core.stormlist('ps:person | merge --diff', opts=opts)
            self.stormIsInPrint(f'{ipnid} inet:ip:asn = 99', msgs)
            self.stormIsInPrint(f"{ipnid} inet:ip#foo = 2020-01-01T00:00:00Z - 2020-01-01T00:00:00.000001Z", msgs)
            self.stormIsInPrint(f'{ipnid} inet:ip#foo:_score = 100', msgs)
            self.stormIsInPrint(f"{ipnid} inet:ip DATA foo = 'bar'", msgs)
            self.stormIsInPrint(f'{ipnid} inet:ip +(refs)>', msgs)

            await core.callStorm('inet:ip=11.22.33.44 | merge --apply', opts=opts)
            nodes = await core.nodes('inet:ip=11.22.33.44')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('foo'))
            self.propeq(nodes[0], 'asn', 99)

            bylayer = await core.callStorm('inet:ip=11.22.33.44 return($node.getByLayer())', opts=opts)
            self.ne(bylayer['ndef'], layr)
            self.ne(bylayer['props']['asn'], layr)
            self.ne(bylayer['tags']['foo'], layr)

            # confirm that we moved node data and light edges
            self.eq('bar', await core.callStorm('inet:ip=11.22.33.44 return($node.data.get(foo))'))
            self.eq(99, await core.callStorm('inet:ip=11.22.33.44 -(refs)> inet:asn return($node.value)'))
            self.eq(100, await core.callStorm('inet:ip=11.22.33.44 return(#foo:_score)'))

            sodes = await core.callStorm('inet:ip=11.22.33.44 return($node.getStorNodes())', opts=opts)
            self.eq({}, sodes[0])

            with self.raises(s_exc.CantMergeView):
                await core.callStorm('inet:ip=11.22.33.44 | merge')

            # test printing a merge that the node was created in the top layer. We also need to make sure the layer
            # is in a steady state for layer merge --diff tests.

            real_layer = core.layers.get(layr)  # type: s_layer.Layer

            nodes = await core.nodes('[ inet:fqdn=mvmnasde.com ]', opts=opts)
            fqdnnid = s_common.ehex(nodes[0].nid)
            msgs = await core.stormlist('inet:fqdn=mvmnasde.com | merge', opts=opts)

            self.stormIsInPrint(f'{fqdnnid} inet:fqdn = mvmnasde.com', msgs)
            self.stormIsInPrint(f'{fqdnnid} inet:fqdn:host = mvmnasde', msgs)
            self.stormIsInPrint(f'{fqdnnid} inet:fqdn:domain = com', msgs)
            self.stormIsInPrint(f'{fqdnnid} inet:fqdn:issuffix = false', msgs)
            self.stormIsInPrint(f'{fqdnnid} inet:fqdn:iszone = true', msgs)
            self.stormIsInPrint(f'{fqdnnid} inet:fqdn:zone = mvmnasde.com', msgs)

            # Ensure the layer is in a steady state to avoid getting data from
            # dirty sodes in the merge --diff tests. The layrslab commits after each
            # nexus transaction and _storNodeEdits saves the dirty sodes itself, so
            # nothing remains buffered here.
            self.false(real_layer.dirty)

            # test that a user without perms can diff but not apply
            await visi.addRule((True, ('view', 'read')))

            msgs = await core.stormlist('merge --diff --apply', opts={'view': view, 'user': visi.iden})
            self.stormIsInErr('must have permission node.del.inet:fqdn', msgs)

            msgs = await core.stormlist('ps:person | merge --diff', opts={'view': view, 'user': visi.iden})
            self.stormIsInPrint('inet:fqdn = mvmnasde.com', msgs)

            # merge all the nodes with anything stored in the top layer...
            await core.callStorm('''
                for ($nid, $sode) in $lib.view.get().layers.0.getStorNodes() {
                    yield $nid
                }
                | merge --apply
            ''', opts=opts)

            # make a few more edits and merge some of them to test --wipe
            await core.stormlist('[ inet:fqdn=hehehaha.com inet:fqdn=woottoow.com ]')

            layrcount = len(core.layers.values())
            await core.stormlist('[ inet:fqdn=hehehaha.com inet:fqdn=woottoow.com ]', opts=opts)
            oldlayr = await core.callStorm('return($lib.view.get().layers.0.iden)', opts=opts)
            msgs = await core.stormlist('inet:fqdn=hehehaha.com | merge --apply --wipe', opts=opts)
            self.stormHasNoWarnErr(msgs)
            newlayr = await core.callStorm('return($lib.view.get().layers.0.iden)', opts=opts)
            self.ne(oldlayr, newlayr)
            msgs = await core.stormlist('''
                $layr = $lib.view.get().layers.0.iden
                $user = $lib.auth.users.byname(visi)
                $role = $lib.auth.roles.add(ninjas)

                $user.grant($role.iden)

                $user.setAdmin((true), gateiden=$layr)
                $user.addRule(([true, ["foo", "bar"]]), gateiden=$layr)
                $role.addRule(([true, ["baz", "faz"]]), gateiden=$layr)
            ''', opts=opts)
            self.stormHasNoWarnErr(msgs)
            await core.callStorm('$lib.view.get().swapLayer()', opts=opts)
            self.ne(newlayr, await core.callStorm('return($lib.view.get().layers.0.iden)', opts=opts))

            self.true(await core.callStorm('''
                $layr = $lib.view.get().layers.0.iden
                return($lib.auth.users.byname(visi).allowed(foo.bar, gateiden=$layr))
            ''', opts=opts))
            self.true(await core.callStorm('''
                $layr = $lib.view.get().layers.0.iden
                return($lib.auth.users.byname(visi).allowed(baz.faz, gateiden=$layr))
            ''', opts=opts))

            self.len(0, await core.nodes('diff', opts=opts))

            self.len(0, await core.callStorm('''
                $list = ()
                for ($buid, $sode) in $lib.view.get().layers.0.getStorNodes() {
                    $list.append($buid)
                }
                return($list)
            ''', opts=opts))

            self.eq('c8af8cfbcc36ba5dec9858124f8f014d', await core.callStorm('''
                $iden = c8af8cfbcc36ba5dec9858124f8f014d
                [ inet:fqdn=vertex.link <(refs)+ {[ meta:source=$iden ]} ]
                <(refs)- meta:source
                return($node.value)
            '''))

            with self.raises(s_exc.BadArg):
                await core.callStorm('inet:fqdn=vertex.link $tags = $node.globtags(foo.***)')

            nodes = await core.nodes('$form=inet:fqdn [ *$form=visi.com ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:fqdn', 'visi.com'))

            # test non-runtsafe invalid form deref node add
            with self.raises(s_exc.NoSuchForm):
                await core.callStorm('[ it:dev:str=hehe:haha ] $form=$node.value [*$form=lol]')

            async def sleeper():
                await asyncio.sleep(2)
            task = core.schedCoro(sleeper())
            self.false(await s_coro.waittask(task, timeout=0.1))

            # test some StormRuntime APIs directly...
            await core.nodes('[ inet:ip=1.2.3.4 ]')
            await core.nodes('[ ou:org=* ou:org=* :name=dupcorp ]')

            query = await core.getStormQuery('')
            async with core.getStormRuntime(query) as runt:
                self.len(1, await alist(runt.storm('inet:ip=1.2.3.4')))

            count = 5
            for i in range(count):
                await core.nodes('[ test:guid=$lib.guid() +#foo.bar]')
                await core.nodes('[ test:str=$lib.guid() ]')

            # test the node importing works...
            class ExpHandler(s_httpapi.StormHandler):
                async def get(self, name):
                    self.set_header('Content-Type', 'application/x-synapse-nodes')
                    core = await self.getCore()
                    if name == 'kewl':
                        form = 'test:guid'
                    elif name == 'neat':
                        form = 'test:str'
                    else:
                        return
                    async for pode in core.exportStorm(form):
                        self.write(s_msgpack.en(pode))
                        self.flush()

            core.addHttpApi('/api/v3/exptest/(.*)', ExpHandler, {'cell': core})
            port = (await core.addHttpsPort(0, host='127.0.0.1'))[1]
            async with self.getTestCore() as subcore:
                # test that we get nodes, but in this vase, incoming node get priority
                byyield = await subcore.nodes(f'[inet:url="https://127.0.0.1:{port}/api/v3/exptest/neat"] | nodes.import --no-ssl-verify https://127.0.0.1:{port}/api/v3/exptest/kewl')
                self.len(count, byyield)
                for node in byyield:
                    self.eq(node.form.name, 'test:str')
                # we shouldn't grab any of the nodes tagged #foo.bar (ie, all the test:guid nodes)
                bytag = await subcore.nodes('#foo.bar')
                self.len(0, bytag)

                url = await subcore.nodes('inet:url')
                self.len(1, url)
                url = url[0]
                self.propeq(url, 'proto', 'https')
                self.propeq(url, 'path', '/api/v3/exptest/neat')
                self.propeq(url, 'params', '')
                self.propeq(url, 'host', (4, 2130706433), type='inet:ip')
                self.propeq(url, 'base', f'https://127.0.0.1:{port}/api/v3/exptest/neat')
                self.propeq(url, 'port', port)

                # now test that param works
                byyield = await subcore.nodes(f'nodes.import --no-ssl-verify https://127.0.0.1:{port}/api/v3/exptest/kewl')
                self.len(count, byyield)
                for node in byyield:
                    self.eq(node.form.name, 'test:guid')
                    self.isin('foo.bar', node.getTagNames())

                # bad response should give no nodes
                msgs = await subcore.stormlist(f'nodes.import --no-ssl-verify https://127.0.0.1:{port}/api/v3/lolnope/')
                self.stormHasNoErr(msgs)
                self.stormIsInWarn('nodes.import got HTTP error code', msgs)
                nodes = [x for x in msgs if x[0] == 'node']
                self.len(0, nodes)

            # force old-cron behavior which lacks a view
            await core.nodes('cron.add hourly@:03 { inet:ip }')
            for (iden, cron) in core.agenda.list():
                cron.view = None
            await core.nodes('cron.list')

            self.eq({'foo': 'bar', 'baz': 'faz'}, await core.callStorm('''
                return(({ // do foo thing
                    "foo" /* hehe */ : /* haha */ "bar", //lol
                    "baz" // hehe
                    : // haha
                    "faz" // hehe
                }))
            '''))

            self.eq(('foo', 'bar', 'baz'), await core.callStorm('''
                return(([ // do foo thing
                    /* hehe */ "foo" /* hehe */ , /* hehe */ "bar" /* hehe */ , /* hehe */ "baz" /* hehe */
                ]))
            '''))

            # surrogate escapes are not allowed
            with self.raises(s_exc.BadDataValu):
                await core.nodes(" [ test:str='pluto\udcbaneptune' ]")

            nodes = await core.nodes('[ doc:report=* :publisher:name=woot ] $name=:publisher:name [ :publisher={ gen.org $name } ]')
            self.len(1, nodes)
            self.nn(nodes[0].get('publisher'))

            # test regular expressions are case insensitive by default
            await core.nodes(" [ test:str='pluto neptune' ]")
            self.len(1, await core.nodes('test:str~=Pluto'))
            self.len(1, await core.nodes('test:str +test:str~=Pluto'))
            self.true(await core.callStorm('return(("Foo" ~= "foo"))'))
            self.len(0, await core.nodes('test:str~="(?-i:Pluto)"'))
            self.len(0, await core.nodes('test:str +test:str~="(?-i:Pluto)"'))
            self.false(await core.callStorm('return(("Foo" ~= "(?-i:foo)"))'))
            self.true(await core.callStorm('return(("Foo" ~= "(?-i:Foo)"))'))

            query = await core.getStormQuery('')
            async with core.getStormRuntime(query, opts={'user': visi.iden}) as runt:
                with self.raises(s_exc.AuthDeny):
                    runt.reqAdmin(gateiden=layr)

    async def test_storm_node_opts(self):

        async with self.getTestCore() as core:

            await core.stormlist('[ inet:fqdn=vertex.link ]')
            fork = await core.callStorm('return($lib.view.get().fork().iden)')

            opts = {'view': fork, 'node:opts': {'storage': True}}
            msgs = await core.stormlist('inet:fqdn=vertex.link [ +#foo ]', opts=opts)
            nodes = [mesg[1] for mesg in msgs if mesg[0] == 'node']
            self.len(1, nodes)
            self.nn(nodes[0][1]['storage'][1]['meta']['created'])
            self.eq((None, None, None), nodes[0][1]['storage'][0]['tags']['foo'])

            await core.nodes('[ it:host=(h0,) it:physical:host=(h1,) ]')

            opts = {'node:opts': {'selector': True}}
            msgs = await core.stormlist('it:host', opts=opts)
            nodes = {mesg[1][0][0]: mesg[1][1] for mesg in msgs if mesg[0] == 'node'}
            self.len(2, nodes)
            self.eq({'type': 'form', 'name': 'it:host'}, nodes['it:physical:host']['selector'])
            self.eq({'type': 'form', 'name': 'it:host'}, nodes['it:host']['selector'])

            msgs = await core.stormlist('it:host')
            nodes = [mesg[1] for mesg in msgs if mesg[0] == 'node']
            self.len(2, nodes)
            self.false(any('selector' in n[1] for n in nodes))

            msgs = await core.stormlist('it:host', opts={'node:opts': {'selector': False}})
            nodes = [mesg[1] for mesg in msgs if mesg[0] == 'node']
            self.len(2, nodes)
            self.false(any('selector' in n[1] for n in nodes))

            opts = {'node:opts': {'virts': True}}
            q = '''[
                (it:exec:query=* :time=2025-04?)
                (test:str=foo :seen=2020 :bar={[test:str=bar]})
                (test:str=baz :seen=(2020, ?) :polyarry={[test:str=1 test:str=2]})
                (test:str=faz :seen=(2020, *))
                (test:str=multi :poly={[test:int=5]})
                (test:str=multi2 :polyarry={[inet:server=1.2.3.4:80 inet:server=1.2.3.5:80 inet:server=1.2.3.4:90]})
            ]'''
            msgs = await core.stormlist(q, opts=opts)
            nodes = [mesg[1] for mesg in msgs if mesg[0] == 'node']
            self.eq(nodes[0][1]['props']['time'][1]['v']['precision'], (8, {}))

            # a scalar poly hoists its concrete type onto the envelope
            self.eq(nodes[1][1]['props']['bar'], ('bar', {'t': 'test:str'}))

            valu, info = nodes[1][1]['props']['seen']
            self.eq(valu, (1577836800000000, 1577836800000001, 1))
            self.eq(info['t'], 'ival')
            self.eq(info['v']['min'], (1577836800000000, {}))
            self.eq(info['v']['max'], (1577836800000001, {}))
            self.eq(info['v']['duration'], (1, {}))

            valu, info = nodes[2][1]['props']['seen']
            self.eq(valu, (1577836800000000, 0x7fffffffffffffff, 0xffffffffffffffff))
            self.eq(info['v']['min'], (1577836800000000, {}))
            self.eq(info['v']['max'], (0x7fffffffffffffff, {}))
            self.eq(info['v']['duration'], (0xffffffffffffffff, {}))

            # an array container carries no type of its own, its members do
            valu, info = nodes[2][1]['props']['polyarry']
            self.eq(valu, (('1', {'t': 'test:str'}), ('2', {'t': 'test:str'})))
            self.none(info.get('t'))
            self.eq(info['v']['size'], (2, {}))

            valu, info = nodes[3][1]['props']['seen']
            self.eq(valu, (1577836800000000, 0x7ffffffffffffffe, 0xfffffffffffffffe))
            self.eq(info['v']['min'], (1577836800000000, {}))
            self.eq(info['v']['max'], (0x7ffffffffffffffe, {}))
            self.eq(info['v']['duration'], (0xfffffffffffffffe, {}))

            self.eq(nodes[4][1]['props']['poly'][1]['t'], 'test:int')

            valu, info = nodes[5][1]['props']['polyarry']
            self.eq(info['v']['ip'], ((((4, 16909060), 2), ((4, 16909061), 1)), {}))
            self.eq(info['v']['port'], (((80, 2), (90, 1)), {}))
            self.eq(info['v']['size'], (3, {}))

            opts['view'] = fork
            msgs = await core.stormlist('test:str=baz [ -:seen ]', opts=opts)
            nodes = [mesg[1] for mesg in msgs if mesg[0] == 'node']

            # removing the prop removes its virts with it
            self.none(nodes[0][1]['props'].get('seen'))

            valu, info = nodes[0][1]['props']['polyarry']
            self.eq(valu, (('1', {'t': 'test:str'}), ('2', {'t': 'test:str'})))
            self.eq(info['v']['size'], (2, {}))

            msgs = await core.stormlist('[ inet:net=10.0.0.0/24 ]', opts=opts)
            nodes = [mesg[1] for mesg in msgs if mesg[0] == 'node']
            self.eq(nodes[0][1]['valuinfo']['v'].get('mask'), (24, {}))
            self.eq(nodes[0][1]['valuinfo']['v'].get('size'), (256, {}))

            fork = await core.callStorm('return($lib.view.get().fork().iden)', opts=opts)
            opts['view'] = fork

            nodes = await core.nodes('inet:net=10.0.0.0/24', opts=opts)
            await core.nodes('inet:net=10.0.0.0/24 | delnode', opts=opts)
            pode = nodes[0].pack(virts=True)
            self.none(pode[1].get('valuinfo'))

            # test set tag assignment
            nodes = await core.nodes('[ test:str=boo +?#baz="dud" ]')
            self.len(1, nodes)
            self.eq([], nodes[0].getTags())

            nodes = await core.nodes('[ test:str=tag +?#baz?="dud" ]')
            self.len(1, nodes)
            self.eq([('baz', (None, None, None))], nodes[0].getTags())

            nodes = await core.nodes('test:str=tag $seen=:seen [ +#baz?=$seen :seen="2025-11-04T00:00:00Z" ]')
            self.len(1, nodes)
            self.eq([('baz', (None, None, None))], nodes[0].getTags())

            nodes = await core.nodes('test:str=tag $seen=:seen [ +#baz?=$seen ]')
            self.len(1, nodes)
            self.eq([('baz', (1762214400000000, 1762214400000001, 1))], nodes[0].getTags())

            nodes = await core.nodes('test:str=tag [ +#baz?=newp ]')
            self.len(1, nodes)
            self.eq([('baz', (1762214400000000, 1762214400000001, 1))], nodes[0].getTags())

            msgs = await core.stormlist('inet:fqdn=vertex.link | colorize "#00a000"')
            self.stormHasNoWarnErr(msgs)
            nodes = [n[1] for n in msgs if n[0] == 'node']
            self.len(1, nodes)
            self.eq(nodes[0][1]['display']['color'], '#00a000')

            msgs = await core.stormlist('[ it:dev:str="#00a000" it:dev:str="Green" ] | colorize $node.repr()')
            self.stormHasNoWarnErr(msgs)
            nodes = [n[1] for n in msgs if n[0] == 'node']
            self.len(2, nodes)
            self.eq(nodes[0][1]['display']['color'], '#00a000')
            self.eq(nodes[1][1]['display']['color'], 'Green')

            with self.raises(s_exc.BadArg):
                await core.nodes('inet:fqdn=vertex.link | colorize newp')

    async def test_storm_diff_merge(self):

        async with self.getTestCore() as core:
            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')

            altview = {'view': viewiden}
            await core.nodes('[ ou:org=* :name=hehe +#hehe ]')
            await core.nodes('[ ou:org=* :name=haha +#haha ]', opts=altview)

            with self.raises(s_exc.StormRuntimeError):
                nodes = await core.nodes('diff')

            altro = {'view': viewiden, 'readonly': True}
            nodes = await core.nodes('diff | +ou:org', opts=altro)
            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'haha')

            nodes = await core.nodes('diff --prop ou:org', opts=altview)
            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'haha')

            nodes = await core.nodes('diff --prop ou:org:name', opts=altview)
            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'haha')

            nodes = await core.nodes('diff --tag haha', opts=altview)
            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'haha')

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('diff --prop foo:bar', opts=altview)

            with self.raises(s_exc.BadArg) as cm:
                await core.nodes('diff --prop foo:bar --tag newp.newp', opts=altview)
            self.eq(cm.exception.get('mesg'),
                    'You may specify --tag *or* --prop but not both.')

            nodes = await core.nodes('diff | +ou:org', opts=altview)
            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'haha')

            self.len(3, await core.nodes('ou:org | diff | +ou:org', opts=altview))
            nodes = await core.nodes('diff | merge --no-tags --apply', opts=altview)

            nodes = await core.nodes('diff | +ou:org', opts=altview)
            self.len(1, nodes)
            self.nn(nodes[0].getTag('haha'))

            nodes = await core.nodes('ou:org:name=haha')
            self.len(1, nodes)
            self.none(nodes[0].getTag('haha'))

            self.len(2, await core.nodes('ou:org'))
            self.len(1, await core.nodes('entity:name=haha'))
            self.len(1, await core.nodes('ou:org:name=haha'))

            self.len(0, await core.nodes('#haha'))
            self.len(0, await core.nodes('ou:org#haha'))
            self.len(0, await core.nodes('syn:tag=haha'))

            self.len(1, await core.nodes('#haha', opts=altview))
            self.len(1, await core.nodes('ou:org#haha', opts=altview))
            self.len(1, await core.nodes('syn:tag=haha', opts=altview))
            self.len(1, await core.nodes('diff | +ou:org', opts=altview))

            self.len(2, await core.nodes('diff | merge --apply', opts=altview))

            self.len(1, await core.nodes('#haha'))
            self.len(1, await core.nodes('ou:org#haha'))

            self.len(0, await core.nodes('diff', opts=altview))

            await core.nodes('[ entity:contact=* :name=con0 +#con0 +#con0.foo +#conalt ]', opts=altview)
            await core.nodes('[ entity:contact=* :name=con1 +#con1 +#conalt ]', opts=altview)

            nodes = await core.nodes('diff --tag conalt con1 con0.foo con0 newp', opts=altview)
            self.sorteq(['con0', 'con1'], [n.get('name')[1] for n in nodes])

            # test passing a list variable to --tag
            nodes = await core.nodes('$tags=(conalt, con1, con0.foo, con0, newp) diff --tag $tags', opts=altview)
            self.sorteq(['con0', 'con1'], [n.get('name')[1] for n in nodes])

            # test passing a mix of list and individual tags
            nodes = await core.nodes('$tags=(con0.foo, con0) diff --tag conalt $tags con1 newp', opts=altview)
            self.sorteq(['con0', 'con1'], [n.get('name')[1] for n in nodes])

            # test that non-string tag arguments raise BadArg
            with self.raises(s_exc.BadArg):
                await core.nodes('diff --tag (42)', opts=altview)

            q = '''
            [ test:str=foo +(refs)> {[ test:str=bar ]} ]
            { for $i in $lib.range(1001) { $node.data.set($i, $i) }}
            '''
            nodes = await core.nodes(q, opts=altview)

            visi = await core.auth.addUser('visi')
            await visi.setPasswd('secret')

            altview['user'] = visi.iden

            uppriden = core.views[viewiden].layers[0].iden
            lowriden = core.views[viewiden].layers[1].iden

            await visi.addRule((True, ('view',)), gateiden=viewiden)
            await visi.addRule((True, ('node',)), gateiden=uppriden)
            await visi.addRule((True, ('node', 'add')), gateiden=lowriden)
            await visi.addRule((True, ('node', 'prop')), gateiden=lowriden)
            await visi.addRule((True, ('node', 'data')), gateiden=lowriden)

            with self.raises(s_exc.AuthDeny):
                await core.nodes('test:str | merge --apply', opts=altview)

            self.len(0, await core.nodes('test:str=foo'))

            await visi.addRule((True, ('node', 'edge')), gateiden=lowriden)

            await core.nodes('test:str | merge --apply', opts=altview)
            self.len(1, await core.nodes('test:str=foo -(refs)> *'))

            await visi.delRule((True, ('node', 'add')), gateiden=lowriden)

            self.len(1, await core.nodes('test:str=foo [ :seen=now ]', opts=altview))
            await core.nodes('test:str=foo | merge --apply', opts=altview)

            await visi.addRule((True, ('node', 'add')), gateiden=lowriden)

            with self.getLoggerStream('synapse.lib.view') as stream:
                await core.stormlist('test:str | merge --apply', opts=altview)

            self.notin("No form named None", stream.getvalue())

            await core.nodes('[ test:str=baz ]')
            await core.nodes('test:str=baz [ +#new.tag :seen=now ]', opts=altview)
            await core.nodes('test:str=baz | delnode')

            self.stormHasNoErr(await core.stormlist('diff', opts=altview))
            self.stormHasNoErr(await core.stormlist('diff --tag new.tag', opts=altview))
            self.stormHasNoErr(await core.stormlist('diff --prop "test:str:seen"', opts=altview))
            self.stormHasNoErr(await core.stormlist('merge --diff', opts=altview))

            oldn = await core.nodes('[ test:str=readonly ]', opts=altview)
            # need to pause a moment so the created times differ
            await asyncio.sleep(0.01)
            newn = await core.nodes('[ test:str=readonly ]')
            self.ne(oldn[0].get('.created'), newn[0].get('.created'))

            with self.getLoggerStream('synapse.lib.view') as stream:
                await core.stormlist('test:str | merge --apply', opts=altview)

            self.notin("Property is read only: test:str.created", stream.getvalue())

            newn = await core.nodes('test:str=readonly')
            self.eq(oldn[0].get('.created'), newn[0].get('.created'))

            viewiden2 = await core.callStorm('return($lib.view.get().fork().iden)', opts={'view': viewiden})

            oldn = await core.nodes('[ test:str=readonly2 ]', opts=altview)
            newn = await core.nodes('[ test:str=readonly2 ]')
            self.ne(oldn[0].get('.created'), newn[0].get('.created'))

            altview2 = {'view': viewiden2}
            q = 'test:str=readonly2 | movenodes --apply --srclayers $lib.view.get().layers.2.iden'
            await core.nodes(q, opts=altview2)

            with self.getLoggerStream('synapse.lib.view') as stream:
                await core.stormlist('test:str | merge --apply', opts=altview2)

            self.notin("Property is read only: test:str.created", stream.getvalue())

            newn = await core.nodes('test:str=readonly2', opts=altview)
            self.eq(oldn[0].get('.created'), newn[0].get('.created'))

            with self.raises(s_exc.ReadOnlyProp):
                await core.nodes('[ test:ro=bad :readable=foo ]', opts=altview)

            # comp-form computed props are shown in diff but not applied directly;
            # the destination ctor re-derives them
            await core.nodes('[ test:comp=(55, "fifty-five") ]', opts=altview)
            msgs = await core.stormlist('test:comp | merge', opts=altview)
            self.stormHasNoWarnErr(msgs)
            self.stormIsInPrint('test:comp:hehe = 55', msgs)

            await core.nodes('[ test:str=foo +(refs)> { for $i in $lib.range(1001) {[ test:int=$i ]}}]', opts=altview)
            await core.nodes('test:str=foo -(refs)+> * merge --apply', opts=altview)
            self.len(1002, await core.nodes('test:str=foo -(refs)> *'))

    async def test_storm_merge_stricterr(self):

        async with self.getTestCore() as core:

            core.model.addModelDefs(s_t_utils.deprmodel)

            await core.nodes('$lib.model.ext.addFormProp(test:deprprop, _str, (str, ({})), ({}))')

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            asfork = {'view': viewiden}

            await core.nodes('[ test:deprprop=base ]')

            self.len(1, await core.nodes('test:deprprop=base [ :_str=foo +#test ]', opts=asfork))
            await core.nodes('[ test:deprprop=fork test:str=other ]', opts=asfork)

            await core.nodes('model.deprecated.lock test:deprprop')

            msgs = await core.stormlist('diff | merge --apply --no-tags', opts=asfork)
            self.stormIsInWarn('Form test:deprprop is locked due to deprecation for valu=base', msgs)
            self.stormIsInWarn('Form test:deprprop is locked due to deprecation for valu=fork', msgs)
            self.stormHasNoErr(msgs)

            msgs = await core.stormlist('diff | merge --apply --only-tags', opts=asfork)
            self.stormIsInWarn('Form test:deprprop is locked due to deprecation for valu=base', msgs)
            self.stormHasNoErr(msgs)

            self.eq({
                'syn:tag': 1,
                'test:deprprop': 1,
                'test:str': 1,
            }, await core.callStorm('return($lib.view.get().getFormCounts())'))

            nodes = await core.nodes('test:deprprop')
            self.eq(['base'], [n.ndef[1] for n in nodes])
            self.eq([], nodes[0].getTags())

            # a merge which fails part way through still clears its editor
            await core.nodes('[ test:str=gcmerge +#gc ]', opts=asfork)

            editors = []

            class Editor(s_editor.NodeEditor):

                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    editors.append(self)

            async def saveNodeEdits(*args, **kwargs):
                raise s_exc.SynErr(mesg='newp')

            with mock.patch.object(s_editor, 'NodeEditor', Editor):
                with mock.patch.object(core.view, 'saveNodeEdits', saveNodeEdits):
                    msgs = await core.stormlist('test:str=gcmerge | merge --apply', opts=asfork)

            self.stormIsInErr('newp', msgs)
            self.len(1, editors)
            self.len(0, editors[0].protonodes)

            self.len(0, await core.nodes('test:str=gcmerge'))
            self.len(1, await core.nodes('test:str=gcmerge +#gc', opts=asfork))

            # a node whose sub no longer norms is skipped without leaking into the next node
            await core.nodes('[ test:comp=(1, bad) test:comp=(2, good) ]', opts=asfork)

            editors.clear()
            subsetops = s_editor.ProtoNode.getSubSetOps

            async def getSubSetOps(self, name, valu, norminfo=None):
                if name == 'haha' and valu == ('test:lower', 'bad'):
                    raise s_exc.BadTypeValu(mesg='bad sub', name='test:lower', valu=valu)

                return await subsetops(self, name, valu, norminfo=norminfo)

            with mock.patch.object(s_editor, 'NodeEditor', Editor):
                with mock.patch.object(s_editor.ProtoNode, 'getSubSetOps', getSubSetOps):
                    q = 'test:comp=(1, bad) test:comp=(2, good) | merge --apply'
                    msgs = await core.stormlist(q, opts=asfork)

            self.stormIsInWarn('bad sub', msgs)
            self.stormHasNoErr(msgs)
            self.len(1, editors)
            self.len(0, editors[0].protonodes)

            self.len(0, await core.nodes('test:comp=(1, bad)'))
            nodes = await core.nodes('test:comp=(2, good)')
            self.len(1, nodes)
            self.nn(nodes[0].get('.created'))

            # state kept on the merge command does not make it cyclic garbage
            await core.nodes('[ test:str=gcfree +#gc.foo +#bar :hehe=haha ]', opts=asfork)

            cmdrefs = []
            mergeinit = s_storm.MergeCmd.__init__

            def __init__(self, *args, **kwargs):
                mergeinit(self, *args, **kwargs)
                cmdrefs.append(weakref.ref(self))

            gc.collect()
            gc.disable()
            try:
                with mock.patch.object(s_storm.MergeCmd, '__init__', __init__):
                    q = 'test:str=gcfree | merge --apply --include-tags gc.* --exclude-props test:str:hehe'
                    self.len(1, await core.nodes(q, opts=asfork))

                self.len(1, cmdrefs)
                self.none(cmdrefs[0]())

            finally:
                gc.enable()

            nodes = await core.nodes('test:str=gcfree')
            self.eq(['gc', 'gc.foo'], [t[0] for t in nodes[0].getTags()])
            self.none(nodes[0].get('hehe'))

            # merging tombstones stores each node's edits once and frees the editor
            nodes = await core.nodes('[ test:str=tomb1 test:str=tomb2 ]')
            nids = [s_common.int64un(n.nid) for n in nodes]
            nodes = None

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            astomb = {'view': viewiden}

            await core.nodes('test:str=tomb1 test:str=tomb2 | delnode', opts=astomb)

            batches = []
            edrefs = []

            class TombEditor(s_editor.NodeEditor):

                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    edrefs.append(weakref.ref(self))

            storNodeEdits = core.view.storNodeEdits

            async def storEdits(edits, meta):
                batches.append([e[0] for e in edits])
                return await storNodeEdits(edits, meta)

            gc.collect()
            gc.disable()
            try:
                with mock.patch.object(s_editor, 'NodeEditor', TombEditor):
                    with mock.patch.object(core.view, 'storNodeEdits', storEdits):
                        self.len(0, await core.nodes('diff | merge --apply', opts=astomb))

                self.sorteq([[nids[0]], [nids[1]]], batches)

                self.len(1, edrefs)
                self.none(edrefs[0]())

            finally:
                gc.enable()

            self.len(0, await core.nodes('test:str=tomb1 test:str=tomb2'))

    async def test_storm_merge_opts(self):

        async with self.getTestCore() as core:
            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            altview = {'view': viewiden}

            await core.addTagProp('_score', ('int', {}), {})

            await core.nodes('[ ou:org=(org1,) :name=hehe ]')

            q = '''
            [ ou:org=(org1,)
                :phone="+15555555555"
                :name=haha
                :desc=cool
                :lifespan=(2021, ?)
                +#one:_score=1
                +#two:_score=2
                +#three:_score=3
                +#haha.four
                +#haha.five
            ]
            '''
            await core.nodes(q, opts=altview)

            self.len(0, await core.nodes('syn:tag'))
            self.len(6, await core.nodes('syn:tag', opts=altview))

            await core.nodes('diff | merge --only-tags --include-tags one two --apply', opts=altview)
            nodes = await core.nodes('ou:org')
            self.sorteq(list(nodes[0].getTagNames()), ['one', 'two'])
            self.eq(nodes[0].getTagProp('one', '_score'), 1)
            self.eq(nodes[0].getTagProp('two', '_score'), 2)
            self.len(0, nodes[0].getTagProps('three'))
            self.len(2, await core.nodes('syn:tag'))

            await core.nodes('diff | merge --only-tags --exclude-tags three haha.four --apply', opts=altview)
            nodes = await core.nodes('ou:org')
            self.sorteq(list(nodes[0].getTagNames()), ['one', 'two', 'haha', 'haha.five'])
            self.len(0, nodes[0].getTagProps('three'))
            self.len(4, await core.nodes('syn:tag'))

            await core.nodes('diff | merge --include-props ou:org:name ou:org:desc --apply', opts=altview)
            nodes = await core.nodes('ou:org')
            self.sorteq(list(nodes[0].getTagNames()), ['one', 'two', 'three', 'haha', 'haha.four', 'haha.five'])
            self.propeq(nodes[0], 'name', 'haha')
            self.propeq(nodes[0], 'desc', 'cool')
            self.none(nodes[0].get('phone'))
            self.none(nodes[0].get('lifespan'))
            self.eq(nodes[0].getTagProp('three', '_score'), 3)
            self.len(6, await core.nodes('syn:tag'))

            await core.nodes('diff | merge --exclude-props ou:org:phone --apply', opts=altview)
            nodes = await core.nodes('ou:org')
            self.propeq(nodes[0], 'lifespan', (1609459200000000, 9223372036854775807, 0xffffffffffffffff))
            self.none(nodes[0].get('phone'))

            await core.nodes('[ ou:org=(org2,) +#six ]', opts=altview)
            await core.nodes('diff | merge --only-tags --apply', opts=altview)

            self.len(0, await core.nodes('ou:org=(org2,)'))

            sodes = await core.callStorm('ou:org=(org2,) return($node.getStorNodes())', opts=altview)
            self.nn(sodes[0]['tags']['six'])

            await core.nodes('[ ou:org=(org3,) +#glob.tags +#more.glob.tags +#more.gob.tags ]', opts=altview)
            await core.nodes('diff | merge --include-tags glob.* more.gl** --apply', opts=altview)
            nodes = await core.nodes('ou:org=(org3,)')
            exp = ['glob', 'more', 'more.glob', 'more.glob.tags', 'glob.tags']
            self.sorteq(list(nodes[0].getTagNames()), exp)

            q = '''
            [ crypto:x509:cert=*
              :md5=00000a5758eea935f817dd1490a322a5

              inet:tls:servercert=(1.2.3.4, $node)
            ]
            '''
            await core.nodes(q, opts=altview)

            self.len(0, await core.nodes('crypto:hash:md5'))
            await core.nodes('crypto:x509:cert | merge --apply', opts=altview)
            self.len(1, await core.nodes('crypto:hash:md5'))

            self.len(0, await core.nodes('inet:ip'))
            await core.nodes('inet:tls:servercert | merge --apply', opts=altview)
            self.len(1, await core.nodes('inet:ip'))

            # per-node args use the flags from the first node for the whole command
            q = '''
            inet:fqdn=a.com inet:fqdn=b.com
            if ($node.repr() = "a.com") { $f = $fa } else { $f = $fb }
            | merge $f
            '''

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            forkopts = {'view': viewiden, 'vars': {'fa': '--no-tags', 'fb': '--apply'}}
            await core.nodes('[ inet:fqdn=a.com inet:fqdn=b.com +#merged ]', opts=forkopts)

            msgs = await core.stormlist(q, opts=forkopts)
            self.stormHasNoWarnErr(msgs)
            self.stormIsInPrint('inet:fqdn = b.com', msgs)
            self.len(0, await core.nodes('inet:fqdn=a.com inet:fqdn=b.com'))

            forkopts['vars'] = {'fa': '--apply', 'fb': '--no-tags'}
            msgs = await core.stormlist(q, opts=forkopts)
            self.stormHasNoWarnErr(msgs)
            nodes = await core.nodes('inet:fqdn=a.com inet:fqdn=b.com')
            self.len(2, nodes)
            self.eq([['merged'], ['merged']], [n.getTagNames() for n in nodes])

    async def test_storm_merge_perms(self):

        async with self.getTestCore() as core:

            await core.addTagProp('_score', ('int', {}), {})

            visi = await core.auth.addUser('visi')
            opts = {'user': visi.iden}

            view2 = await core.callStorm('return($lib.view.get().fork())')
            view2opts = opts | {'view': view2['iden']}
            layr2 = view2['layers'][0]['iden']
            layr1 = view2['layers'][1]['iden']

            await visi.addRule((True, ('view',)))
            await visi.addRule((True, ('node', 'add')), gateiden=layr2)
            await visi.addRule((True, ('node', 'prop', 'set')), gateiden=layr2)
            await visi.addRule((True, ('node', 'tag', 'add')), gateiden=layr2)
            await visi.addRule((True, ('node', 'data', 'set')), gateiden=layr2)
            await visi.addRule((True, ('node', 'edge', 'add')), gateiden=layr2)

            await core.nodes('[ entity:name=test ]')

            await core.nodes('''
                [ entity:contact=*
                    :name=test0
                    +(refs)> { entity:name=test }
                    +#test1.foo=now
                    +#test2
                    +#test3:_score=42
                ]
                $node.data.set(foo, bar)
            ''', opts=view2opts)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.del.entity:contact', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'del')), gateiden=layr2)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.add.entity:contact', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'add')), gateiden=layr1)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.prop.del.entity:contact.name', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'prop', 'del')), gateiden=layr2)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.prop.set.entity:contact.name', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'prop', 'set')), gateiden=layr1)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.tag.del.test1.foo', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'tag', 'del', 'test1', 'foo')), gateiden=layr2)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.tag.add.test1.foo', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'tag', 'add', 'test1', 'foo')), gateiden=layr1)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.tag.del.test3', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'tag', 'del', 'test3')), gateiden=layr2)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.tag.add.test3', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'tag', 'add', 'test3')), gateiden=layr1)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.tag.del.test2', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'tag', 'del', 'test2')), gateiden=layr2)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.tag.add.test2', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'tag', 'add', 'test2')), gateiden=layr1)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.data.del.foo', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'data', 'del')), gateiden=layr2)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.data.set.foo', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'data', 'set')), gateiden=layr1)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.edge.del.refs', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'edge', 'del')), gateiden=layr2)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:contact merge --apply', opts=view2opts)
            self.eq('node.edge.add.refs', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'edge', 'add')), gateiden=layr1)

            await core.nodes('entity:contact merge --apply', opts=view2opts)

            # with every node permission granted on both layers no per-node checks are needed
            await visi.addRule((True, ('node',)), gateiden=layr1)
            await visi.addRule((True, ('node',)), gateiden=layr2)

            await core.nodes('[ entity:name=allperms +#allperms.foo ]', opts=view2opts)
            self.len(1, await core.nodes('entity:name=allperms | merge --apply', opts=view2opts))

            nodes = await core.nodes('entity:name=allperms')
            self.len(1, nodes)
            self.eq(['allperms', 'allperms.foo'], [t[0] for t in nodes[0].getTags()])

            # a deep deny ahead of the node grant still requires the per-node checks
            await visi.addRule((False, ('node', 'tag', 'add', 'secret')), indx=0, gateiden=layr1)

            await core.nodes('[ entity:name=secret +#secret.x ]', opts=view2opts)
            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes('entity:name=secret | merge --apply', opts=view2opts)

            self.eq('node.tag.add.secret.x', ecm.exception.errinfo['perm'])
            self.len(0, await core.nodes('entity:name=secret'))
            self.len(0, await core.nodes('#secret'))

    async def test_storm_movenodes(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'verbs': ('_bar', '_baz', '_prio')}}
            await core.nodes('for $verb in $verbs { $lib.model.ext.addEdge(*, $verb, *, ({})) }', opts=opts)

            view2iden = await core.callStorm('return($lib.view.get().fork().iden)')
            view2 = {'view': view2iden}

            view3iden = await core.callStorm('return($lib.view.get().fork().iden)', opts=view2)
            view3 = {'view': view3iden}

            layrs = await core.callStorm('return($lib.view.get().layers)', opts=view3)
            layr3 = layrs[0]['iden']
            layr2 = layrs[1]['iden']
            layr1 = layrs[2]['iden']

            await core.addTagProp('_score', ('int', {}), {})

            msgs = await core.stormlist('[ inet:fqdn=foo.com ] | movenodes --destlayer $node')
            self.stormIsInErr('movenodes arguments must be runtsafe.', msgs)

            msgs = await core.stormlist('ou:org | movenodes')
            self.stormIsInErr('You may only move nodes in views with multiple layers.', msgs)

            msgs = await core.stormlist('ou:org | movenodes --destlayer foo', opts=view2)
            self.stormIsInErr('No layer with iden foo in this view', msgs)

            msgs = await core.stormlist('ou:org | movenodes --srclayers foo', opts=view2)
            self.stormIsInErr('No layer with iden foo in this view', msgs)

            msgs = await core.stormlist(f'ou:org | movenodes --srclayers {layr2} --destlayer {layr2}', opts=view2)
            self.stormIsInErr('cannot also be the destination layer', msgs)

            msgs = await core.stormlist('ou:org | movenodes --precedence foo', opts=view2)
            self.stormIsInErr('No layer with iden foo in this view', msgs)

            msgs = await core.stormlist(f'ou:org | movenodes --precedence {layr2}', opts=view2)
            self.stormIsInErr('must be included when specifying precedence', msgs)

            msgs = await core.stormlist(f'ou:org | movenodes --srclayers {layr1} --destlayer {layr3} --precedence {layr1} {layr3} {layr2}', opts=view3)
            self.stormIsInErr('is not in the set of source/destination layers', msgs)

            q = '''
            [ ou:org=(foo,)
                :desc=layr1
                :name=foo
                +#hehe.haha=2022
                +#one:_score=1
                +(_bar)> {[ ou:org=(bar,) :name=bar]}
            ]
            $node.data.set(foo, bar)
            '''
            nodes = await core.nodes(q)
            nodeiden = s_common.ehex(nodes[0].nid)

            msgs = await core.stormlist('ou:org | movenodes', opts=view2)
            self.stormHasNoWarnErr(msgs)
            self.stormIsInPrint(f'{layr2} add {nodeiden}', msgs)
            self.stormIsInPrint(f'{layr2} set {nodeiden} ou:org.created', msgs)
            self.stormIsInPrint(f'{layr2} set {nodeiden} ou:org:desc', msgs)
            self.stormIsInPrint(f'{layr2} set {nodeiden} ou:org#hehe.haha', msgs)
            self.stormIsInPrint(f'{layr2} set {nodeiden} ou:org#one:_score', msgs)
            self.stormIsInPrint(f'{layr2} set {nodeiden} ou:org DATA', msgs)
            self.stormIsInPrint(f'{layr2} add {nodeiden} ou:org -(_bar)>', msgs)
            self.stormIsInPrint(f'{layr1} delete {nodeiden}', msgs)
            self.stormIsInPrint(f'{layr1} delete {nodeiden} ou:org:desc', msgs)
            self.stormIsInPrint(f'{layr1} delete {nodeiden} ou:org#hehe.haha', msgs)
            self.stormIsInPrint(f'{layr1} delete {nodeiden} ou:org#one:_score', msgs)
            self.stormIsInPrint(f'{layr1} delete {nodeiden} ou:org DATA', msgs)
            self.stormIsInPrint(f'{layr1} delete {nodeiden} ou:org -(_bar)>', msgs)

            offs = core.nexsroot.nexslog.index()

            nodes = await core.nodes('ou:org | movenodes --apply', opts=view2)

            self.len(0, await core.nodes('ou:org=(foo,)'))

            # the relocated node value must be emitted as a well-formed
            # (etyp, parms) EDIT_NODE_ADD.
            addvalu = None
            async for _, item in core.getNexusChanges(offs, wait=False):
                if item[1] != 'edits':
                    continue

                for nid, form, edit in item[2][0]:
                    for etyp, parms in edit:
                        if etyp == s_layer.EDIT_NODE_ADD:
                            addvalu = parms

            # the EDIT_NODE_ADD parms are (valu, stortype, virts)
            self.nn(addvalu)
            self.len(3, addvalu)

            sodes = await core.callStorm('ou:org=(foo,) return($node.getStorNodes())', opts=view2)
            sode = sodes[0]
            self.eq(sode['props'].get('desc')[0][1], 'layr1')
            self.eq(sode['tags'].get('hehe.haha'), (1640995200000000, 1640995200000001, 1))
            self.eq(sode['tagprops'].get('one').get('_score')[0], 1)
            self.len(1, await core.nodes('ou:org=(foo,) -(_bar)> *', opts=view2))
            data = await core.callStorm('ou:org=(foo,) return($node.data.get(foo))', opts=view2)
            self.eq(data, 'bar')

            q = '''
            [ ou:org=(foo,)
                :desc=overwritten
                :name=foo
                +#hehe.haha=2023
                +#one:_score=2
                +#two:_score=1
                +(_baz)> {[ ou:org=(baz,) :name=baz ]}
            ]
            $node.data.set(foo, baz)
            $node.data.set(bar, baz)
            '''
            await core.nodes(q)

            nodes = await core.nodes('ou:org | movenodes --apply', opts=view3)

            self.len(0, await core.nodes('ou:org=(foo,)'))
            self.len(0, await core.nodes('ou:org=(foo,)', opts=view2))

            sodes = await core.callStorm('ou:org=(foo,) return($node.getStorNodes())', opts=view3)
            sode = sodes[0]
            self.eq(sode['props'].get('desc')[0][1], 'layr1')
            self.eq(sode['tags'].get('hehe.haha'), (1640995200000000, 1672531200000001, 31536000000001))
            self.eq(sode['tagprops'].get('one').get('_score')[0], 1)
            self.eq(sode['tagprops'].get('two').get('_score')[0], 1)

            self.len(1, await core.nodes('ou:org=(foo,)', opts=view3))
            self.len(1, await core.nodes('ou:org=(foo,) -(_baz)> *', opts=view3))
            data = await core.callStorm('ou:org=(foo,) return($node.data.get(foo))', opts=view3)
            self.eq(data, 'bar')
            data = await core.callStorm('ou:org=(foo,) return($node.data.get(bar))', opts=view3)
            self.eq(data, 'baz')

            q = f'ou:org | movenodes --apply --srclayers {layr3} --destlayer {layr2}'
            nodes = await core.nodes(q, opts=view3)

            sodes = await core.callStorm('ou:org=(foo,) return($node.getStorNodes())', opts=view2)
            sode = sodes[0]
            self.eq(sode['tags'].get('hehe.haha'), (1640995200000000, 1672531200000001, 31536000000001))
            self.eq(sode['tagprops'].get('one').get('_score')[0], 1)
            self.eq(sode['tagprops'].get('two').get('_score')[0], 1)
            self.len(1, await core.nodes('ou:org=(foo,) -(_bar)> *', opts=view2))
            self.len(1, await core.nodes('ou:org=(foo,) -(_baz)> *', opts=view2))
            data = await core.callStorm('ou:org=(foo,) return($node.data.get(foo))', opts=view2)
            self.eq(data, 'bar')
            data = await core.callStorm('ou:org=(foo,) return($node.data.get(bar))', opts=view2)
            self.eq(data, 'baz')

            q = '''
            [ ou:org=(foo,)
                :desc=prio
                +#hehe.haha=2024
                +#one:_score=2
                +#two:_score=2
                +(_prio)> {[ ou:org=(prio,) ]}
            ]
            $node.data.set(foo, prio)
            $node.data.set(bar, prio)
            '''
            await core.nodes(q)

            q = f'ou:org | movenodes --apply --precedence {layr1} {layr2} {layr3}'
            nodes = await core.nodes(q, opts=view3)

            sodes = await core.callStorm('ou:org=(foo,) return($node.getStorNodes())', opts=view3)
            sode = sodes[0]
            self.eq(sode['props'].get('desc')[0][1], 'prio')
            self.eq(sode['tags'].get('hehe.haha'), (1640995200000000, 1704067200000001, 63072000000001))
            self.eq(sode['tagprops'].get('one').get('_score')[0], 2)
            self.eq(sode['tagprops'].get('two').get('_score')[0], 2)
            self.len(1, await core.nodes('ou:org=(foo,) -(_bar)> *', opts=view3))
            self.len(1, await core.nodes('ou:org=(foo,) -(_baz)> *', opts=view3))
            self.len(1, await core.nodes('ou:org=(foo,) -(_prio)> *', opts=view3))
            data = await core.callStorm('ou:org=(foo,) return($node.data.get(foo))', opts=view3)
            self.eq(data, 'prio')
            data = await core.callStorm('ou:org=(foo,) return($node.data.get(bar))', opts=view3)
            self.eq(data, 'prio')

            for i in range(1001):
                await core.addFormProp('ou:org', f'_test{i}', ('int', {}), {})

            await core.nodes('for $verb in $lib.range(1001) { $lib.model.ext.addEdge(*, `_a{$verb}`, *, ({})) }')

            await core.nodes('''
            [ ou:org=(cov,) ]

            { for $i in $lib.range(1001) {
                $prop = `_test{$i}`
                [ :$prop = $i
                  +#$prop:_score = $i
                  +(`_a{$i}`)> { ou:org=(cov,) }
                ]
                $node.data.set($prop, $i)
            }}
            ''')

            q = f'ou:org | movenodes --apply --srclayers {layr1} --destlayer {layr2}'
            nodes = await core.nodes(q, opts=view3)

            sodes = await core.callStorm('ou:org=(cov,) return($node.getStorNodes())', opts=view2)
            sode = sodes[0]
            self.len(1001, sode['props'])
            self.len(1001, sode['tags'])
            self.len(1001, sode['tagprops'])
            self.len(1001, await core.callStorm('ou:org=(cov,) return($node.data.list())', opts=view2))

            msgs = await core.stormlist('ou:org=(cov,) -(*)> * | count | spin', opts=view2)
            self.stormIsInPrint('1001', msgs)

            await core.nodes('[ ou:org=(tagmerge,) +#foo=2020 ]', opts=view2)
            await core.nodes('[ ou:org=(tagmerge,) +#foo ]')

            await core.nodes('ou:org=(tagmerge,) | movenodes --apply', opts=view2)

            sodes = await core.callStorm('ou:org=(tagmerge,) return($node.getStorNodes())', opts=view2)
            self.eq(sodes[0]['tags'], {'foo': (1577836800000000, 1577836800000001, 1)})
            self.none(sodes[1].get('tags'))

            # moving ival props/tagprops must emit the stored (poly-wrapped)
            # stortype and merged value.
            await core.addTagProp('_dur', ('ival', {}), {})
            await core.nodes('[ it:host=(ivalmove,) :seen=(2020, 2022) +#when:_dur=(2020, 2022) ]')
            await core.nodes('[ it:host=(ivalmove,) :seen=(2021, 2023) +#when:_dur=(2021, 2023) ]', opts=view2)

            offs = core.nexsroot.nexslog.index()

            await core.nodes('it:host=(ivalmove,) | movenodes --apply', opts=view3)

            propvalu = propstor = tpvalu = None
            async for _, item in core.getNexusChanges(offs, wait=False):
                if item[1] != 'edits':
                    continue

                for nid, form, edit in item[2][0]:
                    if form != 'it:host':
                        continue

                    for etyp, parms in edit:
                        if etyp == s_layer.EDIT_PROP_SET and parms[0] == 'seen':
                            propvalu, propstor = parms[1], parms[2]

                        elif etyp == s_layer.EDIT_TAGPROP_SET and parms[:2] == ('when', '_dur'):
                            tpvalu = parms[2]

            # the ival prop carries its stored poly stortype (STOR_FLAG_POLY set)
            self.nn(propstor)
            self.eq(propstor & s_layer.STOR_FLAG_POLY, s_layer.STOR_FLAG_POLY)
            self.eq(propstor & s_layer.STOR_MASK_POLY, s_layer.STOR_TYPE_IVAL)
            self.eq(propvalu[0], 'ival')
            self.len(3, propvalu[1])
            self.eq(propvalu[1][2], propvalu[1][1] - propvalu[1][0])

            # the ival tagprop is merged into a (min, max, duration) triple
            self.nn(tpvalu)
            self.len(3, tpvalu)
            self.eq(tpvalu[2], tpvalu[1] - tpvalu[0])

            visi = await core.auth.addUser('visi')
            await visi.addRule((True, ('view', 'fork')))

            view2iden = await core.callStorm('return($lib.view.get().fork().iden)', opts={'user': visi.iden})
            view2 = {'view': view2iden, 'user': visi.iden}

            view3iden = await core.callStorm('return($lib.view.get().fork().iden)', opts=view2)
            view3 = {'view': view3iden, 'user': visi.iden}

            self.len(1, await core.nodes('[ou:org=(perms,) :desc=foo]', opts=view2))
            await core.nodes('ou:org=(perms,) | movenodes --apply', opts=view3)

    async def test_storm_movenodes_perms(self):

        async with self.getTestCore() as core:

            await core.addTagProp('_score', ('int', {}), {})

            visi = await core.auth.addUser('visi')

            view2 = await core.callStorm('return($lib.view.get().fork())')
            view2opts = {'user': visi.iden, 'view': view2['iden']}
            layr2 = view2['layers'][0]['iden']
            layr1 = view2['layers'][1]['iden']

            await core.nodes('[ entity:name=test ]')

            await core.nodes('''
                [ entity:contact=*
                    :name=test0
                    +(refs)> { entity:name=test }
                    +#test1.foo=now
                    +#test3:_score=42
                ]
                $node.data.set(foo, bar)
            ''', opts={'view': view2['iden']})

            await visi.addRule((True, ('view',)))

            # grant the non-prop perms up front so the walk focuses on the
            # split node.prop.set/del.<form>.<prop> perms that movenodes checks
            await visi.addRule((True, ('node', 'tag', 'del')), gateiden=layr2)
            await visi.addRule((True, ('node', 'tag', 'add')), gateiden=layr1)
            await visi.addRule((True, ('node', 'data', 'del')), gateiden=layr2)
            await visi.addRule((True, ('node', 'data', 'set')), gateiden=layr1)
            await visi.addRule((True, ('node', 'edge', 'del')), gateiden=layr2)
            await visi.addRule((True, ('node', 'edge', 'add')), gateiden=layr1)

            q = f'entity:contact | movenodes --apply --srclayers {layr2} --destlayer {layr1}'

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes(q, opts=view2opts)
            self.eq('node.del.entity:contact', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'del')), gateiden=layr2)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes(q, opts=view2opts)
            self.eq('node.add.entity:contact', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'add')), gateiden=layr1)

            # the property perms must use the declared split <form>.<prop> form
            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes(q, opts=view2opts)
            self.eq('node.prop.del.entity:contact.name', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'prop', 'del')), gateiden=layr2)

            with self.raises(s_exc.AuthDeny) as ecm:
                await core.nodes(q, opts=view2opts)
            self.eq('node.prop.set.entity:contact.name', ecm.exception.errinfo['perm'])
            await visi.addRule((True, ('node', 'prop', 'set')), gateiden=layr1)

            # all required perms are now granted; the move succeeds
            await core.nodes(q, opts=view2opts)

    async def test_cortex_keepalive(self):
        async with self.getTestCore() as core:
            opts = {'keepalive': 1}
            q = '[test:str=one] $lib.time.sleep(2.5)'
            msgs = await core.stormlist(q, opts=opts)
            pings = [m for m in msgs if m[0] == 'ping']
            self.len(2, pings)

            opts = {'keepalive': 0}
            with self.raises(s_exc.BadArg) as cm:
                msgs = await core.stormlist(q, opts=opts)
            self.eq('keepalive must be > 0; got 0', cm.exception.get('mesg'))

    async def test_storm_embeds(self):

        async with self.getTestCore() as core:

            await core.nodes('[ inet:asn=10 :registrant:name=hehe ]')

            nodes = await core.nodes('[ inet:ip=1.2.3.4 :asn=10 ]')
            await nodes[0].getEmbeds({'asn::newp': {}})
            await nodes[0].getEmbeds({'newp::newp': {}})
            await nodes[0].getEmbeds({'asn::name::foo': {}})

            # getEmbeds with an ndef that has no nid mapping
            node = nodes[0]
            save = node.sodes[0]['props']['asn']
            node.sodes[0]['props']['asn'] = (('inet:asn', (4, 999)), 0)
            embd = await node.getEmbeds({'asn': {}})
            self.eq(embd, {})

            # getEmbeds with an ndef whose form has been removed from the model
            node.sodes[0]['props']['asn'] = (('not:a:real:form', 'foo'), 0)
            embd = await node.getEmbeds({'asn': {}})
            self.eq(embd, {})
            node.sodes[0]['props']['asn'] = save

            opts = {'node:opts': {'embeds': {'inet:ip': {'asn': ('registrant:name',)}}}}
            msgs = await core.stormlist('inet:ip=1.2.3.4', opts=opts)

            nodes = [m[1] for m in msgs if m[0] == 'node']

            node = nodes[0]
            self.eq('inet:asn', node[1]['embeds']['asn']['$form'])
            self.eq(('hehe', {'t': 'entity:name'}), node[1]['embeds']['asn']['registrant:name'])

            opts = {'node:opts': {'embeds': {'ou:org': {'email::fqdn': ('zone',)}}}}
            msgs = await core.stormlist('[ ou:org=* :place:country=* as pol:country :email=visi@vertex.link ]', opts=opts)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            node = nodes[0]

            self.eq('vertex.link', node[1]['embeds']['email::fqdn']['zone'][0])
            self.eq(6, node[1]['embeds']['email::fqdn']['$nid'])
            self.eq('inet:fqdn', node[1]['embeds']['email::fqdn']['$form'])

            fork = await core.callStorm('return($lib.view.get().fork().iden)')

            opts['vars'] = {
                'md5': '12345a5758eea935f817dd1490a322a5',
                'sha1': '40b8e76cff472e593bd0ba148c09fec66ae72362'
            }
            opts['view'] = fork
            opts['node:opts']['storage'] = True
            opts['node:opts']['embeds']['ou:org']['lol::nope'] = ('notreal',)
            opts['node:opts']['embeds']['ou:org']['place:country::flag'] = ('md5', 'sha1')
            opts['node:opts']['embeds']['ou:org']['place:country::tld'] = ('domain',)

            await core.stormlist('pol:country [ :flag={[ file:bytes=* :md5=fa818a259cbed7ce8bc2a22d35a464fc ]} ]')

            msgs = await core.stormlist('''
                ou:org {
                    -> pol:country
                    [ :tld=co.uk ]
                    {
                        :flag -> file:bytes [ :md5=$md5 :sha1=$sha1 ]
                    }
                }
            ''', opts=opts)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            node = nodes[0]

            storage = node[1]['storage']
            self.len(2, storage)
            top = storage[0].get('embeds')
            bot = storage[1].get('embeds')
            self.nn(top)
            self.nn(bot)

            self.nn(top.get('place:country::flag::md5'))
            self.eq(top['place:country::flag::md5'][0][1], '12345a5758eea935f817dd1490a322a5')

            self.nn(top.get('place:country::flag::sha1'))
            self.eq(top['place:country::flag::sha1'][0][1], '40b8e76cff472e593bd0ba148c09fec66ae72362')

            self.nn(top.get('place:country::tld::domain'))
            self.eq(top['place:country::tld::domain'][0][1], 'uk')

            self.nn(bot.get('email::fqdn::zone'))
            self.eq(bot['email::fqdn::zone'][0][1], 'vertex.link')

            self.nn(bot.get('place:country::flag::md5'))
            self.eq(bot['place:country::flag::md5'][0][1], 'fa818a259cbed7ce8bc2a22d35a464fc')

            empty = await core.callStorm('return($lib.view.get().fork().iden)', opts=opts)
            opts['view'] = empty

            msgs = await core.stormlist('ou:org', opts=opts)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            node = nodes[0]
            storage = node[1]['storage']
            self.len(3, storage)
            top = storage[0].get('embeds')
            mid = storage[1].get('embeds')
            bot = storage[2].get('embeds')
            self.none(top)

            self.nn(mid)
            self.nn(bot)

            self.nn(mid.get('place:country::flag::md5'))
            self.eq(mid['place:country::flag::md5'][0][1], '12345a5758eea935f817dd1490a322a5')

            self.nn(mid.get('place:country::flag::sha1'))
            self.eq(mid['place:country::flag::sha1'][0][1], '40b8e76cff472e593bd0ba148c09fec66ae72362')

            self.nn(mid.get('place:country::tld::domain'))
            self.eq(mid['place:country::tld::domain'][0][1], 'uk')

            self.nn(bot.get('email::fqdn::zone'))
            self.eq(bot['email::fqdn::zone'][0][1], 'vertex.link')

            self.nn(bot.get('place:country::flag::md5'))
            self.eq(bot['place:country::flag::md5'][0][1], 'fa818a259cbed7ce8bc2a22d35a464fc')

            await core.nodes('''
                [ inet:service:rule=*
                    :object={[
                        inet:service:channel=*
                        :name=foochan
                        :creator={[ inet:service:account=* :name=visi ]}
                    ]}
                    :grantee={[ inet:service:account=* :id=foocon ]}
                    +#test
                ]
            ''')

            opts = {
                'node:opts': {
                    'embeds': {
                        'inet:service:channel': {
                            'creator': ['name'],
                        },
                        'inet:service:rule': {
                            'object': ['name', 'newp'],
                            'object::creator': ['name', 'newp'],
                            'grantee': ['id', 'newp'],
                        }
                    }
                }
            }
            msgs = await core.stormlist('inet:service:rule#test :object -+> *', opts=opts)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.eq(['inet:service:rule', 'inet:service:channel'], [n[0][0] for n in nodes])

            embeds = nodes[0][1]['embeds']

            self.nn(embeds['object']['$nid'])
            self.eq('inet:service:channel', embeds['object']['$form'])
            self.eq('foochan', embeds['object']['name'][0])
            self.eq(None, embeds['object']['newp'])

            self.eq('inet:service:account', embeds['object::creator']['$form'])
            self.eq('visi', embeds['object::creator']['name'][0])
            self.eq(None, embeds['object::creator']['newp'])
            self.eq('inet:service:account', embeds['grantee']['$form'])
            self.eq('foocon', embeds['grantee']['id'][0])
            self.eq(None, embeds['grantee']['newp'])

            # embed through `econ:pay:instrument` type that extends from `ndef`
            await core.nodes('''
                [ econ:payment=* :actor:instrument={ [ econ:pay:card=(testcard,) :name=infime ] } ]
            ''')

            opts = {
                'node:opts': {
                    'embeds': {
                        'econ:payment': {
                            'actor:instrument': ['name'],
                        }
                    }
                }
            }
            msgs = await core.stormlist('econ:payment', opts=opts)
            node = [m[1] for m in msgs if m[0] == 'node'][0]
            self.eq('econ:payment', node[0][0])

            embeds = node[1]['embeds']
            self.nn(embeds['actor:instrument']['$nid'])
            self.eq('infime', embeds['actor:instrument']['name'][0])

            # embeds include virtual prop values
            await core.nodes('''[
                test:str=embed
                  :gprop={[
                    test:guid=*
                      :server=1.2.3.4:80
                      :seen=(2020, 2021)
                      :name={[ test:str=arrayvirt :polyarry={[test:str=foo test:int=5]} ]}
                  ]}
            ]''')
            opts = {'node:opts': {'embeds': {'test:str': {'gprop': ('server', 'seen'), 'gprop::name': ('polyarry',)}}}}
            msgs = await core.stormlist('test:str=embed', opts=opts)
            node = [m[1] for m in msgs if m[0] == 'node'][0]
            self.eq('test:str', node[0][0])

            # an embed is packed exactly like a property on the node it came from
            embeds = node[1]['embeds']

            valu, info = embeds['gprop']['server']
            self.eq('tcp://1.2.3.4:80', valu)
            self.eq('inet:server', info['t'])
            self.eq((4, 16909060), info['v']['ip'][0])
            self.eq(80, info['v']['port'][0])

            valu, info = embeds['gprop']['seen']
            self.eq((1577836800000000, 1609459200000000, 31622400000000), valu)
            self.eq(1577836800000000, info['v']['min'][0])
            self.eq(1609459200000000, info['v']['max'][0])
            self.eq(31622400000000, info['v']['duration'][0])
            self.eq(s_time.PREC_MICRO, info['v']['precision'][0])

            valu, info = embeds['gprop::name']['polyarry']
            self.eq(((5, {'t': 'test:int'}), ('foo', {'t': 'test:str'})), valu)
            self.none(info.get('t'))
            self.eq(2, info['v']['size'][0])

            # embeds include meta prop values
            opts = {'node:opts': {'embeds': {'inet:ip': {'asn': ('.created', '.updated', 'registrant:name')}}}}
            msgs = await core.stormlist('inet:ip=1.2.3.4', opts=opts)
            node = [m[1] for m in msgs if m[0] == 'node'][0]
            embeds = node[1]['embeds']
            self.nn(embeds['asn']['.created'])
            self.nn(embeds['asn']['.updated'])
            self.eq(('hehe', {'t': 'entity:name'}), embeds['asn']['registrant:name'])

            # an embedded meta value is carried in an envelope like every other
            # embedded value, so a consumer indexes it the same way.
            self.len(2, embeds['asn']['.created'])
            self.eq({}, embeds['asn']['.created'][1])
            self.isinstance(embeds['asn']['.created'][0], int)

            # embeds with meta props and storage
            opts = {'node:opts': {'embeds': {'inet:ip': {'asn': ('.created', 'registrant:name')}}, 'storage': True}}
            msgs = await core.stormlist('inet:ip=1.2.3.4', opts=opts)
            node = [m[1] for m in msgs if m[0] == 'node'][0]
            embeds = node[1]['embeds']
            self.nn(embeds['asn']['.created'])
            storage = node[1]['storage']
            self.nn(storage[0].get('embeds'))
            self.nn(storage[0]['embeds'].get('asn::.created'))
            self.nn(storage[0]['embeds'].get('asn::registrant:name'))

            # embeds with meta props and storage in a fork view
            # covering the continue-if-unset logic in _joinEmbedStor
            embfork = await core.callStorm('return($lib.view.get().fork().iden)')

            # create a fresh asn node in the base with no extra props
            await core.nodes('[ inet:asn=20 ]')
            await core.nodes('[ inet:ip=5.5.5.5 :asn=20 ]')

            # modify the embedded asn node only in the fork layer
            await core.stormlist('inet:asn=20 [ :registrant:name=forkname ]', opts={'view': embfork})

            # the fork layer has registrant:name in props but the base does not,
            # covering "if relProp not in props: continue" for the base layer
            opts = {'view': embfork, 'node:opts': {'embeds': {'inet:ip': {'asn': ('.created', 'registrant:name')}}, 'storage': True}}
            msgs = await core.stormlist('inet:ip=5.5.5.5', opts=opts)
            node = [m[1] for m in msgs if m[0] == 'node'][0]
            embeds = node[1]['embeds']
            self.nn(embeds['asn']['.created'])
            self.eq('forkname', embeds['asn']['registrant:name'][0])
            storage = node[1]['storage']
            self.len(2, storage)
            # fork layer should have registrant:name embed
            top = storage[0].get('embeds', {})
            self.nn(top.get('asn::registrant:name'))
            # base layer should not have registrant:name embed (prop not in that layer)
            bot = storage[1].get('embeds', {})
            self.none(bot.get('asn::registrant:name'))
            # base layer should still have .created embed
            self.nn(bot.get('asn::.created'))

            # embeds with meta props in a fork where the embedded node
            # has no storage at all in the top layer (no meta/props dicts)
            embfork2 = await core.callStorm('return($lib.view.get().fork().iden)', opts={'view': embfork})
            opts = {'view': embfork2, 'node:opts': {'embeds': {'inet:ip': {'asn': ('.created', 'registrant:name')}}, 'storage': True}}
            msgs = await core.stormlist('inet:ip=5.5.5.5', opts=opts)
            node = [m[1] for m in msgs if m[0] == 'node'][0]
            storage = node[1]['storage']
            self.len(3, storage)
            # top layer has no storage for the embedded node so no embeds
            # this covers "if not meta: continue" and "if not props: continue"
            self.none(storage[0].get('embeds'))

            # empty relprop should not cause an error
            opts = {'node:opts': {'embeds': {'inet:ip': {'asn': ('',)}}, 'storage': True}}
            msgs = await core.stormlist('inet:ip=1.2.3.4', opts=opts)
            node = [m[1] for m in msgs if m[0] == 'node'][0]
            self.isin('asn', node[1]['embeds'])

    async def test_storm_wget(self):

        async def _getRespFromSha(core, mesgs):
            for m in mesgs:
                if m[0] == 'node' and m[1][0][0] == 'file:bytes':
                    node = m[1]
                    sha = node[1]['props']['sha256'][0]

            buf = b''
            async for bytz in (await core.getAxon()).get(s_common.uhex(sha)):
                buf += bytz

            resp = s_json.loads(buf)
            return resp

        async with self.getTestCluster() as clus:
            core = clus.cortex
            addr, port = await core.addHttpsPort(0)
            root = await core.auth.getUserByName('root')
            await root.setPasswd('root')

            core.addHttpApi('/api/v0/test', s_t_utils.HttpReflector, {'cell': core})
            url = f'https://root:root@127.0.0.1:{port}/api/v0/test'
            opts = {'vars': {'url': url}}

            # Headers as list of tuples, params as dict
            q = '''
            $params=({"key": "valu", "foo": "bar"})
            $hdr = (
                    ("User-Agent", "my fav ua"),
            )|
            wget $url --headers $hdr --params $params --no-ssl-verify | -> file:bytes $lib.print($node)
            '''

            mesgs = await alist(core.storm(q, opts=opts))

            resp = await _getRespFromSha(core, mesgs)
            data = resp.get('result')
            self.eq(data.get('params'), {'key': ('valu',), 'foo': ('bar',)})
            self.eq(data.get('headers').get('User-Agent'), 'my fav ua')

            # with no --headers at all, the command's own browser-mimicking defaults are sent
            q = 'wget $url --no-ssl-verify | -> file:bytes $lib.print($node)'
            mesgs = await alist(core.storm(q, opts=opts))

            resp = await _getRespFromSha(core, mesgs)
            data = resp.get('result')
            headers = data.get('headers')
            self.isin('Chrome/', headers.get('User-Agent'))
            self.eq('*/*', headers.get('Accept'))
            self.eq('gzip, deflate', headers.get('Accept-Encoding'))
            self.eq('en-US,en;q=0.9', headers.get('Accept-Language'))

            # no default headers(from wget command) -- the browser-mimicking User-Agent is
            # dropped, and since $lib.axon.wget then sees no caller User-Agent, the Cortex's
            # own default is injected and persists across the hop to the Axon
            q = '''
            $hdr = (
                    ("User-Agent", "my fav ua"),
            )|
            wget $url --headers $hdr --no-headers --no-ssl-verify | -> file:bytes $lib.print($node)
            '''
            mesgs = await alist(core.storm(q, opts=opts))

            resp = await _getRespFromSha(core, mesgs)
            data = resp.get('result')
            useragent = data.get('headers').get('User-Agent')
            self.ne(useragent, 'my fav ua')
            self.notin('Chrome/', useragent)
            self.isin('Synapse-Cortex/', useragent)

            # params as list of key/value pairs
            q = '''
            $params=((foo, bar), (key, valu))
            | wget $url --params $params --no-ssl-verify | -> file:bytes $lib.print($node)
            '''
            mesgs = await alist(core.storm(q, opts=opts))

            resp = await _getRespFromSha(core, mesgs)
            data = resp.get('result')
            self.eq(data.get('params'), {'key': ('valu',), 'foo': ('bar',)})

            # URL fragments are preserved.
            url = f'https://root:root@127.0.0.1:{port}/api/v0/test#fragmented-bits'
            q = '[inet:url=$url] | wget --no-ssl-verify | -> *'
            msgs = await core.stormlist(q, opts={'vars': {'url': url}})
            podes = [m[1] for m in msgs if m[0] == 'node']
            self.isin(('inet:url', url), [pode[0] for pode in podes])

            # URL encoded data plays nicely
            params = (('foo', 'bar'), ('baz', 'faz'))
            url = f'https://root:root@127.0.0.1:{port}/api/v0/test?{u_parse.urlencode(params)}'
            q = '[inet:url=$url] | wget --no-ssl-verify | -> *'
            msgs = await core.stormlist(q, opts={'vars': {'url': url}})
            podes = [m[1] for m in msgs if m[0] == 'node']
            self.isin(('inet:url', url), [pode[0] for pode in podes])

            # Redirects still record the original address
            durl = f'https://127.0.0.1:{port}/api/v3/active'
            params = (('redirect', durl),)
            url = f'https://127.0.0.1:{port}/api/v0/test?{u_parse.urlencode(params)}'
            # Redirect again...
            url = f'https://127.0.0.1:{port}/api/v0/test?{u_parse.urlencode((("redirect", url),))}'

            q = '[inet:url=$url] | wget --no-ssl-verify | -> *'
            msgs = await core.stormlist(q, opts={'vars': {'url': url}})
            podes = [m[1] for m in msgs if m[0] == 'node']
            self.isin(('inet:url', url), [pode[0] for pode in podes])

            # $lib.axon.urlfile makes redirect nodes for the chain, starting from
            # the original request URL to the final URL
            q = 'inet:url=$url -> inet:url:redir | tree { :target -> inet:url:redir:source }'
            nodes = await core.nodes(q, opts={'vars': {'url': url}})
            self.len(2, nodes)

    async def test_storm_vars_fini(self):

        async with self.getTestCore() as core:

            query = await core.getStormQuery('inet:ip')
            async with core.getStormRuntime(query) as runt:

                base0 = await s_base.Base.anit()
                base0._syn_refs = 0
                await runt.setVar('base0', base0)
                await runt.setVar('base0', base0)
                self.false(base0.isfini)
                await runt.setVar('base0', None)
                self.true(base0.isfini)

                base1 = await s_base.Base.anit()
                base1._syn_refs = 0
                await runt.setVar('base1', base1)
                await runt.popVar('base1')
                self.true(base1.isfini)

                # popVar() from a sub-runtime delegates to the parent scope
                base3 = await s_base.Base.anit()
                base3._syn_refs = 0
                await runt.setVar('base3', base3)
                await runt.setVar('foo', 'root')

                async with runt.getSubRuntime(query) as subr:
                    self.true(await subr.popVar('base3') is base3)
                    self.true(base3.isfini)
                    self.notin('base3', runt.vars)

                async with runt.getSubRuntime(query, opts={'vars': {'foo': 'subr'}}) as subr:
                    self.eq('subr', await subr.popVar('foo'))
                    self.notin('foo', subr.vars)
                    self.eq('root', runt.getVar('foo'))

                base2 = await s_base.Base.anit()
                base2._syn_refs = 0
                await runt.setVar('base2', base2)

            self.true(base2.isfini)

            # deleting a parent scope var from a sub-runtime removes it
            q = '$x = (1) storm.exec "$lib.vars.x = $lib.undef" | return($lib.dict.has($lib.vars, x))'
            self.false(await core.callStorm(q))

            q = '$x = (1) $y = { $lib.vars.x = $lib.undef } return($lib.dict.has($lib.vars, x))'
            self.false(await core.callStorm(q))

    async def test_storm_dmon_user_deleted(self):
        async with self.getTestCore() as core:
            visi = await core.auth.addUser('visi')
            await visi.addRule((True, ('dmon', 'add')))
            async with core.getLocalProxy(user='visi') as asvisi:
                q = '''return($lib.dmon.add(${{ $lib.queue.gen(hehedmon).put(lolz) $lib.time.sleep(10) }},
                                            name=hehedmon))'''
                ddef0 = await asvisi.callStorm(q)

            # the dmon holds the User it resolved at load, which must fail closed after the delete
            dmon = core.stormdmons.getDmon(ddef0['iden'])
            self.true(dmon.user is visi)

            with self.getLoggerStream('synapse.lib.storm') as stream:
                await core.auth.delUser(visi.iden)
                q = 'return($lib.dmon.bump($iden))'
                self.true(await core.callStorm(q, opts={'vars': {'iden': ddef0['iden']}}))
                await stream.expect('user is locked', timeout=2)

            self.eq('fatal error: user locked', dmon.status)

    async def test_storm_dmon_user_locked(self):
        async with self.getTestCore() as core:
            visi = await core.auth.addUser('visi')
            await visi.addRule((True, ('dmon', 'add')))
            async with core.getLocalProxy(user='visi') as asvisi:
                q = '''return($lib.dmon.add(${{ $lib.queue.gen(hehedmon).put(lolz) $lib.time.sleep(10) }},
                                            name=hehedmon))'''
                ddef0 = await asvisi.callStorm(q)

            with self.getLoggerStream('synapse.lib.storm') as stream:
                await visi.setLocked(True)
                q = 'return($lib.dmon.bump($iden))'
                self.true(await core.callStorm(q, opts={'vars': {'iden': ddef0['iden']}}))
                await stream.expect('user is locked', timeout=2)

            opts = {'vars': {'iden': ddef0['iden']}}
            self.true(await core.callStorm('return($lib.dmon.stop($iden))', opts=opts))

            await core.setUserLocked(visi.iden, False)
            await core.setUserLocked(visi.iden, True)
            await core.setUserLocked(visi.iden, False)

            dmon = core.stormdmons.getDmon(ddef0['iden'])
            self.none(dmon.task)
            self.false(dmon.enabled)
            self.eq('stopped', dmon.status)
            self.false(await core.callStorm('return($lib.dmon.get($iden).enabled)', opts=opts))
            self.false(await core.callStorm('return($lib.dmon.stop($iden))', opts=opts))

            self.true(await core.callStorm('return($lib.dmon.start($iden))', opts=opts))
            self.nn(dmon.task)
            self.true(await core.callStorm('return($lib.dmon.stop($iden))', opts=opts))
            self.none(dmon.task)

    async def test_storm_dmon_user_autobump(self):
        async with self.getTestCore() as core:
            visi = await core.auth.addUser('visi')
            await visi.addRule((True, ('dmon', 'add')))
            async with core.getLocalProxy(user='visi') as asvisi:
                with self.getLoggerStream('synapse.lib.storm') as stream:
                    q = '''return($lib.dmon.add(${{ $lib.print(foobar) $lib.time.sleep(10) }},
                                                name=hehedmon))'''
                    await asvisi.callStorm(q)
                    await stream.expect('Dmon query exited', timeout=6)

                    stream.clear()

                    await core.setUserLocked(visi.iden, True)
                    await stream.expect('user is locked', timeout=2)

                    stream.clear()

                    await core.setUserLocked(visi.iden, False)
                    await stream.expect('Dmon query exited', timeout=2)

                    dmon = list(core.stormdmons.dmons.values())[0]
                    self.eq('sleeping', dmon.status)

                    self.true(await core.disableStormDmon(dmon.iden))
                    self.none(dmon.task)
                    self.eq('stopped', dmon.status)

    async def test_storm_dmon_caching(self):

        async with self.getTestCore() as core:

            q = '''
            $lib.dmon.add(${
                for $x in $lib.range(2) {
                    inet:ip=1.2.3.4
                    if $node {
                        $lib.queue.gen(foo).put($node.props.asn)
                        $lib.queue.gen(bar).get(1)
                    }
                    [ inet:ip=1.2.3.4 :asn=5 ]
                    $lib.queue.gen(foo).put($node.props.asn)
                    $lib.queue.gen(bar).get(0)
                }
                | spin
            }, name=foo)'''
            await core.nodes(q)

            self.eq((0, 5), await core.callStorm('return($lib.queue.gen(foo).get(0))'))

            await core.nodes('inet:ip=1.2.3.4 [ :asn=6 ] $lib.queue.gen(bar).put(0)')

            self.eq((1, 6), await core.callStorm('return($lib.queue.gen(foo).get(1))'))

    async def test_storm_dmon_query_state(self):
        with self.getTestDir() as dirn:
            dirn00 = s_common.gendir(dirn, 'core00')
            dirn01 = s_common.gendir(dirn, 'core01')
            dirn02 = s_common.gendir(dirn, 'core02')

            async with self.getTestCore(dirn=dirn00) as core00:

                msgs = await core00.stormlist('[ inet:ip=1.2.3.4 ]')
                self.stormHasNoWarnErr(msgs)

            s_tools_backup.backup(dirn00, dirn01)
            s_tools_backup.backup(dirn00, dirn02)

            async with self.getTestCore(dirn=dirn00) as core00:
                conf01 = {'parent': core00.getLocalUrl()}

                async with self.getTestCore(dirn=dirn01, conf=conf01) as core01:

                    conf02 = {'parent': core01.getLocalUrl()}

                    async with self.getTestCore(dirn=dirn02, conf=conf02) as core02:

                        await core02.sync()

                        nodes = await core01.nodes('inet:ip')
                        self.len(1, nodes)
                        self.eq(nodes[0].ndef, ('inet:ip', (4, 16909060)))

                        q = '''
                        $lib.queue.gen(dmonloop)
                        return(
                            $lib.dmon.add(${
                                $queue = $lib.queue.byname(dmonloop)
                                while (true) {
                                    ($offs, $mesg) = $queue.get()

                                    switch $mesg.0 {
                                        "print": { $lib.print($mesg.1) }
                                        "warn": { $lib.warn($mesg.1) }
                                        "leave": {
                                            $lib.print(leaving)
                                            break
                                        }
                                        *: { continue }
                                    }

                                    $queue.cull($offs)
                                }
                            }, name=dmonloop)
                        )
                        '''
                        waiter = core00.waiter(1, 'storm:dmon:add')
                        ddef = await core02.callStorm(q)
                        self.nn(ddef['iden'])
                        await waiter.wait(timeout=10)

                        # getStormDmons is a from_leader API so make sure it has applied to change
                        await core02.sync()
                        dmons = await core02.getStormDmons()
                        self.len(1, dmons)
                        self.eq(dmons[0]['iden'], ddef['iden'])

                        info = await core02.getStormDmon(ddef['iden'])
                        self.eq(info['iden'], ddef['iden'])
                        self.eq(info['name'], 'dmonloop')
                        self.eq(info['status'], 'running')

                        await core02.callStorm('$lib.queue.byname(dmonloop).put((print, printfoo))')
                        await core02.callStorm('$lib.queue.byname(dmonloop).put((warn, warnfoo))')

                        info = await core02.getStormDmon(ddef['iden'])
                        self.eq(info['status'], 'running')

                        logs = await core02.getStormDmonLog(ddef['iden'])
                        msgs = [k[1] for k in logs]
                        self.stormIsInPrint('printfoo', msgs)
                        self.stormIsInWarn('warnfoo', msgs)

                        await core02.callStorm('$lib.queue.byname(dmonloop).put((leave,))')

                        info = await core02.getStormDmon(ddef['iden'])
                        self.eq(info['status'], 'sleeping')

                        logs = await core02.getStormDmonLog(ddef['iden'])
                        msgs = [k[1] for k in logs]
                        self.stormIsInPrint('leaving', msgs)

    async def test_storm_pipe(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('''
                $crap = (foo, bar, baz)

                $pipe = $lib.pipe.gen(${
                    $pipe.puts($crap)
                    $pipe.put(hehe)
                    $pipe.put(haha)

                    // cause the generator to tick once for coverage...
                    [ ou:org=* ]
                })

                for $items in $pipe.slices(size=2) {
                    for $devstr in $items {
                        [ it:dev:str=$devstr ]
                    }
                }
            ''')
            self.len(5, nodes)
            nvals = [n.ndef[1] for n in nodes]
            self.eq(('foo', 'bar', 'baz', 'hehe', 'haha'), nvals)

            with self.raises(s_exc.BadArg):
                await core.nodes('$lib.pipe.gen(${}, size=999999)')

            with self.raises(s_exc.BadArg):
                await core.nodes('$pipe = $lib.pipe.gen(${}) for $item in $pipe.slices(size=999999) {}')

            with self.raises(s_exc.BadArg):
                await core.nodes('$pipe = $lib.pipe.gen(${}) for $item in $pipe.slice(size=999999) {}')

            msgs = await core.stormlist('''
                $pipe = $lib.pipe.gen(${ $pipe.put((0 + "woot")) })
                for $items in $pipe.slices() { $lib.print($items) }
            ''')

            self.stormIsInWarn('pipe filler error: BadCast', msgs)
            self.false(any([m for m in msgs if m[0] == 'err']))

            self.eq(0, await core.callStorm('return($lib.pipe.gen(${}).size())'))

            # the repr shows the pipe's size, never a Python object address
            q = '''
                $pipe = $lib.pipe.gen(${ $pipe.puts((foo, bar)) })
                $pipe.slice(size=1)
                return(`{$pipe}`)
            '''
            self.eq('pipe: size=1', await core.callStorm(q))

            with self.raises(s_exc.BadArg):
                await core.nodes('''
                    $pipe = $lib.pipe.gen(${ $pipe.put(woot) })

                    for $items in $pipe.slices() { $lib.print($items) }

                    $pipe.put(hehe)
                ''')

            with self.raises(s_exc.BadArg):
                await core.nodes('''
                    $pipe = $lib.pipe.gen(${ $pipe.put(woot) })

                    for $items in $pipe.slices() { $lib.print($items) }

                    $pipe.puts((hehe, haha))
                ''')

            nodes = await core.nodes('''
                $crap = (foo, bar, baz)

                $pipe = $lib.pipe.gen(${ $pipe.puts((foo, bar, baz)) })

                for $devstr in $pipe.slice(size=2) {
                    [ it:dev:str=$devstr ]
                }
            ''')
            self.len(2, nodes)
            nvals = [n.ndef[1] for n in nodes]
            self.eq(('foo', 'bar'), nvals)

    async def test_storm_undef(self):

        async with self.getTestCore() as core:

            # pernode variants
            self.none(await core.callStorm('''
                [ entity:contact = * ]
                if $node {
                    $foo = ({})
                    $foo.bar = $lib.undef
                    return($foo.bar)
                }
            '''))
            with self.raises(s_exc.NoSuchType):
                await core.callStorm('[entity:contact=*] $foo = $node.repr() $foo = $lib.undef return($foo)')

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('''
                    [entity:contact=*]
                    $path.vars.foo = lol
                    $path.vars.foo = $lib.undef
                    return($path.vars.foo)
                ''')

            # runtsafe variants
            self.eq(('foo', 'baz'), await core.callStorm('$foo = (foo, bar, baz) $foo.1 = $lib.undef return($foo)'))
            self.eq(('foo', 'bar'), await core.callStorm('$foo = (foo, bar, baz) $foo."-1" = $lib.undef return($foo)'))
            self.none(await core.callStorm('$foo = ({}) $foo.bar = 10 $foo.bar = $lib.undef return($foo.bar)'))
            self.eq(('woot',), await core.callStorm('''
                $foo = (foo, bar, baz)
                $foo.0 = $lib.undef
                $foo.0 = $lib.undef
                $foo.0 = $lib.undef
                // one extra to test the exc handler
                $foo.0 = $lib.undef
                $foo.append(hehe)
                $foo.0 = woot
                return($foo)
            '''))
            with self.raises(s_exc.NoSuchType):
                await core.callStorm('$foo = 10 $foo = $lib.undef return($foo)')

    async def test_storm_pkg_onload_bootup(self):
        # verify that when the pkg onload handler is called it has access to the expected data
        orig = s_cortex.Cortex._runStormPkgOnload
        syntest = self

        pkg = {
            'name': 'testload',
            'version': '0.3.0',
            'onload': '$lib.print(hello)',
        }

        def _runStormPkgOnload(self, pkgdef):
            syntest.len(1, self.stormdmons.getDmonDefs())
            return orig(self, pkgdef)

        with self.getTestDir() as dirn:

            with mock.patch('synapse.cortex.Cortex._runStormPkgOnload', new=_runStormPkgOnload):

                with self.getLoggerStream('synapse.cortex') as stream:
                    async with self.getTestCore(dirn=dirn) as core:

                        self.len(0, core.stormdmons.getDmonDefs())
                        await core.nodes('$lib.dmon.add(${})')
                        self.len(1, core.stormdmons.getDmonDefs())

                        await core.addStormPkg(pkg)

                        await stream.expect('testload finished onload')

                with self.getLoggerStream('synapse.cortex') as stream:
                    async with self.getTestCore(dirn=dirn) as core:

                        self.len(1, core.stormdmons.getDmonDefs())

                        await stream.expect('testload finished onload')

    async def test_storm_pkg_onload_active(self):
        pkg = {
            'name': 'testload',
            'version': '0.3.0',
            'modules': (
                {
                    'name': 'testload',
                    'storm': 'function x() { return((0)) }',
                },
            ),
            'onload': '''
                $lib.print(testprint)
                $lib.warn(testwarn)

                $queue = $lib.queue.gen(onload:test)

                $vers = $lib.globals."storage:version"
                if ($vers = null) { $vers = 0 }
                $vers = ($vers + 1)
                $lib.globals."storage:version" = $vers
                $queue.put($vers)
            '''
        }

        with self.getTestDir() as dirn:
            dirn00 = s_common.gendir(dirn, 'core00')
            dirn01 = s_common.gendir(dirn, 'core01')

            async with self.getTestCore(dirn=dirn00) as core00:

                waiter = core00.waiter(2, 'core:pkg:onload:start', 'core:pkg:onload:complete')

                await core00.addStormPkg(pkg)

                events = await waiter.wait(timeout=10)
                self.eq(events, [
                    ('core:pkg:onload:start', {'pkg': 'testload'}),
                    ('core:pkg:onload:complete', {'pkg': 'testload', 'storvers': -1}),
                ])

                self.eq((0, 1), await core00.callStorm('return($lib.queue.gen(onload:test).get((0), cull=(false)))'))

            s_tools_backup.backup(dirn00, dirn01)

            async with self.getTestCore(dirn=dirn00) as core00:

                self.eq((1, 2), await core00.callStorm('return($lib.queue.gen(onload:test).get((1), cull=(false)))'))

                conf01 = {'parent': core00.getLocalUrl()}

                async with self.getTestCore(dirn=dirn01, conf=conf01) as core01:

                    await core01.sync()

                    waiter = core01.waiter(2, 'core:pkg:onload:start', 'core:pkg:onload:complete')

                    # clear the explicit parent pin before promoting. this
                    # deployment has no AHA, so a graceful handoff is not
                    # possible; force the promotion.
                    core01.conf.pop('parent', None)
                    await core01.promote(force=True)

                    events = await waiter.wait(timeout=10)
                    self.eq(events, [
                        ('core:pkg:onload:start', {'pkg': 'testload'}),
                        ('core:pkg:onload:complete', {'pkg': 'testload', 'storvers': -1}),
                    ])

                    self.eq((2, 3), await core01.callStorm('return($lib.queue.gen(onload:test).get((2), cull=(false)))'))

                await core01.waitfini()

            await core00.waitfini()

    async def test_storm_pkg_inits(self):

        async def loadPkg(core, pkg):
            waiter = core.waiter(2, 'core:pkg:onload:start', 'core:pkg:onload:complete')

            await core.addStormPkg(pkg)

            events = await waiter.wait(timeout=10)
            self.len(2, events)
            self.eq(events[0], ('core:pkg:onload:start', {'pkg': 'testload'}))
            self.eq(events[1][0], 'core:pkg:onload:complete')
            self.eq(events[1][1].get('pkg'), 'testload')
            self.nn(events[1][1].get('storvers'))

        async with self.getTestCore() as core:
            pkg = {
                'name': 'testload',
                'version': '0.1.0',
            }

            # Sync first; otherwise the package may be added before the _runMigrations task in initServiceActive
            # runs onloads, and the onloads run twice.

            await core.sync()
            ind = core.nexsroot.nexslog.index()
            await loadPkg(core, pkg)

            self.eq(-1, await core.getStormPkgState('testload', 'storage:version'))
            self.eq(ind + 2, core.nexsroot.nexslog.index())

        # on genuine first install, non-inaugural inits are skipped and their
        # version is recorded in pkg state without running the init query

        async with self.getTestCore() as core:
            pkg = {
                'name': 'testload',
                'version': '0.1.0',
                'inits': {
                    'versions': [
                        {
                            'version': 0,
                            'name': 'init00',
                            'query': '$lib.globals.init00 = $lib.time.now()',
                        },
                        {
                            'version': 1,
                            'name': 'init01',
                            'inaugural': True,
                            'query': '$lib.globals.init01 = $lib.time.now()',
                        },
                    ]
                },
            }

            await core.sync()
            await loadPkg(core, pkg)

            self.eq(1, await core.getStormPkgState('testload', 'storage:version'))
            self.none(await core.getStormVar('init00'))
            self.nn(await core.getStormVar('init01'))

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:

                pkg = {
                    'name': 'testload',
                    'version': '0.1.0',
                    'inits': {
                        'versions': [
                            {
                                'version': 0,
                                'name': 'init00',
                                'query': '$lib.globals.init00 = $lib.time.now()',
                            },
                            {
                                'version': 1,
                                'name': 'init01',
                                'inaugural': True,
                                'query': '$lib.globals.init01 = $lib.time.now()',
                            },
                        ]
                    },
                }

                # bad init queries fail on load

                pkg['inits']['versions'].append({
                    'version': 2,
                    'name': 'bad',
                    'query': '...',
                })

                with self.raises(s_exc.BadSyntax):
                    await core.addStormPkg(pkg)

                pkg['inits']['versions'].pop(2)

                # non-increasing init versions fail on load

                pkg['inits']['versions'].append({
                    'version': 0,
                    'name': 'bad',
                    'query': '$lib.print("")',
                })

                with self.raises(s_exc.BadPkgDef):
                    await core.addStormPkg(pkg)

                pkg['inits']['versions'].pop(2)

                # only inaugural inits run on first load

                await core.setStormPkgState('testload', 'storage:version', 0)

                await loadPkg(core, pkg)

                self.eq(1, await core.getStormPkgState('testload', 'storage:version'))
                self.none(await core.getStormVar('init00'))
                self.nn(init01 := await core.getStormVar('init01'))

                # non-inaugural inits run on reload
                # inits always run before onload

                pkg['version'] = '0.2.0'
                pkg['onload'] = '$lib.time.sleep((0.1)) $lib.globals.onload = $lib.time.now()'
                pkg['inits']['versions'].append({
                    'version': 2,
                    'name': 'init02',
                    'query': '$lib.globals.init02 = $lib.time.now()',
                })

                await loadPkg(core, pkg)

                self.eq(2, await core.getStormPkgState('testload', 'storage:version'))
                self.none(await core.getStormVar('init00'))
                self.eq(init01, await core.getStormVar('init01'))
                self.nn(init02 := await core.getStormVar('init02'))
                self.nn(onload := await core.getStormVar('onload'))
                self.gt(onload, init02)

                # inits run even if onload fails
                # prior inits do not re-run

                pkg['version'] = '0.3.0'
                pkg['onload'] = '$lib.raise(SynErr, whoopsie)'
                pkg['inits']['versions'].append({
                    'version': 3,
                    'name': 'init03',
                    'inaugural': True,
                    'query': '$lib.globals.init03 = $lib.time.now()',
                })

                await loadPkg(core, pkg)

                self.eq(3, await core.getStormPkgState('testload', 'storage:version'))
                self.eq(init02, await core.getStormVar('init02'))
                self.nn(await core.getStormVar('init03'))

                # init failure stops progression

                await core.setStormVar('dofail', True)

                pkg['version'] = '0.4.0'
                pkg['onload'] = '$lib.globals.onload = $lib.time.now() $lib.time.sleep((0.1))'
                pkg['inits']['versions'].extend([
                    {
                        'version': 4,
                        'name': 'init04',
                        'query': '''
                            if $lib.globals.dofail { $lib.raise(SynErr, newp) }
                            $lib.globals.init04 = $lib.time.now()
                        ''',
                    },
                    {
                        'version': 6,
                        'name': 'init06',
                        'query': '$lib.globals.init06 = $lib.time.now()',
                    },
                ])

                mesg = 'testload init vers=4 output: (\'SynErr\''
                with self.getLoggerStream('synapse.cortex') as stream:
                    await loadPkg(core, pkg)
                    self.eq(3, await core.getStormPkgState('testload', 'storage:version'))
                    await stream.expect(mesg, timeout=10)

                self.none(await core.getStormVar('init04'))
                self.none(await core.getStormVar('init06'))

                await core.setStormVar('dofail', False)

            with self.getLoggerStream('synapse.cortex') as stream:
                async with self.getTestCore(dirn=dirn) as core:
                    await stream.expect('testload finished onload', timeout=10)

                    # prior versions dont re-run, but a failed one does

                    self.eq(6, await core.getStormPkgState('testload', 'storage:version'))
                    self.gt(await core.getStormVar('onload'), onload)
                    self.eq(init02, await core.getStormVar('init02'))
                    self.nn(await core.getStormVar('init04'))
                    self.nn(await core.getStormVar('init06'))

                    # coverage for prints and warns

                    pkg['version'] = '0.5.0'
                    pkg['inits']['versions'].append({
                        'version': 7,
                        'name': 'init07',
                        'query': '$lib.print("doing a print")',
                    })

                    with self.getLoggerStream('synapse.cortex') as stream:
                        await loadPkg(core, pkg)
                        await stream.expect('doing a print', timeout=10)
                        self.eq(7, await core.getStormPkgState('testload', 'storage:version'))

                    pkg['version'] = '0.6.0'
                    pkg['inits']['versions'].append({
                        'version': 8,
                        'name': 'init08',
                        'query': '$lib.warn("doing a warn")',
                    })

                    with self.getLoggerStream('synapse.cortex') as stream:
                        await loadPkg(core, pkg)
                        await stream.expect('doing a warn', timeout=10)
                        self.eq(8, await core.getStormPkgState('testload', 'storage:version'))

                    # inits run in order and advance the version

                    pkg['version'] = '0.7.0'
                    pkg['inits']['versions'].extend([
                        {
                            'version': 9,
                            'name': 'init09',
                            'query': '$lib.globals.init09 = $lib.time.now()',
                        },
                        {
                            'version': 10,
                            'name': 'init10',
                            'query': '$lib.globals.init10 = $lib.time.now()',
                        },
                        {
                            'version': 11,
                            'name': 'init11',
                            'query': '$lib.globals.init11 = $lib.time.now()',
                        },
                    ])

                    await loadPkg(core, pkg)

                    self.eq(11, await core.getStormPkgState('testload', 'storage:version'))
                    self.nn(await core.getStormVar('init09'))
                    self.nn(await core.getStormVar('init10'))
                    self.nn(await core.getStormVar('init11'))

                    # init queryopts

                    pkg['version'] = '0.8.0'
                    pkg['inits']['versions'].append({
                        'version': 12,
                        'name': 'init12',
                        'query': '$lib.globals.init12 = $myvar',
                        'queryopts': {
                            'vars': {
                                'myvar': 'heythere',
                            },
                        },
                    })

                    await loadPkg(core, pkg)

                    self.eq(12, await core.getStormPkgState('testload', 'storage:version'))
                    self.eq('heythere', await core.getStormVar('init12'))

    async def test_storm_pkg_endpoint_schema(self):

        async with self.getTestCore() as core:

            base = {
                'name': 'endptest',
                'version': '0.0.1',
                'dependencies': {'synapse': {'version': '>=3.0.0,<4.0.0'}},
            }

            # a top-level endpoint with an unknown key is rejected
            pdef = dict(base)
            pdef['endpoints'] = {'bad': {'path': '/v1/x', 'newp': 1}}
            with self.raises(s_exc.SchemaViolation):
                await core.addStormPkg(pdef)

            # a top-level endpoint missing the required path is rejected
            pdef = dict(base)
            pdef['endpoints'] = {'bad': {'desc': 'no path'}}
            with self.raises(s_exc.SchemaViolation):
                await core.addStormPkg(pdef)

            # a well-formed top-level endpoint validates
            pdef = dict(base)
            pdef['endpoints'] = {'ok': {'url': 'https://x', 'path': '/v1/x', 'desc': 'ok'}}
            await core.addStormPkg(pdef)

            # a command.endpoints entry with an unknown key is rejected
            pdef = dict(base)
            pdef['commands'] = (
                {'name': 'endptest.cmd', 'storm': '',
                    'endpoints': [{'path': '/v1/x', 'newp': 1}]},
            )
            with self.raises(s_exc.SchemaViolation):
                await core.addStormPkg(pdef)

            # a command.endpoints entry missing the required path is rejected
            pdef = dict(base)
            pdef['commands'] = (
                {'name': 'endptest.cmd', 'storm': '',
                    'endpoints': [{'desc': 'no path'}]},
            )
            with self.raises(s_exc.SchemaViolation):
                await core.addStormPkg(pdef)

            # a well-formed command.endpoints entry validates
            pdef = dict(base)
            pdef['commands'] = (
                {'name': 'endptest.cmd', 'storm': '',
                    'endpoints': [{'url': 'https://x', 'path': '/v1/x', 'desc': 'ok'}]},
            )
            await core.addStormPkg(pdef)

    async def test_storm_tree(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('[ inet:fqdn=www.vertex.link ] | tree ${ :domain -> inet:fqdn }')
            vals = [n.ndef[1] for n in nodes]
            self.eq(('www.vertex.link', 'vertex.link', 'link'), vals)

            # Max recursion fail
            q = '[ inet:fqdn=www.vertex.link ] | tree { inet:fqdn=www.vertex.link }'
            with self.raises(s_exc.RecursionLimitHit):
                await core.nodes(q)

            # Runtsafety test
            q = '[ inet:fqdn=www.vertex.link ] $q=:domain | tree $q'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

    async def test_storm_movetag(self):

        async with self.getTestCore() as core:

            self.len(1, await core.nodes('[test:str=foo +#hehe.haha=((20), (30)) ]'))
            self.len(1, await core.nodes('syn:tag=hehe.haha [:doc="haha doc" :title="haha title"]'))

            with self.raises(s_exc.BadArg):
                await core.nodes('movetag hehe hehe')

            await core.nodes('movetag hehe woot')

            self.len(0, await core.nodes('#hehe'))
            self.len(0, await core.nodes('#hehe.haha'))

            self.len(1, await core.nodes('#woot'))
            self.len(1, await core.nodes('#woot.haha'))

            nodes = await core.nodes('syn:tag=woot.haha')
            self.len(1, nodes)
            newt = nodes[0]
            self.propeq(newt, 'doc', 'haha doc')
            self.propeq(newt, 'title', 'haha title')

            nodes = await core.nodes('test:str=foo')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.get('#woot.haha'), (20, 30, 10))
            self.none(node.get('#hehe'))
            self.none(node.get('#hehe.haha'))

            nodes = await core.nodes('syn:tag=hehe')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'isnow', 'woot')

            nodes = await core.nodes('syn:tag=hehe.haha')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'isnow', 'woot.haha')

            # test isnow plumbing
            nodes = await core.nodes('[test:str=bar +#hehe.haha]')
            self.len(1, nodes)
            node = nodes[0]
            self.nn(node.get('#woot'))
            self.nn(node.get('#woot.haha'))
            self.none(node.get('#hehe'))
            self.none(node.get('#hehe.haha'))

        async with self.getTestCore() as core:

            self.len(1, await core.nodes('[test:str=foo +#hehe=((20), (30)) ]'))
            self.len(1, await core.nodes('syn:tag=hehe [:doc="haha doc" :doc:url="http://haha.doc.com"]'))

            await core.nodes('movetag hehe woot')

            self.len(0, await core.nodes('#hehe'))
            self.len(1, await core.nodes('#woot'))

            nodes = await core.nodes('syn:tag=woot')
            self.len(1, nodes)
            newt = nodes[0]
            self.propeq(newt, 'doc', 'haha doc')
            self.propeq(newt, 'doc:url', 'http://haha.doc.com')

        # Test moving a tag which has tags on it.
        async with self.getTestCore() as core:
            self.len(1, await core.nodes('[test:str=V +#a.b.c]'))
            self.len(1, await core.nodes('syn:tag=a.b [+#foo]'))

            await core.nodes('movetag a.b a.m')
            self.len(2, await core.nodes('#foo'))
            self.len(1, await core.nodes('syn:tag=a.b +#foo'))
            self.len(1, await core.nodes('syn:tag=a.m +#foo'))

        # Test moving a tag to another tag which is a string prefix of the source
        async with self.getTestCore() as core:
            self.len(1, await core.nodes('[test:str=V +#aaa.b.ccc +#aaa.b.ddd]'))
            self.len(1, await core.nodes('[test:str=Q +#aaa.barbarella.ccc]'))

            await core.nodes('movetag aaa.b aaa.barbarella')

            self.len(7, await core.nodes('syn:tag'))
            self.len(1, await core.nodes('syn:tag=aaa.barbarella.ccc'))
            self.len(1, await core.nodes('syn:tag=aaa.barbarella.ddd'))

        # Move a tag with tagprops
        async def seed_tagprops(core):
            await core.addTagProp('_test', ('int', {}), {})
            await core.addTagProp('_note', ('str', {}), {})
            q = '[test:int=1 +#hehe.haha +#hehe:_test=1138 +#hehe.beep:_test=8080 +#hehe.beep:_note="oh my"]'
            nodes = await core.nodes(q)
            self.eq(nodes[0].getTagProp('hehe', '_test'), 1138)
            self.eq(nodes[0].getTagProp('hehe.beep', '_test'), 8080)
            self.eq(nodes[0].getTagProp('hehe.beep', '_note'), 'oh my')

        async with self.getTestCore() as core:
            await seed_tagprops(core)
            await core.nodes('movetag hehe woah')

            self.len(0, await core.nodes('#hehe'))
            nodes = await core.nodes('#woah')
            self.len(1, nodes)
            self.eq(nodes[0]._getTagPropsDict(), {'woah': {'_test': 1138},
                                        'woah.beep': {'_test': 8080,
                                                      '_note': 'oh my'}
                                       })

        async with self.getTestCore() as core:
            await seed_tagprops(core)
            await core.nodes('movetag hehe.beep woah.beep')

            self.len(1, await core.nodes('#hehe'))
            nodes = await core.nodes('#woah')
            self.len(1, nodes)
            self.eq(nodes[0]._getTagPropsDict(), {'hehe': {'_test': 1138},
                                        'woah.beep': {'_test': 8080,
                                                      '_note': 'oh my'}
                                       })

            # Test perms
            visi = await core.auth.addUser('visi')
            await visi.setPasswd('secret')

            async with core.getLocalProxy(user='visi') as asvisi:
                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm('movetag woah perm')

                await visi.addRule((True, ('node', 'tag', 'del', 'woah')))

                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm('movetag woah perm')

                await visi.addRule((True, ('node', 'tag', 'add', 'perm')))

                await asvisi.callStorm('movetag woah perm')

            self.len(0, await core.nodes('#woah'))
            self.len(1, await core.nodes('#perm'))

        # make a cycle of tags via move tag
        async with self.getTestCore() as core:
            self.len(1, await core.nodes('[test:str=neato +#basic.one +#basic.two +#unicycle +#tricyle +#bicycle]'))

            # basic 2-cycle test
            await core.nodes('movetag basic.one basic.two')
            with self.raises(s_exc.BadArg):
                await core.nodes('movetag basic.two basic.one')

            # 3-cycle test
            await core.nodes('movetag bicycle tricycle')
            await core.nodes('movetag unicycle bicycle')
            with self.raises(s_exc.BadArg):
                await core.nodes('movetag tricycle unicycle')

            self.len(1, await core.nodes('[test:str=badcycle +#unicycle]'))

            # 4 cycle test
            self.len(1, await core.nodes('[test:str=burrito +#there.picard +#are.is +#four.best +#tags.captain]'))

            # A -> B -> C -> D -> A
            await core.nodes('movetag there are')   # A -> B
            await core.nodes('movetag four tags')   # C -> D
            await core.nodes('movetag tags there')  # D -> A
            with self.raises(s_exc.BadArg):
                await core.nodes('movetag are four')    # B -> C (creates the cycle)

            # make a pre-existing cycle to ensure we can break break that with move tag
            self.len(1, await core.nodes('[syn:tag=existing :isnow=cycle]'))
            self.len(1, await core.nodes('[syn:tag=cycle :isnow=existing]'))

            await core.nodes('movetag cycle breaker')

            nodes = await core.nodes('syn:tag=existing')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'isnow', 'cycle')

            nodes = await core.nodes('syn:tag=cycle')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'isnow', 'breaker')

            nodes = await core.nodes('syn:tag=breaker')
            self.len(1, nodes)
            node = nodes[0]
            self.none(node.get('isnow'))

            # make a pre-existing cycle to ensure we can catch that if an chain is encountered
            # B -> C -> D -> E -> C
            # Then movetag to make A -> B

            self.len(1, await core.nodes('[syn:tag=this]'))
            self.len(1, await core.nodes('[syn:tag=is :isnow=not]'))
            self.len(1, await core.nodes('[syn:tag=not :isnow=a]'))
            self.len(1, await core.nodes('[syn:tag=a :isnow=test]'))
            self.len(1, await core.nodes('[syn:tag=test :isnow=not]'))

            with self.raises(s_exc.BadArg):
                await core.nodes('movetag this is')

        async with self.getTestCore() as core:
            await core.nodes('[ syn:tag=hehe :isnow=haha ]')
            nodes = await core.nodes('[ ou:org=* +#hehe.qwer ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('haha.qwer'))
            self.none(nodes[0].getTag('hehe.qwer'))
            self.len(1, await core.nodes('syn:tag=haha.qwer'))

            # this should hit the already existing redirected tag now...
            nodes = await core.nodes('[ ou:org=* +#hehe.qwer ]')
            self.len(1, nodes)

            # a redirect applies to a child whose syn:tag already exists
            await core.nodes('[ syn:tag=foo.child ]')
            await core.nodes('[ syn:tag=foo :isnow=bar ]')
            nodes = await core.nodes('[ ou:org=* +#foo.child ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('bar.child'))
            self.none(nodes[0].getTag('foo.child'))

            # ...including one created after a movetag
            await core.nodes('[ test:str=moved +#mv ]')
            await core.nodes('movetag mv moved')
            await core.nodes('[ syn:tag=mv.late :doc=late ]')
            nodes = await core.nodes('[ ou:org=* +#mv.late ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('moved.late'))
            self.none(nodes[0].getTag('mv.late'))

            # redirects chain across levels of the hierarchy
            await core.nodes('[ syn:tag=c1 :isnow=c2 ]')
            await core.nodes('[ syn:tag=c2.x :isnow=c3 ]')
            nodes = await core.nodes('[ ou:org=* +#c1.x.y ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('c3.y'))
            self.none(nodes[0].getTag('c1.x.y'))
            self.none(nodes[0].getTag('c2.x.y'))

        # a redirect cycle on a tag is rejected
        async with self.getTestCore() as core:
            await core.nodes('[ syn:tag=a :isnow=b ]')
            await core.nodes('[ syn:tag=b :isnow=a ]')
            with self.raises(s_exc.BadTag):
                await core.nodes('[ ou:org=* +#a ]')

        # adding an existing tag costs one tag lookup per level
        async with self.getTestCore() as core:
            await core.nodes('[ ou:org=* +#lk.a.b.c ]')

            names = []
            orig = s_editor.NodeEditor.getTagNode

            async def counted(editor, name):
                names.append(name)
                return await orig(editor, name)

            with mock.patch.object(s_editor.NodeEditor, 'getTagNode', counted):
                self.len(1, await core.nodes('[ ou:org=* +#lk.a.b.c ]'))

            self.eq(['lk', 'lk.a', 'lk.a.b', 'lk.a.b.c'], names)

            # an editor resolves a tag once for every node it edits
            names.clear()
            with mock.patch.object(s_editor.NodeEditor, 'getTagNode', counted):
                async with core.getView().getEditor() as editor:
                    for i in range(3):
                        node = await editor.addNode('ou:org', s_common.guid())
                        await node.addTag('lk.a.b.c')

            self.eq(['lk', 'lk.a', 'lk.a.b', 'lk.a.b.c'], names)

        # Sad path
        async with self.getTestCore() as core:
            # Test moving a tag to itself
            with self.raises(s_exc.BadArg):
                await core.nodes('movetag foo.bar foo.bar')
            # Test moving a tag which does not exist
            with self.raises(s_exc.BadArg):
                await core.nodes('movetag foo.bar duck.knight')

            # Runtsafety test
            q = '[ test:str=hehe ]  | movetag $node.ndef haha'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

    async def test_storm_tagcache_runtime(self):

        # The tag cache lives on the Runtime (per-query), not the View
        # (per-cortex), so a syn:tag :isnow redirect applied out-of-band is
        # picked up by the next query rather than being masked by a stale cache.
        async with self.getTestCore() as core:

            # a first query populates that runtime's tag cache for #foo, then is
            # discarded along with its cache.
            await core.nodes('[ test:str=a +#foo ]')

            # apply an :isnow redirect directly (bypassing movetag's own cache
            # clear), standing in for the edit arriving from another instance.
            await core.nodes('[ syn:tag=bar ]')
            self.len(1, await core.nodes('syn:tag=foo [ :isnow=bar ]'))

            # a fresh runtime resolves foo -> bar; the redirect is not masked.
            nodes = await core.nodes('[ test:str=b +#foo ]')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('bar'))
            self.none(nodes[0].getTag('foo'))

            # the runtime keeps one tag cache per view, built on first request.
            view = core.getView()
            forkview = core.getView((await view.fork())['iden'])

            query = await core.getStormQuery('')
            async with core.getStormRuntime(query, view=view) as runt:
                self.eq({}, runt.tagcaches)

                cache = runt.tagcaches[view]
                # same view -> same cache instance (not rebuilt)
                self.true(runt.tagcaches[view] is cache)
                # a different view -> its own cache, so a cross-view editor
                # (e.g. merging into a parent) still gets a useful cache.
                self.false(runt.tagcaches[forkview] is cache)
                self.len(2, runt.tagcaches)
                self.isin(view, runt.tagcaches)
                self.isin(forkview, runt.tagcaches)

    async def test_storm_spin(self):

        async with self.getTestCore() as core:
            self.len(0, await core.nodes('[ test:str=foo test:str=bar ] | spin'))
            self.len(2, await core.nodes('test:str=foo test:str=bar'))

    async def test_storm_count(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('[ test:str=foo test:str=bar ]')
            self.len(2, nodes)

            msgs = await core.stormlist('test:str=foo test:str=bar | count')
            nodes = [m for m in msgs if m[0] == 'node']
            self.len(0, nodes)
            self.stormIsInPrint('Counted 2 nodes.', msgs)

            msgs = await core.stormlist('test:str=foo test:str=bar | count --yield')
            nodes = [m for m in msgs if m[0] == 'node']
            self.len(2, nodes)
            self.stormIsInPrint('Counted 2 nodes.', msgs)

            msgs = await alist(core.storm('test:str=newp | count'))
            self.stormIsInPrint('Counted 0 nodes.', msgs)
            nodes = [m for m in msgs if m[0] == 'node']
            self.len(0, nodes)

    async def test_storm_uniq(self):
        async with self.getTestCore() as core:
            q = "[test:comp=(123, test) test:comp=(123, duck) test:comp=(123, mode)]"
            self.len(3, await core.nodes(q))
            nodes = await core.nodes('test:comp -> *')
            self.len(3, nodes)
            nodes = await core.nodes('test:comp -> * | uniq')
            self.len(1, nodes)
            nodes = await core.nodes('test:comp | uniq :hehe')
            self.len(1, nodes)
            nodes = await core.nodes('test:comp $valu=:hehe | uniq $valu')
            self.len(1, nodes)
            nodes = await core.nodes('test:comp $valu=({"foo": :hehe}) | uniq $valu')
            self.len(1, nodes)
            q = '''
                [(it:log:event=(n1,) :data=(({'hehe': 'haha', 'foo': 'bar'}),))
                 (it:log:event=(n2,) :data=(({'hehe': 'haha', 'foo': 'baz'}),))
                 (it:log:event=(n3,) :data=(({'foo': 'bar', 'hehe': 'haha'}),))]
                uniq :data
            '''
            nodes = await core.nodes(q)
            self.len(2, nodes)

    async def test_storm_once_cmd(self):
        async with self.getTestCore() as core:
            await core.nodes('[test:str=foo test:str=bar test:str=neato test:str=burrito test:str=awesome test:str=possum]')
            q = 'test:str=foo | once tagger | [+#my.cool.tag]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.len(3, nodes[0].getTagNames())
            self.isin('my.cool.tag', nodes[0].getTagNames())

            # run it again and see all the things get swatted to the floor
            q = 'test:str=foo | once tagger | [+#less.cool.tag]'
            self.len(0, await core.nodes(q))
            nodes = await core.nodes('test:str=foo')
            self.len(1, nodes)
            self.notin('less.cool.tag', nodes[0].getTagNames())

            # make a few more and see at least some of them make it through
            nodes = await core.nodes('test:str=neato test:str=burrito | once tagger | [+#my.cool.tag]')
            self.len(2, nodes)
            for node in nodes:
                self.isin('my.cool.tag', node.getTagNames())

            q = 'test:str | once tagger | [ +#yet.another.tag ]'
            nodes = await core.nodes(q)
            self.len(3, nodes)
            for node in nodes:
                self.isin('yet.another.tag', node.getTagNames())
                self.notin('my.cool.tag', node.getTagNames())

            q = 'test:str | once tagger'
            nodes = await core.nodes(q)
            self.len(0, nodes)

            # it kinda works like asof in stormtypes, so if as is too far out,
            # we won't update it
            self.len(0, await core.nodes('test:str=foo | once tagger --asof -30days | [+#another.tag]'))
            nodes = await core.nodes('test:str=foo')
            self.len(1, nodes)
            self.notin('less.cool.tag', nodes[0].getTagNames())

            # but if it's super recent, we can override it
            nodes = await core.nodes('test:str | once tagger --asof now | [ +#tag.the.third ]')
            self.len(6, nodes)
            for node in nodes:
                self.isin('tag.the.third', node.getTagNames())

            # keys shouldn't interact
            nodes = await core.nodes('test:str | once ninja | [ +#lottastrings ]')
            self.len(6, nodes)
            for node in nodes:
                self.isin('lottastrings', node.getTagNames())

            nodes = await core.nodes('test:str | once beep --asof -30days | [ +#boop ]')
            self.len(6, nodes)
            for node in nodes:
                self.isin('boop', node.getTagNames())

            # we update to the more recent timestamp, so providing now should update things
            nodes = await core.nodes('test:str | once beep --asof now | [ +#bbq ]')
            self.len(6, nodes)
            for node in nodes:
                self.isin('bbq', node.getTagNames())

            # but still, no time means if it's ever been done
            self.len(0, await core.nodes('test:str | once beep | [ +#metal]'))
            self.len(0, await core.nodes('test:str $node.data.set(once:beep, ({})) | once beep'))

    async def test_minmax(self):

        async with self.getTestCore() as core:

            minval = (await core.model.type('time').norm('2015'))[0]
            midval = (await core.model.type('time').norm('2016'))[0]
            maxval = (await core.model.type('time').norm('2017'))[0]

            nodes = await core.nodes('[test:guid=* :tick=2015 :seen=2015]')
            self.len(1, nodes)
            minc = nodes[0].get('.created')
            await asyncio.sleep(0.01)
            self.len(1, await core.nodes('[test:guid=* :tick=2016 :seen=2016]'))
            await asyncio.sleep(0.01)
            self.len(1, await core.nodes('[test:guid=* :tick=2017 :seen=2017]'))
            await asyncio.sleep(0.01)
            self.len(1, await core.nodes('[test:str=1 :tick=2016]'))

            # Relative paths
            nodes = await core.nodes('test:guid | max :tick')
            self.len(1, nodes)
            self.propeq(nodes[0], 'tick', maxval)

            nodes = await core.nodes('test:guid | min :tick')
            self.len(1, nodes)
            self.propeq(nodes[0], 'tick', minval)

            # Virtual prop for relative path
            nodes = await core.nodes('.created>=$minc | max .created',
                                     {'vars': {'minc': minc}})
            self.len(1, nodes)
            self.propeq(nodes[0], 'tick', midval)

            nodes = await core.nodes('.created>=$minc | min .created',
                                     {'vars': {'minc': minc}})
            self.len(1, nodes)
            self.propeq(nodes[0], 'tick', minval)

            # Variables nodesuated
            nodes = await core.nodes('test:guid ($tick, $tock) = :seen | min $tick')
            self.len(1, nodes)
            self.propeq(nodes[0], 'tick', minval)

            nodes = await core.nodes('test:guid ($tick, $tock) = :seen | max $tock')
            self.len(1, nodes)
            self.propeq(nodes[0], 'tick', maxval)

            text = '''[ inet:ip=1.2.3.4 inet:ip=5.6.7.8 ]
                      { +inet:ip=1.2.3.4 [ :asn=10 ] }
                      { +inet:ip=5.6.7.8 [ :asn=20 ] }
                      $asn = :asn | min $asn'''

            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.eq((4, 0x01020304), nodes[0].ndef[1])

            text = '''[ inet:ip=1.2.3.4 inet:ip=5.6.7.8 ]
                      { +inet:ip=1.2.3.4 [ :asn=10 ] }
                      { +inet:ip=5.6.7.8 [ :asn=20 ] }
                      $asn = :asn | max $asn'''

            nodes = await core.nodes(text)
            self.len(1, nodes)
            self.eq((4, 0x05060708), nodes[0].ndef[1])

            # Sad paths where the specify an invalid property name
            with self.raises(s_exc.NoSuchProp):
                self.len(0, await core.nodes('test:guid | max :newp'))

            with self.raises(s_exc.NoSuchProp):
                self.len(0, await core.nodes('test:guid | min :newp'))

            # test that intervals work
            maxnodes = await core.nodes('[ ou:org=* ]')
            maxnodes = await core.nodes('[ ou:org=* +#minmax ]')
            minnodes = await core.nodes('[ ou:org=* +#minmax=(1981, 2010) ]')
            await core.nodes('[ ou:org=* +#minmax=(1982, 2018) ]')
            maxnodes = await core.nodes('[ ou:org=* +#minmax=(1997, 2020) ]')

            testmin = await core.nodes('ou:org | min #minmax')
            self.eq(testmin[0].ndef, minnodes[0].ndef)

            testmax = await core.nodes('ou:org | max #minmax')
            self.eq(testmax[0].ndef, maxnodes[0].ndef)

            # the all-None interval sentinel is skipped rather than raising BadTypeValu
            opts = {'vars': {'nointerval': (None, None, None)}}
            self.len(0, await core.nodes('ou:org | max $nointerval', opts=opts))
            self.len(0, await core.nodes('ou:org | min $nointerval', opts=opts))

            # an untyped 2-tuple (eg a variable, rather than a typed prop like
            # #minmax above) still falls through to the norm+sort fallback, ordering
            # by the interval end being sought (SYN-11325)
            opts = {'vars': {'ival': (1997, 2020)}}
            self.len(1, await core.nodes('ou:org | max $ival', opts=opts))
            self.len(1, await core.nodes('ou:org | min $ival', opts=opts))

            # str props order lexically and case insensitively. A raw byte compare
            # would order these (mango, apple, Zebra) rather than (Zebra, mango, apple).
            for i, titl in enumerate(('apple', 'Zebra', 'mango')):
                self.len(1, await core.nodes('[ meta:story=$i :title=$t ]',
                                             opts={'vars': {'i': ('t', i), 't': titl}}))

            nodes = await core.nodes('meta:story | max :title')
            self.len(1, nodes)
            self.propeq(nodes[0], 'title', 'Zebra')

            nodes = await core.nodes('meta:story | min :title')
            self.len(1, nodes)
            self.propeq(nodes[0], 'title', 'apple')

            nodes = await core.nodes('meta:story | max :title --size 3')
            self.eq(['Zebra', 'mango', 'apple'], [n.get('title')[1] for n in nodes])

            nodes = await core.nodes('meta:story | min :title --size 3')
            self.eq(['apple', 'mango', 'Zebra'], [n.get('title')[1] for n in nodes])

            # keys of differing types are grouped rather than raising a TypeError
            self.len(2, await core.nodes('[ test:int=10 test:str=zebra ]'))

            nodes = await core.nodes('test:int=10 test:str=zebra $v=$node.value | max $v')
            self.len(1, nodes)
            self.eq(('test:str', 'zebra'), nodes[0].ndef)

            nodes = await core.nodes('test:int=10 test:str=zebra $v=$node.value | min $v')
            self.len(1, nodes)
            self.eq(('test:int', 10), nodes[0].ndef)

            # it:version props are ordered version-aware (SYN-11325)
            for i, vers in enumerate(('0.1.0', '0.2.0', '0.10.0', '1.0.0-alpha',
                                      '1.0.0', '1!2.0.0', 'not-a-version')):
                self.len(1, await core.nodes('[ meta:story=$i :version=$v :title=$v ]',
                                             opts={'vars': {'i': (i,), 'v': vers}}))

            # BadCast: Failed to make an integer from "0.2.0" before the fix
            nodes = await core.nodes('meta:story | max :version')
            self.len(1, nodes)
            self.propeq(nodes[0], 'version', '1!2.0.0')

            nodes = await core.nodes('meta:story | min :version')
            self.len(1, nodes)
            self.propeq(nodes[0], 'version', '0.1.0')

            # 0.10.0 > 0.2.0 (not lexical) and a release outranks its pre-release
            nodes = await core.nodes('meta:story +:version<1!0.0.0 | max :version --size 3')
            self.eq(['1.0.0', '1.0.0-alpha', '0.10.0'],
                    [n.get('version')[1] for n in nodes])

            # a variable holding the typed value orders the same way
            nodes = await core.nodes('meta:story $v=:version | max $v')
            self.len(1, nodes)
            self.propeq(nodes[0], 'version', '1!2.0.0')

            # versions which do not parse are skipped, matching filter semantics
            nodes = await core.nodes('meta:story +:version="not-a-version" | max :version')
            self.len(0, nodes)

            # a version with a semver virt but no sortable index is also skipped
            self.len(1, await core.nodes('[ meta:story=(weird,) :version="2.0-BETA-weird~thing" ]'))
            nodes = await core.nodes('meta:story +:version="2.0-BETA-weird~thing" | min :version')
            self.len(0, nodes)

            nodes = await core.nodes('meta:story | max :version')
            self.len(1, nodes)
            self.propeq(nodes[0], 'version', '1!2.0.0')

            # some runt props carry an unnormalized packVersion() int rather than a
            # version string; those are already sortable and must not be re-parsed
            pkgdef = {'name': 'deprpkg', 'version': '1.0.0', 'commands': (
                {'name': 'deprlow', 'storm': '', 'deprecated': {'eolvers': 'v1.0.5'}},
                {'name': 'deprhigh', 'storm': '', 'deprecated': {'eolvers': 'v3.0.0'}},
            )}
            await core.addStormPkg(pkgdef)

            nodes = await core.nodes('syn:cmd:deprecated:version | max :deprecated:version')
            self.len(1, nodes)
            self.eq('deprhigh', nodes[0].ndef[1])

            nodes = await core.nodes('syn:cmd:deprecated:version | min :deprecated:version')
            self.len(1, nodes)
            self.eq('deprlow', nodes[0].ndef[1])

            # --size option: max yields top-N in descending order
            nodes = await core.nodes('test:guid | max :tick --size 2')
            self.len(2, nodes)
            self.propeq(nodes[0], 'tick', maxval)
            self.propeq(nodes[1], 'tick', midval)

            nodes = await core.nodes('test:guid | max :tick --size 3')
            self.len(3, nodes)
            self.propeq(nodes[0], 'tick', maxval)
            self.propeq(nodes[1], 'tick', midval)
            self.propeq(nodes[2], 'tick', minval)

            # --size larger than node count yields all nodes
            nodes = await core.nodes('test:guid | max :tick --size 50')
            self.len(3, nodes)

            # --size via storm variable
            nodes = await core.nodes('$n=2 test:guid | max :tick --size $n')
            self.len(2, nodes)
            self.propeq(nodes[0], 'tick', maxval)

            # default (no --size) yields one node (backward compat)
            nodes = await core.nodes('test:guid | max :tick')
            self.len(1, nodes)
            self.propeq(nodes[0], 'tick', maxval)

            # cap exceeded raises BadArg
            with self.raises(s_exc.BadArg):
                await core.nodes('test:guid | max :tick --size 101')

            # below minimum raises BadArg
            with self.raises(s_exc.BadArg):
                await core.nodes('test:guid | max :tick --size 0')

            with self.raises(s_exc.BadArg):
                await core.nodes('test:guid | max :tick --size -1')

            # --size option: min yields bottom-N in ascending order
            nodes = await core.nodes('test:guid | min :tick --size 2')
            self.len(2, nodes)
            self.propeq(nodes[0], 'tick', minval)
            self.propeq(nodes[1], 'tick', midval)

            nodes = await core.nodes('test:guid | min :tick --size 3')
            self.len(3, nodes)
            self.propeq(nodes[0], 'tick', minval)
            self.propeq(nodes[1], 'tick', midval)
            self.propeq(nodes[2], 'tick', maxval)

            # --size larger than node count yields all nodes
            nodes = await core.nodes('test:guid | min :tick --size 50')
            self.len(3, nodes)

            # --size via storm variable
            nodes = await core.nodes('$n=2 test:guid | min :tick --size $n')
            self.len(2, nodes)
            self.propeq(nodes[0], 'tick', minval)

            # default (no --size) yields one node (backward compat)
            nodes = await core.nodes('test:guid | min :tick')
            self.len(1, nodes)
            self.propeq(nodes[0], 'tick', minval)

            # cap exceeded raises BadArg
            with self.raises(s_exc.BadArg):
                await core.nodes('test:guid | min :tick --size 101')

            # below minimum raises BadArg
            with self.raises(s_exc.BadArg):
                await core.nodes('test:guid | min :tick --size 0')

            with self.raises(s_exc.BadArg):
                await core.nodes('test:guid | min :tick --size -1')

            # sort orders every inbound node
            await core.nodes('''[
                (test:guid=(s1,) :tick=2016 :seen=(2010, 2020) +#sort)
                (test:guid=(s2,) :tick=2015 :seen=(2012, 2013) +#sort)
                (test:guid=(s3,) :tick=2017 :seen=(2011, 2030) +#sort)
                (test:guid=(s4,) +#sort)
                (test:guid=(s5,) :tick=2016 +#sort)
                (test:guid=(s6,) +#sort)
            ]''')

            def idens(nodes):
                return [n.ndef[1] for n in nodes]

            s1, s2, s3, s4, s5, s6 = [s_common.guid((f's{i}',)) for i in range(1, 7)]

            # ties keep inbound order and unset values trail in inbound order
            nodes = await core.nodes('test:guid#sort | sort :tick')
            self.eq(idens(nodes), [s2, s1, s5, s3, s4, s6])

            nodes = await core.nodes('test:guid#sort | sort --reverse :tick')
            self.eq(idens(nodes), [s3, s1, s5, s2, s4, s6])

            nodes = await core.nodes('test:guid=(s5,) test:guid=(s1,) test:guid=(s4,) test:guid=(s2,) | sort :tick')
            self.eq(idens(nodes), [s2, s5, s1, s4])

            nodes = await core.nodes('test:guid=(s5,) test:guid=(s1,) test:guid=(s4,) test:guid=(s2,) | sort --reverse :tick')
            self.eq(idens(nodes), [s5, s1, s2, s4])

            # an ival orders by its min ascending and its max with --reverse, matching min and max
            nodes = await core.nodes('test:guid#sort +:seen | sort :seen')
            self.eq(idens(nodes), [s1, s3, s2])
            self.eq(idens(nodes), idens(await core.nodes('test:guid#sort | min :seen --size 3')))

            nodes = await core.nodes('test:guid#sort +:seen | sort --reverse :seen')
            self.eq(idens(nodes), [s3, s1, s2])
            self.eq(idens(nodes), idens(await core.nodes('test:guid#sort | max :seen --size 3')))

            nodes = await core.nodes('test:guid#sort +:seen | sort :seen.duration')
            self.eq(idens(nodes), [s2, s1, s3])

            nodes = await core.nodes('test:guid#sort +:seen | sort --reverse :seen.duration')
            self.eq(idens(nodes), [s3, s1, s2])

            # strings order case insensitively
            titles = ['0.1.0', '0.10.0', '0.2.0', '1!2.0.0', '1.0.0', '1.0.0-alpha',
                      'apple', 'mango', 'not-a-version', 'Zebra']

            nodes = await core.nodes('meta:story +:title | sort :title')
            self.eq(titles, [n.get('title')[1] for n in nodes])

            nodes = await core.nodes('meta:story +:title | sort --reverse :title')
            self.eq(titles[::-1], [n.get('title')[1] for n in nodes])

            # typed list elements order by their type
            nodes = await core.nodes('meta:story +:title | sort (:title, 1)')
            self.eq(titles, [n.get('title')[1] for n in nodes])

            nodes = await core.nodes('meta:story +:title | sort --reverse (:title, 1)')
            self.eq(titles[::-1], [n.get('title')[1] for n in nodes])

            # versions order version-aware and versions their type cannot order trail
            vers = ['0.1.0', '0.2.0', '0.10.0', '1.0.0-alpha', '1.0.0', '1!2.0.0']
            novers = {'not-a-version', '2.0-BETA-weird~thing'}

            nodes = await core.nodes('meta:story +:version | sort :version')
            self.eq(vers, [n.get('version')[1] for n in nodes[:6]])
            self.eq(novers, {n.get('version')[1] for n in nodes[6:]})

            nodes = await core.nodes('meta:story +:version | sort --reverse :version')
            self.eq(vers[::-1], [n.get('version')[1] for n in nodes[:6]])
            self.eq(novers, {n.get('version')[1] for n in nodes[6:]})

            nodes = await core.nodes('meta:story +:version | sort (:version, 1)')
            self.eq(vers, [n.get('version')[1] for n in nodes[:6]])
            self.eq(novers, {n.get('version')[1] for n in nodes[6:]})

            nodes = await core.nodes('meta:story +:version | sort --reverse (:version, 1)')
            self.eq(vers[::-1], [n.get('version')[1] for n in nodes[:6]])
            self.eq(novers, {n.get('version')[1] for n in nodes[6:]})

            # variable expressions and mixed types
            nodes = await core.nodes('test:int=10 test:str=zebra $v=$node.value | sort $v')
            self.eq([('test:int', 10), ('test:str', 'zebra')], [n.ndef for n in nodes])

            nodes = await core.nodes('test:str=zebra test:int=10 $v=$node.value | sort --reverse $v')
            self.eq([('test:str', 'zebra'), ('test:int', 10)], [n.ndef for n in nodes])

            nodes = await core.nodes('test:guid#sort $t=:tick | sort $t')
            self.eq(idens(nodes), [s2, s1, s5, s3, s4, s6])

            # path variables survive the sort
            msgs = await core.stormlist('test:guid#sort +:tick $foo=:tick | sort --reverse :tick | $lib.print($foo)')
            self.stormHasNoWarnErr(msgs)
            self.eq(['2017-01-01T00:00:00Z', '2016-01-01T00:00:00Z', '2016-01-01T00:00:00Z', '2015-01-01T00:00:00Z'],
                    [m[1]['mesg'] for m in msgs if m[0] == 'print'])

            # untyped lists order element by element and values which cannot be ordered trail
            await core.nodes('[ inet:dns:a=(b.com, 1.2.3.4) inet:dns:a=(a.com, 5.6.7.8) inet:dns:a=(a.com, 1.2.3.4) ]')
            dnsa = [('a.com', '1.2.3.4'), ('a.com', '5.6.7.8'), ('b.com', '1.2.3.4')]

            def fqdnips(nodes):
                return [(n.get('fqdn')[1], n.repr('ip')) for n in nodes]

            nodes = await core.nodes('inet:dns:a | sort $node.value')
            self.eq(dnsa, fqdnips(nodes))

            nodes = await core.nodes('inet:dns:a | sort (:fqdn, :ip)')
            self.eq(dnsa, fqdnips(nodes))

            nodes = await core.nodes('inet:dns:a | sort --reverse (:fqdn, :ip)')
            self.eq(dnsa[::-1], fqdnips(nodes))

            # null list elements order after set values in both directions and typed
            # ivals order by their min ascending and their max with --reverse
            await core.nodes('''[
                (inet:dns:a=(b.com, 1.2.3.4) :seen=(2020, 2021))
                (inet:dns:a=(a.com, 5.6.7.8) :seen=(2019, 2023))
                (inet:dns:a=(c.com, 1.2.3.4))
            ]''')

            nodes = await core.nodes('inet:dns:a | sort (:seen, :fqdn)')
            self.eq([('a.com', '5.6.7.8'), ('b.com', '1.2.3.4'), ('a.com', '1.2.3.4'), ('c.com', '1.2.3.4')],
                    fqdnips(nodes))

            nodes = await core.nodes('inet:dns:a | sort --reverse (:seen, :fqdn)')
            self.eq([('a.com', '5.6.7.8'), ('b.com', '1.2.3.4'), ('c.com', '1.2.3.4'), ('a.com', '1.2.3.4')],
                    fqdnips(nodes))

            # array props order their elements by type
            await core.nodes('''[
                (ou:org=(so1,) :names=(Charlie,))
                (ou:org=(so2,) :names=(alpha, zulu))
                (ou:org=(so3,) :names=(Bravo,))
            ]''')

            def names(nodes):
                return [tuple(name[1] for name in n.get('names')) for n in nodes]

            nodes = await core.nodes('ou:org=(so1,) ou:org=(so2,) ou:org=(so3,) | sort :names')
            self.eq([('alpha', 'zulu'), ('Bravo',), ('Charlie',)], names(nodes))

            nodes = await core.nodes('ou:org=(so1,) ou:org=(so2,) ou:org=(so3,) | sort --reverse :names')
            self.eq([('Charlie',), ('Bravo',), ('alpha', 'zulu')], names(nodes))

            lists = {
                'l00': (2, 1),
                'l01': (1, 2),
                'l02': {'a': 1},
                'l03': (1, 1),
                'l04': (9, 10),
                'l05': (9, 2),
                'l06': (),
                'l07': (5,),
                'l08': (1, {'a': 1}),
                'l09': (1, 'a'),
                'l10': ('a', 1),
                'l11': (1, None),
                'l12': (None, 1),
                'l13': (None, 2),
            }
            opts = {'vars': {'lists': lists}}
            await core.nodes('for ($k, $v) in $lists { [ test:str=$k +#sortl ] }', opts=opts)

            nodes = await core.nodes('test:str#sortl $k=$node.value $l=$lists.$k | sort $l', opts=opts)
            self.eq(['l06', 'l03', 'l01', 'l09', 'l11', 'l00', 'l07', 'l05', 'l04', 'l10', 'l12', 'l13', 'l02', 'l08'],
                    [n.ndef[1] for n in nodes])

            nodes = await core.nodes('test:str#sortl $k=$node.value $l=$lists.$k | sort --reverse $l', opts=opts)
            self.eq(['l10', 'l04', 'l05', 'l07', 'l00', 'l09', 'l01', 'l03', 'l11', 'l13', 'l12', 'l06', 'l02', 'l08'],
                    [n.ndef[1] for n in nodes])

            # min and max still read an untyped list as an interval
            ivals = {'m0': (2010, 2020), 'm1': (2012, 2013), 'm2': (2011, 2030)}
            opts = {'vars': {'ivals': ivals}}
            await core.nodes('for ($k, $v) in $ivals { [ test:str=$k +#sortm ] }', opts=opts)

            nodes = await core.nodes('test:str#sortm $k=$node.value $l=$ivals.$k | max $l', opts=opts)
            self.eq(['m2'], [n.ndef[1] for n in nodes])

            nodes = await core.nodes('test:str#sortm $k=$node.value $l=$ivals.$k | min $l', opts=opts)
            self.eq(['m0'], [n.ndef[1] for n in nodes])

            nodes = await core.nodes('test:str#sortm $k=$node.value $l=$ivals.$k | sort --reverse $l', opts=opts)
            self.eq(['m1', 'm2', 'm0'], [n.ndef[1] for n in nodes])

            # composite values of different model types are grouped by type name rather than compared
            await core.nodes('''[
                (inet:url="http://1.2.3.4/")
                (inet:url="http://vertex.link/")
                (inet:dns:answer=(sorta,) :record={[ inet:dns:a=(vertex.link, 1.2.3.4) ]})
                (inet:dns:answer=(sortmx,) :record={[ inet:dns:mx=(woot.com, mx.woot.com) ]})
            ]''')

            ansa, ansmx = s_common.guid(('sorta',)), s_common.guid(('sortmx',))
            polys = [('inet:url', 'http://vertex.link/'), ('inet:dns:answer', ansa),
                     ('inet:dns:answer', ansmx), ('inet:url', 'http://1.2.3.4/')]

            polyq = 'inet:url inet:dns:answer | if ($node.form = "inet:url") { $v = :host } else { $v = :record } | '

            nodes = await core.nodes(polyq + 'sort $v')
            self.eq(polys, [n.ndef for n in nodes])

            nodes = await core.nodes(polyq + 'sort --reverse $v')
            self.eq(polys[::-1], [n.ndef for n in nodes])

            nodes = await core.nodes(polyq + 'min $v --size 4')
            self.eq(polys, [n.ndef for n in nodes])

            nodes = await core.nodes(polyq + 'max $v --size 4')
            self.eq(polys[::-1], [n.ndef for n in nodes])

            nodes = await core.nodes(polyq + 'max $v')
            self.eq(polys[-1:], [n.ndef for n in nodes])

            # scalar values order by value regardless of their type
            await core.nodes('''[
                (test:guid=(raw1,) :raw=5 +#sortraw)
                (test:guid=(raw2,) :raw=foo +#sortraw)
                (test:guid=(raw3,) :raw=(1) +#sortraw)
            ]''')
            raws = [s_common.guid((f'raw{i}',)) for i in (3, 1, 2)]

            nodes = await core.nodes('test:guid#sortraw | sort :raw')
            self.eq(raws, idens(nodes))

            nodes = await core.nodes('test:guid#sortraw | sort --reverse :raw')
            self.eq(raws[::-1], idens(nodes))

            nodes = await core.nodes('test:guid#sortraw | sort $node.props.raw')
            self.eq(raws, idens(nodes))

            nodes = await core.nodes('test:guid#sortraw | min :raw')
            self.eq(raws[:1], idens(nodes))

            nodes = await core.nodes('test:guid#sortraw | max :raw')
            self.eq(raws[-1:], idens(nodes))

            nodes = await core.nodes('test:guid#sortraw | max :raw --size 3')
            self.eq(raws[::-1], idens(nodes))

            # typed and untyped numbers order against each other
            await core.nodes('[ (inet:dns:a=(seen.com, 1.2.3.4) :seen=(2024, 2025)) (inet:dns:request=(sortreq,)) ]')
            seens = ['inet:dns:request', 'inet:dns:a']

            for othr in ('$lib.time.parse("2023", "%Y")', '(0)'):
                seenq = ('inet:dns:a=(seen.com, 1.2.3.4) inet:dns:request=(sortreq,) | '
                         f'if ($node.form = "inet:dns:a") {{ $v = :seen.min }} else {{ $v = {othr} }} | ')

                nodes = await core.nodes(seenq + 'max $v')
                self.eq(seens[-1:], [n.form.name for n in nodes])

                nodes = await core.nodes(seenq + 'min $v')
                self.eq(seens[:1], [n.form.name for n in nodes])

                nodes = await core.nodes(seenq + 'sort $v')
                self.eq(seens, [n.form.name for n in nodes])

                nodes = await core.nodes(seenq + 'sort --reverse $v')
                self.eq(seens[::-1], [n.form.name for n in nodes])

            # values which still cannot be compared raise a StormRuntimeError
            class NoCmp:

                def __init__(self, name):
                    self.name = name

                def __lt__(self, othr):
                    if {self.name, othr.name} == {'b', 'c'}:
                        raise TypeError('newp')

                    return self.name < othr.name

                def __gt__(self, othr):
                    return othr < self

            nocmpq = 'test:guid=(s1,) test:guid=(s2,) test:guid=(s3,) | '

            # the heap root is compared on insert, so it is never one of the incomparable values
            for cmd, root in (('min', 'd'), ('max', 'a')):

                # incomparable values met while filling the heap
                keys = [NoCmp('b'), NoCmp('c'), NoCmp('a')]
                with mock.patch('synapse.lib.storm._getMinMaxKey', side_effect=keys):
                    with self.raises(s_exc.StormRuntimeError) as cm:
                        await core.nodes(nocmpq + f'{cmd} :tick')
                    self.eq(f'The {cmd} command received values which cannot be compared.', cm.exception.get('mesg'))

                # incomparable values met only while ordering the heap
                keys = [NoCmp(root), NoCmp('b'), NoCmp('c')]
                with mock.patch('synapse.lib.storm._getMinMaxKey', side_effect=keys):
                    with self.raises(s_exc.StormRuntimeError) as cm:
                        await core.nodes(nocmpq + f'{cmd} :tick --size 3')
                    self.eq(f'The {cmd} command received values which cannot be compared.', cm.exception.get('mesg'))

            keys = [NoCmp('b'), NoCmp('c'), NoCmp('a')]
            with mock.patch('synapse.lib.storm._getSortKey', side_effect=keys):
                with self.raises(s_exc.StormRuntimeError) as cm:
                    await core.nodes(nocmpq + 'sort :tick')
                self.eq('The sort command received values which cannot be compared.', cm.exception.get('mesg'))

            self.len(0, await core.nodes('test:guid#newp | sort :tick'))

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('test:guid#sort | sort :newp')

            # strict limit on inbound nodes, including nodes without a value
            with mock.patch('synapse.lib.storm.SORT_SIZE_MAX', 6):
                self.len(6, await core.nodes('test:guid#sort | sort :tick'))

            with mock.patch('synapse.lib.storm.SORT_SIZE_MAX', 5):
                msgs = await core.stormlist('test:guid#sort | sort :tick')
                self.len(0, [m for m in msgs if m[0] == 'node'])
                errs = [m[1] for m in msgs if m[0] == 'err']
                self.eq('HitLimit', errs[0][0])
                self.eq(5, errs[0][1]['limit'])
                self.isin('limited to 5 nodes', errs[0][1]['mesg'])
                self.isin('limit, max, or min', errs[0][1]['mesg'])

            msgs = await core.stormlist('sort --help')
            self.stormIsInPrint('Usage: sort [options] <valu>', msgs)
            self.stormIsInPrint('Yield nodes in descending order.', msgs)

    async def test_scrape(self):

        async with self.getTestCore() as core:

            # runtsafe tests
            nodes = await core.nodes('$foo=6.5.4.3 | scrape $foo')
            self.len(0, nodes)

            self.len(1, await core.nodes('inet:ip=6.5.4.3'))

            nodes = await core.nodes('$foo=6.5.4.3 | scrape $foo --yield')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x06050403)))

            nodes = await core.nodes('[inet:ip=9.9.9.9 ] $foo=6.5.4.3 | scrape $foo')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x09090909)))

            nodes = await core.nodes('[inet:ip=9.9.9.9 ] $foo=6.5.4.3 | scrape $foo --yield')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x06050403)))

            nodes = await core.nodes('$foo="6[.]5[.]4[.]3" | scrape $foo --yield')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x06050403)))

            nodes = await core.nodes('$foo="6[.]5[.]4[.]3" | scrape $foo --yield --skiprefang')
            self.len(0, nodes)

            q = '$foo="http://fxp.com 1.2.3.4" | scrape $foo --yield --forms (inet:fqdn, inet:ip)'
            nodes = await core.nodes(q)
            self.len(2, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))
            self.eq(nodes[1].ndef, ('inet:fqdn', 'fxp.com'))

            q = '$foo="http://fxp.com 1.2.3.4" | scrape $foo --yield --forms inet:fqdn,inet:ip'
            nodes = await core.nodes(q)
            self.len(2, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))
            self.eq(nodes[1].ndef, ('inet:fqdn', 'fxp.com'))

            q = '''
            $foo="http://fxp.com 1.2.3.4" $forms=(inet:fqdn, inet:ip)
            | scrape $foo --yield --forms $forms'''
            nodes = await core.nodes(q)
            self.len(2, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))
            self.eq(nodes[1].ndef, ('inet:fqdn', 'fxp.com'))

            # scraped crypto currency addresses resolve their chain via the gutor
            nodes = await core.nodes('$foo="1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2" | scrape $foo --yield --forms crypto:currency:address')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('crypto:currency:address', (('crypto:currency:chain', '673291fe74aaf588cb4f69f833330273'), ('str', '1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2'))))
            self.propeq(nodes[0], 'iden', '1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2')
            # the scraped address materializes its chain with the :symbol set via the gutor
            self.len(1, await core.nodes('crypto:currency:address -> crypto:currency:chain +:symbol=btc'))

            # per-node tests

            guid = s_common.guid()

            await core.nodes(f'[ inet:search:query={guid} :text="hi there 5.5.5.5" ]')
            # test the special runtsafe but still per-node invocation
            nodes = await core.nodes('inet:search:query | scrape')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'inet:search:query')

            self.len(1, await core.nodes('inet:ip=5.5.5.5'))

            nodes = await core.nodes('inet:search:query | scrape :text --yield')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x05050505)))

            nodes = await core.nodes('inet:search:query | scrape :text --refs | -(refs)> *')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x05050505)))

            nodes = await core.nodes('inet:search:query | scrape :text --yield --forms inet:ip')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x05050505)))

            nodes = await core.nodes('inet:search:query | scrape :text --yield --forms inet:ip,inet:fqdn')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x05050505)))

            nodes = await core.nodes('inet:search:query | scrape :text --yield --forms inet:fqdn')
            self.len(0, nodes)

            nodes = await core.nodes('inet:search:query | scrape :text --yield --forms (1)')
            self.len(0, nodes)

            nodes = await core.nodes('$foo="1.2.3.4" | scrape $foo --yield --forms (1)')
            self.len(0, nodes)

            msgs = await core.stormlist('scrape "https://t.c\\\\"')
            self.stormHasNoWarnErr(msgs)
            msgs = await core.stormlist('[ doc:report=* :title="https://t.c\\\\" ] | scrape :title')
            self.stormHasNoWarnErr(msgs)

    async def test_storm_fini_nexsoffs(self):

        async with self.getTestCore() as core:

            msgs = await core.stormlist('[ test:str=foo ]')
            fini = [m for m in msgs if m[0] == 'fini'][0]
            offs = fini[1].get('nexsoffs')
            self.eq(offs, await core.getNexsIndx() - 1)

            msgs = await core.stormlist('test:str=foo', opts={'nexus': {'offset': offs}})
            self.eq('fini', msgs[-1][0])
            self.nn(msgs[-1][1].get('nexsoffs'))

    async def test_storm_tee(self):

        async with self.getTestCore() as core:

            self.len(1, await core.nodes('[test:str=foo :bar={[inet:ip=1.2.3.4]}]'))
            self.len(1, await core.nodes('[inet:dns:a=(woot.com, 1.2.3.4)]'))
            self.len(1, await core.nodes('inet:ip=1.2.3.4 [ :asn=0 ]'))

            nodes = await core.nodes('inet:ip=1.2.3.4 | tee { -> * }')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:asn', 0))

            nodes = await core.nodes('inet:ip=1.2.3.4 | tee --join { -> * }')
            self.len(2, nodes)
            self.eq(nodes[0].ndef, ('inet:asn', 0))
            self.eq(nodes[1].ndef, ('inet:ip', (4, 0x01020304)))

            q = '''
            inet:ip=1.2.3.4 | tee
            { spin | [ inet:ip=2.2.2.2 ]}
            { spin | [ inet:ip=3.3.3.3 ]}
            { spin | [ inet:ip=4.4.4.4 ]}
            '''
            nodes = await core.nodes(q)
            self.len(3, nodes)

            q = '''
            inet:ip=1.2.3.4 | tee --join
            { spin | inet:ip=2.2.2.2 }
            { spin | inet:ip=3.3.3.3 }
            { spin | inet:ip=4.4.4.4 }
            '''
            nodes = await core.nodes(q)
            self.len(4, nodes)

            q = 'inet:ip=1.2.3.4 | tee --join { -> * } { <- * }'
            msgs = await core.stormlist(q, opts={'node:opts': {'links': True}})
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(4, nodes)

            self.eq(nodes[0][0], ('inet:asn', 0))
            links = nodes[0][1]['links']
            self.len(1, links)
            self.eq({'type': 'prop', 'prop': 'asn'}, links[0][1])

            self.eq(nodes[1][0][0], ('inet:dns:a'))
            links = nodes[1][1]['links']
            self.len(1, links)
            self.eq({'type': 'prop', 'prop': 'ip', 'reverse': True}, links[0][1])

            self.eq(nodes[2][0][0], ('test:str'))
            links = nodes[2][1]['links']
            self.len(1, links)
            self.eq({'type': 'prop', 'prop': 'bar', 'reverse': True}, links[0][1])

            self.eq(nodes[3][0], ('inet:ip', (4, 0x01020304)))
            links = nodes[2][1]['links']
            self.len(1, links)
            self.eq({'type': 'prop', 'prop': 'bar', 'reverse': True}, links[0][1])

            q = 'inet:ip=1.2.3.4 | tee --join { -> * } { <- * } { -> test:str:bar }'
            nodes = await core.nodes(q)
            self.len(5, nodes)
            self.eq(nodes[0].ndef, ('inet:asn', 0))
            self.eq(nodes[1].ndef[0], ('inet:dns:a'))
            self.eq(nodes[2].ndef[0], ('test:str'))
            self.eq(nodes[3].ndef[0], ('test:str'))
            self.eq(nodes[4].ndef, ('inet:ip', (4, 0x01020304)))

            # Queries can be a heavy list
            q = '$list = ([${ -> * }, ${ <- * }, ${ -> test:str:bar }]) inet:ip=1.2.3.4 | tee --join $list'
            nodes = await core.nodes(q)
            self.len(5, nodes)
            self.eq(nodes[0].ndef, ('inet:asn', 0))
            self.eq(nodes[1].ndef[0], ('inet:dns:a'))
            self.eq(nodes[2].ndef[0], ('test:str'))
            self.eq(nodes[3].ndef[0], ('test:str'))
            self.eq(nodes[4].ndef, ('inet:ip', (4, 0x01020304)))

            # A empty list of queries still works as an nop
            q = '$list = () | tee $list'
            msgs = await core.stormlist(q)
            self.len(2, msgs)
            self.eq(('init', 'fini'), [m[0] for m in msgs])

            q = 'inet:ip=1.2.3.4 $list = () | tee --join $list'
            msgs = await core.stormlist(q)
            self.len(3, msgs)
            self.eq(('init', 'node', 'fini'), [m[0] for m in msgs])

            q = '$list = () | tee --parallel $list'
            msgs = await core.stormlist(q)
            self.len(2, msgs)
            self.eq(('init', 'fini'), [m[0] for m in msgs])

            q = 'inet:ip=1.2.3.4 $list = () | tee --parallel --join $list'
            msgs = await core.stormlist(q)
            self.len(3, msgs)
            self.eq(('init', 'node', 'fini'), [m[0] for m in msgs])

            # Queries can be a input list
            q = 'inet:ip=1.2.3.4 | tee --join $list'
            queries = ('-> *', '<- *', '-> test:str:bar')
            nodes = await core.nodes(q, {'vars': {'list': queries}})
            self.len(5, nodes)
            self.eq(nodes[0].ndef, ('inet:asn', 0))
            self.eq(nodes[1].ndef[0], ('inet:dns:a'))
            self.eq(nodes[2].ndef[0], ('test:str'))
            self.eq(nodes[3].ndef[0], ('test:str'))
            self.eq(nodes[4].ndef, ('inet:ip', (4, 0x01020304)))

            # A single query passed as a plain string arg
            q = 'inet:ip=1.2.3.4 | tee --join $q'
            nodes = await core.nodes(q, {'vars': {'q': '-> *'}})
            self.len(2, nodes)
            self.eq(nodes[0].ndef, ('inet:asn', 0))
            self.eq(nodes[1].ndef, ('inet:ip', (4, 0x01020304)))

            # Empty queries are okay - they will just return the input node
            q = 'inet:ip=1.2.3.4 | tee {}'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))

            # Subqueries are okay too but will just yield the input back out
            q = 'inet:ip=1.2.3.4 | tee {{ -> * }}'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))

            # Sad path
            q = 'inet:ip=1.2.3.4 | tee'
            with self.raises(s_exc.BadArg):
                await core.nodes(q)

            # Runtsafe tee
            q = 'tee { inet:ip=1.2.3.4 } { inet:ip -> * }'
            nodes = await core.nodes(q)
            self.len(2, nodes)
            exp = {
                ('inet:asn', 0),
                ('inet:ip', (4, 0x01020304)),
            }
            self.eq(exp, {x.ndef for x in nodes})

            q = '$foo=woot.com tee { inet:ip=1.2.3.4 } { inet:fqdn=$foo <- * }'
            nodes = await core.nodes(q)
            self.len(3, nodes)
            exp = {
                ('inet:ip', (4, 0x01020304)),
                ('inet:fqdn', 'woot.com'),
                ('inet:dns:a', (('inet:fqdn', 'woot.com'), ('inet:ipv4', (4, 0x01020304)))),
            }
            self.eq(exp, {n.ndef for n in nodes})

            # Variables are scoped down into the sub runtime
            q = (
                '$foo=5 tee '
                '{ [ inet:asn=3 ] } '
                '{ [ inet:asn=4 ] $lib.print(`made asn node: {$node}`) } '
                '{ [ inet:asn=$foo ] }'
            )
            msgs = await core.stormlist(q)
            self.stormIsInPrint("made asn node: Node{(('inet:asn', 4)", msgs)
            podes = [m[1] for m in msgs if m[0] == 'node']
            self.eq({('inet:asn', 3), ('inet:asn', 4), ('inet:asn', 5)},
                    {p[0] for p in podes})

            # Node variables modified in sub runtimes don't affect parent node path
            q = '''[test:int=123] $foo=$node.value
            | tee --join { $foo=($foo + 1) [test:str=$foo] +test:str } { $foo=($foo + 2) [test:str=$foo] +test:str } |
            $lib.fire(data, foo=$foo, ndef=$node.ndef) | spin
            '''
            msgs = await core.stormlist(q)
            datas = [m[1].get('data') for m in msgs if m[0] == 'storm:fire']
            self.eq(datas, [
                {'foo': 124, 'ndef': ('test:str', '124')},
                {'foo': 125, 'ndef': ('test:str', '125')},
                {'foo': 123, 'ndef': ('test:int', 123)},
            ])

            # lift a non-existent node and feed to tee.
            q = 'inet:fqdn=newp.com tee { inet:ip=1.2.3.4 } { inet:ip -> * }'
            nodes = await core.nodes(q)
            self.len(2, nodes)
            exp = {
                ('inet:asn', 0),
                ('inet:ip', (4, 0x01020304)),
            }
            self.eq(exp, {x.ndef for x in nodes})

            # --parallel allows out of order execution. This test demonstrates that but controls the output by time

            q = '$foo=woot.com tee --parallel { $lib.time.sleep("1") inet:ip=1.2.3.4 }  { $lib.time.sleep("0.5") inet:fqdn=$foo <- * | sleep 2} { [inet:asn=1234] }'
            nodes = await core.nodes(q)
            self.len(4, nodes)
            exp = [
                ('inet:asn', 1234),
                ('inet:dns:a', (('inet:fqdn', 'woot.com'), ('inet:ipv4', (4, 0x01020304)))),
                ('inet:ip', (4, 0x01020304)),
                ('inet:fqdn', 'woot.com'),
            ]
            self.eq(exp, [x.ndef for x in nodes])

            # A fatal execption is fatal to the runtime
            q = '$foo=woot.com tee --parallel { $lib.time.sleep("0.5") inet:ip=1.2.3.4 }  { $lib.time.sleep("0.25") inet:fqdn=$foo <- * | sleep 1} { [inet:asn=newp] }'
            msgs = await core.stormlist(q)
            podes = [m[1] for m in msgs if m[0] == 'node']
            self.len(0, podes)
            self.stormIsInErr("invalid literal for int() with base 0: 'newp'", msgs)

            # Each input node to the query is also subject to parallel execution
            q = '$foo=woot.com inet:fqdn=$foo inet:fqdn=com | tee --parallel { inet:ip=1.2.3.4 } { inet:fqdn=$foo <- * } | uniq'
            nodes = await core.nodes(q)

            self.eq({node.ndef for node in nodes}, {
                ('inet:fqdn', 'woot.com'),
                ('inet:ip', (4, 16909060)),
                ('inet:dns:a', (('inet:fqdn', 'woot.com'), ('inet:ipv4', (4, 16909060)))),
                ('inet:fqdn', 'com'),
            })

            # Per-node exceptions can also tear down the runtime (coverage test)
            q = 'inet:fqdn=com | tee --parallel { [inet:asn=newp] }'
            with self.raises(s_exc.BadTypeValu):
                await core.nodes(q)

            # No input test
            q = 'tee'
            with self.raises(s_exc.BadArg):
                await core.nodes(q)

            # Runtsafety test
            q = '[ inet:fqdn=www.vertex.link ] $q=:domain | tee $q'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

    async def test_storm_parallel(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('parallel --size 4 { [ ou:org=* ] }')
            self.len(4, nodes)

            # check that subquery validation happens
            with self.raises(s_exc.NoSuchVar):
                await core.nodes('parallel --size 4 { [ ou:org=$foo ] }')

            # check that an exception on inbound percolates correctly
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ ou:org=(foo,) ou:org=foo ] | parallel { [:name=bar] }')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ ou:org=(foo,) ou:org=foo ] | parallel --size 1 { [:name=bar] }')

            # check that an exception in the parallel pipeline percolates correctly
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('parallel { [ou:org=foo] }')

            nodes = await core.nodes('ou:org | parallel {[ :name=foo ]}')
            for node in nodes:
                self.propeq(node, 'name', 'foo')

            # Runtsafety test
            q = '[ inet:fqdn=www.vertex.link ] $q=:domain | parallel $q'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            nodes = await core.nodes('ou:org | parallel ${ $foo=bar [ :name=$foo ]}')
            for node in nodes:
                self.propeq(node, 'name', 'bar')

            orig = s_storm.ParallelCmd.pipeline
            tsks = {'cnt': 0}

            async def pipecnt(self, runt, query, inq, outq, runtprims):
                tsks['cnt'] += 1
                await orig(self, runt, query, inq, outq, runtprims)

            with mock.patch('synapse.lib.storm.ParallelCmd.pipeline', pipecnt):

                nodes = await core.nodes('ou:org parallel --size 4 {[ :name=bar ]}')
                self.len(5, nodes)
                self.eq(4, tsks['cnt'])
                for node in nodes:
                    self.propeq(node, 'name', 'bar')

                tsks['cnt'] = 0

                nodes = await core.nodes('ou:org parallel --size 5 {[ :name=bar ]}')
                self.len(5, nodes)
                self.eq(5, tsks['cnt'])
                for node in nodes:
                    self.propeq(node, 'name', 'bar')

                tsks['cnt'] = 0

                # --size greater than number of nodes only creates a pipeline for each node
                nodes = await core.nodes('ou:org parallel --size 10 {[ :name=foo ]}')
                self.len(5, nodes)
                self.eq(5, tsks['cnt'])
                for node in nodes:
                    self.propeq(node, 'name', 'foo')

                tsks['cnt'] = 0

                nodes = await core.nodes('parallel --size 4 {[ ou:org=* ]}')
                self.len(4, nodes)
                self.eq(4, tsks['cnt'])

            self.len(20, await core.nodes('for $i in $lib.range(20) {[ test:str=$i ]}'))
            q = '''
            test:str
            parallel --size 4 {
                if (not $lib.vars.vals) {
                    $vals = ()
                }
                $vals.append($node.repr())
                fini { $lib.fire(resu, vals=$vals) }
            }
            | spin
            '''
            vals = []
            msgs = await core.stormlist(q)
            for m in msgs:
                if m[0] == 'storm:fire':
                    vals.extend(m[1]['data']['vals'])

            self.len(20, vals)

            q = '''
            $vals = ()
            test:str
            parallel --size 4 { $vals.append($node.repr()) } |
            fini { return($vals) }
            '''
            self.len(20, await core.callStorm(q))

            q = '''
            function test(n) { $lib.fire(foo, valu=$n.repr()) return() }
            test:str
            parallel --size 4 { $test($node) }
            '''
            msgs = await core.stormlist(q)
            self.len(20, [m for m in msgs if m[0] == 'storm:fire' and m[1]['type'] == 'foo'])

    async def test_storm_yieldvalu(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('[ inet:ip=1.2.3.4 ]')

            nid0 = nodes[0].intnid()

            # yield by nid
            nodes = await core.nodes('yield $foo', opts={'vars': {'foo': nid0}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))

            def genr():
                yield nid0

            async def agenr():
                yield nid0

            nodes = await core.nodes('yield $foo', opts={'vars': {'foo': genr()}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))

            nodes = await core.nodes('yield $foo', opts={'vars': {'foo': agenr()}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))

            nodes = await core.nodes('yield $foo', opts={'vars': {'foo': nodes[0]}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))

            nodes = await core.nodes('yield $foo', opts={'vars': {'foo': str(nodes[0].intnid())}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))

            nodes = await core.nodes('yield $foo', opts={'vars': {'foo': None}})
            self.len(0, nodes)

            # test that stormtypes nodes can be yielded
            self.len(1, await core.nodes('for $x in ${ [inet:ip=1.2.3.4] } { yield $x }'))

            # Some sad path tests
            with self.raises(s_exc.BadLiftValu):
                await core.nodes('yield $foo', opts={'vars': {'foo': 'asdf'}})

            # Nodes from other views do not lift
            view = await core.callStorm('return( $lib.view.get().iden )')
            fork = await core.callStorm('return( $lib.view.get().fork().iden )')

            q = '''
            $nodes = ()
            view.exec $view { inet:ip=1.2.3.4 $nodes.append($node) } |
            for $n in $nodes {
                yield $n
            }
            '''
            msgs = await core.stormlist(q, opts={'view': fork, 'vars': {'view': view}})
            self.stormIsInErr('Node is not from the current view.', msgs)

            q = '''
            $nodes = ()
            view.exec $view { for $x in ${ inet:ip=1.2.3.4 } { $nodes.append($x) } } |
            for $n in $nodes {
                yield $n
            }
            '''
            msgs = await core.stormlist(q, opts={'view': fork, 'vars': {'view': view}})
            self.stormIsInErr('Node is not from the current view.', msgs)

            q = 'view.exec $view { $x=${inet:ip=1.2.3.4} } | yield $x'
            msgs = await core.stormlist(q, opts={'view': fork, 'vars': {'view': view}})
            self.stormIsInErr('Node is not from the current view.', msgs)

            # Nodes lifted from another view and referred to by nid works
            q = '''
            $nodes = ()
            view.exec $view { inet:ip=1.2.3.4 $nodes.append($node) } |
            for $n in $nodes {
                yield $n.nid
            }
            '''
            nodes = await core.nodes(q, opts={'view': fork, 'vars': {'view': view}})
            self.len(1, nodes)

            q = '''
            $nodes = ()
            view.exec $view { for $x in ${ inet:ip=1.2.3.4 } { $nodes.append($x) } } |
            for $n in $nodes {
                yield $n.nid
            }
            '''
            nodes = await core.nodes(q, opts={'view': fork, 'vars': {'view': view}})
            self.len(1, nodes)

            q = 'view.exec $view { $x=${inet:ip=1.2.3.4} } | for $n in $x { yield $n.nid }'
            nodes = await core.nodes(q, opts={'view': fork, 'vars': {'view': view}})
            self.len(1, nodes)

    async def test_storm_viewexec(self):

        async with self.getTestCore() as core:

            view = await core.callStorm('return( $lib.view.get().iden )')
            fork = await core.callStorm('return( $lib.view.get().fork().iden )')

            q = '''view.exec $view {
                $lib.print(foo)
                $lib.warn(bar)
                $lib.fire(cool, some=event)
                $lib.csv.emit(item1, item2, item3)
                [ it:dev:str=nomsg ]
             }'''
            msgs = await core.stormlist(q, opts={'view': fork, 'vars': {'view': view}})
            self.stormIsInPrint('foo', msgs)
            self.stormIsInWarn('bar', msgs)
            self.len(1, [m for m in msgs if m[0] == 'storm:fire'])
            self.len(1, [m for m in msgs if m[0] == 'csv:row'])
            self.len(0, [m for m in msgs if m[0] == 'edits'])

            await core.addStormPkg({
                'name': 'testpkg',
                'version': '0.0.1',
                'modules': (
                    {'name': 'priv.exec',
                     'asroot:perms': [['power-ups', 'testpkg']],
                     'modconf': {'viewiden': fork},
                     'storm': '''
                        function asroot () {
                            view.exec $modconf.viewiden { $foo=bar } | return($foo)
                        }
                     '''},
                ),
            })

            visi = await core.auth.addUser('visi')
            asvisi = {'user': visi.iden}

            await core.stormlist('auth.user.addrule visi power-ups.testpkg')

            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return(woot)', opts={'user': visi.iden, 'view': fork})

            self.eq('bar', await core.callStorm('return($lib.import(priv.exec).asroot())', opts=asvisi))

    async def test_storm_argv_parser(self):

        pars = s_storm.Parser(prog='hehe')
        pars.add_argument('--hehe')
        self.none(await pars.parse_args(['--lol']))
        mesg = "Expected 0 positional arguments. Got 1: ['--lol']"
        self.eq(('BadArg', {'mesg': mesg}), (pars.exc.errname, pars.exc.errinfo))

        pars = s_storm.Parser(prog='hehe')
        pars.add_argument('hehe')
        opts = await pars.parse_args(['-h'])
        self.none(opts)
        self.notin("ERROR: The argument <hehe> is required.", pars.mesgs)
        self.isin('Usage: hehe [options] <hehe>', pars.mesgs)
        self.isin('Options:', pars.mesgs)
        self.isin('  --help                      : Display the command usage.', pars.mesgs)
        self.isin('Arguments:', pars.mesgs)
        self.isin('  <hehe>                      : No help available', pars.mesgs)
        self.none(pars.exc)

        pars = s_storm.Parser(prog='hehe')
        pars.add_argument('hehe')
        opts = await pars.parse_args(['newp', '-h'])
        self.none(opts)
        mesg = 'Extra arguments and flags are not supported with the help flag: hehe newp -h'
        self.eq(('BadArg', {'mesg': mesg}), (pars.exc.errname, pars.exc.errinfo))

        pars = s_storm.Parser()
        pars.add_argument('--no-foo', default=True, action='store_false')
        opts = await pars.parse_args(['--no-foo'])
        self.false(opts.no_foo)

        pars = s_storm.Parser()
        pars.add_argument('--no-foo', default=True, action='store_false')
        opts = await pars.parse_args([])
        self.true(opts.no_foo)

        pars = s_storm.Parser()
        pars.add_argument('--no-foo', default=True, action='store_false')
        pars.add_argument('--valu', default=8675309, type='int')
        pars.add_argument('--ques', nargs=2, type='int', default=(1, 2))
        await pars.parse_args(['-h'])
        self.isin('  --no-foo                    : No help available.', pars.mesgs)
        self.isin('  --valu <valu>               : No help available. (default: 8675309)', pars.mesgs)
        self.isin('  --ques <ques>               : No help available. (default: (1, 2))', pars.mesgs)

        pars = s_storm.Parser()
        pars.add_argument('--yada')
        self.none(await pars.parse_args(['--yada']))
        self.true(pars.exited)

        pars = s_storm.Parser()
        pars.add_argument('--yada', action='append')
        self.none(await pars.parse_args(['--yada']))
        self.true(pars.exited)

        pars = s_storm.Parser()
        pars.add_argument('--yada', nargs='?')
        opts = await pars.parse_args(['--yada'])
        self.none(opts.yada)

        pars = s_storm.Parser()
        pars.add_argument('--yada', nargs='+')
        self.none(await pars.parse_args(['--yada']))
        self.true(pars.exited)

        pars = s_storm.Parser()
        pars.add_argument('--yada', type='int')
        self.none(await pars.parse_args(['--yada', 'hehe']))
        self.true(pars.exited)

        # check help output formatting of optargs
        pars = s_storm.Parser()
        pars.add_argument('--star', nargs='*')
        pars.help()
        helptext = '\n'.join(pars.mesgs)
        self.isin('--star [<star> ...]', helptext)

        pars = s_storm.Parser()
        pars.add_argument('--plus', nargs='+')
        pars.help()
        helptext = '\n'.join(pars.mesgs)
        self.isin('--plus <plus> [<plus> ...]', helptext)

        pars = s_storm.Parser()
        pars.add_argument('--woot', nargs='+', default=[
            'The 1st Battalion, 26th Infantry Regiment "Blue Spaders" hosted Steve Rogers ',
            'for much of WWII. While initially using his sidearm,',
            'his Vibranium/steel alloy shield made by metallurgist Dr. Myron MacLain,',
            'quickly became his weapon of choice.'])
        pars.help()
        helptext = '\n'.join(pars.mesgs)
        self.isin('default:\n                                [', helptext)

        pars = s_storm.Parser()
        pars.add_argument('--ques', nargs='?')
        pars.help()
        helptext = '\n'.join(pars.mesgs)
        self.isin('--ques [ques]', helptext)

        # Check formatting for store_true / store_false optargs
        pars = s_storm.Parser()
        pars.add_argument('--ques', nargs=2, type='int')
        pars.add_argument('--beep', action='store_true', help='beep beep')
        pars.add_argument('--boop', action='store_false', help='boop boop')
        pars.help()
        helptext = '\n'.join(pars.mesgs)
        self.isin('--ques <ques>               : No help available', helptext)
        self.isin('--beep                      : beep beep', helptext)
        self.isin('--boop                      : boop boop', helptext)

        # bool typed args norm to True / False
        pars = s_storm.Parser()
        pars.add_argument('flag', type='bool')
        pars.add_argument('--ques', nargs='?', type='bool', default=True)
        pars.add_argument('--star', nargs='*', type='bool')
        pars.add_argument('--pair', nargs=2, type='bool')
        pars.add_argument('--unset', type='bool', default=False)
        pars.add_argument('--nodef', type='bool')

        for valu, expt in (('true', True), ('false', False), ('1', True), ('0', False),
                           ('yes', True), ('no', False), (True, True), (False, False), (1, True), (0, False)):
            opts = await pars.parse_args([valu, '--ques', valu, '--star', valu, valu, '--pair', valu, valu])
            self.true(opts.flag is expt)
            self.true(opts.ques is expt)
            self.true(all(v is expt for v in opts.star))
            self.true(all(v is expt for v in opts.pair))
            self.len(2, opts.star)
            self.len(2, opts.pair)
            self.true(opts.unset is False)

        opts = await pars.parse_args(['yes', '--ques'])
        self.true(opts.ques is True)

        opts = await pars.parse_args(['yes', '--unset', 'true', '--nodef', 'off'])
        self.true(opts.unset is True)
        self.true(opts.nodef is False)

        # test some nargs type intersections
        pars = s_storm.Parser()
        pars.add_argument('--ques', nargs='?', type='int')
        self.none(await pars.parse_args(['--ques', 'asdf']))
        self.eq("Invalid value for type (int): asdf", pars.exc.errinfo['mesg'])

        pars = s_storm.Parser()
        pars.add_argument('--ques', nargs='*', type='int')
        self.none(await pars.parse_args(['--ques', 'asdf']))
        self.eq("Invalid value for type (int): asdf", pars.exc.errinfo['mesg'])

        pars = s_storm.Parser()
        pars.add_argument('--ques', nargs='+', type='int')
        self.none(await pars.parse_args(['--ques', 'asdf']))
        self.eq("Invalid value for type (int): asdf", pars.exc.errinfo['mesg'])

        pars = s_storm.Parser()
        pars.add_argument('foo', type='int')
        self.none(await pars.parse_args(['asdf']))
        self.eq("Invalid value for type (int): asdf", pars.exc.errinfo['mesg'])

        # argument count mismatch
        pars = s_storm.Parser()
        pars.add_argument('--ques')
        self.none(await pars.parse_args(['--ques']))
        self.eq("An argument is required for --ques.", pars.exc.errinfo['mesg'])

        pars = s_storm.Parser()
        pars.add_argument('--ques', nargs=2)
        self.none(await pars.parse_args(['--ques', 'lolz']))
        self.eq("2 arguments are required for --ques.", pars.exc.errinfo['mesg'])

        pars = s_storm.Parser()
        pars.add_argument('--ques', nargs=2, type='int')
        self.none(await pars.parse_args(['--ques', 'lolz', 'hehe']))
        self.eq("Invalid value for type (int): lolz", pars.exc.errinfo['mesg'])

        # test time argtype
        ttyp = s_datamodel.getBaseModel().type('time')

        pars = s_storm.Parser()
        pars.add_argument('--yada', type='time')
        args = await pars.parse_args(['--yada', '20201021-1day'])
        self.nn(args)
        self.eq((await ttyp.norm('20201021-1day'))[0], args.yada)

        args = await pars.parse_args(['--yada', 1603229675444])
        self.nn(args)
        self.eq((await ttyp.norm(1603229675444))[0], args.yada)

        self.none(await pars.parse_args(['--yada', 'hehe']))
        self.true(pars.exited)
        self.eq("Invalid value for type (time): hehe", pars.exc.errinfo['mesg'])

        # test ival argtype
        ityp = s_datamodel.getBaseModel().type('ival')

        pars = s_storm.Parser()
        pars.add_argument('--yada', type='ival')
        args = await pars.parse_args(['--yada', '20201021-1day'])
        self.nn(args)
        self.eq((await ityp.norm('20201021-1day'))[0], args.yada)

        args = await pars.parse_args(['--yada', 1603229675444])
        self.nn(args)
        self.eq((await ityp.norm(1603229675444))[0], args.yada)

        args = await pars.parse_args(['--yada', ('20201021', '20201023')])
        self.nn(args)
        self.eq((await ityp.norm(('20201021', '20201023')))[0], args.yada)

        args = await pars.parse_args(['--yada', (1603229675444, '20201021')])
        self.nn(args)
        self.eq((await ityp.norm((1603229675444, '20201021')))[0], args.yada)

        self.none(await pars.parse_args(['--yada', 'hehe']))
        self.true(pars.exited)
        self.eq("Invalid value for type (ival): hehe", pars.exc.errinfo['mesg'])

        # check adding argument with invalid type
        with self.raises(s_exc.BadArg):
            pars = s_storm.Parser()
            pars.add_argument('--yada', type=int)

        # choices - bad setup
        pars = s_storm.Parser()
        with self.raises(s_exc.BadArg) as cm:
            pars.add_argument('--foo', action='store_true', choices=['newp'])
        self.eq('Argument choices are not supported when action is store_true or store_false', cm.exception.get('mesg'))

        # choices - basics
        pars = s_storm.Parser()
        pars.add_argument('foo', type='int', choices=[3, 1, 2], help='foohelp')
        pars.add_argument('--bar', choices=['baz', 'bam'], help='barhelp')
        pars.add_argument('--cam', action='append', choices=['cat', 'cool'], help='camhelp')

        opts = await pars.parse_args(['1', '--bar', 'bam', '--cam', 'cat', '--cam', 'cool'])
        self.eq(1, opts.foo)
        self.eq('bam', opts.bar)
        self.eq(['cat', 'cool'], opts.cam)

        opts = await pars.parse_args([32])
        self.none(opts)
        self.eq('Invalid choice for argument <foo> (choose from: 3, 1, 2): 32', pars.exc.errinfo['mesg'])

        opts = await pars.parse_args([2, '--bar', 'newp'])
        self.none(opts)
        self.eq('Invalid choice for argument --bar (choose from: baz, bam): newp', pars.exc.errinfo['mesg'])

        opts = await pars.parse_args([2, '--cam', 'cat', '--cam', 'newp'])
        self.none(opts)
        self.eq('Invalid choice for argument --cam (choose from: cat, cool): newp', pars.exc.errinfo['mesg'])

        pars.mesgs.clear()
        pars.help()
        self.eq('  --bar <bar>                 : barhelp (choices: baz, bam)', pars.mesgs[6])
        self.eq('  --cam <cam>                 : camhelp (choices: cat, cool)', pars.mesgs[7])
        self.eq('  <foo>                       : foohelp (choices: 3, 1, 2)', pars.mesgs[11])

        # choices - default does not have to be in choices
        pars = s_storm.Parser()
        pars.add_argument('--foo', default='def', choices=['faz'], help='foohelp')

        opts = await pars.parse_args([])
        self.eq('def', opts.foo)

        pars.help()
        self.eq('  --foo <foo>                 : foohelp (default: def, choices: faz)', pars.mesgs[-1])

        # choices - like defaults, choices are not normalized
        pars = s_storm.Parser()
        ttyp = s_datamodel.getBaseModel().type('time')
        pars.add_argument('foo', type='time', choices=['2022', (await ttyp.norm('2023'))[0]], help='foohelp')

        opts = await pars.parse_args(['2023'])
        self.eq((await ttyp.norm('2023'))[0], opts.foo)

        opts = await pars.parse_args(['2022'])
        self.none(opts)
        errmesg = pars.exc.errinfo['mesg']
        self.eq('Invalid choice for argument <foo> (choose from: 2022, 1672531200000000): 1640995200000000', errmesg)

        pars.help()
        self.eq('  <foo>                       : foohelp (choices: 2022, 1672531200000000)', pars.mesgs[-1])

        # choices - nargs
        pars = s_storm.Parser()
        pars.add_argument('foo', nargs='+', choices=['faz'])
        pars.add_argument('--bar', nargs='?', choices=['baz'])
        pars.add_argument('--cat', nargs=2, choices=['cam', 'cool'])

        opts = await pars.parse_args(['newp'])
        self.none(opts)
        self.eq('Invalid choice for argument <foo> (choose from: faz): newp', pars.exc.errinfo['mesg'])

        opts = await pars.parse_args(['faz', '--bar', 'newp'])
        self.none(opts)
        self.eq('Invalid choice for argument --bar (choose from: baz): newp', pars.exc.errinfo['mesg'])

        opts = await pars.parse_args(['faz', '--cat', 'newp', 'newp2'])
        self.none(opts)
        self.eq('Invalid choice for argument --cat (choose from: cam, cool): newp', pars.exc.errinfo['mesg'])

        opts = await pars.parse_args(['faz', '--cat', 'cam', 'cool'])
        self.nn(opts)

        pars = s_storm.Parser()
        pars.add_argument('--baz', nargs=3, help='''
             This is the top line, nothing special.
             This is my second line with sublines that should have some leading spaces:
                subline 1: this is a line which has three spaces.
                  subline 2: this is another line with five leading spaces.
               subline 3: yet another line with only two leading spaces.
              subline 4: this line has one space and is long which should wrap around because it exceeds the default display width.
             This is the final line with no leading spaces.''')
        pars.add_argument('--taz', type='bool', default=True, help='Taz option')
        pars.help()
        self.eq('  --baz <baz>                 : This is the top line, nothing special.', pars.mesgs[6])
        self.eq('                                This is my second line with sublines that should have some leading spaces:', pars.mesgs[7])
        self.eq('                                   subline 1: this is a line which has three spaces.', pars.mesgs[8])
        self.eq('                                     subline 2: this is another line with five leading spaces.', pars.mesgs[9])
        self.eq('                                  subline 3: yet another line with only two leading spaces.', pars.mesgs[10])
        self.eq('                                 subline 4: this line has one space and is long which should wrap around because it', pars.mesgs[11])
        self.eq('                                 exceeds the default display width.', pars.mesgs[12])
        self.eq('                                This is the final line with no leading spaces.', pars.mesgs[13])
        self.eq('  --taz <taz>                 : Taz option (default: True)', pars.mesgs[14])

    async def test_storm_cmd_help(self):

        async with self.getTestCore() as core:
            pdef = {
                'name': 'testpkg',
                'version': '0.0.1',
                'commands': (
                    {
                        'name': 'woot',
                        'cmdinputs': (
                            {'form': 'hehe:haha'},
                            {'form': 'hoho:lol', 'help': 'We know whats up'},
                            {'interface': 'meta:observable'},
                            {'interface': 'inet:service:object', 'help': 'Any service object'},
                        ),
                        'endpoints': (
                            {
                                'path': '/v1/test/one',
                                'desc': 'My multi-line endpoint description which spans multiple lines and has a second line. This is the second line of the description.'
                            },
                            {
                                'path': '/v1/test/two',
                                'url': 'https://vertex.link',
                                'desc': 'Single line endpoint description.'
                            },
                        ),
                        'perms': (
                            ['power-ups', 'testpkg', 'user'],
                            ['power-ups', 'testpkg', 'admin'],
                        ),
                    },
                ),
            }
            core.loadStormPkg(pdef)
            msgs = await core.stormlist('woot --help')
            helptext = '\n'.join([m[1].get('mesg') for m in msgs if m[0] == 'print'])

            self.isin('Usage: woot [options]', helptext)

            exp = textwrap.dedent('''\
                Endpoints:

                  (user-configured base URL)
                    /v1/test/one              : My multi-line endpoint description which spans multiple lines and has a second line.
                                                This is the second line of the description.

                  https://vertex.link
                    /v1/test/two              : Single line endpoint description.
            ''').rstrip()
            self.isin(exp, helptext)

            exp = textwrap.dedent('''\
                Inputs:

                  hehe:haha                   : hehe:haha nodes
                  hoho:lol                    : We know whats up
                  inet:service:object (interface): Any service object
                  meta:observable (interface) : Nodes which implement the meta:observable interface.
            ''').rstrip()
            self.isin(exp, helptext)

    async def test_storm_help_cmd(self):

        async with self.getTestCore() as core:

            await core.nodes('[test:str=foo]')

            msgs = await core.stormlist('.created | limit 1 | help')
            self.printed(msgs, 'package: synapse')
            self.stormIsInPrint('help', msgs)
            self.stormIsInPrint('List available information about Storm and brief descriptions of different items.',
                                msgs)
            self.len(1, [n for n in msgs if n[0] == 'node'])

            msgs = await core.stormlist('help')
            self.printed(msgs, 'package: synapse')
            self.stormIsInPrint('help', msgs)
            self.stormIsInPrint('List available information about Storm and brief descriptions of different items.',
                                msgs)

            msgs = await core.stormlist('help view')
            self.stormIsInPrint('Storm api for a View instance', msgs)
            self.stormIsInPrint('view.merge', msgs)
            self.stormNotInPrint('tee', msgs)

            msgs = await core.stormlist('help newp')
            self.stormIsInPrint('No commands found matching "newp"', msgs)
            self.stormNotInPrint('uniq', msgs)

            otherpkg = {
                'name': 'foosball',
                'version': '0.0.1',
                'dependencies': {'synapse': {'version': '>=3.0.0,<4.0.0'}},
                'commands': ({
                                 'name': 'testcmd',
                                 'desc': 'test command',
                                 'storm': '[ inet:ip=1.2.3.4 ]',
                             },),
                'modules': (
                    {
                        'name': 'foosmod',
                        'storm': '''
                                function f(a) {return ($a)}
                                ''',
                    },
                ),

            }
            self.none(await core.addStormPkg(otherpkg))

            msgs = await core.stormlist('help')
            self.printed(msgs, 'package: foosball')
            self.stormIsInPrint('testcmd', msgs)
            self.stormIsInPrint(': test command', msgs)

            msgs = await core.stormlist('help testcmd')
            self.stormIsInPrint('testcmd', msgs)
            self.stormNotInPrint('view.merge', msgs)

            # help $node shows node type docs including all attribute descriptions
            msgs = await core.stormlist('[test:str=uniq] | help $node')
            self.stormIsInPrint('Get the value of the primary property of the Node.', msgs)

            # help $node.value evaluates the gtor → returns "uniq" → matches "uniq" command
            msgs = await core.stormlist('[test:str=uniq] | help $node.value')
            self.stormNotInPrint('Get the value of the primary property of the Node.', msgs)
            self.stormIsInPrint('uniq: Filter nodes by their uniq iden values.', msgs)

            msgs = await core.stormlist('[ test:str=uniq ] | help $node.props')
            self.stormIsInPrint('A Storm Primitive representing the properties on a Node.', msgs)

            msgs = await core.stormlist('[ test:str=uniq ] | help $node')
            self.stormIsInPrint('Implements the Storm api for a node instance.', msgs)

            msgs = await core.stormlist('[ test:str=uniq ] | help $path')
            self.stormIsInPrint('Implements the Storm API for the Path object.', msgs)

            # $lib helps
            msgs = await core.stormlist('help $lib')
            self.stormIsInPrint('$lib.auth                     : A Storm Library for interacting with Auth in the '
                                'Cortex.',
                                msgs)
            self.stormIsInPrint('$lib.import(name, debug=(false), reqvers=(null))\nImport a Storm module.',
                                msgs)
            self.stormIsInPrint('$lib.debug\nTrue if the current runtime has debugging enabled.', msgs)
            self.stormNotInPrint('Examples', msgs)

            msgs = await core.stormlist('help -v $lib')

            self.stormIsInPrint('## $lib.import(name, debug=(false), reqvers=(null))\n'
                                '\n'
                                'Import a Storm module.', msgs)

            msgs = await core.stormlist('help $lib.macro')
            self.stormIsInPrint('$lib.macro.del(name)\nDelete a Storm Macro by name from the Cortex.', msgs)

            msgs = await core.stormlist('help list')
            self.stormIsInPrint('# list\n\nImplements the Storm API for a List instance.', msgs)
            self.stormIsInPrint('append(valu)\nAppend a value to the list.', msgs)
            self.stormIsInPrint('auth.user.list : List all users.', msgs, whitespace=False)

            # email stor / gettr has a multi value return type
            msgs = await core.stormlist('help -v auth:user')
            self.stormIsInPrint('Implements the Storm API for a User.', msgs)
            self.stormIsInPrint("A user's email. This can also be used to set the user's email.", msgs)
            self.stormIsInPrint('The return type may be one of the following: `str`, `null`.', msgs)

            msgs = await core.stormlist('help $lib.regex')
            self.stormIsInPrint('The following references are available:\n\n'
                                '$lib.regex.flags.i\n'
                                'Regex flag to indicate that case insensitive matches are allowed.\n\n'
                                '$lib.regex.flags.m\n'
                                'Regex flag to indicate that multiline matches are allowed.', msgs)

            msgs = await core.stormlist('help $lib.inet.http.get')
            self.stormIsInPrint('$lib.inet.http.get(url, headers=(null)', msgs)
            self.stormIsInPrint('Get the contents of a given URL.', msgs)

            msgs = await core.stormlist('$str=hehe help $str.split')
            self.stormIsInPrint('Split the string into multiple parts based on a separator.', msgs)

            msgs = await core.stormlist('help $lib.lift.byNodeData')
            self.stormIsInPrint('Lift nodes which have a given nodedata name set on them.', msgs)

            msgs = await core.stormlist('help --verbose $lib.lift.byNodeData')
            self.stormIsInPrint('Lift nodes which have a given nodedata name set on them.\n\n'
                                '**Args:**\n\n'
                                '- `name` (`str`): The name of the nodedata key to lift by.', msgs)

            # a bound method on a pure-Storm library (backed by a runtime
            # module rather than a Python class) routes through
            # _handleStormLibMethod rather than _handleBoundMethod.
            msgs = await core.stormlist('help $lib.infosec.mitre.attack.flow.ingest')
            self.stormIsInPrint('$lib.infosec.mitre.attack.flow.ingest(flow)\n'
                                'Ingest a MITRE ATT&CK Flow diagram in JSON format.', msgs)

            orig = s_stormtypes.registry.getLibDocs
            def forcedep(cls):
                libsinfo = orig(cls)
                for info in libsinfo:
                    info['deprecated'] = {'eolvers': 'v999.0.0'}
                return libsinfo

            with mock.patch('synapse.lib.stormtypes.registry.getLibDocs', forcedep):
                msgs = await core.stormlist('help --verbose $lib.len')
                self.stormIsInPrint('> [!WARNING]', msgs)
                self.stormIsInPrint('`$lib.len` has been deprecated and will be removed in version v999.0.0', msgs)

            msgs = await core.stormlist('help $lib.inet')
            self.stormIsInPrint('The following libraries are available:\n\n'
                                '$lib.inet.http                : A Storm Library exposing an HTTP client API.\n'
                                '$lib.inet.http.oauth.v1       : A Storm library to handle OAuth v1 authentication.\n'
                                '$lib.inet.http.oauth.v2       : A Storm library for managing OAuth V2 clients.\n',
                                msgs)
            self.stormNotInPrint('$lib.inet.http.get(', msgs)

            msgs = await core.stormlist('help $lib.regex.flags')
            err = 'Item must be a Storm type name, a Storm library, or a Storm command name to search for. Got dict'
            self.stormIsInErr(err, msgs)

            url = core.getLocalUrl()
            msgs = await core.stormlist('$prox=$lib.telepath.open($url) help $prox.getCellInfo',
                                        opts={'vars': {'url': url}})
            self.stormIsInPrint('Implements the call methods for the telepath:proxy.', msgs)

            msgs = await core.stormlist('$prox=$lib.telepath.open($url) help $prox.storm',
                                        opts={'vars': {'url': url}})
            self.stormIsInPrint('Implements the generator methods for the telepath:proxy.', msgs)

            msgs = await core.stormlist('function f(){} help $f')
            self.stormIsInErr('help does not currently support runtime defined functions.', msgs)

            msgs = await core.stormlist('$mod=$lib.import(foosmod) help $mod')
            self.stormIsInErr('Help does not currently support imported Storm modules.', msgs)

            msgs = await core.stormlist('$mod=$lib.import(foosmod) help $mod.f')
            self.stormIsInErr('help does not currently support runtime defined functions.', msgs)

    async def test_storm_cmd_deprecations(self):

        async with self.getTestCore() as core:

            deprpkg = {
                'name': 'testdepr',
                'version': '0.0.1',
                'dependencies': {'synapse': {'version': '>=2.8.0,<4.0.0'}},
                'commands': (
                    {
                        'name': 'deprmesg',
                        'desc': 'deprecated command',
                        'deprecated': {'eolvers': 'v4.0.0', 'mesg': 'Please use something else.'},
                        'storm': '[ inet:ip=1.2.3.4 ]',
                    },
                    {
                        'name': 'deprnomesg',
                        'desc': 'deprecated command',
                        'deprecated': {'eoldate': '2099-01-01'},
                        'storm': '[ inet:ip=1.2.3.4 ]',
                    },
                    {
                        'name': 'deprargs',
                        'desc': 'deprecated command',
                        'storm': '[ inet:ip=1.2.3.4 ]',
                        'cmdargs': (
                            ('--start-time', {
                                'type': 'time',
                                'deprecated': {'eolvers': 'v4.0.0', 'mesg': 'Use --period instead.'},
                            }),
                            ('--end-time', {
                                'type': 'time',
                                'deprecated': {'eolvers': 'v4.0.0'},
                            }),
                            ('--period', {
                                'type': 'time',
                            }),
                        ),
                    },
                ),
            }

            self.none(await core.addStormPkg(deprpkg))

            # Deprecation message shows up in command help
            deprmesg = '"deprmesg" is deprecated: Please use something else.'
            msgs = await core.stormlist('deprmesg -h')
            self.stormIsInPrint(f'Deprecated: {deprmesg}', msgs)
            self.stormHasNoWarnErr(msgs)

            # Deprecation message shows up in command execution as warning
            msgs = await core.stormlist('deprmesg')
            self.stormIsInWarn(deprmesg, msgs)

            # Deprecation message shows up in command help (with no message specified)
            deprmesg = '"deprnomesg" is deprecated and will be removed on 2099-01-01.'
            msgs = await core.stormlist('deprnomesg -h')
            self.stormIsInPrint(f'Deprecated: {deprmesg}', msgs)
            self.stormHasNoWarnErr(msgs)

            # Deprecation message shows up in command execution as warning (with no message specified)
            msgs = await core.stormlist('deprnomesg')
            self.stormIsInWarn(deprmesg, msgs)

            # Deprecation message shows up in help for command args
            msgs = await core.stormlist('deprargs -h')
            self.stormIsInPrint('  Deprecated: "--start-time" is deprecated: Use --period instead.', msgs)
            self.stormIsInPrint('  Deprecated: "--end-time" is deprecated and will be removed in v4.0.0.', msgs)
            self.stormHasNoWarnErr(msgs)

            # Deprecation message doesn't show up in command execution when not using deprecated args
            msgs = await core.stormlist('deprargs')
            self.stormHasNoWarnErr(msgs)

            # Deprecation message shows up in command execution as warning
            msgs = await core.stormlist('deprargs --start-time now')
            self.stormIsInWarn('"--start-time" is deprecated: Use --period instead.', msgs)
            self.stormNotInWarn('"--end-time" is deprecated and will be removed in v4.0.0.', msgs)

            msgs = await core.stormlist('deprargs --end-time now')
            self.stormNotInWarn('"--start-time" is deprecated: Use --period instead.', msgs)
            self.stormIsInWarn('"--end-time" is deprecated and will be removed in v4.0.0.', msgs)

            msgs = await core.stormlist('deprargs --start-time now --end-time now')
            self.stormIsInWarn('"--start-time" is deprecated: Use --period instead.', msgs)
            self.stormIsInWarn('"--end-time" is deprecated and will be removed in v4.0.0.', msgs)

            # Deprecation message only appears once per runtime
            msgs = await core.stormlist('[ inet:ip=10.0.0.0/28 ] | deprmesg')
            self.stormIsInWarn('"deprmesg" is deprecated: Please use something else.', msgs)
            self.len(1, [m for m in msgs if m[0] == 'warn'])

            msgs = await core.stormlist('[ inet:ip=10.0.0.0/28 ] | deprargs --start-time now --end-time now')
            self.stormIsInWarn('"--start-time" is deprecated: Use --period instead.', msgs)
            self.stormIsInWarn('"--end-time" is deprecated and will be removed in v4.0.0.', msgs)
            self.len(2, [m for m in msgs if m[0] == 'warn'])

    async def test_storm_cmd_cmdconf(self):
        pkgdef = {
            'name': 'testpkg',
            'version': '1.0.0',
            'commands': [
                {
                    'name': 'getcmdconf',
                    'cmdconf': {
                        'valu': 0,
                        'sub': {
                            'valu': 0,
                        },
                    },
                    'storm': '''
                        $lib.print(`VALU: {$cmdconf.valu}.`)
                        $lib.print(`SUBVALU: {$cmdconf.sub.valu}.`)
                        $cmdconf.valu = ($cmdconf.valu + 1)
                        $cmdconf.sub.valu = ($cmdconf.sub.valu + 1)
                    ''',
                },
            ],
        }

        async with self.getTestCore() as core:
            await core.addStormPkg(pkgdef)

            msgs = await core.stormlist('getcmdconf')
            self.stormHasNoWarnErr(msgs)
            self.stormIsInPrint('VALU: 0.', msgs)
            self.stormIsInPrint('SUBVALU: 0.', msgs)

            msgs = await core.stormlist('getcmdconf | getcmdconf')
            self.stormHasNoWarnErr(msgs)
            msgs = [k for k in msgs if k[0] == 'print']
            self.len(4, msgs)
            self.sorteq(
                ['VALU: 0.', 'VALU: 0.', 'SUBVALU: 0.', 'SUBVALU: 0.'],
                [msg[1].get('mesg') for msg in msgs]
            )

            msgs = await core.stormlist('for $i in $lib.range(16) {[test:int=$i]} | getcmdconf')
            self.stormHasNoWarnErr(msgs)

            self.stormIsInPrint('VALU: 0.', msgs)
            self.stormIsInPrint('VALU: 1.', msgs)
            self.stormIsInPrint('VALU: 15.', msgs)
            self.stormNotInPrint('VALU: 16.', msgs)

            self.stormIsInPrint('SUBVALU: 0.', msgs)
            self.stormIsInPrint('SUBVALU: 1.', msgs)
            self.stormIsInPrint('SUBVALU: 15.', msgs)
            self.stormNotInPrint('SUBVALU: 16.', msgs)

            msgs = await core.stormlist('getcmdconf')
            self.stormHasNoWarnErr(msgs)
            self.stormIsInPrint('VALU: 0.', msgs)
            self.stormIsInPrint('SUBVALU: 0.', msgs)

    async def test_liftby_edge(self):
        async with self.getTestCore() as core:

            await core.nodes('[ test:str=test1 +(refs)> { [test:int=7] } ]')
            await core.nodes('[ test:str=test1 +(refs)> { [test:int=8] } ]')
            await core.nodes('[ test:str=test2 +(refs)> { [test:int=8] } ]')

            nodes = await core.nodes('lift.byverb refs')
            self.eq(sorted([n.ndef[1] for n in nodes]), ['test1', 'test2'])

            nodes = await core.nodes('lift.byverb --n2 refs ')
            self.eq(sorted([n.ndef[1] for n in nodes]), [7, 8])

            nodes = await core.nodes('lift.byverb $v', {'vars': {'v': 'refs'}})
            self.eq(sorted([n.ndef[1] for n in nodes]), ['test1', 'test2'])

            q = '[(test:str=refs) (test:str=foo)] $v=$node.value | lift.byverb $v'
            msgs = await core.stormlist(q, opts={'node:opts': {'links': True}})
            nodes = [n[1] for n in msgs if n[0] == 'node']
            self.len(4, nodes)
            self.eq({n[0][1] for n in nodes},
                    {'test1', 'test2', 'refs', 'foo'})
            links = nodes[1][1]['links']
            self.len(1, links)
            self.eq({'type': 'runtime'}, links[0][1])

            links = nodes[2][1]['links']
            self.len(1, links)
            self.eq({'type': 'runtime'}, links[0][1])

    async def test_storm_derefprops(self):
        async with self.getTestCore() as core:
            await core.addTagProp('_score', ('int', {}), {})

            mesg = "Expected value of type 'str', got '"

            # editnodeadd
            msgs = await core.stormlist('$form = inet:fqdn [ *$form=foobar.com ]')
            self.stormHasNoWarnErr(msgs)

            invals = [10, None, False, [], {}]

            for inval in invals:
                opts = {'vars': {'form': inval}}
                with self.raises(s_exc.StormRuntimeError) as exc:
                    await core.nodes('[ *$form=valu ]', opts=opts)
                self.true(exc.exception.get('mesg').startswith(mesg))

            # liftprop
            msgs = await core.stormlist('$form = inet:fqdn *$form')
            self.stormHasNoWarnErr(msgs)

            for inval in invals:
                opts = {'vars': {'form': inval}}
                with self.raises(s_exc.StormRuntimeError) as exc:
                    await core.nodes('*$form', opts=opts)
                self.true(exc.exception.get('mesg').startswith(mesg))

            # liftpropby
            msgs = await core.stormlist('$form = inet:fqdn *$form=foobar.com')
            self.stormHasNoWarnErr(msgs)

            for inval in invals:
                opts = {'vars': {'form': inval}}
                with self.raises(s_exc.StormRuntimeError) as exc:
                    await core.nodes('*$form=newp', opts=opts)
                self.true(exc.exception.get('mesg').startswith(mesg))

            # liftformtag
            msgs = await core.stormlist('$form = inet:fqdn *$form#foo')
            self.stormHasNoWarnErr(msgs)

            for inval in invals:
                opts = {'vars': {'form': inval}}
                with self.raises(s_exc.StormRuntimeError) as exc:
                    await core.nodes('*$form#newp', opts=opts)
                self.true(exc.exception.get('mesg').startswith(mesg))

            # formtagprop
            msgs = await core.stormlist('$form = inet:fqdn *$form#foo:_score')
            self.stormHasNoWarnErr(msgs)

            for inval in invals:
                opts = {'vars': {'form': inval}}
                with self.raises(s_exc.StormRuntimeError) as exc:
                    await core.nodes('*$form#newp:_score', opts=opts)
                self.true(exc.exception.get('mesg').startswith(mesg))

            # Check Storm Str types
            name = s_stormtypes.Str('inet:fqdn')
            msgs = await core.stormlist('*$form', opts={'vars': {'form': name}})
            self.stormHasNoWarnErr(msgs)

    async def test_storm_nested_root(self):
        async with self.getTestCore() as core:
            self.eq(20, await core.callStorm('''
            $foo = (100)
            function x() {
                function y() {
                    function z() {
                        $foo = (20)
                        return()
                    }
                    $z()
                    return()
                }
                $y()
                return()
            }
            $x()
            return ($foo)
            '''))

    async def test_edges_del(self):
        async with self.getTestCore() as core:
            view = await core.callStorm('return ($lib.view.get().fork().iden)')
            opts = {'view': view}

            await core.nodes('[test:int=8191 test:int=127]')
            await core.stormlist('test:int=127 | [ <(refs)+ { test:int=8191 } ]', opts=opts)

            # Delete the N1 out from under the fork
            msgs = await core.stormlist('test:int=8191 | delnode')
            self.stormHasNoWarnErr(msgs)

            msgs = await core.stormlist('test:int=127 | edges.del * --n2', opts=opts)
            self.stormHasNoWarnErr(msgs)

        async with self.getTestCore() as core:

            opts = {'vars': {'verbs': ('_seen',)}}
            await core.nodes('for $verb in $verbs { $lib.model.ext.addEdge(*, $verb, *, ({})) }', opts=opts)

            await core.nodes('[ test:str=test1 +(refs)> { [test:int=7 test:int=8] } ]')
            await core.nodes('[ test:str=test1 +(_seen)> { [test:int=7 test:int=8] } ]')

            self.len(4, await core.nodes('test:str=test1 -(*)> *'))

            await core.nodes('test:str=test1 | edges.del refs')
            self.len(0, await core.nodes('test:str=test1 -(refs)> *'))
            self.len(2, await core.nodes('test:str=test1 -(_seen)> *'))

            await core.nodes('test:str=test1 [ +(refs)> { [test:int=7 test:int=8] } ]')

            self.len(4, await core.nodes('test:str=test1 -(*)> *'))

            await core.nodes('test:str=test1 | edges.del *')
            self.len(0, await core.nodes('test:str=test1 -(*)> *'))

            # Test --n2
            await core.nodes('test:str=test1 [ <(refs)+ { [test:int=7 test:int=8] } ]')
            await core.nodes('test:str=test1 [ <(_seen)+ { [test:int=7 test:int=8] } ]')

            self.len(4, await core.nodes('test:str=test1 <(*)- *'))

            await core.nodes('test:str=test1 | edges.del refs --n2')
            self.len(0, await core.nodes('test:str=test1 <(refs)- *'))
            self.len(2, await core.nodes('test:str=test1 <(_seen)- *'))

            await core.nodes('test:str=test1 [ <(refs)+ { [test:int=7 test:int=8] } ]')

            self.len(4, await core.nodes('test:str=test1 <(*)- *'))

            await core.nodes('test:str=test1 | edges.del * --n2')
            self.len(0, await core.nodes('test:str=test1 <(*)- *'))

            # Test non-runtsafe usage
            await core.nodes('[ test:str=refs +(refs)> { [test:int=7 test:int=8] } ]')
            await core.nodes('[ test:str=_seen +(_seen)> { [test:int=7 test:int=8] } ]')

            self.len(2, await core.nodes('test:str=refs -(refs)> *'))
            self.len(2, await core.nodes('test:str=_seen -(_seen)> *'))

            await core.nodes('test:str=refs test:str=_seen $v=$node.value | edges.del $v')

            self.len(0, await core.nodes('test:str=refs -(refs)> *'))
            self.len(0, await core.nodes('test:str=_seen -(_seen)> *'))

            await core.nodes('test:str=refs [ <(refs)+ { [test:int=7 test:int=8] } ]')
            await core.nodes('test:str=_seen [ <(_seen)+ { [test:int=7 test:int=8] } ]')

            self.len(2, await core.nodes('test:str=refs <(refs)- *'))
            self.len(2, await core.nodes('test:str=_seen <(_seen)- *'))

            await core.nodes('test:str=refs test:str=_seen $v=$node.value | edges.del $v --n2')

            self.len(0, await core.nodes('test:str=refs <(refs)- *'))
            self.len(0, await core.nodes('test:str=_seen <(_seen)- *'))

            await core.nodes('test:str=refs [ <(refs)+ { [test:int=7 test:int=8] } ]')
            await core.nodes('[ test:str=* <(_seen)+ { [test:int=7 test:int=8] } ]')

            self.len(2, await core.nodes('test:str=refs <(refs)- *'))
            self.len(2, await core.nodes('test:str=* <(_seen)- *'))

            await core.nodes('test:str=refs test:str=* $v=$node.value | edges.del $v --n2')

            self.len(0, await core.nodes('test:str=refs <(refs)- *'))
            self.len(0, await core.nodes('test:str=* <(_seen)- *'))

            # Test perms
            visi = await core.auth.addUser('visi')
            await visi.setPasswd('secret')

            await core.nodes('test:str=test1 [ +(refs)> { test:int=7 } ]')
            self.len(1, await core.nodes('test:str=test1 -(refs)> *'))

            async with core.getLocalProxy(user='visi') as asvisi:
                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm('test:str=test1 | edges.del refs')

                await visi.addRule((True, ('node', 'edge', 'del', 'refs')))

                await asvisi.callStorm('test:str=test1 | edges.del refs')
                self.len(0, await core.nodes('test:str=test1 -(refs)> *'))

                await core.nodes('test:str=test1 [ +(refs)> { test:int=7 } ]')
                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm('test:str=test1 | edges.del *')

                await visi.addRule((True, ('node', 'edge', 'del')))

                await asvisi.callStorm('test:str=test1 | edges.del *')
                self.len(0, await core.nodes('test:str=test1 -(refs)> *'))

    async def test_storm_pushpull(self):

        with self.getTestDir() as dirn:

            async with self.getTestCore(dirn=dirn) as core:

                visi = await core.auth.addUser('visi')
                await visi.setPasswd('secret')

                await core.auth.rootuser.setPasswd('secret')
                host, port = await core.dmon.listen('tcp://127.0.0.1:0/')

                # setup a trigger so we know when the nodes move...
                view0, layr0 = await core.callStorm('$view = $lib.view.get().fork() return(($view.iden, $view.layers.0.iden))')
                view1, layr1 = await core.callStorm('$view = $lib.view.get().fork() return(($view.iden, $view.layers.0.iden))')
                view2, layr2 = await core.callStorm('$view = $lib.view.get().fork() return(($view.iden, $view.layers.0.iden))')
                view3, layr3 = await core.callStorm('$view = $lib.view.get().fork() return(($view.iden, $view.layers.0.iden))')
                view4, layr4 = await core.callStorm('$view = $lib.view.get().fork() return(($view.iden, $view.layers.0.iden))')

                opts = {'vars': {
                    'view0': view0,
                    'view1': view1,
                    'view2': view2,
                    'view3': view3,
                    'view4': view4,
                    'layr0': layr0,
                    'layr1': layr1,
                    'layr2': layr2,
                    'layr3': layr3,
                    'layr4': layr4,
                }}

                # visi can read these layers (so $lib.layer.get resolves them) but
                # lacks push/pull perms, so the calls below still raise AuthDeny.
                await visi.addRule((True, ('view', 'read')), gateiden=view0)
                await visi.addRule((True, ('view', 'read')), gateiden=view2)

                # lets get some auth denies...
                async with core.getLocalProxy(user='visi') as asvisi:

                    with self.raises(s_exc.AuthDeny):
                        await asvisi.callStorm('$lib.layer.get($layr0).addPush(hehe)', opts=opts)
                    with self.raises(s_exc.AuthDeny):
                        await asvisi.callStorm('$lib.layer.get($layr0).delPush(hehe)', opts=opts)
                    with self.raises(s_exc.AuthDeny):
                        await asvisi.callStorm('$lib.layer.get($layr2).addPull(hehe)', opts=opts)
                    with self.raises(s_exc.AuthDeny):
                        await asvisi.callStorm('$lib.layer.get($layr2).delPull(hehe)', opts=opts)
                    with self.raises(s_exc.AuthDeny):
                        await asvisi.callStorm('$lib.layer.get($layr2).addPull(hehe)', opts=opts)
                    with self.raises(s_exc.AuthDeny):
                        await asvisi.callStorm('$lib.layer.get($layr2).delPull(hehe)', opts=opts)

                actv = len(core.activecoros)
                # view0 -push-> view1 <-pull- view2
                await core.callStorm(f'$lib.layer.get($layr0).addPush("tcp://root:secret@127.0.0.1:{port}/*/layer/{layr1}")', opts=opts)
                await core.callStorm(f'$lib.layer.get($layr2).addPull("tcp://root:secret@127.0.0.1:{port}/*/layer/{layr1}")', opts=opts)

                purl = await core.callStorm('for ($iden, $pdef) in $lib.layer.get($layr2).get(pulls) { return($pdef.url) }', opts=opts)
                self.true(purl.startswith('tcp://root:****@127.0.0.1'))
                purl = await core.callStorm('for ($iden, $pdef) in $lib.layer.get($layr0).get(pushs) { return($pdef.url) }', opts=opts)
                self.true(purl.startswith('tcp://root:****@127.0.0.1'))

                msgs = await core.stormlist('layer.push.list $layr0', opts=opts)
                self.stormIsInPrint('tcp://root:****@127.0.0.1', msgs)

                msgs = await core.stormlist('layer.pull.list $layr2', opts=opts)
                self.stormIsInPrint('tcp://root:****@127.0.0.1', msgs)

                self.eq(2, len(core.activecoros) - actv)
                tasks = await core.callStorm('$tasks = () for $t in $lib.task.list() { $tasks.append($t) } return($tasks)')
                self.len(1, [t for t in tasks if t.get('name').startswith('layer pull:')])
                self.len(1, [t for t in tasks if t.get('name').startswith('layer push:')])

                offs = await core.getNexsIndx()

                await core.nodes('[ entity:contact=* ]', opts={'view': view0})
                await core.nodes('[ entity:contact=* ]', opts={'view': view0})
                await core.nodes('[ entity:contact=* ]', opts={'view': view0})
                await core.waitNexsOffs(offs + 14, timeout=3)

                self.len(3, await core.nodes('entity:contact', opts={'view': view1}))
                self.len(3, await core.nodes('entity:contact', opts={'view': view2}))

                # Check offset reporting
                q = '$layer=$lib.layer.get($layr0) return ($layer)'
                layrinfo = await core.callStorm(q, opts=opts)
                pushs = layrinfo.get('pushs')
                self.len(1, pushs)
                pdef = list(pushs.values())[0]
                eoffs = pdef.get('offs', 0)
                self.lt(10, eoffs)

                # check offset reporting from list()
                msgs = await core.stormlist('layer.push.list $layr0', opts=opts)
                self.stormIsInPrint(f'{eoffs}', msgs)

                # Pull from layr0 using a custom offset (skip first node)
                strt = offs + 2
                q = f'return($lib.layer.get($layr0).addPush("tcp://root:secret@127.0.0.1:{port}/*/layer/{layr4}", offs={strt}).iden)'
                push4 = await core.callStorm(q, opts=opts)
                await core.waitNexsOffs(offs + 19, timeout=3)
                self.len(2, await core.nodes('entity:contact', opts={'view': view4}))

                # Clean up
                self.none(await core.callStorm(f'$lib.layer.get($layr0).delPush({push4})', opts=opts))
                self.len(1, core.getLayer(layr0).layrinfo['pushs'])

                q = '$layer=$lib.layer.get($layr2) return ($layer)'
                layrinfo = await core.callStorm(q, opts=opts)
                pulls = layrinfo.get('pulls')
                self.len(1, pulls)
                pdef = list(pulls.values())[0]
                self.lt(10, pdef.get('offs', 0))

                async def waitPushOffs(iden, offs):
                    '''Wait for a push/pull config to sync through the given offset.'''
                    while core.layeroffs.get(iden, -1) < offs:
                        await asyncio.sleep(0)

                # disable the push and pull configs
                pushs = core.getLayer(layr0).layrinfo['pushs']
                pushiden = [p['iden'] for p in pushs.values() if p['url'].endswith(layr1)][0]
                pulliden = list(core.getLayer(layr2).layrinfo['pulls'].keys())[0]

                pushoffs = core.layeroffs.get(pushiden)
                pulloffs = core.layeroffs.get(pulliden)
                self.nn(pushoffs)
                self.nn(pulloffs)

                pushtask = core.activecoros[pushiden].get('task')
                pulltask = core.activecoros[pulliden].get('task')

                self.none(await core.modLayrPush(layr0, pushiden, {'enabled': False}))
                self.none(await core.modLayrPull(layr2, pulliden, {'enabled': False}))

                self.true(pushtask.done())
                self.true(pulltask.done())
                self.notin(pushiden, core.activecoros)
                self.notin(pulliden, core.activecoros)

                async def waitNoTask(name):
                    '''Wait for the boss to drop the named task.'''
                    while [t for t in core.boss.ps() if t.name == name]:
                        await asyncio.sleep(0)

                pushname = f'layer push: {layr0} {pushiden}'
                pullname = f'layer pull: {layr2} {pulliden}'
                await asyncio.wait_for(waitNoTask(pushname), timeout=5)
                await asyncio.wait_for(waitNoTask(pullname), timeout=5)

                tasks = await core.callStorm('$tasks = () for $t in $lib.task.list() { $tasks.append($t) } return($tasks)')
                names = [t.get('name') for t in tasks]
                self.notin(pushname, names)
                self.notin(pullname, names)

                ldef = await core.getLayerDef(layr0)
                self.false(ldef['pushs'][pushiden]['enabled'])
                self.false(core.layerdefs.get(layr0)['pushs'][pushiden]['enabled'])

                ldef = await core.getLayerDef(layr2)
                self.false(ldef['pulls'][pulliden]['enabled'])
                self.false(core.layerdefs.get(layr2)['pulls'][pulliden]['enabled'])

                # setting the unchanged value is a no-op
                actv = len(core.activecoros)
                self.none(await core.modLayrPush(layr0, pushiden, {'enabled': False}))
                self.none(await core.modLayrPull(layr2, pulliden, {'enabled': False}))
                self.eq(actv, len(core.activecoros))
                self.notin(pushiden, core.activecoros)
                self.notin(pulliden, core.activecoros)

                # edits made while disabled are not synced and the offsets are retained
                await core.nodes('[ entity:contact=* ]', opts={'view': view0})
                editoffs = core.getLayer(layr0).getEditIndx()

                await asyncio.sleep(0)
                self.len(3, await core.nodes('entity:contact', opts={'view': view1}))
                self.len(3, await core.nodes('entity:contact', opts={'view': view2}))
                self.eq(pushoffs, core.layeroffs.get(pushiden))
                self.eq(pulloffs, core.layeroffs.get(pulliden))

                # re-enabling resumes from the retained offsets
                self.none(await core.modLayrPush(layr0, pushiden, {'enabled': True}))
                self.isin(pushiden, core.activecoros)
                self.true(core.getLayer(layr0).layrinfo['pushs'][pushiden]['enabled'])

                await asyncio.wait_for(waitPushOffs(pushiden, editoffs), timeout=5)
                self.len(4, await core.nodes('entity:contact', opts={'view': view1}))
                self.len(3, await core.nodes('entity:contact', opts={'view': view2}))

                self.none(await core.modLayrPull(layr2, pulliden, {'enabled': True}))
                self.isin(pulliden, core.activecoros)
                self.true(core.getLayer(layr2).layrinfo['pulls'][pulliden]['enabled'])

                await asyncio.wait_for(waitPushOffs(pulliden, core.getLayer(layr1).getEditIndx()), timeout=5)
                self.len(4, await core.nodes('entity:contact', opts={'view': view2}))

                tasks = await core.callStorm('$tasks = () for $t in $lib.task.list() { $tasks.append($t) } return($tasks)')
                names = [t.get('name') for t in tasks]
                self.isin(pushname, names)
                self.isin(pullname, names)

                with self.raises(s_exc.NoSuchLayer):
                    await core.modLayrPush(s_common.guid(), pushiden, {'enabled': False})

                with self.raises(s_exc.NoSuchLayer):
                    await core.modLayrPull(s_common.guid(), pulliden, {'enabled': False})

                with self.raises(s_exc.NoSuchIden):
                    await core.modLayrPush(layr0, s_common.guid(), {'enabled': False})

                with self.raises(s_exc.NoSuchIden):
                    await core.modLayrPull(layr2, pushiden, {'enabled': False})

                # the main layer has no pushs/pulls
                with self.raises(s_exc.NoSuchIden):
                    await core.modLayrPush(core.getView().layers[0].iden, pushiden, {'enabled': False})

                with self.raises(s_exc.SchemaViolation):
                    await core.modLayrPush(layr0, pushiden, {})

                with self.raises(s_exc.SchemaViolation):
                    await core.modLayrPull(layr2, pulliden, {'enabled': False, 'url': 'tcp://newp'})

                with self.raises(s_exc.SchemaViolation):
                    await core.modLayrPush(layr0, pushiden, {'enabled': 'false'})

                with self.raises(s_exc.SchemaViolation):
                    await core.modLayrPull(layr2, pulliden, {'enabled': 0})

                self.true(core.getLayer(layr2).layrinfo['pulls'][pulliden]['enabled'])

                # nexus handlers ignore missing layers and configs
                self.none(await core._modLayrPush(s_common.guid(), pushiden, {'enabled': False}))
                self.none(await core._modLayrPull(layr2, s_common.guid(), {'enabled': False}))
                self.none(await core._modLayrPush(core.getView().layers[0].iden, pushiden, {'enabled': False}))
                self.isin(pushiden, core.activecoros)
                self.isin(pulliden, core.activecoros)

                # Storm layer push and pull objects
                opts['vars']['pushiden'] = pushiden
                opts['vars']['pulliden'] = pulliden
                pushdef = core.getLayer(layr0).layrinfo['pushs'][pushiden]

                q = '''
                    $retn = ({})
                    for ($iden, $push) in $lib.layer.get($layr0).pushs {
                        $retn.$iden = ({
                            "iden": $push.iden,
                            "url": $push.url,
                            "soffs": $push.soffs,
                            "offs": $push.offs,
                            "enabled": $push.enabled,
                            "creator": $push.creator,
                            "created": $push.created,
                        })
                    }
                    return($retn)
                '''
                retn = await core.callStorm(q, opts=opts)
                self.eq(retn, {pushiden: {
                    'iden': pushiden,
                    'url': f'tcp://root:****@127.0.0.1:{port}/*/layer/{layr1}',
                    'soffs': 0,
                    'offs': core.layeroffs.get(pushiden),
                    'enabled': True,
                    'creator': core.auth.rootuser.iden,
                    'created': pushdef['time'],
                }})

                self.eq(1, await core.callStorm('return($lib.len($lib.layer.get($layr0).pushs))', opts=opts))
                self.eq(1, await core.callStorm('return($lib.len($lib.layer.get($layr2).pulls))', opts=opts))
                self.eq(0, await core.callStorm('return($lib.len($lib.layer.get($layr1).pulls))', opts=opts))
                self.true(await core.callStorm('if $lib.layer.get($layr2).pulls { return((true)) } return((false))', opts=opts))
                self.false(await core.callStorm('if $lib.layer.get($layr1).pushs { return((true)) } return((false))', opts=opts))

                url = await core.callStorm('return($lib.layer.get($layr2).pulls.$pulliden.url)', opts=opts)
                self.eq(url, f'tcp://root:****@127.0.0.1:{port}/*/layer/{layr1}')

                pdef = await core.callStorm('return($lib.layer.get($layr2).pulls.$pulliden)', opts=opts)
                self.eq(pdef['iden'], pulliden)
                self.eq(pdef['url'], url)
                self.true(pdef['enabled'])
                self.eq(pdef['offs'], core.layeroffs.get(pulliden))

                pulls = await core.callStorm('return($lib.layer.get($layr2).pulls)', opts=opts)
                self.eq(pulls, {pulliden: pdef})

                msgs = await core.stormlist('$lib.print($lib.layer.get($layr2).pulls.$pulliden)', opts=opts)
                self.stormIsInPrint(f'layer:pull: {pulliden} (tcp://root:****@127.0.0.1', msgs)

                msgs = await core.stormlist('$lib.print($lib.layer.get($layr0).pushs)', opts=opts)
                self.stormIsInPrint(f"layer:pushs: {{'{pushiden}': {{", msgs)
                self.stormNotInPrint('secret', msgs)

                q = '''
                    $layer = $lib.layer.get($layr0)
                    $set = $lib.set()
                    $set.add($layer.pushs, $layer.pushs, $layer.pushs.$pushiden, $layer.pushs.$pushiden)
                    return($lib.len($set))
                '''
                self.eq(2, await core.callStorm(q, opts=opts))

                with self.raises(s_exc.NoSuchIden):
                    await core.callStorm('$newp = $lib.guid() return($lib.layer.get($layr0).pushs.$newp)', opts=opts)

                with self.raises(s_exc.NoSuchIden):
                    await core.callStorm('return($lib.layer.get($layr2).pulls.$pushiden)', opts=opts)

                # a layer with no pull configs
                with self.raises(s_exc.NoSuchIden):
                    await core.callStorm('$newp = $lib.guid() return($lib.layer.get($layr0).pulls.$newp)', opts=opts)

                # the enabled column defaults to true
                msgs = await core.stormlist('layer.push.list $layr0', opts=opts)
                self.stormIsInPrint('enabled', msgs)
                line = [m[1]['mesg'] for m in msgs if m[0] == 'print' and m[1]['mesg'].strip().startswith(pushiden)][0]
                self.isin(' true ', line)

                # disable and enable from Storm
                await core.callStorm('$lib.layer.get($layr2).pulls.$pulliden.enabled = (false)', opts=opts)
                self.notin(pulliden, core.activecoros)
                self.false(core.getLayer(layr2).layrinfo['pulls'][pulliden]['enabled'])
                self.false(await core.callStorm('return($lib.layer.get($layr2).pulls.$pulliden.enabled)', opts=opts))

                msgs = await core.stormlist('layer.pull.list $layr2', opts=opts)
                line = [m[1]['mesg'] for m in msgs if m[0] == 'print' and m[1]['mesg'].strip().startswith(pulliden)][0]
                self.isin(' false ', line)

                await core.callStorm('$lib.layer.get($layr2).pulls.$pulliden.enabled = (true)', opts=opts)
                self.isin(pulliden, core.activecoros)
                self.true(core.getLayer(layr2).layrinfo['pulls'][pulliden]['enabled'])

                msgs = await core.stormlist('layer.pull.list $layr2', opts=opts)
                line = [m[1]['mesg'] for m in msgs if m[0] == 'print' and m[1]['mesg'].strip().startswith(pulliden)][0]
                self.isin(' true ', line)

                q = '''
                    $push = $lib.layer.get($layr0).pushs.$pushiden
                    $push.enabled = (false)
                    $retn = ($push.enabled,)
                    $push.enabled = (true)
                    $retn.append($push.enabled)
                    return($retn)
                '''
                self.eq((False, True), await core.callStorm(q, opts=opts))
                self.isin(pushiden, core.activecoros)

                # readonly runtimes may read but not set enabled
                roopts = {'readonly': True, 'vars': opts['vars']}
                self.true(await core.callStorm('return($lib.layer.get($layr0).pushs.$pushiden.enabled)', opts=roopts))
                with self.raises(s_exc.IsReadOnly):
                    await core.callStorm('$lib.layer.get($layr0).pushs.$pushiden.enabled = (false)', opts=roopts)

                self.isin(pushiden, core.activecoros)

                # non-admin users may read but not set enabled
                vopts = {'vars': opts['vars']}
                async with core.getLocalProxy(user='visi') as asvisi:
                    self.true(await asvisi.callStorm('return($lib.layer.get($layr2).pulls.$pulliden.enabled)', opts=vopts))
                    with self.raises(s_exc.AuthDeny):
                        await asvisi.callStorm('$lib.layer.get($layr2).pulls.$pulliden.enabled = (false)', opts=vopts)

                    with self.raises(s_exc.AuthDeny):
                        await asvisi.callStorm('$lib.layer.get($layr0).pushs.$pushiden.enabled = (false)', opts=vopts)

                self.isin(pushiden, core.activecoros)
                self.isin(pulliden, core.activecoros)

                # layer admins need telepath.open to enable but not to disable
                lowuser = await core.auth.addUser('lowuser')
                await lowuser.addRule((True, ('view', 'read')), gateiden=view2)
                await lowuser.setAdmin(True, gateiden=layr2)

                async with core.getLocalProxy(user='lowuser') as aslow:
                    await aslow.callStorm('$lib.layer.get($layr2).pulls.$pulliden.enabled = (false)', opts=vopts)
                    self.notin(pulliden, core.activecoros)

                    with self.raises(s_exc.AuthDeny):
                        await aslow.callStorm('$lib.layer.get($layr2).pulls.$pulliden.enabled = (true)', opts=vopts)

                    self.notin(pulliden, core.activecoros)
                    self.false(core.getLayer(layr2).layrinfo['pulls'][pulliden]['enabled'])

                    await lowuser.addRule((True, ('telepath', 'open')))
                    await aslow.callStorm('$lib.layer.get($layr2).pulls.$pulliden.enabled = (true)', opts=vopts)
                    self.isin(pulliden, core.activecoros)
                    self.true(core.getLayer(layr2).layrinfo['pulls'][pulliden]['enabled'])

                # configs added disabled are registered but not started
                url = f'tcp://root:secret@127.0.0.1:{port}/*/layer/{layr0}'
                dpush = s_common.guid()
                dpull = s_common.guid()
                dispush = {'iden': dpush, 'url': url, 'user': core.auth.rootuser.iden,
                           'time': s_common.now(), 'offs': 0, 'soffs': 0, 'enabled': False}
                dispull = {'iden': dpull, 'url': url, 'user': core.auth.rootuser.iden,
                           'time': s_common.now(), 'offs': 7, 'enabled': False}

                actv = len(core.activecoros)
                self.none(await core.addLayrPush(layr4, dispush))
                self.none(await core.addLayrPull(layr4, dispull))
                self.eq(actv, len(core.activecoros))
                self.notin(dpush, core.activecoros)
                self.notin(dpull, core.activecoros)

                ldef = await core.getLayerDef(layr4)
                self.false(ldef['pushs'][dpush]['enabled'])
                self.false(ldef['pulls'][dpull]['enabled'])

                # soffs falls back to the configured offs when the config lacks one
                pdef = await core.callStorm('return($lib.layer.get($layr4).pulls.$dpull)',
                                            opts={'vars': {'layr4': layr4, 'dpull': dpull}})
                self.eq(7, pdef['soffs'])
                self.eq(-1, pdef['offs'])
                self.false(pdef['enabled'])

                # an unsynced config reports offset 0 from get() and -1 elsewhere
                q = '''
                    $layr = $lib.layer.get($layr4)
                    $pull = $layr.pulls.$dpull
                    return(($layr.get(pulls).$dpull.offs, $pull.offs, $pull.soffs))
                '''
                self.eq((0, -1, 7), await core.callStorm(q, opts={'vars': {'layr4': layr4, 'dpull': dpull}}))

                ldef = await core.callStorm('return($lib.layer.get($layr4))', opts={'vars': {'layr4': layr4}})
                self.eq(-1, ldef['pulls'][dpull]['offs'])
                self.eq(-1, ldef['pushs'][dpush]['offs'])
                self.eq(7, ldef['pulls'][dpull]['soffs'])
                self.eq(0, ldef['pushs'][dpush]['soffs'])
                self.false(ldef['pulls'][dpull]['enabled'])

                # configs stored without offs report a soffs of 0
                npush = s_common.guid()
                npull = s_common.guid()
                nooffs = {'url': url, 'user': core.auth.rootuser.iden, 'time': s_common.now(), 'enabled': False}
                self.none(await core.addLayrPush(layr4, {**nooffs, 'iden': npush}))
                self.none(await core.addLayrPull(layr4, {**nooffs, 'iden': npull}))

                nopts = {'vars': {'layr4': layr4, 'npush': npush, 'npull': npull}}
                q = '$layr = $lib.layer.get($layr4) return(($layr.pushs.$npush.soffs, $layr.pulls.$npull.soffs))'
                self.eq((0, 0), await core.callStorm(q, opts=nopts))

                pdef = await core.callStorm('return($lib.layer.get($layr4).pushs.$npush)', opts=nopts)
                self.eq(0, pdef['soffs'])

                msgs = await core.stormlist('layer.push.list $layr4', opts={'vars': {'layr4': layr4}})
                self.stormHasNoWarnErr(msgs)
                self.stormIsInPrint(npush, msgs)

                msgs = await core.stormlist('layer.pull.list $layr4', opts={'vars': {'layr4': layr4}})
                self.stormHasNoWarnErr(msgs)
                self.stormIsInPrint(npull, msgs)
                self.stormIsInPrint(' 7 0 false tcp://', msgs, whitespace=False)
                self.stormIsInPrint(' 0 0 false tcp://', msgs, whitespace=False)

                with self.raises(s_exc.SchemaViolation):
                    await core.addLayrPush(layr4, {**nooffs, 'iden': s_common.guid(), 'soffs': 1.5})

                with self.raises(s_exc.SchemaViolation):
                    await core.addLayrPush(layr4, {**nooffs, 'iden': s_common.guid(), 'time': 1.5})

                with self.raises(s_exc.SchemaViolation):
                    await core.addLayrPush(layr4, {**nooffs, 'iden': s_common.guid(), 'offs': 1.5})

                # remove and ensure no replay on restart
                await core.nodes('entity:contact | delnode', opts={'view': view2})
                self.len(0, await core.nodes('entity:contact', opts={'view': view2}))

            conf = {'dmon:listen': f'tcp://127.0.0.1:{port}'}
            async with self.getTestCore(dirn=dirn, conf=conf) as core:

                await asyncio.sleep(0)

                offs = await core.getNexsIndx()
                await core.nodes('[ entity:contact=* ]', opts={'view': view0})
                await core.nodes('[ entity:contact=* ]', opts={'view': view0})
                await core.nodes('[ entity:contact=* ]', opts={'view': view0})
                await core.waitNexsOffs(offs + 14, timeout=3)

                # confirm we dont replay and get the old one back...
                self.len(3, await core.nodes('entity:contact', opts={'view': view2}))

                # disabled configs stay registered but do not start after a restart
                self.notin(dpush, core.activecoros)
                self.notin(dpull, core.activecoros)

                ldef = await core.getLayerDef(layr4)
                self.false(ldef['pushs'][dpush]['enabled'])
                self.false(ldef['pulls'][dpull]['enabled'])

                names = [t.name for t in core.boss.ps()]
                self.notin(f'layer push: {layr4} {dpush}', names)
                self.notin(f'layer pull: {layr4} {dpull}', names)

                # an item for a deleted config raises NoSuchIden
                q = '''
                    $layer = $lib.layer.get($layr4)
                    $push = $layer.pushs.$dpush
                    $layer.delPush($dpush)
                    return($push.enabled)
                '''
                with self.raises(s_exc.NoSuchIden):
                    await core.callStorm(q, opts={'vars': {'layr4': layr4, 'dpush': dpush}})

                actv = len(core.activecoros)
                # remove all pushes / pulls
                await core.callStorm('''
                    for $layr in $lib.layer.list() {
                        $pushs = $layr.get(pushs)
                        if $pushs {
                            for ($iden, $pdef) in $pushs { $layr.delPush($iden) }
                        }
                        $pulls = $layr.get(pulls)
                        if $pulls {
                            for ($iden, $pdef) in $pulls { $layr.delPull($iden) }
                        }
                    }
                ''')
                self.eq(actv - 2, len(core.activecoros))
                tasks = await core.callStorm('$tasks = () for $t in $lib.task.list() { $tasks.append($t) } return($tasks)')
                self.len(0, [t for t in tasks if t.get('name').startswith('layer pull:')])
                self.len(0, [t for t in tasks if t.get('name').startswith('layer push:')])

                # code coverage for push/pull dict exists but has no entries
                self.none(await core.callStorm('return($lib.layer.get($layr2).delPull($lib.guid()))', opts=opts))
                self.none(await core.callStorm('return($lib.layer.get($layr0).delPush($lib.guid()))', opts=opts))

                msgs = await core.stormlist('layer.push.list $layr0', opts=opts)
                self.stormIsInPrint('No pushes configured', msgs)

                msgs = await core.stormlist('layer.pull.list $layr2', opts=opts)
                self.stormIsInPrint('No pulls configured', msgs)

                # Test storm command add/del
                q = f'layer.push.add $layr0 "tcp://root:secret@127.0.0.1:{port}/*/layer/{layr1}"'
                msgs = await core.stormlist(q, opts=opts)
                self.stormIsInPrint('Layer push added', msgs)

                q = f'layer.pull.add $layr2 "tcp://root:secret@127.0.0.1:{port}/*/layer/{layr1}"'
                msgs = await core.stormlist(q, opts=opts)
                self.stormIsInPrint('Layer pull added', msgs)

                msgs = await core.stormlist('layer.push.list $layr0', opts=opts)
                self.stormIsInPrint('tcp://root:****@127.0.0.1', msgs)

                msgs = await core.stormlist('layer.pull.list $layr2', opts=opts)
                self.stormIsInPrint('tcp://root:****@127.0.0.1', msgs)

                # never toggled configs report enabled and soffs in their values
                pushiden = await core.callStorm('for ($iden, $pdef) in $lib.layer.get($layr0).get(pushs) { return($iden) }', opts=opts)
                pulliden = await core.callStorm('for ($iden, $pdef) in $lib.layer.get($layr2).get(pulls) { return($iden) }', opts=opts)
                opts['vars']['pushiden'] = pushiden
                opts['vars']['pulliden'] = pulliden
                self.notin('enabled', core.getLayer(layr0).layrinfo['pushs'][pushiden])
                self.notin('enabled', core.getLayer(layr2).layrinfo['pulls'][pulliden])

                pdef = await core.callStorm('return($lib.layer.get($layr0).pushs.$pushiden)', opts=opts)
                self.true(pdef['enabled'])
                self.eq(0, pdef['soffs'])

                pdef = await core.callStorm('return($lib.layer.get($layr2).pulls.$pulliden)', opts=opts)
                self.true(pdef['enabled'])
                self.eq(0, pdef['soffs'])

                pushs = await core.callStorm('$layer = $lib.layer.get($layr0) return($layer.pushs)', opts=opts)
                self.true(pushs[pushiden]['enabled'])
                self.eq(0, pushs[pushiden]['soffs'])

                pulls = await core.callStorm('$layer = $lib.layer.get($layr2) return($layer.pulls)', opts=opts)
                self.true(pulls[pulliden]['enabled'])
                self.eq(0, pulls[pulliden]['soffs'])

                pushs = await core.callStorm('return($lib.layer.get($layr0).get(pushs))', opts=opts)
                self.true(pushs[pushiden]['enabled'])
                self.eq(0, pushs[pushiden]['soffs'])

                pulls = await core.callStorm('return($lib.layer.get($layr2).get(pulls))', opts=opts)
                self.true(pulls[pulliden]['enabled'])
                self.eq(0, pulls[pulliden]['soffs'])

                ldef = await core.callStorm('return($lib.layer.get($layr0))', opts=opts)
                self.true(ldef['pushs'][pushiden]['enabled'])
                self.eq(0, ldef['pushs'][pushiden]['soffs'])

                ldef = await core.callStorm('return($lib.layer.get($layr2))', opts=opts)
                self.true(ldef['pulls'][pulliden]['enabled'])
                self.eq(0, ldef['pulls'][pulliden]['soffs'])

                pidn = await core.callStorm('for ($iden, $pdef) in $lib.layer.get($layr0).get(pushs) { return($iden) }', opts=opts)
                msgs = await core.stormlist(f'layer.push.del $layr0 {pidn}', opts=opts)
                self.stormIsInPrint('Layer push deleted', msgs)
                msgs = await core.stormlist('layer.push.list $layr0', opts=opts)
                self.stormIsInPrint('No pushes configured', msgs)

                pidn = await core.callStorm('for ($iden, $pdef) in $lib.layer.get($layr2).get(pulls) { return($iden) }', opts=opts)
                msgs = await core.stormlist(f'layer.pull.del $layr2 {pidn}', opts=opts)
                self.stormIsInPrint('Layer pull deleted', msgs)
                msgs = await core.stormlist('layer.pull.list $layr2', opts=opts)
                self.stormIsInPrint('No pulls configured', msgs)

                offs = await core.getNexsIndx()

                # Add slow pushers
                q = f'''$url="tcp://root:secret@127.0.0.1:{port}/*/layer/{layr3}"
                $pdef = $lib.layer.get($layr0).addPush($url, queue_size=10, chunk_size=1)
                return($pdef.iden)'''
                slowpush = await core.callStorm(q, opts=opts)
                q = f'''$url="tcp://root:secret@127.0.0.1:{port}/*/layer/{layr0}"
                $pdef = $lib.layer.get($layr3).addPull($url, queue_size=20, chunk_size=10)
                return($pdef.iden)'''
                slowpull = await core.callStorm(q, opts=opts)

                pushs = await core.callStorm('return($lib.layer.get($layr0).get(pushs))', opts=opts)
                self.isin(slowpush, pushs)

                pulls = await core.callStorm('return($lib.layer.get($layr3).get(pulls))', opts=opts)
                self.isin(slowpull, pulls)

                await core.waitNexsOffs(offs + 12, timeout=3)

                self.none(await core.callStorm(f'return($lib.layer.get($layr0).delPush({slowpush}))', opts=opts))
                self.none(await core.callStorm(f'return($lib.layer.get($layr3).delPull({slowpull}))', opts=opts))

                # add a push/pull and remove the layer to cancel it...
                await core.callStorm(f'$lib.layer.get($layr0).addPush("tcp://root:secret@127.0.0.1:{port}/*/layer/{layr1}")', opts=opts)
                await core.callStorm(f'$lib.layer.get($layr2).addPull("tcp://root:secret@127.0.0.1:{port}/*/layer/{layr1}")', opts=opts)

                await asyncio.sleep(0)

                tasks = await core.callStorm('$tasks = () for $t in $lib.task.list() { $tasks.append($t) } return($tasks)')
                self.len(1, [t for t in tasks if t.get('name').startswith('layer pull:')])
                self.len(1, [t for t in tasks if t.get('name').startswith('layer push:')])
                self.eq(actv, len(core.activecoros))

                pushpulls = set()
                for ldef in await core.getLayerDefs():
                    pushpulls.update(ldef.get('pushs', {}))
                    pushpulls.update(ldef.get('pulls', {}))

                tasks = [cdef.get('task') for iden, cdef in core.activecoros.items() if iden in pushpulls]

                await core.callStorm('$lib.view.del($view0)', opts=opts)
                await core.callStorm('$lib.view.del($view1)', opts=opts)
                await core.callStorm('$lib.view.del($view2)', opts=opts)
                await core.callStorm('$lib.view.del($view3)', opts=opts)
                # a container for a deleted layer raises NoSuchLayer
                with self.raises(s_exc.NoSuchLayer):
                    await core.callStorm('$pushs = $lib.layer.get($layr0).pushs $lib.layer.del($layr0) for $push in $pushs {}', opts=opts)

                self.none(core.getLayer(layr0))
                await core.callStorm('$lib.layer.del($layr1)', opts=opts)
                await core.callStorm('$lib.layer.del($layr2)', opts=opts)
                await core.callStorm('$lib.layer.del($layr3)', opts=opts)

                # Wait for the active coros to die
                for task in [t for t in tasks if t is not None]:
                    self.true(await s_coro.waittask(task, timeout=5))

                tasks = await core.callStorm('$tasks = () for $t in $lib.task.list() { $tasks.append($t) } return($tasks)')
                self.len(0, [t for t in tasks if t.get('name').startswith('layer pull:')])
                self.len(0, [t for t in tasks if t.get('name').startswith('layer push:')])
                self.eq(actv - 2, len(core.activecoros))

                with self.raises(s_exc.SchemaViolation):
                    await core.addLayrPush('newp', {})
                with self.raises(s_exc.SchemaViolation):
                    await core.addLayrPull('newp', {})

                # sneak a bit of coverage for the raw library in here...
                fake = {
                    'time': s_common.now(),
                    'iden': s_common.guid(),
                    'user': s_common.guid(),
                    'url': 'tcp://localhost',
                }
                self.none(await core.addLayrPush('newp', fake))
                self.none(await core.addLayrPull('newp', fake))

                self.none(await core.delLayrPull('newp', 'newp'))
                self.none(await core.delLayrPull(layr0, 'newp'))
                self.none(await core.delLayrPush('newp', 'newp'))
                self.none(await core.delLayrPush(layr0, 'newp'))

                # main view/layer have None for pulls/pushs
                self.none(await core.delLayrPull(core.getView().layers[0].iden, 'newp'))
                self.none(await core.delLayrPush(core.getView().layers[0].iden, 'newp'))

                async with await s_telepath.openurl(f'tcp://visi:secret@127.0.0.1:{port}/*/view') as proxy:
                    self.eq(core.getView().iden, await proxy.getCellIden())
                    with self.raises(s_exc.AuthDeny):
                        await proxy.storNodeEdits((), {})

                with self.raises(s_exc.NoSuchPath):
                    async with await s_telepath.openurl(f'tcp://root:secret@127.0.0.1:{port}/*/newp'):
                        pass

                class LayrBork:
                    async def syncNodeEdits(self, offs, compat=False):
                        if False: yield None
                        raise s_exc.SynErr()

                fake = {
                    'iden': s_common.guid(),
                    'user': s_common.guid(),
                    'chunk:size': 1000,
                    'queue:size': 1000,
                }
                # this should fire the reader and exit cleanly when he explodes
                await core._pushBulkEdits(LayrBork(), LayrBork(), fake, False)

                await core.addUserRule(visi.iden, (True, ('layer', 'add')))
                l1 = await core.callStorm('$layer=$lib.layer.add() return ($layer) ', opts={'user': visi.iden})
                l2 = await core.callStorm('$layer=$lib.layer.add() return ($layer) ', opts={'user': visi.iden})
                varz = {'iden': l1.get('iden'), 'tgt': l2.get('iden'), 'port': port}
                pullq = '$layer=$lib.layer.get($iden).addPull(`tcp://root:secret@127.0.0.1:{$port}/*/layer/{$tgt}`)'
                pushq = '$layer=$lib.layer.get($iden).addPush(`tcp://root:secret@127.0.0.1:{$port}/*/layer/{$tgt}`)'
                with self.raises(s_exc.AuthDeny):
                    await core.callStorm(pullq, opts={'user': visi.iden, 'vars': varz})
                with self.raises(s_exc.AuthDeny):
                    await core.callStorm(pullq, opts={'user': visi.iden, 'vars': varz})

                await core.addUserRule(visi.iden, (True, ('telepath', 'open')))

                msgs = await core.stormlist(pullq, opts={'user': visi.iden, 'vars': varz})
                self.stormHasNoWarnErr(msgs)

                msgs = await core.stormlist(pushq, opts={'user': visi.iden, 'vars': varz})
                self.stormHasNoWarnErr(msgs)

                l1iden = l1.get('iden')
                pdef = list(core.getLayer(l1iden).layrinfo['pushs'].values())[0]
                self.none(await core.addLayrPush(l1iden, pdef))
                self.len(1, list(core.getLayer(l1iden).layrinfo['pushs'].values()))

                pdef = list(core.getLayer(l1iden).layrinfo['pulls'].values())[0]
                self.none(await core.addLayrPull(l1iden, pdef))
                self.len(1, list(core.getLayer(l1iden).layrinfo['pulls'].values()))

    async def test_storm_tagprune(self):

        async with self.getTestCore() as core:

            self.len(1, await core.nodes('[test:str=foo +#parent.child.grandchild]'))
            self.len(1, await core.nodes('[test:str=bar +#parent.childtag +#parent.child.step +#parent.child.grandchild]'))
            self.len(1, await core.nodes('[test:str=baz +#parent.child.step +#parent.child.step.two +#parent.child.step.three]'))

            # Won't do anything but should work
            nodes = await core.nodes('test:str | tag.prune')
            self.len(3, nodes)

            node = (await core.nodes('test:str=foo'))[0]
            exp = [
                'parent',
                'parent.child',
                'parent.child.grandchild'
            ]
            self.eq(node.getTagNames(), exp)

            node = (await core.nodes('test:str=bar'))[0]
            exp = [
                'parent',
                'parent.child',
                'parent.child.grandchild',
                'parent.child.step',
                'parent.childtag'
            ]
            self.eq(node.getTagNames(), exp)

            node = (await core.nodes('test:str=baz'))[0]
            exp = [
                'parent',
                'parent.child',
                'parent.child.step',
                'parent.child.step.three',
                'parent.child.step.two'
            ]
            self.eq(node.getTagNames(), exp)

            await core.nodes('test:str | tag.prune parent.child.grandchild')

            # Should remove all tags
            node = (await core.nodes('test:str=foo'))[0]
            self.eq(node.getTagNames(), [])

            # Should only remove parent.child.grandchild
            node = (await core.nodes('test:str=bar'))[0]
            exp = ['parent', 'parent.child', 'parent.child.step', 'parent.childtag']
            self.eq(node.getTagNames(), exp)

            await core.nodes('test:str | tag.prune parent.child.step')

            # Should only remove parent.child.step and parent.child
            node = (await core.nodes('test:str=bar'))[0]
            self.eq(node.getTagNames(), ['parent', 'parent.childtag'])

            # Should remove all tags
            node = (await core.nodes('test:str=baz'))[0]
            self.eq(node.getTagNames(), [])

            self.len(1, await core.nodes('[test:str=foo +#tag.tree.one +#tag.tree.two +#another.tag.tree]'))
            self.len(1, await core.nodes('[test:str=baz +#tag.tree.one +#tag.tree.two +#another.tag.tree +#more.tags.to.remove +#tag.that.stays]'))

            # Remove multiple tags
            tags = '''
                tag.tree.one
                tag.tree.two
                another.tag.tree
                more.tags.to.remove
            '''
            await core.nodes(f'test:str | tag.prune {tags}')

            node = (await core.nodes('test:str=foo'))[0]
            self.eq(node.getTagNames(), [])

            node = (await core.nodes('test:str=baz'))[0]
            exp = ['tag', 'tag.that', 'tag.that.stays']
            self.eq(node.getTagNames(), exp)

            self.len(1, await core.nodes('[test:str=runtsafety +#runtsafety]'))
            self.len(1, await core.nodes('[test:str=foo +#runtsafety]'))
            self.len(1, await  core.nodes('[test:str=runt.safety.two +#runt.safety.two +#runt.child]'))

            # Test non-runtsafe usage
            await core.nodes('test:str | tag.prune $node.value')

            node = (await core.nodes('test:str=runtsafety'))[0]
            self.eq(node.getTagNames(), [])

            node = (await core.nodes('test:str=foo'))[0]
            self.eq(node.getTagNames(), ['runtsafety'])

            node = (await core.nodes('test:str=runt.safety.two'))[0]
            self.eq(node.getTagNames(), ['runt', 'runt.child'])

            self.len(1, await core.nodes('[test:str=foo +#runt.need.perms]'))
            self.len(1, await core.nodes('[test:str=runt.safety.two +#runt.safety.two]'))

            # Test perms
            visi = await core.auth.addUser('visi')
            await visi.setPasswd('secret')

            async with core.getLocalProxy(user='visi') as asvisi:
                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm('test:str | tag.prune runt.need.perms')

                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm('test:str | tag.prune $node.value')

            await visi.addRule((True, ('node', 'tag', 'del', 'runt')))

            async with core.getLocalProxy(user='visi') as asvisi:
                await asvisi.callStorm('test:str | tag.prune runt.need.perms')

                node = (await core.nodes('test:str=foo'))[0]
                self.eq(node.getTagNames(), ['runtsafety'])

                await asvisi.callStorm('test:str=runt.safety.two | tag.prune $node.value')

                node = (await core.nodes('test:str=runt.safety.two'))[0]
                self.eq(node.getTagNames(), ['runt', 'runt.child'])

    async def test_storm_cmdscope(self):

        async with self.getTestCore() as core:
            core.loadStormPkg({
                'name': 'testpkg',
                'version': '0.0.1',
                'commands': (
                    {'name': 'woot', 'cmdargs': (('hehe', {}),), 'storm': 'spin | [ inet:ip=1.2.3.4 ]'},
                    {'name': 'stomp', 'storm': '$fqdn=lol'},
                    {'name': 'gronk', 'storm': 'init { $fqdn=foo } $lib.print($fqdn)'},
                ),
            })
            # Success for the next two tests is that these don't explode with errors..
            self.len(1, await core.nodes('''
                [ inet:fqdn=vertex.link ]
                $fqdn=$node.repr()
                | woot lol |
                $lib.print($path.vars.fqdn)
            '''))
            # Non-runtsafe scope
            self.len(1, await core.nodes('''
                [ inet:fqdn=vertex.link ]
                $fqdn=$node.repr()
                | woot $node |
                $lib.print($path.vars.fqdn)
            '''))

            msgs = await core.stormlist('''
                [ inet:fqdn=vertex.link ]
                $fqdn=$node.repr()
                | stomp |
                $lib.print($fqdn)
            ''')
            self.stormIsInPrint('vertex.link', msgs)
            self.stormNotInPrint('lol', msgs)

            msgs = await core.stormlist('''
                [ inet:fqdn=vertex.link ]
                $fqdn=$node.repr()
                | gronk
            ''')
            self.stormIsInPrint('foo', msgs)
            self.stormNotInPrint('vertex.link', msgs)

    async def test_storm_version(self):

        async with self.getTestCore() as core:
            msgs = await core.stormlist('version')
            self.stormIsInPrint(f'Synapse Version: {s_version.version}', msgs)
            self.stormIsInPrint('Commit Hash:', msgs)

    async def test_storm_runas(self):
        async with self.getTestCore() as core:

            visi = await core.auth.addUser('visi')

            nodes = await core.nodes('[ inet:fqdn=foo.com ]')
            self.len(1, nodes)

            q = 'runas visi { [ inet:fqdn=bar.com ] }'
            with self.raises(s_exc.AuthDeny):
                await core.nodes(q)

            await visi.addRule((True, ('node', 'add')))

            await core.nodes('runas visi { [ inet:fqdn=bar.com ] }')

            items = []
            async for offs, item in core.getNexusChanges(0, wait=False):
                if item[1] == 'edits':
                    items.append(item[2])

            self.len(2, [item for item in items if item[-1]['user'] == visi.iden])

            await core.nodes(f'runas {visi.iden} {{ [ inet:fqdn=baz.com ] }}')

            items = []
            async for offs, item in core.getNexusChanges(0, wait=False):
                if item[1] == 'edits':
                    items.append(item[2])

            self.len(4, [item for item in items if item[-1]['user'] == visi.iden])

            q = 'inet:fqdn $n=$node runas visi { yield $n [ +#atag ] }'
            with self.raises(s_exc.AuthDeny):
                await core.nodes(q)

            await visi.addRule((True, ('node', 'tag', 'add')))

            nodes = await core.nodes(q)
            for node in nodes:
                self.nn(node.get('#atag'))

            async with core.getLocalProxy(user='visi') as asvisi:
                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm(q)

            q = '$tag=btag runas visi { inet:fqdn=foo.com [ +#$tag ] }'
            await core.nodes(q)
            nodes = await core.nodes('inet:fqdn=foo.com')
            self.nn(nodes[0].get('#btag'))

            with self.raises(s_exc.NoSuchUser):
                await core.nodes('runas newp { inet:fqdn=foo.com }')

            await core.addStormPkg({
                'name': 'synapse-woot',
                'version': '0.0.1',
                'modules': (
                    {'name': 'woot.runas',
                     'asroot:perms': [['power-ups', 'woot', 'user']],
                     'storm': 'function asroot () { runas root { $lib.print(woot) return() }}'},
                ),
            })

            asvisi = {'user': visi.iden}
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.import(woot.runas).asroot())', opts=asvisi)

            await core.stormlist('auth.user.addrule visi power-ups.woot.user')
            await core.callStorm('return($lib.import(woot.runas).asroot())', opts=asvisi)

            q = '''runas visi {
                $lib.print(foo)
                $lib.warn(bar)
                $lib.fire(cool, some=event)
                $lib.csv.emit(item1, item2, item3)
                [ it:dev:str=nomsg ]
             }'''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('foo', msgs)
            self.stormIsInWarn('bar', msgs)
            self.len(1, [m for m in msgs if m[0] == 'storm:fire'])
            self.len(1, [m for m in msgs if m[0] == 'csv:row'])
            self.len(0, [m for m in msgs if m[0] == 'edits'])

            q = '''runas visi {
                $lib.print(foo)
                $lib.warn(bar)
                [ it:dev:str=nomsg ]
             }'''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('foo', msgs)
            self.stormIsInWarn('bar', msgs)

            q = '''
                [it:dev:str=woot] $valu=$node.repr()
                runas visi {
                    $lib.print(foo)
                    $lib.warn(bar)
                    $lib.print($valu)
                    [ it:dev:str=nomsg ]
                }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('foo', msgs)
            self.stormIsInPrint('woot', msgs)
            self.stormIsInWarn('bar', msgs)

            msgs = await core.stormlist('runas visi {$lib.raise(Foo, asdf)}')
            self.stormIsInErr('asdf', msgs)

    async def test_storm_batch(self):
        async with self.getTestCore() as core:
            q = '''
                for $i in $lib.range(12) {[ test:str=$i ]}

                batch (true) --size 5 ${
                    $vals=([])
                    for $n in $nodes { $vals.append($n.repr()) }
                    $lib.print((',').join($vals))
                }
            '''
            msgs = await core.stormlist(q)
            self.len(0, [m for m in msgs if m[0] == 'node'])
            self.stormIsInPrint('0,1,2,3,4', msgs)
            self.stormIsInPrint('5,6,7,8,9', msgs)
            self.stormIsInPrint('10,11', msgs)

            q = '''
                for $i in $lib.range(12) { test:str=$i }

                batch (false) --size 5 {
                    $vals=([])
                    for $n in $nodes { $vals.append($n.repr()) }
                    $lib.print((',').join($vals))
                }
            '''
            msgs = await core.stormlist(q)
            self.len(12, [m for m in msgs if m[0] == 'node'])
            self.stormIsInPrint('0,1,2,3,4', msgs)
            self.stormIsInPrint('5,6,7,8,9', msgs)
            self.stormIsInPrint('10,11', msgs)

            q = '''
                for $i in $lib.range(12) { test:str=$i }
                batch (true) --size 5 { yield $nodes }
            '''
            msgs = await core.stormlist(q)
            self.len(12, [m for m in msgs if m[0] == 'node'])

            q = '''
                for $i in $lib.range(12) { test:str=$i }
                batch (false) --size 5 { yield $nodes }
            '''
            msgs = await core.stormlist(q)
            self.len(12, [m for m in msgs if m[0] == 'node'])

            with self.raises(s_exc.BadArg):
                await core.nodes('batch (true) --size 20000 {}')

            with self.raises(s_exc.StormRuntimeError):
                await core.nodes('test:str batch (true) --size $node {}')

    async def test_storm_queries(self):
        async with self.getTestCore() as core:

            q = '''
            [ test:str=1.2.3.4
                // add a prop
                :hehe=1234
                /* also set :seen
                   to now
                */
                :seen = now
            ]'''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', '1234')
            self.nn(nodes[0].get('seen'))

            case = [
                ('+', 'plus'),
                ('-', 'minus'),
                ('/', 'div'),
                ('+-', 'plusminus'),
                ('-+', 'minusplus'),
                ('--', 'minusminus'),
                ('++', 'plusplus'),
            ]

            for valu, exp in case:
                q = f'$x={valu}'
                q += '''
                switch $x {
                    +: { $lib.print(plus) }
                    //comm
                    -: { $lib.print(minus) }
                    /*comm*/ +-: { $lib.print(plusminus) }
                    -+ : { $lib.print(minusplus) }
                    // -+: { $lib.print(fake) }
                    /* -+: { $lib.print(fake2) } */
                    --: { $lib.print(minusminus) }
                    ++: { $lib.print(plusplus) }
                    /: { $lib.print(div) }
                }
                '''
                msgs = await core.stormlist(q)
                self.stormIsInPrint(exp, msgs)

            q = '''file:bytes#aka.feye.thr.apt1 ->it:exec:file:add  ->file:path |uniq| ->file:base |uniq ->file:base:ext=doc'''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)

            msgs = await core.stormlist('help yield')
            self.stormIsInPrint('No commands found matching "yield"', msgs)

            q = '''inet:fqdn:zone=earthsolution.org -> inet:dns:request -> file:bytes | uniq -> inet.dns.request'''
            msgs = await core.stormlist(q)
            self.stormIsInErr("Expected 1 positional arguments. Got 2: ['->', 'inet.dns.request']", msgs)

            await core.nodes('''$token=foo $lib.print(({"Authorization":`Bearer {$token}`}))''')

            q = '#rep.clearsky.dreamjob -># +syn:tag^=rep |uniq -syn:tag~=rep.clearsky'
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)

            q = 'service.add svcrs ssl://svcrs:27492?certname=root'
            msgs = await core.stormlist(q)
            self.stormIsInPrint('added svcrs: ssl://svcrs:27492?certname=root', msgs)

            q = "$foo=one $bar=two $lib.print(`{$foo}={$bar}`)"
            msgs = await core.stormlist(q)
            self.stormIsInPrint("one=two", msgs)

            q = "function test(){ $asdf=foo $return () }"
            msgs = await core.stormlist(q)
            self.stormIsInErr("Unexpected token '}'", msgs)

            retn = await core.callStorm('return((60*60))')
            self.eq(retn, 3600)

            retn = await core.callStorm('return((1*2 * 3))')
            self.eq(retn, 6)

            retn = await core.callStorm('return((0x10))')
            self.eq(retn, 16)

            retn = await core.callStorm('return((0x10*0x10))')
            self.eq(retn, 256)

            retn = await core.callStorm('return((0x10*0x10 + 5))')
            self.eq(retn, 261)

            retn = await core.callStorm('return((0x10*0x10,))')
            self.eq(retn, ('0x10*0x10',))

            nodes = await core.nodes('[test:comp=(1, contact@privacyprotect.org) :seen=(2008/07/10 00:00:00.000, 2020/06/29 00:00:00.001)] +test:comp:seen@=(2018/01/01, now)')
            self.len(1, nodes)

            retn = await core.callStorm('return((2021/12 00, 2021/12 :foo))')
            self.eq(retn, ('2021/12 00', '2021/12 :foo'))

            q = '''
            $foo=(123)
            if ($foo = 123 or not $foo = "cool, str("
                or $lib.concat("foo,bar", 'baz', 'cool)')) {
                $lib.print(success)
            }
            if ($foo = 123 or not $foo = "cool, \\"str("
                or $lib.concat("foo,bar", 'baz', 'cool)')) {
                $lib.print(escaped)
            }
            if ($foo = 123 or not $foo = \'\'\'cool, "'str(\'\'\'
                or $lib.concat("foo,bar", 'baz', 'cool)')) {
                $lib.print(triple)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("success", msgs)
            self.stormIsInPrint("escaped", msgs)
            self.stormIsInPrint("triple", msgs)

            q = '''
            $foo=(123)
            if ($foo = 123 or $lib.concat('foo),b"ar', 'baz')) {
                $lib.print(nest1)
            }
            if ($foo = 123 or (not $foo='baz' and $lib.concat("foo),b'ar", 'baz'))) {
                $lib.print(nest2)
            }
            if ($foo = 123 or (not $foo='baz' and $lib.concat(\'\'\'foo),b'"ar\'\'\', 'baz'))) {
                $lib.print(nest3)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("nest1", msgs)
            self.stormIsInPrint("nest2", msgs)
            self.stormIsInPrint("nest3", msgs)

            q = '''
            $foo=(0x40)
            if ($foo = 64 and $foo = 0x40 and not $foo = "cool, str("
                or $lib.concat("foo,bar", 'baz', 'cool)')) {
                $lib.print(success)
            }
            if ($foo = 64 and $foo = 0x40 and not $foo = "cool, \\"str("
                or $lib.concat("foo,bar", 'baz', 'cool)')) {
                $lib.print(escaped)
            }
            if ($foo = 64 and $foo = 0x40 and not $foo = \'\'\'cool, "'str(\'\'\'
                or $lib.concat("foo,bar", 'baz', 'cool)')) {
                $lib.print(triple)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("success", msgs)
            self.stormIsInPrint("escaped", msgs)
            self.stormIsInPrint("triple", msgs)

            q = '''
            $foo=(0x40)
            if ($foo = 64 or $lib.concat('foo),b"ar', 'baz')) {
                $lib.print(nest1)
            }
            if ($foo = 64 or (not $foo='baz' and $lib.concat("foo),b'ar", 'baz'))) {
                $lib.print(nest2)
            }
            if ($foo = 64 or (not $foo='baz' and $lib.concat(\'\'\'foo),b'"ar\'\'\', 'baz'))) {
                $lib.print(nest3)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("nest1", msgs)
            self.stormIsInPrint("nest2", msgs)
            self.stormIsInPrint("nest3", msgs)

            await core.addTagProp('_score', ('int', {}), {})

            await core.nodes('[(doc:report=* :publisher:name=foo) (inet:ip=1.2.3.4 +#test:_score=1)]')

            q = 'doc:report:publisher:name #test'
            self.len(2, await core.nodes(q))
            self.len(1, await core.nodes('#test'))

            q = 'doc:report:publisher:name #test:_score'
            self.len(2, await core.nodes(q))
            self.len(1, await core.nodes('#test:_score'))

            q = 'doc:report:publisher:name#test'
            msgs = await core.stormlist(q)
            self.stormIsInErr('No form named doc:report:publisher:name', msgs)

            q = 'doc:report:publisher:name#test:_score'
            msgs = await core.stormlist(q)
            self.stormIsInErr('No form named doc:report:publisher:name', msgs)

            q = 'doc:report:publisher:name#test.*.bar'
            msgs = await core.stormlist(q)
            self.stormIsInErr("Unexpected token 'default case'", msgs)

            q = '#test.*.bar'
            msgs = await core.stormlist(q)
            self.stormIsInErr("Unexpected token 'default case'", msgs)

            q = 'doc:report:publisher:name#test.*.bar:_score'
            msgs = await core.stormlist(q)
            self.stormIsInErr("Unexpected token 'default case'", msgs)

    async def test_storm_copyto(self):

        async with self.getTestCore() as core:
            await core.addTagProp('_score', ('int', {}), {})

            msgs = await core.stormlist('[ it:dev:str=visi ] | copyto $node.repr()')
            self.stormIsInErr('copyto arguments must be runtsafe', msgs)

            msgs = await core.stormlist('[ it:dev:str=visi ] | copyto newp')
            self.stormIsInErr('No such view:', msgs)

            layr = await core.callStorm('return($lib.layer.add().iden)')

            opts = {'vars': {'layers': (layr,)}}
            view = await core.callStorm('return($lib.view.add(layers=$layers).iden)', opts=opts)

            msgs = await core.stormlist('''
                [ test:guid=* :size=1234 :tick=2020
                    +(refs)> { [ inet:ip=1.1.1.1 inet:ip=2.2.2.2 ] }
                    <(refs)+ { [ inet:ip=5.5.5.5 inet:ip=6.6.6.6 ] }
                    +#foo.bar:_score=10
                ]
                $node.data.set(foo, bar)
            ''')
            self.stormHasNoWarnErr(msgs)

            opts = {'view': view}
            msgs = await core.stormlist('[ inet:ip=1.1.1.1 inet:ip=5.5.5.5 ]', opts=opts)
            self.stormHasNoWarnErr(msgs)

            msgs = await core.stormlist('test:guid | copyto $view', opts={'vars': {'view': view}})
            self.stormHasNoWarnErr(msgs)

            self.len(1, await core.nodes('test:guid +#foo.bar:_score>1'))
            self.len(1, await core.nodes('test:guid +:tick=2020 :size -> test:int', opts=opts))
            nodes = await core.nodes('test:guid +:size=1234 -(refs)> inet:ip', opts=opts)
            self.len(1, nodes)
            self.eq(('inet:ip', (4, 0x01010101)), nodes[0].ndef)

            nodes = await core.nodes('test:guid +:size=1234 <(refs)- inet:ip', opts=opts)
            self.len(1, nodes)
            self.eq(('inet:ip', (4, 0x05050505)), nodes[0].ndef)
            self.eq('bar', await core.callStorm('test:guid return($node.data.get(foo))', opts=opts))

            oldn = await core.nodes('[ inet:ip=2.2.2.2 ]', opts=opts)
            await asyncio.sleep(0.1)
            newn = await core.nodes('[ inet:ip=2.2.2.2 ]')
            self.ne(oldn[0].get('.created'), newn[0].get('.created'))

            msgs = await core.stormlist('inet:ip=2.2.2.2 | copyto $view', opts={'vars': {'view': view}})
            self.stormHasNoWarnErr(msgs)

            oldn = await core.nodes('inet:ip=2.2.2.2', opts=opts)

            self.propeq(oldn[0], '.created', newn[0].get('.created'))

            # copy a comp form; computed props are re-derived by the destination ctor without errors
            await core.nodes('[ test:comp=(77, "seventy-seven") ]')
            msgs = await core.stormlist('test:comp=(77, "seventy-seven") | copyto $view', opts={'vars': {'view': view}})
            self.stormHasNoWarnErr(msgs)
            nodes = await core.nodes('test:comp=(77, "seventy-seven")', opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 77)

            # a node re-created above its own tombstone shows no node data in the
            # source view, so copyto must not carry the data from below it either
            await core.nodes('[ test:str=x ] $node.data.set(below, (1))')

            fork00 = await core.callStorm('return($lib.view.get().fork().iden)')
            fork01 = await core.callStorm('return($lib.view.get().fork().iden)', opts={'view': fork00})

            await core.nodes('test:str=x | delnode --force', opts={'view': fork00})
            await core.nodes('[ test:str=x ]', opts={'view': fork01})

            msgs = await core.stormlist('test:str=x | copyto $view',
                                        opts={'view': fork01, 'vars': {'view': view}})
            self.stormHasNoWarnErr(msgs)

            self.eq((), await core.callStorm(
                'test:str=x $l=() for $i in $node.data.list() { $l.append($i) } return($l)', opts=opts))

            with self.raises(s_exc.ReadOnlyProp):
                await core.nodes('[ test:ro=bad :readable=foo ]', opts=opts)

    async def test_lib_storm_delnode(self):
        async with self.getTestCluster() as clus:
            core = clus.cortex

            visi = await core.auth.addUser('visi')
            await visi.addRule((True, ('node',)))

            size, sha256 = await core.callStorm('return($lib.axon.put($buf))', {'vars': {'buf': b'asdfasdf'}})

            opts = {'vars': {'sha256': sha256}}
            self.len(1, await core.nodes('[ file:bytes=({"sha256": $sha256}) ]', opts=opts))

            opts = {'vars': {'sha256': sha256}}
            await core.nodes('file:bytes | delnode')
            self.len(0, await core.nodes('file:bytes'))
            self.true(await (await core.getAxon()).has(s_common.uhex(sha256)))

            self.len(1, await core.nodes('[ file:bytes=({"sha256": $sha256}) ]', opts=opts))

            async with core.getLocalProxy(user='visi') as asvisi:

                with self.raises(s_exc.AuthDeny):
                    await asvisi.callStorm('file:bytes | delnode --delbytes')

                await visi.addRule((True, ('axon', 'del')))

                await asvisi.callStorm('file:bytes | delnode --delbytes')
                self.len(0, await core.nodes('file:bytes'))
                self.false(await (await core.getAxon()).has(s_common.uhex(sha256)))

    async def test_lib_dmon_embed(self):

        async with self.getTestCore() as core:
            await core.nodes('''
                function dostuff(mesg) {
                    $query = ${
                        $lib.queue.gen(hehe).put($mesg)
                        $lib.dmon.del($auto.iden)
                    }
                    $lib.dmon.add($query)
                    return()
                }
                $dostuff(woot)
            ''')

            self.eq('woot', await core.callStorm('return($lib.queue.gen(hehe).get().1)'))

            await core.nodes('''
                function dostuff(mesg) {
                    $query = ${
                        $lib.queue.gen(haha).put($lib.vars.mesg)
                        $lib.dmon.del($auto.iden)
                    }
                    $lib.dmon.add($query)
                    return()
                }
                $dostuff($lib.set())
            ''')

            self.none(await core.callStorm('return($lib.queue.gen(haha).get().1)'))

            await core.nodes('''
                $foo = (foo,)
                $query = ${
                    $foo.append(bar)
                    $lib.queue.gen(hoho).put($foo)
                    $lib.dmon.del($auto.iden)
                }
                $lib.dmon.add($query)
            ''')

            self.eq(['foo', 'bar'], await core.callStorm('return($lib.queue.gen(hoho).get().1)'))

    async def test_lib_storm_no_required_options(self):
        async with self.getTestCore() as core:
            cmds = core.getStormCmds()

            reqs = []

            query = await core.getStormQuery('')
            async with core.getStormRuntime(query) as runt:
                for name, ctor in cmds:
                    cmd = ctor(runt, False)

                    for optname, optinfo in cmd.pars.reqopts:
                        if optname[0].startswith('-'):
                            reqs.append((name, optname[0]))

            self.len(0, reqs, '\n'.join([f'{k[0]}: {k[1]}' for k in reqs]))
