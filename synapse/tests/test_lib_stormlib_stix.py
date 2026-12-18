import sys
import copy
import asyncio

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.json as s_json
import synapse.lib.stormlib.stix as s_stix

import synapse.tests.utils as s_test

# flake8: noqa: E501

class StormLibStixTest(s_test.SynTest):

    def bundeq(self, bund0, bund1):

        bund0 = copy.deepcopy(bund0)
        bund1 = copy.deepcopy(bund1)

        self._stripStixBundle(bund0)
        self._stripStixBundle(bund1)

        def fx(b):
            return b['id']

        objs0 = list(sorted(bund0['objects'], key=fx))
        objs1 = list(sorted(bund1['objects'], key=fx))

        for i in range(max(len(objs0), len(objs1))):
            self.eq(objs0[i], objs1[i])

    def _stripStixBundle(self, bund):
        bund.pop('id', None)
        for sobj in bund['objects']:
            sobj.pop('created', None)
            sobj.pop('modified', None)
            sobj.pop('valid_from', None)

    def getTestBundle(self, name):
        path = self.getTestFilePath('stix_export', name)
        with open(path, 'r') as fd:
            return s_json.load(fd)

    def setTestBundle(self, name, bund):
        path = self.getTestFilePath('stix_export', name)
        with open(path, 'wb') as fd:
            s_json.dump(bund, fd, sort_keys=True, indent=True, newline=True)

    def reqValidStix(self, item):
        resp = s_stix.validateStix(item)
        success = resp.get('ok')
        if not success:
            self.true(success)

    async def test_stormlib_libstix(self, conf=None):

        # stix2validator is only imported by the process which validates a bundle
        script = 'import sys, synapse.cortex; print("stix2validator" in sys.modules)'
        proc = await asyncio.create_subprocess_exec(sys.executable, '-c', script, stdout=asyncio.subprocess.PIPE)
        stdout, _ = await proc.communicate()
        self.eq(b'False\n', stdout)

        async with self.getTestCore(conf=conf) as core:
            visi = await core.auth.addUser('visi')
            opts = {'vars': {
                'ind': '6ba7d8500964902bf2e03126ed0f6cb1',
                'news': '840b9b003a765020705ea8d203a7659c',
                'goal': '940b9b003a765020705ea8d203a7659c',
                'place': 'c0254e1d0f9dedb0a03e2b95a55428eb',
                'attack': '6a07c4b0789fd9ea73e7bfe54fb3c724',
                'contact': 'a0861d3024462211ba5aaa47abaff458',
                'message': '41750ef970b825675004ff8012838d5e',
                'campaign': '21592cce6e1532dee5e348bfc4481e6b',
                'yararule': '2f200ad524a2e7e56830f9bab6220892',
                'snortrule': '73e8073e66b2833c12184094d3433ebb',
                'targetorg': 'c915178f2ddd08145ff48ccbaa551873',
                'attackorg': 'd820b6d58329662bc5cabec03ef72ffa',

                'software': 'a920b6d58329662bc5cabec03ef72ffa',
                'sha256': '00001c4644c1d607a6ff6fbf883873d88fe8770714893263e2dfb27f291a6c4e',
            }}

            self.len(23, await core.nodes('''[
                (inet:asn=30 :registrant:name=woot30)
                (inet:asn=40 :registrant:name=woot40)
                (inet:ip=1.2.3.4 :asn=30)
                (inet:ip="::ff" :asn=40)
                inet:email=visi@vertex.link
                (entity:contact=* :name="visi stark" :email=visi@vertex.link)
                (ou:org=$targetorg :name=target :industries+={[ind:industry=$ind :name=aerospace]})
                (ou:org=$attackorg :name=attacker :place={[geo:place=$place :loc=ru :name=moscow :latlong=(55.7558, 37.6173)]})
                (entity:campaign=$campaign :name=woot :actor={ou:org:name=attacker})
                (entity:motive=* :actor={ou:org:name=attacker} :goal={[entity:goal=$goal :name=pwning]})
                (risk:attack=$attack :activity={ entity:campaign=$campaign } +(targeted)> {ou:org:name=target})
                (it:app:yara:rule=$yararule :name=yararulez :text="rule dummy { condition: false }")
                (it:app:snort:rule=$snortrule :name=snortrulez :text="alert tcp 1.2.3.4 any -> 5.6.7.8 22 (msg:woot)")
                (inet:email:message=$message :subject=freestuff :to=visi@vertex.link :from=scammer@scammer.org)
                (doc:report=$news :title=report0 :published=20210328 +(refs)> { inet:fqdn=vertex.link })
                (file:bytes=({'sha256': $sha256}) :size=333 :name=woot.json :mime=application/json +(refs)> { inet:fqdn=vertex.link } +#cno.mal.redtree)
                (inet:service:account=(twitter, invisig0th) :platform={[inet:service:platform=* :name=twitter]} :id=invisig0th :username="visi stark"
                 :period=(2010, *) :seen=(2010, 2021) :creds={[auth:passwd=secret]})
                (inet:service:account=(twitter, saltpass) :username="salthash pass" :id=saltpass :creds={[crypto:salthash=* :value={[auth:passwd=saltvalu]}]})
                (syn:tag=cno.mal.redtree :title="Redtree Malware")
                (it:software=$software :name=rar :version=2.0.1)
                inet:dns:a=(vertex.link, 1.2.3.4)
                inet:dns:aaaa=(vertex.link, "::ff")
                inet:dns:cname=(vertex.link, vtx.lk)
            ]''', opts=opts))

            self.len(1, await core.nodes('doc:report -(refs)> *'))

            bund = await core.callStorm('''
                init { $bundle = $lib.stix.export.bundle() }

                inet:asn
                inet:ip
                inet:email
                inet:service:account
                doc:report
                ou:org:name=target
                entity:campaign

                inet:fqdn=vtx.lk
                inet:fqdn=vertex.link

                file:bytes
                inet:email:message
                it:software

                it:app:yara:rule
                it:app:snort:rule

                $bundle.add($node)

                | spin | syn:tag=cno.mal.redtree $bundle.add($node, stixtype=malware)

                fini { return($bundle) }
            ''')

            self.reqValidStix(bund)

            self.bundeq(self.getTestBundle('basic.json'), bund)

            # accounts missing :id and/or :username export no null props
            nodes = await core.nodes('''[
                (inet:service:account=(vertex, nameonly) :username=nameonly)
                (inet:service:account=(vertex, noid) :email=noid@vertex.link)
            ]''')
            self.len(2, nodes)
            nameonly = nodes[0].ndef
            noid = nodes[1].ndef
            email = ('inet:email', 'noid@vertex.link')

            bund = await core.callStorm('''
                init { $bundle = $lib.stix.export.bundle() }

                inet:service:account:username=nameonly
                inet:email=noid@vertex.link

                $bundle.add($node)

                fini { return($bundle) }
            ''')

            self.reqValidStix(bund)
            self.len(4, bund['objects'])

            def synobjs(bund):
                objs = {}
                for obj in bund['objects']:
                    if obj['type'] == 'extension-definition':
                        continue

                    objs[s_common.tuplify(obj['extensions'][s_stix.SYN_STIX_EXTENSION_ID]['synapse_ndef'])] = obj

                return objs

            def synext(ndef):
                return {s_stix.SYN_STIX_EXTENSION_ID: {'extension_type': 'property-extension', 'synapse_ndef': ndef}}

            objs = synobjs(bund)
            self.sorteq((nameonly, noid, email), objs.keys())

            noidstix = f'user-account--{s_stix.uuid5(noid)}'

            self.eq({
                'id': f'user-account--{s_stix.uuid5(nameonly)}',
                'type': 'user-account',
                'spec_version': '2.1',
                'account_login': 'nameonly',
                'extensions': synext(nameonly),
            }, objs[nameonly])

            self.eq({
                'id': noidstix,
                'type': 'user-account',
                'spec_version': '2.1',
                'user_id': noid[1],
                'extensions': synext(noid),
            }, objs[noid])

            self.eq({
                'id': f'email-addr--{s_stix.uuid5(email)}',
                'type': 'email-addr',
                'spec_version': '2.1',
                'value': 'noid@vertex.link',
                'belongs_to_ref': noidstix,
                'extensions': synext(email),
            }, objs[email])

            # account_type is the :name of the account's platform
            nodes = await core.nodes('''[
                (inet:service:account=(facebook, fbsvc) :username=fbsvc :platform={[inet:service:platform=* :name=facebook]})
                (inet:service:account=(github, ghsvc) :username=ghsvc :platform={[inet:service:platform=* :name=github]})
                (inet:service:account=(vertex, noname) :username=noname :platform={[inet:service:platform=*]})
            ]''')
            self.len(3, nodes)
            fbacct = nodes[0].ndef
            ghacct = nodes[1].ndef
            noname = nodes[2].ndef

            bund = await core.callStorm('''
                init { $bundle = $lib.stix.export.bundle() }

                inet:service:account:username*in=(fbsvc, ghsvc, noname)

                $bundle.add($node)

                fini { return($bundle) }
            ''')

            self.len(4, bund['objects'])

            objs = synobjs(bund)
            self.sorteq((fbacct, ghacct, noname), objs.keys())

            ghstix = f'user-account--{s_stix.uuid5(ghacct)}'

            self.eq({
                'id': f'user-account--{s_stix.uuid5(fbacct)}',
                'type': 'user-account',
                'spec_version': '2.1',
                'account_login': 'fbsvc',
                'account_type': 'facebook',
                'extensions': synext(fbacct),
            }, objs[fbacct])

            self.eq({
                'id': ghstix,
                'type': 'user-account',
                'spec_version': '2.1',
                'account_login': 'ghsvc',
                'account_type': 'github',
                'extensions': synext(ghacct),
            }, objs[ghacct])

            self.eq({
                'id': f'user-account--{s_stix.uuid5(noname)}',
                'type': 'user-account',
                'spec_version': '2.1',
                'account_login': 'noname',
                'extensions': synext(noname),
            }, objs[noname])

            # strict validation reports a value outside the open account-type-ov vocabulary
            resp = s_stix.validateStix(bund)
            self.false(resp['ok'])
            self.eq({'result': False, 'errors': [{
                'message': f"{ghstix}: {{244}} Object '{ghstix}' is a User Account Object with an 'account_type' of 'github', "
                           'which is not a value in the account-type-ov vocabulary.',
            }]}, resp['result'])

            opts = {'vars': {
                'file': '64610b9fdc23964d27f5d84f395a76df',
                'execurl': 'f248920f711cd2ea2c5bec139d82ce0b',
            }}

            bund = await core.callStorm('''
                init {
                    $config = $lib.stix.export.config()

                    $config.forms."syn:tag".stix.malware.rels.append(
                        (communicates-with, url, ${-> file:bytes -> it:exec:fetch:exe -> inet:url})
                    )

                    $config.forms."syn:tag".stix.malware.props.name = ${return(redtree)}
                    $bundle = $lib.stix.export.bundle(config=$config)
                }

                [ syn:tag=cno.mal.redtree ]

                {[( file:bytes=$file +#cno.mal.redtree )]}
                {[( it:exec:fetch=$execurl :exe=$file as file:bytes :url=http://vertex.link/ )]}

                $bundle.add($node, stixtype=malware)

                fini { return($bundle) }
            ''', opts=opts)

            self.reqValidStix(bund)

            self.bundeq(self.getTestBundle('custom0.json'), bund)

            self.eq(2, await core.callStorm('''
                $bund = $lib.stix.export.bundle()
                [ inet:asn=42 inet:asn=31337 ]
                $bund.add($node)
                fini{ return($bund.size()) }
            '''))

            resp = await core.callStorm('return($lib.stix.validate($bundle))', {'vars': {'bundle': bund}})
            self.true(resp.get('ok'))
            result = resp.get('result')
            self.eq(result, {'result': True})

            bad_bundle = copy.deepcopy(bund)
            objects = bad_bundle.get('objects')  # type: list
            extdef = objects[0]
            extdef.pop('type')
            resp = await core.callStorm('return($lib.stix.validate($bundle))', {'vars': {'bundle': bad_bundle}})
            self.false(resp.get('ok'))
            self.isin('Error validating bundle', resp.get('mesg'))

            self.len(14, bund.get('objects'))
            self.isin(s_stix.SYN_STIX_EXTENSION_ID, s_json.dumps(bund).decode())
            nodes = await core.nodes('yield $lib.stix.lift($bundle)', {'vars': {'bundle': bund}})
            self.len(10, nodes)

            # Bundle made without the synapse extension cannot be lifted
            bund_noext = await core.callStorm('''
            init {
                $config = $lib.stix.export.config()
                $config.synapse_extension=(false)  // Disable synapse extension
                $config.forms."syn:tag".stix.malware.rels.append(
                    (communicates-with, url, ${-> file:bytes -> it:exec:fetch:exe -> inet:url})
                )
                $config.forms."syn:tag".stix.malware.props.name = ${return(redtree)}
                $bundle = $lib.stix.export.bundle(config=$config)
            }

            [ syn:tag=cno.mal.redtree ]

            {[( file:bytes=$file +#cno.mal.redtree )]}
            {[( it:exec:fetch=$execurl :exe=$file as file:bytes :url=http://vertex.link/ )]}

            $bundle.add($node, stixtype=malware)

            fini { return($bundle) }
            ''', opts=opts)
            self.len(13, bund_noext.get('objects'))
            self.reqValidStix(bund_noext)
            nodes = await core.nodes('yield $lib.stix.lift($bundle)', {'vars': {'bundle': bund_noext}})
            self.len(0, nodes)
            self.notin(s_stix.SYN_STIX_EXTENSION_ID, s_json.dumps(bund_noext).decode())

            # test some sad paths...
            self.none(await core.callStorm('return($lib.stix.export.bundle().add((true)))'))
            self.none(await core.callStorm('[ ou:conference=* ] return($lib.stix.export.bundle().add($node))'))
            self.none(await core.callStorm('[ inet:fqdn=vertex.link ] return($lib.stix.export.bundle().add($node, stixtype=foobar))'))

            with self.raises(s_exc.BadConfValu):
                config = {'maxsize': 'woot'}
                opts = {'vars': {'config': config}}
                await core.callStorm('$lib.stix.export.bundle(config=$config)', opts=opts)

            with self.raises(s_exc.AuthDeny):
                config = {'maxsize': 10000000}
                opts = {'user': visi.iden, 'vars': {'config': config}}
                await core.callStorm('$lib.stix.export.bundle(config=$config)', opts=opts)

            with self.raises(s_exc.NoSuchForm):
                config = {'forms': {'hehe:haha': {}}}
                opts = {'vars': {'config': config}}
                await core.callStorm('$lib.stix.export.bundle(config=$config)', opts=opts)

            with self.raises(s_exc.NeedConfValu):
                config = {'forms': {'inet:fqdn': {}}}
                opts = {'vars': {'config': config}}
                await core.callStorm('$lib.stix.export.bundle(config=$config)', opts=opts)

            with self.raises(s_exc.BadConfValu):
                config = {'forms': {'inet:fqdn': {'default': 'newp'}}}
                opts = {'vars': {'config': config}}
                await core.callStorm('$lib.stix.export.bundle(config=$config)', opts=opts)

            with self.raises(s_exc.NeedConfValu):
                config = {'forms': {'inet:fqdn': {'default': 'domain-name'}}}
                opts = {'vars': {'config': config}}
                await core.callStorm('$lib.stix.export.bundle(config=$config)', opts=opts)

            with self.raises(s_exc.BadConfValu):
                config = {'forms': {'inet:fqdn': {'default': 'domain-name', 'stix': {}}}}
                opts = {'vars': {'config': config}}
                await core.callStorm('$lib.stix.export.bundle(config=$config)', opts=opts)

            with self.raises(s_exc.BadConfValu):
                config = {'forms': {'inet:fqdn': {
                                'default': 'domain-name',
                                'stix': {
                                    'domain-name': {},
                                    'newp': {},
                                },
                         }}}
                opts = {'vars': {'config': config}}
                await core.callStorm('$lib.stix.export.bundle(config=$config)', opts=opts)

            with self.raises(s_exc.BadConfValu):
                config = {'forms': {'inet:fqdn': {
                                'default': 'domain-name',
                                'stix': {
                                    'domain-name': {
                                        'props': {'foo': 10},
                                    },
                                },
                         }}}
                opts = {'vars': {'config': config}}
                await core.callStorm('$lib.stix.export.bundle(config=$config)', opts=opts)

            with self.raises(s_exc.BadConfValu):
                config = {'forms': {'inet:fqdn': {
                                'default': 'domain-name',
                                'stix': {
                                    'domain-name': {
                                        'rels': (
                                            (1, 2, 3, 4),
                                        ),
                                    },
                                },
                         }}}
                opts = {'vars': {'config': config}}
                await core.callStorm('$lib.stix.export.bundle(config=$config)', opts=opts)

            with self.raises(s_exc.StormRuntimeError):
                await core.callStorm('''
                    init {
                        $config = $lib.stix.export.config()
                        $config.maxsize = (1)

                        $bundle = $lib.stix.export.bundle(config=$config)
                    }

                    inet:fqdn $bundle.add($node)
                ''')

    async def test_risk_vuln(self):
        async with self.getTestCore() as core:
            await core.nodes('''[(risk:vuln=(vuln1,) :name=vuln1 :desc="bad vuln" :id={[ it:sec:cve=CVE-2013-0000]} )]
            [(risk:vuln=(vuln3,) :name="bobs version of CVE-2013-001" :id={[ it:sec:cve=CVE-2013-0001 ]} )]
            [(ou:org=(bob1,) :name="bobs whitehatz")]
            [(entity:campaign=(campaign1,) :name="bob hax" :actor={[ ou:org=(bob1,) ]} )]
            [(risk:attack=(attk1,) :activity={ entity:campaign=(campaign1,) } +(used)> {risk:vuln=(vuln1,)} )]
            [(risk:attack=(attk2,) :activity={ entity:campaign=(campaign1,) } +(used)> {risk:vuln=(vuln3,)} )]
            ''')

            bund = await core.callStorm('''
            init { $bundle = $lib.stix.export.bundle() }
            entity:campaign
            $bundle.add($node)
            fini { return($bundle) }''')
            self.reqValidStix(bund)
            s_json.reqjsonsafe(bund)
            self.bundeq(self.getTestBundle('risk0.json'), bund)

    async def test_stix_import(self):
        async with self.getTestCore() as core:
            config = await core.callStorm('return($lib.stix.import.config())')
            self.nn(config.get('objects'))

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            stix = s_common.yamlload(self.getTestFilePath('stix_import', 'oasis-example-00.json'))
            msgs = await core.stormlist('yield $lib.stix.import.ingest($stix)', opts={'view': viewiden, 'vars': {'stix': stix}})
            # self.stormHasNoWarnErr(msgs)
            # threat-actor "Adversary Bravo" now maps to risk:threat (not entity:contact)
            self.len(1, await core.nodes('risk:threat:name="adversary bravo"', opts={'view': viewiden}))
            self.len(1, await core.nodes('it:software', opts={'view': viewiden}))
            # attack-pattern "Phishing" now maps to meta:technique (previously dropped)
            self.len(1, await core.nodes('meta:technique:name="phishing"', opts={'view': viewiden}))

            # Pass in a heavy dict object
            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            stix = s_common.yamlload(self.getTestFilePath('stix_import', 'oasis-example-00.json'))
            q = '''init { $data = ({"id": $stix.id, "type": $stix.type, "objects": $stix.objects}) }
            yield $lib.stix.import.ingest($data)'''
            msgs = await core.stormlist(q, opts={'view': viewiden, 'vars': {'stix': stix}})
            self.len(1, await core.nodes('risk:threat:name="adversary bravo"', opts={'view': viewiden}))
            self.len(1, await core.nodes('it:software', opts={'view': viewiden}))

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            stix = s_common.yamlload(self.getTestFilePath('stix_import', 'apt1.json'))
            msgs = await core.stormlist('yield $lib.stix.import.ingest($stix)', opts={'view': viewiden, 'vars': {'stix': stix}})
            # attack-patterns are now handled (+7 nodes in nodesbyid) so refs count increases from 34 to 41
            self.len(41, await core.nodes('doc:report -(refs)> *', opts={'view': viewiden}))
            self.len(1, await core.nodes('it:sec:stix:bundle:id', opts={'view': viewiden}))
            self.len(3, await core.nodes('it:sec:stix:indicator -(refs)> inet:fqdn', opts={'view': viewiden}))
            # intrusion-set and threat-actors map to risk:threat (1 + 5 = 6 total)
            self.len(6, await core.nodes('risk:threat', opts={'view': viewiden}))
            # 7 attack-pattern objects now produce meta:technique nodes
            self.len(7, await core.nodes('meta:technique', opts={'view': viewiden}))

            stix = s_common.yamlload(self.getTestFilePath('stix_import', 'apt1.json'))

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            msgs = await core.stormlist('''
                $config = $lib.stix.import.config()
                $config.bundle = (null)
                $storm = ${[ it:cmd=$object.name ] return($node)}
                $config.objects."threat-actor" = ({"storm": $storm})
                yield $lib.stix.import.ingest($stix, config=$config)
            ''', opts={'view': viewiden, 'vars': {'stix': stix}})
            self.len(5, await core.nodes('it:cmd', opts={'view': viewiden}))
            self.len(0, await core.nodes('it:sec:stix:bundle:id', opts={'view': viewiden}))

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            msgs = await core.stormlist('''
                $config = $lib.stix.import.config()
                $storm00 = ${ $lib.raise(omg, omg) }
                $config.objects."threat-actor" = ({"storm": $storm00})
                $config.relationships = ([{
                    "type": [(null), "indicates", (null)],
                    "storm": $storm00,
                }])
                yield $lib.stix.import.ingest($stix, config=$config)
            ''', opts={'view': viewiden, 'vars': {'stix': stix}})
            self.stormIsInWarn('Error during STIX import callback for threat-actor:', msgs)
            self.stormIsInWarn("Error during STIX import callback for (None, 'indicates', None): StormRaise", msgs)

            # NOTE: we mutate the APT1 stix here...
            stix['objects'].append({
                'type': 'relationship',
                'id': 'relationship--6598bf44-1c10-4218-af9f-aaaaaaaaaaaa',
                'relationship_type': 'frobs',
                'source_ref': 'threat-actor--6d179234-61fc-40c4-ae86-3d53308d8e65',
                'target_ref': 'threat-actor--d84cf283-93be-4ca7-890d-76c63eff3636',
            })
            stix['objects'].append({
                'type': 'relationship',
                'id': 'relationship--6598bf44-1c10-4218-af9f-bbbbbbbbbbbb',
                'relationship_type': 'gronks',
                'source_ref': 'threat-actor--6d179234-61fc-40c4-ae86-3d53308d8e65',
                'target_ref': 'threat-actor--d84cf283-93be-4ca7-890d-76c63eff3636',
            })
            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            msgs = await core.stormlist('''
                $config = $lib.stix.import.config()
                $storm00 = ${ [ it:cmd=$n1node.props.name ] return($node) }
                $config.relationships = ([{
                    "type": [(null), "frobs", (null)],
                    "storm": $storm00,
                }])
                yield $lib.stix.import.ingest($stix, config=$config)
            ''', opts={'view': viewiden, 'vars': {'stix': stix}})

            nodes = [mesg[1] for mesg in msgs if mesg[0] == 'node']
            self.len(1, [n for n in nodes if n[0][0] == 'it:cmd'])
            self.stormIsInWarn("STIX bundle ingest has no relationship definition for: ('threat-actor', 'gronks', 'threat-actor')", msgs)

            msgs = await core.stormlist('yield $lib.stix.import.ingest(({}), newp)')
            self.stormIsInErr('config must be a dictionary', msgs)

            msgs = await core.stormlist('yield $lib.stix.import.ingest(({}), ({"relationships": 5}))')
            self.stormIsInErr('Error processing relationships', msgs)

            msgs = await core.stormlist('yield $lib.stix.import.ingest(({}), ({"bundle": 3}))')
            self.stormIsInErr('bundle value must be a dictionary', msgs)

            msgs = await core.stormlist('yield $lib.stix.import.ingest(({}), ({"bundle": {"storm": 3}}))')
            self.stormIsInErr('storm query must be a string', msgs)

            msgs = await core.stormlist('yield $lib.stix.import.ingest(({"objects": 3}), ({}))')
            self.stormIsInErr('data.objects must be array', msgs)

            stix = s_json.jsload(self.getTestFilePath('stix_import', 'scos.json'))

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            q = '''init { $data = ({"id": $stix.id, "type": $stix.type, "objects": $stix.objects}) }
            yield $lib.stix.import.ingest($data)'''
            msgs = await core.stormlist(q, opts={'view': viewiden, 'vars': {'stix': stix}})

            opts = {'view': viewiden}
            self.len(1, await core.nodes('file:bytes:sha256=71935c8b268ebbd1dfee73198e1767a2e02c85b1780c6a7322445520484ebba3', opts=opts))

            files = await core.nodes('file:bytes', opts=opts)
            self.len(2, files)

            file = await core.nodes('file:bytes:sha1=669a1e53b9dd9df3474300d3d959bb85bad75945', opts=opts)
            self.len(1, file)
            self.propeq(file[0], 'md5', 'fa818a259cbed7ce8bc2a22d35a464fc')
            self.propeq(file[0], 'sha512', '3069af3e0a19d4c47ebcfe37327b059d1862b60a780a34b9bcd2c42b304efbe6d3ed321cbd1ffbdeabc83537f0cb8b4adeeeaaa262bb745770a5ca671519c52d')
            self.propeq(file[0], 'name', 'license')
            self.propeq(file[0], 'size', 11358)

            ipv4 = await core.nodes('inet:ip +:version=4', opts=opts)
            self.len(1, ipv4)
            self.eq(ipv4[0].repr(), '10.147.20.97')

            ipv6 = await core.nodes('inet:ip +:version=6', opts=opts)
            self.len(1, ipv6)
            self.eq(ipv6[0].repr(), 'fe80::2421:75ff:feaa:37cb')

            url = await core.nodes('inet:url', opts=opts)
            self.len(1, url)
            self.eq(url[0].repr(), 'https://foo.bar.baz.vertex.link/myurl.php')

            gloc = await core.nodes('geo:place', opts=opts)
            self.len(3, gloc)

            place = await core.nodes('geo:place:country:code=cn', opts=opts)
            self.len(1, place)
            self.propeq(place[0], 'name', 'China')

            addr = await core.nodes('geo:place:address', opts=opts)
            self.len(1, addr)
            self.propeq(addr[0], 'address', '1234 Jefferson Drive')
            self.propeq(addr[0], 'desc', "It's a magical place!")

            latlong = await core.nodes('geo:place:latlong', opts=opts)
            self.len(1, latlong)

            fqdn = await core.nodes('inet:fqdn', opts=opts)
            self.len(7, fqdn)
            self.isin('google.com', [x.repr() for x in fqdn])

    async def test_stix_import_per_bundle_salt(self):
        '''
        Verify that reporter-scoped SDO forms use $salt=$bundle.id for per-bundle
        idempotency. Re-ingesting the same bundle produces no new nodes. Same-named
        entities across different bundles share a node via the gutor property-based
        deconfliction fallback. Different-named entities across bundles produce distinct
        nodes. Observables (inet:ip) are globally deconflicted without a salt.
        '''
        async with self.getTestCore() as core:

            bundle_a = {
                'type': 'bundle',
                'id': 'bundle--aaaaaaaa-0000-0000-0000-000000000001',
                'objects': [
                    {
                        'type': 'tool',
                        'id': 'tool--aaaaaaaa-0000-0000-0000-000000000002',
                        'name': 'mimikatz',
                    },
                    {
                        'type': 'threat-actor',
                        'id': 'threat-actor--aaaaaaaa-0000-0000-0000-000000000003',
                        'name': 'APT-X',
                    },
                    {
                        'type': 'ipv4-addr',
                        'id': 'ipv4-addr--aaaaaaaa-0000-0000-0000-000000000004',
                        'value': '1.2.3.4',
                    },
                ],
            }

            # Bundle B: same names for tool/threat-actor (different bundle id),
            # plus a new differently-named tool to verify distinct creation still works.
            bundle_b = {
                'type': 'bundle',
                'id': 'bundle--bbbbbbbb-0000-0000-0000-000000000001',
                'objects': [
                    {
                        'type': 'tool',
                        'id': 'tool--bbbbbbbb-0000-0000-0000-000000000002',
                        'name': 'mimikatz',
                    },
                    {
                        'type': 'tool',
                        'id': 'tool--bbbbbbbb-0000-0000-0000-000000000005',
                        'name': 'cobalt strike',
                    },
                    {
                        'type': 'ipv4-addr',
                        'id': 'ipv4-addr--bbbbbbbb-0000-0000-0000-000000000004',
                        'value': '1.2.3.4',
                    },
                ],
            }

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            opts = {'view': viewiden}

            # Ingest bundle A
            await core.stormlist('yield $lib.stix.import.ingest($b)', opts={**opts, 'vars': {'b': bundle_a}})

            # 1 tool -> 1 it:software; 1 threat-actor -> 1 risk:threat; 1 inet:ip
            self.len(1, await core.nodes('it:software:name=mimikatz', opts=opts))
            self.len(1, await core.nodes('risk:threat:name=apt-x', opts=opts))
            self.len(1, await core.nodes('inet:ip=1.2.3.4', opts=opts))

            # Record the GUID of the mimikatz node -- the $salt derives a per-bundle GUID
            sw_nodes = await core.nodes('it:software:name=mimikatz', opts=opts)
            mimikatz_guid_a = sw_nodes[0].ndef[1]

            # Re-ingest bundle A -- fully idempotent (same salt -> same guids, no new nodes)
            await core.stormlist('yield $lib.stix.import.ingest($b)', opts={**opts, 'vars': {'b': bundle_a}})
            self.len(1, await core.nodes('it:software:name=mimikatz', opts=opts))
            self.len(1, await core.nodes('risk:threat:name=apt-x', opts=opts))
            # GUID must be unchanged after idempotent re-ingest
            sw_after = await core.nodes('it:software:name=mimikatz', opts=opts)
            self.eq(mimikatz_guid_a, sw_after[0].ndef[1])

            # Ingest bundle B -- same-named "mimikatz" shares the existing node (gutor
            # property-based deconfliction); the new "cobalt strike" creates a distinct node.
            await core.stormlist('yield $lib.stix.import.ingest($b)', opts={**opts, 'vars': {'b': bundle_b}})

            # "mimikatz" is shared across the two bundles (property fallback; 1 node)
            self.len(1, await core.nodes('it:software:name=mimikatz', opts=opts))
            # "cobalt strike" only in bundle B -- a new distinct node
            self.len(1, await core.nodes('it:software:name="cobalt strike"', opts=opts))
            # Total: 2 distinct it:software nodes (mimikatz + cobalt strike)
            self.len(2, await core.nodes('it:software', opts=opts))

            # Only one shared inet:ip (observables are globally deconflicted, no salt)
            self.len(1, await core.nodes('inet:ip=1.2.3.4', opts=opts))

    async def test_stix_import_reporter_config(self):
        '''
        Verify that config["reporter"] is threaded into ingest as $reporter and applied
        as :reporter:name on reporter-scoped SDO nodes when supplied.
        '''
        async with self.getTestCore() as core:

            bundle = {
                'type': 'bundle',
                'id': 'bundle--cccccccc-0000-0000-0000-000000000001',
                'objects': [
                    {
                        'type': 'tool',
                        'id': 'tool--cccccccc-0000-0000-0000-000000000002',
                        'name': 'psexec',
                    },
                    {
                        'type': 'threat-actor',
                        'id': 'threat-actor--cccccccc-0000-0000-0000-000000000003',
                        'name': 'Cozy Bear',
                    },
                    {
                        'type': 'attack-pattern',
                        'id': 'attack-pattern--cccccccc-0000-0000-0000-000000000004',
                        'name': 'Spear Phishing',
                    },
                ],
            }

            viewiden = await core.callStorm('return($lib.view.get().fork().iden)')
            opts = {'view': viewiden}

            # Ingest without reporter -- :reporter:name should be unset
            await core.stormlist('yield $lib.stix.import.ingest($b)', opts={**opts, 'vars': {'b': bundle}})
            sw_nodes = await core.nodes('it:software:name=psexec', opts=opts)
            self.len(1, sw_nodes)
            self.none(sw_nodes[0].get('reporter:name'))

            # Ingest a second bundle with the same names but with reporter configured
            bundle2 = dict(bundle)
            bundle2 = {
                'type': 'bundle',
                'id': 'bundle--dddddddd-0000-0000-0000-000000000001',
                'objects': [
                    {
                        'type': 'tool',
                        'id': 'tool--dddddddd-0000-0000-0000-000000000002',
                        'name': 'psexec',
                    },
                    {
                        'type': 'threat-actor',
                        'id': 'threat-actor--dddddddd-0000-0000-0000-000000000003',
                        'name': 'Cozy Bear',
                    },
                    {
                        'type': 'attack-pattern',
                        'id': 'attack-pattern--dddddddd-0000-0000-0000-000000000004',
                        'name': 'Spear Phishing',
                    },
                ],
            }
            q = '''
                $config = $lib.stix.import.config()
                $config.reporter = "CrowdStrike"
                yield $lib.stix.import.ingest($b, config=$config)
            '''
            await core.stormlist(q, opts={**opts, 'vars': {'b': bundle2}})

            # The second bundle's nodes carry :reporter:name; the first bundle's do not
            named = await core.nodes('it:software:name=psexec +:reporter:name', opts=opts)
            self.len(1, named)
            self.propeq(named[0], 'reporter:name', 'CrowdStrike')

            threat_named = await core.nodes('risk:threat:name="cozy bear" +:reporter:name', opts=opts)
            self.len(1, threat_named)
            self.propeq(threat_named[0], 'reporter:name', 'CrowdStrike')

            tech_named = await core.nodes('meta:technique:name="spear phishing" +:reporter:name', opts=opts)
            self.len(1, tech_named)
            self.propeq(tech_named[0], 'reporter:name', 'CrowdStrike')

    async def test_stix_export_custom(self):

        async with self.getTestCore() as core:

            bund = await core.callStorm('''
                init {
                    $config = $lib.stix.export.config()

                    // register a custom object type so we pass validation
                    // (dictionary contents are reserved for future use )

                    $config.custom.objects."vtx-mitigation" = ({})

                    $config.forms."risk:mitigation" = ({
                        "default": "vtx-mitigation",
                        "stix": {
                            "vtx-mitigation": {
                                "props": {
                                    "desc": "return($desc)",
                                    "name": "{+:name return(:name)} return($node.repr())",
                                    "created": "return($lib.stix.export.timestamp(.created))",
                                    "modified": "return($lib.stix.export.timestamp(.created))",
                                },
                            },
                        },
                    })

                    $bundle = $lib.stix.export.bundle(config=$config)
                }

                [ risk:mitigation=c4f6dc09f1e1e6b7e7b05c9ce4186ce8 :name="patch stuff and do things" ]
                $desc = "scopevar"
                $bundle.add($node)

                fini { return($bundle) }
            ''')

            self.eq('vtx-mitigation--2df2a437-e372-468b-b989-d01753603659', bund['objects'][1]['id'])
            self.eq('scopevar', bund['objects'][1]['desc'])
            self.eq('patch stuff and do things', bund['objects'][1]['name'])
            self.nn(bund['objects'][1]['created'])
            self.nn(bund['objects'][1]['modified'])

            with self.raises(s_exc.BadConfValu):
                await core.callStorm('''
                    init {
                        $config = $lib.stix.export.config()
                        $config.custom.objects.NEWP = ({})
                        $bundle = $lib.stix.export.bundle(config=$config)
                    }
                    fini { return($bundle) }
                ''')

    async def test_stix_export_pivots(self):

        async with self.getTestCore() as core:
            await core.nodes('[ inet:dns:a=(vertex.link, 1.2.3.4) ]')

            with self.raises(s_exc.BadConfValu):
                await core.callStorm('''
                    $config = $lib.stix.export.config()
                    $config.forms."inet:fqdn".stix."domain-name".pivots = ([
                        {"storm": 10}
                    ])
                    $bundle = $lib.stix.export.bundle(config=$config)
                ''')

            with self.raises(s_exc.BadConfValu):
                await core.callStorm('''
                    $config = $lib.stix.export.config()
                    $config.forms."inet:fqdn".stix."domain-name".pivots = ([
                        {"storm": "woot", "stixtype": "newp"}
                    ])
                    $bundle = $lib.stix.export.bundle(config=$config)
                ''')

            bund = await core.callStorm('''
                init {
                    $config = $lib.stix.export.config()
                    $config.forms."inet:fqdn".stix."domain-name".pivots = ([
                        {"storm": "-> inet:dns:a -> inet:ip", "stixtype": "ipv4-addr"}
                    ])
                    $bundle = $lib.stix.export.bundle(config=$config)
                }

                inet:fqdn=vertex.link
                $bundle.add($node)

                fini { return($bundle) }
            ''')
            stixids = [obj['id'] for obj in bund['objects']]
            self.isin('ipv4-addr--afc9edd4-61dd-5bd7-85c1-71e8032843e7', stixids)

    async def test_stix_revs(self):

        async with self.getTestCore() as core:
            await core.nodes('[risk:mitigation=* :name=bar +(addresses)> {[ meta:technique=* :name=foo ]} ]')

            with self.raises(s_exc.BadConfValu):
                bund = await core.callStorm('''
                    $config = $lib.stix.export.config()
                    $config.forms."meta:technique".stix."attack-pattern".revs = (["a"])
                    $bundle = $lib.stix.export.bundle(config=$config)
                    meta:technique
                    $bundle.add($node, "attack-pattern")
                    fini { return($bundle) }
                ''')

            bund = await core.callStorm('''
                $bundle = $lib.stix.export.bundle()
                meta:technique
                $bundle.add($node, "attack-pattern")
                fini { return($bundle) }
            ''')
            rels = [sobj for sobj in bund['objects'] if sobj.get('relationship_type') == 'mitigates']
            self.len(1, rels)
            self.true(rels[0]['target_ref'].startswith('attack-pattern--'))
            self.true(rels[0]['source_ref'].startswith('course-of-action--'))

    async def test_stix_export_dyndefault(self):

        async with self.getTestCore() as core:
            await core.nodes('[ it:dev:str=foo it:dev:str=bar ]')

            bund = await core.callStorm('''
                init {
                    $config = $lib.stix.export.config()
                    $config.forms."it:dev:str"=({
                        "dynopts": ["location"],
                        "dyndefault": "+it:dev:str=foo { return(location) }",
                        "stix": {
                            "location": {"props": {"name": "return($node.repr())"}}
                        }
                    })
                    $bundle = $lib.stix.export.bundle(config=$config)
                }

                it:dev:str
                $bundle.add($node)

                fini { return($bundle) }
            ''')

            locs = [obj for obj in bund['objects'] if obj['type'] == 'location']
            self.len(1, locs)
            self.eq(locs[0]['name'], 'foo')
