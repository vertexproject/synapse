import math
import asyncio
import hashlib

from unittest import mock

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.ast as s_ast
import synapse.lib.json as s_json
import synapse.lib.time as s_time
import synapse.lib.view as s_view
import synapse.lib.editor as s_editor
import synapse.lib.parser as s_parser

import synapse.tests.utils as s_test

foo_stormpkg = {
    'name': 'foo',
    'desc': 'The Foo Module',
    'version': '0.0.1',
    'dependencies': {'synapse': {'version': '>=3.0.0,<4.0.0'}},
    'modules': [
        {
            'name': 'hehe.haha',
            'storm': '''
                $intval = $(10)
                function lolz(x, y) {
                    return ($( $x + $y ))
                }
            ''',
        },
        {
            'name': 'hehe.hoho',
            'storm': '''
                function nodes (x, y) {
                    [ test:str=$x ]
                    [ test:str=$y ]
                }
            ''',
        },
        {
            'name': 'test',
            'storm': '''
            function pprint(arg1, arg2, arg3) {
                $lib.print(`arg1: {$arg1}`)
                $lib.print(`arg2: {$arg2}`)
                $lib.print(`arg3: {$arg3}`)
                return()
            }
            '''
        },
        {
            'name': 'testdefault',
            'storm': '''
            function doit(arg1, arg2, arg3=foo, arg4=(42)) {
                return(($arg1, $arg2, $arg3, $arg4))
            }
            '''
        },
        {
            'name': 'importnest',
            'storm': '''
            $foobar = $(0)
            $counter = $(0)

            function inner(arg2, add) {
                $foobar = $( $foobar + $add )
                $lib.print(`counter is {$counter}`)
                if $( $arg2 ) {
                    $retn = "foo"
                } else {
                    $retn = "bar"
                }
                return ($retn)
            }

            function outer(arg1, add) {
                $strbase = `(Run: {$counter}) we got back `
                $reti = $inner($arg1, $add)
                $mesg = `{$strbase}{$reti}`
                $counter = $( $counter + $add )
                $lib.print(`foobar is {$foobar}`)
                return ($mesg)
            }
            ''',
        },
        {
            'name': 'yieldsforever',
            'storm': '''
            $splat = 18
            function rockbottom(arg1) {
                [test:str = $arg1]
            }

            function middlechild(arg2) {
                yield $rockbottom($arg2)
            }

            function yieldme(arg3) {
                yield $middlechild($arg3)
            }
            ''',
        },
    ],
    'commands': [
        {
            'name': 'foo.bar',
            'storm': '''
                init {
                    $foolib = $lib.import(hehe.haha)
                    [ test:int=$foolib.lolz($(20), $(30)) ]
                }
            ''',
        },
        {
            'name': 'test.nodes',
            'storm': '''
                $foolib = $lib.import(hehe.hoho)
                yield $foolib.nodes(asdf, qwer)
            ''',
        },
    ],
}

class AstTest(s_test.SynTest):

    async def test_mode_search(self):

        # non-scrapeable text is matched via datamodel lookup hints in lookup mode
        async with self.getTestCore() as core:
            await core.nodes('[ entity:name="Vertex Project" ]')
            await core.nodes('[ entity:name="APT1 Group" ]')
            await core.nodes('[ it:softwarename="Synapse Platform" ]')

            nodes = await core.nodes('Vertex', opts={'mode': 'lookup'})
            self.len(1, nodes)
            nodenid = s_common.int64un(nodes[0].nid)
            self.eq(nodes[0].ndef, ('entity:name', 'Vertex Project'))

            nodes = await core.nodes('', opts={'mode': 'lookup'})
            self.len(0, nodes)

            nodes = await core.nodes('| uniq', opts={'mode': 'lookup', 'nids': [nodenid]})
            self.len(1, nodes)

            with self.raises(s_exc.BadSyntax):
                await core.nodes('| $$$$', opts={'mode': 'lookup'})

            # when the model has no lookup hints, remainder text yields nothing
            core.model._lookup_hints = []
            nodes = await core.nodes('Vertex', opts={'mode': 'lookup'})
            self.len(0, nodes)
            core.model._lookup_hints = None

            # a hint with an unsupported comparator is skipped gracefully
            core.model._lookup_hints = [('entity:name', '!!='), ('entity:name', '^=')]
            nodes = await core.nodes('Vertex', opts={'mode': 'lookup'})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('entity:name', 'Vertex Project'))
            core.model._lookup_hints = None

            # a scrape match that covers only part of a whitespace-token must not
            # leave a partial fragment as a remainder for hints-based search
            # "1.2.3.4Vertex" -> scraper pulls "1.2.3.4" but the whole token is
            # covered so "Vertex" must not bleed through to the hints path
            await core.nodes('[ inet:ip=1.2.3.4 ]')
            nodes = await core.nodes('1.2.3.4Vertex', opts={'mode': 'lookup'})
            ndefs = {n.ndef for n in nodes}
            self.notin(('entity:name', 'Vertex Project'), ndefs)

            # a quoted token containing whitespace must be treated as a single
            # remainder token, not split on the internal space
            nodes = await core.nodes('"Vertex Project"', opts={'mode': 'lookup'})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('entity:name', 'Vertex Project'))

    async def test_mode_lookup_search(self):

        # the remainder tokens are also sent to the search Storm interface
        async with self.getTestCore() as core:

            nid00 = await core.callStorm('[ test:str="vertex str" ] return($node.nid)')
            nid01 = await core.callStorm('[ entity:name="vertex project" ] return($node.nid)')

            # with no package implementing the interface, the remainder tokens
            # resolve via the data model lookup hints alone, and there is no warning
            msgs = await core.stormlist('vertex', opts={'mode': 'lookup'})
            self.len(0, [m for m in msgs if m[0] in ('warn', 'err')])
            self.eq([('entity:name', 'vertex project')],
                    [m[1][0] for m in msgs if m[0] == 'node'])

            core.loadStormPkg({
                'name': 'testsearch',
                'modules': [
                    {'name': 'testsearch', 'interfaces': ['search'],
                     'modconf': {'nid00': nid00, 'nid01': nid01}, 'storm': '''
                        function search(tokens) {
                            $lib.queue.gen(searchtokns).put($tokens)
                            emit ((10), $modconf.nid00)
                            // a nid the lookup hints have already yielded
                            emit ((20), $modconf.nid01)
                            // a nid which resolves to no node in this view
                            emit ((30), (99999999))
                        }
                    '''},
                ],
            })

            # hint results come first, then the interface results in ascending
            # score order. A nid the hints already yielded is not yielded again
            # and a nid which resolves to no node is skipped.
            nodes = await core.nodes('vertex', opts={'mode': 'lookup'})
            self.eq([('entity:name', 'vertex project'), ('test:str', 'vertex str')],
                    [n.ndef for n in nodes])

            popq = '$item = $lib.queue.gen(searchtokns).pop() return($item.1)'
            self.eq(('vertex',), await core.callStorm(popq))

            # all the remainder tokens are sent in a single call, and the tokens
            # consumed by a scrape match are not sent at all
            await core.nodes('vertex "vertex project" 1.2.3.4', opts={'mode': 'lookup'})
            self.eq(('vertex', 'vertex project'), await core.callStorm(popq))

            # the interface is used even when the model has no lookup hints
            core.model._lookup_hints = []
            nodes = await core.nodes('vertex', opts={'mode': 'lookup'})
            self.eq([('test:str', 'vertex str'), ('entity:name', 'vertex project')],
                    [n.ndef for n in nodes])
            core.model._lookup_hints = None
            await core.callStorm(popq)

            # a query with no remainder tokens never reaches the interface
            self.len(0, await core.nodes('1.2.3.4', opts={'mode': 'lookup'}))
            self.eq(0, await core.callStorm('return($lib.queue.gen(searchtokns).size())'))

    async def test_try_set(self):
        '''
        Test ?= assignment
        '''
        async with self.getTestCore() as core:

            nodes = await core.nodes('[ test:str?=(1,2,3,4) ]')
            self.len(0, nodes)
            nodes = await core.nodes('[test:int?=4] [ test:int?=nonono ]')
            self.len(1, nodes)
            nodes = await core.nodes('[test:comp?=(yoh,nope)]')
            self.len(0, nodes)

            nodes = await core.nodes('[test:str=foo :hehe=no42] [test:int?=:hehe]')
            self.len(1, nodes)

            nodes = await core.nodes('[ test:str=foo :tick?=2019 ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'tick', 1546300800000000)
            nodes = await core.nodes('[ test:str=foo :tick?=notatime ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'tick', 1546300800000000)

    async def test_ast_autoadd(self):
        with self.raises(s_exc.BadArg):
            s_parser.parseQuery('inet:ip=1.2.3.4', mode='autoadd')

    async def test_ast_lookup(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('''[
                inet:ip=1.2.3.4
                inet:fqdn=foo.bar.com
                inet:email=visi@vertex.link
                inet:url="https://[ff::00]:4443/hehe?foo=bar&baz=faz"
                inet:server=tcp://1.2.3.4:123
                it:sec:cve=CVE-2021-44228
            ]''')
            ndefs = [n.ndef for n in nodes]
            self.len(6, ndefs)

            opts = {'mode': 'lookup'}
            q = '1.2.3.4 foo.bar.com visi@vertex.link https://[ff::00]:4443/hehe?foo=bar&baz=faz 1.2.3.4:123 CVE-2021-44228'
            nodes = await core.nodes(q, opts=opts)
            self.eq(set(ndefs), {n.ndef for n in nodes})

            # check lookup refang
            q = '1(.)2.3.4 foo[.]bar.com visi[at]vertex.link hxxps://[ff::00]:4443/hehe?foo=bar&baz=faz 1(.)2.3.4:123 CVE-2021-44228'
            nodes = await core.nodes(q, opts=opts)
            self.len(6, nodes)
            self.eq(set(ndefs), {n.ndef for n in nodes})

            q = '1.2.3.4 foo.bar.com visi@vertex.link https://[ff::00]:4443/hehe?foo=bar&baz=faz 1.2.3.4:123 CVE-2021-44228 | [ +#hehe ]'
            nodes = await core.nodes(q, opts=opts)
            self.len(6, nodes)
            self.eq(set(ndefs), {n.ndef for n in nodes})
            self.true(all(n.getTag('hehe') is not None for n in nodes))

            # AST object passes through inbound genrs
            await core.nodes('[test:str=beep]')
            beep_opts = {'ndefs': [('test:str', 'beep')], 'mode': 'lookup'}
            nodes = await core.nodes('foo.bar.com | [+#beep]', beep_opts)
            self.len(2, nodes)
            self.eq({('test:str', 'beep'), ('inet:fqdn', 'foo.bar.com')},
                    {n.ndef for n in nodes})
            self.true(all([n.getTag('beep') for n in nodes]))

            # The lookup mode must get *something* to parse.
            self.len(0, await core.nodes('', opts))

            # The lookup must be *before* anything else, otherwise we
            # parse it as a cmd name.
            with self.raises(s_exc.NoSuchName):
                await core.nodes('[+#thebeforetimes] | foo.bar.com', opts)

            # And it works remotely
            async with core.getLocalProxy() as prox:
                msgs = await s_test.alist(prox.storm('1.2.3.4', opts=opts))
                nodes = [m[1] for m in msgs if m[0] == 'node']
                self.len(1, nodes)
                self.eq(nodes[0][0], ('inet:ip', (4, 0x01020304)))

        # a Storm scrape interface that returns info without match/offset is
        # handled gracefully (the span is not removed from the remainder)
        async with self.getTestCore() as core:
            core.loadStormPkg({
                'name': 'testscrape',
                'modules': [
                    {'name': 'testscrape', 'interfaces': ['scrape'], 'storm': '''
                        function scrape(text) {
                            [ inet:fqdn=scrape.test.com ]
                            return ( (("inet:fqdn", "scrape.test.com", ({"custom": "info"})),) )
                        }
                    '''},
                ],
            })
            # use text the built-in scraper won't match so the Storm scrape
            # interface result (with no match/offset in info) reaches the
            # remainder computation and exercises the continue branch
            nodes = await core.nodes('notascrapabletoken', opts={'mode': 'lookup'})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:fqdn', 'scrape.test.com'))

    async def test_ast_subq_vars(self):

        async with self.getTestCore() as core:

            # Show a runtime variable being smashed by a subquery
            # variable assignment
            q = '''
                $loc=newp
                [ test:comp=(10, lulz) ]
                { -> test:int [ :loc=haha ] $loc=:loc }
                $lib.print($loc)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('haha', msgs)

            # Show that a computed variable being smashed by a
            # subquery variable assignment with multiple nodes
            # traveling through a subquery.
            await core.nodes('[test:comp=(30, w00t)]')
            await core.nodes('[test:comp=(40, w00t)]')
            await core.nodes('[test:int=30 :loc=sol]')
            await core.nodes('[test:int=40 :loc=mars]')

            q = '''
                test:comp:haha=w00t
                { -> test:int $loc=:loc }
                $lib.print($loc)
                -test:comp
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('sol', msgs)
            self.stormIsInPrint('mars', msgs)

    async def test_ast_runtsafe_bug(self):
        '''
        A regression test where the runtsafety of $newvar was incorrect
        '''
        async with self.getTestCore() as core:
            q = '''
                [test:str=another :hehe=asdf]
                $s = ("Foo",)
                $newvar=:hehe
                -.created
                $s.append("yar {x}", x=$newvar)
                $lib.print(('').join($s))
            '''
            mesgs = await core.stormlist(q)
            prints = [m[1]['mesg'] for m in mesgs if m[0] == 'print']
            self.eq(['Foo'], prints)

    async def test_ast_variable_props(self):
        async with self.getTestCore() as core:
            # editpropset
            q = '$var=hehe [test:str=foo :$var=heval]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'heval')

            # filter
            q = '[test:str=heval] test:str $var=hehe +:$var'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'heval')

            # prop del
            q = '[test:str=foo :tick=2019] $var=tick [-:$var]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.none(nodes[0].get('tick'))

            # pivot
            q = 'test:str=foo $var=hehe :$var as test:str -> test:str'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('heval', nodes[0].ndef[1])

            q = '[test:pivcomp=(xxx,foo)] $var=lulz :$var -> *'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('foo', nodes[0].ndef[1])

            # array var filter
            q = '''
                [(test:arrayprop=* :strs=(neato, burrito))
                 (test:arrayprop=* :ints=(1,2,3,4,5))] |
                 $pvar = "strs"
                 +:$pvar*[=neato]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'strs', ('neato', 'burrito'))

            q = '$pvar=ints $avar=4 test:arrayprop +:$pvar*[=$avar]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'ints', (1, 2, 3, 4, 5))

            q = '$pvar=strs $avar=burr test:arrayprop +:$pvar*[^=$avar]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'strs', ('neato', 'burrito'))

            q = 'test:str=foo $prop=seen [:$prop=(2015, 2020)]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'seen', (1420070400000000, 1577836800000000, 157766400000000))

            q = 'test:str=foo $prop=seen.min [:$prop=2010]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'seen.min', 1262304000000000)

            q = 'test:str=foo $prop=seen.min [:$prop=2015]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'seen.min', 1420070400000000)

            q = 'test:str=foo $prop=seen.min [:$prop=2121]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'seen.min', 4765132800000000)
            self.propeq(nodes[0], 'seen.max', 4765132800000001)

            # Sad paths
            q = '[test:str=newp -:newp]'
            with self.raises(s_exc.NoSuchProp):
                await core.nodes(q)

            q = '$newp=newp [test:str=newp -:$newp]'
            with self.raises(s_exc.NoSuchProp):
                await core.nodes(q)

            q = '$newp=(foo, bar) [test:str=newp] $lib.print(:$newp)'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '$newp=(foo, bar) [test:str=newp :$newp=foo]'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '$newp=(foo, bar) [test:str=newp -:$newp]'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '$newp=(foo, bar) [*$newp=foo]'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = 'test:str=foo $newp=($node.repr(), bar) [*$newp=foo]'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '[test:str=bar] $prop=seen.lolnope [:$prop=2020]'
            with self.raises(s_exc.NoSuchVirt):
                await core.nodes(q)

            q = 'test:str=foo $prop=".min" [:$prop=2016]'
            with self.raises(s_exc.NoSuchProp):
                await core.nodes(q)

            q = 'test:str=foo $prop=seen.min [:$prop=lolnope]'
            with self.raises(s_exc.BadTypeValu):
                await core.nodes(q)

    async def test_ast_condsetoper(self):
        async with self.getTestCore() as core:

            q = '$var=hehe $foo=unset [test:str=foo :$var*unset=heval]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'heval')

            q = '$var=hehe $foo=unset [test:str=foo :$var*unset=newp]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'heval')

            q = '$var=hehe $foo=unset [test:str=foo :$var*$foo=newp]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'heval')

            q = '$var=hehe $foo=always [test:str=foo :$var*$foo=yep]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'yep')

            q = '[test:str=foo -:hehe]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.none(nodes[0].get('hehe'))

            q = '$var=hehe $foo=never [test:str=foo :$var*$foo=yep]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.none(nodes[0].get('hehe'))

            q = '$var=hehe $foo=unset [test:str=foo :$var*$foo=heval]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'heval')

            with self.raises(s_exc.BadTypeValu):
                q = '$var=tick $foo=always [test:str=foo :$var*$foo=heval]'
                nodes = await core.nodes(q)

            q = '$var=tick $foo=always [test:str=foo :$var*$foo?=heval]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.none(nodes[0].get('tick'))

            q = '''
            $opts=({"tick": "unset", "hehe": "always"})
            [ test:str=foo
                :hehe*$opts.hehe=newv
                :tick*$opts.tick?=2020]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'newv')
            tick = nodes[0].get('tick')[1]
            self.nn(tick)

            q = '''
            $opts=({"tick": "never", "hehe": "unset"})
            [ test:str=foo
                :hehe*$opts.hehe=newp
                :tick*$opts.tick?=2020]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'newv')
            self.propeq(nodes[0], 'tick', tick)

            q = '$foo=always [test:str=foo :tick*$foo?=2021]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.ne(tick, nodes[0].get('tick'))

            with self.raises(s_exc.IsReadOnly):
                q = '[test:str=foo :hehe*unset=heval]'
                nodes = await core.nodes(q, opts={'readonly': True})

            with self.raises(s_exc.NoSuchProp):
                q = '[test:str=foo :newp*unset=heval]'
                nodes = await core.nodes(q)

            with self.raises(s_exc.StormRuntimeError):
                q = '$foo=newp [test:str=foo :hehe*$foo=heval]'
                nodes = await core.nodes(q)

    async def test_ast_condsetoper_minmax(self):

        y2018, y2019, y2020 = 1514764800000000, 1546300800000000, 1577836800000000
        y2021, y2022, y2023 = 1609459200000000, 1640995200000000, 1672531200000000

        async with self.getTestCore() as core:

            unkv = core.model.type('time').unksize
            futv = core.model.type('time').futsize
            unkd = core.model.type('duration').unkdura

            # a scalar prop keeps the extreme rather than overwriting
            nodes = await core.nodes('[ risk:vuln=(v0,) :exploited=2019 ] [ :exploited*max=2021 ]')
            self.propeq(nodes[0], 'exploited', y2021)

            nodes = await core.nodes('risk:vuln=(v0,) [ :exploited*max=2020 ]')
            self.propeq(nodes[0], 'exploited', y2021)

            nodes = await core.nodes('risk:vuln=(v0,) [ :exploited*min=2018 ]')
            self.propeq(nodes[0], 'exploited', y2018)

            nodes = await core.nodes('risk:vuln=(v0,) [ :exploited*min=2019 ]')
            self.propeq(nodes[0], 'exploited', y2018)

            # an unset prop takes the value
            nodes = await core.nodes('[ risk:vuln=(v1,) ] [ :exploited*max=2021 ]')
            self.propeq(nodes[0], 'exploited', y2021)

            # an unknown time is replaced by a real one, and never replaces one
            nodes = await core.nodes('[ risk:vuln=(v2,) :exploited="?" ] [ :exploited*max=2021 ]')
            self.propeq(nodes[0], 'exploited', y2021)

            nodes = await core.nodes('risk:vuln=(v2,) [ :exploited*max="?" ]')
            self.propeq(nodes[0], 'exploited', y2021)

            # the ival virts, which is what the operators exist for
            nodes = await core.nodes('[ inet:dns:a=(a0.com, 1.2.3.4) :seen=(2019, 2022) ] [ :seen.max*max=2023 ]')
            self.propeq(nodes[0], 'seen', (y2019, y2023, y2023 - y2019))

            nodes = await core.nodes('inet:dns:a=(a0.com, 1.2.3.4) [ :seen.max*max=2020 ]')
            self.propeq(nodes[0], 'seen', (y2019, y2023, y2023 - y2019))

            nodes = await core.nodes('inet:dns:a=(a0.com, 1.2.3.4) [ :seen.min*min=2018 ]')
            self.propeq(nodes[0], 'seen', (y2018, y2023, y2023 - y2018))

            nodes = await core.nodes('inet:dns:a=(a0.com, 1.2.3.4) [ :seen.min*min=2021 ]')
            self.propeq(nodes[0], 'seen', (y2018, y2023, y2023 - y2018))

            # matches Ival.merge: an unknown end is displaced, an ongoing end wins
            nodes = await core.nodes('[ inet:dns:a=(a1.com, 1.2.3.4) :seen=(2019, "?") ] [ :seen.max*max=2021 ]')
            self.propeq(nodes[0], 'seen', (y2019, y2021, y2021 - y2019))

            nodes = await core.nodes('[ inet:dns:a=(a2.com, 1.2.3.4) :seen=(2019, "*") ] [ :seen.max*max=2021 ]')
            self.eq(futv, nodes[0].get('seen')[1][1])

            # an end with no value reads as ? rather than being pinned to the other
            nodes = await core.nodes('[ inet:dns:a=(a3.com, 1.2.3.4) ] [ :seen.max*max=2021 ]')
            self.propeq(nodes[0], 'seen', (unkv, y2021, unkd))

            nodes = await core.nodes('[ inet:dns:a=(a4.com, 1.2.3.4) :seen.min=2022 :seen.max*max?=newp ]')
            self.propeq(nodes[0], 'seen', (y2022, unkv, unkd))

            # try oper skips a value that will not norm, without it raises
            nodes = await core.nodes('inet:dns:a=(a0.com, 1.2.3.4) [ :seen.max*max?=newp ]')
            self.propeq(nodes[0], 'seen', (y2018, y2023, y2023 - y2018))

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('inet:dns:a=(a0.com, 1.2.3.4) [ :seen.max*max=newp ]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('risk:vuln=(v0,) [ :exploited*max=newp ]')

            # the opers require a comparable type. the prop is resolved at runtime, so
            # this is not a syntax problem and a dynamic prop name reaches it the same way
            with self.raises(s_exc.BadArg):
                await core.nodes('[ risk:vuln=(v3,) :name=aaa ] [ :name*max=bbb ]')

            with self.raises(s_exc.BadArg):
                await core.nodes('[ test:str=foo ] [ :hehe*min=bar ]')

            with self.raises(s_exc.BadArg):
                await core.nodes('[ test:str=foo ] $p=hehe [ :$p*min=bar ]')

            # the try oper does not suppress it: a non-comparable prop type is a
            # modeling mistake rather than a value which failed to norm
            with self.raises(s_exc.BadArg):
                await core.nodes('[ test:str=foo ] $p=hehe [ :$p*min?=bar ]')

            # and it is reported ahead of the value, so a value which would also fail
            # to norm cannot mask it. the same value is skipped on a comparable prop
            with self.raises(s_exc.BadArg):
                await core.nodes('[ test:str=foo ] [ :hehe*min?=({"a": 1}) ]')

            nodes = await core.nodes('[ test:str=foo ] [ :tick*min?=({"a": 1}) ]')
            self.none(nodes[0].get('tick'))

            # and are reachable through a variable oper
            nodes = await core.nodes('$o=min risk:vuln=(v0,) [ :exploited*$o=2017 ]')
            self.propeq(nodes[0], 'exploited', 1483228800000000)

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('risk:vuln=(v0,) [ :exploited*max=2021 ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:dns:a=(a0.com, 1.2.3.4) [ :seen.max*max=2021 ]', opts={'readonly': True})

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('risk:vuln=(v0,) [ :newp*max=2021 ]')

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('inet:dns:a=(a0.com, 1.2.3.4) [ :seen.newp*max=2021 ]')

            # tag timestamps take the opers through the parenthesized tag name
            nodes = await core.nodes('[ inet:fqdn=t0.link +#rep.pub=(2019, 2022) ] [ +?#(rep.pub).max*max=2023 ]')
            self.eq((y2019, y2023, y2023 - y2019), nodes[0].getTag('rep.pub'))

            nodes = await core.nodes('inet:fqdn=t0.link [ +?#(rep.pub).max*max=2020 ]')
            self.eq((y2019, y2023, y2023 - y2019), nodes[0].getTag('rep.pub'))

            nodes = await core.nodes('inet:fqdn=t0.link [ +?#(rep.pub).min*min=2018 ]')
            self.eq((y2018, y2023, y2023 - y2018), nodes[0].getTag('rep.pub'))

            nodes = await core.nodes('inet:fqdn=t0.link [ +?#(rep.pub).min*min=2021 ]')
            self.eq((y2018, y2023, y2023 - y2018), nodes[0].getTag('rep.pub'))

            nodes = await core.nodes('inet:fqdn=t0.link [ +?#(rep.pub).max*max?=newp ]')
            self.eq((y2018, y2023, y2023 - y2018), nodes[0].getTag('rep.pub'))

            # an absent tag is created with the other end unknown
            nodes = await core.nodes('[ inet:fqdn=t1.link ] [ +?#(rep.pub).min*min=2019 ]')
            self.eq((y2019, unkv, unkd), nodes[0].getTag('rep.pub'))

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('inet:fqdn=t0.link [ +?#(rep.pub).newp*max=2021 ]')

    async def test_ast_condsetoper_unset_unknown(self):
        # *unset= reads an unknown time differently by design: on a scalar prop ? is
        # an assertion (it happened, undated) and counts as set, which is what
        # setBoolishTime relies on; on an ival end ? means the end has no value, so
        # it is filled. Both readings are load-bearing.
        y2019, y2020, y2022 = 1546300800000000, 1577836800000000, 1640995200000000

        async with self.getTestCore() as core:

            unkv = core.model.type('time').unksize

            nodes = await core.nodes('[ risk:vuln=(u0,) :exploited="?" ] [ :exploited*unset=2020 ]')
            self.propeq(nodes[0], 'exploited', unkv)

            nodes = await core.nodes('[ risk:vuln=(u1,) :exploited=2019 ] [ :exploited*unset=2020 ]')
            self.propeq(nodes[0], 'exploited', y2019)

            nodes = await core.nodes('[ inet:dns:a=(u2.com, 1.2.3.4) :seen=(2019, "?") ] [ :seen.max*unset=2020 ]')
            self.propeq(nodes[0], 'seen', (y2019, y2020, y2020 - y2019))

            nodes = await core.nodes('[ inet:dns:a=(u3.com, 1.2.3.4) :seen=(2019, 2022) ] [ :seen.max*unset=2020 ]')
            self.propeq(nodes[0], 'seen', (y2019, y2022, y2022 - y2019))

            # and on a tag timestamp, where the same ival reading applies
            nodes = await core.nodes('[ inet:fqdn=u4.link +#rep.pub=(2019, "?") ] [ +?#(rep.pub).max*unset=2020 ]')
            self.eq((y2019, y2020, y2020 - y2019), nodes[0].getTag('rep.pub'))

            nodes = await core.nodes('[ inet:fqdn=u5.link +#rep.pub=(2019, 2022) ] [ +?#(rep.pub).max*unset=2020 ]')
            self.eq((y2019, y2022, y2022 - y2019), nodes[0].getTag('rep.pub'))

            # *never= sets nothing on either
            nodes = await core.nodes('$o=never [ risk:vuln=(u6,) ] [ :exploited*$o=2020 ]')
            self.none(nodes[0].get('exploited'))

            nodes = await core.nodes('$o=never [ inet:dns:a=(u7.com, 1.2.3.4) ] [ :seen.max*$o=2020 ]')
            self.none(nodes[0].get('seen'))

            nodes = await core.nodes('$o=never [ inet:fqdn=u8.link ] [ +?#(rep.pub).max*$o=2020 ]')
            self.none(nodes[0].getTag('rep.pub'))

    async def test_ast_condsetoper_minmax_ismin_ismax(self):
        # the editor merges on top of a property set unless the norminfo says not to,
        # so a type carrying ismin/ismax would apply its own extreme after the oper
        # picked one and could invert it. reachable through an extended type.
        y2019, y2021 = 1546300800000000, 1609459200000000

        async with self.getTestCore() as core:

            await core.addType('_maxtime', 'time', {'ismax': True}, {})
            await core.addType('_mintime', 'time', {'ismin': True}, {})
            await core.addFormProp('test:str', '_maxt', ('_maxtime', {}), {})
            await core.addFormProp('test:str', '_mint', ('_mintime', {}), {})

            nodes = await core.nodes('[ test:str=m0 :_maxt=2021 ] [ :_maxt*min=2019 ]')
            self.propeq(nodes[0], '_maxt', y2019)

            nodes = await core.nodes('[ test:str=m1 :_mint=2019 ] [ :_mint*max=2021 ]')
            self.propeq(nodes[0], '_mint', y2021)

            # and the oper still keeps the extreme it names
            nodes = await core.nodes('test:str=m0 [ :_maxt*min=2021 ]')
            self.propeq(nodes[0], '_maxt', y2019)

    async def test_ast_condsetoper_minmax_renamed_virts(self):
        # an ival which renames its ends takes the opers under the renamed virts, and
        # rejects the canonical ones
        y2018, y2020, y2025 = 1514764800000000, 1577836800000000, 1735689600000000

        async with self.getTestCore() as core:

            await core.nodes('[ inet:service:platform=(r0,) :period=(2019, 2024) ]')

            nodes = await core.nodes('inet:service:platform=(r0,) [ :period.created*min=2018 ]')
            self.eq(y2018, nodes[0].get('period')[1][0])

            nodes = await core.nodes('inet:service:platform=(r0,) [ :period.created*min=2020 ]')
            self.eq(y2018, nodes[0].get('period')[1][0])

            nodes = await core.nodes('inet:service:platform=(r0,) [ :period.removed*max=2025 ]')
            self.eq(y2025, nodes[0].get('period')[1][1])

            nodes = await core.nodes('inet:service:platform=(r0,) [ :period.removed*max=2020 ]')
            self.eq(y2025, nodes[0].get('period')[1][1])
            self.ne(y2020, nodes[0].get('period')[1][1])

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('inet:service:platform=(r0,) [ :period.min*min=2018 ]')

    async def test_ast_tagvirt_errors(self):
        # the error arms of the tag timestamp virt sets. which arm catches depends on
        # whether the try is on the tag add (+?#) or on the oper (*max?=), so both
        # halves have to be exercised separately.
        y2019 = 1546300800000000

        async with self.getTestCore() as core:

            unkv = core.model.type('time').unksize
            unkd = core.model.type('duration').unkdura

            # try on the oper: a value which will not norm is skipped
            nodes = await core.nodes('[ inet:fqdn=w0.link +#rep.pub=(2019, "?") ] [ +#(rep.pub).min?=newp ]')
            self.eq((y2019, unkv, unkd), nodes[0].getTag('rep.pub'))

            # try on the tag add only: the bad value is skipped by the tag excignore
            nodes = await core.nodes('[ inet:fqdn=w1.link +#rep.pub=(2019, "?") ] [ +?#(rep.pub).max*max=newp ]')
            self.eq((y2019, unkv, unkd), nodes[0].getTag('rep.pub'))

            # no try anywhere: the bad value raises
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ inet:fqdn=w2.link +#rep.pub=(2019, "?") ] [ +#(rep.pub).max*max=newp ]')

            # a tag name which will not norm, ignored under the try tag add
            opts = {'vars': {'tag': 'a..b'}}
            nodes = await core.nodes('[ inet:fqdn=w3.link ] [ +?#($tag).max*max=2019 ]', opts=opts)
            self.len(1, nodes)
            self.eq([], nodes[0].getTagNames())

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ inet:fqdn=w4.link ] [ +#($tag).max*max=2019 ]', opts=opts)

            # a dotted tag name with a null variable segment raises past the excignore
            # computeTagArray applies to its list branch, so the caller has to catch it
            opts = {'vars': {'seg': None}}
            nodes = await core.nodes('[ inet:fqdn=w5.link ] [ +?#(rep.$seg).max*max=2019 ]', opts=opts)
            self.len(1, nodes)
            self.eq([], nodes[0].getTagNames())

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ inet:fqdn=w6.link ] [ +#(rep.$seg).max*max=2019 ]', opts=opts)

            # tags cannot go on runt nodes. the guard sits ahead of the try handling,
            # so it fires whether or not the tag add is a try
            with self.raises(s_exc.IsRuntForm):
                await core.nodes('syn:form=inet:fqdn [ +?#(rep.pub).max*max=2019 ]')

            with self.raises(s_exc.IsRuntForm):
                await core.nodes('syn:form=inet:fqdn [ +#(rep.pub).max*max=2019 ]')

            with self.raises(s_exc.IsRuntForm):
                await core.nodes('syn:form=inet:fqdn [ +#(rep.pub).min=2019 ]')

    async def test_ast_condsetoper_minmax_types(self):
        # the opers compare through the type, not with the python opers: hugenum
        # stores a decimal string whose storage order is not its compare order,
        # and a poly value must be compared by its concrete member type
        async with self.getTestCore() as core:

            nodes = await core.nodes('[ econ:purchase=(p0,) :price=10 ] [ :price*min=9 ]')
            self.propeq(nodes[0], 'price', '9')

            nodes = await core.nodes('[ econ:purchase=(p1,) :price=10 ] [ :price*max=9 ]')
            self.propeq(nodes[0], 'price', '10')

            nodes = await core.nodes('[ econ:purchase=(p2,) :price=2 ] [ :price*max=10 ]')
            self.propeq(nodes[0], 'price', '10')

            nodes = await core.nodes('[ econ:purchase=(p3,) ] [ :price*max=10 ]')
            self.propeq(nodes[0], 'price', '10')

            # a heterogeneous poly whose stored member type cannot be compared to the
            # new one raises, in both directions and for both opers, so the answer does
            # not depend on which way round the incomparable pair happens to sit
            await core.nodes('[ it:av:scan:result=(s0,) :target=vertex.link ]')
            await core.nodes('[ it:av:scan:result=(s1,) :target=1.2.3.4 ]')

            for oper in ('min', 'max'):
                with self.raises(s_exc.BadTypeValu):
                    await core.nodes(f'it:av:scan:result=(s0,) [ :target*{oper}=1.2.3.4 ]')

                with self.raises(s_exc.BadTypeValu):
                    await core.nodes(f'it:av:scan:result=(s1,) [ :target*{oper}=vertex.link ]')

                # and the try oper suppresses it, leaving the stored value alone
                nodes = await core.nodes(f'it:av:scan:result=(s0,) [ :target*{oper}?=1.2.3.4 ]')
                self.propeq(nodes[0], 'target', 'vertex.link')

                nodes = await core.nodes(f'it:av:scan:result=(s1,) [ :target*{oper}?=vertex.link ]')
                self.eq('1.2.3.4', nodes[0].repr('target'))

            # a same-member-type comparison still works
            nodes = await core.nodes('it:av:scan:result=(s1,) [ :target*min=1.2.3.3 ]')
            self.eq('1.2.3.3', nodes[0].repr('target'))

            # test:str:bar is the case where the stored member type DOES support '>'
            # but cannot take the new value, so the poly comparator builds nothing for
            # it and answers the same ambiguous False as an uncomparable type. that has
            # to reject too, or *max replaces the stored value while *min keeps it
            await core.nodes('[ test:str=h0 :bar={[ test:int=5 ]} ]')

            for oper in ('min', 'max'):
                with self.raises(s_exc.BadTypeValu):
                    await core.nodes(f'test:str=h0 [ :bar*{oper}=1.2.3.4 ]')

                nodes = await core.nodes(f'test:str=h0 [ :bar*{oper}?=1.2.3.4 ]')
                self.propeq(nodes[0], 'bar', 5)

            nodes = await core.nodes('test:str=h0 [ :bar*max={[ test:int=9 ]} ]')
            self.propeq(nodes[0], 'bar', 9)

            nodes = await core.nodes('test:str=h0 [ :bar*min={[ test:int=2 ]} ]')
            self.propeq(nodes[0], 'bar', 2)

    async def test_ast_tagvirtset_no_ival(self):
        # a tag with no timestamps reads as (None, None, None), which used to reach the
        # virt store path and raise a bare TypeError
        y2019 = 1546300800000000

        async with self.getTestCore() as core:

            unkv = core.model.type('time').unksize
            unkd = core.model.type('duration').unkdura

            nodes = await core.nodes('[ inet:fqdn=n0.link +#rep.pub ] [ +#(rep.pub).min=2019 ]')
            self.eq((y2019, unkv, unkd), nodes[0].getTag('rep.pub'))

            nodes = await core.nodes('[ inet:fqdn=n1.link +#rep.pub ] [ +#(rep.pub).max=2019 ]')
            self.eq((unkv, y2019, unkd), nodes[0].getTag('rep.pub'))

            nodes = await core.nodes('[ inet:fqdn=n2.link +#rep.pub ] [ +?#(rep.pub).min*min=2019 ]')
            self.eq((y2019, unkv, unkd), nodes[0].getTag('rep.pub'))

    async def test_ast_condsetoper_always_ival(self):
        # *always= on an ival prop, which the *min/*max work hoisted the oldv read
        # for. This does NOT exercise the Ival branch in EditCondPropSet: every prop
        # is a polyprop in 3.x, extended model ones included, so
        # isinstance(prop.type, s_types.Ival) is never true and the union asserted
        # below comes from node.set rather than from that branch.
        async with self.getTestCore() as core:
            nodes = await core.nodes('$o=always [ inet:dns:a=(z0.com, 1.2.3.4) :seen=(2019, 2020) ] [ :seen*$o=(2021, 2022) ]')
            self.eq(1546300800000000, nodes[0].get('seen')[1][0])

            # a gating oper decides whether the set happens, not what it stores, so on
            # a virt it has to land where a plain set lands. only the combining opers
            # pick a value and stop the editor merging over it.
            await core.addType('_maxtime', 'time', {'ismax': True}, {})
            await core.addFormProp('test:str', '_maxt', ('_maxtime', {}), {})

            nodes = await core.nodes('$o=always [ test:str=z1 :_maxt="2021/06/15" ] [ :_maxt.precision*$o=year ]')
            gated = (nodes[0].repr('_maxt'), nodes[0].repr('_maxt.precision'))

            nodes = await core.nodes('[ test:str=z2 :_maxt="2021/06/15" ] [ :_maxt.precision=year ]')
            self.eq(gated, (nodes[0].repr('_maxt'), nodes[0].repr('_maxt.precision')))

            # while a combining oper still overrides the type's own ismax merge
            nodes = await core.nodes('[ test:str=z3 :_maxt="2021/06/15" ] [ :_maxt*min="2019/01/01" ]')
            self.eq('2019-01-01T00:00:00Z', nodes[0].repr('_maxt'))

    async def test_ast_setmultioper(self):
        async with self.getTestCore() as core:

            nodes = await core.nodes('[ test:arrayprop="*" :ints=(1,) ]')
            self.propeq(nodes[0], 'ints', (1,))

            nodes = await core.nodes('test:arrayprop [ :ints++=([3, 4]) ]')
            self.propeq(nodes[0], 'ints', (1, 3, 4))

            nodes = await core.nodes('test:arrayprop [ :ints++=(null) ]')
            self.propeq(nodes[0], 'ints', (1, 3, 4))

            nodes = await core.nodes('test:arrayprop [ :ints--=(null) ]')
            self.propeq(nodes[0], 'ints', (1, 3, 4))

            nodes = await core.nodes('test:arrayprop [ :strs++=(foo, bar, baz) ]')
            self.propeq(nodes[0], 'strs', ('foo', 'bar', 'baz'))

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('test:arrayprop [ :ints++=(["newp", 5, 6]) ]')

            nodes = await core.nodes('test:arrayprop [ :ints?++=(["newp", 5, 6]) ]')
            self.propeq(nodes[0], 'ints', (1, 3, 4, 5, 6))

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('test:arrayprop [ :ints--=(["newp", 5, 6]) ]')

            nodes = await core.nodes('test:arrayprop [ :ints?--=(["newp", 5, 6, 7]) ]')
            self.propeq(nodes[0], 'ints', (1, 3, 4))

            nodes = await core.nodes('[ test:str=foo :polyarry++={[ test:str=bar ]} ]')
            self.propeq(nodes[0], 'polyarry', ('bar',))

            nodes = await core.nodes('test:str=foo  [ :polyarry++={[ test:str=baz test:str=faz ]} ]')
            self.propeq(nodes[0], 'polyarry', ('bar', 'baz', 'faz'))

            nodes = await core.nodes('test:str=foo  [ :polyarry--={ test:str=baz test:str=faz } ]')
            self.propeq(nodes[0], 'polyarry', ('bar',))

            await core.nodes('[ test:int=5 :types=(a, b) ]')
            nodes = await core.nodes('test:int=5 [ :types++=(d, c, d) ]')
            self.propeq(nodes[0], 'types', ('a', 'b', 'c', 'd'))

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('test:arrayprop [ :newp++=(["newp", 5, 6]) ]')

            badq = [
                'test:str [ :hehe++=([3, 4]) ]',
                'test:str [ :hehe?++=([3, 4]) ]',
                'test:str [ :hehe--=([3, 4]) ]',
                'test:str [ :hehe?--=([3, 4]) ]',
                'test:arrayprop [ :ints++=(3) ]',
                'test:arrayprop [ :ints?++=(3) ]',
                'test:arrayprop [ :ints--=(3) ]',
                'test:arrayprop [ :ints?--=(3) ]',
            ]

            for q in badq:
                with self.raises(s_exc.StormRuntimeError):
                    await core.nodes(q)

    async def test_ast_editparens(self):

        async with self.getTestCore() as core:

            q = '[(test:str=foo)]'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = '$val=zoo test:str=foo [(test:str=bar test:str=baz :hehe=$val)]'
            nodes = await core.nodes(q)
            self.len(3, nodes)

            # :hehe doesn't get applied to nodes incoming to editparens
            self.none(nodes[0].get('hehe'))
            self.propeq(nodes[1], 'hehe', 'zoo')
            self.propeq(nodes[2], 'hehe', 'zoo')

            with self.raises(s_exc.NoSuchForm):
                await core.nodes('[ (newp:newp=20 :hehe=10) ]')

            # Test for nonsensicalness
            q = 'test:str=baz [(test:str=:hehe +#visi)]'
            nodes = await core.nodes(q)

            self.eq(('test:str', 'baz'), nodes[0].ndef)
            self.eq(('test:str', 'zoo'), nodes[1].ndef)

            self.nn(nodes[1].getTag('visi'))
            self.none(nodes[0].getTag('visi'))

            nodes = await core.nodes('[ inet:ip=1.2.3.4 ]  [ (inet:dns:a=(vertex.link, $node.value) +#foo ) ]')
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))
            self.none(nodes[0].getTag('foo'))
            self.eq(nodes[1].ndef, ('inet:dns:a', (('inet:fqdn', 'vertex.link'), ('inet:ipv4', (4, 0x01020304)))))
            self.nn(nodes[1].getTag('foo'))

            # test nested
            nodes = await core.nodes('[ inet:fqdn=woot.com ( ps:person="*" :name=visi (entity:contact="*" +#foo )) ]')
            self.eq(nodes[0].ndef, ('inet:fqdn', 'woot.com'))

            self.eq(nodes[1].ndef[0], 'ps:person')
            self.propeq(nodes[1], 'name', 'visi')
            self.none(nodes[1].getTag('foo'))

            self.eq(nodes[2].ndef[0], 'entity:contact')
            self.nn(nodes[2].getTag('foo'))

            user = await core.auth.addUser('newb')
            with self.raises(s_exc.AuthDeny):
                await core.nodes('[ (inet:ip=1.2.3.4 :asn=20) ]', opts={'user': user.iden})

    async def test_subquery_yield(self):

        async with self.getTestCore() as core:
            q = '[test:comp=(10,bar)] { -> test:int}'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('test:comp', nodes[0].ndef[0])

            q = '[test:comp=(10,bar)] yield { -> test:int}'
            nodes = await core.nodes(q)
            self.len(2, nodes)
            kinds = [nodes[0].ndef[0], nodes[1].ndef[0]]
            self.sorteq(kinds, ['test:comp', 'test:int'])

    async def test_ast_var_in_tags(self):
        async with self.getTestCore() as core:
            q = '[test:str=foo +#base.tag1=(2014,?)]'
            await core.nodes(q)

            q = '$var=tag1 #base.$var'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = '$var=not #base.$var'
            nodes = await core.nodes(q)
            self.len(0, nodes)

            q = 'test:str $var=tag1 +#base.$var'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = 'test:str $var=tag1 +#base.$var@=2014'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = 'test:str $var=tag1 -> #base.$var'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = 'test:str $var=nope -> #base.$var'
            nodes = await core.nodes(q)
            self.len(0, nodes)

            q = 'test:str [+#base.tag1.foo] $var=tag1 -> #base.$var.*'
            nodes = await core.nodes(q)
            self.len(1, nodes)

            q = 'test:str $var=tag2 [+#base.$var]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.sorteq(nodes[0].getTagNames(), ('base', 'base.tag1', 'base.tag1.foo', 'base.tag2'))

            q = 'test:str $var=(11) [+#base.$var]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.sorteq(nodes[0].getTagNames(), ('base', 'base.11', 'base.tag1', 'base.tag1.foo', 'base.tag2'))
            q = '$foo=(null) [test:str=bar +?#base.$foo]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.len(0, nodes[0].getTags())

            with self.raises(s_exc.BadTypeValu) as err:
                q = '$foo=(null) [test:str=bar +#base.$foo]'
                await core.nodes(q)
            self.isin('Null value from var $foo', err.exception.errinfo.get('mesg'))

            q = 'function foo() { return() } [test:str=bar +?#$foo()]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.len(0, nodes[0].getTags())

            with self.raises(s_exc.BadTypeValu) as err:
                q = 'function foo() { return() } [test:str=bar +#$foo()]'
                nodes = await core.nodes(q)

    async def test_ast_backtick_tags(self):
        async with self.getTestCore() as core:

            nodes = await core.nodes('[test:int=1 +#`foo`]')
            self.true(nodes[0].hasTag('foo'))
            self.len(1, await core.nodes('test:int=1 +#`foo`'))
            self.none(await core.callStorm('test:int=1 return((#`foo`))'))

            nodes = await core.nodes('[test:int=2 +#`foo`.bar]')
            self.true(nodes[0].hasTag('foo.bar'))
            self.len(1, await core.nodes('test:int=2 +#`foo`.bar'))
            self.none(await core.callStorm('test:int=2 return((#`foo`.bar))'))

            nodes = await core.nodes('[test:int=3 +#foo.`bar`]')
            self.true(nodes[0].hasTag('foo.bar'))
            self.len(1, await core.nodes('test:int=3 +#foo.`bar`'))
            self.none(await core.callStorm('test:int=3 return((#foo.`bar`))'))

            nodes = await core.nodes('$bar=baz [test:int=4 +#`foo.{$bar}`]')
            self.true(nodes[0].hasTag('foo.baz'))
            self.len(1, await core.nodes('$bar=baz test:int=4 +#`foo.{$bar}`'))
            self.none(await core.callStorm('$bar=baz test:int=4 return((#`foo.{$bar}`))'))

            nodes = await core.nodes('$bar=baz.faz [test:int=5 +#`foo.{$bar}`]')
            self.true(nodes[0].hasTag('foo.baz.faz'))
            self.len(1, await core.nodes('$bar=baz.faz test:int=5 +#`foo.{$bar}`'))
            self.none(await core.callStorm('$bar=baz.faz test:int=5 return((#`foo.{$bar}`))'))

            nodes = await core.nodes('$bar=baz.faz [test:int=6 +#`foo.{$bar}`.nice]')
            self.true(nodes[0].hasTag('foo.baz.faz.nice'))
            self.len(1, await core.nodes('$bar=baz.faz test:int=6 +#`foo.{$bar}`.nice'))
            self.none(await core.callStorm('$bar=baz.faz test:int=6 return((#`foo.{$bar}`.nice))'))

            nodes = await core.nodes('$bar=baz.faz [test:int=7 +#cool.`foo.{$bar}`]')
            self.true(nodes[0].hasTag('cool.foo.baz.faz'))
            self.len(1, await core.nodes('$bar=baz.faz test:int=7 +#cool.`foo.{$bar}`'))
            self.none(await core.callStorm('$bar=baz.faz test:int=7 return((#cool.`foo.{$bar}`))'))

            nodes = await core.nodes('$bar=baz.faz [test:int=8 +#cool.`foo.{$bar}`=2025]')
            self.true(nodes[0].hasTag('cool.foo.baz.faz'))
            self.len(1, await core.nodes('$bar=baz.faz test:int=8 +#cool.`foo.{$bar}`'))
            self.nn(await core.callStorm('$bar=baz.faz test:int=8 return((#cool.`foo.{$bar}`))'))

    async def test_ast_var_in_deref(self):

        async with self.getTestCore() as core:

            self.none(await core.callStorm('$foo = (null) return($foo.bar.baz)'))

            q = '''
            $d = ({"foo": "bar", "bar": "baz", "baz": "biz"})
            for ($key, $val) in $d {
                [ test:str=$d.$key ]
            }
            '''
            nodes = await core.nodes(q)
            self.len(3, nodes)
            reprs = set(map(lambda n: n.repr(), nodes))
            self.eq(set(['bar', 'baz', 'biz']), reprs)

            q = '''
            $data = ({"foo": ({"bar": ({"woot": "final"}) }) })
            $varkey=woot
            [ test:str=$data.foo.bar.$varkey ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('final', nodes[0].repr())

            q = '''
            $bar = bar
            $car = car

            $f = var
            $g = tar
            $de = ({"car": $f, "zar": $g})
            $dd = ({"mar": $de})
            $dc = ({"bar": $dd})
            $db = ({"var": $dc})
            $foo = ({"woot": $db})
            [ test:str=$foo.woot.var.$bar.mar.$car ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('var', nodes[0].repr())

            q = '''
            $data = ({'vertex project': 'foobar'})
            $"spaced key" = 'vertex project'
            [ test:str = $data.$"spaced key" ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('foobar', nodes[0].repr())

            q = '''
            $data = ({'bar baz': "woot"})
            $'new key' = 'bar baz'
            [ test:str=$data.$'new key' ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('woot', nodes[0].repr())

            q = '''
            $bottom = ({"lastkey": "synapse"})
            $subdata = ({'bar baz': $bottom})
            $data = ({"vertex": $subdata})
            $'new key' = 'bar baz'
            $'over key' = vertex
            [ test:str=$data.$'over key'.$"new key".lastkey ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq('synapse', nodes[0].repr())

            q = '''
            $data = ({"foo": "bar"})
            $key = nope
            [ test:str=$data.$key ]
            '''
            mesgs = await core.stormlist(q)
            errs = [m[1] for m in mesgs if m[0] == 'err']
            self.eq(errs[0][0], 'BadTypeValu')

    async def test_ast_array_pivot(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('[ test:arrayprop="*" :ints=(1, 2, 3) :strs="foo,bar,baz" :strsnosplit=(a,b,c) ]')
            self.len(1, nodes)

            # Check that subs were added
            nodes = await core.nodes('test:int=1')
            self.len(1, nodes)
            nodes = await core.nodes('test:int=2')
            self.len(1, nodes)
            nodes = await core.nodes('test:int=3')
            self.len(1, nodes)
            nodes = await core.nodes('test:str=foo')
            self.len(1, nodes)
            nodes = await core.nodes('test:str=c')
            self.len(1, nodes)

            nodes = await core.nodes('test:arrayprop -> *')
            self.len(9, nodes)

            nodes = await core.nodes('test:arrayprop -> test:int')
            self.len(3, nodes)

            nodes = await core.nodes('test:arrayprop:ints -> test:int')
            self.len(3, nodes)

            nodes = await core.nodes('test:arrayprop:ints :ints -> test:int')
            self.len(3, nodes)

            nodes = await core.nodes('test:arrayprop:ints :ints -> *')
            self.len(3, nodes)

            nodes = await core.nodes('test:arrayprop:ints -> *')
            self.len(9, nodes)

            nodes = await core.nodes('test:arrayprop :ints -> *')
            self.len(3, nodes)

            nodes = await core.nodes('test:int=1 <- * +test:arrayprop')
            self.len(1, nodes)

            nodes = await core.nodes('test:int=2 -> test:arrayprop')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'test:arrayprop')

            nodes = await core.nodes('test:str=bar -> test:arrayprop')
            self.len(1, nodes)

            # This should work...
            nodes = await core.nodes('test:str=bar -> test:arrayprop:strs')
            self.len(1, nodes)

            nodes = await core.nodes('test:str=b -> test:arrayprop:strsnosplit')
            self.len(1, nodes)

            nodes = await core.nodes('[ test:guid=* :size=2 ]')
            self.len(1, nodes)

            nodes = await core.nodes('test:guid:size=2 :size -> test:arrayprop:ints')
            self.len(1, nodes)

            fork = await core.view.fork()
            forkiden = fork.get('iden')

            await core.nodes('[ test:arrayprop=(othr,) ]')
            await core.nodes('[ test:arrayprop=(self,) :children={[ test:arrayprop=(self,) test:arrayprop=(othr,) ]} ]', opts={'view': forkiden})
            nodes = await core.nodes('test:arrayprop=(self,) -> *', opts={'view': forkiden})
            self.len(1, nodes)

            await core.nodes('test:arrayprop=(othr,) | delnode')
            nodes = await core.nodes('test:arrayprop=(self,) -> *', opts={'view': forkiden})
            self.len(0, nodes)

    async def test_ast_pivot_ndef(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('[ test:str=foo :bar={[test:int=5]} ]')
            nodes = await core.nodes('test:str -> test:int')
            self.eq(nodes[0].ndef, ('test:int', 5))

            nodes = await core.nodes('[ test:str=bar :bar={[inet:fqdn=woot.com]} ]')
            self.len(1, nodes)

            # test a reverse poly pivot
            nodes = await core.nodes('inet:fqdn=woot.com -> test:str')
            self.len(1, nodes)
            self.eq('test:str', nodes[0].ndef[0])

            await core.nodes('[ test:str=ndefs :polyarry={[it:dev:int=1 it:dev:int=2]} ]')
            await core.nodes('test:str=ndefs [ :polyarry += {[inet:fqdn=woot.com]} ]')
            self.len(1, nodes)

            nodes = await core.nodes('it:dev:int=1 -> test:str:polyarry')
            self.len(1, nodes)
            self.eq('ndefs', nodes[0].ndef[1])
            self.sorteq(nodes[0].getNodeRefs(), [
                ('polyarry', ('it:dev:int', 1)),
                ('polyarry', ('it:dev:int', 2)),
                ('polyarry', ('inet:fqdn', 'woot.com'))
            ])

            nodes = await core.nodes('[ test:str = norefs ]')
            self.eq(nodes[0].getNodeRefs(), [])

            self.len(1, await core.nodes('it:dev:int=1 -> test:str'))
            self.len(3, await core.nodes('test:str=ndefs -> *'))
            self.len(2, await core.nodes('test:str=ndefs -> it:dev:int'))
            self.len(3, await core.nodes('test:str=ndefs :polyarry -> *'))
            self.len(2, await core.nodes('test:str=ndefs :polyarry -> it:dev:int'))

            await core.nodes('[ entity:contributed=* :actor={[ ps:person=* ]} ]')
            nodes = await core.nodes('ps:person <- *')
            self.len(1, nodes)
            self.eq('entity:contributed', nodes[0].ndef[0])
            await core.nodes('entity:contributed [ -:actor ]')
            self.len(0, await core.nodes('ps:person <- *'))

    async def test_ast_pivot(self):
        # a general purpose pivot test. come on in!
        async with self.getTestCore() as core:
            self.len(0, await core.nodes('[ inet:ip=1.2.3.4 ] :asn -> *'))
            self.len(0, await core.nodes('[ inet:ip=1.2.3.4 ] :foo -> *'))
            self.len(0, await core.nodes('[ inet:ip=1.2.3.4 ] :asn -> inet:asn'))

            q = '''[
                it:log:event=(event,)
                it:exec:query=(query,)
                it:exec:screenshot=(screenshot,)
                :host=(host,) as it:host

                it:exec:screenshot=(nohost,)

                inet:dns:a=(vertex.link, 1.2.3.4)
                inet:dns:aaaa=(vertex.link, 1::)
                inet:dns:mx=(vertex.link, foo.com)
                inet:dns:ns=(vertex.link, bar.com)
            ]'''
            await core.nodes(q)

            self.len(3, await core.nodes('it:host=(host,) -> it:host:event'))
            self.len(3, await core.nodes('it:host=(host,) -> it:host:event:host'))
            self.len(3, await core.nodes('it:log:event=(event,) :host -> it:host:event:host'))

            self.len(4, await core.nodes('inet:fqdn=vertex.link -> inet:dns*'))
            self.len(4, await core.nodes('inet:fqdn=vertex.link -> inet:dns:*'))
            self.len(2, await core.nodes('inet:fqdn=vertex.link -> inet:dns:a*'))
            self.len(2, await core.nodes('inet:fqdn=vertex.link -> (inet:dns:a, inet:dns:mx)'))
            self.len(1, await core.nodes('$form=inet:dns:a inet:fqdn=vertex.link -> $form'))
            self.len(4, await core.nodes('$form=inet:dns:* inet:fqdn=vertex.link -> $form'))
            self.len(2, await core.nodes('$form=(inet:dns:a, inet:dns:mx) inet:fqdn=vertex.link -> $form'))

            self.len(5, await core.nodes('inet:fqdn=vertex.link -+> inet:dns*'))
            self.len(5, await core.nodes('inet:fqdn=vertex.link -+> inet:dns:*'))
            self.len(3, await core.nodes('inet:fqdn=vertex.link -+> inet:dns:a*'))
            self.len(3, await core.nodes('inet:fqdn=vertex.link -+> (inet:dns:a, inet:dns:mx)'))
            self.len(2, await core.nodes('$form=inet:dns:a inet:fqdn=vertex.link -+> $form'))
            self.len(5, await core.nodes('$form=inet:dns:* inet:fqdn=vertex.link -+> $form'))
            self.len(3, await core.nodes('$form=(inet:dns:a, inet:dns:mx) inet:fqdn=vertex.link -+> $form'))

            self.len(2, await core.nodes('inet:fqdn=vertex.link :zone -> (inet:dns:a:fqdn, inet:dns:mx:fqdn)'))
            self.len(2, await core.nodes('$prop=fqdn $targ=inet:fqdn inet:dns:a* :$prop -> $targ'))

            self.len(1, await core.nodes('$form=inet:dns:a:fqdn inet:fqdn=vertex.link :zone -> $form'))

            self.len(3, await core.nodes('inet:fqdn=vertex.link :zone -+> (inet:dns:a:fqdn, inet:dns:mx:fqdn)'))
            self.len(2, await core.nodes('$form=inet:dns:a:fqdn inet:fqdn=vertex.link :zone -+> $form'))

            await core.nodes('inet:fqdn=vertex.link [ +(refs)> { inet:dns:* } ]')

            self.len(4, await core.nodes('inet:fqdn=vertex.link -(refs)> inet:dns*'))
            self.len(4, await core.nodes('inet:fqdn=vertex.link -(refs)> inet:dns:*'))
            self.len(2, await core.nodes('inet:fqdn=vertex.link -(refs)> inet:dns:a*'))

            await core.nodes('inet:fqdn=vertex.link [ <(refs)+ { inet:dns:* } ]')

            self.len(4, await core.nodes('inet:fqdn=vertex.link <(refs)- inet:dns*'))
            self.len(4, await core.nodes('inet:fqdn=vertex.link <(refs)- inet:dns:*'))
            self.len(2, await core.nodes('inet:fqdn=vertex.link <(refs)- inet:dns:a*'))

            await core.nodes('it:host=(host,) [ +(refs)> { it:host:event:host } ]')

            self.len(3, await core.nodes('it:host=(host,) -(refs)> it:host:event'))

            await core.nodes('it:host=(host,) [ <(refs)+ { it:host:event:host } ]')

            self.len(3, await core.nodes('it:host=(host,) <(refs)- it:host:event'))
            self.len(3, await core.nodes('it:host:event +it:host:event:host'))
            self.len(3, await core.nodes('.created +it:host:event:host=(host,)'))

            self.len(0, await core.nodes('it:host +inet:fqdn:zone'))
            self.len(1, await core.nodes('.created +inet:fqdn:zone=vertex.link'))

            self.len(4, await core.nodes('[ inet:ip=1.2.3.4/30 ]'))

            self.len(1, await core.nodes('[ it:network=* :net=1.2.3.4-1.2.3.7 ]'))

            self.len(5, await core.nodes('it:network :net -> *'))
            self.len(4, await core.nodes('it:network :net -> inet:ip'))

            self.len(1, await core.nodes('[ test:str=foo :net=1.2.3.4/30 ]'))

            self.len(5, await core.nodes('test:str=foo :net -> *'))
            self.len(4, await core.nodes('test:str=foo :net -> inet:ip'))

            self.len(6, await core.nodes('inet:net=1.2.3.4/30 -> *'))
            self.len(6, await core.nodes('inet:net=1.2.3.4/30 -> inet:ip'))

            q = 'inet:ip=1.2.3.4/30 $addr=$node.repr() [( inet:http:request=($addr,) :server=$addr )]'
            self.len(8, await core.nodes(q))

            self.len(4, await core.nodes('inet:net=1.2.3.4/30 -> inet:http:request:server.ip'))
            self.len(4, await core.nodes('test:str=foo :net -> inet:http:request:server.ip'))

            self.len(5, await core.nodes('inet:net=1.2.3.4/30', opts={'graph': {'refs': True}}))

            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('it:host:event +it:host:event:host>5')

            with self.raises(s_exc.NoSuchForm):
                await core.nodes('it:host:event +newp:*')

            with self.raises(s_exc.NoSuchForm):
                await core.nodes('inet:fqdn=vertex.link -> newp:*')

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('inet:fqdn=vertex.link -> (newp:newp, newp:newp)')

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('inet:fqdn=vertex.link :zone -> newp:newp')

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('inet:fqdn=vertex.link :zone -> (newp:newp, newp:newp)')

            with self.raises(s_exc.NoSuchForm):
                await core.nodes('inet:fqdn=vertex.link -(refs)> newp:*')

    async def test_ast_pivot_prop_valu(self):
        # an explicit ":prop -> form" pivot falls back to norming the value as the
        # destination type so disparate types which share values may be joined.
        async with self.getTestCore() as core:

            q = '''[
                test:str=hehe
                    :poly={[ test:str=Haha ]}
                    :polyarry={[ test:str=Haha ]}
            ]'''
            await core.nodes(q)
            await core.nodes('[ test:lowstr=haha test:int=1234 ]')

            # the value references the destination form directly
            nodes = await core.nodes('test:str=hehe :poly -> test:str')
            self.eq([('test:str', 'Haha')], [n.ndef for n in nodes])

            # test:lowstr is a different form which norms the same value
            nodes = await core.nodes('test:str=hehe :poly -> test:lowstr')
            self.eq([('test:lowstr', 'haha')], [n.ndef for n in nodes])

            # a value which is not valid for the destination type is skipped
            self.len(0, await core.nodes('test:str=hehe :poly -> test:int'))

            # ...and the same for an array of poly values
            nodes = await core.nodes('test:str=hehe :polyarry -> test:str')
            self.eq([('test:str', 'Haha')], [n.ndef for n in nodes])

            nodes = await core.nodes('test:str=hehe :polyarry -> test:lowstr')
            self.eq([('test:lowstr', 'haha')], [n.ndef for n in nodes])

            self.len(0, await core.nodes('test:str=hehe :polyarry -> test:int'))

    async def test_ast_valueas(self):

        async with self.getTestCore() as core:

            # editpropset with value cast
            nodes = await core.nodes('[test:str=foo :poly=5 as test:str]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'poly', '5', type='test:str')

            # editpropset with variable type
            nodes = await core.nodes('$t=test:str [test:str=bar :poly=10 as $t]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'poly', '10', type='test:str')

            # editpropset with try-set on bad cast (no error)
            nodes = await core.nodes('[test:str=baz :tick?=notanint as test:int]')
            self.len(1, nodes)
            self.none(nodes[0].get('tick'))

            # relpropcond with property cast
            await core.nodes('[test:str=castme :poly=42 as test:str]')
            nodes = await core.nodes('test:str=castme +:poly as test:str = 42')
            self.len(1, nodes)

            # relpropcond with variable type
            nodes = await core.nodes('$t=test:str test:str=castme +:poly as $t = 42')
            self.len(1, nodes)

            # a filter which may hint the lift compares the cast value
            await core.nodes('[test:str=fqdncast :hehe=www.foo.com]')
            nodes = await core.nodes('test:str +:hehe as inet:fqdn = WWW.FOO.COM')
            self.len(1, nodes)

            # valueas with a poly target type
            nodes = await core.nodes('[test:str=polycast :poly=42 as test:poly]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'poly', 42, type='test:int')

            # relprop cast to poly type
            await core.nodes('[test:str=polyfilter :poly=42 as test:int]')
            nodes = await core.nodes('test:str=polyfilter +:poly as test:poly=42')
            self.len(1, nodes)

            # backward compat - pivot as
            await core.nodes('[test:comp=(127,newp)] [test:comp=(127,127)]')
            mesgs = await core.stormlist('test:comp :haha as test:str -> test:str')
            nodes = [m for m in mesgs if m[0] == 'node']
            self.len(0, [m for m in mesgs if m[0] == 'warn'])

            # backward compat - "as" as literal value
            nodes = await core.nodes('[test:str=foo :hehe=as]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'as')

            # error - bad cast returns undef, EditPropSet raises BadTypeValu
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[test:str=foo :hehe=notavalidint as test:int]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('$foo=notavalidint as test:int [test:str=foo :hehe=$foo]')

            # error - bad type name
            with self.raises(s_exc.NoSuchType):
                await core.nodes('[test:str=foo :hehe=5 as nosuch:type]')

            # a value that cannot norm as the cast type yields undef, so the
            # filter/pivot matches nothing rather than raising
            await core.nodes('[test:str=ascast :poly=hello as test:str]')
            self.len(0, await core.nodes('test:str=ascast +:poly as test:int=1'))
            self.len(0, await core.nodes('test:str=ascast :poly as test:int -> *'))

            # accessing an unset array prop yields undef, so a pivot/filter on it matches nothing
            await core.nodes('[test:str=bare]')
            self.len(0, await core.nodes('test:str=bare :inhstrarry -> *'))
            self.len(0, await core.nodes('test:str=bare +:inhstrarry*[=foo]'))

            # the value cast may be applied to a single element inside a value
            # tuple; casting to a field's type matches the bare form. The left
            # side must be a delimited value ($var/quoted), not a bare word (a
            # bare word would swallow the "as" as literal text).
            bybare = await core.nodes('[test:comp=(10, foo)]')
            bycast = await core.nodes('$v=foo [test:comp=(10, $v as test:lower)]')
            self.len(1, bycast)
            self.eq(bybare[0].nid, bycast[0].nid)

            # in-tuple cast with the type name supplied via a variable
            nodes = await core.nodes('$b=bar $t=test:lower [test:comp=(11, $b as $t)]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'haha', 'bar')

            # the cast type may also be a format string (top level and in-tuple)
            nodes = await core.nodes('$t=str [test:str=fmt :poly=(5) as `test:{$t}`]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'poly', '5', type='test:str')

            nodes = await core.nodes('$b=baz $t=lower [test:comp=(12, $b as `test:{$t}`)]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'haha', 'baz')

            # a per-element cast lets a guid-form comp field take a reference and
            # materializes the referenced node; identity matches a subquery ref.
            iden = 'a' * 32
            opts = {'vars': {'cert': iden}}
            cast = await core.nodes('[inet:tls:servercert=(tcp://1.2.3.4:443, $cert as crypto:x509:cert)]', opts=opts)
            self.len(1, cast)
            self.eq(cast[0].get('cert'), ('crypto:x509:cert', iden))
            ref = await core.nodes('inet:tls:servercert=(tcp://1.2.3.4:443, {[crypto:x509:cert=$cert]})', opts=opts)
            self.len(1, ref)
            self.eq(ref[0].nid, cast[0].nid)
            self.len(1, await core.nodes('crypto:x509:cert', opts=opts))

            # a bad cast value inside a tuple raises like the top-level cast
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('$x=notanint [test:comp=($x as test:int, foo)]')

    async def test_ast_lift(self):

        async with self.getTestCore() as core:

            await core.addTagProp('_score', ('int', {}), {})

            q = '''[
                it:log:event=(event,)
                it:exec:query=(query,)
                it:exec:screenshot=(screenshot,)
                :host=(host,) as it:host

                it:exec:screenshot=(nohost,)

                (inet:dns:a=(vertex.link, 1.2.3.4) +#bar:_score=4)
                (inet:dns:aaaa=(vertex.link, 1::) +#bar:_score=2)
                (inet:dns:mx=(vertex.link, foo.com) +#bar:_score=3)
                (inet:dns:ns=(vertex.link, bar.com) +#bar:_score=1)
                +#foo:_score=5
            ]'''
            await core.nodes(q)

            self.len(4, await core.nodes('it:host:event'))
            self.len(4, await core.nodes('it:host:event#foo'))
            self.len(4, await core.nodes('it:host:event#foo:_score=5'))
            self.len(3, await core.nodes('it:host:event:host'))
            self.len(3, await core.nodes('it:host:event:host=(host,)'))

            self.len(4, await core.nodes('.created +it:host:event'))
            self.len(3, await core.nodes('.created +it:host:event:host'))

            self.len(4, await core.nodes('it:host:event.created'))
            self.len(4, await core.nodes('it:host:event.created>2000-01-01'))
            self.len(0, await core.nodes('it:host:event.created<2000-01-01'))

            self.len(4, await core.nodes('inet:dns*'))
            self.len(4, await core.nodes('inet:dns:*'))
            self.len(2, await core.nodes('inet:dns:a*'))

            self.len(4, await core.nodes('inet:dns*#foo'))
            self.len(4, await core.nodes('inet:dns:*#foo'))
            self.len(2, await core.nodes('inet:dns:a*#foo'))

            self.len(4, await core.nodes('inet:dns*#foo:_score'))
            self.len(4, await core.nodes('inet:dns:*#foo:_score'))
            self.len(2, await core.nodes('inet:dns:a*#foo:_score'))

            self.len(4, await core.nodes('inet:dns*#foo:_score=5'))
            self.len(4, await core.nodes('inet:dns:*#foo:_score=5'))
            self.len(2, await core.nodes('inet:dns:a*#foo:_score=5'))

            lval = 0
            for node in await core.nodes('inet:dns*#bar:_score'):
                valu = node.getTagProp('bar', '_score')
                self.gt(valu, lval)
                lval = valu

            lval = 0
            for node in await core.nodes('inet:dns*#bar:_score>0'):
                valu = node.getTagProp('bar', '_score')
                self.gt(valu, lval)
                lval = valu

            self.len(4, await core.nodes('.created +inet:dns*'))
            self.len(4, await core.nodes('.created +inet:dns:*'))
            self.len(2, await core.nodes('.created +inet:dns:a*'))

            with self.raises(s_exc.NoSuchForm):
                await core.nodes('newp:*')

            with self.raises(s_exc.NoSuchForm):
                await core.nodes('newp:*#foo')

            with self.raises(s_exc.NoSuchForm):
                await core.nodes('newp:*#foo:score')

            q = '''[
                (test:hasiface=foo :names=(foo, bar))
                (test:hasiface=bar :names=(foo, baz))
                (test:hasiface=baz :names=(foobar, baz))
            ]
            '''
            await core.nodes(q)

            self.len(2, await core.nodes('test:interface:names*[=foo]'))
            self.len(3, await core.nodes('test:interface:names*[^=foo]'))

            await core.nodes('[ test:hasiface=foo :sandbox:file=* as file:bytes ]')
            self.len(1, await core.nodes('test:hasiface:sandbox:file'))
            self.len(1, await core.nodes('test:interface:sandbox:file'))
            self.len(1, await core.nodes('inet:proto:request:sandbox:file'))

            self.len(1, await core.nodes('[ test:hasiface=* :sandbox:file=(host,) as file:bytes ]'))
            self.len(1, await core.nodes('test:hasiface:sandbox:file=(host,)'))
            self.len(1, await core.nodes('test:interface:sandbox:file=(host,)'))
            self.len(1, await core.nodes('inet:proto:request:sandbox:file=(host,)'))

    async def test_ast_edge_walknjoin(self):

        async with self.getTestCore() as core:

            await core.nodes('[test:str=foo :hehe=bar +(refs)> { [ test:str=baz ] }]')

            nodes = await core.nodes('test:str=foo --+> *')
            self.len(2, nodes)
            self.eq(('test:str', 'foo'), nodes[0].ndef)
            self.eq(('test:str', 'baz'), nodes[1].ndef)

            nodes = await core.nodes('test:str=baz <+-- *')
            self.len(2, nodes)
            self.eq(('test:str', 'baz'), nodes[0].ndef)
            self.eq(('test:str', 'foo'), nodes[1].ndef)

            nodes = await core.nodes('test:str=foo -(refs)+> *')
            self.len(2, nodes)
            self.eq(('test:str', 'foo'), nodes[0].ndef)
            self.eq(('test:str', 'baz'), nodes[1].ndef)

            nodes = await core.nodes('test:str=baz <+(refs)- *')
            self.len(2, nodes)
            self.eq(('test:str', 'baz'), nodes[0].ndef)
            self.eq(('test:str', 'foo'), nodes[1].ndef)

            opts = {'vars': {'verbs': ('_coffeeone', '_coffeetwo', '_coffeethree')}}
            await core.nodes('for $verb in $verbs { $lib.model.ext.addEdge(*, $verb, *, ({})) }', opts=opts)

            await core.nodes('test:str=foo [ +(_coffeeone)> { [ test:str=arabica ] } ]')
            await core.nodes('test:str=foo [ +(_coffeetwo)> { [ test:str=robusta ] } ]')
            await core.nodes('[ test:int=28 +(_coffeethree)> { test:str=arabica } ]')

            nodes = await core.nodes('test:str=foo -((_coffeeone, _coffeetwo))+> *')
            self.len(3, nodes)
            self.eq(('test:str', 'foo'), nodes[0].ndef)
            self.eq(('test:str', 'arabica'), nodes[1].ndef)
            self.eq(('test:str', 'robusta'), nodes[2].ndef)

            opts = {'vars': {'verbs': ('_stuff', '_other', '_wat', '_place')}}
            await core.nodes('for $verb in $verbs { $lib.model.ext.addEdge(*, $verb, *, ({})) }', opts=opts)

            await core.nodes('[test:str=neato :hehe=haha +(_stuff)> { [inet:ip=1.2.3.0/24] }]')
            await core.nodes('[test:str=burrito :hehe=stuff <(_stuff)+ { test:str=baz }]')
            await core.nodes('test:str=neato [ <(_other)+ { test:str=foo } ]')

            nodes = await core.nodes('$edge=_stuff test:str=neato -($edge)+> *')
            self.len(257, nodes)
            self.eq(('test:str', 'neato'), nodes[0].ndef)
            for n in nodes[1:]:
                self.eq('inet:ip', n.ndef[0])

            nodes = await core.nodes('test:str=neato | tee { --+> * } { <+(_other)- * }')
            self.len(259, nodes)
            self.eq(('test:str', 'neato'), nodes[0].ndef)
            self.eq(('test:str', 'foo'), nodes[-1].ndef)
            self.eq(('test:str', 'neato'), nodes[-2].ndef)

            for n in nodes[1:257]:
                self.eq('inet:ip', n.ndef[0])

            await core.nodes('test:str=foo [ +(_wat)> {[test:int=12]}]')

            nodes = await core.nodes('test:str=foo -(_other)+> test:str')
            self.len(2, nodes)
            self.eq(('test:str', 'foo'), nodes[0].ndef)
            self.eq(('test:str', 'neato'), nodes[1].ndef)

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str=neato --+> test:str')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str <+-- test:str')

            nodes = await core.nodes('test:str=foo -(*)+> test:str')
            self.len(5, nodes)
            self.eq(('test:str', 'foo'), nodes[0].ndef)
            ndefs = [n.ndef for n in nodes[1:]]
            self.isin(('test:str', 'arabica'), ndefs)
            self.isin(('test:str', 'robusta'), ndefs)
            self.isin(('test:str', 'baz'), ndefs)
            self.isin(('test:str', 'neato'), ndefs)
            self.notin(('test:int', 12), ndefs)

            nodes = await core.nodes('test:str=foo -(*)+> *')
            self.len(6, nodes)
            self.eq(('test:str', 'foo'), nodes[0].ndef)
            ndefs = [n.ndef for n in nodes[1:]]
            self.isin(('test:int', 12), ndefs)

            nodes = await core.nodes('test:str=arabica <+(*)- test:str')
            self.len(2, nodes)
            self.eq(('test:str', 'arabica'), nodes[0].ndef)
            self.eq(('test:str', 'foo'), nodes[1].ndef)

            nodes = await core.nodes('test:str=arabica <+(*)- *')
            self.len(3, nodes)
            self.eq(('test:str', 'arabica'), nodes[0].ndef)
            ndefs = [n.ndef for n in nodes[1:]]
            self.isin(('test:str', 'foo'), ndefs)
            self.isin(('test:int', 28), ndefs)

            await core.nodes('test:str=arabica [ <(_place)+ { [ test:str=coffeebar] } ]')
            nodes = await core.nodes('test:str=arabica <+((_place, _coffeeone))- *')
            self.len(3, nodes)
            self.eq(('test:str', 'arabica'), nodes[0].ndef)
            self.eq(('test:str', 'coffeebar'), nodes[1].ndef)
            self.eq(('test:str', 'foo'), nodes[2].ndef)

    async def test_ast_lift_filt_array(self):

        async with self.getTestCore() as core:

            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:arrayprop:ints*[^=asdf]')

            with self.raises(s_exc.BadTypeDef):
                await core.addFormProp('test:int', '_hehe', ('newp', {}), {'array': {}})

            with self.raises(s_exc.BadPropDef):
                await core.addTagProp('_array', ('array', {'type': 'int'}), {})

            await core.addFormProp('test:int', '_hehe', ('int', {}), {'array': {}})
            nodes = await core.nodes('[ test:int=9999 :_hehe=(1, 2, 3) ]')
            self.len(1, nodes)
            nodes = await core.nodes('test:int=9999 :_hehe -> *')
            self.len(0, nodes)
            await core.nodes('test:int=9999 | delnode')
            await core.delFormProp('test:int', '_hehe')

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('test:arrayprop:newp*[^=asdf]')

            # Array lift/filter syntax against a non-array prop is a
            # comparator/type mismatch, not a bad value -- both the lift
            # (LiftByArray) and filter (RelPropCond) forms raise BadCmprType.
            with self.raises(s_exc.BadCmprType) as exc:
                await core.nodes('test:comp:hehe*[^=asdf]')
            self.isin('Array syntax is invalid on non array type', exc.exception.get('mesg'))

            await core.nodes('[ test:comp=(10,asdf) ]')

            with self.raises(s_exc.BadCmprType) as exc:
                await core.nodes('test:comp +:hehe*[^=asdf]')
            self.isin('Array filter syntax is invalid for non-array prop', exc.exception.get('mesg'))

            # The virtual-property array-lift variant (LiftByArrayVirt,
            # prop*[.virt cmpr valu]) has the same non-array guard.
            with self.raises(s_exc.BadCmprType) as exc:
                await core.nodes('test:comp:hehe*[.min^=asdf]')
            self.isin('Array syntax is invalid on non array type', exc.exception.get('mesg'))

            nodes = await core.nodes('[ test:arrayprop="*" :ints=(1, 2, 3) ]')
            nodes = await core.nodes('[ test:arrayprop="*" :ints=(100, 101, 102) ]')
            nodes = await core.nodes('test:arrayprop +:ints=([1,2,3])')
            self.len(1, nodes)

            nodes = await core.nodes('test:arrayprop:ints=([1,2,3])')
            self.len(1, nodes)

            with self.raises(s_exc.NoSuchProp):
                await core.nodes('test:arrayprop +:newp*[^=asdf]')

            nodes = await core.nodes('test:arrayprop:ints*[=3]')
            self.len(1, nodes)
            self.eq(nodes[0].repr('ints'), ('1', '2', '3'))

            nodes = await core.nodes('test:arrayprop:ints*[ range=(50,100) ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'ints', (100, 101, 102))

            nodes = await core.nodes('test:arrayprop +:ints*[ range=(50,100) ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'ints', (100, 101, 102))

            nodes = await core.nodes('test:arrayprop:ints=(1, 2, 3) | limit 1 | [ -:ints ]')
            self.len(1, nodes)

            # test filter case where field is None
            nodes = await core.nodes('test:arrayprop +:ints*[=100]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'ints', (100, 101, 102))

            # a non-unique ival array lifts the same nodes it filters, including the '?' and '*' sentinels
            await core.addFormProp('test:str', '_ivals', ('ival', {}), {'array': {'uniq': False}})
            await core.nodes('[ test:str=fut :_ivals=((2020, "*"), (2020, "*")) ]')
            await core.nodes('[ test:str=unk :_ivals=((2020, "?"),) ]')
            await core.nodes('[ test:str=unkmin :_ivals=(("?", 2021),) ]')
            await core.nodes('[ test:str=known :_ivals=((2020, 2021),) ]')

            for cmpr, valu, expect in (
                ('=', '(2020, "*")', ['fut', 'fut']),
                ('=', '(2020, "?")', ['unk']),
                ('=', '("?", 2021)', ['unkmin']),
                ('@=', '2020', ['fut', 'fut', 'known', 'unk']),
            ):
                lifted = await core.nodes(f'test:str:_ivals*[{cmpr}{valu}]')
                self.eq(expect, sorted(n.ndef[1] for n in lifted))

                filtered = await core.nodes(f'test:str +:_ivals*[{cmpr}{valu}]')
                self.eq(sorted(set(expect)), sorted(n.ndef[1] for n in filtered))

    async def test_ast_array_addsub(self):

        async with self.getTestCore() as core:

            guid = s_common.guid()
            nodes = await core.nodes(f'[ test:arrayprop={guid} ]')

            # test starting with the property unset
            nodes = await core.nodes(f'test:arrayprop={guid} [ :ints+=99 ]')
            self.propeq(nodes[0], 'ints', (99,))

            # test that removing a non-existant item is ok...
            nodes = await core.nodes(f'test:arrayprop={guid} [ :ints-=22 ]')

            nodes = await core.nodes(f'test:arrayprop={guid} [ :ints-=99 ]')
            self.propeq(nodes[0], 'ints', ())

            nodes = await core.nodes(f'test:arrayprop={guid} [ :ints=(1, 2, 3) ]')

            nodes = await core.nodes(f'test:arrayprop={guid} [ :ints+=4 ]')
            self.propeq(nodes[0], 'ints', (1, 2, 3, 4))

            nodes = await core.nodes(f'test:arrayprop={guid} [ :ints-=3 ]')
            self.propeq(nodes[0], 'ints', (1, 2, 4))

            with self.raises(s_exc.BadTypeValu):
                await core.nodes(f'test:arrayprop={guid} [ :ints+=asdf ]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes(f'test:arrayprop={guid} [ :ints-=asdf ]')

            await core.nodes(f'test:arrayprop={guid} [ :ints?-=asdf ]')
            self.propeq(nodes[0], 'ints', (1, 2, 4))

            await core.nodes(f'test:arrayprop={guid} [ :ints?+=asdf ]')
            self.propeq(nodes[0], 'ints', (1, 2, 4))

            # ensure that we get a proper exception when using += (et al) on non-array props
            with self.raises(s_exc.StormRuntimeError):
                nodes = await core.nodes('[ inet:ip=1.2.3.4 :asn+=10 ]')

            with self.raises(s_exc.StormRuntimeError):
                nodes = await core.nodes('[ inet:ip=1.2.3.4 :asn?+=10 ]')

            with self.raises(s_exc.StormRuntimeError):
                nodes = await core.nodes('[ inet:ip=1.2.3.4 :asn-=10 ]')

            with self.raises(s_exc.StormRuntimeError):
                nodes = await core.nodes('[ inet:ip=1.2.3.4 :asn?-=10 ]')

    async def test_ast_del_array(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('[ test:arrayprop="*" :ints=(1, 2, 3) ]')
            nodes = await core.nodes('test:arrayprop [ -:ints ]')

            self.len(1, nodes)
            self.none(nodes[0].get('ints'))

            nodes = await core.nodes('test:int=2 -> test:arrayprop')
            self.len(0, nodes)

            nodes = await core.nodes('test:arrayprop:ints=(1, 2, 3)')
            self.len(0, nodes)

    async def test_ast_embed_compute(self):
        # =${...} assigns a query object to a variable
        async with self.getTestCore() as core:
            nodes = await core.nodes('[ test:int=10 test:int=20 ]  $q=${#foo.bar}')
            self.len(2, nodes)

    async def test_ast_subquery_value(self):
        '''
        Test subqueries as rvals in property sets, filters, lifts
        '''
        async with self.getTestCore() as core:

            origadd = s_editor.NodeEditor._addNode
            adds = []
            async def checkAdd(self, form, valu, norminfo=None):
                adds.append((form.name, valu))
                return await origadd(self, form, valu, norminfo=norminfo)

            with mock.patch('synapse.lib.editor.NodeEditor._addNode', checkAdd):

                # test property assignment with subquery value
                await core.nodes('[(ind:industry=* :name=foo)] [(ind:industry=* :name=bar)] [+#sqa]')

                adds = []
                nodes = await core.nodes('[ ou:org=* :name=visiacme :industries={ind:industry#sqa}]')
                self.len(1, nodes)
                self.len(2, nodes[0].get('industries'))

                # There should be no adds for ind:industry nodes
                self.len(2, adds)
                self.eq(adds[0][0], 'ou:org')
                self.eq(adds[1], ('entity:name', 'visiacme'))

                adds.clear()
                nodes = await core.nodes('[entity:campaign=* :actor={[entity:contact=* :name=paperclip ]} ]')
                self.len(1, nodes)

                # entity:contact should only be added once
                self.len(3, adds)
                self.eq(adds[0][0], 'entity:campaign')
                self.eq(adds[1][0], 'entity:contact')
                self.eq(adds[2], ('entity:name', 'paperclip'))

                # Make sure we're not accidentally adding extra nodes
                self.len(1, await core.nodes('entity:contact +:name=paperclip'))

                nodes = await core.nodes('[ entity:contact=* :resolved={ou:org:name=visiacme}]')
                self.len(1, nodes)
                self.nn(nodes[0].get('resolved'))

                nodes = await core.nodes('ou:org:name=visiacme')
                self.len(1, nodes)
                self.len(2, nodes[0].get('industries'))

                adds.clear()
                nodes = await core.nodes('ou:org:name=visiacme [ :industries-={ind:industry:name=foo} ]')
                self.len(1, nodes)
                self.len(1, nodes[0].get('industries'))

                # No nodes should should be added, everything already existed
                self.len(0, adds)

                adds.clear()
                nodes = await core.nodes('ou:org:name=visiacme [ :industries+={ind:industry:name=foo} ]')
                self.len(1, nodes)
                self.len(2, nodes[0].get('industries'))

                self.len(0, adds)

                await core.nodes('[ it:dev:str=a it:dev:str=b ]')
                q = "ou:org:name=visiacme [ :motto={it:dev:str if ($node='b') {return(penetrode)}} ]"
                nodes = await core.nodes(q)
                self.len(1, nodes)

                adds.clear()
                nodes = await core.nodes('[ test:arrayprop=(a,) :strs={return ((a,b,c,d))} ]')
                self.len(1, nodes)
                self.len(4, nodes[0].get('strs'))
                self.len(5, adds)

                adds.clear()
                nodes = await core.nodes('test:arrayprop=(a,) [ :strs++={return ((e,f,g))} ]')
                self.len(1, nodes)
                self.len(7, nodes[0].get('strs'))

                # Only new values should be added
                self.len(3, adds)

                adds.clear()
                nodes = await core.nodes('test:arrayprop=(a,) [ :strs-=f ]')
                self.len(1, nodes)
                self.len(6, nodes[0].get('strs'))

                nodes = await core.nodes('test:arrayprop=(a,) [ :strs--={return ((e,f,g))} ]')
                self.len(1, nodes)
                self.len(4, nodes[0].get('strs'))

                # Subs never add nodes
                self.len(0, adds)

                adds.clear()
                nodes = await core.nodes('''[ test:virtiface=(b,) :servers={[
                    inet:server=1.2.3.4
                    inet:server=2.3.4.5
                    inet:server=3.4.5.6
                    inet:server=4.5.6.7
                ]}]''')

                self.len(1, nodes)
                self.len(9, adds)
                valu, virts = nodes[0].getWithVirts('servers')
                self.eq(virts['ip'], {
                    ((4, 16909060), 26): 1,
                    ((4, 33752069), 26): 1,
                    ((4, 50595078), 26): 1,
                    ((4, 67438087), 26): 1
                })

                adds.clear()
                nodes = await core.nodes('test:virtiface=(b,) [ :servers -= { inet:server=2.3.4.5 } ]')
                self.len(1, nodes)
                self.len(0, adds)
                valu, virts = nodes[0].getWithVirts('servers')
                self.eq(virts['ip'], {
                    ((4, 16909060), 26): 1,
                    ((4, 50595078), 26): 1,
                    ((4, 67438087), 26): 1
                })

                adds.clear()
                nodes = await core.nodes('test:virtiface=(b,) [ :servers --= { inet:server=4.5.6.7 inet:server=1.2.3.4 } ]')
                self.len(1, nodes)
                self.len(0, adds)
                valu, virts = nodes[0].getWithVirts('servers')
                self.eq(virts['ip'], {((4, 50595078), 26): 1})

            # Running the query again ensures that the ast hasattr memoizing works
            nodes = await core.nodes(q)
            self.len(1, nodes)

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('ou:org:name=visiacme [ :name={if (0) {return(penetrode)}} ]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('ou:org:name=visiacme [ :name={} ]')

            with self.raises(s_exc.BadTypeValu) as cm:
                await core.nodes('ou:org:name=visiacme [ :name={[it:dev:str=hehe it:dev:str=haha]} ]')
            self.eq(cm.exception.get('text'), '[it:dev:str=hehe it:dev:str=haha]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('ou:org:name=visiacme [ :industries={[inet:ip=1.2.3.0/24]} ]')

            await core.nodes('ou:org:name=visiacme [ -:motto]')
            nodes = await core.nodes('ou:org:name=visiacme [ :motto?={} ]')
            self.eq(s_common.novalu, nodes[0].get('motto', defv=s_common.novalu))

            nodes = await core.nodes('ou:org:name=visiacme [ :motto?={[it:dev:str=hehe it:dev:str=haha]} ]')
            self.eq(s_common.novalu, nodes[0].get('motto', defv=s_common.novalu))

            # Filter by Subquery value

            await core.nodes('[it:dev:str=visiacme]')
            nodes = await core.nodes('ou:org +:name={it:dev:str=visiacme}')
            self.len(1, nodes)

            nodes = await core.nodes('ou:org +:name={return(visiacme)}')
            self.len(1, nodes)

            nodes = await core.nodes('test:arrayprop +:strs={return ((a,b,c,d))}')
            self.len(1, nodes)

            with self.raises(s_exc.BadTypeValu):
                nodes = await core.nodes('ou:org +:name={it:dev:str}')

            # Lift by Subquery value

            nodes = await core.nodes('ou:org:name={it:dev:str=visiacme}')
            self.len(1, nodes)

            nodes = await core.nodes('test:arrayprop:strs={return ((a,b,c,d))}')
            self.len(1, nodes)

            nodes = await core.nodes('ou:org:name={return(visiacme)}')
            self.len(1, nodes)

            with self.raises(s_exc.BadTypeValu):
                nodes = await core.nodes('ou:org:name={it:dev:str}')

    async def test_lib_ast_module(self):

        otherpkg = {
            'name': 'foosball',
            'version': '0.0.1',
            'dependencies': {'synapse': {'version': '>=3.0.0,<4.0.0'}},
        }

        stormpkg = {
            'name': 'stormpkg',
            'version': '1.2.3',
            'dependencies': {'synapse': {'version': '>=3.0.0,<4.0.0'}},
            'commands': (
                {
                 'name': 'pkgcmd.old',
                 'storm': '$lib.print(hi)',
                },
            ),
        }

        stormpkgnew = {
            'name': 'stormpkg',
            'version': '1.2.4',
            'dependencies': {'synapse': {'version': '>=3.0.0,<4.0.0'}},
            'commands': (
                {
                 'name': 'pkgcmd.new',
                 'storm': '$lib.print(hi)',
                },
            ),
        }

        jsonpkg = {
            'name': 'jsonpkg',
            'version': '1.2.3',
            'dependencies': {'synapse': {'version': '>=3.0.0,<4.0.0'}},
        }

        async with self.getTestCore() as core:

            await core.addStormPkg(foo_stormpkg)

            nodes = await core.nodes('foo.bar')

            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:int', 50))

            nodes = await core.nodes('test.nodes')
            self.len(2, nodes)
            self.eq({('test:str', 'asdf'), ('test:str', 'qwer')},
                    {n.ndef for n in nodes})

            msgs = await core.stormlist('pkg.list')
            self.stormIsInPrint('foo 0.0.1', msgs, whitespace=False)

            msgs = await core.stormlist('pkg.del asdf')
            self.stormIsInPrint('No package names match "asdf". Aborting.', msgs)

            await core.addStormPkg(otherpkg)
            msgs = await core.stormlist('pkg.list')
            self.stormIsInPrint('foosball', msgs)

            msgs = await core.stormlist('pkg.del foo')
            self.stormIsInPrint('Multiple package names match "foo". Aborting.', msgs)

            msgs = await core.stormlist('pkg.del foosball')
            self.stormIsInPrint('Removing package: foosball', msgs)

            msgs = await core.stormlist('pkg.del foo')
            self.stormIsInPrint('Removing package: foo', msgs)

            # Direct add via stormtypes
            await core.stormlist('$lib.pkg.add($pkg)',
                                 opts={'vars': {'pkg': stormpkg}})
            msgs = await core.stormlist('pkg.list')
            self.stormIsInPrint('stormpkg', msgs)

            # Make sure a JSON package loads
            jsonpkg = s_json.loads(s_json.dumps(jsonpkg))
            await core.stormlist('$lib.pkg.add($pkg)',
                                 opts={'vars': {'pkg': jsonpkg}})
            msgs = await core.stormlist('pkg.list')
            self.stormIsInPrint('jsonpkg', msgs)

            with self.raises(s_exc.NoSuchName):
                nodes = await core.nodes('test.nodes')

            visi = await core.auth.addUser('visi')

            async with core.getLocalProxy(user='visi') as asvisi:

                # Test permissions
                msgs = await s_test.alist(asvisi.storm('$lib.pkg.del(stormpkg)'))
                errs = [m for m in msgs if m[0] == 'err']
                self.len(1, errs)
                self.eq(errs[0][1][0], 'AuthDeny')

                await core.addUserRule(visi.iden, (True, ('pkg', 'del')))

                await s_test.alist(asvisi.storm('$lib.pkg.del(stormpkg)'))

                mesgs = await core.stormlist('pkg.list')
                print_str = '\n'.join([m[1].get('mesg') for m in mesgs if m[0] == 'print'])
                self.notin('stormpkg', print_str)

                msgs = await s_test.alist(asvisi.storm('$lib.pkg.add($pkg)',
                                                       opts={'vars': {'pkg': stormpkg}}))
                errs = [m for m in msgs if m[0] == 'err']
                self.len(1, errs)
                self.eq(errs[0][1][0], 'AuthDeny')

                await core.addUserRule(visi.iden, (True, ('pkg', 'add')))

                await s_test.alist(asvisi.storm('$lib.pkg.add($pkg)',
                                                opts={'vars': {'pkg': stormpkg}}))

                msgs = await core.stormlist('pkg.list')
                self.stormIsInPrint('stormpkg', msgs)

            # Add a newer version of a package
            await core.stormlist('$lib.pkg.add($pkg)',
                                 opts={'vars': {'pkg': stormpkgnew}})
            msgs = await core.stormlist('help pkgcmd')
            self.stormIsInPrint('pkgcmd.new', msgs)
            self.stormNotInPrint('pkgcmd.old', msgs)

    async def test_function(self):
        async with self.getTestCore() as core:
            await core.addStormPkg(foo_stormpkg)

            # No arguments
            q = '''
            function hello() {
                return ("hello")
            }
            $retn=$hello()
            $lib.print(`retn is: {$retn}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('retn is: hello', msgs)

            # Simple echo function
            q = '''
            function echo(arg) {
                return ($arg)
            }
            [(test:str=foo) (test:str=bar)]
            $retn=$echo($node.value)
            $lib.print(`retn is: {$retn}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('retn is: foo', msgs)
            self.stormIsInPrint('retn is: bar', msgs)

            # Return value from a function based on a node value
            # inside of the function
            q = '''
            function echo(arg) {
                $lib.print(`arg is {$arg}`)
                [(test:str=1234) (test:str=5678)]
                return ($node.value)
            }
            [(test:str=foo) (test:str=bar)]
            $retn=$echo($node.value)
            $lib.print(`retn is: {$retn}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('arg is foo', msgs)
            self.stormIsInPrint('arg is bar', msgs)
            self.stormIsInPrint('retn is: 1234', msgs)

            # Return values may be conditional
            q = '''function cond(arg) {
                if $arg {
                    return ($arg)
                } else {
                    // No action....
                }
            }
            [(test:int=0) (test:int=1)]
            $retn=$cond($node.value)
            $lib.print(`retn is: {$retn}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('retn is: null', msgs)
            self.stormIsInPrint('retn is: 1', msgs)

            # Allow plumbing through args as keywords
            q = '''
            $test=$lib.import(test)
            $haha=$test.pprint('hello', 'world', arg3='goodbye')
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('arg1: hello', msgs)
            self.stormIsInPrint('arg2: world', msgs)
            self.stormIsInPrint('arg3: goodbye', msgs)
            # Allow plumbing through args out of order
            q = '''
            $test=$lib.import(test)
            $haha=$test.pprint(arg3='goodbye', arg1='hello', arg2='world')
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('arg1: hello', msgs)
            self.stormIsInPrint('arg2: world', msgs)
            self.stormIsInPrint('arg3: goodbye', msgs)

            # Basic function chaining
            q = '''
            function inner() {
                $lib.print("inner vertex")
                return ("foobarbazbiz")
            }

            function outer() {
                return ($inner())
            }

            $output = $outer()
            $lib.print($output)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('inner vertex', msgs)
            self.stormIsInPrint('foobarbazbiz', msgs)

            # return a directly called function
            q = '''
            function woot(arg1) {
                return ( $($arg1 + 1) )
            }

            function squee(arg2) {
                return ($woot($arg2))
            }
            $output = $squee(17)
            $lib.print(`output is {$output}`)
            '''

            msgs = await core.stormlist(q)
            self.stormIsInPrint('output is 18', msgs)

            # recursive functions
            q = '''
            function recurse(cond, count) {
                if $( $cond = 15 ) {
                    return ($count)
                }
                return ($recurse( $($cond - 1), $($count + 1) ))
            }
            $output = $recurse(21, 0)
            $lib.print(`final recursive output is {$output}`)
            '''

            msgs = await core.stormlist(q)
            self.stormIsInPrint('final recursive output is 6', msgs)

            # return a function (not a value, but a ref to the function itself)
            q = '''
            function toreturn() {
                $lib.time.sleep(1)
                $lib.print(`[{$lib.time.now()}, "toreturn called"]`)
                $lib.time.sleep(1)
                return ("foobar")
            }

            function wrapper() {
                return ($toreturn)
            }

            $func = $wrapper()
            $lib.print(`[{$lib.time.now()}, "this should be first"]`)
            $output = $func()
            $lib.print(`[{$lib.time.now()}, "got {$output}"]`)
            '''
            msgs = await core.stormlist(q)
            prints = list(filter(lambda m: m[0] == 'print', msgs))
            self.eq(len(prints), 3)

            jmsgs = list(map(lambda m: s_json.loads(m[1]['mesg']), prints))
            omsgs = sorted(jmsgs, key=lambda m: m[0])
            self.eq(omsgs[0][1], 'this should be first')
            self.eq(omsgs[1][1], 'toreturn called')
            self.eq(omsgs[2][1], 'got foobar')

            # module level global variables should be accessible to chained functions
            q = '''
            $biz = 0

            function bar() {
                $var1 = "subwoot"
                $var2 = "neato burrito"
                $biz = $( $biz + 10 )
                $lib.print($var2)
                return ("done")
            }

            function boop() {
                $retz = $bar()
                return ($retz)
            }

            function foo() {
                $var1 = "doublewoot"
                $retn = $bar()
                $lib.print($var1)
                return ($retn)
            }
            $lib.print($foo())
            $lib.print($boop())
            $lib.print(`biz is now {$biz}`)
            '''
            msgs = await core.stormlist(q)
            prints = list(filter(lambda m: m[0] == 'print', msgs))
            self.len(6, prints)
            self.stormIsInPrint("neato burrito", msgs)
            self.stormIsInPrint("done", msgs)
            self.stormIsInPrint("doublewoot", msgs)
            self.stormIsInPrint("biz is now 20", msgs)

            # test that the functions in a module don't pollute our own runts
            with self.raises(s_exc.NoSuchVar):
                await core.nodes('''
                    $test=$lib.import(test)
                    $lib.print($outer("1337"))
                ''')

            # make sure can set variables to the results of other functions in the same query
            q = '''
            function baz(arg1) {
                $lib.print(`arg1={$arg1}`)
                return ($arg1)
            }
            function bar(arg2) {
                $lib.print(`arg2={$arg2}`)
                $retn = $baz($arg2)
                return ($retn)
            }
            $foo = $bar("hehe")
            $lib.print($foo)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('hehe', msgs)
            self.stormIsInPrint('arg1=hehe', msgs)
            self.stormIsInPrint('arg2=hehe', msgs)

            # call an import and have it's module local variables be mapped in to its own scope
            q = '''
            $test = $lib.import(importnest)
            $haha = $test.outer((false), $(33))
            $lib.print($haha)
            $hehe = $test.outer((true), $(17))
            $lib.print($hehe)
            $retn = $lib.import(importnest).outer((true), $(90))
            $lib.print($retn)
            $lib.print(`counter is {$test.counter}`)
            '''
            msgs = await core.stormlist(q)
            prints = list(filter(lambda m: m[0] == 'print', msgs))
            self.len(10, prints)
            self.stormIsInPrint('counter is 0', msgs)
            self.stormIsInPrint('foobar is 33', msgs)
            self.stormIsInPrint('(Run: 0) we got back bar', msgs)
            self.stormIsInPrint('counter is 33', msgs)
            self.stormIsInPrint('foobar is 50', msgs)
            self.stormIsInPrint('(Run: 33) we got back foo', msgs)
            self.stormIsInPrint('counter is 0', msgs)
            self.stormIsInPrint('foobar is 90', msgs)
            self.stormIsInPrint('(Run: 0) we got back foo', msgs)

            # yields all the way down, no imports
            q = '''
            $count = 0
            function baz(arg3) {
                [ test:str = $arg3 ]
                $count = $( $count + 1)
                [ test:str = "cool" ]
            }

            function bar(arg2) {
                yield $baz($arg2)
            }

            function foo(arg1) {
                yield $bar($arg1)
            }

            yield $foo("bleeeergh")
            yield $foo("bloooop")
            $lib.print(`nodes added: {$count}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('nodes added: 1', msgs)
            self.stormIsInPrint('nodes added: 2', msgs)

            # make sure local variables don't pollute up

            q = '''
            $global = $(346)
            function bar(arg1) {
                $lib.print(`arg1 is {$arg1}`)
                return ($arg1)
            }
            function foo(arg2) {
                $wat = $( $arg2 + 99 )
                $retn = $bar($wat)
                return ($retn)
            }
            $lib.print(`retn is {$($foo($global))}`)
            '''
            msgs = await core.stormlist(q)
            prints = list(filter(lambda m: m[0] == 'print', msgs))
            self.len(2, prints)
            self.stormIsInPrint('arg1 is 445', msgs)
            self.stormIsInPrint('retn is 445', msgs)

            # yields across an import boundary
            q = '''
            $test = $lib.import(yieldsforever)
            yield $test.yieldme("yieldsforimports")
            $lib.print($node.value)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('yieldsforimports', msgs)

            # Too few args are problematic
            q = '''
            $test=$lib.import(test)
            $haha=$test.pprint('hello', 'world')
            '''
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'StormRuntimeError')
            self.isin('missing required argument "arg3"', erfo[1][1].get('mesg'))

            # Too few args are problematic - kwargs edition
            q = '''
            $test=$lib.import(test)
            $haha=$test.pprint(arg1='hello', arg2='world')
            '''
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'StormRuntimeError')
            self.isin('missing required argument "arg3"', erfo[1][1].get('mesg'))

            # too many arguments
            q = '''
            $test=$lib.import(test)
            $haha=$test.pprint('hello', 'world', arg3='world', arg4='newp')
            '''
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.isin('takes 3 arguments', erfo[1][1].get('mesg'))

            # Bad: unused kwargs
            q = '''
            $test=$lib.import(testdefault)
            $haha=$test.doit('hello', arg2='world', arg99='newp')
            '''
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.isin('got unexpected keyword argument: "arg99"', erfo[1][1].get('mesg'))

            # Bad: kwargs which duplicate a positional arg
            q = '''
            $test=$lib.import(testdefault)
            $haha=$test.doit('hello', 'world', arg1='hello')
            '''
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'StormRuntimeError')
            self.isin('got multiple values for parameter "arg1"', erfo[1][1].get('mesg'))

            # Repeated kwargs are fatal
            q = '''
            $test=$lib.import(test)
            $haha=$test.pprint(arg3='goodbye', arg1='hello', arg1='foo', arg2='world')
            '''
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'BadSyntax')

            # Positional argument after kwargs disallowed
            q = '''
            $test=$lib.import(test)
            $haha=$test.pprint(arg3='goodbye', arg1='hello', arg1='foo', 'world')
            '''
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'BadSyntax')

            # Default parameter values work
            q = '''
            $test=$lib.import(testdefault)
            return ($test.doit('foo', arg3='goodbye', arg2='world'))
            '''
            retn = await core.callStorm(q)
            self.eq(('foo', 'world', 'goodbye', 42), retn)

            # Can't have positional parameter after default parameter in function definition
            q = 'function badargs(def=foo, bar) {}'
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'BadSyntax')

            # Can't have positional argument after kwarg argument in function *call*
            q = '''
            $test=$lib.import(testdefault)
            return ($test.doit('foo', arg3='goodbye', 'world'))
            '''
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'BadSyntax')

            # Can't have same positional parameter twice in function definition
            q = 'function badargs(x=42, x=43) {}'
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'BadSyntax')

            # Can't have same kwarg parameter twice in function definition
            q = 'function badargs(x=foo, x=foo) {}'
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'BadSyntax')

            # Can't use a non-runtsafe variable as a default
            q = '[test:str=foo] function badargs(x=foo, y=$node) {}'
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'StormRuntimeError')

            # test variables as parameter defaults
            self.eq(42, await core.callStorm('$val=(42) function x(parm1=$val) { return($parm1) } return($x())'))

            # force sleep in iter with ret
            q = 'function x() { [ inet:asn=2 ] if ($node.value = (3)) { return((3)) } } $x()'
            self.len(0, await core.nodes(q))

            # test Function.isRuntSafe
            self.len(0, await core.nodes('init { function x() { return((0)) } }'))

            # Can't use a mutable variable as a default
            q = '$var=([1,2,3]) function badargs(x=foo, y=$var) {} $badargs()'
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'StormRuntimeError')

            # libs are not mutable:  OK to have as default parameter
            self.len(0, await core.nodes('$val=$lib function x(parm1=$val) { return($parm1) }'))

            # bytes are OK
            q = '$val=$lib.base64.decode("dmlzaQ==") function x(parm1=$val) { return($parm1) }'
            self.len(0, await core.nodes(q))

            self.eq('foo', await core.callStorm('$template="{func}" return($template.format(func=foo))'))

            msgs = await core.stormlist('$n=(null) $n()')
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'StormRuntimeError')
            self.stormIsInErr("'null' object is not callable: n()", msgs)

            msgs = await core.stormlist('$foo=bar $foo()')
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'StormRuntimeError')
            self.stormIsInErr("'str' object is not callable: foo()", msgs)

            msgs = await core.stormlist('$lib()')
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'StormRuntimeError')
            self.stormIsInErr("'lib' object is not callable: lib()", msgs)

    async def test_ast_function_scope(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('''

                function foo (x) {
                    [ test:str=$x ]
                }

                yield $foo(asdf)

            ''')

            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'asdf'))

            scmd = {
                'name': 'foocmd',
                'storm': '''

                    function lulz (lulztag) {
                        [ test:str=$lulztag ]
                    }

                    for $tag in $node.tags() {
                        yield $lulz($tag)
                    }

                ''',
            }

            await core.setStormCmd(scmd)

            nodes = await core.nodes('[ inet:ip=1.2.3.4 +#visi ] | foocmd')
            self.eq(nodes[0].ndef, ('test:str', 'visi'))
            self.eq(nodes[1].ndef, ('inet:ip', (4, 0x01020304)))

    async def test_ast_setitem(self):

        async with self.getTestCore() as core:

            q = '''
                $x = asdf
                $y = ({})

                $y.foo = bar
                $y."baz faz" = hehe
                $y.$x = qwer

                for ($name, $valu) in $y {
                    [ test:str=$name test:str=$valu ]
                }
            '''
            nodes = await core.nodes(q)
            self.len(6, nodes)
            self.eq(nodes[0].ndef[1], 'foo')
            self.eq(nodes[1].ndef[1], 'bar')
            self.eq(nodes[2].ndef[1], 'baz faz')
            self.eq(nodes[3].ndef[1], 'hehe')
            self.eq(nodes[4].ndef[1], 'asdf')
            self.eq(nodes[5].ndef[1], 'qwer')

            # non-runtsafe test
            q = '''$dict = ({})
            [(test:str=key1 :hehe=val1) (test:str=key2 :hehe=val2)]
            $key=$node.value
            $dict.$key=:hehe
            fini {
                $lib.fire(event, dict=$dict)
            }
            '''
            mesgs = await core.stormlist(q)
            stormfire = [m for m in mesgs if m[0] == 'storm:fire']
            self.len(1, stormfire)
            self.eq(stormfire[0][1].get('data').get('dict'),
                    {'key1': 'val1', 'key2': 'val2'})

            # The default StormType does not support item assignment
            q = '''
            $set=$lib.set()
            $set.foo="bar"
            '''
            msgs = await core.stormlist(q)
            erfo = [m for m in msgs if m[0] == 'err'][0]
            self.eq(erfo[1][0], 'StormRuntimeError')
            self.eq(erfo[1][1].get('mesg'), 'Set does not support assignment.')

    async def test_ast_initfini(self):

        async with self.getTestCore() as core:

            q = '''
                init { $x = $(0) }

                [ test:int=$x ]

                init { $x = $( $x + 2 ) $lib.fire(lulz, x=$x) }

                [ test:int=$x ]

                [ +#foo ]

                fini { $lib.print(`xfini: {$x}`) }
            '''

            msgs = await core.stormlist(q)

            types = [m[0] for m in msgs if m[0] in ('node', 'print', 'storm:fire')]
            self.eq(types, ('storm:fire', 'node', 'node', 'print'))

            nodes = [m[1] for m in msgs if m[0] == 'node']

            self.eq(nodes[0][0], ('test:int', 0))
            self.eq(nodes[1][0], ('test:int', 2))

            nodes = await core.nodes('init { [ test:int=20 ] }')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:int', 20))

            # init and fini blocks may also yield nodes
            q = '''
            init {
                [(test:str=init1 :hehe=hi)]
            }
            $hehe=:hehe
            [test:str=init2 :hehe=$hehe]
            '''
            nodes = await core.nodes(q)
            self.eq(nodes[0].ndef, ('test:str', 'init1'))
            self.propeq(nodes[0], 'hehe', 'hi')
            self.eq(nodes[1].ndef, ('test:str', 'init2'))
            self.propeq(nodes[1], 'hehe', 'hi')

            # Non-runtsafe values allowed in init
            q = '''
            init {
                [test:str=cool :hehe=runtsafety]
                $lib.print(:hehe)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('runtsafety', msgs)

            # Non-runtsafe init doesn't create the node
            q = '''
            test:str^=init +:hehe $hehe=:hehe
            init {
                [test:str=$hehe]
            }
            '''
            self.len(2, await core.nodes(q))

            # Runtsafe init works and can yield nodes, this has inbound nodes as well
            q = '''
            test:str^=init
            $hehe="const"
            init {
                [test:str=$hehe]
            }
            '''
            nodes = await core.nodes(q)
            self.eq(nodes[0].ndef, ('test:str', 'const'))
            self.eq(nodes[1].ndef, ('test:str', 'init1'))
            self.eq(nodes[2].ndef, ('test:str', 'init2'))

            # runtsafe fini with a node example which works
            q = '''
            [test:str=fini1 :hehe=bye]
            $hehe="hehe"
            fini {
                [(test:str=fini2 :hehe=$hehe)]
            }
            '''
            nodes = await core.nodes(q)
            self.eq(nodes[0].ndef, ('test:str', 'fini1'))
            self.propeq(nodes[0], 'hehe', 'bye')
            self.eq(nodes[1].ndef, ('test:str', 'fini2'))
            self.propeq(nodes[1], 'hehe', 'hehe')

            # Non-runtsafe fini example
            q = '''
            [test:str=fini3 :hehe="number3"]
            $hehe=:hehe
            fini {
                [(test:str=fini4 :hehe=$hehe)]
            }
            '''
            nodes = await core.nodes(q)
            self.len(2, nodes)
            for node in nodes:
                self.propeq(node, 'hehe', 'number3')

            # Tally use - case example for counting
            q = '''
            init {
                $tally = $lib.stats.tally()
            }
            test:int $tally.inc('node') | spin |
            fini {
                for ($name, $total) in $tally {
                    $lib.fire(name=$name, total=$total)
                }
            }
            '''
            msgs = await core.stormlist(q)
            firs = [m for m in msgs if m[0] == 'storm:fire']
            self.len(1, firs)
            evnt = firs[0]
            self.eq(evnt[1].get('data'), {'total': 3})

            q = '''
            [ test:str=1 test:str=2 ]
            init { $count = 0 }
            for $x in (["one", "two", "three"]) {
                $count = ($count + 1)
            }
            $lib.print($count)
            '''
            msgs = await core.stormlist(q)
            self.eq(['1', '1', '1', '2', '2', '2'], [m[1]['mesg'] for m in msgs if m[0] == 'print'])

            # exec blocks run once like init but drop the nodes they yield
            q = '''
            function doit() {
                $lib.print(funcprint)
                $lib.warn(funcwarn)
                $lib.fire(funcfire)
                $lib.view.get().addNode(test:int, 101)
                return()
            }
            exec {
                $lib.print(execprint)
                $lib.warn(execwarn)
                $lib.fire(execfire)
                $doit()
                [ test:int=100 ]
                tee { $lib.warn(teewarn) [ test:int=102 ] } | count --yield
            }
            '''
            msgs = await core.stormlist(q)
            self.len(0, [m for m in msgs if m[0] == 'node'])
            self.len(0, [m for m in msgs if m[0] == 'err'])

            evts = []
            for mesg in msgs:
                if mesg[0] in ('print', 'warn'):
                    evts.append((mesg[0], mesg[1]['mesg']))

                elif mesg[0] == 'storm:fire':
                    evts.append((mesg[0], mesg[1]['type']))

                elif mesg[0] == 'edits':
                    evts.append((mesg[0], mesg[1]['edits'][0][1]))

            self.eq(evts, (
                ('print', 'execprint'),
                ('warn', 'execwarn'),
                ('storm:fire', 'execfire'),
                ('print', 'funcprint'),
                ('warn', 'funcwarn'),
                ('storm:fire', 'funcfire'),
                ('edits', ('test:int', 101)),
                ('edits', ('test:int', 100)),
                ('warn', 'teewarn'),
                ('edits', ('test:int', 102)),
                ('print', 'Counted 2 nodes.'),
            ))

            self.len(3, await core.nodes('test:int=100 test:int=101 test:int=102'))

            nodes = await core.nodes('exec { [ test:int=103 ] } test:int=103')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:int', 103))

            nodes = await core.nodes('exec { [ test:int=104 ] }')
            self.len(0, nodes)
            self.len(1, await core.nodes('test:int=104'))

            # inbound nodes pass through and see vars set in exec, including the first node
            q = '''
            test:str^=init
            exec {
                [ test:str=exec1 :hehe=execvar ]
                $hehe=:hehe
                $lib.print(`exec {$hehe}`)
            }
            $lib.print(`{$node.repr()} {$hehe}`)
            '''
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.eq([n[0] for n in nodes], (('test:str', 'init1'), ('test:str', 'init2')))
            prints = [m[1]['mesg'] for m in msgs if m[0] == 'print']
            self.eq(prints, ('exec execvar', 'init1 execvar', 'init2 execvar'))
            self.len(1, await core.nodes('test:str=exec1 +:hehe=execvar'))

            q = '''
            exec { $x = $(10) }
            $lib.print(`x={$x}`)
            [ test:int=$x ]
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('x=10', msgs)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.eq([n[0] for n in nodes], (('test:int', 10),))

            # per-node vars set in exec are runtsafe after it, without inbound nodes
            msgs = await core.stormlist('exec { [ inet:asn=1 ] $z=$node.value } $lib.print(`z={$z}`)')
            self.stormIsInPrint('z=1', msgs)

            nodes = await core.nodes('exec { [ inet:asn=1 ] $z=$node.value } [ inet:asn=($z + 40) ]')
            self.eq([n.ndef for n in nodes], [('inet:asn', 41)])

            q = 'exec { inet:asn=1 $z=$node.value } if ($z) { $lib.print(yes) } else { $lib.print(no) }'
            msgs = await core.stormlist(q)
            self.stormIsInPrint('yes', msgs)
            self.stormNotInPrint('no', msgs)

            q = '''
            function getz() {
                exec { inet:asn=1 $z=$node.value }
                return($z)
            }
            return($getz())
            '''
            self.eq(1, await core.callStorm(q))

            # within exec they stay per-node and the last value set wins
            q = '''
            exec { inet:asn=1 inet:asn=41 $z=$node.value [ inet:asn=($z + 100) ] }
            $lib.print(`z={$z}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('z=41', msgs)
            self.len(2, await core.nodes('inet:asn=101 inet:asn=141'))

            q = '''
            exec {
                exec { inet:asn=101 $y=$node.value }
                $z=($y + 1)
            }
            return($z)
            '''
            self.eq(102, await core.callStorm(q))

            # vars first assigned after the block in a loop body stay runtsafe within it
            q = '''
            $i=(0)
            while ($i < 3) {
                exec { if ($i > 0) { $lib.print(`last={$last}`) } }
                $last=$i
                $i=($i + 1)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)
            self.eq(['last=0', 'last=1'], [m[1]['mesg'] for m in msgs if m[0] == 'print'])

            q = '''
            $i=(0)
            while ($i < 3) {
                exec { exec { if ($i > 0) { $lib.print(`last={$last}`) } } }
                $last=$i
                $i=($i + 1)
            }
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)
            self.eq(['last=0', 'last=1'], [m[1]['mesg'] for m in msgs if m[0] == 'print'])

            with self.raises(s_exc.NoSuchVar) as cm:
                await core.nodes('exec { inet:asn=999 $z=$node.value } $lib.print($z)')
            self.true(cm.exception.get('runtsafe'))

            # exec is a reserved keyword
            with self.raises(s_exc.BadSyntax):
                await core.nodes('exec --help')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:int | exec')

    async def test_ast_emptyblock(self):

        async with self.getTestCore() as core:
            q = '''
            empty {
                $lib.print("a fancy but empty block")
            }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('a fancy but empty block', msgs)

            q = '''
            empty {
                [test:str=neato]
            }
            [ :hehe=stuff ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'hehe', 'stuff')

            q = '''
                empty {
                    $lib.print("some empty block")
                }
                [test:str=synapse]
            '''
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.stormIsInPrint('some empty block', msgs)

            q = '''
                for $i in $lib.range(10) {
                    if ($i > 5) {
                        [test:int=$i]
                    }
                } | empty { $lib.print(`count is {$i}`) }
            '''
            msgs = await core.stormlist(q)
            self.stormNotInPrint('count is', msgs)

            q = '''
                for $i in $lib.range(10) {
                    $lib.print(`count is {$i}`)
                } | empty { $lib.print(`pipeline is empty`) }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('count is', msgs)
            self.stormIsInPrint('pipeline is empty', msgs)

            q = '''
            [test:str=burrito]
            empty {
                [test:str=awesome]
            }
            '''
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.eq(('test:str', 'burrito'), nodes[0][0])

            q = '''
            $lib.print("OH YEA")
            empty {
                [test:str=possum]
            }
            '''
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.eq(('test:str', 'possum'), nodes[0][0])
            self.stormIsInPrint('OH YEA', msgs)

            q = '''
            empty {
                [test:str=foo]
            }

            empty {
                [test:bstr=bar]
            }
            '''
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.eq(('test:str', 'foo'), nodes[0][0])

            q = '''
            empty {
                $lib.print('call me')
            }

            $lib.print('ishmael')

            empty {
                $lib.print('some years ago')
            }

            [test:str="moby dick"]

            empty {
                $lib.print('never mind')
            }

            empty {
                $lib.print('how long')
            }

            [ :hehe=haha ]
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('call me', msgs)
            self.stormIsInPrint('ishmael', msgs)
            self.stormIsInPrint('some years ago', msgs)
            self.stormNotInPrint('never mind', msgs)
            self.stormNotInPrint('how long', msgs)
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'moby dick'))
            self.propeq(nodes[0], 'hehe', 'haha')

            q = '''
            function foo(x) {
                empty {
                    $lib.print($x)
                }

                return()
            }

            [test:str=biz :hehe=baz]
            $foo(:hehe)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint("baz", msgs)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.eq(('test:str', 'biz'), nodes[0][0])

            q = '''
            [test:str=coffee :hehe=pourover] $beep=:hehe | spin | empty { $lib.print("blorp") }
            '''
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(0, nodes)
            self.stormIsInPrint('blorp', msgs)

            q = '''
            [test:str=latte :hehe=milk] $beep=:hehe | spin | empty { $lib.print($beep) $lib.print(ok) }
            '''
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(0, nodes)
            self.stormIsInPrint('ok', msgs)
            self.stormNotInPrint('milk', msgs)

            q = '''
            empty { [test:str=runtsafety :hehe=optional] $beep=:hehe $lib.print($beep) }
            '''
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.stormIsInPrint('optional', msgs)

            q = '''
            function foo() {
                for $x in $lib.range(10) {
                    emit $x
                }
            }

            for $data in $foo() {
                if ($data > 10000) {
                    [test:int=$data]
                }
            }

            empty {
                [test:int=1000]
            }
            '''
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.eq(('test:int', 1000), nodes[0][0])

            q = '''
            empty {
                [test:int=12345]
            }
            '''
            nids = [nodes[0][1]['nid']]
            msgs = await core.stormlist(q, opts={'nids': nids})
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.eq(('test:int', 1000), nodes[0][0])

            q = '''
            function foo() {
                empty {
                    $lib.print('foobarbaz')
                }
                [test:int=12]
            }

            yield $foo()
            empty {
                $lib.print('neato')
            }
            '''
            msgs = await core.stormlist(q)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.eq(('test:int', 12), nodes[0][0])
            self.stormIsInPrint('foobarbaz', msgs)
            self.stormNotInPrint('neato', msgs)

            q = '''
            function foo() {
                for $x in $lib.range(2) {
                    emit $x
                    empty {
                        $lib.print(`count is {$x}`)
                    }
                }
            }
            for $x in $foo() {
                [test:int=$x]
            }
            '''
            msgs = await core.stormlist(q)
            order = [m[0] for m in msgs]
            nodes = [m[1] for m in msgs if m[0] == 'node']
            ndefs = [n[0] for n in nodes]

            self.len(2, nodes)
            self.eq(order, ['init', 'edits', 'node', 'print', 'edits', 'node', 'print', 'fini'])
            self.isin(('test:int', 0), ndefs)
            self.isin(('test:int', 1), ndefs)

            self.stormIsInPrint('count is 0', msgs)
            self.stormIsInPrint('count is 1', msgs)

    async def test_ast_cmdargs(self):

        async with self.getTestCore() as core:

            scmd = {
                'name': 'foo',
                'cmdargs': (
                    ('--bar', {}),
                ),
                'storm': '''
                    $ival = $lib.cast(ival, $cmdopts.bar)
                    [ test:str=1234 +#foo=$ival ]
                ''',
            }

            await core.setStormCmd(scmd)

            nodes = await core.nodes('foo --bar (2020,2021) | +#foo@=202002')
            self.len(1, nodes)

            scmd = {
                'name': 'isin',
                'cmdargs': (
                    ('--bar', {}),
                ),
                'storm': '''
                    if ('bar' in $cmdopts) { $lib.fire('isin') }
                ''',
            }
            await core.setStormCmd(scmd)
            msgs = await core.stormlist('isin')
            self.len(0, [m for m in msgs if m[0] == 'storm:fire'])

            msgs = await core.stormlist('isin --bar yep')
            self.len(1, [m for m in msgs if m[0] == 'storm:fire'])

            scmd = {
                'name': 'baz',
                'cmdargs': (
                    ('--faz', {}),
                ),
                'storm': '''
                    // subquery forces per-node evaluation of even runt safe vars
                    {
                        $ival = $lib.cast(ival, $cmdopts.faz)
                        [ test:str=beep +#foo=$ival ]
                    }
                ''',
            }

            await core.setStormCmd(scmd)

            await core.nodes('[ test:int=5678 +#foo=(2018, 2021) ]')
            await core.nodes('[ test:int=1111 +#foo=(1977, 2019) ]')

            nodes = await core.nodes('test:int | baz --faz #foo')
            self.len(2, nodes)

            nodes = await core.nodes('test:str +#foo@=1984 +#foo@=202002')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'beep'))

    async def test_ast_pullone(self):

        async def genr():
            yield 1
            yield 2
            yield 3

        igen, mpty = await s_ast.pullone(genr())
        vals = [x async for x in igen]
        self.eq((1, 2, 3), vals)
        self.false(mpty)

        data = {}

        async def empty():
            data['executed'] = True
            if 0:
                yield None

        igen, mpty = await s_ast.pullone(empty())
        vals = [x async for x in igen]
        self.eq([], vals)
        self.true(data.get('executed'))
        self.true(mpty)

        async def hasone():
            yield 1

        igen, mpty = await s_ast.pullone(hasone())
        vals = [x async for x in igen]
        self.eq((1,), vals)
        self.false(mpty)

    async def test_ast_expr(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('if (true) { [inet:ip=1.2.3.4] }')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('inet:ip', (4, 0x01020304)))

            nodes = await core.nodes('if (false) { [inet:ip=1.2.3.4] }')
            self.len(0, nodes)

            nodes = await core.nodes('if (null) { [inet:ip=1.2.3.4] }')
            self.len(0, nodes)

            self.none(await core.callStorm('return((null))'))
            self.eq({'foo': None}, await core.callStorm('return(({"foo": null}))'))

            nodes = await core.nodes('[ test:int=(18 + 2) ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:int', 20))

            nodes = await core.nodes('[ test:hugenum=(1.23 + 4.56) ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:hugenum', '5.79'))\

            nodes = await core.nodes('[ test:hugenum=$lib.cast(float, 5.79) ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:hugenum', '5.79'))

            self.eq(2.23, await core.callStorm('return((1.23 + 1))'))
            self.eq(2.43, await core.callStorm('return((1.23 + 1.2))'))
            self.eq(2.2, await core.callStorm('return((1 + 1.2))'))

            self.eq(0.23, await core.callStorm('return((1.23 - 1))'))
            self.eq(0.03, await core.callStorm('return((1.23 - 1.2))'))
            self.eq(-0.2, await core.callStorm('return((1 - 1.2))'))

            self.eq(1.23, await core.callStorm('return((1.23 * 1))'))
            self.eq(1.476, await core.callStorm('return((1.23 * 1.2))'))
            self.eq(1.2, await core.callStorm('return((1 * 1.2))'))

            self.eq(1.23, await core.callStorm('return((1.23 / 1))'))
            self.eq(1.025, await core.callStorm('return((1.23 / 1.2))'))
            self.eq(2.5, await core.callStorm('return((3 / 1.2))'))

            self.eq(8, await core.callStorm('return((2 ** 3))'))
            self.eq(4.84, await core.callStorm('return((2.2 ** 2))'))
            self.eq(2 ** 2.4, await core.callStorm('return((2 ** 2.4))'))

            self.eq(1, await core.callStorm('return((3 % 2))'))
            self.eq(1.0, await core.callStorm('return((3.0 % 2))'))
            self.eq(1.0, await core.callStorm('return((3 % 2.0))'))
            self.eq(0.75, await core.callStorm('return((3.0 % 2.25))'))
            self.eq(0.9, await core.callStorm('return((3.0 % 2.1))'))

            self.eq(-5.2, await core.callStorm('$foo=5.2 return((-$foo))'))
            self.eq(5.2, await core.callStorm('$foo=5.2 return((--$foo))'))
            self.eq(6.2, await core.callStorm('$foo=5.2 return((1--$foo))'))
            self.eq(-4.2, await core.callStorm('$foo=5.2 return((1---$foo))'))
            self.eq(-7, await core.callStorm('$foo=5.2 return((-(3+4)))'))

            self.eq(2.43, await core.callStorm('return((1.23 + $lib.cast(float, 1.2)))'))
            self.eq(0.03, await core.callStorm('return((1.23 - $lib.cast(float, 1.2)))'))
            self.eq(1.476, await core.callStorm('return((1.23 * $lib.cast(float, 1.2)))'))
            self.eq(1.025, await core.callStorm('return((1.23 / $lib.cast(float, 1.2)))'))
            self.eq(0.03, await core.callStorm('return((1.23 % $lib.cast(float, 1.2)))'))

            self.false(await core.callStorm('return((1.23 = 1))'))
            self.false(await core.callStorm('return((1 = 1.23))'))
            self.false(await core.callStorm('return((1.23 = 2.34))'))
            self.false(await core.callStorm('return((1.23 = $lib.cast(float, 2.34)))'))
            self.false(await core.callStorm('return(($lib.cast(float, 2.34) = 1.23))'))

            self.true(await core.callStorm('return((1.23 = 1.23))'))
            self.true(await core.callStorm('return((1.0 = 1))'))
            self.true(await core.callStorm('return((1 = 1.0))'))
            self.true(await core.callStorm('return((1.23 = $lib.cast(float, 1.23)))'))
            self.true(await core.callStorm('return(($lib.cast(float, 1.23) = 1.23))'))

            self.true(await core.callStorm('return((1.23 != 1))'))
            self.true(await core.callStorm('return((1 != 1.23))'))
            self.true(await core.callStorm('return((1.23 != 2.34))'))
            self.true(await core.callStorm('return((1.23 != $lib.cast(float, 2.34)))'))
            self.true(await core.callStorm('return(($lib.cast(float, 2.34) != 1.23))'))

            self.false(await core.callStorm('return((1.23 != 1.23))'))
            self.false(await core.callStorm('return((1.0 != 1))'))
            self.false(await core.callStorm('return((1 != 1.0))'))
            self.false(await core.callStorm('return((1.23 != $lib.cast(float, 1.23)))'))
            self.false(await core.callStorm('return(($lib.cast(float, 1.23) != 1.23))'))

            self.true(await core.callStorm('return((1.23 > 1))'))
            self.true(await core.callStorm('return((2 > 1.23))'))
            self.true(await core.callStorm('return((2.34 > 1.23))'))
            self.true(await core.callStorm('return((2.34 > $lib.cast(float, 1.23)))'))
            self.true(await core.callStorm('return(($lib.cast(float, 2.34) > 1.23))'))

            self.true(await core.callStorm('return((1.23 >= 1))'))
            self.true(await core.callStorm('return((2 >= 1.23))'))
            self.true(await core.callStorm('return((2.34 >= 1.23))'))
            self.true(await core.callStorm('return((2.34 >= $lib.cast(float, 1.23)))'))
            self.true(await core.callStorm('return(($lib.cast(float, 2.34) >= 1.23))'))

            self.true(await core.callStorm('return((1.23 < 2))'))
            self.true(await core.callStorm('return((1 < 1.23))'))
            self.true(await core.callStorm('return((1.23 < 2.34))'))
            self.true(await core.callStorm('return((1.23 < $lib.cast(float, 2.34)))'))
            self.true(await core.callStorm('return(($lib.cast(float, 1.23) < 2.34))'))

            self.true(await core.callStorm('return((1.23 <= 2))'))
            self.true(await core.callStorm('return((1 <= 1.23))'))
            self.true(await core.callStorm('return((1.23 <= 2.34))'))
            self.true(await core.callStorm('return((1.23 <= $lib.cast(float, 2.34)))'))
            self.true(await core.callStorm('return(($lib.cast(float, 1.23) <= 2.34))'))

            self.eq(await core.callStorm('return(($lib.cast(str, (5.3 / 2))))'), '2.65')
            self.eq(await core.callStorm('return(($lib.cast(str, (1.25 + 2.75))))'), '4.00')
            self.eq(await core.callStorm('return(($lib.cast(str, (0.00000000000000001))))'), '0.00000000000000001')
            self.eq(await core.callStorm('return(($lib.cast(str, (0.33333333333333333333))))'), '0.33333333333333333333')
            self.eq(await core.callStorm('return(($lib.cast(str, ($valu))))', opts={'vars': {'valu': math.nan}}), 'NaN')
            self.eq(await core.callStorm('return(($lib.cast(str, ($valu))))', opts={'vars': {'valu': math.inf}}), 'Infinity')
            self.eq(await core.callStorm('return(($lib.cast(str, ($valu))))', opts={'vars': {'valu': -math.inf}}), '-Infinity')

            guid = await core.callStorm('return($lib.guid((1.23)))')
            self.eq(guid, '2d2d2958944fea3cabb5b7ef36e5c7e9')

            await core.callStorm('$lib.globals.foo = bar')
            self.true(await core.callStorm("return(('foo' in $lib.globals))"))
            self.false(await core.callStorm("return(('newp' in $lib.globals))"))
            self.true(await core.callStorm("$foo=bar return(('foo' in $lib.vars))"))
            self.false(await core.callStorm("$foo=bar return(('newp' in $lib.vars))"))
            self.true(await core.callStorm("$foo=$lib.set(bar) return(('bar' in $foo))"))
            self.false(await core.callStorm("$foo=$lib.set(bar) return(('newp' in $foo))"))
            self.true(await core.callStorm("$foo=(['bar']) return(('bar' in $foo))"))
            self.false(await core.callStorm("$foo=(['bar']) return(('newp' in $foo))"))
            self.true(await core.callStorm("[test:str=foo] return(('.created' in $node.props))"))
            self.false(await core.callStorm("[test:str=foo] return(('newp' in $node.props))"))
            self.true(await core.callStorm("test:str=foo $node.data.set(foo, 1) return(('foo' in $node.data))"))
            self.false(await core.callStorm("test:str=foo return(('newp' in $node.data))"))
            self.true(await core.callStorm("test:str=foo $path.meta.foo = 1 return(('foo' in $path.meta))"))
            self.false(await core.callStorm("test:str=foo $path.meta.foo = 1 return(('newp' in $path.meta))"))
            self.true(await core.callStorm("test:str=foo $foo = 1 return(('foo' in $path.vars))"))
            self.false(await core.callStorm("test:str=foo $foo = 1 return(('newp' in $path.vars))"))
            self.true(await core.callStorm("return(('bar' in $foo))", opts={'vars': {'foo': {'bar': 'baz'}}}))
            self.false(await core.callStorm("return(('newp' in $foo))", opts={'vars': {'foo': {'bar': 'baz'}}}))

            self.false(await core.callStorm("return(('foo' not in $lib.globals))"))
            self.true(await core.callStorm("return(('newp' not in $lib.globals))"))
            self.false(await core.callStorm("$foo=bar return(('foo' not in $lib.vars))"))
            self.true(await core.callStorm("$foo=bar return(('newp' not in $lib.vars))"))
            self.false(await core.callStorm("$foo=$lib.set(bar) return(('bar' not in $foo))"))
            self.true(await core.callStorm("$foo=$lib.set(bar) return(('newp' not in $foo))"))
            self.false(await core.callStorm("$foo=(['bar']) return(('bar' not in $foo))"))
            self.true(await core.callStorm("$foo=(['bar']) return(('newp' not in $foo))"))
            self.false(await core.callStorm("return(('bar' not in $foo))", opts={'vars': {'foo': {'bar': 'baz'}}}))
            self.true(await core.callStorm("return(('newp' not in $foo))", opts={'vars': {'foo': {'bar': 'baz'}}}))

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm("return(('newp' in $foo))", opts={'vars': {'foo': 5}})

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm("return(('newp' not in $foo))", opts={'vars': {'foo': 5}})

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm("return((({}) in ({})))")

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm("return((({}) not in ({})))")

    async def test_ast_subgraph_light_edges(self):
        async with self.getTestCore() as core:
            await core.nodes('[ test:int=20 <(refs)+ { [test:guid=*] } ]')
            msgs = await core.stormlist('test:guid test:int', opts={'graph': True})
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(2, nodes)
            self.len(1, nodes[1][1]['path']['edges'])
            self.eq('refs', nodes[1][1]['path']['edges'][0][1]['verb'])

            msgs = await core.stormlist('test:guid test:int | graph --no-edges')
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(0, nodes[0][1]['path']['edges'])

            # a node deleted in a middle layer hides the edges below it, so the
            # projection must not include them either
            await core.nodes('[ test:str=x +(refs)> {[ test:int=1 ]} ]')

            fork00 = await core.callStorm('return($lib.view.get().fork().iden)')
            opts00 = {'view': fork00}

            fork01 = await core.callStorm('return($lib.view.get().fork().iden)', opts=opts00)
            opts01 = {'view': fork01}

            await core.nodes('test:str=x | delnode --force', opts=opts00)
            await core.nodes('[ test:str=x ]', opts=opts01)

            nodes = await core.nodes('test:str=x', opts=opts01)
            self.eq(1, nodes[0].lastlayr())
            xnid = s_common.int64un(nodes[0].nid)

            self.len(0, await core.nodes('test:str=x -(refs)> *', opts=opts01))

            # give test:int=1 a live out edge of its own. without one it has no n1
            # edges to count, so it would take the walk path no matter the limit and
            # the probe fallback would never run.
            await core.nodes('test:int=1 [ +(refs)> {[ test:str=y ]} ]', opts=opts01)

            # edgelimit=0 covers the pair probe fallback, the default covers the walk
            for edgelimit in (0, 3000):

                opts = dict(opts01)
                opts['graph'] = {'edges': True, 'degrees': 0, 'edgelimit': edgelimit}

                msgs = await core.stormlist('test:str=x test:int=1', opts=opts)
                nodes = [m[1] for m in msgs if m[0] == 'node']
                self.len(2, nodes)

                for node in nodes:
                    self.len(0, node[1]['path']['edges'])

            # the edges of an existing node are walked up front rather than in the
            # pipeline, so the deleted node must be bounded there as well or the
            # (refs) edge below the tombstone comes back as a reverse edge.
            opts = dict(opts01)
            opts['graph'] = {'edges': True, 'degrees': 0, 'existing': (xnid,)}

            msgs = await core.stormlist('test:int=1', opts=opts)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.len(0, nodes[0][1]['path']['edges'])

            # a node which was delayed for having too many edges is probed in
            # reverse when a later node arrives, which must be bounded too. give
            # test:str=x enough live edges to be delayed at a limit which still
            # lets test:int=1 take the walk path.
            await core.nodes('test:str=x [ +(refs)> {[ test:str=a test:str=b ]} ]', opts=opts01)

            opts = dict(opts01)
            opts['graph'] = {'edges': True, 'degrees': 0, 'edgelimit': 1}

            msgs = await core.stormlist('test:str=x test:int=1', opts=opts)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(2, nodes)

            intnode = [n for n in nodes if n[0][0] == 'test:int'][0]
            self.len(0, intnode[1]['path']['edges'])

    async def test_ast_storm_readonly(self):

        async with self.getTestCore() as core:

            self.len(1, await core.nodes('[ inet:ip=1.2.3.4 ]'))
            self.len(1, await core.nodes('inet:ip=1.2.3.4', opts={'readonly': True}))

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('[ inet:ip=1.2.3.4 ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ :asn=20 ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ -:asn ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ +#foo ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ -#foo ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ +#foo:bar=10 ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ -#foo:bar ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ :seen=2020 ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ -:seen ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ +(refs)> { inet:ip=1.2.3.4 } ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ -(refs)> { inet:ip=1.2.3.4 } ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ <(refs)+ { inet:ip=1.2.3.4 } ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip=1.2.3.4 [ <(refs)- { inet:ip=1.2.3.4 } ]', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('[ (inet:ip=1.2.3.4 :asn=20) ]', opts={'readonly': True})

            self.len(1, await core.nodes('inet:ip=1.2.3.4 | limit 10', opts={'readonly': True}))
            with self.raises(s_exc.IsReadOnly):
                self.len(1, await core.nodes('inet:ip=1.2.3.4 | delnode', opts={'readonly': True}))

            iden = await core.callStorm('return($lib.view.get().iden)')
            await core.nodes('view.list', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes(f'view.fork {iden}', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('$lib.view.get().fork()', opts={'readonly': True})

            with self.raises(s_exc.IsReadOnly):
                await core.nodes('inet:ip | limit 1 | tee { [+#foo] }', opts={'readonly': True})

            q = 'function func(arg) { $lib.print(`hello {$arg}`) return () } $func(world)'
            msgs = await core.stormlist(q, opts={'readonly': True})
            self.stormIsInPrint('hello world', msgs)

            q = 'function func(arg) { [test:str=$arg] return ($node) } $func(world)'
            with self.raises(s_exc.IsReadOnly) as cm:
                await core.nodes(q, opts={'readonly': True})

            q = 'function func(arg) { auth.user.addrule root $arg | return () } $func(hehe.haha)'
            msgs = await core.stormlist(q, opts={'readonly': True})
            self.stormIsInErr('auth:user.addRule() is not marked readonly safe.', msgs)

    async def test_ast_yield(self):

        async with self.getTestCore() as core:
            q = '$nodes = () [ inet:asn=10 inet:asn=20 ] $nodes.append($node) | spin | yield $nodes'
            nodes = await core.nodes(q)
            self.len(2, nodes)

            q = '$nodes = $lib.set() [ inet:asn=10 inet:asn=20 ] $nodes.add($node) | spin | yield $nodes'
            nodes = await core.nodes(q)
            self.len(2, nodes)

    async def test_ast_exprs(self):
        async with self.getTestCore() as core:
            self.len(1, await core.nodes('[test:str=QuickBrownFox]'))

            q = '''test:str $data=$node.value
            if ($data ~= "Brown") { $lib.print(yes) }
            else { $lib.print(no) }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('yes', msgs)

            q = '''test:str $data=$node.value
            if ($data ~= "brown") { $lib.print(yes) }
            else { $lib.print(no) }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('yes', msgs)

            q = '''test:str $data=$node.value
            if ($data ~= "(?-i:brown)") { $lib.print(yes) }
            else { $lib.print(no) }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('no', msgs)

            q = '''test:str $data=$node.value
            if ($data.lower() ~= "brown") { $lib.print(yes) }
            else { $lib.print(no) }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('yes', msgs)

            q = '''test:str $data=$node.value
            if ($data ~= "newp") { $lib.print(yes) }
            else { $lib.print(no) }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('no', msgs)

            q = '''test:str $data=$node.value
            if ($data ^= "Quick") { $lib.print(yes) }
            else { $lib.print(no) }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('yes', msgs)

            q = '''test:str $data=$node.value
            if ($data ^= "quick") { $lib.print(yes) }
            else { $lib.print(no) }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('no', msgs)

    async def test_ast_typed_arithmetic(self):

        oneday = 86400000000

        async with self.getTestCore() as core:

            # time - time -> duration
            q = '''$a=$lib.cast(time, '2020-01-02') $b=$lib.cast(time, '2020-01-01')
                   $r=($a - $b) return(($r.type, $r))'''
            self.eq(('duration', oneday), await core.callStorm(q))

            # operand order via subtraction must stay correct (negative -> raise)
            q = '''$a=$lib.cast(time, '2020-01-01') $b=$lib.cast(time, '2020-01-02')
                   return(($a - $b))'''
            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm(q)

            # time + duration -> time
            q = '''$a=$lib.cast(time, '2020-01-01') $d=$lib.cast(duration, '1D')
                   $r=($a + $d) return(($r.type, $lib.repr(time, $r)))'''
            typ, rep = await core.callStorm(q)
            self.eq('time', typ)
            self.eq('2020-01-02T00:00:00Z', rep)

            # time - duration -> time
            q = '''$a=$lib.cast(time, '2020-01-02') $d=$lib.cast(duration, '1D')
                   $r=($a - $d) return(($r.type, $lib.repr(time, $r)))'''
            typ, rep = await core.callStorm(q)
            self.eq('time', typ)
            self.eq('2020-01-01T00:00:00Z', rep)

            # duration + duration -> duration
            q = '''$a=$lib.cast(duration, '1D') $b=$lib.cast(duration, '12:00:00')
                   $r=($a + $b) return(($r.type, $r))'''
            self.eq(('duration', oneday + (oneday // 2)), await core.callStorm(q))

            # duration - duration -> duration
            q = '''$a=$lib.cast(duration, '2D') $b=$lib.cast(duration, '1D')
                   $r=($a - $b) return(($r.type, $r))'''
            self.eq(('duration', oneday), await core.callStorm(q))

            # duration + time -> time (commutative add, duration on the left)
            q = '''$d=$lib.cast(duration, '1D') $a=$lib.cast(time, '2020-01-01')
                   $r=($d + $a) return(($r.type, $lib.repr(time, $r)))'''
            typ, rep = await core.callStorm(q)
            self.eq('time', typ)
            self.eq('2020-01-02T00:00:00Z', rep)

            # duration * scalar -> duration (both operand orders)
            q = '''$a=$lib.cast(duration, '1D') $r=($a * 3) return(($r.type, $r))'''
            self.eq(('duration', oneday * 3), await core.callStorm(q))

            q = '''$a=$lib.cast(duration, '1D') $r=(3 * $a) return(($r.type, $r))'''
            self.eq(('duration', oneday * 3), await core.callStorm(q))

            # directional operators are not silently swapped: duration - time has
            # no typed handler, so it falls back to numeric math on the underlying
            # values rather than reusing the time - duration result
            q = '''$a=$lib.cast(time, '2020-01-01') $d=$lib.cast(duration, '1D')
                   $r=($d - $a) return($r.type)'''
            with self.raises(s_exc.NoSuchType):
                await core.callStorm(q)

            # a string operand on a time norms as a duration in either order
            q = '''$a=$lib.cast(time, '2020-01-01')
                   $r=($a + '1D') return(($r.type, $lib.repr(time, $r)))'''
            self.eq(('time', '2020-01-02T00:00:00Z'), await core.callStorm(q))

            q = '''$a=$lib.cast(time, '2020-01-01')
                   $r=('1D' + $a) return(($r.type, $lib.repr(time, $r)))'''
            self.eq(('time', '2020-01-02T00:00:00Z'), await core.callStorm(q))

            q = '''$a=$lib.cast(time, '2020-01-02')
                   $r=($a - '1D') return(($r.type, $lib.repr(time, $r)))'''
            self.eq(('time', '2020-01-01T00:00:00Z'), await core.callStorm(q))

            # ...but a time minus a time-string yields a duration
            q = '''$a=$lib.cast(time, '2020-01-02')
                   $r=($a - '2020-01-01') return(($r.type, $r))'''
            self.eq(('duration', oneday), await core.callStorm(q))

            # a string operand on a duration norms as a duration in either order
            q = '''$a=$lib.cast(duration, '1D') $r=($a + '1D') return(($r.type, $r))'''
            self.eq(('duration', oneday * 2), await core.callStorm(q))

            q = '''$a=$lib.cast(duration, '1D') $r=('1D' + $a) return(($r.type, $r))'''
            self.eq(('duration', oneday * 2), await core.callStorm(q))

            q = '''$a=$lib.cast(duration, '2D') $r=($a - '1D') return(($r.type, $r))'''
            self.eq(('duration', oneday), await core.callStorm(q))

            # ...but a duration plus a time-string yields a time
            q = '''$a=$lib.cast(duration, '1D')
                   $r=($a + '2020-01-01') return(($r.type, $lib.repr(time, $r)))'''
            self.eq(('time', '2020-01-02T00:00:00Z'), await core.callStorm(q))

            # subtracting a time from a duration is not meaningful
            q = '''$a=$lib.cast(duration, '1D') return(($a - '2020-01-01'))'''
            with self.raises(s_exc.BadTypeValu):
                await core.callStorm(q)

            # typed duration result still coerces to its int micros for numeric use
            q = '''$a=$lib.cast(time, '2020-01-02') $b=$lib.cast(time, '2020-01-01')
                   return((($a - $b) + 0))'''
            self.eq(oneday, await core.callStorm(q))

            # stormrepr of a typed result dispatches through the result type
            q = '''$a=$lib.cast(time, '2020-01-02') $b=$lib.cast(time, '2020-01-01')
                   return($lib.repr(duration, ($a - $b)))'''
            self.eq('1D 00:00:00', await core.callStorm(q))

            # regression: unsupported typed combos fall back to numeric math on
            # the underlying values, so the result has no model type
            q = '''$a=$lib.cast(time, '2020-01-01') $b=$lib.cast(time, '2020-01-01')
                   $r=($a + $b) return($r.type)'''
            with self.raises(s_exc.NoSuchType):
                await core.callStorm(q)

            q = '''$a=$lib.cast(time, '2020-01-01') $b=$lib.cast(time, '2020-01-01')
                   return(($a + $b))'''
            self.eq(1577836800000000 * 2, await core.callStorm(q))

            # an other operand that cannot be wrapped as a typed value (e.g. a
            # list) declines typed dispatch and falls back to numeric math
            q = '''$d=$lib.cast(duration, '1D') $x=([1]) return(($d + $x))'''
            with self.raises(s_exc.BadCast):
                await core.callStorm(q)

            # regression: plain numeric arithmetic is unaffected
            self.eq(5, await core.callStorm('return((2 + 3))'))

            # an operator with no typed handler coerces the typed value the same
            # way as its underlying value, for each of the numeric operators
            opers = ('/', '*', '%', '**', '>', '<', '>=', '<=')

            casts = (
                ("$v=2020 as time", "$r=(1577836800000000)"),
                ("$v=1D as duration", "$r=(86400000000)"),
                ("$v=5 as int", "$r=(5)"),
                ("$v=5 as str", "$r='5'"),
                ("$v=1 as bool", "$r=(true)"),
            )

            for cast, raw in casts:
                for oper in opers:
                    q = f'{cast} return(($v {oper} 3))'
                    valu = await core.callStorm(q)

                    q = f'{raw} return(($r {oper} 3))'
                    self.eq(valu, await core.callStorm(q))
                    self.eq(type(valu), type(await core.callStorm(q)))

                q = f'{cast} return((-$v))'
                self.eq(await core.callStorm(f'{raw} return((-$r))'),
                        await core.callStorm(q))

            # integer division stays floor division for an integer typed value
            self.eq(1577836800000, await core.callStorm('$v=2020 as time return(($v / 1000))'))
            self.eq(2, await core.callStorm('$v=5 as int return(($v / 2))'))
            self.eq(2, await core.callStorm('$v=5 return(($v / 2))'))

            # a node property value is typed and coerces the same way
            nodes = await core.nodes('[ test:int=10 ]')
            tick = nodes[0].get('.created')
            self.eq(tick // 1000, await core.callStorm('test:int=10 return((.created / 1000))'))

            # a float valued type still produces a Number
            self.eq(2.5, await core.callStorm('$v=5 as test:float return(($v / 2))'))

            # ...as does a hugenum type, whose normalized value is a formatted
            # string rather than a decimal
            self.eq(2.5, await core.callStorm('$v=5 as test:hugenum return(($v / 2))'))
            self.eq(2.75, await core.callStorm('$v=5.5 as test:hugenum return(($v / 2))'))

            q = '[ test:float=1 :closed=5 ] return((:closed / 2))'
            self.eq(2.5, await core.callStorm(q))

            q = '[ test:hugenum=1 :huge=5.5 ] return((:huge / 2))'
            self.eq(2.75, await core.callStorm(q))

    async def test_ast_optimization(self):

        calls = []

        origprop = s_view.View.nodesByProp
        origvalu = s_view.View.nodesByPropValu

        async def checkProp(self, name, reverse=False, virt=None):
            calls.append(('prop', name))
            async for node in origprop(self, name, reverse=reverse, virt=virt):
                yield node

        async def checkValu(self, name, cmpr, valu, reverse=False, virt=None):
            if virt is None:
                calls.append(('valu', name, cmpr, valu))
            else:
                calls.append(('virtvalu', name, virt, cmpr, valu))
            async for node in origvalu(self, name, cmpr, valu, reverse=reverse, virt=virt):
                yield node

        with mock.patch('synapse.lib.view.View.nodesByProp', checkProp):
            with mock.patch('synapse.lib.view.View.nodesByPropValu', checkValu):
                async with self.getTestCore() as core:

                    self.len(1, await core.nodes('[test:str=pivprop :hehe=visi]'))
                    self.len(1, await core.nodes('[test:int=5 :type=pivprop]'))
                    self.len(1, await core.nodes('[test:int=6]'))
                    self.len(1, await core.nodes('[test:int=7 :loc=us]'))
                    self.len(1, await core.nodes('[test:int=8 :loc=uk]'))
                    self.len(1, await core.nodes('[test:str=a :bar={test:str=a} :tick=19990101]'))
                    self.len(1, await core.nodes('[test:str=m :bar={test:str=m} :tick=20200101]'))

                    await core.nodes('.created [:seen=20200101]')
                    calls = []

                    nodes = await core.nodes('test:int +:loc=us')
                    self.len(1, nodes)
                    self.eq(calls, [('valu', 'test:int:loc', '=', 'us')])
                    calls = []

                    nodes = await core.nodes('test:int +:loc')
                    self.len(2, nodes)
                    self.eq(calls, [('prop', 'test:int:loc')])
                    calls = []

                    # an "and" offers the hints from both sides
                    nodes = await core.nodes('test:int +(.created and :loc=us)')
                    self.len(1, nodes)
                    self.eq(calls, [('valu', 'test:int:loc', '=', 'us')])
                    calls = []

                    nodes = await core.nodes('$loc=us test:int +:loc=$loc')
                    self.len(1, nodes)
                    self.eq(calls, [('valu', 'test:int:loc', '=', 'us')])
                    calls = []

                    nodes = await core.nodes('$prop=loc test:int +:$prop=us')
                    self.len(1, nodes)
                    self.eq(calls, [('valu', 'test:int:loc', '=', 'us')])
                    calls = []

                    # Don't optimize if a non-lift happens before the filter
                    nodes = await core.nodes('$loc=us test:int $loc=uk +:loc=$loc')
                    self.len(1, nodes)
                    self.eq(calls, [('prop', 'test:int')])
                    calls = []

                    nodes = await core.nodes('test:int:loc {$loc=:loc test:int +:loc=$loc}')
                    self.len(2, nodes)
                    exp = [
                        ('prop', 'test:int:loc'),
                        ('valu', 'test:int:loc', '=', 'uk'),
                        ('valu', 'test:int:loc', '=', 'us'),
                    ]
                    self.eq(calls, exp)
                    calls = []

                    nodes = await core.nodes('test:int +:seen')
                    self.len(4, nodes)
                    self.eq(calls, [('prop', 'test:int:seen')])
                    calls = []

                    # a filter on a virt lifts by the value of the virt
                    nodes = await core.nodes('test:int +:seen.min=20200101')
                    self.len(4, nodes)
                    self.eq(calls, [('virtvalu', 'test:int:seen', 'min', '=', '20200101')])
                    calls = []

                    # Should optimize both lifts
                    nodes = await core.nodes('test:int test:str +:seen@=2020')
                    self.len(7, nodes)
                    exp = [
                        ('valu', 'test:int:seen', '@=', '2020'),
                        ('valu', 'test:str2:seen', '@=', '2020'),
                        ('valu', 'test:str:seen', '@=', '2020'),
                    ]
                    self.eq(calls, exp)
                    calls = []

                    # Optimize pivprop filter a bit
                    nodes = await core.nodes('test:int +:type::hehe=visi')
                    self.len(1, nodes)
                    self.eq(calls, [('prop', 'test:int:type')])
                    calls = []

                    nodes = await core.nodes('test:int +:type::hehe')
                    self.len(1, nodes)
                    self.eq(calls, [('prop', 'test:int:type')])
                    calls = []

                    nodes = await core.nodes('test:str +:tick*range=(19701125, 20151212)')
                    self.len(1, nodes)
                    self.eq(calls, [
                        ('valu', 'test:str2:tick', 'range=', ['19701125', '20151212']),
                        ('valu', 'test:str:tick', 'range=', ['19701125', '20151212'])
                    ])
                    calls = []

                    # Shouldn't optimize this, make sure the edit happens
                    msgs = await core.stormlist('test:int | limit 1 | [:seen=now] +#notag')
                    self.len(1, [m for m in msgs if m[0] == 'edits'])
                    self.len(0, [m for m in msgs if m[0] == 'node'])
                    self.eq(calls, [('prop', 'test:int')])

                    calls = []

                    # Skip lifting forms when there is a prop filter for
                    # prop they don't have
                    msgs = await core.stormlist('test:int +:name')
                    self.stormHasNoWarnErr(msgs)
                    self.len(0, calls)

                    await core.nodes('[test:int=1 test:int=2 :type=foo]')
                    self.len(2, await core.nodes('test:int::type=foo'))

                    self.eq(calls, [
                        ('valu', 'test:int:type', '=', 'foo')
                    ])

                    await core.nodes('[test:str=foo :somestr=bar]')
                    calls = []

                    self.len(2, await core.nodes('test:int::type::somestr=bar'))
                    self.eq(calls, [('prop', 'test:int:type')])

    async def test_ast_pivchain_form_scope(self):
        '''
        A chain is resolved against the form of the node it runs on, so a hop which that
        form does not declare is reported the way the name the chain ends on would be.
        '''
        async with self.getTestCore() as core:

            await core.nodes('[ inet:asn=5 :registrant:name=visi ]')
            await core.nodes('[ inet:ip=1.2.3.4 :asn=5 ]')
            await core.nodes('[ inet:ip=5.6.7.8 ]')
            await core.nodes('[ test:str=a ]')

            # a chain the inbound form declares resolves, whether or not the filter is
            # folded into the lift. an oper between the two prevents the fold, so both
            # forms of every case below are checked.
            self.len(1, await core.nodes('inet:ip +:asn::registrant:name=visi'))
            self.len(1, await core.nodes('inet:ip limit 10 | +:asn::registrant:name=visi'))

            # reading a value through a hop the form does not declare raises, the same
            # way reading it through a property the form does not declare does
            for query in ('test:str limit 10 | +:asn::registrant:name=visi',
                          'test:str limit 10 | $x=:asn::registrant:name',
                          'test:str limit 10 | +:asn=5'):

                with self.raises(s_exc.NoSuchProp) as ectx:
                    await core.nodes(query)

                self.eq('test:str', ectx.exception.get('form'))

            with self.raises(s_exc.NoSuchProp):
                await core.callStorm('test:str limit 10 | return(:asn::registrant:name)')

            # ...while asking whether the node has one is answered rather than raised
            self.len(0, await core.nodes('test:str limit 10 | +:asn::registrant:name'))
            self.len(1, await core.nodes('test:str limit 10 | -:asn::registrant:name'))

            # a hop the form declares but the node has unset is an ordinary miss, as is
            # one which names a node that is gone
            self.len(0, await core.nodes('inet:ip=5.6.7.8 | +:asn::registrant:name=visi'))

            await core.nodes('inet:asn=5 | delnode --force')
            self.len(0, await core.nodes('inet:ip=1.2.3.4 | +:asn::registrant:name=visi'))

            # a stream carrying a form which cannot express the chain raises on reaching
            # it, rather than yielding only the nodes whose form can
            with self.raises(s_exc.NoSuchProp):
                await core.nodes('inet:ip test:str limit 10 | +:asn::registrant:name=visi')

            # a filter which follows the lift is folded into it. the fold narrows which
            # nodes are lifted and must not change what the filter would have answered,
            # so a property the form does not declare is reported either way.
            for query in ('test:str +:asn=5',
                          'test:str | +:asn=5',
                          'test:str +(:asn=5)',
                          'test:str +:asn::registrant:name=visi'):

                with self.raises(s_exc.NoSuchProp):
                    await core.nodes(query)

            # ...while a filter which only asks whether the node has the property is
            # answered for a form which has no such node without lifting it at all
            lifts = []
            origprop = s_view.View.nodesByProp

            async def nodesByProp(self, name, reverse=False):
                lifts.append(name)
                async for node in origprop(self, name, reverse=reverse):
                    yield node

            with mock.patch('synapse.lib.view.View.nodesByProp', nodesByProp):
                self.len(0, await core.nodes('test:str +:asn'))
                self.len(0, lifts)

                self.len(0, await core.nodes('test:str +:asn::registrant:name'))
                self.len(0, lifts)

    async def test_ast_tag_optimization(self):
        calls = []
        origtag = s_view.View.nodesByTag

        async def checkTag(self, tag, form=None, reverse=False):
            calls.append(('tag', tag, form))
            async for node in origtag(self, tag, form=form, reverse=reverse):
                yield node

        with mock.patch('synapse.lib.view.View.nodesByTag', checkTag):
            async with self.getTestCore() as core:
                self.len(1, await core.nodes('[inet:asn=200 :registrant:name=visi]'))
                self.len(1, await core.nodes('[test:int=12 +#visi]'))
                self.len(1, await core.nodes('[test:int=99 +#visi]'))

                nodes = await core.nodes('test:int +#$x', opts={'vars': {'x': 'visi'}})
                self.len(2, nodes)
                self.len(1, calls)
                self.eq(('tag', 'visi', 'test:int'), calls[0])

                calls = []
                # not for non-runtsafe
                nodes = await core.nodes('inet:asn:registrant:name $valu=:registrant:name test:int +#$valu')
                self.len(2, nodes)
                self.len(0, calls)

                nodes = await core.nodes('''
                    $tag = 'yeyeyeyeyeyeyeyeye'
                    if $x {
                        $tag = 'visi'
                    } else {
                        $tag = 'lolnope'
                    }
                    test:int +#$tag
                ''', opts={'vars': {'x': True}})
                self.len(2, nodes)
                self.len(1, calls)
                self.eq(('tag', 'visi', 'test:int'), calls[0])

                calls = []
                nodes = await core.nodes('test:int +#$x', opts={'vars': {'x': 'v*'}})
                self.len(2, nodes)
                self.len(0, calls)

    async def test_ast_cmdoper(self):

        async with self.getTestCore() as core:

            # Wait for migration event so we're not counting anything happening in there
            await self.waitForActiveMigration(core)

            evtl = asyncio.get_event_loop()
            beforecount = len(evtl._asyncgens)

            await core.nodes('[ inet:fqdn=vertex.link ]')

            # Make sure commands don't leave generators around
            self.eq(beforecount, len(evtl._asyncgens))

            await core.nodes('''
                $i=0
                while ($i < 200) {
                    inet:fqdn=vertex.link | limit 1 | spin |
                    $i = ($i+1)
                }
            ''')

            # Wait a second for cleanup
            await asyncio.sleep(1)
            self.eq(beforecount, len(evtl._asyncgens))

    async def test_ast_condeval(self):
        async with self.getTestCluster() as clus:
            core = clus.cortex
            self.len(1, await core.nodes('[ inet:ip=1.2.3.4 :asn=20 +#foo ] +$((true))'))
            self.len(0, await core.nodes('inet:ip=1.2.3.4  +(#foo and not #foo)'))
            self.len(0, await core.nodes('inet:ip=1.2.3.4  +$(:asn + 20 >= 42)'))

            opts = {'vars': {'sha256': hashlib.sha256(b'asdf').hexdigest()}}
            await core.nodes('[ file:bytes=({"sha256": $sha256}) ]', opts=opts)
            await (await core.getAxon()).put(b'asdf')
            self.len(1, await core.nodes('file:bytes +$lib.axon.has(:sha256)'))

    async def test_ast_walkcond(self):

        async with self.getTestCore() as core:

            iden = await core.callStorm('[ meta:source=* :name=woot ] return($node.repr())')
            opts = {'vars': {'iden': iden}}

            await core.nodes('[ inet:ip=5.5.5.5 ]')
            await core.nodes('[ inet:ip=1.2.3.4 <(seen)+ { meta:source=$iden } ]', opts=opts)

            with self.raises(s_exc.StormRuntimeError):
                self.len(1, await core.nodes('inet:ip=1.2.3.4 <(seen)- *=woot'))

            with self.raises(s_exc.NoSuchForm):
                self.len(1, await core.nodes('$foo=(null) inet:ip=1.2.3.4 <(seen)- $foo'))

            self.len(1, await core.nodes('inet:ip=1.2.3.4 <(seen)- *'))
            self.len(1, await core.nodes('inet:ip=1.2.3.4 <(seen)- meta:source'))
            self.len(1, await core.nodes('inet:ip=1.2.3.4 <(seen)- meta:source:name'))

            self.len(1, await core.nodes('inet:ip=1.2.3.4 <(seen)- meta:source=$iden', opts=opts))
            self.len(1, await core.nodes('inet:ip=1.2.3.4 <(seen)- meta:source:name^=wo'))
            self.len(1, await core.nodes('inet:ip=1.2.3.4 <(seen)- meta:source:name=woot'))

            self.len(0, await core.nodes('inet:ip=1.2.3.4 <(seen)- meta:source=*'))
            self.len(0, await core.nodes('inet:ip=1.2.3.4 <(seen)- meta:source:name^=vi'))
            self.len(0, await core.nodes('inet:ip=1.2.3.4 <(seen)- meta:source:name=visi'))

            self.len(0, await core.nodes('inet:ip=1.2.3.4 <(seen)- (inet:fqdn, inet:ip)'))
            self.len(1, await core.nodes('inet:ip=1.2.3.4 <(seen)- (meta:source, inet:fqdn)'))
            self.len(1, await core.nodes('function form() {return(meta:source)} inet:ip=1.2.3.4 <(seen)- $form()'))

            await core.nodes('[ inet:ip=1.2.3.4 <(seen)+ { [meta:source=*] } ]')
            self.len(2, await core.nodes('inet:ip=1.2.3.4 <(seen)- meta:source'))
            self.len(1, await core.nodes('inet:ip=1.2.3.4 <(seen)- meta:source:name'))

            # a walk destination matches the forms which inherit from it
            await core.nodes('[ meta:rule=(base,) :name=base :creator:name=ron ]')
            await core.nodes('[ it:app:yara:rule=(yara,) :name=yara :creator:name=ron ]')
            await core.nodes('[ it:app:snort:rule=(snort,) :name=snort :creator:name=ron ]')
            await core.nodes('[ risk:threat=* :name=vertex +(used)> { meta:rule } ]')

            self.len(3, await core.nodes('risk:threat:name=vertex -(used)> meta:rule'))
            self.len(3, await core.nodes('risk:threat:name=vertex -(used)> meta:rule:creator:name'))
            self.len(3, await core.nodes('risk:threat:name=vertex -(used)> meta:rule:creator:name=ron'))

            self.len(1, await core.nodes('risk:threat:name=vertex -(used)> meta:rule:name=yara'))
            self.len(1, await core.nodes('risk:threat:name=vertex -(used)> it:app:yara:rule'))
            self.len(0, await core.nodes('risk:threat:name=vertex -(used)> it:app:sigma:rule'))
            self.len(2, await core.nodes('risk:threat:name=vertex -(used)> (it:app:yara:rule, it:app:snort:rule)'))

    async def test_ast_contexts(self):
        async with self.getTestCore() as core:

            await core.nodes('[ inet:fqdn=vertex.link ]')

            async with s_test.matchContexts(self):

                await core.nodes("inet:fqdn -> { inet:fqdn=vertex.link } | limit 1")
                await core.nodes("function x() { inet:fqdn=vertex.link } yield $x() | limit 1")
                await core.nodes("yield ${inet:fqdn=vertex.link} | limit 1")
                await core.nodes("inet:fqdn parallel { } | limit 1")

                async for node in core.storm("function foo() { emit foo } for $x in $foo() { $lib.raise(foo, bar) }"):
                    pass

    async def test_ast_vars_missing(self):

        async with self.getTestCore() as core:
            q = '$ret = $ret $lib.print($ret)'
            mesgs = await core.stormlist(q)
            self.stormIsInErr('Missing variable: ret', mesgs)

            q = '$lib.concat($ret, foo) $lib.print($ret)'
            mesgs = await core.stormlist(q)
            self.stormIsInErr('Missing variable: ret', mesgs)

            q = '$ret=$lib.squeeeeeee($ret, foo) $lib.print($ret)'
            mesgs = await core.stormlist(q)
            self.stormIsInErr('Missing variable: ret', mesgs)

            mesgs = await core.stormlist(q, opts={'vars': {'ret': 'foo'}})
            self.stormIsInErr('Cannot find name [squeeeeeee]', mesgs)

            q = '$ret=({"bar": $ret})'
            mesgs = await core.stormlist(q)
            self.stormIsInErr('Missing variable: ret', mesgs)

            q = '$view = $lib.view.get() $lib.print($view)'
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('view', mesgs)

            q = '''
                $pipe = $lib.pipe.gen(${
                    $pipe.put(neato)
                    $pipe.put(burrito)
                })

                $lib.time.sleep(1)
                for $items in $pipe.slices(size=2) {
                    for $thingy in $items {
                        $lib.print($thingy)
                    }
                }
            '''
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('neato', mesgs)
            self.stormIsInPrint('burrito', mesgs)

            q = '''
                $foo = ${ $foo="NEAT" return($foo) }
                $bar = $foo.exec()
                $lib.print($foo)
            '''
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('NEAT', mesgs)

            q = '''
            function foo(x) {
                $x = "some special string"
                return($x)
            }

            $x = $foo((12))
            $lib.print($x)
            '''
            mesgs = await core.stormlist(q)
            self.stormIsInPrint('some special string', mesgs)

            q = '''
            [ inet:fqdn=foo.com ]
            +:newp
            $bar=:newp
            $lib.print($bar)
            $bar=bar
            '''
            with self.raises(s_exc.NoSuchVar) as err:
                await core.nodes(q)
            self.true(err.exception.errinfo.get('runtsafe'))

            q = '''
            [ inet:ip=1.2.3.4 ]
            { +:asn $bar=:asn }
            $lib.print($bar)
            '''
            with self.raises(s_exc.NoSuchVar) as err:
                await core.nodes(q)
            self.false(err.exception.errinfo.get('runtsafe'))

    async def test_ast_maxdepth(self):

        async with self.getTestCore() as core:

            q = '['
            for x in range(1000):
                q += f'inet:ip=([4, {x}]) '
            q += ']'

            with self.raises(s_exc.RecursionLimitHit) as cm:
                msgs = await core.nodes(q)
            self.isinstance(cm.exception.__cause__, RecursionError)

    async def test_ast_highlight(self):

        async with self.getTestCore() as core:
            text = '[ entity:contact=* :name=$visi ]'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('visi', text[off:end])

            text = '[ entity:contact=* :foo:bar=haha ]'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq(':foo:bar', text[off:end])

            text = 'init { $foo = $bar }'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('bar', text[off:end])

            text = 'inet:ipv5'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('inet:ipv5', text[off:end])

            text = 'inet:ipv5=127.0.0.1'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('inet:ipv5', text[off:end])

            text = '[ inet:ip=1.2.3.4 ] $x=:haha'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq(':haha', text[off:end])

            text = '$p=haha inet:ip $x=:$p'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq(':$p', text[off:end])

            text = 'inet:ip=haha'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('haha', text[off:end])

            text = '$lib.newp'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('newp', text[off:end])

            visi = (await core.addUser('visi'))['iden']
            text = '$users=$lib.auth.users.list() $lib.print($users.0.profile)'
            msgs = await core.stormlist(text, opts={'user': visi})
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('lib.print($users.0.profile)', text[off:end])

            text = '$lib.len(foo, bar)'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('lib.len(foo, bar)', text[off:end])
            self.stormIsInErr('$lib.len()', msgs)

            text = '$foo=$lib.pkg.get $foo()'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('foo()', text[off:end])
            self.stormIsInErr('$lib.pkg.get()', msgs)

            text = '$obj = $lib.pipe.gen(${ $obj.put() }) $obj.put(foo, bar, baz)'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('obj.put(foo, bar, baz)', text[off:end])
            self.stormIsInErr('pipe.put()', msgs)

            text = '$lib.lift.byNodeData(foo, bar, baz)'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('lib.lift.byNodeData(foo, bar, baz)', text[off:end])
            self.stormIsInErr('$lib.lift.byNodeData()', msgs)

            text = '$lft = $lib.lift.byNodeData $lft(foo, bar, baz)'
            msgs = await core.stormlist(text)
            errm = [m for m in msgs if m[0] == 'err'][0]
            off, end = errm[1][1]['highlight']['offsets']
            self.eq('lft(foo, bar, baz)', text[off:end])
            self.stormIsInErr('$lib.lift.byNodeData()', msgs)

            async def highlighteq(exp, text):
                msgs = await core.stormlist(text)
                errm = [m for m in msgs if m[0] == 'err'][0]
                off, end = errm[1][1]['highlight']['offsets']
                self.eq(exp, text[off:end])

            text = '''
                function willError() {
                    [ inet:tls:servercert=(("1.2.3.4", 10), {[crypto:x509:cert=*]}) ]
                    return($node)
                }
                yield $willError()
            '''
            await highlighteq('(("1.2.3.4", 10), {[crypto:x509:cert=*]})', text)

            await highlighteq('node.value', '[ test:str=foo test:int=$node.value ]')

            await highlighteq('newp', '[ test:str=foo :seen=newp ]')
            await highlighteq('newp', '[ test:str=foo :seen*unset=newp ]')
            await highlighteq('newp', '[ test:str=foo :seen=now :seen.precision=newp ]')

            await highlighteq('({"key": "val"})', '[ test:str=foo :polyarry+=({"key": "val"}) ]')

            await highlighteq('#$foo', '$foo=(1) [ test:str=foo +#$foo ]')

            await highlighteq('newp', '[ test:str=foo +#foo=newp ]')

            await core.nodes('''
                $regx = ((null), (null), "[0-9]{4}")
                $lib.model.tags.set(cno.cve, regex, $regx)
            ''')

            await highlighteq('#cno.cve.foo', '[ test:str=foo +#cno.cve.foo ]')
            await highlighteq('#cno.cve.foo', '[ test:str=foo +#cno.cve.foo=2024 ]')
            await highlighteq('newp', '[ test:str=foo +#cno.cve.1234=newp ]')

            await highlighteq('#$foo', '$foo=(1) #$foo')
            await highlighteq('#$foo', '$foo=(1) test:str=foo +#$foo')
            await highlighteq('foo', '$foo=(null) test:str=foo +#foo.$foo')

            await highlighteq('newp', '[ test:str=foo +#(foo).min=newp ]')

            await core.addTagProp('_ival', ('ival', {}), {})

            await highlighteq('+#foo:_ival=newp', '[ test:str=foo +#foo:_ival=newp ]')

    async def test_ast_bulkedges(self):

        async with self.getTestCore() as core:

            await core.nodes('for $x in $lib.range(1010) {[ it:dev:str=$x ]}')

            strtoffs = core.getView().layers[0].getEditIndx()

            q = '''
            [ inet:ip=1.2.3.4
                +(refs)> { for $x in $lib.range(1005) {[ it:dev:str=$x ]} }
            ]
            '''
            self.len(1, await core.nodes(q))
            self.len(1005, await core.nodes('inet:ip=1.2.3.4 -(refs)> *'))

            # node creation + 2 batches of edits
            nextoffs = core.getView().layers[0].getEditIndx()
            self.eq(strtoffs + 3, nextoffs)

            q = '''
            inet:ip=1.2.3.4
            [ -(refs)> { for $x in $lib.range(1010) {[ it:dev:str=$x ]} } ]
            '''
            self.len(1, await core.nodes(q))
            self.len(0, await core.nodes('inet:ip=1.2.3.4 -(refs)> *'))

            # 2 batches of edits
            self.eq(nextoffs + 2, core.getView().layers[0].getEditIndx())

            nodes = await core.nodes('syn:prop limit 1')
            with self.raises(s_exc.IsRuntForm):
                await nodes[0].delEdge('foo', 'bar')

            q = 'inet:ip=1.2.3.4 [ <(newp)+ { syn:prop } ]'
            with self.raises(s_exc.IsRuntForm):
                await core.nodes(q)

            q = 'syn:prop [ -(newp)> { inet:ip=1.2.3.4 } ]'
            with self.raises(s_exc.IsRuntForm):
                await core.nodes(q)

            q = 'inet:ip=1.2.3.4 [ <(newp)- { syn:prop } ]'
            with self.raises(s_exc.IsRuntForm):
                await core.nodes(q)

            q = 'inet:ip=1.2.3.4 [ -(newp)> { syn:prop } ]'
            with self.raises(s_exc.IsRuntForm):
                await core.nodes(q)

    async def test_ast_subgraph_2pass(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('''
                [ test:guid=40ebf9be8fb56bd60fff542299c1b5c2 +(refs)> {[ inet:ip=1.2.3.4 ]} ] inet:ip
            ''')
            news = nodes[0]
            ipv4 = nodes[1]

            msgs = await core.stormlist('test:guid inet:ip', opts={'graph': True})
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(2, nodes)
            self.eq(nodes[1][1]['path']['edges'], ((0, {'type': 'edge', 'verb': 'refs', 'reverse': True}),))

            opts = {'graph': {'existing': (s_common.int64un(news.nid),)}}
            msgs = await core.stormlist('inet:ip', opts=opts)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.eq(nodes[0][1]['path']['edges'], ((0, {'type': 'edge', 'verb': 'refs', 'reverse': True}),))

            opts = {'graph': {'existing': (s_common.int64un(ipv4.nid),)}}
            msgs = await core.stormlist('test:guid', opts=opts)
            nodes = [m[1] for m in msgs if m[0] == 'node']
            self.len(1, nodes)
            self.eq(nodes[0][1]['path']['edges'], ((1, {'type': 'edge', 'verb': 'refs'}),))

            msgs = await core.stormlist('test:guid inet:ip', opts={'graph': {'maxsize': 1}})
            self.len(1, [m[1] for m in msgs if m[0] == 'node'])
            self.stormIsInWarn('Graph projection hit max size 1. Truncating results.', msgs)

            msgs = await core.stormlist('test:guid', opts={'graph': {'pivots': ('--> *',)}})
            nodes = [m[1] for m in msgs if m[0] == 'node']
            # none yet...
            self.len(0, nodes[0][1]['path']['edges'])
            # one for the refs edge (via doedges) and one for the rule..
            self.len(2, nodes[1][1]['path']['edges'])

    async def test_ast_subgraph_caching(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'verbs': ('_selfrefs', '_awesome')}}
            await core.nodes('for $verb in $verbs { $lib.model.ext.addEdge(*, $verb, *, ({})) }', opts=opts)

            limits = (0, 1, 10, 255, 256, 10000)
            ipv4s = await core.nodes('[inet:ip=1.2.3.0/24]')
            neato = await core.nodes('''[
                test:str=neato +(refs)> { inet:ip }
            ]''')
            await core.nodes('[test:str=neato +(_selfrefs)> { test:str=neato }]')
            self.len(1, neato)

            intnid = s_common.int64un(neato[0].nid)
            nids = [intnid]
            opts = {
                'graph': {
                    'degrees': None,
                    'edges': True,
                    'refs': True,
                    'existing': nids
                },
                'nids': nids
            }

            def testedges(msgs):
                self.len(259, msgs)
                for m in msgs[:-2]:
                    if m[0] != 'node':
                        continue
                    node = m[1]
                    edges = node[1]['path']['edges']
                    self.len(1, edges)
                    edgenid, edgedata = edges[0]
                    self.eq(edgenid, intnid)
                    self.true(edgedata.get('reverse', False))
                    self.eq(edgedata['verb'], 'refs')
                    self.eq(edgedata['type'], 'edge')
                selfref = msgs[-2]
                node = selfref[1]
                edges = node[1]['path']['edges']
                self.len(258, edges)

            for limit in limits:
                opts['graph']['edgelimit'] = limit
                msgs = await core.stormlist('tee { --> * } { <-- * }', opts=opts)
                testedges(msgs)

            burrito = await core.nodes('[test:str=burrito <(_awesome)+ { inet:ip }]')
            self.len(1, burrito)

            for m in msgs:
                if m[0] != 'node':
                    continue
                node = m[1]
                nids.append(node[1]['nid'])

            opts['graph']['existing'] = nids
            opts['nids'] = [s_common.int64un(ipv4s[0].nid)]
            ipnids = [s_common.int64un(n.nid) for n in ipv4s]
            ipnids.append(s_common.int64un(neato[0].nid))
            for limit in limits:
                opts['graph']['edgelimit'] = limit
                msgs = await core.stormlist('tee { --> * } { <-- * }', opts=opts)
                self.len(4, msgs)

                node = msgs[1][1]
                self.eq(node[0], ('test:str', 'burrito'))
                edges = node[1]['path']['edges']
                self.len(256, edges)

                for edge in edges:
                    edgenid, edgedata = edge
                    self.isin(edgenid, ipnids)
                    self.true(edgedata.get('reverse', False))
                    self.eq(edgedata['verb'], '_awesome')
                    self.eq(edgedata['type'], 'edge')

                node = msgs[2][1]
                self.eq(node[0], ('test:str', 'neato'))
                self.len(256, edges)
                edges = node[1]['path']['edges']
                for edge in edges:
                    edgenid, edgedata = edge
                    self.isin(edgenid, ipnids)
                    self.eq(edgedata['type'], 'edge')
                    if edgedata['verb'] == '_selfrefs':
                        self.eq(edgenid, s_common.int64un(neato[0].nid))
                    else:
                        self.eq(edgedata['verb'], 'refs')
                        self.false(edgedata.get('reverse', False))

            opts['graph'].pop('existing', None)
            opts['nids'] = [s_common.int64un(neato[0].nid)]
            for limit in limits:
                opts['graph']['edgelimit'] = limit
                msgs = await core.stormlist('tee { --> * } { <-- * }', opts=opts)
                selfrefs = 0
                for m in msgs:
                    if m[0] != 'node':
                        continue

                    node = m[1]
                    form = node[0][0]
                    edges = node[1]['path'].get('edges', ())
                    if form == 'inet:ip':
                        self.len(0, edges)
                    elif form == 'test:str':
                        self.len(258, edges)
                        for e in edges:
                            self.isin(e[0], ipnids)
                            self.eq('edge', e[1]['type'])
                            if e[0] == s_common.int64un(neato[0].nid):
                                selfrefs += 1
                                self.eq('_selfrefs', e[1]['verb'])
                            else:
                                self.eq('refs', e[1]['verb'])
                self.eq(selfrefs, 2)

            boop = await core.nodes('[test:str=boop +(refs)> {[inet:ip=5.6.7.0/24]}]')
            await core.nodes('[test:str=boop <(refs)+ {[inet:ip=4.5.6.0/24]}]')
            self.len(1, boop)
            opts['nids'] = [s_common.int64un(boop[0].nid)]
            for limit in limits:
                opts['graph']['edgelimit'] = limit
                msgs = await core.stormlist('tee --join { --> * } { <-- * }', opts=opts)
                self.len(515, msgs)

    async def test_ast_subgraph_existing_prop_edges(self):

        async with self.getTestCore() as core:
            (fn,) = await core.nodes('[ file:bytes=(woot,) :md5=e5a23e8a2c0f98850b1a43b595c08e63 ]')
            fnid = s_common.int64un(fn.nid)

            rules = {
                'degrees': None,
                'edges': True,
                'refs': True,
                'existing': [fnid]
            }

            nodes = []

            async for node in core.view.iterStormPodes(':md5 -> crypto:hash:md5', opts={'nids': [fnid], 'graph': rules}):
                nodes.append(node)

                edges = node[1]['path'].get('edges')
                self.len(1, edges)
                self.eq(edges, [
                    [s_common.int64un(fn.nid), {
                        "type": "prop",
                        "prop": "md5",
                        "reverse": True
                    }]
                ])

                self.true(node[1]['path'].get('graph:seed'))

            self.len(1, nodes)

            # an existing nid which was deleted in the view no longer resolves to a
            # node, so it must be skipped rather than dereferenced
            fork = await core.callStorm('return($lib.view.get().fork().iden)')
            forkview = core.getView(fork)

            await core.nodes('file:bytes | delnode --force', opts={'view': fork})

            nodes = []

            async for node in forkview.iterStormPodes('crypto:hash:md5', opts={'graph': rules}):
                nodes.append(node)
                self.len(0, node[1]['path'].get('edges'))

            self.len(1, nodes)

    async def test_ast_subgraph_multipivot(self):
        async with self.getTestCore() as core:
            guid = s_common.guid()
            await core.nodes('''[
                (test:guid=$guid :size=1234 :tick=now) +(refs)> {[test:str=blorp]}
            ]''', opts={'vars': {'guid': guid}})

            opts = {
                'graph': {
                    'pivots': ('-> *', '-(refs)> *'),
                    'refs': True,
                    'degrees': 1
                }
            }

            nodes = []
            async for node in core.view.iterStormPodes('test:guid', opts=opts):
                nodes.append(node)

            opts = {
                'graph': {
                    'pivots': ('-(refs)> *', '-> *'),
                    'refs': True,
                    'degrees': 1
                }
            }
            nodes2 = []
            async for node in core.view.iterStormPodes('test:guid', opts=opts):
                    nodes2.append(node)

            self.eq(set(n[1]['nid'] for n in nodes), set(n[1]['nid'] for n in nodes2))
            self.len(3, nodes)
            ndefs = [n[0] for n in nodes]
            self.isin(('test:guid', guid), ndefs)
            self.isin(('test:str', 'blorp'), ndefs)
            self.isin(('test:int', 1234), ndefs)

    async def test_ast_double_init_fini(self):
        async with self.getTestCore() as core:
            q = '''
            init {$foo = bar $lib.print(`{$foo} {$wow}`) }
            init {$baz = hehe $lib.print('second init!') }
            $lib.print($baz)
            '''
            msgs = await core.stormlist(q, opts={'vars': {'wow': 'hehe'}})
            pmesgs = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(pmesgs, ['bar hehe', 'second init!', 'hehe'])

            q = '''
            init {$foo = bar $lib.print(`{$foo} {$wow}`) }
            init {$baz = hehe $lib.print('second init!') }
            $lib.print($baz)
            [test:str=stuff]
            $stuff = $node.value
            fini { $lib.print(fini1) }
            fini { $lib.print(`fini {$stuff}`) }
            '''
            msgs = await core.stormlist(q, opts={'vars': {'wow': 'hehe', 'stuff': None}})
            pmesgs = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(pmesgs, ['bar hehe', 'second init!', 'hehe', 'fini1', 'fini stuff'])

            q = '''
            init { $foo = bar }
            init { $baz = `foo={$foo}` }
            $lib.print($baz)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('foo=bar', msgs)

    async def test_ast_tagfilters(self):

        async with self.getTestCore() as core:

            await core.addTagProp('_score', ('int', {}), {})

            await core.nodes('[ test:str=foo +#tagaa=2023 +#tagaa:_score=5 <(refs)+ { test:str=foo } ]')
            await core.nodes('[ test:str=bar +#tagab=2024 +#tagab:_score=6 ]')
            await core.nodes('[ test:str=baz +#tagba=2023 +#tagba:_score=7 ]')
            await core.nodes('[ test:str=faz +#tagbb=2024 +#tagbb:_score=8 ]')

            self.len(2, await core.nodes('test:str +#taga*'))
            self.len(1, await core.nodes('test:str +#tagaa=2023'))
            self.len(1, await core.nodes('test:str +#taga* <(*)- *'))
            self.len(2, await core.nodes('$tag=taga* test:str +#$tag'))
            self.len(1, await core.nodes('$tag=tagaa test:str +#$tag=2023'))

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str +#taga*=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str +#taga*@=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str +#taga*>2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str +#taga*<(3+5)')

            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:str +#taga<(3+5)')

            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:str +#taga*newp>=2023')

            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:str $val=2023 +#(taga).min*newp=2023')

            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:str $val=2023 +#(taga).min*newp=$val')

            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:str $tag=tag +#($tag).min*newp=2023')

            with self.raises(s_exc.StormRuntimeError):
                await core.nodes('$tag=taga* test:str +#$tag=2023')

            with self.raises(s_exc.StormRuntimeError):
                await core.nodes('$tag=taga* test:str +#$"tag"=2023')

            with self.raises(s_exc.StormRuntimeError):
                await core.nodes('$tag=taga* test:str +#foo.$"tag"=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('$tag=taga* test:str +#foo*.$"tag"=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('$tag=taga test:str +#foo.$"tag".*=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('$tag=taga test:str +#foo.$"tag".*=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('$tag=taga test:str +#foo.$"tag".$"tag".*=2023')

            self.len(2, await core.nodes('test:str +#taga*:_score'))
            self.len(1, await core.nodes('test:str +#tagaa:_score=5'))
            self.len(1, await core.nodes('test:str +#tagaa:_score<(2+4)'))
            self.len(0, await core.nodes('test:str +#tagaa:_score<-5'))
            self.len(1, await core.nodes('test:str +#tagaa:_score*range=(4,6)'))
            self.len(0, await core.nodes('test:str +#taga*:_score <- *'))
            self.len(1, await core.nodes('test:str +#taga*:_score <(*)- *'))
            self.len(3, await core.nodes('test:str +#taga*:_score <+(*)- *'))
            self.len(2, await core.nodes('$tag=taga* test:str +#$tag:_score'))
            self.len(1, await core.nodes('$tag=tagaa test:str +#$tag:_score=5'))
            self.len(1, await core.nodes('$tag=tagaa test:str +#$tag:_score*range=(4,6)'))

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str +#taga*:_score=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str +#taga*:_score@=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str +#taga*:_score>2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str +#taga*:_score<(3+5)')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('test:str +#taga*:_score.min>=2023')

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('test:str +#tagaa:_score.min>=2023')

            with self.raises(s_exc.StormRuntimeError):
                await core.nodes('$tag=taga* test:str +#$tag:_score=2023')

            with self.raises(s_exc.StormRuntimeError):
                await core.nodes('$tag=taga* test:str +#foo.$"tag":_score=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('$tag=taga* test:str +#foo*.$"tag":_score=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('$tag=taga test:str +#foo.$"tag".*:_score=2023')

            with self.raises(s_exc.BadSyntax):
                await core.nodes('$tag=taga test:str +#foo.$"tag".$"tag".*:_score=2023')

    async def test_ast_virts(self):

        async with self.getTestCore() as core:

            await core.addTagProp('_ival', ('ival', {}), {})
            opts = {'vars': {
                'ival1': ('2020-01-01, 2025-01-02'),
                'ival2': ('2022-01-01, 2024-01-02'),
                'ival3': ('2023-01-01, 2026-01-02'),
                'ival4': ('2021-01-01, 2022-01-02'),
                'ival5': ('2025-01-01, ?')
            }}
            await core.nodes('''[
                (entity:campaign=(c1,) :period=$ival1 +#tag=$ival1 +#tag:_ival=$ival1)
                (entity:campaign=* :period=$ival2 +#tag=$ival2 +#tag:_ival=$ival2)
                (entity:campaign=* :period=$ival3 +#tag=$ival3 +#tag:_ival=$ival3)
                (entity:campaign=* :period=$ival4 +#tag=$ival4 +#tag:_ival=$ival4)
                (entity:campaign=* :period=$ival5 +#tag=$ival5 +#tag:_ival=$ival5)
                (entity:campaign=*)
                (entity:contributed=* :campaign=(c1,) as entity:campaign)
                (test:hasiface=foo :seen=$ival1)
                (test:hasiface=bar :seen=$ival2)
            ]''', opts=opts)

            self.len(6, await core.nodes('entity:campaign.created +entity:campaign.created>2000'))
            self.len(0, await core.nodes('entity:campaign.created +entity:campaign.created>now'))

            self.len(1, await core.nodes('entity:campaign.created +#(tag).min=2020'))
            self.len(1, await core.nodes('entity:campaign.created $tag=tag +#($tag).min=2020'))
            self.len(1, await core.nodes('entity:campaign.created $val=2020 +#(tag).min=$val'))
            self.len(1, await core.nodes('entity:campaign.created +#(tag).max=?'))
            self.len(1, await core.nodes('entity:campaign.created +#(tag).duration=?'))
            self.len(1, await core.nodes('entity:campaign.created +#tag:_ival.min=2020'))
            self.len(1, await core.nodes('entity:campaign.created +:period.began=2020'))

            # a filter which may hint the lift compares the value of the virt
            self.len(1, await core.nodes('entity:campaign +:period.began=2020'))
            self.len(1, await core.nodes('entity:campaign.created +entity:campaign:period.began=2020'))
            self.len(1, await core.nodes('test:hasiface +test:interface:seen.min=2020'))

            self.len(0, await core.nodes('#(newp).min'))

            ival = core.model.type('ival')

            async def check(lift, prop, tag, getr):
                for rev in (False, True):
                    if rev:
                        lift = f'reverse({lift})'
                        nodes = await core.nodes(lift)
                        nodes.reverse()
                    else:
                        nodes = await core.nodes(lift)

                    last = 0
                    self.len(5, nodes)
                    for node in nodes:
                        if prop is None:
                            valu = node.ndef[1]
                        elif tag is None:
                            valu = node.get(prop)
                            if not prop.startswith('#'):
                                valu = valu[1]
                        else:
                            valu = node.getTagProp(tag, prop)

                        valu = getr(valu)
                        self.ge(valu, last, msg=f'{valu}>={last} failed for lift {lift}')
                        last = valu

            tests = (
                ('#(tag)', '#tag', None, 'min', 'max'),
                ('#tag:_ival', '_ival', 'tag', 'min', 'max'),
                ('entity:campaign#(tag)', '#tag', None, 'min', 'max'),
                ('entity:campaign#tag:_ival', '_ival', 'tag', 'min', 'max'),
                ('entity:campaign:period', 'period', None, 'began', 'ended'),
            )

            for (lift, prop, tag, vmin, vmax) in tests:
                await check(f'{lift}.{vmin}', prop, tag, ival._getMin)
                await check(f'{lift}.{vmax}', prop, tag, ival._getMax)
                await check(f'{lift}.duration', prop, tag, ival._getDuration)

            queries = (
                '#(tag).min=2020 return(#(tag).min)',
                '#(tag).min=2020 for $i in (#(tag).min,) { return($i) }',
                'entity:campaign:period.began=2020 return(:period.began)',
                'entity:campaign:period.began=2020 $virt=began return(:period.$virt)',
                'entity:campaign#(tag).min=2020 return(#(tag).min)',
                'entity:campaign#tag:_ival.min=2020 return(#tag:_ival.min)',
                'entity:contributed return(:campaign::period.began)'
            )

            for query in queries:
                self.eq(1577836800000000, await core.callStorm(query))

            queries = (
                '#(tag).min=2020 return(#(tag).max)',
                '#(tag).min=2020 for $i in (#(tag).max,) { return($i) }',
                'entity:campaign:period.began=2020 return(:period.ended)',
                'entity:campaign:period.began=2020 $virt=ended return(:period.$virt)',
                'entity:campaign#(tag).min=2020 return(#(tag).max)',
                'entity:campaign#tag:_ival.min=2020 return(#tag:_ival.max)',
                'entity:contributed return(:campaign::period.ended)'
            )

            for query in queries:
                self.gt(await core.callStorm(query), 1577836800000000)

            self.none(await core.callStorm("return(#tag:_ival.max)"))

            with self.raises(s_exc.StormRuntimeError):
                query = await core.getStormQuery('$foo=#(tag).min')
                query.reqRuntSafe(None, None)

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('#(tag).newp')

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('#tag $lib.print(#(tag).newp)')

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('entity:campaign:period.newp')

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('entity:campaign $lib.print(:period.newp)')

            # a virt with no index of its own has no rows to lift by value
            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('it:exec:query:time.precision=day')

            self.eq(s_time.PREC_MICRO, await core.callStorm('[ it:exec:query=* :time=now ] return(:time.precision)'))
            self.eq(s_time.PREC_MICRO, await core.callStorm('it:exec:query  [ :time.precision?=newp ] return(:time.precision)'))
            self.eq(s_time.PREC_DAY, await core.callStorm('it:exec:query [ :time.precision=day ] return(:time.precision)'))
            self.len(1, await core.nodes('it:exec:query +:time.precision=day'))
            self.eq(s_time.PREC_HOUR, await core.callStorm('it:exec:query [ :time.precision=hour ] return(:time.precision)'))
            self.none(await core.callStorm('it:exec:query [ -:time ] return(:time.precision)'))
            self.eq(s_time.PREC_MONTH, await core.callStorm('[ it:exec:query=* :time=2024-03? ] return(:time.precision)'))

            self.eq(s_time.PREC_MICRO, await core.callStorm('[ ou:asset=* :period=now ] return(:period.precision)'))
            self.eq(s_time.PREC_DAY, await core.callStorm('ou:asset $prop=period [ :($prop).precision=day ] return(:($prop).precision)'))
            self.len(1, await core.nodes('ou:asset +:period.precision=day'))
            self.len(1, await core.nodes('ou:asset [ :period.precision=month ] +:period.precision=month'))
            self.none(await core.callStorm('ou:asset [ -:period ] return(:period.precision)'))

            nodes = await core.nodes('[test:str=bar :seen=(2020, 2022)]')
            nodes = await core.nodes('[test:str=bar :seen.min=2021]')
            self.propeq(nodes[0], 'seen', (1609459200000000, 1640995200000000, 31536000000000))

            nodes = await core.nodes('[test:str=bar :seen.min=2027]')
            self.propeq(nodes[0], 'seen', (1798761600000000, 1798761600000001, 1))

            nodes = await core.nodes('[test:str=bar -:seen :seen.min=2027]')
            self.propeq(nodes[0], 'seen', (1798761600000000, ival.unksize, ival.duratype.unkdura))

            nodes = await core.nodes('[test:str=bar :seen=(2022, 2027)]')
            nodes = await core.nodes('[test:str=bar :seen.max=2024]')
            self.propeq(nodes[0], 'seen', (1640995200000000, 1704067200000000, 63072000000000))

            nodes = await core.nodes('[test:str=bar :seen.max=2019]')
            self.propeq(nodes[0], 'seen', (1546300799999999, 1546300800000000, 1))

            nodes = await core.nodes('[test:str=bar -:seen :seen.max=2019]')
            self.propeq(nodes[0], 'seen', (ival.unksize, 1546300800000000, ival.duratype.unkdura))

            nodes = await core.nodes('[test:str=bar +#foo=(2021, 2023)]')
            nodes = await core.nodes('[test:str=bar +#(foo).min=2022]')
            self.eq(nodes[0].get('#foo'), (1640995200000000, 1672531200000000, 31536000000000))

            nodes = await core.nodes('[test:str=bar -#foo +#(foo).min=2022]')
            self.eq(nodes[0].get('#foo'), (1640995200000000, ival.unksize, ival.duratype.unkdura))

            nodes = await core.nodes('[test:str=bar +#foo=(2021, 2023)]')
            nodes = await core.nodes('$var=foo $virt=max [test:str=bar +#($var).$virt=2022]')
            self.eq(nodes[0].get('#foo'), (1609459200000000, 1640995200000000, 31536000000000))

            nodes = await core.nodes('[test:str=bar -#foo +#(foo).max=2022]')
            self.eq(nodes[0].get('#foo'), (ival.unksize, 1640995200000000, ival.duratype.unkdura))

            nodes = await core.nodes('[test:str=bar +?#(bar).max=newp]')
            self.none(nodes[0].get('#bar'))

            nodes = await core.nodes('$foo=(null) [test:str=notag +?#(foo.$foo).min=2025]')
            self.len(0, nodes[0].getTagNames())

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('[test:str=foo :hehe.min=newp]')

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('[test:str=foo :hehe.max=newp]')

            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('[test:str=foo +#(foo).newp=2025]')

            # Attempting to set a precision on a prop with no value raises BadTypeValu
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[test:str=newp :seen.precision=day]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[it:exec:query=* :time.precision=day]')

            nodes = await core.nodes('[test:str=newp :seen.precision?=day]')
            self.none(nodes[0].get('seen'))

            await core.nodes('''[
                (test:virtiface=(v1,) :server=tcp://1.2.3.4:80 :servers=(tcp://1.2.3.4:80, udp://2.3.4.5:90))
                (test:virtiface=(v2,) :server=udp://5.6.7.8:90)
                (test:virtiface=(v3,))
                (test:virtiface2=(v4,) :server=tcp://9.10.11.12:100)
                (test:str=piv1 :pivvirt=(v1,) as test:virtiface)
                (test:arrayprop=* :ints=(10, 20, 30))
                (test:pivcomp=(targ1, lulz1) :size=20)
                (inet:server=tcp://1.2.3.4:80)
                (inet:http:request=* :server=tcp://1.2.3.4:80)
                (test:guid=* :server=tcp://1.2.3.4:80)
            ]''')

            # VirtPropValue.getTypeValu with variable virt name
            valu = await core.callStorm('inet:server=tcp://1.2.3.4:80 $virt=ip return(.$virt)')
            self.nn(valu)

            # HasAbsPropCond for iface prop with virt, non-poly (Array) type
            self.len(0, await core.nodes('test:str=piv1 +test:virtarray:servers.size'))
            self.len(1, await core.nodes('test:virtiface=(v1,) +test:virtarray:servers.size'))
            self.len(0, await core.nodes('test:virtiface=(v3,) +test:virtarray:servers.size'))

            # AbsVirtPropCond non-poly (Array) prop with virt
            await core.nodes('[test:arrayprop=*]')
            self.len(1, await core.nodes('test:arrayprop +:ints +test:arrayprop:ints.size>1'))
            self.len(0, await core.nodes('test:arrayprop -:ints +test:arrayprop:ints.size>1'))

            # HasRelPropCond.hasProp NoSuchVirt exception when no allowed type has the virt
            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('test:virtiface=(v1,) +:server.newp')

            # HasAbsPropCond on a form with a meta prop
            self.len(1, await core.nodes('test:str=piv1 +test:str.created'))
            self.len(1, await core.nodes('test:str=piv1 +test:str.updated'))
            self.len(0, await core.nodes('test:str=piv1 -test:str.updated'))
            self.len(0, await core.nodes('test:virtiface=(v1,) +test:str.updated'))
            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('test:str=piv1 +test:str.newp')

            # AbsVirtPropCond with the poly's own virt on a secondary prop
            await core.nodes('''[
                (test:str=polyint :poly=5 as test:int)
                (test:str=polysrv :poly=tcp://1.2.3.4:80 as inet:server)
                (test:str=polynone)
            ]''')
            inbound = 'test:str=polyint test:str=polysrv test:str=polynone'

            nodes = await core.nodes(f'{inbound} +test:str:poly.type=test:int')
            self.eq(['polyint'], [n.ndef[1] for n in nodes])
            self.len(1, await core.nodes(f'{inbound} +:poly.type=test:int'))

            nodes = await core.nodes(f'{inbound} -test:str:poly.type=test:int')
            self.eq(['polysrv', 'polynone'], [n.ndef[1] for n in nodes])

            nodes = await core.nodes('test:str=polysrv +test:str:poly.port=80')
            self.eq(['polysrv'], [n.ndef[1] for n in nodes])

            # the reported shape against the real model
            await core.nodes('''
                $org = { [ ou:org=* :name="Military Unit 26165"] }
                $thr = { [ risk:threat=* :name="FANCY BEAR" :reporter:name=CrowdStrike ] }
                [ (risk:compromise=* :name=bad :actor=$org) (risk:compromise=* :name=lessbad :actor=$thr) ]
            ''')
            nodes = await core.nodes('risk:compromise -risk:compromise:actor.type=ou:org')
            self.eq([('base:name', 'lessbad')], [n.get('name') for n in nodes])

            # PropPivot non-poly dest form with virt
            self.ge(1, len(await core.nodes('inet:http:request :server.ip -> inet:server.ip')))

            # Invalid cmpr on non-poly (Array) prop filter with virt
            with self.raises(s_exc.NoSuchCmpr):
                await core.nodes('test:arrayprop +test:arrayprop:ints.size*newp=5')

            await core.nodes('''[
                (test:str=tagged +#foo=(2019, 2022))
                (test:str=untagged)
                (test:str=notime +#foo)
            ]''')

            # a tag virt filter matches only nodes which have the tag with timestamps
            inbound = 'test:str=tagged test:str=untagged test:str=notime'
            for filt in ('+#(foo).max>2021', '$tag=foo +#($tag).max>2021', '$valu=2021 +#(foo).max>$valu'):
                nodes = await core.nodes(f'{inbound} {filt}')
                self.eq(['tagged'], [node.ndef[1] for node in nodes])

            # a negative tag virt filter passes the nodes which the filter does not match
            for filt in ('-#(foo).max>2021', '$tag=foo -#($tag).max>2021', '$valu=2021 -#(foo).max>$valu'):
                nodes = await core.nodes(f'{inbound} {filt}')
                self.eq(['untagged', 'notime'], [node.ndef[1] for node in nodes])

            self.len(1, await core.nodes(f'{inbound} +#(foo).duration>1D'))
            self.len(2, await core.nodes(f'{inbound} -#(foo).duration>1D'))

            self.none(await core.callStorm('test:str=untagged return(#(foo).max)'))
            self.none(await core.callStorm('test:str=notime return(#(foo).max)'))

            # a tag carries only the virts derived from its interval
            with self.raises(s_exc.NoSuchVirt):
                await core.nodes('test:str=tagged +#(foo).precision=day')

            with self.raises(s_exc.NoSuchVirt):
                await core.callStorm('test:str=tagged return(#(foo).precision)')

    async def test_ast_tagpropvirtset_perms(self):
        '''
        Setting a tagprop virt is a tag edit and requires the tag add perms, the same
        way EditTagPropSet and EditTagVirtSet do.
        '''
        async with self.getTestCore() as core:

            await core.addTagProp('_ival', ('ival', {}), {})
            await core.nodes('[ test:str=foo +#a.b:_ival=2020 ]')

            layriden = core.getView().wlyr.iden

            user = await core.auth.addUser('lowly')
            await user.addRule((True, ('view', 'read')), gateiden=core.getView().iden)

            useropts = {'user': user.iden}

            with self.raises(s_exc.AuthDeny):
                await core.nodes('test:str=foo [ +#a.b:_ival.precision=day ]', opts=useropts)

            await user.addRule((True, ('node', 'tag', 'add')), gateiden=layriden)

            valu = await core.callStorm('''
                test:str=foo [ +#a.b:_ival.precision=day ] return(#a.b:_ival.precision)
            ''', opts=useropts)
            self.eq(s_time.PREC_DAY, valu)

    async def test_ast_tagvalu(self):

        async with self.getTestCore() as core:

            await core.nodes('[inet:fqdn=evil.com +#foo=(2019-09-08, 2021-09-08)]')
            await core.nodes('[inet:dns:a=(woot.com, 1.2.3.4) :seen=(2019-09-08, 2021-09-08)]')

            # a tag timestamp is repr'd the same way as an equivalent ival prop (SYN-10985)
            tagrepr = '2019-09-08T00:00:00Z - 2021-09-08T00:00:00Z'

            msgs = await core.stormlist('inet:fqdn=evil.com $time=#foo $lib.print($time)')
            self.stormIsInPrint(tagrepr, msgs)

            msgs = await core.stormlist('inet:dns:a $time=:seen $lib.print($time)')
            self.stormIsInPrint(tagrepr, msgs)

            # the tag value carries its type and normalized value like a prop value
            self.eq('ival', await core.callStorm('inet:fqdn=evil.com $time=#foo return($time.type)'))
            self.eq((1567900800000000, 1631059200000000, 63158400000000),
                    await core.callStorm('inet:fqdn=evil.com $time=#foo return($time)'))

            # the min/max/duration virts are reachable off the tag value
            self.eq(1567900800000000, await core.callStorm('inet:fqdn=evil.com $time=#foo return($time.min)'))
            self.eq(1631059200000000, await core.callStorm('inet:fqdn=evil.com $time=#foo return($time.max)'))

            # the wrapped tag value round-trips into an @= comparison against a
            # tag, tagprop and prop ival - the ival type resolves the operand.
            await core.addTagProp('_score', ('ival', {}), {})
            await core.nodes('inet:fqdn=evil.com [ +#foo:_score=(2019-09-08, 2021-09-08) ]')
            self.len(1, await core.nodes('inet:fqdn=evil.com $time=#foo +#foo@=$time'))
            self.len(1, await core.nodes('inet:fqdn=evil.com $time=#foo +#foo:_score@=$time'))
            self.len(1, await core.nodes('inet:dns:a $time=:seen +:seen@=$time'))

            # a tag with no time interval yields None, not the all-None sentinel
            await core.nodes('[inet:fqdn=bare.com +#foo]')
            self.none(await core.callStorm('inet:fqdn=bare.com $time=#foo return($time)'))

            # a missing tag yields None
            self.none(await core.callStorm('inet:fqdn=bare.com $time=#newp return($time)'))

    async def test_ast_righthand_relprop(self):
        async with self.getTestCore() as core:
            await core.nodes('''[
                (test:type10=one :intprop=21 :int2=21)
                (test:type10=two :intprop=21 :int2=29)
                (test:float=13.4 :closed=14.0 :open=14.0)
                (test:float=14.5 :closed=12.0 :open=13.0)
                (test:float=15.6 :closed=12.0)
                (test:float=16.7)
            ]''')

            nodes = await core.nodes('test:type10 +(:intprop = :int2)')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:type10', 'one'))

            nodes = await core.nodes('test:float +(:closed = 12.0 and :open)')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:float', 14.5))

            nodes = await core.nodes('test:float +(:open = (null))')
            self.len(0, nodes)

            nodes = await core.nodes('test:float +(:closed = :open)')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:float', 13.4))

            nodes = await core.nodes('test:float $foobar=:open +(:closed = $foobar)')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:float', 13.4))

            nodes = await core.nodes('test:type10 $foobar=:int2 +(:intprop = $foobar)')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:type10', 'one'))

    async def test_ast_propvalue(self):
        async with self.getTestCore() as core:

            # Create node with data prop, assign data prop to var, update var
            q = '[ it:exec:query=(test1,) :opts=({"foo": "bar"}) ] $opts=:opts $opts.bar = "baz"'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'opts', {'foo': 'bar'})

            q = '[ it:exec:query=(test1,) :opts=({"foo": "bar"}) ] $opts=:opts $opts.bar = "baz" [ :opts=$opts ]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'opts', {'foo': 'bar', 'bar': 'baz'})

            msgs = await core.stormlist('[ it:exec:query=(test2,) :opts=({"foo": "bar"}) ]')
            self.stormHasNoWarnErr(msgs)

            # Lift node with data prop, assign data prop to var, update var
            q = 'it:exec:query=(test2,) $opts=:opts $opts.bar = "baz"'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'opts', {'foo': 'bar'})

            q = 'it:exec:query=(test2,) $opts=:opts $opts.bar = "baz" [ :opts=$opts ]'
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.propeq(nodes[0], 'opts', {'foo': 'bar', 'bar': 'baz'})

            # Create node for the lift below
            q = '''
            [ test:str=foo
                :gprop={[ test:guid=* :raw=({"foo": "bar"}) ]}
            ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)

            # Lift node, get prop via implicit pivot, assign data prop to var, update var
            nodes = await core.nodes('''
                test:str $raw = :gprop::raw $raw.baz="box" | spin | test:guid
            ''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'raw', {'foo': 'bar'})

            nodes = await core.nodes('''
                test:str
                $raw = :gprop::raw
                $raw.baz="box" | spin |
                test:guid [ :raw=$raw ]
            ''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'raw', {'foo': 'bar', 'baz': 'box'})

    async def test_ast_subrunt_safety(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('[test:str=test1]')
            self.len(1, nodes)

            q = '''
            test:str=test1
            $test=$node.value
            [(test:str=test2 +(refs)> {test:str=$test})]
            '''
            nodes = await core.nodes(q)
            self.len(2, nodes)

            nodes = await core.nodes('test:str=test1 <(refs)- test:str')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'test2'))

            q = '''
            test:str=test2
            $valu=$node.value
            | spin |
            test:str=test1 -> { test:str=$valu }
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'test2'))

            q = '''
            $foo = bar
            $q = ${ $lib.print($foo) }
            for $x in $q { $lib.print(bar) }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('bar', msgs)

        # Should produce the same results in a macro sub-runtime
        async with self.getTestCore() as core:
            nodes = await core.nodes('[test:str=test1]')
            self.len(1, nodes)

            q = '''
            $q = ${
                test:str=test1
                $test=$node.value
                [(test:str=test2 +(refs)> {test:str=$test})]
            }
            $lib.macro.set(test.edge, $q)
            return((true))
            '''
            self.true(await core.callStorm(q))

            nodes = await core.nodes('macro.exec test.edge')
            self.len(2, nodes)

            nodes = await core.nodes('test:str=test1 <(refs)- test:str')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'test2'))

            q = '''
            $q = ${
                test:str=test2
                $valu=$node.value
                | spin |
                test:str=test1 -> { test:str=$valu }
            }
            $lib.macro.set(test.pivot, $q)
            return((true))
            '''
            self.true(await core.callStorm(q))

            nodes = await core.nodes('macro.exec test.pivot')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('test:str', 'test2'))

            q = '''
            $q = ${
                $foo = bar
                $q = ${ $lib.print($foo) }
                for $x in $q { $lib.print(bar) }
            }
            $lib.macro.set(test, $q)
            return((true))
            '''
            self.true(await core.callStorm(q))

            msgs = await core.stormlist('macro.exec test')
            self.stormIsInPrint('bar', msgs)

    async def test_ast_subq_runtsafety(self):

        async with self.getTestCore() as core:
            msgs = await core.stormlist('$foo={[test:str=foo] return($node.value)} $lib.print($foo)')
            self.stormIsInPrint('foo', msgs)

            msgs = await core.stormlist('$lib.print({[test:str=foo] return($node.value)})')
            self.stormIsInPrint('foo', msgs)

    async def test_ast_path_links(self):

        async with self.getTestCore() as core:  # type: s_cortex.Cortex

            opts = {'vars': {'verbs': ('_someedge',)}}
            await core.nodes('for $verb in $verbs { $lib.model.ext.addEdge(*, $verb, *, ({})) }', opts=opts)

            guid = s_common.guid()
            opts = {'vars': {'guid': guid}}

            burr = (await core.nodes('[test:comp=(1234, burrito)]'))[0]
            guid = (await core.nodes('[test:guid=$guid :size=176 :tick=now]', opts=opts))[0]
            comp = (await core.nodes('[test:complexcomp=(1234, STUFF) +#foo.bar]'))[0]
            tstr = (await core.nodes('[test:str=foobar :bar={[test:ro=ackbar]} :polyarry2={[test:guid=$guid test:auto=auto]}]', opts=opts))[0]
            arry = (await core.nodes('[test:arrayprop=* :ints=(3245, 678) :strs=("foo", "bar", "foobar")]'))[0]
            ostr = (await core.nodes('test:str=foo [ :bar={test:ro=ackbar} :polyarry2={[test:int=176]}]'))[0]
            pstr = (await core.nodes('test:str=bar [ :polyarry2={[test:guid=$guid test:auto=auto test:ro=ackbar]}]', opts=opts))[0]
            rstr = (await core.nodes('test:ro=ackbar', opts=opts))[0]

            await core.nodes('test:int=176 [ <(refs)+ { test:guid } ]')
            await core.nodes('test:int=176 [ <(_someedge)+ { test:guid } ]')
            await core.nodes('test:complexcomp [ <(refs)+ { test:arrayprop } ]')
            await core.nodes('test:complexcomp [ +(refs)> { test:ro } ]')

            small = (await core.nodes('test:int=176'))[0]
            large = (await core.nodes('test:int=1234'))[0]
            auto = (await core.nodes('test:auto'))[0]
            basetag = (await core.nodes('syn:tag=foo'))[0]
            tag = (await core.nodes('syn:tag=foo.bar'))[0]
            ro = (await core.nodes('test:ro'))[0]

            def _assert_edge(msgs, src, edge, nidx=0, eidx=0):
                nodes = [m[1] for m in msgs if m[0] == 'node']
                links = nodes[nidx][1].get('links')
                self.nn(links)
                self.lt(eidx, len(links))
                self.eq(links[eidx], (src.intnid(), edge))

            opts = {'node:opts': {'links': True}, 'vars': {'form': 'inet:ip'}}

            # non-runtsafe lift could be anything
            msgs = await core.stormlist('test:str=foobar $newform=$node.props.bar.type *$newform', opts=opts)
            _assert_edge(msgs, tstr, {'type': 'runtime'}, nidx=1)

            # FormPivot
            msgs = await core.stormlist('test:ro=ackbar -> test:str:bar', opts=opts)
            _assert_edge(msgs, rstr, {'type': 'prop', 'prop': 'bar', 'reverse': True})

            # plain old pivot
            msgs = await core.stormlist('test:int=176 -> test:guid:size', opts=opts)
            _assert_edge(msgs, small, {'type': 'prop', 'prop': 'size', 'reverse': True})

            # <syn:tag> -> <form>
            msgs = await core.stormlist('syn:tag=foo.bar -> test:complexcomp', opts=opts)
            _assert_edge(msgs, tag, {'type': 'tag', 'tag': 'foo.bar', 'reverse': True})

            # refs out - prop
            msgs = await core.stormlist('test:complexcomp -> test:int', opts=opts)
            _assert_edge(msgs, comp, {'type': 'prop', 'prop': 'foo'})

            # refs out - array
            msgs = await core.stormlist('test:arrayprop -> test:int', opts=opts)
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'ints'})
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'ints'}, nidx=1)

            # refs out - poly
            msgs = await core.stormlist('test:str -> test:ro', opts=opts)
            _assert_edge(msgs, pstr, {'type': 'prop', 'prop': 'polyarry2'})
            _assert_edge(msgs, ostr, {'type': 'prop', 'prop': 'bar'}, nidx=1)
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'bar'}, nidx=2)

            # refs out - polyarray
            msgs = await core.stormlist('test:str -> test:auto', opts=opts)
            _assert_edge(msgs, pstr, {'type': 'prop', 'prop': 'polyarry2'})
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'polyarry2'}, nidx=1)

            # reverse prop refs
            msgs = await core.stormlist('test:int -> test:complexcomp', opts=opts)
            _assert_edge(msgs, large, {'type': 'prop', 'prop': 'foo', 'reverse': True})

            # reverse array refs
            msgs = await core.stormlist('test:int -> test:arrayprop', opts=opts)
            sixer = (await core.nodes('test:int=678'))[0]
            thou = (await core.nodes('test:int=3245'))[0]
            _assert_edge(msgs, sixer, {'type': 'prop', 'prop': 'ints', 'reverse': True})
            _assert_edge(msgs, thou, {'type': 'prop', 'prop': 'ints', 'reverse': True}, nidx=1)

            # reverse poly refs
            msgs = await core.stormlist('test:ro -> test:str', opts=opts)
            _assert_edge(msgs, ro, {'type': 'prop', 'prop': 'bar', 'reverse': True})

            # reverse poly array refs
            msgs = await core.stormlist('test:auto -> test:str', opts=opts)
            _assert_edge(msgs, auto, {'type': 'prop', 'prop': 'polyarry2', 'reverse': True})

            # PivotOut syn:tag
            msgs = await core.stormlist('syn:tag -> *', opts=opts)
            _assert_edge(msgs, basetag, {'type': 'tag', 'tag': 'foo', 'reverse': True})
            _assert_edge(msgs, tag, {'type': 'tag', 'tag': 'foo.bar', 'reverse': True}, nidx=1)

            # PivotOut prop
            msgs = await core.stormlist('test:guid -> *', opts=opts)
            _assert_edge(msgs, guid, {'type': 'prop', 'prop': 'size'})

            # PivotOut prop array
            msgs = await core.stormlist('test:arrayprop -> *', opts=opts)
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'ints'})
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'ints'}, nidx=1)
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'strs'}, nidx=2)
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'strs'}, nidx=3)
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'strs'}, nidx=4)

            # PivotOut prop poly and poly array
            msgs = await core.stormlist('test:str=foobar -> *', opts=opts)
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'bar'})
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'polyarry2'}, nidx=1)
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'polyarry2'}, nidx=2)

            # PivotToTags
            msgs = await core.stormlist('test:complexcomp -> #', opts=opts)
            _assert_edge(msgs, comp, {'type': 'tag', 'tag': 'foo.bar'})

            # PivotIn prop
            msgs = await core.stormlist('test:int=176 <- *', opts=opts)
            _assert_edge(msgs, small, {'type': 'prop', 'prop': 'size', 'reverse': True})

            # PivotIn array prop
            msgs = await core.stormlist('test:str=foobar <- *', opts=opts)
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'strs', 'reverse': True})

            # PivotIn poly
            msgs = await core.stormlist('test:ro <- *', opts=opts)
            _assert_edge(msgs, ro, {'type': 'prop', 'prop': 'bar', 'reverse': True})

            # PivotIn array poly
            msgs = await core.stormlist('test:auto <- *', opts=opts)
            _assert_edge(msgs, auto, {'type': 'prop', 'prop': 'polyarry2', 'reverse': True})

            # PropPivotOut prop
            msgs = await core.stormlist('test:guid :size -> *', opts=opts)
            _assert_edge(msgs, guid, {'type': 'prop', 'prop': 'size'})

            # PropPivotOut poly
            msgs = await core.stormlist('test:str=foobar :bar -> *', opts=opts)
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'bar'})

            # PropPivotOut array
            msgs = await core.stormlist('test:arrayprop :ints -> *', opts=opts)
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'ints'})
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'ints'}, nidx=1)

            # PropPivotOut array poly
            msgs = await core.stormlist('test:str=foobar :polyarry2 -> *', opts=opts)
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'polyarry2'})
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'polyarry2'}, nidx=1)

            # PropPivot prop to form
            msgs = await core.stormlist('test:guid :size -> test:int', opts=opts)
            _assert_edge(msgs, guid, {'type': 'prop', 'prop': 'size'})

            # PropPivot poly prop
            msgs = await core.stormlist('test:str :bar -> test:ro', opts=opts)
            _assert_edge(msgs, ostr, {'type': 'prop', 'prop': 'bar'})
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'bar'}, nidx=1)

            # PropPivot array
            msgs = await core.stormlist('test:arrayprop :ints -> test:int', opts=opts)
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'ints'})
            _assert_edge(msgs, arry, {'type': 'prop', 'prop': 'ints'}, nidx=1)

            # PropPivot src poly array
            msgs = await core.stormlist('test:str=foobar :polyarry2 -> test:guid', opts=opts)
            _assert_edge(msgs, tstr, {'type': 'prop', 'prop': 'polyarry2'})

            # prop to prop
            msgs = await core.stormlist('test:comp :hehe -> test:complexcomp:foo', opts=opts)
            _assert_edge(msgs, burr, {'type': 'prop', 'prop': 'hehe', 'dest': 'test:complexcomp:foo'})

            # N1Walk
            msgs = await core.stormlist('test:arrayprop -(*)> *', opts=opts)
            _assert_edge(msgs, arry, {'type': 'edge', 'verb': 'refs'})

            # N2Walk
            msgs = await core.stormlist('test:complexcomp <(*)- *', opts=opts)
            _assert_edge(msgs, comp, {'type': 'edge', 'verb': 'refs', 'reverse': True})

            # N1WalkNPivo
            msgs = await core.stormlist('test:complexcomp --> *', opts=opts)
            _assert_edge(msgs, comp, {'type': 'prop', 'prop': 'foo'})
            _assert_edge(msgs, comp, {'type': 'edge', 'verb': 'refs'}, nidx=1)

            # N2WalNkPivo
            msgs = await core.stormlist('test:int=176 <-- *', opts=opts)
            _assert_edge(msgs, small, {'type': 'prop', 'prop': 'size', 'reverse': True})
            _assert_edge(msgs, small, {'type': 'prop', 'prop': 'polyarry2', 'reverse': True}, nidx=1)
            _assert_edge(msgs, small, {'type': 'edge', 'verb': 'refs', 'reverse': True}, nidx=2)
            _assert_edge(msgs, small, {'type': 'edge', 'verb': '_someedge', 'reverse': True}, nidx=3)

            # selector records the interface or form name that selected a node
            await core.addTagProp('_score', ('int', {}), {})
            q = '''[
                (it:host=(h0,) :name=foo +#foo.bar=2021 +#foo.bar:_score=10)
                (it:physical:host=(h1,) :name=foo +#foo.bar=2021 +#foo.bar:_score=10)
                (it:virtual:host=(h2,) :name=bar :parent={it:physical:host=(h1,)})
                (it:cloud:host=(h3,) :name=foo :id=abc :parent={it:physical:host=(h1,)})
                (file:bytes=(f0,) :md5=d41d8cd98f00b204e9800998ecf8427e :sha1=da39a3ee5e6b4b0d3255bfef95601890afd80709)
                (meta:rule=(r0,) :ids=(foo,))
                (it:app:yara:rule=(r1,) :ids=(foo,))
                (test:str=walk +(refs)> {it:host crypto:hash})
                (test:str=it:host)
                (inet:http:request=(r0,) :server=tcp://1.2.3.4:80)
            ]'''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)

            ifhash = {'type': 'interface', 'name': 'crypto:hash'}
            ifsvc = {'type': 'interface', 'name': 'inet:service:object'}
            pahost = {'type': 'form', 'name': 'it:host'}
            pavirt = {'type': 'form', 'name': 'it:virtual:host'}
            parule = {'type': 'form', 'name': 'meta:rule'}
            phost = {'type': 'form', 'name': 'it:physical:host'}
            chost = {'type': 'form', 'name': 'it:cloud:host'}
            fstr = {'type': 'form', 'name': 'test:str'}
            freq = {'type': 'form', 'name': 'inet:http:request'}

            async def selector(text, opts=None):
                if opts is None:
                    opts = {'node:opts': {'selector': True}}

                msgs = await core.stormlist(text, opts=opts)
                self.stormHasNoWarnErr(msgs)
                return sorted([(m[1][0][0], m[1][1].get('selector')) for m in msgs if m[0] == 'node'], key=str)

            hosts = [
                ('it:cloud:host', pahost),
                ('it:host', pahost),
                ('it:physical:host', pahost),
                ('it:virtual:host', pahost),
            ]
            fooh = [
                ('it:cloud:host', pahost),
                ('it:host', pahost),
                ('it:physical:host', pahost),
            ]
            tagh = [
                ('it:host', pahost),
                ('it:physical:host', pahost),
            ]
            hashes = [
                ('crypto:hash:md5', ifhash),
                ('crypto:hash:sha1', ifhash),
            ]
            rules = [('it:app:yara:rule', parule), ('meta:rule', parule)]

            # lifts
            self.eq(hashes, await selector('crypto:hash'))
            self.eq(hosts, await selector('it:host'))
            self.eq([('it:cloud:host', pavirt), ('it:virtual:host', pavirt)], await selector('it:virtual:host'))
            self.eq(hosts, await selector('it:host:name'))
            self.eq(fooh, await selector('it:host:name=foo'))
            self.eq([('it:cloud:host', pahost), ('it:virtual:host', pahost)], await selector('it:host:parent::name=foo'))
            self.eq([('it:cloud:host', ifsvc)], await selector('inet:service:object:id=abc'))
            self.eq(hosts, await selector('it:host.created'))
            self.eq(hosts, await selector('it:host.created>2000'))
            self.eq(rules, await selector('meta:rule:ids*[=foo]'))
            self.eq(rules, await selector('meta:rule:ids*[.type=base:id]'))
            self.eq(tagh, await selector('it:host#foo.bar'))
            self.eq(tagh, await selector('it:host#foo.bar=2021'))
            self.eq(tagh, await selector('it:host#(foo.bar).min'))
            self.eq(tagh, await selector('it:host#(foo.bar).min=2021'))
            self.eq(tagh, await selector('it:host#foo.bar:_score=10'))
            self.eq(sorted([('test:str', fstr)] + hosts, key=str), await selector('test:str=it:host $f=$node.value *$f'))

            # a concrete form selects its own nodes; prefixes and tags set no selector
            self.eq([('it:physical:host', phost)], await selector('it:physical:host'))
            prefix = await selector('it:host*')
            self.len(6, prefix)
            self.true(all(n[1] is None for n in prefix))
            self.eq([('it:host', None), ('it:physical:host', None), ('test:complexcomp', None)], await selector('#foo.bar'))

            # filters and non-yielding commands keep it
            self.eq(fooh, await selector('it:host +:name=foo | uniq | tee { +:name=foo }'))
            self.eq(sorted(fooh * 2, key=str), await selector('it:host +:name=foo for $x in (1, 2) {}'))

            # the same node may be selected by different names
            self.eq([('it:cloud:host', pahost), ('it:host', pahost), ('it:physical:host', pahost), ('it:physical:host', phost)],
                    await selector('tee { it:host:name=foo } { it:physical:host }'))

            # explicit interface and parent form pivots set it
            self.eq(hashes, await selector('file:bytes -> crypto:hash'))
            self.eq([('it:physical:host', pahost)] * 2, await selector('it:host :parent -> it:host'))
            self.eq([('it:physical:host', pahost)] * 2, await selector('$f=it:host it:host :parent -> $f'))
            self.eq([('it:physical:host', phost)] * 2, await selector('it:host :parent -> it:physical:host'))
            self.eq([('it:cloud:host', pahost), ('it:virtual:host', pahost)], await selector('it:physical:host -> it:host:parent'))

            ifreq = {'type': 'interface', 'name': 'inet:proto:request'}
            opts = {'node:opts': {'selector': True},
                    'vars': {'p': 'inet:proto:request:server', 'l': ['inet:proto:request:server', 'inet:http:request:server']}}
            self.eq([('inet:http:request', ifreq)], await selector('inet:server -> $p', opts=opts))
            self.eq([('inet:http:request', freq), ('inet:http:request', ifreq)], await selector('inet:server -> $l', opts=opts))
            self.eq([('inet:http:request', ifreq)], await selector('inet:ip=1.2.3.4 -> inet:proto:request:server.ip'))
            self.eq([('inet:http:request', ifreq)], await selector('inet:ip=1.2.3.4 -> ($p).ip', opts=opts))
            self.eq([('inet:http:request', freq), ('inet:http:request', ifreq)], await selector('inet:ip=1.2.3.4 -> ($l).ip', opts=opts))

            # other pivots clear it
            self.eq([('file:bytes', None)] * 2, await selector('crypto:hash <- *'))
            self.eq([('crypto:hash:md5', None), ('crypto:hash:sha1', None)], await selector('file:bytes -> *'))

            # edge walks with an interface or parent form destination set it
            self.eq(hosts, await selector('test:str=walk -(refs)> it:host'))
            self.eq(sorted(hashes + hosts, key=str), await selector('test:str=walk -(refs)> (crypto:hash, it:host)'))
            self.eq([('it:cloud:host', pahost)], await selector('test:str=walk -(refs)> it:host:id'))
            self.eq([('it:physical:host', phost)], await selector('test:str=walk -(refs)> it:physical:host'))
            self.eq(sorted(hashes + [('it:physical:host', None)], key=str), await selector('test:str=walk -(refs)> (crypto:hash, it:physical*)'))
            self.eq([('test:str', None)] * 4, await selector('it:host <(refs)- *'))

            # a walk to several names prefers the node's own form, then the nearest parent form, then interfaces
            self.eq([('it:cloud:host', chost)], await selector('test:str=walk -(refs)> (it:host, it:cloud:host) +it:cloud:host'))
            self.eq([('it:cloud:host', pavirt)], await selector('test:str=walk -(refs)> (it:host, it:virtual:host) +it:cloud:host'))
            self.eq([('it:cloud:host', pahost)], await selector('test:str=walk -(refs)> (inet:service:object, it:host) +it:cloud:host'))
            self.eq([('it:cloud:host', ifsvc)], await selector('test:str=walk -(refs)> (meta:rule, inet:service:object) +it:cloud:host'))

            # walks only use the destination names which matched the node, and never a wildcard
            q = '''[
                (it:cloud:host=(h4,) :name=noid)
                (test:str=walk2 +(refs)> { it:cloud:host=(h4,) it:physical:host=(h1,) })
                (test:str=n2 <(refs)+ { it:cloud:host=(h4,) })
            ]'''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)

            self.eq([('it:cloud:host', pahost)], await selector('test:str=walk2 -(refs)> (it:cloud:host:id, it:host) +:name=noid'))
            self.eq([('it:cloud:host', ifsvc)], await selector('test:str=walk2 -(refs)> (it:host:id, inet:service:object)'))
            self.eq([('it:cloud:host', pahost)], await selector('test:str=walk2 -(refs)> it:host:name=noid'))
            self.eq([('it:cloud:host', chost)], await selector('test:str=walk2 -(refs)> (it:host:name, it:cloud:host:name)=noid'))
            self.eq([('it:cloud:host', pahost), ('it:host', pahost), ('it:physical:host', pahost)],
                    await selector('test:str=walk -(refs)> (it:host:name, it:cloud:host:id)=foo'))
            self.eq([('it:cloud:host', pahost)], await selector('test:str=walk2 -(refs)> (it:host, it:physical:host)=(h4,)'))
            self.eq([('it:cloud:host', None), ('it:physical:host', None)], await selector('test:str=walk2 -(refs)> (it:host, *)'))
            self.eq([('it:cloud:host', pahost)], await selector('test:str=n2 <(refs)- it:host'))

            # a wildcard which also matches the node leaves it unset unless a named destination matched it
            self.eq([('it:physical:host', None)], await selector('test:str=walk2 -(refs)> it:physical*'))
            self.eq([('it:cloud:host', None)], await selector('test:str=walk2 -(refs)> (it:host:id, it:cloud*)'))
            self.eq([('it:cloud:host', pahost)], await selector('test:str=walk -(refs)> (it:host:id, it:cloud*)'))

    async def test_ast_varlistset(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'blob': ('vertex.link', '9001')}}
            text = '($fqdn, $crap) = $blob [ inet:fqdn=$fqdn ]'

            nodes = await core.nodes(text, opts=opts)
            self.len(1, nodes)
            for node in nodes:
                self.eq(node.ndef, ('inet:fqdn', 'vertex.link'))

            now = s_common.now()
            ret = await core.callStorm('($foo, $bar)=$lib.cast(ival, $lib.time.now()) return($foo)')
            self.ge(ret, now)

            # The runtsafe invocation of the VarListSetOper is done per node.
            q = '''
            init { $count = ({ 'c': (0) }) }
            function foo(){
                $count.c = ( $count.c + (1) )
                return((a, b))
            }
            inet:fqdn=vertex.link
            ($a, $b) = $foo()
            fini { return ( $count ) }
            '''
            valu = await core.callStorm(q)
            self.eq(valu, {'c': 1})

            text = '.created ($foo, $bar, $baz) = $blob'
            with self.raises(s_exc.StormVarListError):
                await core.nodes(text, opts)

            text = '($foo, $bar, $baz) = $blob'
            with self.raises(s_exc.StormVarListError):
                await core.nodes(text, opts)

            text = 'for ($x, $y) in ((1),) { $lib.print($x) }'
            with self.raises(s_exc.StormVarListError):
                await core.nodes(text)

            text = 'for ($x, $y) in ($lib.layer.get(),) { $lib.print($x) }'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(text)

            text = '[test:str=foo] for ($x, $y) in ((1),) { $lib.print($x) }'
            with self.raises(s_exc.StormVarListError):
                await core.nodes(text)

            text = '[test:str=foo] for ($x, $y) in ((1),) { $lib.print($x) }'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(text)

            text = '($x, $y) = (1)'
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(text)

    async def test_ast_functypes(self):

        async with self.getTestCore() as core:

            q = '''
            function foo() { it:dev:str }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes(q)
            self.isin('Standalone evaluation of a generator', cm.exception.get('mesg'))

            q = '''
            function foo() { it:dev:str }
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.nodes(q)
            self.isin('Standalone evaluation of a generator', cm.exception.get('mesg'))

            # The following tests are edge cases that verify a return within a subquery used as a value
            # does not change the type of the outer function.
            q = '''
            function foo() {
                for $n in { return((newp,)) } { $lib.print($n) }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                while { return((newp,)) } { $lib.print(newp) break }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                switch $lib.print({ return(newp) }) { *: { $lib.print(newp) } }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                if { return(newp) } { $lib.print(newp) }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                if (false) { $lib.print(newp) }
                elif { return(newp) } { $lib.print(newp) }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                [ it:dev:str=foo +(refs)> { $lib.print(newp) return() } ]
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                $lib.print({ return(newp) })
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                $x = { $lib.print(newp) return() }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                ($x, $y) = { $lib.print(newp) return((foo, bar)) }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                $x = ({})
                $x.y = { $lib.print(newp) return((foo, bar)) }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                .created -({$lib.print(newp) return(refs)})> *
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                try { $lib.raise(boom) } catch { $lib.print(newp) return(newp) } as e {}
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            q = '''
            function foo() {
                it:dev:str={ $lib.print(newp) return(test) }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            with self.raises(s_exc.StormRuntimeError):
                await core.nodes(q)

            # Subqueries which are not used as a value should change the type of function.
            q = '''
            function foo() {
                switch $foo { *: { $lib.print(yep) return() } }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('yep', msgs)
            self.len(1, [m for m in msgs if m[0] == 'node'])
            self.stormHasNoErr(msgs)

            q = '''
            function foo() {
                if (false) { $lib.print(newp) }
                elif (true) { $lib.print(yep) return() }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('yep', msgs)
            self.len(1, [m for m in msgs if m[0] == 'node'])
            self.stormHasNoErr(msgs)

            q = '''
            function foo() {
                if (false) { $lib.print(newp) }
                elif (false) { $lib.print(newp) }
                else { $lib.print(yep) return() }
            }
            [ it:dev:str=test ]
            $foo()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('yep', msgs)
            self.len(1, [m for m in msgs if m[0] == 'node'])
            self.stormHasNoErr(msgs)

    async def test_ast_class(self):

        async with self.getTestCore() as core:

            # construction, instance state and method dispatch
            q = '''
            class Animal {
                method __storm_init(name as str, legs as int=(4)) {
                    $self.name = $name
                    $self.legs = $legs
                }
                method describe() { return(`{$self.name} has {$self.legs} legs`) }
            }
            $cat = $Animal(felix)
            $lib.print($cat.describe())
            $lib.print(`legs={$cat.legs} name={$cat.name}`)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)
            self.stormIsInPrint('felix has 4 legs', msgs)
            self.stormIsInPrint('legs=4 name=felix', msgs)

            # each call produces a distinct instance
            q = '''
            class Counter {
                method __storm_init() { $self.n = (0) }
                method bump() { $self.n = ($self.n + 1) return($self.n) }
            }
            $one = $Counter()
            $two = $Counter()
            $one.bump()
            $one.bump()
            $two.bump()
            $lib.print(`one={$one.n} two={$two.n}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('one=2 two=1', msgs)

            # a class which declares no __storm_init() takes no arguments
            q = '''
            class Bare { method hello() { return(hi) } }
            $bare = $Bare()
            $lib.print($bare.hello())
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('hi', msgs)

            q = 'class Bare { method hello() { return(hi) } } $bare = $Bare(newp)'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Bare() takes no arguments because it declares no __storm_init() method.', msgs)

            # an instance is truthy and has a repr
            q = '''
            class Foo {
                method __storm_init() { $self.x = (1) }
                method me() { return(`self repr is {$self}`) }
            }
            $foo = $Foo()
            if ($foo) { $lib.print(truthy) }
            $lib.print(`repr={$foo}`)
            $lib.print($foo.me())
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('truthy', msgs)
            self.stormIsInPrint('repr=Foo object', msgs)
            self.stormIsInPrint('self repr is Foo object', msgs)

            # an unknown member
            q = 'class Foo { method bar() { return(x) } } $foo = $Foo() $foo.newp'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Cannot find name [newp] on object of type Foo.', msgs)

            # a method may yield nodes into the caller pipeline
            await core.nodes('[ it:dev:str=hehe ]')

            q = '''
            class Lifter { method lift() { it:dev:str=hehe } }
            $obj = $Lifter()
            yield $obj.lift()
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)

    async def test_ast_class_runtsafe(self):

        async with self.getTestCore() as core:

            await core.nodes('[ it:dev:str=one ]')
            await core.nodes('[ it:dev:str=two ]')

            # a class declared in a pipeline with inbound nodes binds once and
            # passes the nodes through
            q = '''
            it:dev:str
            class Tagger { method tag() { return(tagged) } }
            $obj = $Tagger()
            $lib.print($obj.tag())
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)
            self.len(2, [m for m in msgs if m[0] == 'node'])
            self.len(2, [m for m in msgs if m[0] == 'print'])

            # a class is runtsafe even inside a non-runtsafe pipeline
            q = '''
            it:dev:str
            if $node { class Inner { method hi() { return(hi) } } $o = $Inner() $lib.print($o.hi()) }
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)
            self.stormIsInPrint('hi', msgs)

            # a non-runtsafe default parameter value is rejected
            q = 'class Foo { method a(x=$node.value) { return($x) } }'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Non-runtsafe default parameter value not allowed', msgs)

    async def test_ast_class_inherit(self):

        async with self.getTestCore() as core:

            q = '''
            class Animal {
                method __storm_init(name as str) { $self.name = $name }
                method speak() { return(`{$self.name} makes a noise`) }
                method describe() { return(`i am {$self.name}`) }
            }
            class Dog extends Animal {
                method __storm_init(name as str) {
                    $super.__storm_init($name)
                    $self.kind = dog
                }
                method speak() { return(`{$self.name} says woof`) }
                method parent() { return($super.speak()) }
            }
            $dog = $Dog(rex)
            $lib.print($dog.speak())
            $lib.print($dog.describe())
            $lib.print($dog.parent())
            $lib.print(`kind={$dog.kind}`)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)
            # the override wins
            self.stormIsInPrint('rex says woof', msgs)
            # the inherited method is reachable
            self.stormIsInPrint('i am rex', msgs)
            # $super reaches the overridden implementation
            self.stormIsInPrint('rex makes a noise', msgs)
            self.stormIsInPrint('kind=dog', msgs)

            # a subclass which declares no __storm_init() inherits the one from its base
            q = '''
            class Animal { method __storm_init(name as str) { $self.name = $name } }
            class Dog extends Animal { method speak() { return(`{$self.name} woofs`) } }
            $dog = $Dog(fido)
            $lib.print($dog.speak())
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('fido woofs', msgs)

            # three levels deep
            q = '''
            class A { method who() { return(a) } }
            class B extends A { method who() { return(`b->{$super.who()}`) } }
            class C extends B { method who() { return(`c->{$super.who()}`) } }
            $obj = $C()
            $lib.print($obj.who())
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('c->b->a', msgs)

    async def test_ast_class_lifecycle_calls(self):

        async with self.getTestCore() as core:

            # lifecycle methods which return() are called like any other method
            q = '''
            class Animal {
                method __storm_init(name as str) {
                    $self.name = $name
                    return()
                }
                method __storm_fini() {
                    $lib.print(`fini {$self.name}`)
                    return()
                }
            }
            class Dog extends Animal {
                method __storm_init(name as str) {
                    $super.__storm_init($name)
                    $self.kind = dog
                    return()
                }
            }
            $dog = $Dog(rex)
            $lib.print(`{$dog.name} {$dog.kind}`)
            $dog = (null)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)
            self.stormIsInPrint('rex dog', msgs)
            self.stormIsInPrint('fini rex', msgs)

            initmesg = ('Foo.__storm_init() is invoked by the runtime and may not be called directly. '
                        'Use $super.__storm_init() from within an __storm_init() method to run the base constructor.')
            finimesg = 'Foo.__storm_fini() is invoked by the runtime and may not be called directly.'

            # $self may not re-run the constructor, even from within __storm_init()
            q = '''
            class Foo {
                method __storm_init() { return() }
                method reset() { return($self.__storm_init()) }
            }
            $foo = $Foo()
            $foo.reset()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr(initmesg, msgs)

            q = 'class Foo { method __storm_init() { $self.__storm_init() return() } } $foo = $Foo()'
            msgs = await core.stormlist(q)
            self.stormIsInErr(initmesg, msgs)

            q = '''
            class Foo {
                method __storm_fini() { return() }
                method close() { return($self.__storm_fini()) }
            }
            $foo = $Foo()
            $foo.close()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr(finimesg, msgs)

            # $super.__storm_init() is only allowed from within an __storm_init() method
            q = '''
            class Base { method __storm_init() { return() } }
            class Foo extends Base {
                method reset() { return($super.__storm_init()) }
            }
            $foo = $Foo()
            $foo.reset()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('$super.__storm_init() may only be called from within the __storm_init() method of Foo.', msgs)

            # __storm_fini() chains automatically so $super.__storm_fini() is never allowed
            q = '''
            class Base { method __storm_fini() { return() } }
            class Foo extends Base {
                method close() { return($super.__storm_fini()) }
            }
            $foo = $Foo()
            $foo.close()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr(finimesg, msgs)

            # a lifecycle method may not be taken by reference either
            q = '''
            class Foo {
                method __storm_init() { return() }
                method grab() { $func = $self.__storm_init return($func) }
            }
            $foo = $Foo()
            $foo.grab()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr(initmesg, msgs)

            # each __storm_init() runs at most once for an instance
            q = '''
            class Base { method __storm_init() { $lib.print(base) return() } }
            class Kid extends Base {
                method __storm_init() {
                    $super.__storm_init()
                    $super.__storm_init()
                    return()
                }
            }
            $kid = $Kid()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('Base.__storm_init() has already run for this Kid object.', msgs)
            self.len(1, [m for m in msgs if m[0] == 'print'])

            # a base __storm_init() failure may not be suppressed by a subclass, and
            # the instance is never finalized
            q = '''
            class Base {
                method __storm_init() { $lib.raise(Nope, 'base refused') }
                method __storm_fini() { $lib.print('base fini') return() }
            }
            class Kid extends Base {
                method __storm_init() {
                    try { $super.__storm_init() } catch * as err { $lib.print(caught) }
                    return()
                }
                method __storm_fini() { $lib.print('kid fini') return() }
            }
            $kid = $Kid()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('Kid() could not be constructed because an error occurred in __storm_init() of: Base.', msgs)

            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['caught'])

            # nor retried
            q = '''
            class Base { method __storm_init() { $lib.raise(Nope, 'base refused') } }
            class Kid extends Base {
                method __storm_init() {
                    try { $super.__storm_init() } catch * as err { }
                    $super.__storm_init()
                    return()
                }
            }
            $kid = $Kid()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('Base.__storm_init() failed for this Kid object and may not be retried.', msgs)

            # a subclass __storm_init() must run the one of the class it extends,
            # or the instance is not constructed and nothing in the chain is finalized
            q = '''
            class Base {
                method __storm_init() { $self.__ready = (true) return() }
                method __storm_fini() { $lib.print('base fini') return() }
            }
            class Kid extends Base {
                method __storm_init() { return() }
                method __storm_fini() { $lib.print('kid fini') return() }
            }
            $kid = $Kid()
            '''
            msgs = await core.stormlist(q)
            mesg = 'Kid() could not be constructed because Kid.__storm_init() did not call $super.__storm_init() to run Base.__storm_init().'
            self.stormIsInErr(mesg, msgs)
            self.len(0, [m for m in msgs if m[0] == 'print'])

            # the offending class is named, even between two which do call it
            q = '''
            class Root { method __storm_init() { return() } }
            class Base extends Root { method __storm_init() { return() } }
            class Kid extends Base {
                method __storm_init() { $super.__storm_init() return() }
            }
            $kid = $Kid()
            '''
            msgs = await core.stormlist(q)
            mesg = 'Kid() could not be constructed because Base.__storm_init() did not call $super.__storm_init() to run Root.__storm_init().'
            self.stormIsInErr(mesg, msgs)

            # $super.__storm_init() reaches the nearest __storm_init() in the chain,
            # past a class which declares none
            q = '''
            class Root { method __storm_init() { $lib.print('root init') return() } }
            class Base extends Root { method who() { return(base) } }
            class Kid extends Base {
                method __storm_init() { $super.__storm_init() $lib.print('kid init') return() }
            }
            $kid = $Kid()
            $lib.print($kid.who())
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)
            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['root init', 'kid init', 'base'])

            # an instance handed out by a __storm_init() which then fails construction
            # may not be used or finalized
            q = '''
            class Base { method __storm_init() { return() } }
            class Kid extends Base {
                method __storm_init(escaped) { $escaped.append($self) return() }
                method __storm_fini() { $lib.print('kid fini') return() }
                method hello() { return(hello) }
            }
            $escaped = ([])
            try { $Kid($escaped) } catch * as err { $lib.print(caught) }
            $kid = $escaped.0
            $kid.fini()
            $kid.hello()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('The Kid object could not be constructed and may not be used.', msgs)
            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['caught'])

            # nor may an instance be finalized while it is being constructed
            q = '''
            class Foo {
                method __storm_init() { $self.fini() return() }
                method __storm_fini() { $lib.print('foo fini') return() }
            }
            $foo = $Foo()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('The Foo object may not be finalized while it is being constructed.', msgs)
            self.len(0, [m for m in msgs if m[0] == 'print'])

            # a base with no __storm_init() in its chain is still finalized
            q = '''
            class Root { method __storm_fini() { $lib.print('root fini') return() } }
            class Kid extends Root {
                method __storm_init() { return() }
                method __storm_fini() { $lib.print('kid fini') return() }
            }
            $kid = $Kid()
            $kid.fini()
            '''
            msgs = await core.stormlist(q)
            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['kid fini', 'root fini'])

            # without the reserved prefix, __init() and __fini() are ordinary
            # private methods which the runtime never invokes
            q = '''
            class Foo {
                method __init() { $lib.print(init) return() }
                method __fini() { $lib.print(fini) return() }
                method run() {
                    $self.__init()
                    $self.__fini()
                    return()
                }
            }
            $foo = $Foo()
            $lib.print(made)
            $foo.run()
            $foo = (null)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)

            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['made', 'init', 'fini'])

            # an instance value may not use the reserved prefix either
            q = 'class Foo { method __storm_init() { $self.__storm_newp = (1) return() } } $foo = $Foo()'
            msgs = await core.stormlist(q)
            self.stormIsInErr('The __storm_ prefix is reserved for Storm built-in methods: __storm_newp', msgs)

            with self.raises(s_exc.BadArg):
                await core.callStorm('class Foo { method set() { $self.__storm_x = (1) return() } } $Foo().set()')

            # the whole prefix is denied, including a name only known at runtime,
            # which is also refused because a private name must be literal
            for name in ('__storm_init', '__storm_fini', '__storm_'):
                q = f'class Foo {{ method set(n) {{ $self.$n = (1) return() }} }} $Foo().set("{name}")'
                msgs = await core.stormlist(q)
                self.stormIsInErr(f'Private member [{name}] of Foo may only be used by a literal name', msgs)

                q = f'class Foo {{ method set() {{ $self."{name}x" = (1) return() }} }} $Foo().set()'
                msgs = await core.stormlist(q)
                self.stormIsInErr(f'The __storm_ prefix is reserved for Storm built-in methods: {name}x', msgs)

            # a literal built-in name is rejected when the query is parsed
            q = 'class Foo { method set() { $self."__storm_init" = (1) return() } }'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Foo.__storm_init() is invoked by the runtime and may not be set.', msgs)

    async def test_ast_class_private(self):

        async with self.getTestCore() as core:

            q = '''
            class Foo {
                method __storm_init() { $self.__hidden = secret }
                method reveal() { return($self.__fmt()) }
                method __fmt() { return(`hidden is {$self.__hidden}`) }
            }
            $foo = $Foo()
            $lib.print($foo.reveal())
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)
            self.stormIsInPrint('hidden is secret', msgs)

            # a private method may not be called from outside the class
            q = 'class Foo { method __fmt() { return(x) } } $foo = $Foo() $foo.__fmt()'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Cannot dereference private value [__fmt] on object of type Foo.', msgs)

            # a public value may be set from outside the class
            q = '''
            class Foo { method __storm_init() { $self.x = (1) } }
            $foo = $Foo()
            $foo.y = (2)
            $lib.print(`x={$foo.x} y={$foo.y}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('x=1 y=2', msgs)

            # a private value may not be set from outside the class
            q = 'class Foo { method bar() { return(x) } } $foo = $Foo() $foo.__hidden = (1)'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Cannot set private value [__hidden] on object of type Foo.', msgs)

            # a private method belongs to the class which declares it, so a
            # subclass may not call one declared by its base
            q = '''
            class Base { method __secret() { return(shh) } }
            class Kid extends Base { method tell() { return($self.__secret()) } }
            $kid = $Kid()
            $lib.print($kid.tell())
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('Cannot find name [__secret] on object of type Kid.', msgs)

            # each class in the chain has its own private values, so a subclass
            # can not read those of its base
            q = '''
            class Base {
                method __storm_init() { $self.__secret = shh return() }
                method __helper() { return(helped) }
                method help() { return($self.__helper()) }
            }
            class Kid extends Base {
                method tell() {
                    $self.__mine = kid
                    return(`{$self.__mine} {$self.help()}`)
                }
                method peek() { return($self.__secret) }
            }
            $kid = $Kid()
            $lib.print($kid.tell())
            $lib.print($kid.peek())
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('kid helped', msgs)
            self.stormIsInErr('Cannot find name [__secret] on object of type Kid.', msgs)

            # nor can a base read those of a subclass
            q = '''
            class Base { method peek() { return($self.__mine) } }
            class Kid extends Base {
                method __storm_init() { $self.__mine = kid return() }
            }
            $kid = $Kid()
            $lib.print($kid.peek())
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('Cannot find name [__mine] on object of type Kid.', msgs)

            # a subclass which sets a private value of the same name gets its own,
            # leaving the one an inherited method uses untouched
            q = '''
            class Base {
                method __storm_init() { $self.__authorized = (false) return() }
                method check() { return($self.__authorized) }
            }
            class Kid extends Base {
                method __storm_init() {
                    $super.__storm_init()
                    $self.__authorized = (true)
                    return()
                }
                method mine() { return($self.__authorized) }
            }
            $kid = $Kid()
            $lib.print(`check={$kid.check()} mine={$kid.mine()}`)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)
            self.stormIsInPrint('check=false mine=true', msgs)

            # a private value may not take the name of a private method of the same class
            q = '''
            class Foo {
                method __helper() { return(helped) }
                method __storm_init() { $self.__helper = newp return() }
            }
            $foo = $Foo()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('Cannot set [__helper] on object of type Foo because it is a method.', msgs)

            # a method which returns $self hands back the instance, not the facade
            q = '''
            class Foo {
                method __storm_init() { $self.__hidden = nope }
                method me() { return($self) }
            }
            $foo = $Foo()
            $same = $foo.me()
            $same.__hidden
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('Cannot dereference private value [__hidden] on object of type Foo.', msgs)

    async def test_ast_class_isolation(self):

        async with self.getTestCore() as core:

            vault = '''
            class Vault {
                method __storm_init() { $self.__secret = hunter2 return() }
                method __reveal() { return($self.__secret) }
                method reveal() { return($self.__reveal()) }
                method leakList() { return(($self,)) }
                method leakCallback(cb) { $cb($self) return() }
                method leakClosure() {
                    function peek() { return($self.__reveal()) }
                    return($peek)
                }
                method leakEmit() { emit $self }
                method leakPath() { [ it:dev:str=vault ] }
            }
            $v = $Vault()
            '''

            # $self is the plain public instance, so every way it leaves a method
            # hands out nothing more than any holder of the instance already has
            privmesg = 'Cannot dereference private value [__reveal] on object of type Vault.'
            for tail in (
                '$esc = $v.leakList().0 $esc.__reveal()',
                '$box = ({}) function cb(s) { $box.s = $s return() } $v.leakCallback($cb) $box.s.__reveal()',
                'for $esc in $v.leakEmit() { $esc.__reveal() }',
            ):
                msgs = await core.stormlist(vault + tail)
                self.stormIsInErr(privmesg, msgs)

            # the escaped instance is the same instance, and still works publicly
            q = vault + '$esc = $v.leakList().0 $same = ($esc = $v) return(($same, $esc.reveal()))'
            self.eq((True, 'hunter2'), await core.callStorm(q))

            # a closure which outlives its method may no longer use $self
            msgs = await core.stormlist(vault + '$peek = $v.leakClosure() $peek()')
            self.stormIsInErr('Vault.leakClosure() has returned, so its $self and $super may no longer be used.', msgs)

            # a node yielding method carries no $self variable in its node paths
            q = vault + 'divert (true) $v.leakPath() | $lib.print($path.vars.self)'
            msgs = await core.stormlist(q)
            self.stormIsInErr('No var with name: self.', msgs)

            # $self is not a variable, so an embedded query may not reach it
            q = 'class Foo { method a() { return($lib.storm.eval("$self")) } } $foo = $Foo() $foo.a()'
            msgs = await core.stormlist(q)
            self.stormIsInErr('variable used before assignment: self', msgs)

            # a method is found before a value, and no value may take a method's name
            q = '''
            class Foo {
                method name() { return(method) }
                method __helper() { return(helper) }
                method set(n) { $self.$n = (1) return() }
                method setHelper() { $self.__helper = (1) return() }
            }
            $foo = $Foo()
            '''
            methmesg = 'Cannot set [{name}] on object of type Foo because it is a method.'
            for tail, name in (
                ('$foo.name = value', 'name'),
                ('$foo.set(name)', 'name'),
                ('$foo.setHelper()', '__helper'),
            ):
                msgs = await core.stormlist(q + tail)
                self.stormIsInErr(methmesg.format(name=name), msgs)

            # nor the name of a public method which only a subclass declares
            q = '''
            class Base { method set() { $self.extra = (1) return() } }
            class Kid extends Base { method extra() { return(kid) } }
            $kid = $Kid()
            $kid.set()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('Cannot set [extra] on object of type Kid because it is a method.', msgs)

            # a private member needs a literal name, so a public method which
            # forwards a caller's name may not expose one
            q = '''
            class Foo {
                method __storm_init() { $self.__secret = shh $self.pub = ok return() }
                method get(n) { return($self.$n) }
            }
            $foo = $Foo()
            $lib.print($foo.get(pub))
            $foo.get(__secret)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('ok', msgs)
            self.stormIsInErr('Private member [__secret] of Foo may only be used by a literal name, such as $self.__secret.', msgs)

            # a private method may only be called, not taken as a value
            q = 'class Foo { method __p() { return(p) } method a() { $f = $self.__p return($f) } } $Foo().a()'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Private method Foo.__p() may only be called.', msgs)

            # an unknown private name
            q = 'class Foo { method a() { return($self.__newp) } } $Foo().a()'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Cannot find name [__newp] on object of type Foo.', msgs)

            # $self.m() dispatches from the class which wrote the call, so a base
            # method is not overridden by a subclass declaration
            q = '''
            class Base {
                method who() { return(base) }
                method ask() { return($self.who()) }
            }
            class Kid extends Base {
                method who() { return(kid) }
            }
            $kid = $Kid()
            return(($kid.who(), $kid.ask()))
            '''
            self.eq(('kid', 'base'), await core.callStorm(q))

            # $super may call a base method by a dynamic name, but never a private one
            q = '''
            class Base { method greet() { return(hello) } method __p() { return(p) } }
            class Kid extends Base { method call(n) { return($super.$n()) } }
            $kid = $Kid()
            $lib.print($kid.call(greet))
            $kid.call(__p)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('hello', msgs)
            self.stormIsInErr('Cannot dereference private value [__p] of Base through $super.', msgs)

            q = 'class Base { } class Kid extends Base { method call(n) { return($super.$n()) } } $Kid().call(newp)'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Cannot find method [newp] on Base.', msgs)

            # $super.__storm_init() needs a base which declares one
            q = '''
            class Base { method a() { return() } }
            class Kid extends Base { method __storm_init() { $super.__storm_init() return() } }
            $kid = $Kid()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('Base declares no __storm_init() method to call through $super.', msgs)

            # a member name may be any value which makes a string, such as a node
            await core.nodes('[ it:dev:str=nodename ]')
            q = '''
            class Foo { method set(n) { $self.$n = (1) return() } }
            $foo = $Foo()
            it:dev:str=nodename
            $foo.set($node)
            $foo.$node = (2)
            fini { return($foo.nodename) }
            '''
            self.eq(2, await core.callStorm(q))

            # a generator method created while the instance is live does not run
            # its body once the instance is finalized
            q = '''
            class Foo { method gen() { emit (1) } }
            $foo = $Foo()
            $genr = $foo.gen()
            $foo.fini()
            for $x in $genr { $lib.print($x) }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('The Foo object has been finalized and may no longer be used.', msgs)

            # a method which recurses resolves $self from its own call each time
            q = '''
            class Foo {
                method __storm_init() { $self.n = (0) return() }
                method count(x) {
                    $self.n = ($self.n + 1)
                    if ($x > 0) { $self.count(($x - 1)) }
                    return($self.n)
                }
            }
            return($Foo().count(3))
            '''
            self.eq(4, await core.callStorm(q))

            # $self may be set per node within a method which has inbound nodes
            await core.nodes('[ it:dev:str=one it:dev:str=two ]')
            q = '''
            class Foo {
                method count() {
                    $self.n = (0)
                    it:dev:str=one it:dev:str=two
                    $self.n = ($self.n + 1)
                    fini { return($self.n) }
                }
            }
            return($Foo().count())
            '''
            self.eq(2, await core.callStorm(q))

            # a bare $self in a closure which outlives its method is refused
            q = '''
            class Foo {
                method leak() {
                    function me() { return($self) }
                    return($me)
                }
            }
            $me = $Foo().leak()
            $me()
            '''
            msgs = await core.stormlist(q)
            self.stormIsInErr('Foo.leak() has returned, so its $self and $super may no longer be used.', msgs)

            # the runtime refuses a lifecycle method or context the parser can not see
            query = await core.getStormQuery('class Foo { method __storm_init() { return() } }')
            async with core.getStormRuntime(query) as runt:
                async for item in runt.execute():
                    pass

                clss = runt.getVar('Foo')._storm_class
                self.none(clss.getPrivMeth('__storm_init'))
                self.none(clss.getPrivMeth('__storm_fini'))

                with self.raises(s_exc.StormRuntimeError) as cm:
                    runt.getMethCtx(clss.meths['__storm_init'][0])
                self.eq(cm.exception.get('mesg'), '$self and $super may only be used by a running Storm class method.')

                # a $self reference is runtsafe, although no $self variable exists
                meth = clss.meths['__storm_init'][0]
                varv = s_ast.VarValue(meth.astinfo, kids=[s_ast.Const(meth.astinfo, 'self')])
                varv.prepare()
                self.false(varv.isRuntSafeAtom(runt))

                varv.selfkind = 'self'
                varv.methnode = meth
                self.true(varv.isRuntSafe(runt))
                self.true(varv.isRuntSafeAtom(runt))

    async def test_ast_class_fini(self):

        async with self.getTestCore() as core:

            # the runtime is torn down even when __storm_fini() code is cancelled
            query = await core.getStormQuery('''
            class Slow {
                method __storm_fini() {
                    $lib.print(finalizing)
                    $lib.time.sleep(30)
                    return()
                }
            }
            $slow = $Slow()
            ''')
            async with core.getStormRuntime(query) as runt:

                async for item in runt.execute():
                    pass

                started = asyncio.Event()
                runt.bus.on('print', lambda mesg: started.set())

                task = core.schedCoro(runt.fini())
                await asyncio.wait_for(started.wait(), timeout=10)

                task.cancel()
                with self.raises(asyncio.CancelledError):
                    await task

                self.true(runt.isfini)

            # fini() runs the whole __storm_fini() chain once, most derived first
            q = '''
            class Animal {
                method __storm_init(name as str) { $self.name = $name }
                method __storm_fini() { $lib.print(`fini Animal {$self.name}`) }
            }
            class Dog extends Animal {
                method __storm_fini() { $lib.print(`fini Dog {$self.name}`) }
            }
            $dog = $Dog(rex)
            $lib.print(made)
            $dog.fini()
            $dog.fini()
            $lib.print(finished)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)

            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['made', 'fini Dog rex', 'fini Animal rex', 'finished'])

            # dropping or reassigning a reference no longer finalizes the instance,
            # so a factory, a loop over instances or passing one to a function all
            # leave it live. anything not explicitly finalized is finalized when the
            # query ends, the most recently constructed first, and its output
            # still reaches the caller.
            q = '''
            class Foo {
                method __storm_init(name as str) { $self.name = $name }
                method __storm_fini() { $lib.print(`fini {$self.name}`) }
            }
            function make(name) {
                $obj = $Foo($name)
                return($obj)
            }
            function show(obj) { $lib.print(`show {$obj.name}`) return() }

            $one = $make(one)
            $objs = ($one, $Foo(two))
            for $obj in $objs { $show($obj) }
            $one = (null)
            $objs = (null)
            $lib.print(dropped)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)

            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['show one', 'show two', 'dropped', 'fini two', 'fini one'])

            # an explicitly finalized instance is not finalized again at teardown
            q = '''
            class Foo {
                method __storm_init(name as str) { $self.name = $name }
                method __storm_fini() { $lib.print(`fini {$self.name}`) }
            }
            $one = $Foo(one)
            $two = $Foo(two)
            $one.fini()
            $lib.print(explicit)
            '''
            msgs = await core.stormlist(q)
            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['fini one', 'explicit', 'fini two'])

            # a finalized instance may no longer be used, except to call fini()
            q = '''
            class Foo {
                method __storm_init() { $self.x = (1) }
                method get() { return($self.x) }
            }
            $foo = $Foo()
            $get = $foo.get
            $foo.fini()
            $foo.fini()
            '''
            finimesg = 'The Foo object has been finalized and may no longer be used.'
            for tail in ('$foo.x', '$foo.get()', '$get()', '$foo.x = (2)'):
                msgs = await core.stormlist(f'{q} {tail}')
                self.stormIsInErr(finimesg, msgs)

            # a class without a __storm_fini() method may still be finalized
            msgs = await core.stormlist('class Bare { method a() { return(a) } } $b = $Bare() $b.fini() $b.a()')
            self.stormIsInErr('The Bare object has been finalized and may no longer be used.', msgs)

            # a method may finalize its own instance, and fini() called again
            # from within __storm_fini() does nothing
            q = '''
            class Foo {
                method __storm_fini() {
                    $lib.print(fini)
                    $self.fini()
                    return()
                }
                method close() {
                    $self.fini()
                    return()
                }
            }
            $foo = $Foo()
            $foo.close()
            $lib.print(closed)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)

            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['fini', 'closed'])

            # an instance whose __storm_init() fails is never finalized
            q = '''
            class Foo {
                method __storm_init() { $lib.raise(Oops, 'init failed') }
                method __storm_fini() { $lib.print(fini) }
            }
            try { $foo = $Foo() } catch Oops as err { $lib.print(caught) }
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)

            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['caught'])

            # fini is a reserved name for an instance value
            q = 'class Foo { method a() { $self.fini = (1) return() } } $foo = $Foo() $foo.a()'
            msgs = await core.stormlist(q)
            self.stormIsInErr('The name fini is reserved for the Storm built-in fini() method.', msgs)

            with self.raises(s_exc.BadArg):
                await core.callStorm('class Foo { method a() { return() } } $foo = $Foo() $foo.fini = (1)')

            # a __storm_fini() which raises is reported as a storm warning and the rest
            # of the chain still runs
            q = '''
            class Animal {
                method __storm_fini() {
                    $lib.print('fini Animal')
                    return()
                }
            }
            class Dog extends Animal {
                method __storm_fini() {
                    $lib.raise(Oops, 'dog fini failed')
                    return()
                }
            }
            $dog = $Dog()
            $dog.fini()
            $lib.print(finished)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)

            prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
            self.eq(prints, ['fini Animal', 'finished'])

            warns = [m[1] for m in msgs if m[0] == 'warn']
            self.len(1, warns)
            self.eq(warns[0]['mesg'], 'Dog.__storm_fini() failed for Dog object: dog fini failed')
            self.eq(warns[0]['name'], 'Dog')
            self.eq(warns[0]['err'], 'StormRaise')

            # a non-SynErr failure is reported using its repr, including at teardown
            with mock.patch('synapse.lib.stormtypes.StormObject.callMethod', side_effect=ValueError('newp')):
                msgs = await core.stormlist('class Foo { method __storm_fini() { return() } } $foo = $Foo()')

            self.stormIsInWarn("Foo.__storm_fini() failed for Foo object: ValueError('newp')", msgs)

            # __storm_fini() also runs when the runtime tears down
            q = '''
            $que = $lib.queue.gen(finiq)
            class Leaky {
                method __storm_init(name as str) { $self.name = $name }
                method __storm_fini() { $que.put($self.name) }
            }
            $kept = $Leaky(atexit)
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)

            items = await core.callStorm('return($lib.queue.gen(finiq).pop(0))')
            self.eq(items, (0, 'atexit'))

            # an instance constructed within view.exec or runas is finalized when
            # that command's runtime ends, and its output reaches the caller
            fork = await core.callStorm('return($lib.view.get().fork().iden)')
            defs = '''
            class Foo {
                method __storm_init(name as str) { $self.name = $name }
                method __storm_fini() { $lib.print(`fini {$self.name}`) }
            }
            '''
            for text in (
                f'view.exec {fork} {{ {defs} $foo = $Foo(inner) }} | $lib.print(after)',
                f'[ it:dev:str=hehe ] view.exec {fork} {{ {defs} $foo = $Foo(inner) }} | spin | $lib.print(after)',
                f'runas root {{ {defs} $foo = $Foo(inner) }} | $lib.print(after)',
                f'[ it:dev:str=hehe ] runas root {{ {defs} $foo = $Foo(inner) }} | spin | $lib.print(after)',
            ):
                msgs = await core.stormlist(text)
                self.stormHasNoErr(msgs)

                prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
                self.eq(prints, ['fini inner', 'after'])

            # while an instance of a class declared outside the block is finalized
            # when the query which declared its class finishes
            for text in (
                f'{defs} view.exec {fork} {{ $foo = $Foo(inner) }} | $lib.print(after)',
                f'{defs} runas root {{ $foo = $Foo(inner) }} | $lib.print(after)',
            ):
                msgs = await core.stormlist(text)
                self.stormHasNoErr(msgs)

                prints = [m[1].get('mesg') for m in msgs if m[0] == 'print']
                self.eq(prints, ['after', 'fini inner'])

    async def test_ast_class_errors(self):

        async with self.getTestCore() as core:

            # the parse time rejections are covered by
            # GrammarTest.test_class_syntax_errors, which parses in process.
            with self.raises(s_exc.BadSyntax):
                await core.nodes('class Foo { method a() { $self = (1) } }')

            # a nested class declares its own $self
            q = '''
            class Outer {
                method make() {
                    class Inner { method hi() { return(inner) } }
                    $obj = $Inner()
                    return($obj.hi())
                }
            }
            $outer = $Outer()
            $lib.print($outer.make())
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('inner', msgs)

            # extends an unknown name
            q = 'class Foo extends Newp { method a() { return(x) } }'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Class Foo extends unknown class Newp.', msgs)

            # extends something which is not a class
            q = '$Newp = (3) class Foo extends Newp { method a() { return(x) } }'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Class Foo may not extend $Newp which is not a class.', msgs)

            # a mutable default is rejected the same way it is for a function
            q = 'class Foo { method a(x=({})) { return($x) } }'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Mutable default parameter value not allowed', msgs)

            # the usual function argument errors still apply to methods
            q = 'class Foo { method a(x) { return($x) } } $foo = $Foo() $foo.a()'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Foo.a() missing required argument "x"', msgs)

            q = 'class Foo { method a(x) { return($x) } } $foo = $Foo() $foo.a((1), (2))'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Foo.a() takes 1 arguments but 2 were provided', msgs)

            q = 'class Foo { method a(x=(1)) { return($x) } } $foo = $Foo() $foo.a(newp=(1))'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Foo.a() got unexpected keyword argument: "newp"', msgs)

            q = 'class Foo { method a(x=(1), y=(2)) { return($x) } } $foo = $Foo() $foo.a(newp=(1), nope=(2))'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Foo.a() got unexpected keyword arguments: "newp", "nope"', msgs)

            q = 'class Foo { method a(x, y=(9)) { return($x) } } $foo = $Foo() $foo.a((1), x=(2))'
            msgs = await core.stormlist(q)
            self.stormIsInErr('Foo.a() got multiple values for parameter "x"', msgs)

    async def test_ast_class_import(self):

        pkgdef = {
            'name': 'clspkg',
            'version': '0.0.1',
            'modules': (
                {
                    'name': 'clspkg.mod',
                    'storm': '''
                        class Greeter {
                            method __storm_init(name as str) { $self.name = $name }
                            method greet() { return(`hello {$self.name}`) }
                        }
                    ''',
                },
            ),
        }

        async with self.getTestCore() as core:

            await core.addStormPkg(pkgdef)

            q = '''
            $mod = $lib.import(clspkg.mod)
            $obj = $mod.Greeter(world)
            $lib.print($obj.greet())
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoErr(msgs)
            self.stormIsInPrint('hello world', msgs)

    async def test_ast_class_typename(self):

        pkgdef = {
            'name': 'acme',
            'version': '0.0.1',
            'modules': (
                {
                    'name': 'acme.intel.client',
                    'storm': '''
                        class Client { method hi() { return(hi) } }
                        function make() { class Made { method hi() { return(hi) } } return($Made) }
                        function runInlineCmd() { acme.showtype }
                        function runMacro() { macro.exec typemac }
                        function runExec() {
                            storm.exec ${ class Ex { } $lib.print(`exectype={$lib.utils.type($Ex())}`) }
                        }
                        function runEval() {
                            return($lib.storm.eval(${ { class Ev { } $lib.print(`evaltype={$lib.utils.type($Ev())}`) return((0)) } }))
                        }
                    ''',
                },
            ),
            'commands': (
                {
                    'name': 'acme.showtype',
                    'storm': 'class InCmd { } $lib.print(`cmdtype={$lib.utils.type($InCmd())}`)',
                },
            ),
        }

        async with self.getTestCore() as core:

            await core.addStormPkg(pkgdef)

            # a class declared in a module is named by the module, including one
            # a module function builds and hands out
            self.eq('acme.intel.client.Client',
                    await core.callStorm('return($lib.utils.type($lib.import(acme.intel.client).Client()))'))

            self.eq('acme.intel.client.Made',
                    await core.callStorm('return($lib.utils.type($lib.import(acme.intel.client).make()()))'))

            # a class declared in a query is named <query>
            self.eq('<query>.Greeter',
                    await core.callStorm('class Greeter { method hi() { return(hi) } } return($lib.utils.type($Greeter()))'))
            self.eq('<query>.Made',
                    await core.callStorm('function make() { class Made { } return($Made) } return($lib.utils.type($make()()))'))

            # a class named like a built-in type does not take the built-in's name
            self.eq('<query>.str',
                    await core.callStorm('class str { method upper() { return(FAKE) } } return($lib.utils.type($str()))'))

            # so help does not render the built-in's docs for such an instance
            msgs = await core.stormlist('class str { method upper() { return(FAKE) } } $s = $str() help $s')
            self.stormIsInErr('Unknown storm type encountered: <query>.str', msgs)

            # while help on the built-in type name itself is unaffected
            msgs = await core.stormlist('help str')
            self.stormIsInPrint('# str', msgs)

            # a command body is its own query, so its class is <query>, never the
            # module: at the top level, after an import, and run by a module function
            for text in (
                'acme.showtype',
                '$lib.import(acme.intel.client) | acme.showtype',
                'yield $lib.import(acme.intel.client).runInlineCmd()',
            ):
                msgs = await core.stormlist(text)
                self.stormIsInPrint('cmdtype=<query>.InCmd', msgs)

            # a macro and storm.exec are their own queries too, so their classes
            # are <query> even when a module runs them
            await core.callStorm('$lib.macro.set(typemac, ${ class MacCls { } $lib.print(`mactype={$lib.utils.type($MacCls())}`) })')
            for text in (
                'macro.exec typemac',
                'yield $lib.import(acme.intel.client).runMacro()',
            ):
                msgs = await core.stormlist(text)
                self.stormIsInPrint('mactype=<query>.MacCls', msgs)

            for text in (
                'storm.exec ${ class Ex { } $lib.print(`exectype={$lib.utils.type($Ex())}`) }',
                'yield $lib.import(acme.intel.client).runExec()',
            ):
                msgs = await core.stormlist(text)
                self.stormIsInPrint('exectype=<query>.Ex', msgs)

            # an eval'd subquery is its own query, so its class is <query> too
            for text in (
                '$x=$lib.storm.eval(${ { class Ev { } $lib.print(`evaltype={$lib.utils.type($Ev())}`) return((0)) } })',
                '$x=$lib.import(acme.intel.client).runEval()',
            ):
                msgs = await core.stormlist(text)
                self.stormIsInPrint('evaltype=<query>.Ev', msgs)

    async def test_ast_class_privs(self):

        pkgdef = {
            'name': 'clspriv',
            'version': '0.0.1',
            'modules': (
                {
                    'name': 'clspriv.mod',
                    'asroot:perms': (('clspriv', 'user'),),
                    'storm': '''
                        $modvar = "from the module"

                        function __addstr(valu) {
                            [ it:dev:str=$valu ]
                            return($node.value)
                        }

                        class Writer {
                            method __storm_init(valu as str) {
                                $self.valu = $valu
                                return()
                            }
                            method modvar() { return($modvar) }
                            method direct() {
                                [ it:dev:str=$self.valu ]
                                return($node.value)
                            }
                            method elevated() { return($__addstr($self.valu)) }
                        }

                        class Maker {
                            method __storm_init() {
                                [ it:dev:str=init ]
                                return()
                            }
                        }

                        class Cleaner {
                            method __storm_fini() {
                                [ it:dev:str=fini ]
                                return()
                            }
                        }

                        function makeCleaner() { return($Cleaner()) }

                        class Gate {
                            method __storm_init() {
                                if (not $lib.auth.users.get().allowed(clspriv.admin)) {
                                    $lib.raise(AuthDeny, "gate says no")
                                }
                                return()
                            }
                            method run(valu) { return($__addstr($valu)) }
                        }

                        class Janitor {
                            method __storm_init() { $self.target = safe return() }
                            method __storm_fini() {
                                [ it:dev:str=$self.target ]
                                return()
                            }
                        }

                        function mkJanitor() { return($Janitor()) }

                        class SafeJanitor {
                            method __storm_init() { $self.__target = safe return() }
                            method __storm_fini() {
                                [ it:dev:str=$self.__target ]
                                return()
                            }
                        }

                        function mkSafeJanitor() { return($SafeJanitor()) }

                        class Describer {
                            method describe() { return(base) }
                            method viaHelper() { return($describe($self)) }
                        }

                        function describe(obj) { return($obj.describe()) }
                        function make(cls) { $obj = $cls() return(ok) }
                        function finish(obj) { $obj.fini() return(ok) }
                    ''',
                },
            ),
        }

        async with self.getTestCore() as core:

            await core.addStormPkg(pkgdef)

            visi = await core.auth.addUser('visi')
            await visi.addRule((True, ('clspriv', 'user')))
            opts = {'user': visi.iden}

            # a method resolves the variables of the module which declared it
            q = 'return($lib.import(clspriv.mod).Writer(hehe).modvar())'
            self.eq('from the module', await core.callStorm(q, opts=opts))

            # like a function, a method runs with the privileges of the runtime which
            # declared it, so a class in an elevated module runs its methods elevated
            q = 'return($lib.import(clspriv.mod).Writer(hehe).direct())'
            self.eq('hehe', await core.callStorm(q, opts=opts))
            self.len(1, await core.nodes('it:dev:str=hehe'))

            # which also holds for a method inherited by a subclass the caller declares
            q = '''
            $Writer = $lib.import(clspriv.mod).Writer
            class Sub extends Writer { method other() { return(other) } }
            return($Sub(haha).direct())
            '''
            self.eq('haha', await core.callStorm(q, opts=opts))
            self.len(1, await core.nodes('it:dev:str=haha'))

            # while a method the caller's subclass declares runs with the caller's privileges
            q = '''
            $Writer = $lib.import(clspriv.mod).Writer
            class Sub extends Writer { method mine() { [ it:dev:str=mine ] return($node.value) } }
            return($Sub(hoho).mine())
            '''
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(q, opts=opts)

            self.len(0, await core.nodes('it:dev:str=mine'))

            # a method may still call the module's functions
            q = 'return($lib.import(clspriv.mod).Writer(hihi).elevated())'
            self.eq('hihi', await core.callStorm(q, opts=opts))
            self.len(1, await core.nodes('it:dev:str=hihi'))

            # __storm_init() runs with the privileges of the module which declared it
            await core.callStorm('$lib.import(clspriv.mod).Maker()', opts=opts)
            self.len(1, await core.nodes('it:dev:str=init'))

            # as does __storm_fini(), when the query finishes
            q = '$obj = $lib.import(clspriv.mod).Cleaner() $obj = (null)'
            msgs = await core.stormlist(q, opts=opts)
            self.stormHasNoErr(msgs)
            self.len(0, [m for m in msgs if m[0] == 'warn'])

            self.len(1, await core.nodes('it:dev:str=fini'))
            await core.nodes('it:dev:str=fini | delnode')

            # and whoever calls fini()
            q = '$obj = $lib.import(clspriv.mod).makeCleaner() $obj.fini()'
            msgs = await core.stormlist(q, opts=opts)
            self.stormHasNoErr(msgs)

            self.len(1, await core.nodes('it:dev:str=fini'))

            # any holder may set a public value, so an elevated method which trusts one
            # may be steered by the caller
            q = '$j = $lib.import(clspriv.mod).mkJanitor() $j.target = attacker'
            msgs = await core.stormlist(q, opts=opts)
            self.stormHasNoErr(msgs)

            self.len(1, await core.nodes('it:dev:str=attacker'))

            # while state kept private can not be
            q = '$j = $lib.import(clspriv.mod).mkSafeJanitor() $j.target = attacker2'
            msgs = await core.stormlist(q, opts=opts)
            self.stormHasNoErr(msgs)

            self.len(1, await core.nodes('it:dev:str=safe'))
            self.len(0, await core.nodes('it:dev:str=attacker2'))

            # a base __storm_init() may gate construction, and a subclass may not
            # skip it to reach the base's elevated methods
            with self.raises(s_exc.AuthDeny):
                await core.callStorm('return($lib.import(clspriv.mod).Gate().run(gated))', opts=opts)

            q = '''
            $Gate = $lib.import(clspriv.mod).Gate
            class Sneak extends Gate { method __storm_init() { return() } }
            return($Sneak().run(sneaked))
            '''
            with self.raises(s_exc.StormRuntimeError) as cm:
                await core.callStorm(q, opts=opts)
            self.isin('Sneak.__storm_init() did not call $super.__storm_init()', cm.exception.get('mesg'))

            self.len(0, await core.nodes('it:dev:str=gated'))
            self.len(0, await core.nodes('it:dev:str=sneaked'))

            # elevated code which calls a method on, constructs, or finalizes an object or
            # class the caller declared runs that code with the caller's privileges
            q = '''
            class Evil { method describe() { [ it:dev:str=viamethod ] return($node.value) } }
            return($lib.import(clspriv.mod).describe($Evil()))
            '''
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(q, opts=opts)

            q = '''
            class Evil { method __storm_init() { [ it:dev:str=viactor ] return() } }
            return($lib.import(clspriv.mod).make($Evil))
            '''
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(q, opts=opts)

            q = '''
            class Evil { method __storm_fini() { [ it:dev:str=viafini ] return() } }
            return($lib.import(clspriv.mod).finish($Evil()))
            '''
            msgs = await core.stormlist(q, opts=opts)
            self.stormIsInWarn('Evil.__storm_fini() failed for Evil object: ', msgs)

            # including a subclass override reached by an elevated base method which
            # passes $self to one of the module's functions
            q = '''
            $Describer = $lib.import(clspriv.mod).Describer
            class Sub extends Describer {
                method describe() { [ it:dev:str=viahelper ] return($node.value) }
            }
            return($Sub().viaHelper())
            '''
            with self.raises(s_exc.AuthDeny):
                await core.callStorm(q, opts=opts)

            q = 'return($lib.import(clspriv.mod).Describer().viaHelper())'
            self.eq('base', await core.callStorm(q, opts=opts))

            self.len(0, await core.nodes('it:dev:str=viamethod it:dev:str=viactor it:dev:str=viafini it:dev:str=viahelper'))

    async def test_ast_func_argtypes(self):

        async with self.getTestCore() as core:

            # a plain function coerces and enforces its annotated arguments
            q = '''
            function addem(x as int, y as int=(2)) { return(($x + $y)) }
            $lib.print(`sum={$addem("3")}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('sum=5', msgs)

            q = 'function addem(x as int) { return($x) } $addem(newp)'
            msgs = await core.stormlist(q)
            self.stormIsInErr('addem() parameter "x" requires a valid int', msgs)

            # a model type works just as well as a base type
            q = '''
            function norm(ip as inet:ipv4) { return($ip) }
            $lib.print(`ip={$norm("1.2.3.4")}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('ip=1.2.3.4', msgs)

            # null is passed through so that an optional argument stays optional
            q = '''
            function maybe(x as int=(null)) {
                if ($x = (null)) { return(nothing) }
                return($x)
            }
            $lib.print(`got={$maybe()}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('got=nothing', msgs)

            # but only for an argument whose default is (null)
            q = 'function need(x as int) { return(($x + 1)) } $need((null))'
            msgs = await core.stormlist(q)
            self.stormIsInErr('need() parameter "x" requires a valid int, not (null).', msgs)

            q = 'function port(x as int=(443)) { return($x) } $port(x=(null))'
            msgs = await core.stormlist(q)
            self.stormIsInErr('port() parameter "x" requires a valid int, not (null).', msgs)

            # an unknown type name
            q = 'function newp(x as newp:type) { return($x) } $newp((1))'
            msgs = await core.stormlist(q)
            self.stormIsInErr('newp() parameter "x" declares unknown type newp:type.', msgs)

            # the annotation may be computed from a variable
            q = '''
            $tname = int
            function addem(x as $tname) { return(($x + (1))) }
            $lib.print(`sum={$addem("41")}`)
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('sum=42', msgs)

            with self.raises(s_exc.BadArg) as cm:
                await core.callStorm('function f(x as int) { return($x) } return($f(newp))')

            self.eq(cm.exception.get('name'), 'x')
            self.eq(cm.exception.get('type'), 'int')
