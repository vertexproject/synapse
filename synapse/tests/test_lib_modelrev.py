import datetime
import textwrap

from unittest import mock

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.chop as s_chop
import synapse.lib.time as s_time
import synapse.lib.layer as s_layer
import synapse.lib.msgpack as s_msgpack
import synapse.lib.spooled as s_spooled
import synapse.lib.modelrev as s_modelrev

import synapse.models.inet as s_inet

import synapse.tests.utils as s_tests


def nope(*args, **kwargs):
    raise Exception('nope was called')

class ModelRevTest(s_tests.SynTest):

    async def test_cortex_modelrev_init(self):

        with self.getTestDir(mirror='testcore') as dirn:

            async with self.getTestCore(dirn=dirn) as core:
                layr = core.getLayer()
                self.true(layr.fresh)
                self.eq(s_modelrev.maxvers, await layr.getModelVers())

            # no longer "fresh", but lets mark a layer as read only
            # and test the bail condition for layers which we cant update
            async with self.getTestCore(dirn=dirn) as core:

                layr = core.getLayer()
                layr.canrev = False

                mrev = s_modelrev.ModelRev(core)

                mrev.revs = mrev.revs + (((9999, 9999, 9999), nope),)

                with self.raises(s_exc.CantRevLayer):
                    await mrev.revCoreLayers()

            # no longer "fresh"
            async with self.getTestCore(dirn=dirn) as core:

                layr = core.getLayer()
                self.false(layr.fresh)

                self.eq(s_modelrev.maxvers, await layr.getModelVers())

                mrev = s_modelrev.ModelRev(core)

                layr.woot = False

                async def woot(layers):
                    layr.woot = True

                mrev.revs = mrev.revs + (((9999, 9999, 9999), woot),)

                await mrev.revCoreLayers()

                self.true(layr.woot)
                self.eq((9999, 9999, 9999), await layr.getModelVers())

    async def test_modelrev_2_0_1(self):
        async with self.getRegrCore('model-2.0.1') as core:

            nodes = await core.nodes('ou:org=b084f448ee7f95a7e0bc1fd7d3d7fd3b')
            self.len(1, nodes)
            self.len(3, nodes[0].get('industries'))

            nodes = await core.nodes('ou:org=57c2dd4feee21204b1a989b9a796a89d')
            self.len(1, nodes)
            self.len(1, nodes[0].get('industries'))

    async def test_modelrev_0_2_2(self):
        async with self.getRegrCore('model-0.2.2') as core:
            nodes = await core.nodes('inet:web:acct:signup:client:ipv6="::ffff:1.2.3.4"')
            self.len(2001, nodes)

    async def test_modelrev_0_2_3(self):

        async with self.getRegrCore('model-0.2.3') as core:

            nodes = await core.nodes('it:exec:proc:cmd=rar.exe')
            self.len(2001, nodes)

            nodes = await core.nodes('it:cmd')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:cmd', 'rar.exe'))

    async def test_modelrev_0_2_4(self):
        async with self.getRegrCore('model-0.2.4') as core:

            nodes = await core.nodes('ps:person=1828dca605977725540bb74f728d9d81')
            self.len(1, nodes)
            self.len(1, nodes[0].get('names'))

            nodes = await core.nodes('ps:person=d26a988f732371e51e36fea0f16ff382')
            self.len(1, nodes)
            self.len(3, nodes[0].get('names'))

            nodes = await core.nodes('ps:person=c92e49791022c88396fa69d9f94281cb')
            self.len(1, nodes)
            self.len(3, nodes[0].get('names'))

            nodes = await core.nodes('ps:person:name=coverage')
            self.len(1003, nodes)
            for node in nodes:
                self.len(1, nodes[0].get('names'))

    async def test_modelrev_0_2_6(self):
        async with self.getRegrCore('model-0.2.6') as core:

            acct = '90b3d80f8bdf9e33b4aeb46c720d3289'
            nodes = await core.nodes(f'it:account={acct}')
            self.len(1, nodes)
            self.len(2, nodes[0].get('groups'))

            g00 = 'd0d235109162501db9d4014a4c2cc4d9'
            g01 = 'bf1999e8c45523bc64803e28b19a34c6'
            nodes = await core.nodes(f'it:account={acct} [:groups=({g00}, {g01}, {g00})]')
            self.len(1, nodes)
            self.len(2, nodes[0].get('groups'))

            url0 = "https://charlie.com/woot"
            url1 = "https://bravo.com/woot"
            url2 = "https://delta.com/woot"
            url3 = "https://alpha.com/woot"

            # created via: f'[it:sec:cve=CVE-2013-9999 :desc="some words" :references=({url0}, {url1}, {url2}, {url3})]'
            nodes = await core.nodes('it:sec:cve=CVE-2013-9999')
            self.eq(nodes[0].ndef[1], 'cve-2013-9999')
            self.eq(nodes[0].get('desc'), 'some words')
            self.eq(nodes[0].get('references'), (url3, url1, url0, url2))

    async def test_modelrev_0_2_7_mirror(self):

        vers = '2.85.1-hugenum-indx'

        with self.getRegrDir('cortexes', vers) as regrdir00:

            with self.getRegrDir('cortexes', vers) as regrdir01:

                conf00 = {'nexslog:en': True}

                async with self.getTestCore(dirn=regrdir00, conf=conf00) as core00:
                    await self.waitForActiveMigration(core00)

                    self.ge(await core00.getLayer().getModelVers(), (0, 2, 7))

                    conf01 = {'nexslog:en': True, 'mirror': core00.getLocalUrl()}

                async with self.getTestCore(dirn=regrdir01, conf=conf01) as core01:

                    self.eq(await core01.getLayer().getModelVers(), (0, 2, 6))

                    nodes = await core01.nodes('inet:fqdn=baz.com')
                    self.len(1, nodes)
                    node = nodes[0]
                    self.eq(node.props.get('_huge'), '10E-21')
                    self.eq(node.props.get('._univhuge'), '10E-21')
                    self.eq(node.props.get('._hugearray'), ('3.45', '10E-21'))
                    self.eq(node.props.get('._hugearray'), ('3.45', '10E-21'))

                async with self.getTestCore(dirn=regrdir00, conf=conf00) as core00:
                    async with self.getTestCore(dirn=regrdir01, conf=conf01) as core01:

                        await core01.sync()

                        self.ge(await core01.getLayer().getModelVers(), (0, 2, 7))

                        nodes = await core01.nodes('inet:fqdn=baz.com')
                        self.len(1, nodes)
                        node = nodes[0]
                        self.eq(node.props.get('_huge'), '0.00000000000000000001')
                        self.eq(node.props.get('._univhuge'), '0.00000000000000000001')
                        self.eq(node.props.get('._hugearray'), ('3.45', '0.00000000000000000001'))
                        self.eq(node.props.get('._hugearray'), ('3.45', '0.00000000000000000001'))

    async def test_modelrev_0_2_8(self):
        # Test geo:place:name re-norming
        # Test crypto:currency:block:hash re-norming
        # Test crypto:currency:transaction:hash re-norming
        async with self.getRegrCore('2.87.0-geo-crypto') as core:

            # Layer migrations
            nodes = await core.nodes('geo:place:name="big hollywood sign"')
            self.len(1, nodes)

            nodes = await core.nodes('crypto:currency:block:hash')
            self.len(1, nodes)
            valu = nodes[0].get('hash')  # type: str
            self.false(valu.startswith('0x'))

            nodes = await core.nodes('crypto:currency:transaction:hash')
            self.len(1, nodes)
            valu = nodes[0].get('hash')  # type: str
            self.false(valu.startswith('0x'))

            # storm migrations
            nodes = await core.nodes('geo:name')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], 'big hollywood sign')

            self.len(0, await core.nodes('crypto:currency:transaction:inputs'))
            self.len(0, await core.nodes('crypto:currency:transaction:outputs'))

            nodes = await core.nodes('crypto:payment:input=(i1,) -> crypto:currency:transaction')
            self.len(1, nodes)
            nodes = await core.nodes('crypto:payment:input=(i2,) -> crypto:currency:transaction')
            self.len(1, nodes)
            nodes = await core.nodes(
                'crypto:payment:input=(i2,) -> crypto:currency:transaction +crypto:currency:transaction=(t2,)')
            self.len(1, nodes)
            nodes = await core.nodes(
                'crypto:payment:input=(i2,) -> crypto:currency:transaction +crypto:currency:transaction=(t3,)')
            self.len(0, nodes)
            nodes = await core.nodes('crypto:payment:input=(i3,) -> crypto:currency:transaction')
            self.len(1, nodes)
            nodes = await core.nodes('crypto:payment:output=(o1,) -> crypto:currency:transaction')
            self.len(1, nodes)
            nodes = await core.nodes('crypto:payment:output=(o2,) -> crypto:currency:transaction')
            self.len(1, nodes)
            nodes = await core.nodes(
                'crypto:payment:output=(o2,) -> crypto:currency:transaction +crypto:currency:transaction=(t2,)')
            self.len(1, nodes)
            nodes = await core.nodes(
                'crypto:payment:output=(o2,) -> crypto:currency:transaction +crypto:currency:transaction=(t3,)')
            self.len(0, nodes)
            nodes = await core.nodes('crypto:payment:output=(o3,) -> crypto:currency:transaction')
            self.len(1, nodes)
            self.len(0, await core.nodes('crypto:payment:input=(i4,) -> crypto:currency:transaction'))
            self.len(0, await core.nodes('crypto:payment:output=(o4,) -> crypto:currency:transaction'))

    async def test_modelrev_0_2_9(self):

        async with self.getRegrCore('model-0.2.9') as core:

            # test ou:industry:name -> ou:industryname
            nodes = await core.nodes('ou:industry -> ou:industryname')
            self.len(1, nodes)
            self.eq('foo bar', nodes[0].ndef[1])
            self.len(1, await core.nodes('ou:industryname="foo bar" -> ou:industry'))

            # test the various it:prod:softname conversions
            nodes = await core.nodes('it:prod:soft -> it:prod:softname')
            self.len(3, nodes)
            self.eq(('foo bar', 'baz faz', 'hehe haha'), [n.ndef[1] for n in nodes])

            nodes = await core.nodes('it:prod:softver -> it:prod:softname')
            self.len(3, nodes)
            self.eq(('foo bar', 'baz faz', 'hehe haha'), [n.ndef[1] for n in nodes])

            nodes = await core.nodes('it:mitre:attack:software -> it:prod:softname')
            self.len(3, nodes)
            self.eq(('foo bar', 'baz faz', 'hehe haha'), [n.ndef[1] for n in nodes])

            # test :name pivots
            self.len(1, await core.nodes('it:prod:softname="foo bar" -> it:prod:soft'))
            self.len(1, await core.nodes('it:prod:softname="foo bar" -> it:prod:softver'))
            self.len(1, await core.nodes('it:prod:softname="foo bar" -> it:mitre:attack:software'))

            # test :names pivots
            self.len(1, await core.nodes('it:prod:softname="baz faz" -> it:prod:soft'))
            self.len(1, await core.nodes('it:prod:softname="baz faz" -> it:prod:softver'))
            self.len(1, await core.nodes('it:prod:softname="baz faz" -> it:mitre:attack:software'))

    async def test_modelrev_0_2_10(self):

        async with self.getRegrCore('model-0.2.10') as core:

            nodes = await core.nodes('it:av:filehit -> it:av:signame')
            self.len(1, nodes)
            self.eq('baz', nodes[0].ndef[1])

            self.len(1, await core.nodes('it:av:signame=foobar -> it:av:sig'))

            self.len(1, await core.nodes('it:av:signame=baz -> it:av:filehit'))

    async def test_modelrev_0_2_11(self):

        async with self.getRegrCore('model-0.2.11') as core:

            nodes = await core.nodes('crypto:x509:cert=30afb0317adcaf40dab85031b90e42ad')
            self.len(1, nodes)
            self.eq(nodes[0].get('serial'), '0000000000000000000000000000000000000001')

            nodes = await core.nodes('crypto:x509:cert=405b08fca9724ac1122f934e2e4edb3c')
            self.len(1, nodes)
            self.eq(nodes[0].get('serial'), '0000000000000000000000000000000000003039')

            nodes = await core.nodes('crypto:x509:cert=6bee0d34d52d60ca867409f2bf775dab')
            self.len(1, nodes)
            self.eq(nodes[0].get('serial'), 'ffffffffffffffffffffffffffffffffffffcfc7')

            nodes = await core.nodes('crypto:x509:cert=9ece91b7d5b8177488c1168f04ae0bc0')
            self.len(1, nodes)
            self.eq(nodes[0].get('serial'), '00000000000000000000000000000000000000ff')

            nodes = await core.nodes('crypto:x509:cert=8fc59ed63522b50bd31f2d138dd8c8ec $node.data.load(migration:0_2_10)')
            self.len(1, nodes)
            self.none(nodes[0].get('serial'))
            huge = '7307508186654514591018424163581415098279662714800'
            self.eq(nodes[0].nodedata['migration:0_2_10']['serial'], huge)

            nodes = await core.nodes('crypto:x509:cert=fb9545568c38002dcca1f66220c9ab7d $node.data.load(migration:0_2_10)')
            self.len(1, nodes)
            self.none(nodes[0].get('serial'))
            self.eq(nodes[0].nodedata['migration:0_2_10']['serial'], 'asdf')

            nodes = await core.nodes('ps:contact -> ou:jobtitle')
            self.len(2, nodes)
            self.eq(('cool guy', 'vice president'), [n.ndef[1] for n in nodes])

            self.len(1, await core.nodes('ou:jobtitle="vice president" -> ps:contact'))

    async def test_modelrev_0_2_12(self):
        async with self.getRegrCore('model-0.2.12') as core:
            self.len(1, await core.nodes('geo:name=woot'))
            self.len(1, await core.nodes('pol:country -> geo:name'))
            self.len(1, await core.nodes('risk:alert:taxonomy=hehe'))
            self.len(1, await core.nodes('risk:alert -> risk:alert:taxonomy'))

    async def test_modelrev_0_2_13(self):
        async with self.getRegrCore('model-0.2.13') as core:
            self.len(1, await core.nodes('risk:tool:software:taxonomy=testtype'))
            self.len(1, await core.nodes('risk:tool:software -> risk:tool:software:taxonomy'))

    async def test_modelrev_0_2_14(self):
        async with self.getRegrCore('model-0.2.14') as core:
            self.len(1, await core.nodes('inet:flow:dst:softnames*[=foo]'))
            self.len(1, await core.nodes('inet:flow:src:softnames*[=bar]'))
            self.len(1, await core.nodes('inet:flow:dst:softnames=(baz, foo)'))
            self.len(1, await core.nodes('inet:flow:src:softnames=(bar, baz)'))
            self.len(1, await core.nodes('it:prod:softname=foo -> inet:flow:dst:softnames'))
            self.len(1, await core.nodes('it:prod:softname=bar -> inet:flow:src:softnames'))

    async def test_modelrev_0_2_15(self):
        async with self.getRegrCore('model-0.2.15') as core:
            nodes = await core.nodes('ou:contract:award:price=1.230')
            self.len(1, nodes)
            self.eq('1.23', nodes[0].props.get('award:price'))

            nodes = await core.nodes('ou:contract:budget:price=4.560')
            self.len(1, nodes)
            self.eq('4.56', nodes[0].props.get('budget:price'))

            nodes = await core.nodes('ou:contract -:award:price -:budget:price $node.data.load(migration:0_2_15)')
            self.len(1, nodes)
            data = nodes[0].nodedata['migration:0_2_15']
            self.eq(data['award:price'], 'foo')
            self.eq(data['budget:price'], 'bar')

    async def test_modelrev_0_2_16(self):
        async with self.getRegrCore('model-0.2.16') as core:
            nodes = await core.nodes('risk:tool:software=bb1b3ecd5ff61b52ebad87e639e50276')
            self.len(1, nodes)
            self.len(2, nodes[0].get('soft:names'))
            self.len(2, nodes[0].get('techniques'))

    async def test_modelrev_0_2_17(self):
        async with self.getRegrCore('model-0.2.17') as core:

            self.len(1, await core.nodes('risk:vuln:cvss:av=P'))
            self.len(1, await core.nodes('risk:vuln:cvss:av=L'))
            self.len(1, await core.nodes('inet:http:cookie:name=gronk -:value'))
            self.len(1, await core.nodes('inet:http:cookie:name=foo +:value=bar'))
            self.len(1, await core.nodes('inet:http:cookie:name=zip +:value="zop=zap"'))

    async def test_modelrev_0_2_18(self):

        async with self.getRegrCore('model-0.2.18') as core:

            nodes = await core.nodes('ou:goal:name="woot woot"')
            self.len(1, nodes)
            self.eq('foo.bar.baz.', nodes[0].get('type'))
            self.len(1, await core.nodes('ou:goal:name="woot woot" -> ou:goalname'))
            self.len(1, await core.nodes('ou:goal:name="woot woot" -> ou:goal:type:taxonomy'))

            nodes = await core.nodes('file:bytes:mime:pe:imphash -> hash:md5')
            self.len(1, nodes)
            self.eq(('hash:md5', 'c734c107793b4222ee690fed85e2ad4d'), nodes[0].ndef)

    async def test_modelrev_0_2_19(self):

        async with self.getRegrCore('model-0.2.19') as core:
            self.len(1, await core.nodes('ou:campname="operation overlord"'))
            self.len(1, await core.nodes('ou:campname="operation overlord" -> ou:campaign'))
            self.len(1, await core.nodes('risk:vuln:type:taxonomy="cyber.int_overflow" -> risk:vuln'))

        with self.getLoggerStream('synapse.lib.modelrev') as stream:
            async with self.getRegrCore('model-0.2.19-bad-risk-types') as core:
                await stream.expect('error re-norming risk:vuln:type=foo.bar...newp', timeout=6)
                self.len(5, await core.nodes('risk:vuln'))
                self.len(4, await core.nodes('risk:vuln:type'))
                nodes = await core.nodes('yield $lib.lift.byNodeData(_migrated:risk:vuln:type)')
                self.len(1, nodes)
                node = nodes[0]
                self.none(node.get('type'))
                self.eq(node.nodedata.get('_migrated:risk:vuln:type'), 'foo.bar...newp')

    async def test_modelrev_0_2_20(self):

        async with self.getRegrCore('model-0.2.20') as core:
            self.len(1, await core.nodes('inet:user="visi@vertex.link" -> inet:url'))
            self.len(1, await core.nodes('inet:passwd="secret@" -> inet:url'))

            md5 = 'e66a62b251fcfbbc930b074503d08542'
            nodes = await core.nodes(f'hash:md5={md5} -> file:bytes')
            self.len(1, nodes)
            self.eq(md5, nodes[0].props.get('mime:pe:imphash'))

    async def test_modelrev_0_2_21(self):

        cvssv2 = 'AV:L/AC:L/Au:M/C:P/I:C/A:N/E:ND/RL:TF/RC:ND/CDP:ND/TD:ND/CR:ND/IR:ND/AR:ND'
        cvssv3 = 'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L/E:U/RL:O/RC:U/CR:L/IR:X/AR:X/MAV:X/MAC:X/MPR:X/MUI:X/MS:X/MC:X/MI:X/MA:X'

        async with self.getRegrCore('model-0.2.21') as core:
            nodes = await core.nodes('risk:vuln=(foo,)')
            self.len(1, nodes)

            self.eq(nodes[0].props.get('cvss:v2'), s_chop.cvss2_normalize(cvssv2))
            self.eq(nodes[0].props.get('cvss:v3'), s_chop.cvss3x_normalize(cvssv3))

            self.len(1, await core.nodes('risk:vulnname="woot woot"'))
            self.len(1, await core.nodes('risk:vuln:name="woot woot"'))

    async def test_modelrev_0_2_22(self):

        async with self.getRegrCore('model-0.2.22') as core:
            nodes = await core.nodes('inet:ipv4=100.64.0.0/10')
            self.len(257, nodes)

            for node in nodes:
                self.eq(node.props.get('type'), 'shared')

    async def test_modelrev_0_2_23(self):
        async with self.getRegrCore('model-0.2.23') as core:
            self.len(1, await core.nodes('inet:ipv6="ff01::1" +:type=multicast +:scope=interface-local'))

    async def test_modelrev_0_2_24(self):
        async with self.getRegrCore('model-0.2.24') as core:

            self.len(2, await core.nodes('transport:sea:telem:speed'))

            self.len(1, await core.nodes('transport:air:telem:speed'))
            self.len(1, await core.nodes('transport:air:telem:airspeed'))
            self.len(1, await core.nodes('transport:air:telem:verticalspeed'))

            self.len(2, await core.nodes('mat:item:_multispeed'))
            nodes = await core.nodes('mat:item:_multispeed*[=5]')
            self.len(1, nodes)
            self.eq((5, 6), nodes[0].get('_multispeed'))

            nodes = await core.nodes('transport:sea:telem:speed=4')
            self.len(1, nodes)
            self.eq(4, nodes[0].get('speed'))

            nodes = await core.nodes('transport:air:telem')
            node = nodes[0]
            self.eq(1, node.get('speed'))
            self.eq(2, node.get('airspeed'))
            self.eq(3, node.get('verticalspeed'))

            q = 'transport:sea:telem=(badvalu,) $node.data.load(_migrated:transport:sea:telem:speed)'
            nodes = await core.nodes(q)
            self.eq(-1.0, await nodes[0].getData('_migrated:transport:sea:telem:speed'))

            nodes = await core.nodes('risk:mitigation=(foo,)')
            self.len(1, nodes)
            self.eq('foo bar', nodes[0].get('name'))
            self.len(1, await core.nodes('risk:mitigation:name="  Foo Bar  "'))

            nodes = await core.nodes('it:mitre:attack:mitigation=M0100')
            self.len(1, nodes)
            self.eq('patchstuff', nodes[0].get('name'))

            nodes = await core.nodes('it:mitre:attack:technique=T0100')
            self.len(1, nodes)
            self.eq('lockpicking', nodes[0].get('name'))

    async def test_modelrev_0_2_25(self):
        async with self.getRegrCore('model-0.2.25') as core:

            self.len(1, await core.nodes('econ:currency=usd'))

            nodes = await core.nodes('ou:conference')
            self.len(3, nodes)
            names = [n.get('name') for n in nodes]
            self.sorteq(names, (
                'sleuthcon',
                'defcon',
                'recon',
            ))

            namess = [n.get('names') for n in nodes]
            self.sorteq(namess, (
                ('defcon 2024',),
                ('recon 2024 conference',),
                ('sleuthcon 2024',),
            ))

            connames = (
                'sleuthcon', 'sleuthcon 2024',
                'defcon', 'defcon 2024',
                'recon', 'recon 2024 conference',
            )

            nodes = await core.nodes('entity:name')
            self.len(6, nodes)
            names = [n.ndef[1] for n in nodes]
            self.sorteq(names, connames)

            nodes = await core.nodes('ou:conference -> entity:name')
            self.len(6, nodes)
            names = [n.ndef[1] for n in nodes]
            self.sorteq(names, connames)

            positions = (
                'president of the united states',
                'vice president of the united states',
            )

            nodes = await core.nodes('ou:position')
            self.len(2, nodes)
            titles = [n.get('title') for n in nodes]
            self.sorteq(titles, positions)

            nodes = await core.nodes('ou:jobtitle')
            self.len(2, nodes)
            titles = [n.ndef[1] for n in nodes]
            self.sorteq(titles, positions)

            nodes = await core.nodes('ou:position -> ou:jobtitle')
            self.len(2, nodes)
            titles = [n.ndef[1] for n in nodes]
            self.sorteq(titles, positions)

    async def test_modelrev_0_2_26(self):
        async with self.getRegrCore('model-0.2.26') as core:

            nodes = await core.nodes('it:dev:int=1 <- *')
            self.len(3, nodes)
            forms = [node.ndef[0] for node in nodes]
            self.sorteq(forms, ['risk:vulnerable', 'risk:vulnerable', 'inet:fqdn'])

            nodes = await core.nodes('it:dev:int=2 <- *')
            self.len(2, nodes)
            forms = [node.ndef[0] for node in nodes]
            self.sorteq(forms, ['inet:fqdn', 'inet:fqdn'])

            nodes = await core.nodes('it:dev:int=3 <- *')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'risk:vulnerable')

            nodes = await core.nodes('it:dev:int=4 <- *')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'inet:fqdn')

            nodes = await core.nodes('risk:vulnerable:node=(it:dev:int, 1)')
            self.len(2, nodes)

            rnodes = await core.nodes('reverse(risk:vulnerable:node=(it:dev:int, 1))')
            self.len(2, rnodes)

            self.eq([node.ndef[0] for node in nodes], [node.ndef[0] for node in reversed(rnodes)])

    async def test_modelrev_0_2_27(self):
        async with self.getRegrCore('model-0.2.27') as core:
            nodes = await core.nodes('it:dev:repo:commit:id=" Foo "')
            self.len(1, nodes)
            self.eq('Foo', nodes[0].get('id'))

    async def test_modelrev_0_2_29(self):
        async with self.getRegrCore('model-0.2.29') as core:
            self.len(2, await core.nodes('ou:industry:type:taxonomy'))

    async def test_modelrev_0_2_30(self):
        async with self.getRegrCore('model-0.2.30') as core:
            q = '''
                inet:ipv4=192.0.0.0 inet:ipv4=192.0.0.8 inet:ipv4=192.0.0.9 inet:ipv4=192.0.0.10 inet:ipv4=192.0.0.255
            '''
            nodes = await core.nodes(q)
            typz = [node.get('type') for node in nodes]
            self.eq(typz, ['private', 'private', 'unicast', 'unicast', 'private'])

            q = '''
            inet:ipv6="64:ff9b:1::" inet:ipv6="64:ff9b:1::1" inet:ipv6="64:ff9b:1::ffff" inet:ipv6="64:ff9b:1::ffff:1"
            '''
            nodes = await core.nodes(q)
            typz = [node.get('type') for node in nodes]
            self.eq(typz, ['private', 'private', 'private', 'private'])

            q = '''
            inet:ipv6="2002::" inet:ipv6="2002::1" inet:ipv6="2002::fffe" inet:ipv6="2002::ffff"
            '''
            nodes = await core.nodes(q)
            typz = [node.get('type') for node in nodes]
            self.eq(typz, ['private', 'private', 'private', 'private'])

            q = 'inet:ipv6="2001:1::1/128" inet:ipv6="2001:1::2/128"'
            nodes = await core.nodes(q)
            typz = [node.get('type') for node in nodes]
            self.eq(typz, ['unicast', 'unicast'])

            q = 'inet:ipv6="2001:3::" inet:ipv6="2001:3::1" inet:ipv6="2001:3::ffff"'
            nodes = await core.nodes(q)
            typz = [node.get('type') for node in nodes]
            self.eq(typz, ['unicast', 'unicast', 'unicast'])

            q = 'inet:ipv6="2001:4:112::" inet:ipv6="2001:4:112::1" inet:ipv6="2001:4:112::ffff"'
            nodes = await core.nodes(q)
            typz = [node.get('type') for node in nodes]
            self.eq(typz, ['unicast', 'unicast', 'unicast'])

            q = 'inet:ipv6="2001:20::" inet:ipv6="2001:20::1" inet:ipv6="2001:20::ffff"'
            nodes = await core.nodes(q)
            typz = [node.get('type') for node in nodes]
            self.eq(typz, ['unicast', 'unicast', 'unicast'])

            q = 'inet:ipv6="2001:30::" inet:ipv6="2001:30::1" inet:ipv6="2001:30::ffff"'
            nodes = await core.nodes(q)
            typz = [node.get('type') for node in nodes]
            self.eq(typz, ['unicast', 'unicast', 'unicast'])

    async def test_modelrev_0_2_31(self):

        self.maxDiff = None

        async with self.getRegrCore('model-cpe-migration', maxvers=(0, 2, 24)) as core:
            # Do some pre-migration validation of the cortex. It's still a
            # little weird in here because the CPE types have been updated so
            # some lifting/pivoting won't work right.

            # There should be nothing in the default view
            nodes = await core.nodes('.created')
            self.len(0, nodes)

            views = {view.info.get('name'): view for view in core.listViews()}
            self.len(5, views)

            fork00 = views.get('fork00').iden
            infork00 = {'view': fork00}

            fork01 = views.get('fork01').iden
            infork01 = {'view': fork01}

            nodes = await core.nodes('it:sec:cpe', opts=infork00)
            self.len(12, nodes)
            for node in nodes:
                self.isin('test.cpe', node.tags)
                data = await s_tests.alist(node.iterData())
                self.eq([k[0] for k in data], ('cpe22', 'cpe23'))

            nodes = await core.nodes('it:sec:cpe -(refs)> risk:vuln | uniq', opts=infork00)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('risk:vuln', s_common.guid(('risk', 'vuln'))))

            nodes = await core.nodes('risk:vulnerable', opts=infork00)
            self.len(12, nodes)
            for node in nodes:
                self.nn(node.get('node'))

            nodes = await core.nodes(r'it:sec:cpe:vendor="d\-link"', opts=infork00)
            self.len(1, nodes)

            nodes = await core.nodes('it:prod:soft', opts=infork01)
            self.len(4, nodes)
            for node in nodes:
                self.isin('test.prod', node.tags)
                self.nn(node.get('cpe'))

            nodes = await core.nodes('inet:flow', opts=infork01)
            self.len(4, nodes)
            for node in nodes:
                self.isin('test.flow', node.tags)
                dsts = node.get('dst:cpes')
                srcs = node.get('src:cpes')
                self.true((
                    (dsts is not None and len(dsts) == 2) or
                    (srcs is not None and len(srcs) == 2)
                ))

            nodes = await core.nodes('_ext:model:form', opts=infork01)
            self.len(4, nodes)
            for node in nodes:
                self.isin('test.ext', node.tags)
                self.nn(node.get('cpe'))

            nodes = await core.nodes('meta:source:name="cpe.22.invalid" -(seen)> it:sec:cpe', opts=infork01)
            self.len(6, nodes)

            nodes = await core.nodes('meta:source:name="cpe.23.invalid" -(seen)> it:sec:cpe', opts=infork01)
            self.len(7, nodes)

            nodes = await core.nodes('meta:source:name="cpe.22.invalid" -> meta:seen', opts=infork01)
            self.len(6, nodes)

            nodes = await core.nodes('meta:source:name="cpe.23.invalid" -> meta:seen', opts=infork01)
            self.len(7, nodes)

            nodes = await core.nodes('it:sec:vuln:scan:result', opts=infork01)
            self.len(13, nodes)

            # Do some error checking before the queue is created
            q = '''
                for $entry in $lib.model.migration.s.model_0_2_31.listNodes() {
                    $lib.print(`ENTRY: {$entry}`)
                }
            '''
            msgs = await core.stormlist(q)
            self.stormIsInPrint('Queue model_0_2_31:nodes not found, no nodes to list.', msgs)

            msgs = await core.stormlist('$lib.model.migration.s.model_0_2_31.printNode((0))')
            self.stormIsInPrint('Queue model_0_2_31:nodes not found, no nodes to print.', msgs)

            msgs = await core.stormlist('$lib.model.migration.s.model_0_2_31.repairNode((0), newp)')
            self.stormIsInPrint('Queue model_0_2_31:nodes not found, no nodes to repair.', msgs)

        async with self.getRegrCore('model-cpe-migration') as core:

            views = {view.info.get('name'): view for view in core.listViews()}
            self.len(5, views)

            fork00 = views.get('fork00').iden
            infork00 = {'view': fork00}

            fork01 = views.get('fork01').iden
            infork01 = {'view': fork01}

            fork03 = views.get('fork03').iden
            infork03 = {'view': fork03}

            # Calculate some timestamps
            start = datetime.datetime(year=2020, month=1, day=1, tzinfo=datetime.timezone.utc)
            end = datetime.datetime(year=2021, month=1, day=1, tzinfo=datetime.timezone.utc)

            start = int(start.timestamp() * 1000)
            end = int(end.timestamp() * 1000)

            # We started with 12 CPE nodes and one got removed
            nodes = await core.nodes('it:sec:cpe', opts=infork00)
            self.len(11, nodes)
            for node in nodes:
                self.isin('test.cpe', node.tags)
                data = await s_tests.alist(node.iterData())
                self.eq([k[0] for k in data], ('cpe22', 'cpe23'))

                # Check the .seen time was migrated
                seen = node.get('.seen')
                self.nn(seen)

                self.eq((start, end), seen)

            nodes = await core.nodes('it:sec:cpe', opts=infork03)
            self.len(1, nodes)
            self.eq(nodes[0].repr(), r'cpe:2.3:a:\@ianwalter:merge:*:*:*:*:*:*:*:*')

            nodes = await core.nodes('it:sec:cpe#test.cpe.22invalid +#test.cpe.23invalid', opts=infork00)
            self.len(2, nodes)

            nodes = await core.nodes('it:sec:cpe -(refs)> risk:vuln', opts=infork00)
            self.len(11, nodes)

            nodes = await core.nodes('risk:vulnerable', opts=infork00)
            self.len(12, nodes)

            nodes = await core.nodes('risk:vulnerable:node', opts=infork00)
            self.len(11, nodes)

            nodes = await core.nodes('risk:vulnerable -> it:sec:cpe', opts=infork00)
            self.len(11, nodes)

            nodes = await core.nodes('risk:vulnerable -:node', opts=infork00)
            self.len(1, nodes)

            nodes = await core.nodes('it:prod:soft', opts=infork01)
            self.len(4, nodes)
            for node in nodes:
                self.isin('test.prod', node.tags)

            nodes = await core.nodes('it:prod:soft:cpe', opts=infork01)
            self.len(3, nodes)

            nodes = await core.nodes('it:prod:soft -> it:sec:cpe', opts=infork01)
            self.len(3, nodes)
            ndefs = [k.ndef for k in nodes]
            self.sorteq(ndefs, (
                ('it:sec:cpe', 'cpe:2.3:a:1c:1c\\:enterprise:-:*:*:*:*:*:*:*'),
                ('it:sec:cpe', 'cpe:2.3:a:01generator:pireospay:-:*:*:*:*:prestashop:*:*'),
                ('it:sec:cpe', 'cpe:2.3:o:zyxel:nas326_firmware:5.21\\(aazf.14\\)c0:*:*:*:*:*:*:*'),
            ))

            nodes = await core.nodes('it:prod:soft -:cpe', opts=infork01)
            self.len(1, nodes)
            self.eq(nodes[0].get('name'), '22i-23i')

            nodes = await core.nodes('inet:flow', opts=infork01)
            self.len(4, nodes)

            nodes = await core.nodes('inet:flow +(:src:cpes or :dst:cpes)', opts=infork01)
            self.len(4, nodes)

            nodes = await core.nodes('inet:flow -(:src:cpes or :dst:cpes)', opts=infork01)
            self.len(0, nodes)

            nodes = await core.nodes('inet:flow=(flow, 22i, 23i)', opts=infork01)
            self.len(1, nodes)
            self.none(nodes[0].get('dst:cpes'))

            nodes = await core.nodes('inet:flow -> it:sec:cpe', opts=infork01)
            self.len(7, nodes)
            ndefs = [k.ndef for k in nodes]
            self.sorteq(ndefs, (
                ('it:sec:cpe', 'cpe:2.3:a:openbsd:openssh_server:7.4:*:*:*:*:*:*:*'),
                ('it:sec:cpe', 'cpe:2.3:a:10web:social_feed_for_instagram:1.0.0:*:*:*:premium:wordpress:*:*'),
                ('it:sec:cpe', 'cpe:2.3:o:zyxel:nas326_firmware:5.21\\(aazf.14\\)c0:*:*:*:*:*:*:*'),
                ('it:sec:cpe', 'cpe:2.3:a:01generator:pireospay:-:*:*:*:*:prestashop:*:*'),
                ('it:sec:cpe', 'cpe:2.3:a:abine:donottrackme_-_mobile_privacy:1.1.8:*:*:*:*:android:*:*'),
                ('it:sec:cpe', 'cpe:2.3:a:1c:1c\\:enterprise:-:*:*:*:*:*:*:*'),
                ('it:sec:cpe', 'cpe:2.3:a:abinitio:control\\>center:-:*:*:*:*:*:*:*'),
            ))

            nodes = await core.nodes('_ext:model:form', opts=infork01)
            self.len(4, nodes)

            nodes = await core.nodes('_ext:model:form:cpe', opts=infork01)
            self.len(3, nodes)

            nodes = await core.nodes('_ext:model:form -:cpe', opts=infork01)
            self.len(1, nodes)

            nodes = await core.nodes('_ext:model:form -> it:sec:cpe', opts=infork01)
            self.len(3, nodes)
            ndefs = [k.ndef for k in nodes]
            self.sorteq(ndefs, (
                ('it:sec:cpe', 'cpe:2.3:a:01generator:pireospay:-:*:*:*:*:prestashop:*:*'),
                ('it:sec:cpe', r'cpe:2.3:a:acurax:under_construction_\/_maintenance_mode:-:*:*:*:*:wordpress:*:*'),
                ('it:sec:cpe', r'cpe:2.3:a:1c:1c\:enterprise:-:*:*:*:*:*:*:*'),
            ))

            nodes = await core.nodes('meta:seen', opts=infork01)
            self.len(3, nodes)

            nodes = await core.nodes('meta:seen -> it:sec:cpe', opts=infork01)
            self.len(3, nodes)
            ndefs = [k.ndef for k in nodes]
            self.sorteq(ndefs, (
                ('it:sec:cpe', 'cpe:2.3:a:abinitio:control\\>center:-:*:*:*:*:*:*:*'),
                ('it:sec:cpe', 'cpe:2.3:a:1c:1c\\:enterprise:-:*:*:*:*:*:*:*'),
                ('it:sec:cpe', 'cpe:2.3:o:zyxel:nas542_firmware:5.21\\%28aazf.15\\%29co:*:*:*:*:*:*:*'),
            ))

            nodes = await core.nodes('it:sec:cpe -> meta:seen -> it:sec:vuln:scan:result', opts=infork01)
            self.len(3, nodes)
            ndefs = [k.ndef for k in nodes]
            self.sorteq(ndefs, (
                ('it:sec:vuln:scan:result', 'd5cd9c6f53ad552d7c84ad5791b80db0'),
                ('it:sec:vuln:scan:result', '144b8d8cb35c605dcd1f079250921c6d'),
                ('it:sec:vuln:scan:result', '7aae05f91c41dafbf01f2dec8fcf97cd'),
            ))

            # Check that we correctly copied over the edges
            nodes = await core.nodes('risk:vuln <(refs)- it:sec:cpe', opts=infork00)
            self.len(11, nodes)

            # Check that we correctly copied over the tags
            nodes = await core.nodes(r'it:sec:cpe="cpe:2.3:o:zyxel:nas326_firmware:5.21\(aazf.14\)c0:*:*:*:*:*:*:*"', opts=infork00)
            self.len(1, nodes)
            self.isin('test.cpe.22valid', nodes[0].tags)
            self.isin('test.cpe.23invalid', nodes[0].tags)

            nodes = await core.nodes('it:sec:cpe="cpe:2.3:a:10web:social_feed_for_instagram:1.0.0:*:*:*:premium:wordpress:*:*"', opts=infork00)
            self.len(1, nodes)
            self.isin('test.cpe.22valid', nodes[0].tags)
            self.isin('test.cpe.23invalid', nodes[0].tags)

            nodes = await core.nodes(r'it:sec:cpe="cpe:2.3:a:acurax:under_construction_\/_maintenance_mode:-:*:*:*:*:wordpress:*:*"', opts=infork00)
            self.len(1, nodes)
            self.isin('test.cpe.22valid', nodes[0].tags)
            self.isin('test.cpe.23invalid', nodes[0].tags)

            nodes = await core.nodes('it:sec:cpe="cpe:2.3:h:d-link:dir-850l:*:*:*:*:*:*:*:*"', opts=infork00)
            self.len(1, nodes)
            self.isin('test.cpe.22valid', nodes[0].tags)
            self.isin('test.cpe.23invalid', nodes[0].tags)

            nodes = await core.nodes('it:sec:cpe="cpe:2.3:a:openbsd:openssh_server:7.4:*:*:*:*:*:*:*"', opts=infork00)
            self.len(1, nodes)
            self.isin('test.cpe.22invalid', nodes[0].tags)
            self.isin('test.cpe.23invalid', nodes[0].tags)

            # Check that we correctly copied over the node data
            nodes = await core.nodes(r'it:sec:cpe="cpe:2.3:o:zyxel:nas326_firmware:5.21\(aazf.14\)c0:*:*:*:*:*:*:*"', opts=infork00)
            self.len(1, nodes)
            data = await s_tests.alist(nodes[0].iterData())
            self.sorteq(data, (('cpe23', 'invalid'), ('cpe22', 'valid')))

            nodes = await core.nodes('it:sec:cpe="cpe:2.3:a:10web:social_feed_for_instagram:1.0.0:*:*:*:premium:wordpress:*:*"', opts=infork00)
            self.len(1, nodes)
            data = await s_tests.alist(nodes[0].iterData())
            self.sorteq(data, (('cpe23', 'invalid'), ('cpe22', 'valid')))

            nodes = await core.nodes(r'it:sec:cpe="cpe:2.3:a:acurax:under_construction_\/_maintenance_mode:-:*:*:*:*:wordpress:*:*"', opts=infork00)
            self.len(1, nodes)
            data = await s_tests.alist(nodes[0].iterData())
            self.sorteq(data, (('cpe23', 'invalid'), ('cpe22', 'valid')))

            nodes = await core.nodes('it:sec:cpe="cpe:2.3:h:d-link:dir-850l:*:*:*:*:*:*:*:*"', opts=infork00)
            self.len(1, nodes)
            data = await s_tests.alist(nodes[0].iterData())
            self.sorteq(data, (('cpe23', 'invalid'), ('cpe22', 'valid')))

            nodes = await core.nodes('it:sec:cpe="cpe:2.3:a:openbsd:openssh_server:7.4:*:*:*:*:*:*:*"', opts=infork00)
            self.len(1, nodes)
            data = await s_tests.alist(nodes[0].iterData())
            self.sorteq(data, (('cpe23', 'invalid'), ('cpe22', 'invalid')))

            # Check that we correctly copied over the extended props
            nodes = await core.nodes(r'it:sec:cpe="cpe:2.3:o:zyxel:nas326_firmware:5.21\(aazf.14\)c0:*:*:*:*:*:*:*"', opts=infork00)
            self.len(1, nodes)
            self.true(nodes[0].get('_cpe22valid'))
            self.false(nodes[0].get('_cpe23valid'))

            nodes = await core.nodes('it:sec:cpe="cpe:2.3:a:10web:social_feed_for_instagram:1.0.0:*:*:*:premium:wordpress:*:*"', opts=infork00)
            self.len(1, nodes)
            self.true(nodes[0].get('_cpe22valid'))
            self.false(nodes[0].get('_cpe23valid'))

            nodes = await core.nodes(r'it:sec:cpe="cpe:2.3:a:acurax:under_construction_\/_maintenance_mode:-:*:*:*:*:wordpress:*:*"', opts=infork00)
            self.len(1, nodes)
            self.true(nodes[0].get('_cpe22valid'))
            self.false(nodes[0].get('_cpe23valid'))

            nodes = await core.nodes('it:sec:cpe="cpe:2.3:h:d-link:dir-850l:*:*:*:*:*:*:*:*"', opts=infork00)
            self.len(1, nodes)
            self.true(nodes[0].get('_cpe22valid'))
            self.false(nodes[0].get('_cpe23valid'))

            nodes = await core.nodes('it:sec:cpe="cpe:2.3:a:openbsd:openssh_server:7.4:*:*:*:*:*:*:*"', opts=infork00)
            self.len(1, nodes)
            self.false(nodes[0].get('_cpe22valid'))
            self.false(nodes[0].get('_cpe23valid'))

            # There should be nothing in the default view
            nodes = await core.nodes('.created')
            self.len(0, nodes)

        async with self.getRegrCore('model-cpe-migration') as core:

            views = {view.info.get('name'): view for view in core.listViews()}
            self.len(5, views)

            fork00 = views.get('fork00').iden
            fork00layr = views.get('fork00').layers[0].iden
            infork00 = {'view': fork00}

            fork01 = views.get('fork01').iden
            fork01layr = views.get('fork01').layers[0].iden
            infork01 = {'view': fork01}

            fork02 = views.get('fork02').iden # forked view

            fork03 = views.get('fork03').iden
            fork03layr = views.get('fork03').layers[0].iden
            infork03 = {'view': fork03}

            opts = {'view': fork01}

            nodes = await core.nodes('meta:source:name="cpe.22.invalid"', opts=opts)
            self.len(1, nodes)
            source00 = nodes[0]

            nodes = await core.nodes('meta:source:name="cpe.23.invalid"', opts=opts)
            self.len(1, nodes)
            source01 = nodes[0]

            source22 = source00.ndef[1]
            source22iden = source00.iden()

            source23 = source01.ndef[1]
            source23iden = source01.iden()

            riskvuln = s_common.ehex(s_common.buid(('risk:vuln', s_common.guid(('risk', 'vuln')))))

            invcpe00 = 'cpe:2.3:a:10web:social_feed_for_instagram:1.0.0::~~premium~wordpress~~:*:*:*:*:*'
            invcpe01 = 'cpe:2.3:a:acurax:under_construction_%2f_maintenance_mode:-::~~~wordpress~~:*:*:*:*:*'
            invcpe02 = 'cpe:2.3:a:openbsd:openssh:7.4\r\n:*:*:*:*:*:*:*'
            invcpe03 = 'cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*'
            invcpe04 = 'cpe:2.3:h:d\\-link:dir\\-850l:*:*:*:*:*:*:*:*'
            invcpe05 = 'cpe:2.3:o:zyxel:nas326_firmware:5.21%28aazf.14%29c0:*:*:*:*:*:*:*'
            invcpe06 = 'cpe:2.3:a:%40ianwalter:merge:*:*:*:*:*:*:*:*'

            metaseen00 = s_common.ehex(s_common.buid(('meta:seen', (source23, ('it:sec:cpe', invcpe00)))))
            metaseen01 = s_common.ehex(s_common.buid(('meta:seen', (source23, ('it:sec:cpe', invcpe01)))))
            metaseen02 = s_common.ehex(s_common.buid(('meta:seen', (source22, ('it:sec:cpe', invcpe02)))))
            metaseen03 = s_common.ehex(s_common.buid(('meta:seen', (source23, ('it:sec:cpe', invcpe02)))))
            metaseen04 = s_common.ehex(s_common.buid(('meta:seen', (source23, ('it:sec:cpe', invcpe03)))))
            metaseen05 = s_common.ehex(s_common.buid(('meta:seen', (source22, ('it:sec:cpe', invcpe03)))))
            metaseen06 = s_common.ehex(s_common.buid(('meta:seen', (source23, ('it:sec:cpe', invcpe04)))))
            metaseen07 = s_common.ehex(s_common.buid(('meta:seen', (source23, ('it:sec:cpe', invcpe05)))))
            metaseen08 = s_common.ehex(s_common.buid(('meta:seen', (source22, ('it:sec:cpe', invcpe06)))))
            metaseen09 = s_common.ehex(s_common.buid(('meta:seen', (source23, ('it:sec:cpe', invcpe06)))))

            badcpe00 = s_common.ehex(s_common.buid(('it:sec:cpe', invcpe03)))

            '''
            There is one CPE that we couldn't migrate. It should be fully represented in the following queues for
            potentially being rebuilt later.

            badcpe00: it:sec:cpe="cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*"
            '''

            queues = await core.callStorm('return($lib.queue.list())')
            [q.pop('meta') for q in queues]
            self.len(1, queues)
            self.eq(queues, (
                {'name': 'model_0_2_31:nodes', 'size': 11, 'offs': 11},
            ))

            q = '''
                $ret = ([])
                $q = $lib.queue.get('model_0_2_31:nodes')
                for $ii in $lib.range(($q.size())) {
                    ($offs, $item) = $q.get($ii, cull=(false), wait=(false))
                    $ret.append($item)
                }
                fini { return($ret) }
            '''
            nodesq = await core.callStorm(q)
            for item in nodesq:
                if (sources := item.get('sources')):
                    item['sources'] = tuple(sorted(sources))

                if (layers := item.get('layers')):
                    item['layers'] = tuple(sorted(layers))

            self.len(11, nodesq)

            expected = [
                {'formname': 'meta:seen',
                  'iden': metaseen08,
                  'layers': (fork01layr,),
                  'formvalu': (source22, ('it:sec:cpe', invcpe06)),
                  'sources': (),
                  'sodes': {
                      fork01layr: {
                          'form': 'meta:seen',
                          'valu': ((source22, ('it:sec:cpe', invcpe06)), 13),
                      },
                  },
                  'n1edges': {},
                  'n2edges': {},
                  'nodedata': {},
                  'refs': {
                    fork01layr: (
                        ('5fbce86c228ebf052bebca0bebbadbf3ae92a7afbd35f35996a275e6688ad88e',
                         ('it:sec:vuln:scan:result', 'asset', 'ndef', False, False)),
                    ),
                  },
                },
                {'formname': 'meta:seen',
                  'iden': metaseen09,
                  'layers': (fork01layr,),
                  'formvalu': (source23, ('it:sec:cpe', invcpe06)),
                  'sources': (),
                  'sodes': {
                      fork01layr: {
                          'form': 'meta:seen',
                          'valu': ((source23, ('it:sec:cpe', invcpe06)), 13),
                      },
                  },
                  'n1edges': {},
                  'n2edges': {},
                  'nodedata': {},
                  'refs': {
                    fork01layr: (
                        ('52d48d748a795329651e62f89c22a1f24e3560f1858aec2c5eba304e711c0bf5',
                         ('it:sec:vuln:scan:result', 'asset', 'ndef', False, False)),
                    ),
                  },
                },
                {'formname': 'meta:seen',
                  'iden': metaseen02,
                  'layers': (fork01layr,),
                  'formvalu': (source22, ('it:sec:cpe', invcpe02)),
                  'sources': (),
                  'sodes': {
                      fork01layr: {
                          'form': 'meta:seen',
                          'valu': ((source22, ('it:sec:cpe', invcpe02)), 13),
                      },
                  },
                  'n1edges': {},
                  'n2edges': {},
                  'nodedata': {},
                  'refs': {
                    fork01layr: (
                        ('11f7e64a8dd8aa5f2a9b52c0e95783da4b7486452aff74dfcf80814f72507f88',
                         ('it:sec:vuln:scan:result', 'asset', 'ndef', False, False)),
                    ),
                  },
                },
                {'formname': 'meta:seen',
                  'iden': metaseen03,
                  'layers': (fork01layr,),
                  'formvalu': (source23, ('it:sec:cpe', invcpe02)),
                  'sources': (),
                  'sodes': {
                      fork01layr: {
                          'form': 'meta:seen',
                          'valu': ((source23, ('it:sec:cpe', invcpe02)), 13),
                      },
                  },
                  'n1edges': {},
                  'n2edges': {},
                  'nodedata': {},
                  'refs': {
                    fork01layr: (
                        ('b209cfe6fb7167cc7dbae9df50894c2614cb9e179e5b3a4fd85fbcf7fa31a9dd',
                         ('it:sec:vuln:scan:result', 'asset', 'ndef', False, False)),
                    ),
                  },
                },
                {'formname': 'meta:seen',
                  'iden': metaseen06,
                  'layers': (fork01layr,),
                  'formvalu': (source23, ('it:sec:cpe', invcpe04)),
                  'sources': (),
                  'sodes': {
                      fork01layr: {
                          'form': 'meta:seen',
                          'valu': ((source23, ('it:sec:cpe', invcpe04)), 13),
                      },
                  },
                  'n1edges': {},
                  'n2edges': {},
                  'nodedata': {},
                  'refs': {
                    fork01layr: (
                        ('e3c389c194609a57cde68c21cac8ae1cd18e6a642e332461a3acd19138904239',
                         ('it:sec:vuln:scan:result', 'asset', 'ndef', False, False)),
                    ),
                  },
                },
                {'formname': 'meta:seen',
                  'iden': metaseen01,
                  'layers': (fork01layr,),
                  'formvalu': (source23, ('it:sec:cpe', invcpe01)),
                  'sources': (),
                  'sodes': {
                      fork01layr: {
                          'form': 'meta:seen',
                          'valu': ((source23, ('it:sec:cpe', invcpe01)), 13),
                      },
                  },
                  'n1edges': {},
                  'n2edges': {},
                  'nodedata': {},
                  'refs': {
                    fork01layr: (
                        ('1e0ce923f3dbd57b11d5d95cc5d6d1ccd4de4aba9b6534d57eaa0a2433af9430',
                         ('it:sec:vuln:scan:result', 'asset', 'ndef', False, False)),
                    ),
                  },
                },
                {'formname': 'it:sec:cpe',
                  'iden': badcpe00,
                  'layers': tuple(sorted((fork00layr, fork03layr))),
                  'formvalu': invcpe03,
                  'sources': tuple(sorted((source22, source23))),
                  'n1edges': {
                    fork00layr: (
                        ('refs', 'f0315900f365f45f2e027edc66ed8477d8661dad501d51f3ac8067c36565f07c'),
                    ),
                  },
                  'n2edges': {
                    fork01layr: (
                        ('seen', '051d93252abe655e43265b89149b6a2d5a8f5f2df33b56c986ab8671c081e394', 'meta:source'),
                        ('seen', '6db5f4049ac1916928f41cc5928fa60cd8fe80c453c6b2325324874a184e77da', 'meta:source'),
                    ),
                  },
                  'nodedata': {
                    fork00layr: (
                        ('cpe22', 'invalid'),
                        ('cpe23', 'invalid'),
                    ),
                  },
                  'sodes': {
                    fork00layr: {
                        'form': 'it:sec:cpe',
                        'props': {
                            '.seen': ((1577836800000, 1609459200000), 12),
                            '_cpe22valid': (0, 2),
                            '_cpe23valid': (0, 2),
                        },
                        'tagprops': {
                            'test.tagprop': {
                                'score': (0, 9),
                            },
                        },
                        'tags': {
                            'test': (None, None),
                            'test.cpe': (None, None),
                            'test.cpe.22invalid': (None, None),
                            'test.cpe.23invalid': (None, None),
                            'test.cpe.ival': (1577836800000, 1609459200000),
                            'test.tagprop': (None, None),
                        },
                        'valu': ('cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*', 1),
                    },
                    fork03layr: {
                        'form': 'it:sec:cpe',
                        'valu': ('cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*', 1),
                    },
                  },
                  'refs': {
                    fork01layr: (
                      ('9742664e24fe1a3a37d871b1f62af27453c2945b98f421d753db8436e9a44cc9',
                       ('it:prod:soft', 'cpe', 'it:sec:cpe', False, False)),
                      ('16e3289346a258c3e3073affad490c1d6ebf1d01295aacc489cdb24658ebc6e7',
                       ('_ext:model:form', 'cpe', 'it:sec:cpe', False, False)),
                      ('7d4c31f1364aaf0b4cfaf4b57bb60157f2e86248391ce8ec75d6b7e3cd5f35b7',
                       ('inet:flow', 'dst:cpes', 'it:sec:cpe', True, False)),
                      ('7d4c31f1364aaf0b4cfaf4b57bb60157f2e86248391ce8ec75d6b7e3cd5f35b7',
                       ('inet:flow', 'src:cpes', 'it:sec:cpe', True, False)),
                      ('81973208bc0f5b99250e4cda7889c66e0573c0573bc2a279083d23426ba3c74d',
                       ('meta:seen', 'node', 'ndef', False, True)),
                      ('85bfc442d87a64a8e75d4ff2831281fb156317767612eef9b75c271ff162c4d9',
                       ('meta:seen', 'node', 'ndef', False, True)),
                    ),
                    fork00layr: (
                      ('5fddf1b5fa06aa8a39a1eb297712cecf9ca146764c4d6e5c79296b9e9978d2c3',
                       ('risk:vulnerable', 'node', 'ndef', False, False)),
                    ),
                  },
                },
                {'formname': 'meta:seen',
                  'iden': metaseen04,
                  'layers': (fork01layr,),
                  'formvalu': (source23, ('it:sec:cpe', invcpe03)),
                  'sources': (),
                  'sodes': {
                      fork01layr: {
                          'form': 'meta:seen',
                          'valu': ((source23, ('it:sec:cpe', invcpe03)), 13),
                      },
                  },
                  'n1edges': {},
                  'n2edges': {},
                  'nodedata': {},
                  'refs': {
                    fork01layr: (
                        ('6d09c45666b3a14bf9d298079344d01c079e474423307da553d65ad9917556ae',
                         ('it:sec:vuln:scan:result', 'asset', 'ndef', False, False)),
                    ),
                  },
                },
                {'formname': 'meta:seen',
                  'iden': metaseen05,
                  'layers': (fork01layr,),
                  'formvalu': (source22, ('it:sec:cpe', invcpe03)),
                  'sources': (),
                  'sodes': {
                      fork01layr: {
                          'form': 'meta:seen',
                          'valu': ((source22, ('it:sec:cpe', invcpe03)), 13),
                      },
                  },
                  'n1edges': {},
                  'n2edges': {},
                  'nodedata': {},
                  'refs': {
                    fork01layr: (
                        ('208ea1b5593aff3c9cb51c19374616fcd103ea2f554f0dd2a13652aadabb82ae',
                         ('it:sec:vuln:scan:result', 'asset', 'ndef', False, False)),
                    ),
                  },
                },
                {'formname': 'meta:seen',
                  'iden': metaseen00,
                  'layers': (fork01layr,),
                  'formvalu': (source23, ('it:sec:cpe', invcpe00)),
                  'sources': (),
                  'sodes': {
                      fork01layr: {
                          'form': 'meta:seen',
                          'valu': ((source23, ('it:sec:cpe', invcpe00)), 13),
                      },
                  },
                  'n1edges': {},
                  'n2edges': {},
                  'nodedata': {},
                  'refs': {
                    fork01layr: (
                        ('86288a55af26e1314ae60e12c54c02f4af2e22ed1580166b39f5352762856335',
                         ('it:sec:vuln:scan:result', 'asset', 'ndef', False, False)),
                    ),
                  },
                },
                {'formname': 'meta:seen',
                  'iden': metaseen07,
                  'layers': (fork01layr,),
                  'formvalu': (source23, ('it:sec:cpe', invcpe05)),
                  'sources': (),
                  'sodes': {
                      fork01layr: {
                          'form': 'meta:seen',
                          'valu': ((source23, ('it:sec:cpe', invcpe05)), 13),
                      },
                  },
                  'n1edges': {},
                  'n2edges': {},
                  'nodedata': {},
                  'refs': {
                    fork01layr: (
                        ('53ad1502b6f6de3d9d4efe72cc101cd3889e47323ac8db5e3fd39ae68c72f141',
                         ('it:sec:vuln:scan:result', 'asset', 'ndef', False, False)),
                    ),
                  },
                },
            ]

            for item in expected:
                self.isin(item, nodesq)

            # There should be nothing in the default view
            nodes = await core.nodes('.created')
            self.len(0, nodes)

        async with self.getRegrCore('model-cpe-migration') as core:

            riskvuln = s_common.ehex(s_common.buid(('risk:vuln', s_common.guid(('risk', 'vuln')))))

            views = {view.info.get('name'): view for view in core.listViews()}
            self.len(5, views)

            fork02 = views.get('fork02').iden
            infork02 = {'view': fork02}

            # Normal lift will go through the views
            nodes = await core.nodes('it:sec:cpe:vendor=01generator', opts=infork02)
            self.len(1, nodes)
            self.eq(nodes[0].get('v2_2'), 'cpe:/a:01generator:pireospay:-::~~~prestashop~~')

            # The v2_2 floating props in this view were removed because the underlying nodes were completely invalid and
            # could not be migrated
            q = '''
            $nodes = ([])

            for $n in $lib.view.get().layers.0.liftByProp("it:sec:cpe:v2_2") {
                $nodes.append($n)
            }

            return($nodes)
            '''
            nodes = await core.callStorm(q, opts=infork02)
            self.len(0, nodes)

            nodes = await core.nodes('meta:source:name=cpe.22.valid', opts=infork02)
            self.len(1, nodes)
            meta22valid = nodes[0]

            nodes = await core.nodes('meta:source:name=cpe.22.invalid', opts=infork02)
            self.len(1, nodes)
            meta22invalid = nodes[0]

            nodes = await core.nodes('meta:source:name=cpe.22.wasinvalid', opts=infork02)
            self.len(1, nodes)
            meta22wasinvalid = nodes[0]

            nodes = await core.nodes('meta:source:name=cpe.23.valid', opts=infork02)
            self.len(1, nodes)
            meta23valid = nodes[0]

            nodes = await core.nodes('meta:source:name=cpe.23.invalid', opts=infork02)
            self.len(1, nodes)
            meta23invalid = nodes[0]

            nodes = await core.nodes('meta:source:name=cpe.23.wasinvalid', opts=infork02)
            self.len(1, nodes)
            meta23wasinvalid = nodes[0]

            nodes = await core.nodes('risk:vuln', opts=infork02)
            self.len(1, nodes)
            riskvuln = nodes[0]

            nodes = await core.nodes('it:sec:cpe#test.cpe.23valid +#test.cpe.22invalid', opts=infork02)
            self.len(3, nodes)
            for node in nodes:

                self.true(node.get('_cpe22valid'))
                self.true(node.get('_cpe23valid'))
                self.eq(node.get('.seen'), (1577836800000, 1672531200001)) # .seen = (2020, 2023)
                self.isin('test.cpe.22valid', node.tags)
                self.isin('test.tagprop', node.tags)
                self.eq(['score'], node.getTagProps('test.tagprop'))
                self.eq(11, node.getTagProp('test.tagprop', 'score'))

                nodedata = await s_tests.alist(node.iterData())
                self.eq(nodedata, [('cpe22', 'wasinvalid'), ('cpe23', 'valid')])

                n1s = await s_tests.alist(node.iterEdgesN1())
                self.sorteq(n1s, [
                    ('refs', meta23valid.iden()),
                    ('refs', meta22wasinvalid.iden()),
                    ('refs', riskvuln.iden())
                ])

                for n in (meta23valid, meta22wasinvalid, riskvuln):
                    n2s = await s_tests.alist(n.iterEdgesN2())
                    self.isin(('refs', node.iden()), n2s)

                n2s = await s_tests.alist(node.iterEdgesN2())
                self.sorteq(n2s, [
                    ('seen', meta22invalid.iden()),
                    ('seen', meta22wasinvalid.iden()),
                    ('seen', meta23valid.iden())
                ])

                for n in (meta22invalid, meta22wasinvalid, meta23valid):
                    n1s = await s_tests.alist(n.iterEdgesN1())
                    self.isin(('seen', node.iden()), n1s)

            nodes = await core.nodes('it:sec:cpe#test.cpe.22valid +#test.cpe.23invalid', opts=infork02)
            self.len(4, nodes)
            for node in nodes:
                self.true(node.get('_cpe22valid'))
                self.true(node.get('_cpe23valid'))
                self.eq(node.get('.seen'), (1577836800000, 1704067200001)) # .seen = (2020, 2024)
                self.isin('test.cpe.23valid', node.tags)
                self.isin('test.tagprop', node.tags)
                self.eq(['score'], node.getTagProps('test.tagprop'))
                self.eq(11, node.getTagProp('test.tagprop', 'score'))

                nodedata = await s_tests.alist(node.iterData())
                self.eq(nodedata, [('cpe23', 'wasinvalid'), ('cpe22', 'valid')])

                n1s = await s_tests.alist(node.iterEdgesN1())
                self.sorteq(n1s, [
                    ('refs', meta22valid.iden()),
                    ('refs', meta23wasinvalid.iden()),
                    ('refs', riskvuln.iden())
                ])

                for n in (meta22valid, meta23wasinvalid, riskvuln):
                    n2s = await s_tests.alist(n.iterEdgesN2())
                    self.isin(('refs', node.iden()), n2s)

                n2s = await s_tests.alist(node.iterEdgesN2())
                self.sorteq(n2s, [
                    ('seen', meta23invalid.iden()),
                    ('seen', meta23wasinvalid.iden()),
                    ('seen', meta22valid.iden())
                ])

                for n in (meta23invalid, meta23wasinvalid, meta22valid):
                    n1s = await s_tests.alist(n.iterEdgesN1())
                    self.isin(('seen', node.iden()), n1s)

            # There should be nothing in the default view
            nodes = await core.nodes('.created')
            self.len(0, nodes)

        orig = s_spooled.Spooled.__anit__
        for maxval in (s_spooled.MAX_SPOOL_SIZE, 1):

            async def __anit__(self, dirn=None, size=s_spooled.MAX_SPOOL_SIZE, cell=None):
                await orig(self, dirn=dirn, size=maxval, cell=cell)

            with mock.patch('synapse.lib.spooled.Spooled.__anit__', __anit__):
                async with self.getRegrCore('model-cpe-migration') as core:
                    # Make sure the mock worked
                    migration = await s_modelrev.ModelMigration_0_2_31.anit(core, [])
                    self.eq(migration.nodes.size, maxval)
                    self.eq(migration.todos.size, maxval)

                    riskvuln = s_common.ehex(s_common.buid(('risk:vuln', s_common.guid(('risk', 'vuln')))))

                    views = {view.info.get('name'): view for view in core.listViews()}
                    self.len(5, views)

                    fork00 = views.get('fork00').iden
                    infork00 = {'view': fork00}

                    fork01 = views.get('fork01').iden
                    infork01 = {'view': fork01}

                    fork02 = views.get('fork02').iden
                    infork02 = {'view': fork02}

                    q = '''
                        $ret = ([])
                        for ($offs, $form, $valu, $sources) in $lib.model.migration.s.model_0_2_31.listNodes() {
                            $srcs = ([])
                            for $src in $lib.sorted($sources) { $srcs.append($src) }
                            $ret.append(($form, $valu, $srcs))
                        }
                        return($ret)
                    '''
                    nodelist = await core.callStorm(q)
                    expected = [
                        ('meta:seen', (
                                '008af0047a8350287cde7abe31a7c706',
                                ('it:sec:cpe', 'cpe:2.3:a:openbsd:openssh:7.4\r\n:*:*:*:*:*:*:*')
                            ),
                         (),
                        ),
                        ('meta:seen', (
                                'a7a4739e0a52674df0fa3a8226de0c3f',
                                ('it:sec:cpe', 'cpe:2.3:a:openbsd:openssh:7.4\r\n:*:*:*:*:*:*:*')
                            ),
                         (),
                        ),
                        ('meta:seen', (
                                '008af0047a8350287cde7abe31a7c706',
                                ('it:sec:cpe', 'cpe:2.3:a:%40ianwalter:merge:*:*:*:*:*:*:*:*')
                            ),
                         (),
                        ),
                        ('meta:seen', (
                                'a7a4739e0a52674df0fa3a8226de0c3f',
                                ('it:sec:cpe', 'cpe:2.3:a:%40ianwalter:merge:*:*:*:*:*:*:*:*')
                            ),
                         (),
                        ),
                        ('meta:seen', (
                                'a7a4739e0a52674df0fa3a8226de0c3f',
                                ('it:sec:cpe', 'cpe:2.3:h:d\\-link:dir\\-850l:*:*:*:*:*:*:*:*')
                            ),
                         (),
                        ),
                        ('meta:seen', (
                                'a7a4739e0a52674df0fa3a8226de0c3f',
                                ('it:sec:cpe', 'cpe:2.3:a:acurax:under_construction_%2f_maintenance_mode:-::~~~wordpress~~:*:*:*:*:*')
                            ),
                         (),
                        ),
                        ('it:sec:cpe',
                         'cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*',
                         tuple(sorted((source22, source23))),
                        ),
                        ('meta:seen', (
                                'a7a4739e0a52674df0fa3a8226de0c3f',
                                ('it:sec:cpe', 'cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*')
                            ),
                         (),
                        ),
                        ('meta:seen', (
                                '008af0047a8350287cde7abe31a7c706',
                                ('it:sec:cpe', 'cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*')
                            ),
                         (),
                        ),
                        ('meta:seen', (
                                'a7a4739e0a52674df0fa3a8226de0c3f',
                                ('it:sec:cpe', 'cpe:2.3:a:10web:social_feed_for_instagram:1.0.0::~~premium~wordpress~~:*:*:*:*:*')
                            ),
                         (),
                        ),
                        ('meta:seen', (
                                'a7a4739e0a52674df0fa3a8226de0c3f',
                                ('it:sec:cpe', 'cpe:2.3:o:zyxel:nas326_firmware:5.21%28aazf.14%29c0:*:*:*:*:*:*:*')
                            ),
                         (),
                        ),
                    ]
                    for item in expected:
                        self.isin(item, nodelist)

                    cpeidx = nodelist.index(
                        ('it:sec:cpe',
                         'cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*',
                         tuple(sorted((source22, source23)))
                        )
                    )
                    metaidx = nodelist.index(
                        ('meta:seen', (
                                'a7a4739e0a52674df0fa3a8226de0c3f',
                                ('it:sec:cpe', 'cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*')
                            ),
                         (),
                        )
                    )

                    q = '''
                        $ret = ([])
                        for ($offs, $form, $valu, $sources) in $lib.model.migration.s.model_0_2_31.listNodes(form=it:sec:cpe, source=$source22) {
                            $srcs = ([])
                            for $src in $lib.sorted($sources) { $srcs.append($src) }
                            $ret.append(($form, $valu, $srcs))
                        }
                        return($ret)
                    '''
                    opts = {'vars': {'source22': source22}}
                    nodelist = await core.callStorm(q, opts=opts)
                    self.len(1, nodelist)
                    self.eq(nodelist[0],
                        ('it:sec:cpe',
                         'cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*',
                         tuple(sorted((source22, source23))),
                        ),
                    )

                    msgs = await core.stormlist('$lib.model.migration.s.model_0_2_31.printNode((200))')
                    self.stormIsInWarn('Queued node with offset 200 not found.', msgs)

                    msgs = await core.stormlist('$lib.model.migration.s.model_0_2_31.repairNode((200), "")')
                    self.stormIsInWarn('Queued node with offset 200 not found.', msgs)

                    msgs = await core.stormlist(f'$lib.model.migration.s.model_0_2_31.printNode(({cpeidx}))')
                    self.stormHasNoWarnErr(msgs)

                    output = textwrap.dedent(f'''
                        it:sec:cpe='cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*'
                          layer: {fork03layr}
                          layer: {fork00layr}
                            :_cpe22valid = 0
                            :_cpe23valid = 0
                            .seen = (2020/01/01 00:00:00.000, 2021/01/01 00:00:00.000)
                            #test
                            #test.cpe
                            #test.cpe.ival = (2020/01/01 00:00:00.000, 2021/01/01 00:00:00.000)
                            #test.cpe.23invalid
                            #test.cpe.22invalid
                            #test.tagprop
                            #test.tagprop:score = 0
                          sources: ['008af0047a8350287cde7abe31a7c706', 'a7a4739e0a52674df0fa3a8226de0c3f']
                          refs:
                            layer: {fork01layr}
                              - it:prod:soft:cpe (iden: 9742664e24fe1a3a37d871b1f62af27453c2945b98f421d753db8436e9a44cc9)
                              - _ext:model:form:cpe (iden: 16e3289346a258c3e3073affad490c1d6ebf1d01295aacc489cdb24658ebc6e7)
                              - inet:flow:dst:cpes (iden: 7d4c31f1364aaf0b4cfaf4b57bb60157f2e86248391ce8ec75d6b7e3cd5f35b7)
                              - inet:flow:src:cpes (iden: 7d4c31f1364aaf0b4cfaf4b57bb60157f2e86248391ce8ec75d6b7e3cd5f35b7)
                              - meta:seen:node (iden: 81973208bc0f5b99250e4cda7889c66e0573c0573bc2a279083d23426ba3c74d) (read-only, repair separately)
                              - meta:seen:node (iden: 85bfc442d87a64a8e75d4ff2831281fb156317767612eef9b75c271ff162c4d9) (read-only, repair separately)
                            layer: {fork00layr}
                              - risk:vulnerable:node (iden: 5fddf1b5fa06aa8a39a1eb297712cecf9ca146764c4d6e5c79296b9e9978d2c3)
                          edges:
                            -(refs)> f0315900f365f45f2e027edc66ed8477d8661dad501d51f3ac8067c36565f07c
                            <(seen)- 051d93252abe655e43265b89149b6a2d5a8f5f2df33b56c986ab8671c081e394
                            <(seen)- 6db5f4049ac1916928f41cc5928fa60cd8fe80c453c6b2325324874a184e77da
                    ''')[1:-1]
                    self.stormIsInPrint(output, msgs)

                    oldcpe = 'cpe:2.3:a:openbsd:openssh:8.2p1 ubuntu-4ubuntu0.2:*:*:*:*:*:*:*'
                    newcpe = 'cpe:2.3:a:openbsd:openssh:8.2p1:*:*:*:*:*:*:*'

                    nodes = await core.nodes('_ext:model:form="22i-23i"', opts=infork01)
                    self.len(1, nodes)
                    self.none(nodes[0].get('cpe'))

                    nodes = await core.nodes(f'risk:vulnerable=(22invalid, 23invalid, (it:sec:cpe, "{oldcpe}"))', opts=infork00)
                    self.len(1, nodes)
                    self.none(nodes[0].get('node'))

                    nodes = await core.nodes('inet:flow=(flow, 22i, 23i)', opts=infork01)
                    self.len(1, nodes)
                    self.none(nodes[0].get('dst:cpes'))
                    self.notin(newcpe, nodes[0].get('src:cpes'))

                    msgs = await core.stormlist(f'$lib.model.migration.s.model_0_2_31.repairNode(({cpeidx}), "{newcpe}")')
                    self.stormHasNoWarnErr(msgs)

                    # Repair node should be idempotent
                    msgs = await core.stormlist(f'$lib.model.migration.s.model_0_2_31.repairNode(({cpeidx}), "{newcpe}", $lib.true)')
                    self.stormHasNoWarnErr(msgs)

                    nodes = await core.nodes('it:sec:cpe:vendor=openbsd +:version="8.2p1"', opts=infork00)
                    self.len(1, nodes)
                    self.false(nodes[0].get('_cpe22valid'))
                    self.false(nodes[0].get('_cpe23valid'))
                    self.eq(nodes[0].get('.seen'), (1577836800000, 1609459200000))
                    self.eq(nodes[0].get('edition'), '*')
                    self.eq(nodes[0].get('language'), '*')
                    self.eq(nodes[0].get('other'), '*')
                    self.eq(nodes[0].get('part'), 'a')
                    self.eq(nodes[0].get('product'), 'openssh')
                    self.eq(nodes[0].get('sw_edition'), '*')
                    self.eq(nodes[0].get('target_hw'), '*')
                    self.eq(nodes[0].get('target_sw'), '*')
                    self.eq(nodes[0].get('update'), '*')
                    self.eq(nodes[0].get('vendor'), 'openbsd')
                    self.eq(nodes[0].get('version'), '8.2p1')
                    self.eq(nodes[0].get('v2_2'), 'cpe:/a:openbsd:openssh:8.2p1')
                    self.isin('test.cpe.22invalid', nodes[0].tags)
                    self.isin('test.cpe.23invalid', nodes[0].tags)
                    self.isin('test.tagprop', nodes[0].tags)
                    self.eq(nodes[0].tagprops['test.tagprop'], {'score': 0})

                    edges = await s_tests.alist(nodes[0].iterEdgesN1())
                    self.len(1, edges)
                    self.eq(edges, [('refs', riskvuln)])

                    edges = await s_tests.alist(nodes[0].iterEdgesN2())
                    self.len(0, edges)

                    nodedata = await s_tests.alist(nodes[0].iterData())
                    self.eq(nodedata, [('cpe22', 'invalid'), ('cpe23', 'invalid')])

                    nodes = await core.nodes('it:sec:cpe:vendor=openbsd +:version="8.2p1"', opts=infork01)
                    self.len(1, nodes)

                    edges = await s_tests.alist(nodes[0].iterEdgesN1())
                    self.len(1, edges)
                    self.eq(edges, [('refs', riskvuln)])

                    edges = await s_tests.alist(nodes[0].iterEdgesN2())
                    self.len(2, edges)
                    self.sorteq(edges, [
                        ('seen', source22iden),
                        ('seen', source23iden),
                    ])

                    nodes = await core.nodes('_ext:model:form="22i-23i"', opts=infork01)
                    self.len(1, nodes)
                    self.eq(nodes[0].get('cpe'), newcpe)

                    nodes = await core.nodes(f'risk:vulnerable=(22invalid, 23invalid, (it:sec:cpe, "{oldcpe}"))', opts=infork00)
                    self.len(1, nodes)
                    self.eq(nodes[0].get('node'), ('it:sec:cpe', newcpe))

                    nodes = await core.nodes('inet:flow=(flow, 22i, 23i)', opts=infork01)
                    self.len(1, nodes)
                    self.isin(newcpe, nodes[0].get('dst:cpes'))
                    self.isin(newcpe, nodes[0].get('src:cpes'))

                    nodes = await core.nodes('it:sec:cpe:vendor=openbsd', opts=infork02)
                    self.len(2, nodes)
                    self.eq(nodes[0].get('v2_2'), 'cpe:/a:openbsd:openssh:8.2p1')
                    self.eq(nodes[1].get('v2_2'), 'cpe:/a:openbsd:openssh_server:7.4')

                    nodes = await core.nodes('it:sec:cpe:vendor="openbsd" +:version="8.2p1" -> meta:seen', opts=infork01)
                    self.len(0, nodes)

                    valu = ('a7a4739e0a52674df0fa3a8226de0c3f', ('it:sec:cpe', 'cpe:2.3:a:openbsd:openssh:8.2p1:*:*:*:*:*:*:*'))
                    iden = '81973208bc0f5b99250e4cda7889c66e0573c0573bc2a279083d23426ba3c74d'
                    q = f'$lib.model.migration.s.model_0_2_31.repairNode(({metaidx}), $valu, $lib.true)'

                    opts = {'vars': {'iden': iden, 'valu': valu}}
                    msgs = await core.stormlist(q, opts=opts)
                    self.stormHasNoWarnErr(msgs)

                    nodes = await core.nodes('it:sec:cpe:vendor="openbsd" +:version="8.2p1" -> meta:seen', opts=infork01)
                    self.len(1, nodes)
                    self.eq(nodes[0].get('source'), 'a7a4739e0a52674df0fa3a8226de0c3f')
                    self.eq(nodes[0].get('node'), ('it:sec:cpe', 'cpe:2.3:a:openbsd:openssh:8.2p1:*:*:*:*:*:*:*'))

                    # Check queue status after restoring three nodes
                    queues = await core.callStorm('return($lib.queue.list())')
                    [q.pop('meta') for q in queues]
                    self.len(1, queues)
                    self.eq(queues, (
                        {'name': 'model_0_2_31:nodes', 'size': 9, 'offs': 11},
                    ))

                    # There should be nothing in the default view
                    nodes = await core.nodes('.created')
                    self.len(0, nodes)

    async def test_modelrev_0_2_32(self):
        async with self.getRegrCore('model-0.2.32') as core:
            nodes = await core.nodes('transport:air:craft')
            self.eq('foo bar', nodes[0].get('model'))
            nodes = await core.nodes('transport:sea:vessel')
            self.eq('foo bar', nodes[0].get('model'))

    async def test_modelrev_0_2_33(self):
        async with self.getRegrCore('model-0.2.33') as core:
            nodes = await core.nodes('entity:name')
            self.len(1, nodes)
            self.eq('foo bar', nodes[0].repr())

    async def test_modelrev_0_2_34(self):
        async with self.getRegrCore('model-0.2.34') as core:
            nodes = await core.nodes('inet:email=visi+synapse@vertex.link')
            self.len(1, nodes)
            self.eq(nodes[0].get('user'), 'visi+synapse')
            self.eq(nodes[0].get('plus'), 'synapse')
            self.eq(nodes[0].get('base'), 'visi@vertex.link')
            self.len(1, await core.nodes('inet:email=visi+synapse@vertex.link :base -> inet:email +inet:email=visi@vertex.link'))

    async def test_modelrev_0_2_35(self):

        md5_00 = '86d3f3a95c324c9479bd8986968f4327'
        sha256 = 'c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4'

        t2019 = s_time.parse('2019')
        t2020 = s_time.parse('2020')
        t2021 = s_time.parse('2021')
        t2022 = s_time.parse('2022')
        t2026 = s_time.parse('2026')

        def select(nodes, formname):
            return sorted([k for k in nodes if k.form.name == formname], key=lambda x: x.ndef)

        async with self.getRegrCore('model-0.2.35', maxvers=(0, 2, 34)) as core:
            nodes = await core.nodes('.created')
            self.len(0, nodes)

            views = {view.info.get('name'): view for view in core.listViews()}
            self.len(3, views)

            fork00 = views.get('fork00').iden
            infork00 = {'view': fork00}

            fork01 = views.get('fork01').iden
            infork01 = {'view': fork01}

            q = '''
                .created
                for ($k, $v) in $node.data.list() {
                    $node.data.load($k)
                }
                | uniq
            '''
            nodes = await core.nodes(q, opts=infork00)
            self.len(29, nodes)

            self.sorteq(
                [k.ndef for k in nodes],
                [
                    ('_ext:model:form', 'invalid'),
                    ('_ext:model:form', 'valid'),
                    ('inet:client', badclient := 'tcp://::1'),
                    client00 := ('inet:client', 'tcp://[::1]'),
                    client01 := ('inet:client', 'tcp://[::1]:80'),
                    flow00 := ('inet:flow', s_common.guid(('regression', '0.2.35', 'client00', 'invalid'))),
                    flow01 := ('inet:flow', s_common.guid(('regression', '0.2.35', 'server00', 'invalid'))),
                    flow02 := ('inet:flow', s_common.guid(('regression', '0.2.35', 'client00', 'valid'))),
                    flow03 := ('inet:flow', s_common.guid(('regression', '0.2.35', 'client01', 'valid'))),
                    flow04 := ('inet:flow', s_common.guid(('regression', '0.2.35', 'server00', 'valid'))),
                    flow05 := ('inet:flow', s_common.guid(('regression', '0.2.35', 'server01', 'valid'))),
                    ('inet:server', badserver := 'tcp://::2'),
                    server00 := ('inet:server', 'tcp://[::2]'),
                    server01 := ('inet:server', 'tcp://[::2]:80'),
                    ('inet:tls:ja3:sample', badja3 := ('tcp://::1', md5_00)),
                    ja300 := ('inet:tls:ja3:sample', ('tcp://[::1]', md5_00)),
                    ja301 := ('inet:tls:ja3:sample', ('tcp://[::1]:80', md5_00)),
                    ('inet:tls:ja3s:sample', badja3s := ('tcp://::2', md5_00)),
                    ja3s00 := ('inet:tls:ja3s:sample', ('tcp://[::2]', md5_00)),
                    ja3s01 := ('inet:tls:ja3s:sample', ('tcp://[::2]:80', md5_00)),
                    ('inet:url', badurl := 'http://::3'),
                    url00 := ('inet:url', 'http://[::3]'),
                    url01 := ('inet:url', 'http://[::3]:80'),
                    ('inet:urlfile', badurlfile := ('http://::3', f'sha256:{sha256}')),
                    urlfile00 := ('inet:urlfile', ('http://[::3]', f'sha256:{sha256}')),
                    urlfile01 := ('inet:urlfile', ('http://[::3]:80', f'sha256:{sha256}')),
                    vuln00 := ('risk:vuln', s_common.guid(('regression', '0.2.35', 'url00', 'invalid'))),
                    vuln01 := ('risk:vuln', s_common.guid(('regression', '0.2.35', 'url00', 'valid'))),
                    vuln02 := ('risk:vuln', s_common.guid(('regression', '0.2.35', 'url01', 'valid')))
                ]
            )

            clients = select(nodes, 'inet:client')
            self.len(3, clients)
            self.eq(clients[2].ndef, client01)
            self.none(clients[2].get('port'))

            servers = select(nodes, 'inet:server')
            self.len(3, servers)
            self.eq(servers[2].ndef, server01)
            self.none(servers[2].get('port'))

        orig = s_spooled.Spooled.__anit__
        for maxval in (s_spooled.MAX_SPOOL_SIZE, 1):

            async def __anit__(self, dirn=None, size=s_spooled.MAX_SPOOL_SIZE, cell=None):
                await orig(self, dirn=dirn, size=maxval, cell=cell)

            with mock.patch('synapse.lib.spooled.Spooled.__anit__', __anit__):
                async with self.getRegrCore('model-0.2.35') as core:

                    # Make sure the mock worked
                    migration = await s_modelrev.ModelMigration_0_2_35.anit(core, [])
                    self.eq(migration.nodes.size, maxval)
                    self.eq(migration.todos.size, maxval)
                    nodes = await core.nodes('.created')
                    self.len(0, nodes)

                    views = {view.info.get('name'): view for view in core.listViews()}
                    self.len(3, views)

                    fork00 = views.get('fork00').iden
                    infork00 = {'view': fork00}

                    fork01 = views.get('fork01').iden
                    infork01 = {'view': fork01}

                    def fixed(node, nodedata):
                        # .seen times were extended out both directions
                        self.eq(node.get('.seen'), (t2019, t2022))

                        # _valid didn't get overwritten
                        self.eq(node.get('_valid'), 1)

                        # tag values were merged
                        self.eq(node.get('#test.foo00'), (t2019, t2022))
                        self.eq(node.get('#test.foo01'), (t2019, t2022))
                        self.eq(node.get('#test.foo02'), (t2020, t2026))
                        self.eq(node.get('#test.foo03'), (t2020, t2026))

                        # tagprop didn't get overwritten
                        self.eq(node.tagprops, {
                            'test.tagprop': {'score': 1},
                            'test.same': {'score': 10},
                        })

                        # tags merged
                        self.isin('test.valid', node.tags)
                        self.isin('test.invalid', node.tags)

                        # nodedata has stored conflicts
                        self.eq(node.nodedata, {
                            'addr': 'valid',
                            'same': 'same',
                            'only': 'value',
                            'model_0_2_35': nodedata,
                        })

                    def control(node):
                        self.eq(node.get('.seen'), (t2020, t2021))
                        self.eq(node.get('_valid'), 1)
                        self.eq(node.tagprops.get('test.tagprop'), {'score': 1})
                        self.isin('test.valid', node.tags)
                        self.notin('test.invalid', node.tags)
                        self.eq(node.get('#test.foo00'), (t2020, t2021))
                        self.eq(node.get('#test.foo01'), (t2019, t2022))
                        self.eq(node.get('#test.foo02'), (t2020, t2026))
                        self.eq(node.get('#test.foo03'), (None, None))
                        self.eq(node.nodedata, {'addr': 'valid', 'same': 'same'})

                    q = '''
                        .created
                        for ($k, $v) in $node.data.list() {
                            $node.data.load($k)
                        }
                        | uniq
                    '''
                    nodes = await core.nodes(q, opts=infork00)
                    self.len(23, nodes)

                    nodedata = {
                        badclient: {
                            'nodedata': {'addr': 'invalid'},
                            'props': {'_valid': 0},
                            'tagprops': {'test.tagprop': {'score': 0}}
                        }
                    }
                    clients = select(nodes, 'inet:client')
                    self.eq([k.ndef for k in clients], [client00, client01])
                    fixed(clients[0], nodedata)
                    control(clients[1])
                    self.eq(clients[1].get('port'), 80)

                    nodedata = {
                        badserver: {
                            'nodedata': {'addr': 'invalid'},
                            'props': {'_valid': 0},
                            'tagprops': {'test.tagprop': {'score': 0}}
                        }
                    }
                    servers = select(nodes, 'inet:server')
                    self.eq([k.ndef for k in servers], [server00, server01])
                    fixed(servers[0], nodedata)
                    control(servers[1])
                    self.eq(servers[1].get('port'), 80)

                    nodedata = {
                        badurl: {
                            'nodedata': {'addr': 'invalid'},
                            'props': {
                                '_valid': 0,
                                'base': badurl,
                            },
                            'tagprops': {'test.tagprop': {'score': 0}}
                        }
                    }
                    urls = select(nodes, 'inet:url')
                    self.eq([k.ndef for k in urls], [url00, url01])
                    fixed(urls[0], nodedata)
                    control(urls[1])

                    nodedata = {
                        badja3: {
                            'nodedata': {'addr': 'invalid'},
                            'props': {'_valid': 0},
                            'tagprops': {'test.tagprop': {'score': 0}}
                        }
                    }
                    ja3s = select(nodes, 'inet:tls:ja3:sample')
                    self.eq([k.ndef for k in ja3s], [ja300, ja301])
                    fixed(ja3s[0], nodedata)
                    control(ja3s[1])

                    nodedata = {
                        badja3s: {
                            'nodedata': {'addr': 'invalid'},
                            'props': {'_valid': 0},
                            'tagprops': {'test.tagprop': {'score': 0}}
                        }
                    }
                    ja3ss = select(nodes, 'inet:tls:ja3s:sample')
                    self.eq([k.ndef for k in ja3ss], [ja3s00, ja3s01])
                    fixed(ja3ss[0], nodedata)
                    control(ja3ss[1])

                    nodedata = {
                        badurlfile: {
                            'nodedata': {'addr': 'invalid'},
                            'props': {'_valid': 0},
                            'tagprops': {'test.tagprop': {'score': 0}}
                        }
                    }
                    urlfiles = select(nodes, 'inet:urlfile')
                    self.eq([k.ndef for k in urlfiles], [urlfile00, urlfile01])
                    fixed(urlfiles[0], nodedata)
                    control(urlfiles[1])

                    # check edges were moved correctly
                    nodes = await core.nodes('meta:source=(regression, 0.2.35, invalid) -(seen)> *', opts=infork00)
                    self.len(10, nodes)
                    self.sorteq(
                        [k.ndef for k in nodes],
                        [
                            ('_ext:model:form', 'invalid'),
                            client00,
                            flow00, flow01,
                            server00,
                            ja300,
                            ja3s00,
                            url00,
                            urlfile00,
                            vuln00,
                        ]
                    )

                    # check old edges didn't change
                    nodes = await core.nodes('meta:source=(regression, 0.2.35, valid) -(seen)> *', opts=infork00)
                    self.len(19, nodes)
                    self.sorteq(
                        [k.ndef for k in nodes],
                        [
                            ('_ext:model:form', 'valid'),
                            client00, client01,
                            flow02, flow03, flow04, flow05,
                            server00, server01,
                            ja300, ja301,
                            ja3s00, ja3s01,
                            url00, url01,
                            urlfile00, urlfile01,
                            vuln01, vuln02,
                        ]
                    )

                    # property migration check
                    nodes = await core.nodes('_ext:model:form=invalid -> * | uniq', opts=infork00)
                    self.len(6, nodes)
                    self.sorteq(
                        [k.ndef for k in nodes],
                        [
                            client00,
                            server00,
                            ja300,
                            ja3s00,
                            url00,
                            urlfile00,
                        ]
                    )

                    nodes = await core.nodes('_ext:model:form=valid -> * | uniq', opts=infork00)
                    self.len(12, nodes)
                    self.sorteq(
                        [k.ndef for k in nodes],
                        [
                            client00, client01,
                            server00, server01,
                            ja300, ja301,
                            ja3s00, ja3s01,
                            url00, url01,
                            urlfile00, urlfile01,
                        ]
                    )

                    q = '''
                        inet:client inet:server
                        for ($k, $v) in $node.data.list() {
                            $node.data.load($k)
                        }
                        | uniq
                    '''
                    nodes = await core.nodes(q, opts=infork01)
                    self.len(4, nodes)

                    nodedata = {
                        badclient: {
                            'nodedata': {'addr': 'invalid'},
                            'props': {'_valid': 0},
                            'tagprops': {'test.tagprop': {'score': 0}}
                        }
                    }
                    clients = select(nodes, 'inet:client')
                    self.eq([k.ndef for k in clients], [client00, client01])
                    fixed(clients[0], nodedata)
                    self.none(clients[0].get('port'))
                    control(clients[1])

                    nodedata = {
                        badserver: {
                            'nodedata': {'addr': 'invalid'},
                            'props': {'_valid': 0},
                            'tagprops': {'test.tagprop': {'score': 0}}
                        }
                    }
                    servers = select(nodes, 'inet:server')
                    self.eq([k.ndef for k in servers], [server00, server01])
                    fixed(servers[0], nodedata)
                    self.none(servers[0].get('port'))
                    control(servers[1])

                # A node reached by paths of different lengths has its references collected once
                async with self.getTestCore() as core:

                    async def mkedge(form, n1, n2):
                        opts = {'vars': {'n1': n1, 'n2': n2}}
                        return (await core.nodes(f'[{form}=($n1, $n2)]', opts=opts))[0]

                    # q refers to both anode and m, so it is reached again once m's references are collected
                    anode = (await core.nodes('[it:dev:str=a]'))[0]
                    m = await mkedge('edge:refs', anode.ndef, ('it:dev:str', 'm'))
                    q = await mkedge('edge:has', anode.ndef, m.ndef)
                    s = await mkedge('edge:refs', q.ndef, ('it:dev:str', 's'))

                    layer = core.getLayer()
                    migration = await s_modelrev.ModelMigration_0_2_35.anit(core, [layer])
                    self.eq(migration.nodes.size, maxval)

                    await migration.todos.add(('getvalu', (anode.buid, True)))
                    await migration._collectReferences()

                    def refsof(node):
                        refs = migration.nodes.get(node.buid)['refs'].get(layer.iden, ())
                        return sorted(iden for iden, info in refs)

                    self.eq(sorted([m.iden(), q.iden()]), refsof(anode))
                    self.eq([q.iden()], refsof(m))
                    self.eq([s.iden()], refsof(q))
                    self.eq([], refsof(s))

    async def test_modelrev_0_2_36(self):
        async with self.getRegrCore('model-0.2.36') as core:
            nodes = await core.nodes('econ:pay:pan=4024007150779444')
            self.len(1, nodes)
            self.eq(4, nodes[0].get('mii'))
            self.eq(402400, nodes[0].get('iin'))

    async def test_modelrev_0_2_37(self):

        badbic = 'DEUTDEFFXXXXX'
        forkbic = 'BNPAFRPPXXXjunk'
        badrtn = '1234567890'
        badiban = 'GB29NWBK60161331926819!!'

        # the pre-migration regexes were anchored only at the start, so they
        # accepted trailing characters after an otherwise valid value.
        async with self.getRegrCore('model-0.2.37', maxvers=(0, 2, 36)) as core:

            views = {view.info.get('name'): view for view in core.listViews()}
            self.len(2, views)
            infork = {'view': views.get('fork00').iden}

            self.sorteq(('DEUTDEFFXXX', badbic, 'TRWIBEB1XXXjunk'),
                        [k.ndef[1] for k in await core.nodes('econ:bank:swift:bic')])

            self.sorteq(('DEUTDEFFXXX', badbic, forkbic, 'TRWIBEB1XXXjunk'),
                        [k.ndef[1] for k in await core.nodes('econ:bank:swift:bic', opts=infork)])

            self.sorteq(('123456789junk', '987654321', badrtn),
                        [k.ndef[1] for k in await core.nodes('econ:bank:aba:rtn')])

            self.sorteq(('VV09WootWoot', badiban),
                        [k.ndef[1] for k in await core.nodes('econ:bank:iban')])

            nodes = await core.nodes('econ:bank:account')
            self.len(1, nodes)
            self.eq(badrtn, nodes[0].get('aba:rtn'))
            self.eq(badiban, nodes[0].get('iban'))

            self.len(1, await core.nodes('meta:seen'))

        async with self.getRegrCore('model-0.2.37') as core:

            self.ge(await core.getLayer().getModelVers(), (0, 2, 37))

            views = {view.info.get('name'): view for view in core.listViews()}
            infork = {'view': views.get('fork00').iden}

            nodes = await core.nodes('econ:bank:swift:bic')
            self.eq([('econ:bank:swift:bic', 'DEUTDEFFXXX')], [k.ndef for k in nodes])
            self.nn(nodes[0].get('business'))

            # the invalid BIC in the forked view is migrated out of its own layer
            self.eq([('econ:bank:swift:bic', 'DEUTDEFFXXX')],
                    [k.ndef for k in await core.nodes('econ:bank:swift:bic', opts=infork)])

            self.eq([('econ:bank:aba:rtn', '987654321')],
                    [k.ndef for k in await core.nodes('econ:bank:aba:rtn')])

            self.eq([('econ:bank:iban', 'VV09WootWoot')],
                    [k.ndef for k in await core.nodes('econ:bank:iban')])

            # neither referring property is read-only, so the account survives with
            # the properties deleted rather than being removed along with them
            nodes = await core.nodes('econ:bank:account')
            self.len(1, nodes)
            self.none(nodes[0].get('aba:rtn'))
            self.none(nodes[0].get('iban'))
            self.eq('12345', nodes[0].get('number'))

            # nodes referenced by a removed node are not removed along with it
            self.len(3, await core.nodes('ou:org'))
            self.len(1, await core.nodes('inet:fqdn=vertex.link'))
            self.len(0, await core.nodes('inet:fqdn=vertex.link <(refs)- *'))

            items = [item async for item in core.coreQueueGets('model_0_2_37:nodes', 0, cull=False, wait=False)]
            self.len(7, items)

            byvalu = {item.get('formvalu'): item for _, item in items
                      if item.get('formname') != 'meta:seen'}
            self.sorteq((badbic, badiban, badrtn, forkbic, '123456789junk', 'TRWIBEB1XXXjunk'),
                        byvalu.keys())
            self.eq('econ:bank:swift:bic', byvalu.get(forkbic).get('formname'))
            self.eq('econ:bank:aba:rtn', byvalu.get(badrtn).get('formname'))
            self.eq('econ:bank:iban', byvalu.get(badiban).get('formname'))

            # the referring node is recorded, along with the property which
            # pointed at it, so an operator can repair it
            acctiden = s_common.ehex((await core.nodes('econ:bank:account'))[0].buid)

            def refsof(valu):
                reflists = list(byvalu.get(valu).get('refs').values())
                self.len(1, reflists)
                return {info[:2]: iden for (iden, info) in reflists[0]}

            self.eq({('econ:bank:account', 'aba:rtn'): acctiden}, refsof(badrtn))
            self.eq({}, byvalu.get('123456789junk').get('refs'))

            # meta:seen:node is a read-only ndef, so the meta:seen node referencing
            # the invalid IBAN is removed along with it and queued under its own
            # record rather than being left as a dangling reference
            ibanrefs = refsof(badiban)
            self.eq(acctiden, ibanrefs.get(('econ:bank:account', 'iban')))
            self.isin(('meta:seen', 'node'), ibanrefs)

            self.len(0, await core.nodes('meta:seen'))

            seen = [item for _, item in items if item.get('formname') == 'meta:seen']
            self.len(1, seen)
            self.eq(('9e9a0e4d3e2b4b1e8f0a1c2d3e4f5a6b', ('econ:bank:iban', badiban)),
                    seen[0].get('formvalu'))

            # the cascade does not reach the source the meta:seen pointed at
            self.len(1, await core.nodes('meta:source'))

            # the queue filters by form, which a single form migration cannot use
            q = '''
                $ret = ([])
                for $entry in $lib.model.migration.s.model_0_2_37.listNodes(form=econ:bank:aba:rtn) {
                    $ret.append($entry)
                }
                return($ret)
            '''
            self.eq(((0, 'econ:bank:aba:rtn', badrtn, ()),
                     (1, 'econ:bank:aba:rtn', '123456789junk', ())),
                    await core.callStorm(q))

            msgs = await core.stormlist('$lib.model.migration.s.model_0_2_37.printNode((2))')
            self.stormIsInPrint(f'econ:bank:iban={badiban!r}', msgs)
            self.stormIsInPrint('econ:bank:account:iban', msgs)
            self.stormIsInPrint('meta:seen:node', msgs)
            self.stormIsInPrint('(read-only, repair separately)', msgs)

            # repairing re-creates the node and re-points the account which
            # referenced it, which is the whole reason the refs are recorded
            q = '$lib.model.migration.s.model_0_2_37.repairNode((0), "123456789", (true))'
            msgs = await core.stormlist(q)
            self.stormIsInPrint(f'Repairing node at offset 0 from {badrtn} -> 123456789', msgs)

            self.sorteq(('123456789', '987654321'),
                        [k.ndef[1] for k in await core.nodes('econ:bank:aba:rtn')])

            nodes = await core.nodes('econ:bank:account')
            self.len(1, nodes)
            self.eq('123456789', nodes[0].get('aba:rtn'))
            self.none(nodes[0].get('iban'))

            items = [item async for item in core.coreQueueGets('model_0_2_37:nodes', 0, cull=False, wait=False)]
            self.len(6, items)

        # spilled working sets visit nodes in a different order but remove the same nodes
        orig = s_spooled.Spooled.__anit__

        async def __anit__(self, dirn=None, size=s_spooled.MAX_SPOOL_SIZE, cell=None):
            await orig(self, dirn=dirn, size=1, cell=cell)

        with mock.patch('synapse.lib.spooled.Spooled.__anit__', __anit__):
            async with self.getRegrCore('model-0.2.37') as core:
                migration = await s_modelrev.ModelMigration_0_2_37.anit(core, [])
                self.eq(migration.nodes.size, 1)
                self.eq(migration.todos.size, 1)

                self.ge(await core.getLayer().getModelVers(), (0, 2, 37))

                self.eq([('econ:bank:swift:bic', 'DEUTDEFFXXX')],
                        [k.ndef for k in await core.nodes('econ:bank:swift:bic')])
                self.eq([('econ:bank:aba:rtn', '987654321')],
                        [k.ndef for k in await core.nodes('econ:bank:aba:rtn')])
                self.eq([('econ:bank:iban', 'VV09WootWoot')],
                        [k.ndef for k in await core.nodes('econ:bank:iban')])

                items = [item async for item in core.coreQueueGets('model_0_2_37:nodes', 0, cull=False, wait=False)]
                self.len(7, items)
                self.sorteq((badbic, badiban, badrtn, forkbic, '123456789junk', 'TRWIBEB1XXXjunk'),
                            [item.get('formvalu') for _, item in items if item.get('formname') != 'meta:seen'])

        # the helpers report cleanly on a Cortex which never had anything to migrate
        async with self.getTestCore() as core:

            msgs = await core.stormlist('''
                for $entry in $lib.model.migration.s.model_0_2_37.listNodes() { $lib.print($entry) }
            ''')
            self.stormIsInPrint('Queue model_0_2_37:nodes not found, no nodes to list.', msgs)

            msgs = await core.stormlist('$lib.model.migration.s.model_0_2_37.printNode((0))')
            self.stormIsInPrint('Queue model_0_2_37:nodes not found, no nodes to print.', msgs)

            msgs = await core.stormlist('$lib.model.migration.s.model_0_2_37.repairNode((0), newp)')
            self.stormIsInPrint('Queue model_0_2_37:nodes not found, no nodes to repair.', msgs)

            # the quarantined record carries everything needed to rebuild the node
            item = byvalu.get(badbic)
            self.eq('econ:bank:swift:bic', item.get('formname'))

            # the node has data in the base layer and in the fork's own layer, so
            # the record carries a sode and nodedata for each. The fork layer holds
            # no primary value for it, which is why the migration tolerates a sode
            # without one.
            sodes = item.get('sodes')
            self.len(2, sodes)

            props, tags = {}, {}
            for sode in sodes.values():
                props.update(sode.get('props') or {})
                tags.update(sode.get('tags') or {})

            self.sorteq(('business', 'office'), props.keys())
            self.isin('some.tag', tags)
            self.isin('fork.only', tags)

            nodedata = {}
            for pairs in item.get('nodedata').values():
                nodedata.update(dict(pairs))

            self.eq({'woot': 'hehe', 'forkdata': 'yep'}, nodedata)
            self.eq((('refs', s_common.ehex(s_common.buid(('inet:fqdn', 'vertex.link')))),),
                    list(item.get('n1edges').values())[0])

    async def test_modelrev_0_2_38(self):

        aregex = 'inet:url~="^(?!file:)(?:(?!://).)*:////"'

        collapsed = ('http://foo.com/x', 'https://1.2.3.4:81/x', 'smb://s', 'http://foo.com', 'http://exists.com/y')
        moved = ('file:///foo?x=http://a', 'file://1.2.3.4@80/t.htm', 'file://host@SSL@443/x',
                 'file://u@host@80/x', 'file://host@SSL/x')
        fixprops = ('http://foo.com/r?u=https:////evil.com/x', 'http://foo.com/r?u=https://u@evil.com/x',
                    'file:///x', 'https://login.example.net#first.last@example.com', 'https://a.example#u:p@b.example')
        untouched = ('http://u:p@foo.com/x', 'file:////host/share/x', 'file:////host2/share/x',
                     'https://good.com/x', 'git+ssh://vertex.link/x', 'chrome-extension://vertex.link/x',
                     'file://user@host.vertex.link/share/x')

        queued = (
            'c:////spam////eggs',
            'dvdnav:////dev/sr1',
            'a:b:////foo.com/x',
            'x?y:////h/s',
            'smb:///.//c:////spam////eggs',
            '//www.example.com/submit?url=https://example.org/x',
            '/share?u=http://example.net/a',
            'www.example.com/submit?url=https://example.org/x',
            'mailto:visi@vertex.link?x=http://example.net',
            '1http://example.com',
            'file://user@/x',
            'http://u:pa#ss@b.example/x',
        )

        # the cortex was generated by the pre-2.258.0 normalizer with asserts stripped
        async with self.getRegrCore('model-0.2.38', maxvers=(0, 2, 37)) as core:

            views = {view.info.get('name'): view for view in core.listViews()}
            self.len(3, views)
            infork = {'view': views.get('fork00').iden}
            inro = {'view': views.get('roview').iden}

            self.len(9, await core.nodes(aregex))
            self.len(10, await core.nodes(aregex, opts=infork))
            self.len(1, await core.nodes(aregex, opts=inro))
            self.len(3, await core.nodes('inet:url:proto~="://"'))

            nodes = await core.nodes('inet:url="http://foo.com/r?u=https:////evil.com/x"')
            self.eq('http://foo.com/r?u=https', nodes[0].get('proto'))
            self.eq('evil.com', nodes[0].get('fqdn'))

            # the WebDAV port was stored as an IPv4 host, and the real host as :user
            nodes = await core.nodes('inet:url="file://1.2.3.4@0.0.0.80/t.htm"')
            self.eq('1.2.3.4', nodes[0].get('user'))
            self.eq(80, nodes[0].get('ipv4'))
            self.len(1, await core.nodes('inet:url="file://host@SSL@0.0.1.187/x"'))

            nodes = await core.nodes('inet:url="https://login.example.net#first.last@example.com"')
            self.eq('login.example.net#first.last', nodes[0].get('user'))
            self.eq('example.com', nodes[0].get('fqdn'))

            self.true(views.get('roview').layers[0].readonly)

            ctrlcreated = (await core.nodes('inet:url="file://user@host.vertex.link/share/x"'))[0].get('.created')
            destcreated = (await core.nodes('inet:url=http://exists.com/y'))[0].get('.created')
            self.nn(ctrlcreated)
            self.nn(destcreated)

        async with self.getRegrCore('model-0.2.38') as core:

            self.ge(await core.getLayer().getModelVers(), (0, 2, 38))

            views = {view.info.get('name'): view for view in core.listViews()}
            infork = {'view': views.get('fork00').iden}
            inro = {'view': views.get('roview').iden}

            # nothing the old normalizers accepted is left in any layer
            for opts in (None, infork, inro):
                self.len(0, await core.nodes(aregex, opts=opts))
                self.len(0, await core.nodes('inet:url:proto~="://"', opts=opts))
                for node in await core.nodes('inet:url', opts=opts):
                    valu = node.ndef[1]
                    self.eq(valu, core.model.type('inet:url').norm(valu)[0])
                    self.true(s_inet.schemere.fullmatch(node.get('proto')))

                    # .created is read-only but not derived from the value, so a moved or
                    # re-normalized node must keep it
                    self.nn(node.get('.created'))

            self.sorteq(collapsed + moved + fixprops + untouched,
                        [k.ndef[1] for k in await core.nodes('inet:url')])

            self.sorteq(collapsed + moved + fixprops + untouched + ('https://fork.com/x',),
                        [k.ndef[1] for k in await core.nodes('inet:url', opts=infork)])

            # the read-only layer is migrated, and stays read-only
            nodes = await core.nodes('inet:url', opts=inro)
            self.eq(['https://ro.com/x'], [k.ndef[1] for k in nodes])
            self.nn(nodes[0].getTag('ro.tag'))
            self.eq('ro.com', nodes[0].get('fqdn'))
            self.true(views.get('roview').layers[0].readonly)

            # a collapsed node keeps its tags, tag properties, nodedata and edges, and
            # gets the properties of its new value
            nodes = await core.nodes('inet:url=http://foo.com/x')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('rep.test'))
            self.eq(10, nodes[0].getTagProp('rep.test', 'score'))
            self.eq('hehe', await nodes[0].getData('woot'))
            self.eq('http://foo.com/x', nodes[0].get('base'))
            self.eq('foo.com', nodes[0].get('fqdn'))
            self.eq(80, nodes[0].get('port'))
            self.len(1, await core.nodes('inet:url=http://foo.com/x <(refs)- meta:source'))
            self.len(1, await core.nodes('inet:url=http://foo.com/x -(refs)> inet:fqdn=vertex.link'))

            # state held only in the fork's own layer follows the node
            nodes = await core.nodes('inet:url=http://foo.com/x', opts=infork)
            self.nn(nodes[0].getTag('fork.only'))
            self.eq('yep', await nodes[0].getData('forkdata'))
            self.none((await core.nodes('inet:url=http://foo.com/x'))[0].getTag('fork.only'))

            nodes = await core.nodes('inet:url=https://1.2.3.4:81/x')
            self.eq(0x01020304, nodes[0].get('ipv4'))
            self.eq(81, nodes[0].get('port'))

            nodes = await core.nodes('inet:url=http://foo.com')
            self.eq('http://foo.com', nodes[0].get('base'))

            # scalar, array and read-only comp references follow the moved node
            nodes = await core.nodes('media:news:title="scalar ref"')
            self.eq('http://foo.com/x', nodes[0].get('url'))

            nodes = await core.nodes('it:sec:cve=CVE-2026-12067')
            self.sorteq(('http://foo.com/x', 'https://good.com/x'), nodes[0].get('references'))

            # a comp with a field of another type keeps that field
            nodes = await core.nodes('inet:urlfile')
            self.len(1, nodes)
            self.eq('http://foo.com/x', nodes[0].get('url'))
            self.nn(nodes[0].get('file'))
            self.eq(nodes[0].ndef[1][1], nodes[0].get('file'))

            # comps are renamed, including one which embeds the same bad URL twice
            # and one which embeds two different bad URLs
            self.sorteq((('http://foo.com/x', 'https://good.com/x'),
                         ('http://foo.com/x', 'http://foo.com/x'),
                         ('http://foo.com/x', 'smb://s')),
                        [k.ndef[1] for k in await core.nodes('inet:urlredir')])

            nodes = await core.nodes('inet:urlredir=(http://foo.com/x, https://good.com/x)')
            self.nn(nodes[0].getTag('redir.one'))
            self.eq('http://foo.com/x', nodes[0].get('src'))
            self.eq('foo.com', nodes[0].get('src:fqdn'))

            # a node which collapses onto an existing node is merged into it, the
            # existing node keeps its own values, and the conflicts are recorded
            nodes = await core.nodes('inet:url=http://exists.com/y')
            self.len(1, nodes)
            self.nn(nodes[0].getTag('existing'))
            self.eq(7, nodes[0].getTagProp('rep.test', 'score'))
            self.eq('good', await nodes[0].getData('woot'))
            self.eq({'http:////exists.com/y': {'tagprops': {'rep.test': {'score': 5}}, 'nodedata': {'woot': 'bad'}}},
                    await nodes[0].getData('model_0_2_38'))

            # a valid value whose properties came from an embedded URL is re-normalized
            # in place, including deleting a property the new value does not have
            for valu in fixprops[:2]:
                nodes = await core.nodes('inet:url=$valu', opts={'vars': {'valu': valu}})
                self.eq('http', nodes[0].get('proto'))
                self.eq('foo.com', nodes[0].get('fqdn'))
                self.eq('/r', nodes[0].get('path'))
                self.eq('http://foo.com/r', nodes[0].get('base'))
                self.eq(80, nodes[0].get('port'))
                self.none(nodes[0].get('user'))

            nodes = await core.nodes('inet:url="http://u:p@foo.com/x"')
            self.eq('u', nodes[0].get('user'))
            self.eq('p', nodes[0].get('passwd'))

            # a # ends the host, so the userinfo it was taken for is dropped
            nodes = await core.nodes('inet:url="https://login.example.net#first.last@example.com"')
            self.eq('login.example.net', nodes[0].get('fqdn'))
            self.none(nodes[0].get('user'))

            nodes = await core.nodes('inet:url="https://a.example#u:p@b.example"')
            self.eq('a.example', nodes[0].get('fqdn'))
            self.none(nodes[0].get('user'))
            self.none(nodes[0].get('passwd'))

            # an empty userinfo no longer sets an empty :user
            nodes = await core.nodes('inet:url="file:///x"')
            self.none(nodes[0].get('user'))

            # a WebDAV port stored as an IPv4 host is moved back to a port, and the
            # host is no longer taken for :user
            nodes = await core.nodes('inet:url="file://1.2.3.4@80/t.htm"')
            self.eq(0x01020304, nodes[0].get('ipv4'))
            self.eq(80, nodes[0].get('port'))
            self.none(nodes[0].get('user'))

            for valu in ('file://host@SSL@443/x', 'file://host@SSL/x'):
                nodes = await core.nodes('inet:url=$valu', opts={'vars': {'valu': valu}})
                self.eq('host', nodes[0].get('fqdn'))
                self.eq(443, nodes[0].get('port'))
                self.none(nodes[0].get('user'))

            nodes = await core.nodes('inet:url="file://u@host@80/x"')
            self.eq('u', nodes[0].get('user'))
            self.eq('host', nodes[0].get('fqdn'))
            self.eq(80, nodes[0].get('port'))

            # userinfo with a real host is valid and left alone
            nodes = await core.nodes('inet:url="file://user@host.vertex.link/share/x"')
            self.eq('user', nodes[0].get('user'))
            self.eq('host.vertex.link', nodes[0].get('fqdn'))
            self.eq(ctrlcreated, nodes[0].get('.created'))

            # the node merged into keeps its own .created
            nodes = await core.nodes('inet:url=http://exists.com/y')
            self.eq(destcreated, nodes[0].get('.created'))

            self.len(0, await core.nodes('inet:url:user~="#"'))

            # references to removed nodes are cleared or removed with them
            nodes = await core.nodes('media:news:title="queued ref"')
            self.none(nodes[0].get('url'))
            nodes = await core.nodes('media:news:title="noscheme ref"')
            self.none(nodes[0].get('url'))

            items = [item async for item in core.coreQueueGets('model_0_2_38:nodes', 0, cull=False, wait=False)]
            self.len(13, items)

            byvalu = {item.get('formvalu'): (offs, item) for offs, item in items}
            self.eq(set(queued) | {('c:////spam////eggs', 'https://good.com/x')}, set(byvalu.keys()))

            offs, item = byvalu.get(('c:////spam////eggs', 'https://good.com/x'))
            self.eq('inet:urlredir', item.get('formname'))

            # the referring nodes are recorded so an operator can repair them
            offs, item = byvalu.get('c:////spam////eggs')
            refs = [info[:2] for reflist in item.get('refs').values() for (iden, info) in reflist]
            self.sorteq((('inet:urlredir', 'src'), ('media:news', 'url')), refs)

            q = '''
                $ret = ([])
                for $entry in $lib.model.migration.s.model_0_2_38.listNodes(form=inet:urlredir) {
                    $ret.append($entry)
                }
                return($ret)
            '''
            self.eq(((byvalu.get(('c:////spam////eggs', 'https://good.com/x'))[0], 'inet:urlredir',
                      ('c:////spam////eggs', 'https://good.com/x'), ()),),
                    await core.callStorm(q))

            offs, item = byvalu.get('c:////spam////eggs')
            msgs = await core.stormlist(f'$lib.model.migration.s.model_0_2_38.printNode(({offs}))')
            self.stormIsInPrint("inet:url='c:////spam////eggs'", msgs)
            self.stormIsInPrint('media:news:url', msgs)
            self.stormIsInPrint('(read-only, repair separately)', msgs)

            # a quarantined node can be restored under a corrected value
            offs, item = byvalu.get('/share?u=http://example.net/a')
            q = f'$lib.model.migration.s.model_0_2_38.repairNode(({offs}), "http://example.net/a", (true))'
            msgs = await core.stormlist(q)
            self.stormIsInPrint(f'Repairing node at offset {offs}', msgs)

            nodes = await core.nodes('inet:url=http://example.net/a')
            self.len(1, nodes)
            self.eq('example.net', nodes[0].get('fqdn'))

            items = [item async for item in core.coreQueueGets('model_0_2_38:nodes', 0, cull=False, wait=False)]
            self.len(12, items)

        # spilled working sets hold tuples and visit nodes in a different order, but
        # migrate the same nodes
        orig = s_spooled.Spooled.__anit__

        async def __anit__(self, dirn=None, size=s_spooled.MAX_SPOOL_SIZE, cell=None):
            await orig(self, dirn=dirn, size=1, cell=cell)

        with mock.patch('synapse.lib.spooled.Spooled.__anit__', __anit__):
            async with self.getRegrCore('model-0.2.38') as core:

                migration = await s_modelrev.ModelMigration_0_2_38.anit(core, [])
                self.eq(migration.nodes.size, 1)
                self.eq(migration.todos.size, 1)

                self.sorteq(collapsed + moved + fixprops + untouched,
                            [k.ndef[1] for k in await core.nodes('inet:url')])

                self.sorteq((('http://foo.com/x', 'https://good.com/x'),
                             ('http://foo.com/x', 'http://foo.com/x'),
                             ('http://foo.com/x', 'smb://s')),
                            [k.ndef[1] for k in await core.nodes('inet:urlredir')])

                nodes = await core.nodes('media:news:title="scalar ref"')
                self.eq('http://foo.com/x', nodes[0].get('url'))

                nodes = await core.nodes('inet:url=http://exists.com/y')
                self.eq({'http:////exists.com/y': {'tagprops': {'rep.test': {'score': 5}}, 'nodedata': {'woot': 'bad'}}},
                        await nodes[0].getData('model_0_2_38'))

                items = [item async for _, item in core.coreQueueGets('model_0_2_38:nodes', 0, cull=False, wait=False)]
                self.eq(set(queued) | {('c:////spam////eggs', 'https://good.com/x')},
                        {item.get('formvalu') for item in items})

        # the helpers report cleanly on a Cortex which never had anything to migrate
        async with self.getTestCore() as core:

            msgs = await core.stormlist('''
                for $entry in $lib.model.migration.s.model_0_2_38.listNodes() { $lib.print($entry) }
            ''')
            self.stormIsInPrint('Queue model_0_2_38:nodes not found, no nodes to list.', msgs)

            msgs = await core.stormlist('$lib.model.migration.s.model_0_2_38.printNode((0))')
            self.stormIsInPrint('Queue model_0_2_38:nodes not found, no nodes to print.', msgs)

            msgs = await core.stormlist('$lib.model.migration.s.model_0_2_38.repairNode((0), newp)')
            self.stormIsInPrint('Queue model_0_2_38:nodes not found, no nodes to repair.', msgs)

            # A value whose first :// is not preceded by a valid scheme belongs to a URL
            # embedded in the path or query, so the empty authority after it does not make
            # the value unrepairable. The pre-2.258.0 normalizer with asserts stripped stored
            # such a local file URL as-is, with everything before the :// as its :proto.
            layr = core.getLayer()
            meta = {'time': s_common.now(), 'user': core.auth.rootuser.iden}

            form = core.model.form('inet:url')
            valu = 'file:/x?u=http:////y'

            await layr.storNodeEdits([(s_common.buid(('inet:url', valu)), 'inet:url', [
                (s_layer.EDIT_NODE_ADD, (valu, form.type.stortype), ()),
                (s_layer.EDIT_PROP_SET, ('proto', 'file:/x?u=http', None, form.props['proto'].type.stortype), ()),
            ])], meta)

            migr = await s_modelrev.ModelMigration_0_2_38.anit(core, [layr])

            self.eq(('move', 'file:///x?u=http:////y'), migr._getVerdict(form, valu, {})[:2])
            self.eq(('remove', None, None), migr._getVerdict(form, 'foo?u=http:////y', {}))
            self.eq(('remove', None, None), migr._getVerdict(form, 'c:////foo.com/x', {}))

            await migr.revModel_0_2_38()

            nodes = await core.nodes('inet:url')
            self.eq(['file:///x?u=http:////y'], [node.ndef[1] for node in nodes])
            self.eq('file', nodes[0].get('proto'))

            self.false(core.multiqueue.exists('model_0_2_38:nodes'))

    async def test_modelrev_0_2_38_comp_refs(self):

        # A read-only comp which embeds two URLs that are both removed is reached
        # through a reference from each of them, and must only be removed once.
        async with self.getTestCore() as core:

            layr = core.getLayer()
            meta = {'time': s_common.now(), 'user': core.auth.rootuser.iden}

            urlstor = core.model.form('inet:url').type.stortype
            redir = core.model.form('inet:urlredir')

            src, dst = 'c:////spam////eggs', 'dvdnav:////dev/sr1'

            edits = []
            for valu in (src, dst):
                buid = s_common.buid(('inet:url', valu))
                edits.append((buid, 'inet:url', [(s_layer.EDIT_NODE_ADD, (valu, urlstor), ())]))

            redirvalu = (src, dst)
            edits.append((s_common.buid(('inet:urlredir', redirvalu)), 'inet:urlredir', [
                (s_layer.EDIT_NODE_ADD, (redirvalu, redir.type.stortype), ()),
                (s_layer.EDIT_PROP_SET, ('src', src, None, redir.props['src'].type.stortype), ()),
                (s_layer.EDIT_PROP_SET, ('dst', dst, None, redir.props['dst'].type.stortype), ()),
            ]))

            await layr.storNodeEdits(edits, meta)

            migr = await s_modelrev.ModelMigration_0_2_38.anit(core, [layr])
            await migr.revModel_0_2_38()

            self.len(0, await core.nodes('inet:url'))
            self.len(0, await core.nodes('inet:urlredir'))

            items = [item async for _, item in core.coreQueueGets('model_0_2_38:nodes', 0, cull=False, wait=False)]
            self.sorteq(('inet:url', 'inet:url', 'inet:urlredir'), [item.get('formname') for item in items])

    async def test_modelrev_migration_queue_libs(self):

        async with self.getTestCore() as core:

            for name in ('model_0_2_31', 'model_0_2_37', 'model_0_2_38'):

                path = f'$lib.model.migration.s.{name}'

                msgs = await core.stormlist(f'for $item in {path}.listNodes() {{ $lib.print($item) }}')
                self.stormIsInPrint(f'Queue {name}:nodes not found, no nodes to list.', msgs)

                msgs = await core.stormlist(f'{path}.printNode((0))')
                self.stormIsInPrint(f'Queue {name}:nodes not found, no nodes to print.', msgs)

                msgs = await core.stormlist(f'{path}.repairNode((0), newp)')
                self.stormIsInPrint(f'Queue {name}:nodes not found, no nodes to repair.', msgs)

                # tag properties are restored under the tag they belong to, whether or not
                # they were the last tag processed, and without any tags on the node
                layriden = core.getLayer().iden
                stortype = core.model.type('int').stortype

                def getItem(valu, tags, tagprops):
                    sode = {'tagprops': {tag: {'score': (score, stortype)} for tag, score in tagprops.items()}}
                    if tags:
                        sode['tags'] = {tag: (None, None) for tag in tags}

                    return {
                        'iden': s_common.ehex(s_common.buid(('test:str', valu))),
                        'formname': 'test:str',
                        'formvalu': valu,
                        'layers': [layriden],
                        'sodes': {layriden: sode},
                        'nodedata': {}, 'n1edges': {}, 'n2edges': {}, 'refs': {}, 'sources': [],
                    }

                await core.addCoreQueue(f'{name}:nodes', {})
                await core.coreQueuePuts(f'{name}:nodes', (
                    getItem('bad:a', ('rep', 'rep.one', 'zzz'), {'rep': 5, 'rep.one': 10}),
                    getItem('bad:b', (), {'rep.two': 20}),
                ))

                msgs = await core.stormlist(f'{path}.repairNode((0), "{name}:a")')
                self.stormHasNoWarnErr(msgs)

                msgs = await core.stormlist(f'{path}.repairNode((1), "{name}:b")')
                self.stormHasNoWarnErr(msgs)

                nodes = await core.nodes(f'test:str="{name}:a"')
                self.len(1, nodes)
                self.eq(('rep', 'rep.one', 'zzz'), tuple(sorted(nodes[0].tags)))
                self.eq({'rep': {'score': 5}, 'rep.one': {'score': 10}}, nodes[0].tagprops)

                nodes = await core.nodes(f'test:str="{name}:b"')
                self.len(1, nodes)
                self.eq({'rep.two': {'score': 20}}, nodes[0].tagprops)

                # invalid intervals are repaired, or saved in nodedata if they have no known times
                ival = s_layer.STOR_TYPE_IVAL
                y2019, y2020, futr = 1546300800000, 1577836800000, 0x7fffffffffffffff
                cases = {
                    'inverted': ((y2020, y2019), (y2019, y2020)),
                    'nostart': ((futr, y2020), (y2020, futr)),
                    'zerowidth': ((y2020, y2020), (y2020, y2020 + 1)),
                    'valid': ((y2019, y2020), (y2019, y2020)),
                }

                item = getItem('bad:c', (), {})
                item['sodes'][layriden] = {
                    'props': {f'_{case}': (stored, ival) for case, (stored, _) in cases.items()} |
                             {'.seen': ((futr, futr), ival), '_unknown': ((futr, futr), ival)},
                    'tags': {f'iv.{case}': stored for case, (stored, _) in cases.items()} |
                            {'iv.unknown': (futr, futr), 'iv.exists': (futr, futr)},
                    'tagprops': {'iv': {case: (stored, ival) for case, (stored, _) in cases.items()} |
                                       {'unknown': ((futr, futr), ival)}},
                }
                # values from a layer which no longer exists are skipped
                item['sodes'][s_common.guid()] = {'tags': {'iv.unknown': (futr, futr)}}
                await core.coreQueuePuts(f'{name}:nodes', (item,))

                # an interval which is already on the destination node is kept
                nodes = await core.nodes(f'[ test:str="{name}:c" .seen=(2019, 2020) +#iv.exists=(2019, 2020) ]')
                created = nodes[0].get('.created')

                msgs = await core.stormlist(f'{path}.repairNode((2), "{name}:c")')
                self.stormHasNoWarnErr(msgs)

                buid = s_common.buid(('test:str', f'{name}:c'))
                sode = await core.getLayer().getStorNode(buid)

                props = {f'_{case}': (repaired, ival) for case, (_, repaired) in cases.items()}
                props['.seen'] = ((y2019, y2020), ival)
                props['.created'] = (created, s_layer.STOR_TYPE_MINTIME)
                self.eq(props, sode['props'])

                tags = {f'iv.{case}': repaired for case, (_, repaired) in cases.items()}
                tags |= {'iv': (None, None), 'iv.unknown': (None, None), 'iv.exists': (y2019, y2020)}
                self.eq(tags, sode['tags'])

                self.eq({'iv': {case: (repaired, ival) for case, (_, repaired) in cases.items()}}, sode['tagprops'])

                self.eq({
                    '_migrated:test:str.seen': (futr, futr),
                    '_migrated:test:str:_unknown': (futr, futr),
                    '_migrated:#iv.unknown': (futr, futr),
                    '_migrated:#iv.exists': (futr, futr),
                    '_migrated:#iv:unknown': (futr, futr),
                }, {name: valu async for (name, valu) in core.getLayer().iterNodeData(buid)})

                # each library reports its own Storm path, rather than that of the
                # last library registered with the shared implementation
                with self.raises(s_exc.StormRuntimeError) as cm:
                    await core.callStorm(f'{path}.printNode()')

                self.eq(cm.exception.get('mesg'),
                        f"{path}.printNode() missing 1 required positional argument: 'offset'")

                with self.raises(s_exc.IsReadOnly) as cm:
                    await core.callStorm(f'return({path}.repairNode((0), newp))', opts={'readonly': True})

                self.eq(cm.exception.get('mesg'), f'{path}.repairNode() is not marked readonly safe.')

    async def test_modelrev_0_2_39(self):

        y2019, y2020, y2021, y2022 = 1546300800000, 1577836800000, 1609459200000, 1640995200000
        futr = 0x7fffffffffffffff
        ival = s_layer.STOR_TYPE_IVAL

        # name: (stored, migrated), where None is a value which is removed
        cases = {
            'inverted': ((y2020, y2019), (y2019, y2020)),
            'nostart': ((futr, y2020), (y2020, futr)),
            'zerowidth': ((y2020, y2020), (y2020, y2020 + 1)),
            'unknown': ((futr, futr), None),
            'valid': ((y2019, y2020), (y2019, y2020)),
            'ongoing': ((y2020, futr), (y2020, futr)),
            'instant': ((y2020, y2020 + 1), (y2020, y2020 + 1)),
        }

        # (view, ndef, path in the storage node, case, nodedata name)
        rows = [
            ('fork00', ('it:dev:str', 'fork base'), ('props', '.seen'), 'unknown', '_migrated:it:dev:str.seen'),
            ('fork00', ('it:dev:str', 'fork base'), ('tags', 'fork.inverted'), 'inverted', None),
            ('fork00', ('it:dev:str', 'fork base'), ('tags', 'fork.unknown'), 'unknown', '_migrated:#fork.unknown'),
            ('fork00', ('it:dev:str', 'fork only'), ('props', '.seen'), 'inverted', None),
            ('roview', ('it:dev:str', 'readonly'), ('props', '.seen'), 'inverted', None),
            ('roview', ('it:dev:str', 'readonly'), ('tags', 'ro.nostart'), 'nostart', None),
        ]
        for i, name in enumerate(cases, start=1):
            tag = f'test.{name}'
            rows.extend((
                ('default', ('it:dev:str', f'seen {name}'), ('props', '.seen'), name, '_migrated:it:dev:str.seen'),
                ('default', ('entity:relationship', f'{i:032}'), ('props', 'period'), name,
                 '_migrated:entity:relationship:period'),
                ('default', ('it:dev:str', f'tag {name}'), ('tags', tag), name, f'_migrated:#{tag}'),
                ('default', ('it:dev:str', f'tagprop {name}'), ('tagprops', tag, 'window'), name,
                 f'_migrated:#{tag}:window'),
            ))

        async def getSodes(core):
            # the non-empty contents of every storage node in each layer
            retn = {}
            for view in core.listViews():
                sodes = retn[view.info.get('name')] = {}
                async for buid, sode in view.layers[0].getStorNodes():
                    sodes[buid] = {k: s_msgpack.deepcopy(v) for (k, v) in sode.items() if v}

            return retn

        async def liftRaw(layr, form, path, valu):
            # lift by the exact index entry for a value which can no longer be normed
            cmprvals = (('=', valu, ival),)
            if path[0] == 'props':
                genr = layr.liftByPropValu(form, path[1], cmprvals)
            else:
                genr = layr.liftByTagPropValu(form, path[1], path[2], cmprvals)

            return [item[1] async for item in genr]

        async with self.getRegrCore('model-0.2.39', maxvers=(0, 2, 38)) as core:

            before = await getSodes(core)
            views = {view.info.get('name'): view for view in core.listViews()}
            self.sorteq(('default', 'fork00', 'roview'), views)
            self.true(views['roview'].layers[0].readonly)

            for vname, ndef, path, case, _ in rows:

                valu = before[vname][s_common.buid(ndef)]
                for name in path:
                    valu = valu[name]

                stored = cases[case][0]
                self.eq(stored if path[0] == 'tags' else (stored, ival), valu)

                if path[0] != 'tags':
                    self.isin(s_common.buid(ndef), await liftRaw(views[vname].layers[0], ndef[0], path, stored))

        with self.getLoggerStream('synapse.lib.modelrev') as stream:

            async with self.getRegrCore('model-0.2.39') as core:

                views = {view.info.get('name'): view for view in core.listViews()}
                layers = {name: view.layers[0] for (name, view) in views.items()}
                base = layers['default']

                for name, repaired, removed in (('default', 12, 4), ('fork00', 2, 2), ('roview', 2, 0)):
                    layr = layers[name]
                    self.ge(await layr.getModelVers(), (0, 2, 39))
                    await stream.expect(f'intervals in layer {layr.iden}: {repaired} repaired, {removed} removed')
                    self.eq([], [error async for error in layr.verify()])

                self.true(layers['roview'].readonly)

                # primary values and array elements are only warned about
                arry = ((y2020, y2019), (y2021, y2022))
                for name, valu, ndef in (
                    ('_test:ival', (y2020, y2019), ('_test:ival', (y2020, y2019))),
                    ('it:dev:str:_windows', arry, ('it:dev:str', 'array inverted')),
                ):
                    iden = s_common.ehex(s_common.buid(ndef))
                    await stream.expect(f'invalid interval not repaired {name}={valu} (layer: {base.iden}, node: {iden})')

                self.eq(2, stream.getvalue().count('invalid interval not repaired'))

                # apply the expected repairs to the original storage nodes, so that
                # everything else must be unchanged
                expected = s_msgpack.deepcopy(before)
                expdata = {}
                for vname, ndef, path, case, dataname in rows:

                    buid = s_common.buid(ndef)
                    stored, migrated = cases[case]

                    sode = expected[vname][buid]
                    if path[0] == 'tags':
                        sode['tags'][path[1]] = (None, None) if migrated is None else migrated

                    elif migrated is not None:
                        item = sode
                        for name in path[:-1]:
                            item = item[name]

                        item[path[-1]] = (migrated, ival)

                    elif path[0] == 'tagprops':
                        sode.pop('tagprops')

                    else:
                        sode['props'].pop(path[1])
                        if not sode['props']:
                            sode.pop('props')

                    if migrated is None:
                        expdata.setdefault((vname, buid), {})[dataname] = stored

                    # the index entry for the old value is gone
                    if stored != migrated and path[0] != 'tags':
                        self.notin(buid, await liftRaw(layers[vname], ndef[0], path, stored))

                after = await getSodes(core)
                self.eq(expected, after)

                nodedata = {}
                for vname, layr in layers.items():
                    for buid in after[vname]:
                        if data := {name: valu async for (name, valu) in layr.iterNodeData(buid)}:
                            nodedata[(vname, buid)] = data

                self.len(6, [name for data in expdata.values() for name in data])
                self.eq(expdata, nodedata)

                # repaired values lift the same as ones which were always valid
                for valu, names in (
                    ((y2019, y2020), ('inverted', 'valid')),
                    ((y2020, futr), ('nostart', 'ongoing')),
                    ((y2020, y2020 + 1), ('zerowidth', 'instant')),
                ):
                    opts = {'vars': {'valu': valu}}
                    guids = [f'{i:032}' for (i, name) in enumerate(cases, start=1) if name in names]

                    nodes = await core.nodes('it:dev:str.seen=$valu', opts=opts)
                    self.sorteq([f'seen {name}' for name in names], [node.ndef[1] for node in nodes])

                    nodes = await core.nodes('entity:relationship:period=$valu', opts=opts)
                    self.sorteq(guids, [node.ndef[1] for node in nodes])

                    for name in names:
                        opts['vars']['tag'] = f'test.{name}'
                        for oper in ('=', '@='):
                            nodes = await core.nodes(f'#$tag{oper}$valu', opts=opts)
                            self.eq([f'tag {name}'], [node.ndef[1] for node in nodes])

                            nodes = await core.nodes(f'#$tag:window{oper}$valu', opts=opts)
                            self.eq([f'tagprop {name}'], [node.ndef[1] for node in nodes])

                for tick, names in (
                    ('2019-06-01', ('inverted', 'valid')),
                    ('2020-01-01', ('nostart', 'zerowidth', 'ongoing', 'instant')),
                    ('2021-06-01', ('nostart', 'ongoing')),
                ):
                    opts = {'vars': {'tick': tick}}
                    nodes = await core.nodes('it:dev:str.seen@=$tick', opts=opts)
                    self.sorteq([f'seen {name}' for name in names], [node.ndef[1] for node in nodes])

                    nodes = await core.nodes('entity:relationship:period@=$tick', opts=opts)
                    self.sorteq([f'{i:032}' for (i, name) in enumerate(cases, start=1) if name in names],
                                [node.ndef[1] for node in nodes])

                # removed values are gone from the view, and the tags remain
                nodes = await core.nodes('it:dev:str="fork base"', opts={'view': views['fork00'].iden})
                self.none(nodes[0].get('.seen'))
                self.eq((y2019, y2020), nodes[0].getTag('fork.inverted'))
                self.eq((None, None), nodes[0].getTag('fork.unknown'))
                self.eq((futr, futr), await nodes[0].getData('_migrated:it:dev:str.seen'))
                self.eq((futr, futr), await nodes[0].getData('_migrated:#fork.unknown'))

                # a second run only repairs a new value, whose property is not in the model
                buid = s_common.buid(('it:dev:str', 'seen valid'))
                meta = {'time': s_common.now(), 'user': core.auth.rootuser.iden}

                # not pushed through nexus, since a replay would merge the interval into a valid one
                await base._storNodeEdits([(buid, 'it:dev:str', [
                    (s_layer.EDIT_PROP_SET, ('_newp', (y2020, y2019), None, ival), ()),
                ])], meta, None)

                await s_modelrev.ModelRev(core).revModel_0_2_39([base])
                await stream.expect(f'intervals in layer {base.iden}: 1 repaired, 0 removed')

                expected['default'][buid]['props']['_newp'] = ((y2019, y2020), ival)
                self.eq(expected, await getSodes(core))

    async def test_modelrev_0_2_39_batches(self):

        y2019, y2020, futr = 1546300800000, 1577836800000, 0x7fffffffffffffff

        # (stored, migrated)
        cases = (
            ((y2020, y2019), (y2019, y2020)),
            ((y2020, y2020), (y2020, y2020 + 1)),
            ((futr, futr), None),
            ((y2019, y2020), (y2019, y2020)),
        )

        async with self.getTestCore() as core:

            layr = core.getLayer()
            meta = {'time': s_common.now(), 'user': core.auth.rootuser.iden}
            stortype = core.model.form('test:int').type.stortype

            edits = []
            expected = {}
            for i in range(3000):
                stored, migrated = cases[i % 4]
                buid = s_common.buid(('test:int', i))
                expected[buid] = None if migrated is None else (migrated, s_layer.STOR_TYPE_IVAL)
                edits.append((buid, 'test:int', [
                    (s_layer.EDIT_NODE_ADD, (i, stortype), ()),
                    (s_layer.EDIT_PROP_SET, ('.seen', stored, None, s_layer.STOR_TYPE_IVAL), ()),
                ]))

            # not pushed through nexus, since a replay would merge the inverted intervals into valid ones
            await layr._storNodeEdits(edits, meta, None)

            # write the storage nodes to the slab, so that they are scanned from it
            await layr.layrslab.sync()
            self.len(0, layr.dirty)

            # each batch is logged at its nexus offset
            offs = await core.nexsroot.index()

            with self.getLoggerStream('synapse.lib.modelrev') as stream:
                await s_modelrev.ModelRev(core).revModel_0_2_39([layr])
                await stream.expect(f'intervals in layer {layr.iden}: 1500 repaired, 750 removed')

            # each node is edited once, and the first two batches are saved during the scan
            batches = [[edit[0] for edit in edits] async for (_, edits, _) in layr.iterNodeEditLog(offs)]
            self.eq([1000, 1000, 250], [len(batch) for batch in batches])
            self.len(2250, {buid for batch in batches for buid in batch})

            seen = {buid: sode['props'].get('.seen') async for (buid, sode) in layr.getStorNodes()
                    if sode.get('form') == 'test:int'}
            self.eq(expected, seen)

            self.eq([], [error async for error in layr.verify()])

    async def _addIvalLayers(self, core, sizes):
        '''
        Add a fork per size, each with that many nodes with an inverted interval, which need the 0.2.39 migration.
        '''
        meta = {'time': s_common.now(), 'user': core.auth.rootuser.iden}
        stortype = core.model.form('test:int').type.stortype

        views = []
        for i, size in enumerate(sizes):

            vdef = await core.view.fork()
            view = core.getView(vdef['iden'])
            views.append(view)

            # not pushed through nexus, since a replay would merge the inverted intervals into valid ones
            await view.layers[0]._storNodeEdits([(s_common.buid(('test:int', valu)), 'test:int', [
                (s_layer.EDIT_NODE_ADD, (valu, stortype), ()),
                (s_layer.EDIT_PROP_SET, ('.seen', (2000, 1000), None, s_layer.STOR_TYPE_IVAL), ()),
            ]) for valu in range(i * 10000, i * 10000 + size)], meta, None)

            # write the storage nodes to the slab, so that they are scanned from it
            await view.layers[0].layrslab.sync()

        for layr in core.layers.values():
            layr.fresh = False
            await layr.setModelVers((0, 2, 38))

        return views

    async def _checkIvalLayer(self, layr, indx, size):
        # the layer has only its own nodes, and they are all repaired
        seen = {buid: sode['props'].get('.seen') async for (buid, sode) in layr.getStorNodes()}
        self.eq({s_common.buid(('test:int', valu)): ((1000, 2000), s_layer.STOR_TYPE_IVAL)
                 for valu in range(indx * 10000, indx * 10000 + size)}, seen)

        self.eq((0, 2, 39), await layr.getModelVers())
        self.eq([], [error async for error in layr.verify()])

    async def test_modelrev_0_2_39_progress(self):

        async with self.getTestCore() as core:

            views = await self._addIvalLayers(core, (250, 200, 260))
            big, small, grown = [view.layers[0] for view in views]
            self.eq(250, big.getStorNodeCount())
            self.eq(200, small.getStorNodeCount())

            with (mock.patch.object(s_modelrev, 'IVAL_PROGRESS_SIZE', 200),
                  # nodes added after the count was taken are scanned too
                  mock.patch.object(grown, 'getStorNodeCount', return_value=250),
                  self.getLoggerStream('synapse.lib.modelrev') as stream):

                await core._checkLayerModels()
                await stream.expect('model migrations complete!')

            msgs = [mesg for mesg in stream.jsonlines() if mesg['message'].startswith('Migrating intervals')]

            # 1% is 2.5 nodes, so odd percentages are logged at the next whole node
            for layr in (big, grown):
                self.eq([f'Migrating intervals in layer {layr.iden}: {i}% ({(i * 5 + 1) // 2} of 250 nodes)'
                         for i in range(1, 101)],
                        [mesg['message'] for mesg in msgs if mesg['params']['layer'] == layr.iden])

            # no other layer is over the threshold
            self.len(200, msgs)

            for i, size in enumerate((250, 200, 260)):
                await self._checkIvalLayer(views[i].layers[0], i, size)

    async def test_modelrev_0_2_39_layer_deleted(self):

        for when in ('before', 'during', 'pending', 'stamp'):

            with self.subTest(when=when):

                async with self.getTestCore() as core:

                    # the deleted layer has enough nodes to save one batch of repairs and buffer another
                    sizes = (10, 1500, 10)
                    views = await self._addIvalLayers(core, sizes)
                    first, victim, last = [view.layers[0] for view in views]

                    async def drop():
                        await core.delViewWithLayer(views[1].iden)
                        self.true(victim.isdeleted)

                    firstscan = first.getStorNodes
                    victimscan = victim.getStorNodes
                    victimvers = victim.setModelVers

                    async def scanFirst():
                        async for item in firstscan():
                            yield item

                        if when == 'before':
                            await drop()

                    async def scanVictim():
                        count = 0
                        async for item in victimscan():
                            yield item
                            count += 1
                            if when == 'during' and count == 1200:
                                await drop()

                        if when == 'pending':
                            await drop()

                    async def setVictimVers(vers):
                        if when == 'stamp' and not victim.isdeleted:
                            await drop()

                        await victimvers(vers)

                    offs = await core.nexsroot.index()

                    with (mock.patch.object(first, 'getStorNodes', scanFirst),
                          mock.patch.object(victim, 'getStorNodes', scanVictim),
                          mock.patch.object(victim, 'setModelVers', setVictimVers),
                          self.getLoggerStream('synapse.lib.modelrev') as stream):

                        await core._checkLayerModels()
                        await stream.expect(f'Skipped migrating intervals in deleted layer {victim.iden}')
                        await stream.expect('model migrations complete!')

                    self.eq(1, stream.getvalue().count('Skipped migrating'))
                    self.notin(f'Finished migrating intervals in layer {victim.iden}', stream.getvalue())

                    self.none(core.getLayer(victim.iden))
                    self.none(core.layerdefs.get(victim.iden))
                    self.false(core.migration)

                    await self._checkIvalLayer(first, 0, 10)
                    await self._checkIvalLayer(last, 2, 10)

                    # each surviving layer is saved to and stamped once
                    items = [item async for (_, item) in core.nexsroot.nexslog.iter(offs)]

                    stamps = [item[0] for item in items if item[1] == 'layer:set:modelvers']
                    self.eq([layr.iden for layr in core.layers.values()], stamps)

                    saves = [(item[0], len(item[2][0])) for item in items if item[1] == 'edits']
                    batches = {'before': (), 'during': (1000,), 'pending': (1000,), 'stamp': (1000, 500)}[when]
                    self.eq([(first.iden, 10)] + [(victim.iden, size) for size in batches] + [(last.iden, 10)], saves)

    async def test_modelrev_0_2_39_resume(self):

        async with self.getTestCore() as core:

            views = await self._addIvalLayers(core, (10, 10, 10))
            layers = [view.layers[0] for view in views]
            first, second, third = layers

            scan = second.getStorNodes

            async def interrupted():
                async for item in scan():
                    yield item
                    raise s_exc.IsFini()

            with mock.patch.object(second, 'getStorNodes', interrupted):
                with self.raises(s_exc.IsFini):
                    await core._checkLayerModels()

            self.false(core.migration)
            self.eq((0, 2, 39), await core.getLayer().getModelVers())
            await self._checkIvalLayer(first, 0, 10)
            self.eq((0, 2, 38), await second.getModelVers())
            self.eq((0, 2, 38), await third.getModelVers())

            # only the unfinished layers are scanned
            with self.getLoggerStream('synapse.lib.modelrev') as stream:
                await core._checkLayerModels()
                await stream.expect('model migrations complete!')

            self.eq([f'Finished migrating intervals in layer {layr.iden}: 10 repaired, 0 removed'
                     for layr in (second, third)],
                    [mesg['message'] for mesg in stream.jsonlines() if mesg['message'].startswith('Finished')])

            for i, layr in enumerate(layers):
                await self._checkIvalLayer(layr, i, 10)

    async def test_modelrev_layer_deleted(self):

        async with self.getTestCore() as core:

            views = [core.getView((await core.view.fork())['iden']) for _ in range(4)]
            layers = [view.layers[0] for view in views]
            base = core.getLayer()

            # new layers are only stamped, and one is deleted while an earlier one is
            basevers = base.setModelVers

            async def setBaseVers(vers):
                await basevers(vers)
                await core.delViewWithLayer(views[0].iden)

            for layr in core.layers.values():
                self.true(layr.fresh)
                await layr.setModelVers((0, 2, 38))

            with mock.patch.object(base, 'setModelVers', setBaseVers):
                await core._checkLayerModels()

            self.true(layers[0].isdeleted)
            self.len(4, core.layers)
            for layr in core.layers.values():
                self.eq(s_modelrev.maxvers, await layr.getModelVers())
                layr.fresh = False

            # a layer deleted by the end of one migration is not passed to the next
            calls = []

            async def rev00(todo):
                calls.append(todo)
                await core.delViewWithLayer(views[1].iden)

            async def rev01(todo):
                calls.append(todo)

            mrev = s_modelrev.ModelRev(core)
            mrev.revs += (((9999, 0, 0), rev00), ((9999, 0, 1), rev01))
            await mrev.revCoreLayers()

            self.eq([[base] + layers[1:], [base] + layers[2:]], calls)
            for layr in (base, layers[2], layers[3]):
                self.eq((9999, 0, 1), await layr.getModelVers())

            # a layer which was shut down without being deleted is still an error
            async def rev02(todo):
                await layers[2].fini()

            mrev.revs += (((9999, 0, 2), rev02),)
            with self.raises(s_exc.NoSuchIden):
                await mrev.revCoreLayers()

            self.eq((9999, 0, 2), await base.getModelVers())
            self.eq((9999, 0, 1), await layers[3].getModelVers())
