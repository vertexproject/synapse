
import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.json as s_json
import synapse.lib.const as s_const
import synapse.lib.scrape as s_scrape
import synapse.lib.version as s_version


import synapse.tests.files as s_t_files
import synapse.tests.utils as s_t_utils
import synapse.tests.test_lib_scrape as s_t_scrape

class InfotechModelTest(s_t_utils.SynTest):

    async def test_infotech_basics(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('''[
                it:sec:cwe=CWE-120
                    :name=omg
                    :desc=omgwtfbbq
                    :url=https://cwe.mitre.org/data/definitions/120.html
                    :parents=(CWE-119,)
                    :seen=(20210202, 20210203)
            ]''')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:sec:cwe', 'CWE-120'))
            self.propeq(nodes[0], 'name', 'omg')
            self.propeq(nodes[0], 'desc', 'omgwtfbbq')
            self.propeq(nodes[0], 'url', 'https://cwe.mitre.org/data/definitions/120.html')
            self.propeq(nodes[0], 'parents', ('CWE-119',))
            self.propeq(nodes[0], 'seen', (1612224000000000, 1612310400000000, 86400000000))

            nodes = await core.nodes('''[
                it:exec:thread=*
                    :proc=* as it:exec:proc
                    :period=(20210202, 20210203)
                    :exitcode=0
                    :exe=* as file:bytes
                    :sandbox:file=* as file:bytes
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].ndef[1])
            self.propeq(nodes[0], 'period', (1612224000000000, 1612310400000000, 86400000000))
            self.propeq(nodes[0], 'exitcode', 0)
            self.len(1, await core.nodes('it:exec:thread :proc -> it:exec:proc'))
            self.len(1, await core.nodes('it:exec:thread :exe -> file:bytes'))
            self.len(1, await core.nodes('it:exec:thread :sandbox:file -> file:bytes'))
            self.false(core.model.prop('it:exec:thread:exe').deprecated)
            self.false(core.model.prop('it:exec:thread:sandbox:file').deprecated)
            self.eq(['it:host:exec:exe', 'it:host:activity:exe'], core.model.prop('it:exec:thread:exe').ifaces)

            nodes = await core.nodes('''[
                it:exec:lib:load=*
                    :proc=* as it:exec:proc
                    :va=0x00a000
                    :time=20210202
                    :path=/home/invisigoth/rootkit.so
                    :file=* as file:bytes
                    :sandbox:file=* as file:bytes
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].ndef[1])
            self.nn(nodes[0].get('proc'))
            self.propeq(nodes[0], 'va', 0x00a000)
            self.propeq(nodes[0], 'time', 1612224000000000)
            self.len(1, await core.nodes('it:exec:lib:load :file -> file:bytes'))
            self.len(1, await core.nodes('it:exec:lib:load :proc -> it:exec:proc'))
            self.len(1, await core.nodes('it:exec:lib:load -> file:path +file:path=/home/invisigoth/rootkit.so'))
            self.len(1, await core.nodes('it:exec:lib:load :sandbox:file -> file:bytes'))

            nodes = await core.nodes('''[
                it:exec:lib:unload=*
                    :proc=* as it:exec:proc
                    :va=0x00a000
                    :time=20210203
                    :path=/home/invisigoth/rootkit.so
                    :file=* as file:bytes
                    :sandbox:file=* as file:bytes
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].ndef[1])
            self.nn(nodes[0].get('proc'))
            self.propeq(nodes[0], 'va', 0x00a000)
            self.propeq(nodes[0], 'time', 1612310400000000)
            self.len(1, await core.nodes('it:exec:lib:unload :file -> file:bytes'))
            self.len(1, await core.nodes('it:exec:lib:unload :proc -> it:exec:proc'))
            self.len(1, await core.nodes('it:exec:lib:unload -> file:path +file:path=/home/invisigoth/rootkit.so'))
            self.len(1, await core.nodes('it:exec:lib:unload :sandbox:file -> file:bytes'))

            nodes = await core.nodes('''[
                it:exec:mmap:add=*
                    :proc=* as it:exec:proc
                    :va=0x00a000
                    :size=4096
                    :perms:read=1
                    :perms:write=0
                    :perms:execute=1
                    :created=20210202
                    :deleted=20210203
                    :path=/home/invisigoth/rootkit.so
                    :hash:sha256=ad9f4fe922b61e674a09530831759843b1880381de686a43460a76864ca0340c
                    :sandbox:file=* as file:bytes
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].ndef[1])
            self.nn(nodes[0].get('proc'))
            self.propeq(nodes[0], 'va', 0x00a000)
            self.propeq(nodes[0], 'size', 4096)
            self.propeq(nodes[0], 'perms:read', 1)
            self.propeq(nodes[0], 'perms:write', 0)
            self.propeq(nodes[0], 'perms:execute', 1)
            self.propeq(nodes[0], 'created', 1612224000000000)
            self.propeq(nodes[0], 'deleted', 1612310400000000)
            self.propeq(nodes[0], 'hash:sha256', 'ad9f4fe922b61e674a09530831759843b1880381de686a43460a76864ca0340c')
            self.len(1, await core.nodes('it:exec:mmap:add -> crypto:hash:sha256'))
            self.len(1, await core.nodes('it:exec:mmap:add :proc -> it:exec:proc'))
            self.len(1, await core.nodes('it:exec:mmap:add -> file:path +file:path=/home/invisigoth/rootkit.so'))
            self.len(1, await core.nodes('it:exec:mmap:add :sandbox:file -> file:bytes'))

            nodes = await core.nodes('''[
                it:exec:proc=80e6c59d9c349ac15f716eaa825a23fa
                    :exitcode=0
                    :sandbox:file=* as file:bytes
                    :name=RunDLL32
                    :path=c:/windows/system32/rundll32.exe
            ]''')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[1], '80e6c59d9c349ac15f716eaa825a23fa')
            self.propeq(nodes[0], 'exitcode', 0)
            self.propeq(nodes[0], 'name', 'RunDLL32')
            self.propeq(nodes[0], 'path', 'c:/windows/system32/rundll32.exe')
            self.len(1, await core.nodes('it:exec:proc:path.base=rundll32.exe'))
            self.len(1, await core.nodes('it:exec:proc=80e6c59d9c349ac15f716eaa825a23fa :sandbox:file -> file:bytes'))
            self.false(core.model.prop('it:exec:proc:sandbox:file').deprecated)
            self.eq(['it:host:exec:host', 'it:host:activity:host'], core.model.prop('it:exec:proc:host').ifaces)

            nodes = await core.nodes('''[
                it:av:scan:result=*
                    :time=20231117
                    :verdict=suspicious
                    :scanner={[ it:software=* :name="visi scan" ]}
                    :scanner:name="visi scan"
                    :categories=("Foo  Bar", "baz faz")
                    :signame=omgwtfbbq
                    :target={[ file:bytes=({"sha256": "80e6c59d9c349ac15f716eaa825a23fa80e6c59d9c349ac15f716eaa825a23fa"}) ]}
                    :multi:scan={[ it:av:scan:result=*
                        :scanner:name="visi total"
                        :multi:count=10
                        :multi:count:benign=3
                        :multi:count:unknown=1
                        :multi:count:suspicious=4
                        :multi:count:malicious=2
                    ]}
            ]''')
            self.propeq(nodes[0], 'time', 1700179200000000)
            self.propeq(nodes[0], 'verdict', 30)
            self.propeq(nodes[0], 'scanner:name', 'visi scan')
            self.propeq(nodes[0], 'target', 'fa1caa2924199d7b4bab0f57ebdbb7ec')
            self.propeq(nodes[0], 'signame', 'omgwtfbbq')
            self.propeq(nodes[0], 'categories', ('Foo Bar', 'baz faz'))

            self.len(1, await core.nodes('it:av:scan:result:scanner:name="visi scan" -> file:bytes'))
            self.len(1, await core.nodes('it:av:scan:result:scanner:name="visi scan" -> it:software'))
            self.len(1, await core.nodes('it:av:scan:result:scanner:name="visi scan" -> it:av:signame'))
            self.len(1, await core.nodes('it:av:scan:result:scanner:name="visi scan" -> it:softwarename'))

            nodes = await core.nodes('it:av:scan:result:scanner:name="visi total"')
            self.len(1, nodes)

            self.propeq(nodes[0], 'multi:count', 10)
            self.propeq(nodes[0], 'multi:count:benign', 3)
            self.propeq(nodes[0], 'multi:count:unknown', 1)
            self.propeq(nodes[0], 'multi:count:suspicious', 4)
            self.propeq(nodes[0], 'multi:count:malicious', 2)

            self.len(1, await core.nodes('it:av:scan:result:scanner:name="visi total" -> it:av:scan:result +:scanner:name="visi scan"'))

            q = '''
            [ it:network=(vertex, ops, lan)
                :desc="Vertex Project Operations LAN"
                :name="opslan.lax.vertex.link"
                :net="10.1.0.0/16"
                :type=virtual.sdn
                :dns:resolvers=(udp://1.2.3.4:53, tcp://1.2.3.4:99)
            ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:network', s_common.guid(('vertex', 'ops', 'lan'))))
            self.propeq(nodes[0], 'desc', 'Vertex Project Operations LAN')
            self.propeq(nodes[0], 'name', 'opslan.lax.vertex.link')
            self.propeq(nodes[0], 'net', ((4, 167837696), (4, 167903231)))
            self.propeq(nodes[0], 'type', 'virtual.sdn.')
            self.propeq(nodes[0], 'dns:resolvers', ('udp://1.2.3.4:53', 'tcp://1.2.3.4:99'))

            nodes = await core.nodes('''[
                it:sec:stix:indicator=*
                    :id=zoinks
                    :name=woot
                    :confidence=90
                    :revoked=(false)
                    :desc="my neato indicator"
                    :pattern="some rule text"
                    :pattern_type=yara
                    :created=20240815
                    :updated=20240815
                    :labels=(hehe, haha)
                    :valid_from=20240815
                    :valid_until=20240815
                    +(detects)> {[ entity:campaign=(foo, bar) ]}
            ]''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'zoinks')
            self.propeq(nodes[0], 'name', 'woot')
            self.propeq(nodes[0], 'confidence', 90)
            self.propeq(nodes[0], 'revoked', False)
            self.propeq(nodes[0], 'desc', 'my neato indicator')
            self.propeq(nodes[0], 'pattern', 'some rule text')
            self.propeq(nodes[0], 'pattern_type', 'yara')
            self.propeq(nodes[0], 'labels', ('haha', 'hehe'))
            self.propeq(nodes[0], 'created', 1723680000000000)
            self.propeq(nodes[0], 'updated', 1723680000000000)
            self.propeq(nodes[0], 'valid_from', 1723680000000000)
            self.propeq(nodes[0], 'valid_until', 1723680000000000)
            self.len(1, await core.nodes('it:sec:stix:indicator -(detects)> entity:campaign'))

            nodes = await core.nodes('''
                [ it:host:hosted:url=({[ it:host=* ]}, https://vertex.link)
                    :seen=20251113
                ]
            ''')

            self.len(1, nodes)
            self.nn(nodes[0].get('host'))
            self.propeq(nodes[0], 'url', 'https://vertex.link')
            self.propeq(nodes[0], 'seen', (1762992000000000, 1762992000000001, 1))
            self.len(1, await core.nodes('it:host:hosted:url -> it:host'))
            self.len(1, await core.nodes('it:host:hosted:url -> inet:url'))

            nodes = await core.nodes('''
                [ it:dev:function:sample=*
                    :function={[ it:dev:function=* :id=VISI-10 :name=foobar :desc=Woot ]}
                    :file=* as file:bytes
                    :file:offs=10
                ]
            ''')
            self.nn(nodes[0].get('file'))
            self.nn(nodes[0].get('function'))
            self.propeq(nodes[0], 'file:offs', 10)
            self.len(1, await core.nodes('it:dev:function:sample -> it:dev:function +:name=foobar'))

    async def test_infotech_android(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('[it:os:android:perm="Foo Perm"]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:os:android:perm', 'Foo Perm'))

            nodes = await core.nodes('[it:os:android:intent="Foo Intent"]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:os:android:intent', 'Foo Intent'))

            softver = s_common.guid()
            opts = {'vars': {'softver': softver}}

            # guid-form comp fields (app -> it:software) must be supplied as a node
            # reference; a bare guid is no longer normed via the poly default types.
            nodes = await core.nodes('[it:os:android:ilisten=({[it:software=$softver]}, "Listen Test")]', opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:os:android:ilisten', (('it:software', softver), ('it:os:android:intent', 'Listen Test'))))
            self.propeq(node, 'app', softver)
            self.propeq(node, 'intent', 'Listen Test')

            nodes = await core.nodes('[it:os:android:ibroadcast=({[it:software=$softver]}, "Broadcast Test")]', opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:os:android:ibroadcast', (('it:software', softver), ('it:os:android:intent', 'Broadcast Test'))))
            self.propeq(node, 'app', softver)
            self.propeq(node, 'intent', 'Broadcast Test')

            nodes = await core.nodes('[it:os:android:reqperm=({[it:software=$softver]}, "Test Perm")]', opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:os:android:reqperm', (('it:software', softver), ('it:os:android:perm', 'Test Perm'))))
            self.propeq(node, 'app', softver)
            self.propeq(node, 'perm', 'Test Perm')

    async def test_it_forms_simple(self):
        async with self.getTestCore() as core:
            display = core.model.type('it:log:event').info.get('display')
            self.eq(['time', 'host::name', 'service:platform::name', 'mesg'],
                    [col['opts']['name'] for col in display['columns']])

            place = s_common.guid()
            nodes = await core.nodes('[it:hostname="Bobs    Computer"]')
            self.len(1, nodes)
            node = nodes[0]
            # it:hostname is now a base:name (text) type: case preserving and onespace
            self.eq(node.ndef, ('it:hostname', 'Bobs Computer'))

            # the comparison is case insensitive so the node deconflicts to a single node
            nodes = await core.nodes('[it:hostname="bobs computer"]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:hostname', 'Bobs Computer'))

            self.len(1, await core.nodes('it:hostname="BOBS COMPUTER"'))
            self.len(1, await core.nodes('it:hostname^="bobs"'))

            q = '''
            [ it:software:image=(ubuntu, 24.10, amd64, vhdx)
                :name="ubuntu-24.10-amd64.vhdx"
                :published=202405170940
                :publisher={[ entity:contact=(blackout,) :name=blackout ]}
                :creator={[ inet:service:account=* :username=visi ]}
                :parents={[ it:software:image=* :name=zoom ]}
            ]
            '''
            nodes = await core.nodes(q)
            self.len(1, nodes)
            self.len(1, nodes[0].get('parents'))
            self.eq(nodes[0].ndef, ('it:software:image', s_common.guid(('ubuntu', '24.10', 'amd64', 'vhdx'))))
            self.propeq(nodes[0], 'name', 'ubuntu-24.10-amd64.vhdx')
            self.propeq(nodes[0], 'published', 1715938800000000)
            self.propeq(nodes[0], 'publisher', s_common.guid(('blackout',)))

            # it:physical:host carries the phys:object interface (place/phys props)
            nodes = await core.nodes('''
                [ it:physical:host=*

                    :id=foo123
                    :name="Bobs laptop"
                    :desc="Bobs paperweight"

                    :ip=1.2.3.4
                    :place=* as geo:place
                    :place:latlong=(0, 0)

                    :os=* as it:software
                    :image={ it:software:image | limit 1 }
                    :serial=111-222
                    :place:loc=us.hehe.haha
                    :operator={[ entity:contact=* ]}
                    :org=* as ou:org

                    :phys:mass=10kg
                    :phys:width=5m
                    :phys:height=10m
                    :phys:length=20m
                    :phys:volume=1000l
                ]
            ''')
            self.len(1, nodes)

            self.propeq(nodes[0], 'id', 'foo123')
            self.propeq(nodes[0], 'name', 'Bobs laptop')
            self.propeq(nodes[0], 'desc', 'Bobs paperweight')
            self.propeq(nodes[0], 'ip', (4, 0x01020304))
            self.propeq(nodes[0], 'place:latlong', (0.0, 0.0))
            self.propeq(nodes[0], 'place:loc', 'us.hehe.haha')
            self.propeq(nodes[0], 'phys:mass', '10000')
            self.propeq(nodes[0], 'phys:width', 5000)
            self.propeq(nodes[0], 'phys:height', 10000)
            self.propeq(nodes[0], 'phys:length', 20000)
            self.propeq(nodes[0], 'phys:volume', '1000000')

            self.len(1, await core.nodes('it:host :os -> it:software'))
            self.len(1, await core.nodes('it:host :org -> ou:org'))
            self.len(1, await core.nodes('it:physical:host :place -> geo:place'))
            self.len(1, await core.nodes('it:host :operator -> entity:contact'))

            host = node

            nodes = await core.nodes(r'''
            [ it:storage:volume=(smb, 192.168.0.10, c$, temp)
                :name="\\\\192.168.0.10\\c$\\temp"
                :size=(10485760)
                :type=windows.smb.share
            ]
            ''')

            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:storage:volume', s_common.guid(('smb', '192.168.0.10', 'c$', 'temp'))))
            self.propeq(nodes[0], 'name', '\\\\192.168.0.10\\c$\\temp')
            self.propeq(nodes[0], 'size', s_const.mebibyte * 10)
            self.propeq(nodes[0], 'type', 'windows.smb.share.')
            volume = nodes[0]

            nodes = await core.nodes(r'''
                [ it:storage:mount=*
                    :host={ it:host | limit 1 }
                    :path="z:\\"
                    :volume={ it:storage:volume | limit 1 }
                ]
            ''')
            self.len(1, nodes)
            self.len(1, await core.nodes('it:storage:mount :host -> it:host'))
            self.len(1, await core.nodes('it:storage:mount :path -> file:path'))
            self.len(1, await core.nodes('it:storage:mount :volume -> it:storage:volume'))

            nodes = await core.nodes('[it:dev:int=0x61c88648]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:dev:int', 1640531528))

            nodes = await core.nodes('''[
                it:sec:cve=CVE-2013-9999
                    //:nist:nvd:source=NistSource
                    //:nist:nvd:published=2021-10-11
                    //:nist:nvd:modified=2021-10-11

                    //:cisa:kev:name=KevName
                    //:cisa:kev:desc=KevDesc
                    //:cisa:kev:action=KevAction
                    //:cisa:kev:vendor=KevVendor
                    //:cisa:kev:product=KevProduct
                    //:cisa:kev:added=2022-01-02
                    //:cisa:kev:duedate=2022-01-02
            ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:sec:cve', 'CVE-2013-9999'))
            # self.propeq(node, 'nist:nvd:source', 'nistsource')
            # self.propeq(node, 'nist:nvd:published', 1633910400000000)
            # self.propeq(node, 'nist:nvd:modified', 1633910400000000)
            # self.propeq(node, 'cisa:kev:name', 'KevName')
            # self.propeq(node, 'cisa:kev:desc', 'KevDesc')
            # self.propeq(node, 'cisa:kev:action', 'KevAction')
            # self.propeq(node, 'cisa:kev:vendor', 'kevvendor')
            # self.propeq(node, 'cisa:kev:product', 'kevproduct')
            # self.propeq(node, 'cisa:kev:added', 1641081600000000)
            # self.propeq(node, 'cisa:kev:duedate', 1641081600000000)

            nodes = await core.nodes('[ it:sec:cve=cve-2010-9998 ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:sec:cve', 'CVE-2010-9998'))

            nodes = await core.nodes('it:sec:cve^=cve-2010')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:sec:cve', 'CVE-2010-9998'))

            nodes = await core.nodes('[it:sec:cve=$valu]', opts={'vars': {'valu': 'CVE\u20122013\u20131138'}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:sec:cve', 'CVE-2013-1138'))

            nodes = await core.nodes('[it:sec:cve=$valu]', opts={'vars': {'valu': 'CVE\u20112013\u20140001'}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:sec:cve', 'CVE-2013-0001'))

            nodes = await core.nodes('[ it:adid=visi ]')
            self.eq(('it:adid', 'visi'), nodes[0].ndef)

            nodes = await core.nodes('''
                init {
                    $host = $lib.guid()
                    $acct = $lib.guid()
                }
                [
                    it:host:account=$acct
                        :host=$host as it:host
                        :username=visi
                        :profile={[ entity:contact=* :email=visi@vertex.link ]}
                        :period=(2024, *)

                    (it:host:session=*
                        :period=(20210314,202103140201)
                        :account=$acct as it:host:account
                        :server:host=$host as it:host)
                ]
            ''')
            self.len(2, nodes)
            self.propeq(nodes[0], 'username', 'visi')
            self.nn(nodes[0].get('host'))
            self.propeq(nodes[0], 'period', (1704067200000000, 9223372036854775806, 18446744073709551614))
            self.nn(nodes[0].get('profile'))

            self.nn(nodes[1].get('server:host'))
            self.nn(nodes[1].get('account'))
            self.propeq(nodes[1], 'period', (1615680000000000, 1615687260000000, 7260000000))

            nodes = await core.nodes('''
                [ it:host:login=*
                    :account={ it:host:account:username=visi }
                    :success=true
                    :credential={[ auth:passwd=cool ]}
                    :flow={[ inet:flow=(foo,) ]}
                    :session={ it:host:session }
                ]
            ''')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'it:host:login')
            self.nn(nodes[0].get('account'))
            self.propeq(nodes[0], 'success', True)
            self.nn(nodes[0].get('credential'))
            self.nn(nodes[0].get('flow'))
            self.nn(nodes[0].get('session'))

            # Sample SIDs from here:
            # https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-dtyp/81d92bba-d22b-4a8c-908a-554ab29148ab
            sids = [
                'S-1-0-0', 'S-1-1-0', 'S-1-2-0', 'S-1-2-1', 'S-1-3', 'S-1-3-0',
                'S-1-3-1', 'S-1-3-2', 'S-1-3-3', 'S-1-3-4', 'S-1-5', 'S-1-5-1',
                'S-1-5-2', 'S-1-5-3', 'S-1-5-4', 'S-1-5-6', 'S-1-5-7', 'S-1-5-8',
                'S-1-5-9', 'S-1-5-10', 'S-1-5-11', 'S-1-5-12', 'S-1-5-13', 'S-1-5-14',
                'S-1-5-15', 'S-1-5-17', 'S-1-5-18', 'S-1-5-19', 'S-1-5-20',
                'S-1-5-21-0-0-0-496', 'S-1-5-21-0-0-0-497', 'S-1-5-32-544',
                'S-1-5-32-545', 'S-1-5-32-546', 'S-1-5-32-547', 'S-1-5-32-548',
                'S-1-5-32-549', 'S-1-5-32-550', 'S-1-5-32-551', 'S-1-5-32-552',
                'S-1-5-32-554', 'S-1-5-32-555', 'S-1-5-32-556', 'S-1-5-32-557',
                'S-1-5-32-558', 'S-1-5-32-559', 'S-1-5-32-560', 'S-1-5-32-561',
                'S-1-5-32-562', 'S-1-5-32-568', 'S-1-5-32-569', 'S-1-5-32-573',
                'S-1-5-32-574', 'S-1-5-32-575', 'S-1-5-32-576', 'S-1-5-32-577',
                'S-1-5-32-578', 'S-1-5-32-579', 'S-1-5-32-580', 'S-1-5-32-582',
                'S-1-5-33', 'S-1-5-64-10', 'S-1-5-64-14', 'S-1-5-64-21', 'S-1-5-65-1',
                'S-1-5-80', 'S-1-5-80-0', 'S-1-5-83-0', 'S-1-5-84-0-0-0-0-0',
                'S-1-5-90-0', 'S-1-5-113', 'S-1-5-114', 'S-1-5-1000', 'S-1-15-2-1',
                'S-1-16-0', 'S-1-16-4096', 'S-1-16-8192', 'S-1-16-8448', 'S-1-16-12288',
                'S-1-16-16384', 'S-1-16-20480', 'S-1-16-28672', 'S-1-18-1', 'S-1-18-2',
                'S-1-18-3', 'S-1-18-4', 'S-1-18-5', 'S-1-18-6',
            ]

            opts = {'vars': {'sids': sids}}
            nodes = await core.nodes('for $sid in $sids {[ it:host:windows:account=* :id=$sid ]}', opts=opts)
            self.len(88, nodes)

            nodes = await core.nodes('inet:email=visi@vertex.link -> entity:contact -> it:host:account -> it:host:session :server:host -> it:host')
            self.len(1, nodes)
            self.eq('it:host', nodes[0].ndef[0])

            self.len(1, await core.nodes('inet:email=visi@vertex.link -> entity:contact -> it:host:account -> it:host:login -> inet:flow'))

            # test inet:proto:link interface properties on it:host:login
            nodes = await core.nodes('''
                init {
                    $chost = $lib.guid()
                    $shost = $lib.guid()
                }
                [
                    it:host:login=*
                        :client=tcp://1.2.3.4:5678
                        :client:host=$chost as it:host
                        :server=tcp://5.6.7.8:443
                        :server:host=$shost as it:host
                ]
            ''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'client', 'tcp://1.2.3.4:5678')
            self.nn(nodes[0].get('client:host'))
            self.propeq(nodes[0], 'server', 'tcp://5.6.7.8:443')
            self.nn(nodes[0].get('server:host'))

            nodes = await core.nodes('''[
                it:log:event=*
                    :mesg=foobar
                    :data=(foo, bar, baz)
                    :severity=debug

                    :host={it:host | limit 1}
                    :sandbox:file=* as file:bytes
                    :service:platform=* as inet:service:platform
                    :service:account=* as inet:service:account
            ]''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'severity', 10)
            self.propeq(nodes[0], 'mesg', 'foobar')
            self.propeq(nodes[0], 'data', ('foo', 'bar', 'baz'))
            # check that the host activity model was inherited
            self.nn(nodes[0].get('host'))
            self.len(1, await core.nodes('it:log:event :sandbox:file -> file:bytes'))
            self.len(1, await core.nodes('it:log:event :service:account -> inet:service:account'))
            self.len(1, await core.nodes('it:log:event :service:platform -> inet:service:platform'))

            nodes = await core.nodes('it:host | limit 1 | [ :keyboard:layout=qwerty :keyboard:language={[ lang:language=({"code": "en-US"}) ]} ]')
            self.len(1, nodes)
            self.nn(nodes[0].get('keyboard:language'))
            self.len(1, await core.nodes('it:host:keyboard:layout=QWERTY'))
            self.len(1, await core.nodes('lang:language:code=en-US -> it:host'))

            self.true(core.model.form('it:adid').implements('it:host:identifier'))
            nodes = await core.nodes('it:host | limit 1 | [ :identifiers={[ it:adid=hostadid ]} ]')
            self.len(1, nodes)
            self.len(1, nodes[0].get('identifiers'))
            self.len(1, await core.nodes('it:host :identifiers -> it:adid +it:adid=hostadid'))

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('it:host | limit 1 | [ :identifiers={[ tel:mob:imsi=310150123456789 ]} ]')

            nodes = await core.nodes('''
                it:host | limit 1 |
                [ :domain={[ inet:service:platform=*
                    :name=vertex
                    :type=microsoft.activedirectory
                    :desc="the vertex project domain"
                    :provider={[ ou:org=* ]} ]}
                ]
            ''')
            self.len(1, nodes)
            self.nn(nodes[0].get('domain'))

            nodes = await core.nodes('it:host :domain -> inet:service:platform')
            self.len(1, nodes)
            self.nn(nodes[0].get('provider'))
            self.propeq(nodes[0], 'name', 'vertex')
            self.propeq(nodes[0], 'desc', 'the vertex project domain')
            self.propeq(nodes[0], 'type', 'microsoft.activedirectory.')

    async def test_it_host_account_subforms(self):

        async with self.getTestCore() as core:

            # Test it:host:posix:account with all props
            nodes = await core.nodes('''
                $host = $lib.guid()
                [
                    it:host:posix:account=*
                        :username=visi
                        :host=$host as it:host
                        :id=1001
                        :gid=1001
                        :gecos=42
                        :home=/home/visi
                        :shell=/bin/bash
                        :period=(2024, *)
                        :profile={[ entity:contact=* :email=visi@vertex.link ]}
                        :service:account={[ inet:service:account=* ]}
                ]
            ''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:host:posix:account')
            self.propeq(node, 'username', 'visi')
            self.nn(node.get('host'))
            self.propeq(node, 'id', 1001, type='it:os:posix:id')
            self.propeq(node, 'gid', 1001, type='it:os:posix:id')
            self.propeq(node, 'gecos', '42')
            self.propeq(node, 'home', '/home/visi')
            self.propeq(node, 'shell', '/bin/bash')
            self.propeq(node, 'period', (1704067200000000, 9223372036854775806, 18446744073709551614))
            self.nn(node.get('profile'))
            self.nn(node.get('service:account'))

            # Test it:host:windows:account with all props
            nodes = await core.nodes('''
                $host = $lib.guid()
                [
                    it:host:windows:account=*
                        :username=admin
                        :host=$host as it:host
                        :id=S-1-5-21-0-0-0-500
                        :period=(2024, *)
                        :profile={[ entity:contact=* :email=admin@vertex.link ]}
                        :service:account={[ inet:service:account=* ]}
                ]
            ''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:host:windows:account')
            self.propeq(node, 'username', 'admin')
            self.nn(node.get('host'))
            self.propeq(node, 'id', 'S-1-5-21-0-0-0-500', type='it:os:windows:sid')
            self.propeq(node, 'period', (1704067200000000, 9223372036854775806, 18446744073709551614))
            self.nn(node.get('profile'))
            self.nn(node.get('service:account'))

            # Test :id on parent it:host:account with base:id value
            nodes = await core.nodes('[it:host:account=* :id=acct-12345]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'acct-12345', type='base:id')

            # Verify querying it:host:account returns parent and child form nodes
            nodes = await core.nodes('it:host:account')
            posix = [n for n in nodes if n.ndef[0] == 'it:host:posix:account']
            windows = [n for n in nodes if n.ndef[0] == 'it:host:windows:account']
            self.len(1, posix)
            self.len(1, windows)

            # Verify pivot from child forms works
            self.len(1, await core.nodes('it:host:posix:account :host -> it:host'))
            self.len(1, await core.nodes('it:host:windows:account :host -> it:host'))

            # Test it:host:group:membership for account-in-group membership
            nodes = await core.nodes('''
                [
                    it:host:group:membership=*
                        :member={ it:host:posix:account:id=1001 }
                        :group={[ it:host:posix:group=* :id=1001 ]}
                        :period=(2024, *)
                ]
            ''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:host:group:membership')
            self.nn(node.get('member'))
            self.nn(node.get('group'))
            self.propeq(node, 'period', (1704067200000000, 9223372036854775806, 18446744073709551614))

            # Verify pivots through the membership form
            self.len(1, await core.nodes('it:host:group:membership :member -> it:host:account'))
            self.len(1, await core.nodes('it:host:group:membership :group -> it:host:group'))

            # Test negative integer rejected by it:os:posix:id
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[it:host:posix:account=* :id=-1]')

    async def test_it_host_subforms(self):

        async with self.getTestCore() as core:

            # it:host inheritance hierarchy:
            #   it:host
            #     it:physical:host  (+ phys:object)
            #     it:virtual:host
            #       it:cloud:host   (+ inet:service:object)
            self.eq(core.model.form('it:physical:host').type.subof, 'it:host')
            self.eq(core.model.form('it:virtual:host').type.subof, 'it:host')
            self.eq(core.model.form('it:cloud:host').type.subof, 'it:virtual:host')

            # phys:object and biz:manufactured moved off it:host onto it:physical:host
            self.false(core.model.form('it:host').implements('phys:object'))
            self.true(core.model.form('it:physical:host').implements('phys:object'))
            self.false(core.model.form('it:virtual:host').implements('phys:object'))
            self.false(core.model.form('it:cloud:host').implements('phys:object'))

            self.false(core.model.form('it:host').implements('biz:manufactured'))
            self.true(core.model.form('it:physical:host').implements('biz:manufactured'))
            self.false(core.model.form('it:cloud:host').implements('biz:manufactured'))

            # inet:service:object lives only on it:cloud:host (and not its ancestors)
            self.false(core.model.form('it:host').implements('inet:service:object'))
            self.false(core.model.form('it:virtual:host').implements('inet:service:object'))
            self.true(core.model.form('it:cloud:host').implements('inet:service:object'))
            self.false(core.model.form('it:host:tenancy').implements('inet:service:object'))

            # it:host implements it:component, which supplies meta:havable, geo:locatable,
            # meta:observable, entity:creatable, and risk:exploitable to it:host and all subforms
            self.true(core.model.form('it:host').implements('it:component'))
            self.true(core.model.form('it:cloud:host').implements('it:component'))
            self.true(core.model.form('it:host').implements('meta:havable'))
            self.true(core.model.form('it:host').implements('geo:locatable'))
            self.true(core.model.form('it:host').implements('meta:observable'))
            self.true(core.model.form('it:host').implements('entity:creatable'))
            self.true(core.model.form('it:host').implements('risk:exploitable'))
            self.true(core.model.form('it:cloud:host').implements('meta:havable'))
            self.true(core.model.form('it:cloud:host').implements('geo:locatable'))
            self.true(core.model.form('it:cloud:host').implements('meta:observable'))

            # risk:targetable is declared on it:host and reaches all of the subforms
            self.true(core.model.form('it:host').implements('risk:targetable'))
            self.true(core.model.form('it:physical:host').implements('risk:targetable'))
            self.true(core.model.form('it:virtual:host').implements('risk:targetable'))
            self.true(core.model.form('it:cloud:host').implements('risk:targetable'))
            self.false(core.model.form('it:host:tenancy').implements('risk:targetable'))

            # it:component supplies :hardware, :serial, :parent, and :period to it:host
            host = core.model.form('it:host')
            self.nn(host.prop('hardware'))
            self.nn(host.prop('serial'))
            self.nn(host.prop('parent'))
            self.nn(host.prop('period'))

            # it:cloud:host inherits the :parent declared by it:virtual:host
            cparent = core.model.prop('it:cloud:host:parent')
            self.eq(core.model.prop('it:virtual:host:parent').typedef, cparent.typedef)
            self.eq('The host which runs the cloud host.', cparent.info.get('doc'))

            # a base it:host can be geolocated (geo:locatable) without phys:object
            nodes = await core.nodes('[ it:host=* :place:loc=us.ny ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'place:loc', 'us.ny')

            # create an it:cloud:host setting inherited it:host props and inet:service:object props
            nodes = await core.nodes('''
                [ it:cloud:host=*
                    :name="cloud instance"
                    :ip=1.2.3.4
                    :os=* as it:software
                    :seen=(2024, *)
                    :url=https://cloud.vertex.link/instance
                    :status=available
                    :period=(2024, *)
                    :platform={[ inet:service:platform=* ]}
                ]
            ''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:cloud:host')
            self.propeq(node, 'name', 'cloud instance')
            self.propeq(node, 'ip', (4, 0x01020304))
            self.nn(node.get('os'))
            self.propeq(node, 'seen', (1704067200000000, 9223372036854775806, 18446744073709551614))
            self.propeq(node, 'url', 'https://cloud.vertex.link/instance')
            self.propeq(node, 'status', 'available')
            self.nn(node.get('platform'))

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('it:cloud:host [ :parent={[ it:nic=* ]} ]')

            # create an it:physical:host setting inherited it:host props and phys:object props
            nodes = await core.nodes('''
                [ it:physical:host=*
                    :name="rack server"
                    :phys:mass=10kg
                    :place=* as geo:place
                ]
            ''')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'it:physical:host')
            self.propeq(nodes[0], 'name', 'rack server')
            self.propeq(nodes[0], 'phys:mass', '10000')
            self.nn(nodes[0].get('place'))

            # create an it:virtual:host with its :parent host
            nodes = await core.nodes('''
                [ it:virtual:host=*
                    :name="vm guest"
                    :parent={[ it:physical:host=* :name=hypervisor ]}
                ]
            ''')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'it:virtual:host')
            self.propeq(nodes[0], 'name', 'vm guest')
            self.nn(nodes[0].get('parent'))
            self.len(1, await core.nodes('it:virtual:host:name="vm guest" :parent -> it:host'))

            # lifting parent forms returns child-form nodes
            #   it:host x1 (base), it:cloud:host x1, it:physical:host x2 (rack server + hypervisor), it:virtual:host x1
            self.len(5, await core.nodes('it:host'))
            self.len(2, await core.nodes('it:physical:host'))
            self.len(2, await core.nodes('it:virtual:host'))
            self.len(1, await core.nodes('it:cloud:host'))
            self.len(1, await core.nodes('it:cloud:host :platform -> inet:service:platform'))

            # risk:targetable allows an actor to be linked to a host with a targeted edge
            nodes = await core.nodes('[ risk:threat=* :name=apt1 ] [ +(targeted)> { it:host } ]')
            self.len(1, nodes)
            self.len(5, await core.nodes('risk:threat:name=apt1 -(targeted)> risk:targetable'))
            self.len(5, await core.nodes('it:host <(targeted)- risk:threat'))

            # it:host:tenancy keeps its own props (incl. :period) but not the inet:service:object props
            nodes = await core.nodes('''
                [ it:host:tenancy=*
                    :parent={[ it:host=* :name=parent ]}
                    :tenant={[ it:host=* :name=tenant ]}
                    :period=(2024, *)
                ]
            ''')
            self.len(1, nodes)
            self.nn(nodes[0].get('parent'))
            self.nn(nodes[0].get('tenant'))
            self.propeq(nodes[0], 'period', (1704067200000000, 9223372036854775806, 18446744073709551614))
            self.none(core.model.form('it:host:tenancy').prop('url'))

    async def test_it_host_group_subforms(self):

        async with self.getTestCore() as core:

            # Test it:host:posix:group with all props
            nodes = await core.nodes('''
                $host = $lib.guid()
                [
                    it:host:posix:group=*
                        :id=1001
                        :name=developers
                        :desc="the developers group"
                        :host=$host as it:host
                        :service:role={[ inet:service:role=* ]}
                ]
            ''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:host:posix:group')
            self.propeq(node, 'id', 1001, type='it:os:posix:id')
            self.propeq(node, 'name', 'developers')
            self.propeq(node, 'desc', 'the developers group')
            self.nn(node.get('host'))
            self.nn(node.get('service:role'))

            # Test it:host:windows:group with all props
            nodes = await core.nodes('''
                $host = $lib.guid()
                [
                    it:host:windows:group=*
                        :id=S-1-5-32-544
                        :name=administrators
                        :host=$host as it:host
                ]
            ''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:host:windows:group')
            self.propeq(node, 'id', 'S-1-5-32-544', type='it:os:windows:sid')
            self.propeq(node, 'name', 'administrators')
            self.nn(node.get('host'))

            # Test :id on parent it:host:group with base:id value
            nodes = await core.nodes('[it:host:group=* :id=grp-12345]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'grp-12345', type='base:id')

            # Verify querying it:host:group returns parent and child form nodes
            nodes = await core.nodes('it:host:group')
            posix = [n for n in nodes if n.ndef[0] == 'it:host:posix:group']
            windows = [n for n in nodes if n.ndef[0] == 'it:host:windows:group']
            self.len(1, posix)
            self.len(1, windows)

            # Verify pivot from child forms works
            self.len(1, await core.nodes('it:host:posix:group :host -> it:host'))
            self.len(1, await core.nodes('it:host:windows:group :host -> it:host'))

            # Test it:host:group:membership for nested group membership
            nodes = await core.nodes('''
                [
                    it:host:group:membership=*
                        :member={ it:host:posix:group:id=1001 }
                        :group={[ it:host:posix:group=* :id=3001 ]}
                        :period=(2024, *)
                ]
            ''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:host:group:membership')
            self.nn(node.get('member'))
            self.nn(node.get('group'))
            self.propeq(node, 'period', (1704067200000000, 9223372036854775806, 18446744073709551614))

            # Verify pivots through the membership form
            self.len(1, await core.nodes('it:host:group:membership :member -> it:host:group'))
            self.len(1, await core.nodes('it:host:group:membership :group -> it:host:group'))

            # Test negative integer rejected by it:os:posix:id
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[it:host:posix:group=* :id=-1]')

    async def test_it_software(self):
        # Test all prodsoft and prodsoft associated linked forms
        async with self.getTestCore() as core:
            display = core.model.type('it:software').info.get('display')
            self.eq(['name', 'names', 'reporter:name', 'tag'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('''[
                it:software=*
                    :id="Foo "
                    :tag=cno.mal.cobaltstrike
                    :name="Balloon Maker"
                    :names=("clowns inc",)
                    :type=hehe.haha
                    :desc="Pennywise's patented balloon blower upper"
                    :url=https://vertex.link/products/balloonmaker
                    :version=V1.0.1-beta+exp.sha.5114f85
                    :released="2018-04-03 08:44:22"
                    :risk:score=highest
                    :seen=(20180101, 20190101)
                    +(runson)> {[ it:software=({"name": "linux"}) ]}
                    +(runson)> {[ it:hardware=({"name": "amd64"}) ]}
            ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'id', 'Foo')
            self.propeq(node, 'tag', 'cno.mal.cobaltstrike')
            self.propeq(node, 'name', 'Balloon Maker')
            self.propeq(node, 'desc', "Pennywise's patented balloon blower upper")
            self.propeq(node, 'url', 'https://vertex.link/products/balloonmaker')
            self.propeq(node, 'released', 1522745062000000)
            self.propeq(node, 'version', 'V1.0.1-beta+exp.sha.5114f85')
            self.propeq(node, 'risk:score', 50)
            self.nn(node.get('seen'))
            self.len(1, await core.nodes('it:software:name="balloon maker" -> it:software:type:taxonomy'))
            self.len(2, await core.nodes('it:softwarename="balloon maker" -> it:software -> it:softwarename'))
            self.len(1, await core.nodes('it:software:id=Foo -(runson)> it:software +:name=linux'))
            self.len(1, await core.nodes('it:software:id=Foo -(runson)> it:hardware +:name=amd64'))

            self.len(1, nodes := await core.nodes('[ it:software=({"name": "clowns inc"}) ]'))
            self.eq(node.ndef, nodes[0].ndef)

            # meta:observable lets a software name record when it was observed
            self.true(core.model.form('it:softwarename').implements('meta:observable'))
            nodes = await core.nodes('[ it:softwarename=outlook :seen=(20210101, 20210201) ]')
            self.len(1, nodes)
            self.nn(nodes[0].get('seen'))
            self.len(1, await core.nodes('it:softwarename:seen.min=20210101'))

            self.len(1, await core.nodes('''
                [ inet:fqdn=outlook-368.com +(resembles)> {[ it:softwarename=outlook ]} ]
            '''))
            self.len(1, await core.nodes('inet:fqdn=outlook-368.com -(resembles)> it:softwarename'))

            # Test 'vers' semver brute forcing. version.semver is now a single
            # sortable int (packVersionCore); these are all brute-forced
            # (non-semver) strings, so they carry no pre-release rank.
            testvectors = [
                ('1', (1, 0, 0)),
                ('2.0A1', (2, 0, 0)),
                ('2016-03-01', (2016, 3, 1)),
                ('1.2.windows-RC1', (1, 2, 0)),
                ('3.4', (3, 4, 0)),
                ('1.3a2.dev12', (1, 0, 0)),
                ('v2.4.0.0-1', (2, 4, 0)),
                ('v2.4.1.0-0.3.rc1', (2, 4, 1)),
                ('0.18rc2', (0, 0, 0)),
                ('OpenSSL_1_0_2l', (1, 0, 0)),
            ]

            for tv, (major, minor, patch) in testvectors:
                nodes = await core.nodes('[it:software=* :version=$valu]', opts={'vars': {'valu': tv}})
                self.len(1, nodes)
                node = nodes[0]
                self.propeq(node, 'version.semver', s_version.packVersionCore(major, minor, patch))

            nodes = await core.nodes('[it:software=* :version=$valu]', opts={'vars': {'valu': ''}})
            self.len(1, nodes)
            self.propeq(nodes[0], 'version', '')
            self.none(nodes[0].get('version.semver'))

    async def test_it_form_callbacks(self):
        async with self.getTestCore() as core:
            nodes = await core.nodes('[it:dev:str="evil RAT"]')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:dev:str', 'evil RAT'))

    async def test_it_semvertype(self):
        async with self.getTestCore() as core:
            t = core.model.type('it:semver')

            RANK_DEV = s_version.RANK_DEV
            RANK_PRE_NUMERIC = s_version.RANK_PRE_NUMERIC
            RANK_ALPHA = s_version.RANK_ALPHA
            RANK_BETA = s_version.RANK_BETA
            RANK_RC = s_version.RANK_RC
            RANK_PRE_OTHER = s_version.RANK_PRE_OTHER
            RANK_RELEASE = s_version.RANK_RELEASE

            # it:semver normalizes to a single sortable int:
            # packVersionCore(major, minor, patch, rank). A purely-numeric
            # pre-release identifier buckets at RANK_PRE_NUMERIC (below alpha);
            # any other unrecognized tier buckets at RANK_PRE_OTHER (above rc,
            # below release); a missing pre-release is RANK_RELEASE.
            testvectors = (
                # (input, major, minor, patch, rank)
                ('1.2.3', 1, 2, 3, RANK_RELEASE),
                ('0.0.1', 0, 0, 1, RANK_RELEASE),
                ('1.2.3-alpha', 1, 2, 3, RANK_ALPHA),
                ('1.2.3-alpha.1', 1, 2, 3, RANK_ALPHA),
                ('1.2.3-0.3.7', 1, 2, 3, RANK_PRE_NUMERIC),
                ('1.2.3-x.7.z.92', 1, 2, 3, RANK_PRE_OTHER),
                ('1.2.3-alpha+001', 1, 2, 3, RANK_ALPHA),
                ('1.2.3+20130313144700', 1, 2, 3, RANK_RELEASE),
                ('1.2.3-beta+exp.sha.5114f85', 1, 2, 3, RANK_BETA),
                # Real world examples
                ('1.2.3-B5CD5743F', 1, 2, 3, RANK_PRE_OTHER),
                ('V1.2.3', 1, 2, 3, RANK_RELEASE),
                ('V1.4.0-RC0', 1, 4, 0, RANK_RC),
                ('v2.4.1-0.3.rc1', 2, 4, 1, RANK_PRE_NUMERIC),
                ('0.18.1', 0, 18, 1, RANK_RELEASE),
                ('3.0.0a20260617', 3, 0, 0, RANK_ALPHA),
                ('3.0.0b2', 3, 0, 0, RANK_BETA),
                # Brute forced strings (no parseable pre-release -> release)
                ('1', 1, 0, 0, RANK_RELEASE),
                ('1.2', 1, 2, 0, RANK_RELEASE),
                ('2.0A1', 2, 0, 0, RANK_RELEASE),
                ('0.18rc2', 0, 0, 0, RANK_RELEASE),
                ('0.0.00001', 0, 0, 1, RANK_RELEASE),
                ('2016-03-01', 2016, 3, 1, RANK_RELEASE),
                ('v2.4.0.0-1', 2, 4, 0, RANK_RELEASE),
                ('1.3a2.dev12', 1, 0, 0, RANK_RELEASE),
                ('OpenSSL_1_0_2l', 1, 0, 0, RANK_RELEASE),
                ('1.2.windows-RC1', 1, 2, 0, RANK_RELEASE),
                ('v2.4.1.0-0.3.rc1', 2, 4, 1, RANK_RELEASE),
            )

            for v, major, minor, patch, rank in testvectors:
                valu, rdict = await t.norm(v)
                self.eq(valu, s_version.packVersionCore(major, minor, patch, rank))

            # Integer inputs are treated as a legacy packVersion() triple and
            # re-encoded into the new sortable core int.
            intvectors = (0, 1, 2, 0xFFFFF, 0xFFFFF + 1, 0xdeadb33f1337133, 0xFFFFFFFFFFFFFFF)
            for i in intvectors:
                valu, rdict = await t.norm(i)
                self.eq(valu, s_version.packVersionCore(*s_version.unpackVersion(i)))

            testvectors_bad = (
                # invalid ints
                -1,
                s_version.mask60 + 1,
                # Just bad input
                '   ',
                ' alpha ',
                # A PEP 440 epoch is not valid SemVer; it:semver rejects it (use it:version).
                '3!1.2.3',
                '3!3.0.0b2',
            )
            for v in testvectors_bad:
                with self.raises(s_exc.BadTypeValu):
                    await t.norm(v)

            # repr reconstructs major.minor.patch plus a coarse pre-release tier
            # tag (exact pre-release/build text is intentionally not retained by
            # it:semver -- the full string lives on it:version).
            testvectors_repr = (
                ('0.0.0', '0.0.0'),
                ('0.0.1', '0.0.1'),
                ('1.2.3', '1.2.3'),
                ('1.2.3-alpha', '1.2.3-alpha'),
                ('1.2.3-alpha.1', '1.2.3-alpha'),
                ('1.2.3-beta+exp.sha.5114f85', '1.2.3-beta'),
                ('V1.4.0-RC0', '1.4.0-rc'),
                ('3.0.0a20260617', '3.0.0-alpha'),
                ('1.2.3-z', '1.2.3-other'),
            )
            for v, e in testvectors_repr:
                norm, info = await t.norm(v)
                self.eq(t.repr(norm), e)

            # Ordering is now true SemVer 2.0.0 precedence: a pre-release sorts
            # BELOW its base release, alpha < beta < rc.
            alpha, _ = await t.norm('1.0.0-alpha')
            beta, _ = await t.norm('1.0.0-beta')
            rc, _ = await t.norm('1.0.0-rc1')
            base, _ = await t.norm('1.0.0')
            self.true(alpha < beta < rc < base)

            # An unrecognized pre-release tag ranks above rc (closer to
            # release) rather than colliding with alpha -- so it no longer
            # sorts below an earlier recognized tier like beta.
            unk, _ = await t.norm('1.0.0-z')
            self.true(rc < unk < base)
            self.true(unk > beta)

            # A purely-numeric pre-release identifier sorts below alpha (and so
            # below every alphanumeric pre-release), per SemVer precedence.
            num, _ = await t.norm('1.0.0-0.3.7')
            self.true(num < alpha)
            self.true(num < base)

            eqfunc = await t.getCmprCtor('=')('1.0.0')
            self.false(await eqfunc(alpha))
            self.true(await eqfunc(base))

            gefunc = await t.getCmprCtor('>=')('1.0.0')
            self.false(await gefunc(alpha))
            self.true(await gefunc(base))

            nefunc = await t.getCmprCtor('!=')('1.0.0')
            self.true(await nefunc(alpha))

            lefunc = await t.getCmprCtor('<=')('1.0.0')
            self.true(await lefunc(alpha))

            gtfunc = await t.getCmprCtor('>')('0.9.0')
            self.true(await gtfunc(alpha))

            ltfunc = await t.getCmprCtor('<')('1.0.0')
            self.true(await ltfunc(alpha))

            infunc = await t.getCmprCtor('in=')(['1.0.0', '2.0.0'])
            self.false(await infunc(alpha))
            self.true(await infunc(base))

            rangefunc = await t.getCmprCtor('range=')(('1.0.0-alpha', '1.5.0'))
            self.true(await rangefunc(alpha))
            self.false(await rangefunc((await t.norm('2.0.0'))[0]))

            with self.raises(s_exc.BadTypeValu):
                await t.getCmprCtor('range=')('1.0.0')

            rangecmprs = await t.getStorCmprs('range=', ('1.0.0', '1.5.0'))
            self.eq(rangecmprs, (('range=', (base, (await t.norm('1.5.0'))[0]), t.stortype),))

    async def test_it_version_compare(self):
        async with self.getTestCore() as core:

            versions = (
                '1.0.0-alpha', '1.0.0a1', '1.0.0a2', '1.0.0-rc1', '1.0.0',
                '1.0.0.post1', '2.0.0', '1!0.5.0', 'notaversion',
            )
            for i, ver in enumerate(versions):
                await core.nodes(f'[ it:hardware=(hw, {i}) :version=$v ]', opts={'vars': {'v': ver}})

            async def vers(query):
                nodes = await core.nodes(query)
                return sorted(n.get('version')[1] for n in nodes)

            # ordered/range comparisons on the bare it:version value follow PEP 440
            self.eq(['1!0.5.0', '1.0.0', '1.0.0.post1', '2.0.0'],
                    await vers('it:hardware:version >= "1.0.0"'))
            self.eq(['1.0.0', '1.0.0-alpha', '1.0.0-rc1', '1.0.0a1', '1.0.0a2'],
                    await vers('it:hardware:version <= "1.0.0"'))
            # the coarse index bands 1.0.0a1 and 1.0.0a2 together; the refine pass
            # drops the false positive so '> 1.0.0a1' excludes 1.0.0a1 but keeps a2.
            self.eq(['1!0.5.0', '1.0.0', '1.0.0-rc1', '1.0.0.post1', '1.0.0a2', '2.0.0'],
                    await vers('it:hardware:version > "1.0.0a1"'))
            self.eq(['1.0.0-alpha', '1.0.0-rc1', '1.0.0a1', '1.0.0a2'],
                    await vers('it:hardware:version*range=("1.0.0-alpha", "1.0.0-rc1")'))
            # the PEP 440 epoch dominates ordering: only epoch >= 1 matches
            self.eq(['1!0.5.0'], await vers('it:hardware:version >= "1!0.0.0"'))
            # a non-version string is absent from the index (never matches a range lift)
            self.notin('notaversion', await vers('it:hardware:version >= "0.0.0"'))

            # the StorTypeVers side index is lifted in reverse too; these four
            # match values occupy distinct coarse bands, so reverse order is the
            # exact descending coarse order.
            self.eq(['1!0.5.0', '2.0.0', '1.0.0.post1', '1.0.0'],
                    [n.get('version')[1] for n in await core.nodes('reverse(it:hardware:version >= "1.0.0")')])
            # a reverse range lift returns the same membership (intra-band order
            # among the alpha-tier matches is nid-dependent, so compare as a set)
            self.eq(['1.0.0-alpha', '1.0.0-rc1', '1.0.0a1', '1.0.0a2'],
                    sorted(n.get('version')[1] for n in await core.nodes('reverse(it:hardware:version*range=("1.0.0-alpha", "1.0.0-rc1"))')))

            # equality/regex/prefix on the bare value remain plain string ops
            self.eq(['1.0.0'], await vers('it:hardware:version = "1.0.0"'))
            self.eq(['1.0.0', '1.0.0-alpha', '1.0.0-rc1', '1.0.0.post1', '1.0.0a1', '1.0.0a2'],
                    await vers('it:hardware:version ^= "1.0.0"'))

            # re-setting a node's :version updates the side index (old coarse
            # bound no longer matches, new one does); this exercises the
            # StorTypeVers old-value cleanup path in _editPropSet.
            await core.nodes('it:hardware=(hw, 4) [ :version="3.0.0" ]')
            self.eq(['1!0.5.0', '2.0.0', '3.0.0'], await vers('it:hardware:version >= "2.0.0"'))
            self.notin('1.0.0', await vers('it:hardware:version <= "1.5.0"'))

            # deleting the prop removes the side-index row (exercises _editPropDel)
            await core.nodes('it:hardware=(hw, 6) [ -:version ]')
            self.eq(['1!0.5.0', '3.0.0'], await vers('it:hardware:version >= "2.0.0"'))

            t = core.model.type('it:version')

            # a comparison against a non-version value is a bad type
            for cmpr in ('>=', '<=', '>', '<'):
                with self.raises(s_exc.BadTypeValu):
                    await t.getCmprCtor(cmpr)('notaversion')

            with self.raises(s_exc.BadTypeValu):
                await t.getCmprCtor('range=')(('notaversion', '1.0.0'))

            # range= requires a 2-tuple
            with self.raises(s_exc.BadTypeValu):
                await t.getCmprCtor('range=')('1.0.0')

            # getStorCmprs also raises on a bad ordered/range RHS (lift path)
            with self.raises(s_exc.BadTypeValu):
                await t.getStorCmprs('>=', 'notaversion')

            with self.raises(s_exc.BadTypeValu):
                await t.getStorCmprs('range=', ('1.0.0', 'notaversion'))

            # getSortKey supplies the ordering used by the min and max commands
            norm, info = await t.norm('1.0.0')
            indx = s_version.packVersionFull(0, 1, 0, 0, s_version.RANK_RELEASE)
            self.eq(indx, t.getSortKey(norm, virts=info.get('virts')))

            # the '_index' virt fast path and the parse fallback agree
            self.eq(indx, t.getSortKey(norm))

            # a version which does not parse has no ordering
            self.eq(s_common.novalu, t.getSortKey('notaversion'))

            # a non-str value (such as an unnormalized packVersion int) is already
            # sortable and is used as-is
            packed = s_version.packVersion(1, 0, 0)
            self.eq(packed, t.getSortKey(packed))

    async def test_it_forms_screenshot(self):
        async with self.getTestCore() as core:
            display = core.model.type('it:exec:screenshot').info.get('display')
            self.eq(['time', 'host::name', 'image::sha256'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('''[
                it:exec:screenshot=*
                    :host=* as it:host
                    :image=* as file:bytes
                    :desc=WootWoot
                    :sandbox:file=* as file:bytes
            ]''')

            self.len(1, nodes)
            self.eq('it:exec:screenshot', nodes[0].ndef[0])
            self.propeq(nodes[0], 'desc', 'WootWoot')

            self.len(1, await core.nodes('it:exec:screenshot :host -> it:host'))
            self.len(1, await core.nodes('it:exec:screenshot :image -> file:bytes'))
            self.len(1, await core.nodes('it:exec:screenshot :sandbox:file -> file:bytes'))

    async def test_it_host_telem(self):
        async with self.getTestCore() as core:

            display = core.model.type('it:host:telem').info.get('display')
            self.eq(['time', 'host::name', 'place:country:code', 'place:latlong'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('''[
                it:host:telem=*

                    :time=2001

                    :place={[ geo:place=* ]}
                    :place:loc=us
                    :place:latlong=(-1, 1)
                    :place:latlong:accuracy=100mm

                    :host={[ it:host=* ]}

                    :nic={[ it:nic=* ]}
                    :nic:link={[ inet:data:link=* ]}
                    :nic:mac="00:00:00:00:00:00"
                    :nic:ip=1.2.3.4

                    :contact={[ entity:contact=* ]}
                    :contact:name="Robert Grey"
                    :contact:email=clown@vertex.link
                    :contact:phone="123 456 7890"
                    :contact:identifiers={[ it:adid=someadid tel:mob:imsi=310150123456789 ]}

                    :app={[ it:software=* ]}
                    :request={[ inet:http:request=* ]}
                    :account={[ inet:service:account=* ]}
            ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:host:telem')
            self.propeq(node, 'time', 978307200000000)
            self.propeq(node, 'place:latlong', (-1.0, 1.0))
            self.propeq(node, 'place:loc', 'us')
            self.propeq(node, 'place:latlong:accuracy', 100)
            self.propeq(node, 'contact:phone', '1234567890')
            self.propeq(node, 'nic:mac', '00:00:00:00:00:00')
            self.propeq(node, 'nic:ip', (4, 0x01020304))
            self.propeq(node, 'contact:name', 'Robert Grey')
            self.propeq(node, 'contact:email', 'clown@vertex.link')

            self.len(1, await core.nodes('it:host:telem :place -> geo:place'))
            self.len(1, await core.nodes('it:host:telem :host -> it:host'))
            self.len(1, await core.nodes('it:host:telem :contact -> entity:contact'))
            self.len(1, await core.nodes('it:host:telem :app -> it:software'))
            self.len(1, await core.nodes('it:host:telem :nic -> it:nic'))
            self.len(1, await core.nodes('it:host:telem :nic:link -> inet:data:link'))
            self.len(1, await core.nodes('it:host:telem :request -> inet:http:request'))
            self.len(2, node.get('contact:identifiers'))
            self.len(1, await core.nodes('it:host:telem :contact:identifiers -> it:adid'))
            self.len(1, await core.nodes('it:host:telem :contact:identifiers -> tel:mob:imsi'))
            self.len(1, await core.nodes('it:host:telem :account -> inet:service:account'))

            # :account also accepts it:host:account
            nodes = await core.nodes('[ it:host:telem=* :host=* as it:host :account={[ it:host:account=* ]} ]')
            self.len(1, nodes)
            self.len(1, await core.nodes('it:host:telem :account -> it:host:account'))

    async def test_it_forms_hardware(self):
        async with self.getTestCore() as core:
            display = core.model.type('it:hardware').info.get('display')
            self.eq(['name', 'reporter:name', 'type'],
                    [col['opts']['name'] for col in display['columns']])

            self.true(core.model.form('it:hardware').implements('biz:manufactured'))
            self.true(core.model.form('it:hardware').implements('meta:reported'))
            nodes = await core.nodes('''[
                it:hardware=*
                    :name=xps13
                    :manufacturer={ gen.org dell }
                    :manufacturer:name=dell
                    :model=XPS13
                    :version=1.2.3
                    :type=pc.laptop
                    :desc=WootWoot
                    :released=20220202
                    :cpe=cpe:2.3:h:dell:xps13:*:*:*:*:*:*:*:*
                    :parts={[ it:hardware=* it:hardware=* ]}
                    :seen=20220101
                    :id=XPS-9315
                    :ids=(XPS-9310,)
                    :names=("xps 13",)
                    :reporter:name=acme
                    :reporter={[ ou:org=({"name": "acme"}) ]}
            ]''')
            self.propeq(nodes[0], 'name', 'xps13')
            self.propeq(nodes[0], 'desc', 'WootWoot')
            self.propeq(nodes[0], 'model', 'XPS13')
            self.propeq(nodes[0], 'version', '1.2.3')
            self.nn(nodes[0].get('seen'))
            self.propeq(nodes[0], 'version.semver', s_version.packVersionCore(1, 2, 3))
            self.propeq(nodes[0], 'cpe', 'cpe:2.3:h:dell:xps13:*:*:*:*:*:*:*:*')
            self.propeq(nodes[0], 'released', 1643760000000000)
            self.len(1, await core.nodes('it:hardware :type -> it:hardware:type:taxonomy'))
            self.len(2, await core.nodes('it:hardware:model=XPS13 -> it:hardware'))
            self.propeq(nodes[0], 'manufacturer:name', 'dell')
            self.propeq(nodes[0], 'id', 'XPS-9315')
            self.propeq(nodes[0], 'ids', ('XPS-9310',))
            self.propeq(nodes[0], 'names', ('xps 13',))
            self.propeq(nodes[0], 'reporter:name', 'acme')
            self.len(1, await core.nodes('it:hardware:id=XPS-9315 :reporter -> ou:org +:name=acme'))
            self.len(1, await core.nodes('it:hardware:version.semver >= 1.0.0'))
            self.len(1, await core.nodes('it:hardware:version +:version.semver >= 1.0.0'))
            self.len(1, await core.nodes('it:hardware -> ou:org +:name=dell'))

            # version-aware ordered/range comparisons on the bare it:version value
            self.len(1, await core.nodes('it:hardware:version >= "1.0.0"'))
            self.len(0, await core.nodes('it:hardware:version >= "2.0.0"'))
            self.len(1, await core.nodes('it:hardware:version < "2.0.0"'))
            self.len(1, await core.nodes('it:hardware:version*range=("1.0.0", "1.5.0")'))
            self.len(1, await core.nodes('it:hardware +:version > "1.2.0"'))

            # coverage for :version.semver accessors
            await core.nodes('it:hardware:version [ :version=woot ]')
            self.len(0, await core.nodes('it:hardware:version.semver >= 1.0.0'))
            self.len(0, await core.nodes('it:hardware:version +:version.semver >= 1.0.0'))
            # a non-version string is absent from the version index too
            self.len(0, await core.nodes('it:hardware:version >= "1.0.0"'))

            nodes = await core.nodes('''[
                it:host:component=*
                    :hardware={it:hardware:model=XPS13}
                    :serial=asdf1234
                    :host=* as it:host
                    :period=(2020, 2023)
            ]''')
            self.nn(nodes[0].get('host'))
            self.propeq(nodes[0], 'serial', 'asdf1234')
            self.propeq(nodes[0], 'period', (1577836800000000, 1672531200000000, 94694400000000))
            self.len(1, await core.nodes('it:host:component -> it:host'))
            self.len(1, await core.nodes('it:host:component -> it:hardware +:model=XPS13'))

    async def test_it_installed(self):

        async with self.getTestCore() as core:

            self.true(core.model.form('it:installed').implements('entity:activity'))

            nodes = await core.nodes('''[
                it:installed=*
                    :on={[ it:host=* ]}
                    :item={[ it:software=* ]}
                    :actor={[ entity:contact=* ]}
                    :period=(2021, 2022)
            ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:installed')
            self.nn(node.get('actor'))
            self.propeq(node, 'period', (1609459200000000, 1640995200000000, 31536000000000))
            self.len(1, await core.nodes('it:installed :on -> it:host'))
            self.len(1, await core.nodes('it:installed :item -> it:software'))

            # :item also accepts any it:component implementor (e.g. it:host)
            nodes = await core.nodes('[ it:installed=* :item={[ it:host=* ]} ]')
            self.len(1, nodes)
            self.eq(nodes[0].get('item')[0], 'it:host')

    async def test_it_component_forms(self):

        async with self.getTestCore() as core:

            # it:nic
            self.true(core.model.form('it:nic').implements('it:component'))

            nodes = await core.nodes('''[
                it:nic=*
                    :parent={[ it:host=* ]}
                    :name=eth0
                    :network={[ it:network=* ]}
                    :mac="ff:00:ff:00:ff:00"
                    :ip=1.2.3.4
                    :serial=sn1
                    :hardware={[ it:hardware=* ]}
                    :period=(2020, 2021)
            ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:nic')
            self.eq(node.get('parent')[0], 'it:host')
            self.propeq(node, 'name', 'eth0')
            self.propeq(node, 'mac', 'ff:00:ff:00:ff:00')
            self.propeq(node, 'ip', (4, 0x01020304))

            # props supplied by the it:component interface
            self.propeq(node, 'serial', 'sn1')
            self.nn(node.get('hardware'))
            self.propeq(node, 'period', (1577836800000000, 1609459200000000, 31622400000000))

            self.len(1, await core.nodes('it:nic :network -> it:network'))
            # title type is case-insensitive for lift, case-preserving for storage
            self.len(1, await core.nodes('it:nic:name=ETH0'))

            # it:wifi:nic extends it:nic
            self.eq(core.model.form('it:wifi:nic').type.subof, 'it:nic')
            self.true(core.model.form('it:wifi:nic').implements('it:component'))

            nodes = await core.nodes('''[
                it:wifi:nic=*
                    :ssid=homewifi
                    :name=wlan0
                    :mac="aa:bb:cc:dd:ee:ff"
                    :serial=sn5
                    :period=(2020, 2021)
            ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef[0], 'it:wifi:nic')
            self.propeq(node, 'ssid', 'homewifi')
            self.propeq(node, 'name', 'wlan0')
            self.propeq(node, 'mac', 'aa:bb:cc:dd:ee:ff')
            self.propeq(node, 'serial', 'sn5')
            self.len(1, await core.nodes('it:wifi:nic :ssid -> inet:wifi:ssid'))

            # it:sim:slot and it:sim:card
            self.true(core.model.form('it:sim:slot').implements('it:component'))
            self.true(core.model.form('it:sim:card').implements('it:component'))

            nodes = await core.nodes('[ it:sim:slot=* :imei=490154203237518 :serial=slot1 ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'it:sim:slot')
            self.propeq(nodes[0], 'imei', '490154203237518')
            self.propeq(nodes[0], 'serial', 'slot1')
            self.len(1, await core.nodes('it:sim:slot :imei -> tel:mob:imei'))

            nodes = await core.nodes('[ it:sim:card=* :imsi=310150123456789 :phone=+1-555-867-5309 :serial=card1 ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef[0], 'it:sim:card')
            self.propeq(nodes[0], 'imsi', '310150123456789')
            self.propeq(nodes[0], 'phone', '15558675309')
            self.propeq(nodes[0], 'serial', 'card1')
            self.len(1, await core.nodes('it:sim:card :imsi -> tel:mob:imsi'))
            self.len(1, await core.nodes('it:sim:card :phone -> tel:phone'))

    async def test_it_forms_hostexec(self):
        # forms related to the host execution model
        async with self.getTestCore() as core:
            filecols = ['time', 'host::name', 'path', 'file::sha256']
            namecols = ['time', 'host::name', 'name']
            proccols = ['time', 'host::name', 'proc::name', 'target::name']
            regcols = ['time', 'host::name', 'entry::key', 'entry::name', 'entry::value']
            svccols = ['time', 'host::name', 'target::displayname', 'target::imagepath']
            expcols = {
                'it:exec:bind': ['time', 'host::name', 'server'],
                'it:exec:fetch': ['time', 'host::name', 'url'],
                'it:exec:file:add': filecols,
                'it:exec:file:del': filecols,
                'it:exec:file:read': filecols,
                'it:exec:file:write': filecols,
                'it:exec:lib:load': filecols,
                'it:exec:lib:unload': filecols,
                'it:exec:mutex:add': namecols,
                'it:exec:pipe:add': namecols,
                'it:exec:pipe:del': namecols,
                'it:exec:pipe:read': namecols,
                'it:exec:pipe:write': namecols,
                'it:exec:proc:create': proccols,
                'it:exec:proc:signal': proccols,
                'it:exec:proc:terminate': proccols,
                'it:exec:query': ['time', 'host::name', 'text', 'api:url'],
                'it:exec:windows:registry:del': regcols,
                'it:exec:windows:registry:get': regcols,
                'it:exec:windows:registry:set': regcols,
                'it:exec:windows:service:add': svccols,
                'it:exec:windows:service:del': svccols,
            }
            for form, names in expcols.items():
                display = core.model.type(form).info.get('display')
                self.eq(names, [col['opts']['name'] for col in display['columns']])

            exe = s_common.guid()
            port = 80
            tick = s_common.now()
            host = s_common.guid()
            proc = s_common.guid()
            mutex = 'giggleXX_X0'
            pipe = 'pipe\\mynamedpipe'
            pid = 20
            key = 'HKEY_LOCAL_MACHINE\\Foo\\Bar'

            sandfile = s_common.guid()
            addr4 = f'tcp://1.2.3.4:{port}'
            addr6 = f'udp://[::1]:{port}'
            url = 'http://www.google.com/sekrit.html'
            raw_path = r'c:\Windows\System32\rar.exe'
            norm_path = r'c:/Windows/System32/rar.exe'
            src_proc = s_common.guid()
            src_path = r'c:/temp/ping.exe'
            cmd0 = 'rar a -r yourfiles.rar *.txt'
            fpath = 'c:/temp/yourfiles.rar'
            fbyts = s_common.guid()
            pprops = {
                'exe': exe,
                'pid': pid,
                'cmd': cmd0,
                'host': host,
                'time': tick,
                'account': '*',
                'path': raw_path,
                'sandbox:file': sandfile,
                'parent': src_proc,
            }
            q = '''[(it:exec:proc=$valu :exe=$p.exe as file:bytes :pid=$p.pid :cmd=$p.cmd :host=$p.host as it:host
                :account=$p.account as it:host:account :path=$p.path
                :sandbox:file=$p."sandbox:file" as file:bytes
                :parent=$p.parent as it:exec:proc)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': proc, 'p': pprops}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:exec:proc', proc))
            self.propeq(node, 'exe', exe)
            self.propeq(node, 'pid', pid)
            self.propeq(node, 'cmd', cmd0)
            self.propeq(node, 'host', host)
            self.propeq(node, 'path', norm_path)
            self.propeq(node, 'sandbox:file', sandfile)
            self.propeq(node, 'parent', src_proc)
            self.nn(node.get('account'))
            self.len(1, await core.nodes('it:exec:proc -> it:host:account'))
            self.len(1, await core.nodes('it:exec:proc=$valu :parent -> it:exec:proc', opts={'vars': {'valu': proc}}))

            nodes = await core.nodes('it:cmd')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:cmd', 'rar a -r yourfiles.rar *.txt'))
            self.true(core.model.form('it:cmd').implements('meta:usable'))

            q = '''
            [ it:host=(VTX001, 192.168.0.10) :name=VTX001 :ip=192.168.0.10 ]
            $host = $node

            [( it:cmd:session=(202405170900, 202405171000, bash, $host)
                :host=$host
                :period=(202405170900, 202405171000)
                :actor={ it:host:account | limit 1 }
            )]
            '''
            nodes = await core.nodes(q)
            self.len(2, nodes)
            hostguid = s_common.guid(('VTX001', '192.168.0.10'))
            self.eq(nodes[0].ndef, ('it:host', hostguid))
            self.eq(nodes[1].ndef, ('it:cmd:session', s_common.guid(('202405170900', '202405171000', 'bash', hostguid))))
            self.propeq(nodes[1], 'host', hostguid)
            self.propeq(nodes[1], 'period', (1715936400000000, 1715940000000000, 3600000000))
            self.eq('it:host:account', nodes[1].get('actor')[0])
            self.len(1, await core.nodes('it:cmd:session :actor -> it:host:account'))

            # the actor may also be a service account or agent
            self.len(1, await core.nodes('it:cmd:session [ :actor={[ inet:service:account=({"id": "woot"}) ]} ] :actor -> inet:service:account'))
            self.len(1, await core.nodes('it:cmd:session [ :actor={[ inet:service:agent=({"id": "woot"}) ]} ] :actor -> inet:service:agent'))

            cmdsess = nodes[1]

            q = '''
            [
                (it:exec:command=(1715936400000001, $sessiden)
                    :cmd="ls -la"
                    :host={ it:host=$hostiden }
                    :period=(202405170900, 202405171000)
                    :output="total 0 drwxr-xr-x 2 root root"
                    :exe=* as file:bytes
                    :sandbox:file=* as file:bytes
                )

                (it:exec:command=(1715936400000002, $sessiden)
                    :cmd="cd /"
                )

                (it:exec:command=(1715936400000003, $sessiden)
                    :cmd="ls -laR"
                )

                :session=$sessiden as it:cmd:session
            ]
            '''
            opts = {'vars': {'sessiden': cmdsess.ndef[1], 'hostiden': hostguid}}
            nodes = await core.nodes(q, opts=opts)
            self.len(3, nodes)
            self.eq(nodes[0].ndef, ('it:exec:command', s_common.guid(('1715936400000001', cmdsess.ndef[1]))))
            self.propeq(nodes[0], 'cmd', 'ls -la')
            self.eq(nodes[0].get('host'), ('it:host', hostguid))
            self.propeq(nodes[0], 'period', (1715936400000000, 1715940000000000, 3600000000))
            self.propeq(nodes[0], 'session', cmdsess.ndef[1])
            self.propeq(nodes[0], 'output', 'total 0 drwxr-xr-x 2 root root')

            # the form was renamed and the it:host:activity interface replaced :time with :period
            self.nn(core.model.form('it:exec:command'))
            self.none(core.model.form('it:cmd:history'))
            self.none(core.model.prop('it:exec:command:time'))
            self.true(core.model.form('it:exec:command').implements('it:host:activity'))
            self.len(1, await core.nodes('it:exec:command :exe -> file:bytes'))
            self.len(1, await core.nodes('it:exec:command :sandbox:file -> file:bytes'))

            # the :cmd:history property was removed from it:exec:proc
            self.none(core.model.prop('it:exec:proc:cmd:history'))

            self.eq(nodes[1].ndef, ('it:exec:command', s_common.guid(('1715936400000002', cmdsess.ndef[1]))))
            self.propeq(nodes[1], 'cmd', 'cd /')
            self.propeq(nodes[1], 'session', cmdsess.ndef[1])

            self.eq(nodes[2].ndef, ('it:exec:command', s_common.guid(('1715936400000003', cmdsess.ndef[1]))))
            self.propeq(nodes[2], 'cmd', 'ls -laR')
            self.propeq(nodes[2], 'session', cmdsess.ndef[1])

            m0 = s_common.guid()
            mprops = {
                'exe': exe,
                'proc': proc,
                'name': mutex,
                'host': host,
                'time': tick,
                'sandbox:file': sandfile,
            }
            q = '''[(it:exec:mutex:add=$valu :exe=$p.exe as file:bytes :proc=$p.proc as it:exec:proc :name=$p.name :host=$p.host as it:host :time=$p.time
                    :sandbox:file=$p."sandbox:file" as file:bytes)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': m0, 'p': mprops}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:exec:mutex:add', m0))
            self.propeq(node, 'exe', exe)
            self.propeq(node, 'proc', proc)
            self.propeq(node, 'host', host)
            self.propeq(node, 'time', tick)
            self.propeq(node, 'name', mutex)
            self.propeq(node, 'sandbox:file', sandfile)

            p0 = s_common.guid()
            pipeprops = {
                'exe': exe,
                'proc': proc,
                'name': pipe,
                'host': host,
                'time': tick,
                'sandbox:file': sandfile,
            }
            q = '''[(it:exec:pipe:add=$valu :exe=$p.exe as file:bytes :proc=$p.proc as it:exec:proc :name=$p.name :host=$p.host as it:host :time=$p.time
                    :sandbox:file=$p."sandbox:file" as file:bytes)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': p0, 'p': pipeprops}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:exec:pipe:add', p0))
            self.propeq(node, 'exe', exe)
            self.propeq(node, 'proc', proc)
            self.propeq(node, 'host', host)
            self.propeq(node, 'time', tick)
            self.propeq(node, 'name', pipe)
            self.propeq(node, 'sandbox:file', sandfile)

            for form in ('it:exec:pipe:del', 'it:exec:pipe:read', 'it:exec:pipe:write'):
                pn = s_common.guid()
                q = f'''[({form}=$valu :exe=$p.exe as file:bytes :proc=$p.proc as it:exec:proc :name=$p.name :host=$p.host as it:host :time=$p.time
                        :sandbox:file=$p."sandbox:file" as file:bytes)]'''
                nodes = await core.nodes(q, opts={'vars': {'valu': pn, 'p': pipeprops}})
                self.len(1, nodes)
                node = nodes[0]
                self.eq(node.ndef, (form, pn))
                self.propeq(node, 'exe', exe)
                self.propeq(node, 'proc', proc)
                self.propeq(node, 'host', host)
                self.propeq(node, 'time', tick)
                self.propeq(node, 'name', pipe)
                self.propeq(node, 'sandbox:file', sandfile)
                self.true(core.model.form(form).implements('it:host:event'))
                self.false(core.model.prop(f'{form}:exe').deprecated)
                self.false(core.model.prop(f'{form}:sandbox:file').deprecated)
                self.eq(['it:host:event:exe', 'it:host:exec:exe'], core.model.prop(f'{form}:exe').ifaces)
                self.eq(['it:host:exec:host', 'it:host:event:host'], core.model.prop(f'{form}:host').ifaces)

            self.isin('it:exec:pipe:add:exe', core.model.ifaceprops['it:host:exec:exe'])
            self.isin('it:exec:pipe:add:sandbox:file', core.model.ifaceprops['it:host:exec:sandbox:file'])

            nodes = await core.nodes('''
                [ it:exec:fetch=*
                    :proc=* as it:exec:proc
                    :host={ it:host | limit 1 }
                    :url=https://vertex.link
                    :time=20250718

                    :browser=* as it:software

                    :page:pdf=* as file:bytes
                    :page:html=* as file:bytes
                    :page:image=* as file:bytes

                    :page:title='Example Domain'
                    :page:favicon=* as file:bytes
                    :page:components=(nginx, jquery)

                    :request={[ inet:http:request=* ]}
                ]
            ''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'url', 'https://vertex.link')
            self.propeq(nodes[0], 'time', 1752796800000000)

            self.len(1, await core.nodes('it:exec:fetch :host -> it:host'))
            self.len(1, await core.nodes('it:exec:fetch :browser -> it:software'))
            self.len(1, await core.nodes('it:exec:fetch :page:pdf -> file:bytes'))
            self.len(1, await core.nodes('it:exec:fetch :page:html -> file:bytes'))
            self.len(1, await core.nodes('it:exec:fetch :page:image -> file:bytes'))
            self.propeq(nodes[0], 'page:title', 'Example Domain')
            self.len(1, await core.nodes('it:exec:fetch :page:favicon -> file:bytes'))
            self.len(2, await core.nodes('it:exec:fetch :page:components -> it:softwarename'))
            self.len(1, await core.nodes('it:exec:fetch :request -> inet:http:request'))

            b0 = s_common.guid()
            bprops = {
                'proc': proc,
                'host': host,
                'exe': exe,
                'time': tick,
                'server': addr4,
                'sandbox:file': sandfile,
            }
            q = '''[(it:exec:bind=$valu :exe=$p.exe as file:bytes :proc=$p.proc as it:exec:proc :host=$p.host as it:host :time=$p.time
                :server=$p.server :sandbox:file=$p."sandbox:file" as file:bytes)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': b0, 'p': bprops}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:exec:bind', b0))
            self.eq(node.ndef[1], b0)
            self.propeq(node, 'exe', exe)
            self.propeq(node, 'proc', proc)
            self.propeq(node, 'host', host)
            self.propeq(node, 'time', tick)
            self.propeq(node, 'server', addr4)
            self.propeq(node, 'sandbox:file', sandfile)

            b1 = s_common.guid()
            bprops['server'] = addr6
            nodes = await core.nodes(q, opts={'vars': {'valu': b1, 'p': bprops}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:exec:bind', b1))
            self.propeq(node, 'server', addr6)

            for fname in ('it:exec:file:add', 'it:exec:file:del', 'it:exec:file:read', 'it:exec:file:write'):
                self.true(core.model.form(fname).implements('file:entry'))

            faprops = {
                'exe': exe,
                'host': host,
                'proc': proc,
                'file': fbyts,
                'time': tick,
                'path': fpath,
                'sandbox:file': sandfile,
            }
            fa0 = s_common.guid()
            q = '''[(it:exec:file:add=$valu :exe=$p.exe as file:bytes :proc=$p.proc as it:exec:proc :host=$p.host as it:host :time=$p.time
                :file=$p.file as file:bytes :path=$p.path
                :sandbox:file=$p."sandbox:file" as file:bytes)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': fa0, 'p': faprops}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:exec:file:add', fa0))
            self.propeq(node, 'exe', exe)
            self.propeq(node, 'host', host)
            self.propeq(node, 'proc', proc)
            self.propeq(node, 'time', tick)
            self.propeq(node, 'file', fbyts)
            self.propeq(node, 'path', fpath)
            self.len(1, await core.nodes('it:exec:file:add:path.dir=c:/temp'))
            self.len(1, await core.nodes('it:exec:file:add:path.base=yourfiles.rar'))
            self.len(1, await core.nodes('it:exec:file:add:path.ext=rar'))
            self.propeq(node, 'sandbox:file', sandfile)

            fr0 = s_common.guid()
            q = '''[(it:exec:file:read=$valu :exe=$p.exe as file:bytes :proc=$p.proc as it:exec:proc :host=$p.host as it:host :time=$p.time
                            :file=$p.file as file:bytes :path=$p.path
                            :sandbox:file=$p."sandbox:file" as file:bytes)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': fr0, 'p': faprops}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:exec:file:read', fr0))
            self.propeq(node, 'exe', exe)
            self.propeq(node, 'host', host)
            self.propeq(node, 'proc', proc)
            self.propeq(node, 'time', tick)
            self.propeq(node, 'file', fbyts)
            self.propeq(node, 'path', fpath)
            self.len(1, await core.nodes('it:exec:file:read:path.dir=c:/temp'))
            self.len(1, await core.nodes('it:exec:file:read:path.base=yourfiles.rar'))
            self.len(1, await core.nodes('it:exec:file:read:path.ext=rar'))
            self.propeq(node, 'sandbox:file', sandfile)

            fw0 = s_common.guid()
            q = '''[(it:exec:file:write=$valu :exe=$p.exe as file:bytes :proc=$p.proc as it:exec:proc :host=$p.host as it:host :time=$p.time
                    :file=$p.file as file:bytes :path=$p.path
                    :sandbox:file=$p."sandbox:file" as file:bytes)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': fw0, 'p': faprops}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:exec:file:write', fw0))
            self.propeq(node, 'exe', exe)
            self.propeq(node, 'host', host)
            self.propeq(node, 'proc', proc)
            self.propeq(node, 'time', tick)
            self.propeq(node, 'file', fbyts)
            self.propeq(node, 'path', fpath)
            self.len(1, await core.nodes('it:exec:file:write:path.dir=c:/temp'))
            self.len(1, await core.nodes('it:exec:file:write:path.base=yourfiles.rar'))
            self.len(1, await core.nodes('it:exec:file:write:path.ext=rar'))
            self.propeq(node, 'sandbox:file', sandfile)

            fd0 = s_common.guid()
            q = '''[(it:exec:file:del=$valu :exe=$p.exe as file:bytes :proc=$p.proc as it:exec:proc :host=$p.host as it:host :time=$p.time
                                :file=$p.file as file:bytes :path=$p.path
                                :sandbox:file=$p."sandbox:file" as file:bytes)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': fd0, 'p': faprops}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:exec:file:del', fd0))
            self.propeq(node, 'exe', exe)
            self.propeq(node, 'host', host)
            self.propeq(node, 'proc', proc)
            self.propeq(node, 'time', tick)
            self.propeq(node, 'file', fbyts)
            self.propeq(node, 'path', fpath)
            self.len(1, await core.nodes('it:exec:file:del:path.dir=c:/temp'))
            self.len(1, await core.nodes('it:exec:file:del:path.base=yourfiles.rar'))
            self.len(1, await core.nodes('it:exec:file:del:path.ext=rar'))
            self.propeq(node, 'sandbox:file', sandfile)

            file0 = s_common.guid()
            fsprops = {
                'host': host,
                'path': fpath,
                'file': fbyts,
                'ctime': tick,
                'mtime': tick + 1,
                'atime': tick + 2,
                'group': 'domainadmin'
            }
            nodes = await core.nodes('''[
                file:system:entry=*
                    :host={ it:host | limit 1 }
                    :path=c:/temp/yourfiles.rar
                    :file=* as file:bytes
                    :added=20200202
                    :created=20200202
                    :modified=20200203
                    :accessed=20200204
            ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.nn(node.get('host'))
            self.nn(node.get('file'))

            self.propeq(node, 'added', 1580601600000000)
            self.propeq(node, 'created', 1580601600000000)
            self.propeq(node, 'modified', 1580688000000000)
            self.propeq(node, 'accessed', 1580774400000000)
            self.propeq(node, 'path', 'c:/temp/yourfiles.rar')

            self.len(1, await core.nodes('file:system:entry:path.dir=c:/temp'))
            self.len(1, await core.nodes('file:system:entry:path.base=yourfiles.rar'))
            self.len(1, await core.nodes('file:system:entry:path.ext=rar'))

            rprops = {
                'host': host,
                'proc': proc,
                'exe': exe,
                'time': tick,
                'reg': '*',
                'sandbox:file': sandfile,
            }
            forms = ('it:exec:windows:registry:get',
                     'it:exec:windows:registry:set',
                     'it:exec:windows:registry:del',
                     )
            for form in forms:
                rk0 = s_common.guid()
                nprops = rprops.copy()
                q = '''[(*$form=$valu :host=$p.host as it:host :proc=$p.proc as it:exec:proc :exe=$p.exe as file:bytes :time=$p.time :entry=$p.reg as it:os:windows:registry:entry
                    :sandbox:file=$p."sandbox:file" as file:bytes)]'''
                nodes = await core.nodes(q, opts={'vars': {'form': form, 'valu': rk0, 'p': nprops}})
                self.len(1, nodes)
                node = nodes[0]
                self.eq(node.ndef, (form, rk0))
                self.propeq(node, 'host', host)
                self.propeq(node, 'proc', proc)
                self.propeq(node, 'exe', exe)
                self.propeq(node, 'time', tick)
                self.nn(node.get('entry'))
                self.propeq(node, 'sandbox:file', sandfile)

        async with self.getTestCore() as core:
            forms = [
                'file:system:entry',
                'it:exec:file:add',
                'it:exec:file:del',
                'it:exec:file:read',
                'it:exec:file:write',
            ]

            for form in forms:
                opts = {'vars': {'form': form, 'prop': f'{form}:path'}}
                nodes = await core.nodes('[ *$form=($form, calc) :path="c:/windows/system32/calc.exe" ]', opts=opts)
                self.len(1, nodes)
                self.propeq(nodes[0], 'path', 'c:/windows/system32/calc.exe')
                self.len(1, await core.nodes('*($prop).dir=c:/windows/system32', opts=opts))
                self.len(1, await core.nodes('*($prop).base=calc.exe', opts=opts))
                self.len(1, await core.nodes('*($prop).ext=exe', opts=opts))

                nodes = await core.nodes('*$form=($form, calc) [ :path="c:/users/blackout/script.ps1" ]', opts=opts)
                self.len(1, nodes)
                self.propeq(nodes[0], 'path', 'c:/users/blackout/script.ps1')
                self.len(1, await core.nodes('*($prop).dir=c:/users/blackout', opts=opts))
                self.len(1, await core.nodes('*($prop).base=script.ps1', opts=opts))
                self.len(1, await core.nodes('*($prop).ext=ps1', opts=opts))

                nodes = await core.nodes('*$form=($form, calc) [ :path="c:/users/admin/superscript.bat" ]', opts=opts)
                self.len(1, nodes)
                self.propeq(nodes[0], 'path', 'c:/users/admin/superscript.bat')
                self.len(1, await core.nodes('*($prop).dir=c:/users/admin', opts=opts))
                self.len(1, await core.nodes('*($prop).base=superscript.bat', opts=opts))
                self.len(1, await core.nodes('*($prop).ext=bat', opts=opts))

    async def test_it_app_yara(self):

        async with self.getTestCore() as core:

            display = core.model.type('it:app:yara:rule').info.get('display')
            self.eq(['name', 'created', 'updated', 'creator:name', 'text'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('''
                [ it:app:yara:rule=*
                    :id=V-31337
                    :url=https://vertex.link/yara-lolz/V-31337
                    :created=20200202 :updated=20220401
                    :enabled=true :text=gronk
                    :creator={[ entity:contact=* ]}
                    :name=foo :version=1.2.3
                    +(detects)> {[ it:softwarename=woot ]}
                ]
            ''')

            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'foo')
            self.propeq(nodes[0], 'id', 'V-31337')
            self.propeq(nodes[0], 'url', 'https://vertex.link/yara-lolz/V-31337')
            self.propeq(nodes[0], 'enabled', True)
            self.propeq(nodes[0], 'created', 1580601600000000)
            self.propeq(nodes[0], 'updated', 1648771200000000)
            self.propeq(nodes[0], 'text', 'gronk')
            self.propeq(nodes[0], 'version', '1.2.3')
            self.propeq(nodes[0], 'version.semver', s_version.packVersionCore(1, 2, 3))

            self.len(1, await core.nodes('it:app:yara:rule -> entity:contact'))
            self.len(1, await core.nodes('it:app:yara:rule -(detects)> it:softwarename'))

            nodes = await core.nodes('''
                $file = {[ file:bytes=* ]}
                $rule = { it:app:yara:rule:id=V-31337 }
                [ it:app:yara:matched=({"rule": $rule, "target": $file})
                    :rule:version=1.2.3
                    :time=20200202
                ]
            ''')
            self.len(1, nodes)
            self.nn(nodes[0].get('rule'))
            self.nn(nodes[0].get('target'))
            self.propeq(nodes[0], 'rule:version', '1.2.3')
            self.propeq(nodes[0], 'time', 1580601600000000)

    async def test_it_app_sigma(self):

        async with self.getTestCore() as core:

            display = core.model.type('it:app:sigma:rule').info.get('display')
            self.eq(['name', 'created', 'updated', 'creator:name', 'text'],
                    [col['opts']['name'] for col in display['columns']])

            display = core.model.type('it:app:sigma:matched').info.get('display')
            self.eq(['time', 'sensor::name', 'target::product::name', 'rule::name', 'target::host:name', 'target::mesg'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('''
            [ it:app:sigma:rule=*
                :id=SIGMA-001
                :ids=(SIGMA-001-A, SIGMA-001-B)
                :name="Suspicious PowerShell"
                :desc="Detects suspicious PowerShell invocation."
                :text="title: Suspicious PowerShell"
                :type=host.process
                :status=stable
                :severity=medium
                :url=https://vertex.link/sigma/SIGMA-001
                :creator={[ entity:contact=* :name=visi ]}
                :creator:name=visi
                :created=20240101
                :updated=20250101
                :seen=(2024, 2025)
                :enabled=true
                :version=1.2.3
                +(detects)> {[ it:softwarename=woot ]}
            ]
            ''')

            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'SIGMA-001')
            self.propeq(nodes[0], 'ids', ('SIGMA-001-A', 'SIGMA-001-B'))
            self.propeq(nodes[0], 'name', 'Suspicious PowerShell')
            self.propeq(nodes[0], 'desc', 'Detects suspicious PowerShell invocation.')
            self.propeq(nodes[0], 'text', 'title: Suspicious PowerShell')
            self.propeq(nodes[0], 'type', 'host.process.')
            self.propeq(nodes[0], 'status', 'stable')
            self.propeq(nodes[0], 'severity', 30)
            self.propeq(nodes[0], 'url', 'https://vertex.link/sigma/SIGMA-001')
            self.propeq(nodes[0], 'creator:name', 'visi')
            self.propeq(nodes[0], 'created', 1704067200000000)
            self.propeq(nodes[0], 'updated', 1735689600000000)
            self.propeq(nodes[0], 'seen', (1704067200000000, 1735689600000000, 31622400000000))
            self.propeq(nodes[0], 'enabled', True)
            self.propeq(nodes[0], 'version', '1.2.3')
            self.nn(nodes[0].get('creator'))

            self.len(1, await core.nodes('it:app:sigma:rule -> entity:contact'))
            self.len(1, await core.nodes('it:app:sigma:rule -(detects)> it:softwarename'))

            # the form is typed to meta:rule, so a lift of the base matches it
            self.len(1, await core.nodes('meta:rule:id=SIGMA-001'))

            self.true(core.model.form('it:app:sigma:rule').implements('meta:observable'))

            # sigma rule text is yaml, so the rule text renders as yaml
            prop = core.model.prop('it:app:sigma:rule:text')
            self.eq('yaml', prop.info['display']['syntax'])

            rule = nodes[0].ndef[1]

            nodes = await core.nodes('''
                $target = {[ it:log:event=* :host={[ it:host=* ]} ]}
                $rule = { it:app:sigma:rule:id=SIGMA-001 }
                [ it:app:sigma:matched=({"rule": $rule, "target": $target})
                    :rule:version=1.2.3
                    :severity=highest
                    :time=2015
                    :sensor={[ it:host=* ]}
                    :activity={[ it:os:posix:cron=* ]}
                ]
            ''')

            self.len(1, nodes)
            self.nn(nodes[0].get('target'))
            self.nn(nodes[0].get('activity'))
            self.nn(nodes[0].get('sensor'))
            self.propeq(nodes[0], 'rule', rule)
            self.propeq(nodes[0], 'rule:version', '1.2.3')
            self.propeq(nodes[0], 'severity', 50)
            self.propeq(nodes[0], 'time', 1420070400000000)

            # the sensor which generated the match may be a different host than
            # the one the log event was recorded on
            logn = (await core.nodes('it:app:sigma:matched :target -> it:log:event'))[0]
            self.nn(logn.get('host'))
            self.ne(nodes[0].get('sensor'), logn.get('host'))

            self.len(1, await core.nodes('it:app:sigma:matched :sensor -> it:host'))

            self.len(1, await core.nodes('it:app:sigma:matched :target -> it:log:event'))
            self.len(1, await core.nodes('it:app:sigma:rule -> it:app:sigma:matched'))

            self.true(core.model.form('it:app:sigma:matched').implements('base:matched'))
            self.true(core.model.form('it:app:sigma:matched').implements('meta:causal'))

    async def test_it_app_snort(self):

        async with self.getTestCore() as core:

            display = core.model.type('it:app:snort:rule').info.get('display')
            self.eq(['name', 'created', 'updated', 'creator:name', 'text'],
                    [col['opts']['name'] for col in display['columns']])

            display = core.model.type('it:app:snort:matched').info.get('display')
            self.eq(['time', 'sensor::name', 'rule::name', 'target::client', 'target::server'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('''
            [ it:app:snort:rule=*
                :id=999
                :engine=1
                :text=gronk
                :name=foo
                :creator = {[ entity:contact=* :name=visi ]}
                :created = 20120101
                :updated = 20220101
                :enabled=1
                :version=1.2.3
                +(detects)> {[ it:softwarename=woot ]}
            ]
            ''')

            self.len(1, nodes)
            self.propeq(nodes[0], 'id', '999')
            self.propeq(nodes[0], 'engine', 1)
            self.propeq(nodes[0], 'name', 'foo')
            self.propeq(nodes[0], 'text', 'gronk')
            self.propeq(nodes[0], 'enabled', True)
            self.propeq(nodes[0], 'version', '1.2.3')
            self.propeq(nodes[0], 'created', 1325376000000000)
            self.propeq(nodes[0], 'updated', 1640995200000000)
            self.nn(nodes[0].get('creator'))

            self.len(1, await core.nodes('it:app:snort:rule -(detects)> it:softwarename'))

            rule = nodes[0].ndef[1]

            nodes = await core.nodes('''[
                it:app:snort:matched=*
                    :rule={[ it:app:snort:rule=({"id": 999}) ]}
                    :time=2015
                    :target={[ inet:flow=* ]}
                    :sensor={[ it:host=* ]}
                    :rule:version=1.2.3
                    :dropped=true
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].get('target'))
            self.nn(nodes[0].get('sensor'))
            self.propeq(nodes[0], 'dropped', 1)
            self.propeq(nodes[0], 'rule', rule)
            self.propeq(nodes[0], 'rule:version', '1.2.3')
            self.propeq(nodes[0], 'time', 1420070400000000)

    async def test_it_app_suricata(self):

        async with self.getTestCore() as core:

            display = core.model.type('it:app:suricata:rule').info.get('display')
            self.eq(['name', 'created', 'updated', 'creator:name', 'text'],
                    [col['opts']['name'] for col in display['columns']])

            display = core.model.type('it:app:suricata:matched').info.get('display')
            self.eq(['time', 'sensor::name', 'rule::name', 'target::client', 'target::server'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('''
            [ it:app:suricata:rule=*
                :id=999
                :text=gronk
                :name=foo
                :creator = {[ entity:contact=* :name=visi ]}
                :created = 20120101
                :updated = 20220101
                :enabled=1
                :version=1.2.3
                +(detects)> {[ it:softwarename=woot ]}
            ]
            ''')

            self.len(1, nodes)
            self.propeq(nodes[0], 'id', '999')
            self.propeq(nodes[0], 'name', 'foo')
            self.propeq(nodes[0], 'text', 'gronk')
            self.propeq(nodes[0], 'enabled', True)
            self.propeq(nodes[0], 'version', '1.2.3')
            self.propeq(nodes[0], 'created', 1325376000000000)
            self.propeq(nodes[0], 'updated', 1640995200000000)
            self.nn(nodes[0].get('creator'))

            self.len(1, await core.nodes('it:app:suricata:rule -(detects)> it:softwarename'))

            rule = nodes[0].ndef[1]

            nodes = await core.nodes('''[
                it:app:suricata:matched=*
                    :rule={[ it:app:suricata:rule=({"id": 999}) ]}
                    :time=2015
                    :target={[ inet:flow=* ]}
                    :sensor={[ it:host=* ]}
                    :rule:version=1.2.3
                    :dropped=true
            ]''')
            self.len(1, nodes)
            self.nn(nodes[0].get('target'))
            self.nn(nodes[0].get('sensor'))
            self.propeq(nodes[0], 'dropped', 1)
            self.propeq(nodes[0], 'rule', rule)
            self.propeq(nodes[0], 'rule:version', '1.2.3')
            self.propeq(nodes[0], 'time', 1420070400000000)

    async def test_it_function(self):

        async with self.getTestCore() as core:

            fileiden = s_common.guid()

            q = '''[
                it:dev:function=*
                    :id=ZIP10
                    :name=woot_woot
                    :desc="Woot woot"
                    :strings=(foo, bar, foo)
                    :impcalls=(foo, bar, foo)
            ]'''

            opts = {'vars': {'file': fileiden}}
            nodes = await core.nodes(q, opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'ZIP10')
            self.propeq(nodes[0], 'name', 'woot_woot')
            self.propeq(nodes[0], 'desc', 'Woot woot')
            self.propeq(nodes[0], 'strings', ('bar', 'foo'))
            self.propeq(nodes[0], 'impcalls', ('bar', 'foo'))
            self.len(1, await core.nodes('it:dev:function :name -> it:dev:str'))
            self.len(2, await core.nodes('it:dev:function :strings -> it:dev:str'))
            # impcalls uses the str:lower type rather than the it:dev:str form, but an
            # explicit pivot norms the values as the destination type. (SYN-10900)
            self.len(2, await core.nodes('it:dev:function :impcalls -> it:dev:str'))

            q = '''[
                it:dev:function:sample=*
                    :file=* as file:bytes
                    :function={ it:dev:function }
                    :va=0x404438
                    :calls={[ it:dev:function:sample=* it:dev:function:sample=* ]}
            ]'''
            nodes = await core.nodes(q, opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'va', 0x404438)
            self.len(1, await core.nodes('it:dev:function:sample:va=0x404438 -> file:bytes'))
            self.len(1, await core.nodes('it:dev:function:sample:va=0x404438 -> it:dev:function'))
            self.len(2, await core.nodes('it:dev:function:sample:va=0x404438 :calls -> it:dev:function:sample'))

    async def test_infotech_cpes(self):

        async with self.getTestCore() as core:
            self.eq(r'foo:bar', (await core.model.type('it:sec:cpe').norm(r'cpe:2.3:a:foo\:bar:*:*:*:*:*:*:*:*:*'))[1]['subs']['vendor'][1])

            with self.raises(s_exc.BadTypeValu):
                nodes = await core.nodes('[it:sec:cpe=asdf]')

            with self.raises(s_exc.BadTypeValu):
                await core.callStorm('[ it:sec:cpe="cpe:2.3:a:vendor001:product-foo" :v2_2="cpe:/a:vendor:product\\foo" ]')

            with self.raises(s_exc.BadTypeValu):
                await core.callStorm('[ it:sec:cpe="cpe:/a:vend🙃:prod:vers" ]')

            with self.raises(s_exc.BadTypeValu):
                nodes = await core.nodes('[it:sec:cpe=cpe:2.3:1:2:3:4:5:6:7:8:9:10:11:12]')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ it:sec:cpe=cpe:2.3:a:vertex:synapse ]')

            with self.raises(s_exc.BadTypeValu):
                await core.callStorm(r'$lib.cast(it:sec:cpe, "cpe:2.3:a:openbsd:openssh:7.4\r\n:*:*:*:*:*:*:*")')

            with self.raises(s_exc.BadTypeValu):
                await core.callStorm(r'$lib.cast(it:sec:cpe:v2_2, "cpe:/a:01generator:pireospay\r\n:-::~~~prestashop~~")')

            with self.raises(s_exc.BadTypeValu):
                await core.callStorm('$lib.cast(it:sec:cpe:v2_2, "cpe:2.3:*")')

            nodes = await core.nodes('''[
                it:sec:cpe=cpe:2.3:a:microsoft:internet_explorer:8.0.6001:beta:*:*:*:*:*:*
            ]''')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:sec:cpe', 'cpe:2.3:a:microsoft:internet_explorer:8.0.6001:beta:*:*:*:*:*:*'))
            self.propeq(nodes[0], 'part', 'a')
            self.propeq(nodes[0], 'vendor', 'microsoft')
            self.propeq(nodes[0], 'product', 'internet_explorer')
            self.propeq(nodes[0], 'version', '8.0.6001')
            self.propeq(nodes[0], 'update', 'beta')

            with self.raises(s_exc.BadTypeValu):
                await core.nodes("[ it:sec:cpe='cpe:2.3:a:openbsd:openssh:7.4\r\n:*:*:*:*:*:*:*' ]")

            nodes = await core.nodes(r'[ it:sec:cpe="cpe:2.3:o:cisco:ios:12.1\\(22\\)ea1a:*:*:*:*:*:*:*" ]')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:sec:cpe', r'cpe:2.3:o:cisco:ios:12.1\(22\)ea1a:*:*:*:*:*:*:*'))
            self.propeq(nodes[0], 'part', 'o')
            self.propeq(nodes[0], 'product', 'ios')
            self.propeq(nodes[0], 'vendor', 'cisco')
            self.propeq(nodes[0], 'version', '12.1(22)ea1a')
            self.propeq(nodes[0], 'v2_2', 'cpe:/o:cisco:ios:12.1%2822%29ea1a')

            cpe23 = core.model.type('it:sec:cpe')
            cpe22 = core.model.type('it:sec:cpe:v2_2')

            with self.raises(s_exc.BadTypeValu):
                await cpe22.norm('cpe:/a:vertex:synapse:0:1:2:3:4:5:6:7:8:9')

            with self.raises(s_exc.BadTypeValu):
                await cpe23.norm('cpe:/a:vertex:synapse:0:1:2:3:4:5:6:7:8:9')

            # test cast 2.2 -> 2.3 upsample
            norm, info = await cpe23.norm('cpe:/a:vertex:synapse')
            self.eq(norm, 'cpe:2.3:a:vertex:synapse:*:*:*:*:*:*:*:*')

            # test cast 2.3 -> 2.2 downsample
            norm, info = await cpe22.norm('cpe:2.3:a:vertex:synapse:*:*:*:*:*:*:*:*')
            self.eq(norm, 'cpe:/a:vertex:synapse')

            nodes = await core.nodes('[ it:sec:cpe=cpe:2.3:a:vertex:synapse:*:*:*:*:*:*:*:* ]')
            self.propeq(nodes[0], 'v2_2', 'cpe:/a:vertex:synapse')

            # test lift by either via upsample and downsample
            self.len(1, await core.nodes('it:sec:cpe=cpe:/a:vertex:synapse +:v2_2=cpe:/a:vertex:synapse'))
            self.len(1, await core.nodes('it:sec:cpe=cpe:2.3:a:vertex:synapse:*:*:*:*:*:*:*:*'))
            self.len(1, await core.nodes('it:sec:cpe:v2_2=cpe:/a:vertex:synapse'))
            self.len(1, await core.nodes('it:sec:cpe:v2_2=cpe:2.3:a:vertex:synapse:*:*:*:*:*:*:*:*'))

            # Test cpe22 -> cpe23 escaping logic
            norm, info = await cpe23.norm('cpe:/a:%21')
            self.eq(norm, 'cpe:2.3:a:\\!:*:*:*:*:*:*:*:*:*')

            norm, info = await cpe23.norm('cpe:/a:%5c%21')
            self.eq(norm, 'cpe:2.3:a:\\!:*:*:*:*:*:*:*:*:*')

            norm, info = await cpe23.norm('cpe:/a:%5cb')
            self.eq(norm, 'cpe:2.3:a:\\\\b:*:*:*:*:*:*:*:*:*')

            norm, info = await cpe23.norm('cpe:/a:b%5c')
            self.eq(norm, 'cpe:2.3:a:b\\\\:*:*:*:*:*:*:*:*:*')

            norm, info = await cpe23.norm('cpe:/a:b%5c%5c')
            self.eq(norm, 'cpe:2.3:a:b\\\\:*:*:*:*:*:*:*:*:*')

            norm, info = await cpe23.norm('cpe:/a:b%5c%5cb')
            self.eq(norm, 'cpe:2.3:a:b\\\\b:*:*:*:*:*:*:*:*:*')

            # Examples based on customer reports
            q = r'''
            [
                it:sec:cpe="cpe:/a:10web:social_feed_for_instagram:1.0.0::~~premium~wordpress~~"
                it:sec:cpe="cpe:/a:1c:1c%3aenterprise:-"
                it:sec:cpe="cpe:/a:acurax:under_construction_%2f_maintenance_mode:-::~~~wordpress~~"
                it:sec:cpe="cpe:/o:zyxel:nas326_firmware:5.21%28aazf.14%29c0"
            ]
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)

            # Examples based on customer reports
            q = r'''
            [
                it:sec:cpe="cpe:2.3:a:x1c:1c\\:enterprise:-:*:*:*:*:*:*:*"
                it:sec:cpe="cpe:2.3:a:xacurax:under_construction_\\/_maintenance_mode:-:*:*:*:*:wordpress:*:*"
                it:sec:cpe="cpe:2.3:o:xzyxel:nas326_firmware:5.21\\(aazf.14\\)c0:*:*:*:*:*:*:*"
                it:sec:cpe="cpe:2.3:a:vendor:product\\%45:version:update:edition:lng:sw_edition:target_sw:target_hw:other"
                it:sec:cpe="cpe:2.3:a:vendor2:product\\%23:version:update:edition:lng:sw_edition:target_sw:target_hw:other"
            ]
            '''
            msgs = await core.stormlist(q)
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes('it:sec:cpe:vendor=vendor')
            self.len(1, nodes)
            self.propeq(nodes[0], 'product', 'product%45')

            nodes = await core.nodes('it:sec:cpe:vendor=vendor2')
            self.len(1, nodes)
            self.propeq(nodes[0], 'product', 'product%23')

    async def test_infotech_cpe_conversions(self):
        self.thisEnvMust('CIRCLECI')

        async with self.getTestCore() as core:
            cpe23 = core.model.type('it:sec:cpe')
            cpe22 = core.model.type('it:sec:cpe:v2_2')
            # Test 2.2->2.3 and 2.3->2.2 conversions
            filename = s_t_files.getAssetPath('cpedata.json')
            with open(filename, 'r') as fp:
                cpedata = s_json.load(fp)

            for (_cpe22, _cpe23) in cpedata:
                # Convert cpe22 -> cpe23
                norm_22, _ = await cpe23.norm(_cpe22)
                self.eq(norm_22, _cpe23)

                norm_23, info_23 = await cpe23.norm(_cpe23)
                self.eq(norm_23, _cpe23)

                # No escaped characters in the secondary props
                for name, valu in info_23.items():
                    if name == 'v2_2':
                        continue

                    self.notin('\\', valu)

                # Norm cpe23 and check the cpe22 conversion
                sub_23_v2_2 = info_23['subs']['v2_2'][1]

                norm_sub_23_v2_2, _ = await cpe22.norm(sub_23_v2_2)
                self.eq(norm_sub_23_v2_2, sub_23_v2_2)

    async def test_cpe_scrape_one_to_one(self):

        async with self.getTestCore() as core:
            q = '[it:sec:cpe=$valu]'
            for _, valu in s_scrape.scrape(s_t_scrape.cpedata, ptype='it:sec:cpe'):
                nodes = await core.nodes(q, opts={'vars': {'valu': valu}})
                self.len(1, nodes)
                node = nodes[0]
                self.eq(node.ndef[1], valu.lower(), msg=valu.lower())

    async def test_infotech_c2config(self):
        async with self.getTestCore() as core:
            nodes = await core.nodes('''
                [ it:sec:c2:config=*
                    :file=* as file:bytes
                    :family=Beacon
                    :servers=(http://1.2.3.4, tcp://visi:secret@vertex.link)
                    :decoys=(https://woot.com, https://foo.bar)
                    :listens=(https://0.0.0.0:443,)
                    :proxies=(socks5://visi:secret@1.2.3.4:1234,)
                    :dns:resolvers=(udp://8.8.8.8:53,)
                    :http:headers=(
                        (user-agent, wootbot),
                    )
                    :mutex=OnlyOnce
                    :crypto:key={[ crypto:key:secret=* ]}
                    :campaigncode=WootWoot
                    :raw = ({"hehe": "haha"})
                    :connect:delay=01:00:00
                    :connect:interval=08:00:00
                ]
            ''')
            node = nodes[0]
            self.nn(node.get('file'))
            self.nn(node.get('crypto:key'))
            self.propeq(node, 'mutex', 'OnlyOnce')
            self.propeq(node, 'family', 'Beacon')
            self.propeq(node, 'campaigncode', 'WootWoot')
            self.propeq(node, 'servers', ('http://1.2.3.4', 'tcp://visi:secret@vertex.link'))
            self.propeq(node, 'connect:delay', 3600000000)
            self.propeq(node, 'connect:interval', 28800000000)
            self.propeq(node, 'raw', {'hehe': 'haha'})
            self.propeq(node, 'listens', ('https://0.0.0.0:443',))
            self.propeq(node, 'proxies', ('socks5://visi:secret@1.2.3.4:1234',))
            self.propeq(node, 'dns:resolvers', ('udp://8.8.8.8:53',))
            self.propeq(node, 'decoys', ('https://woot.com', 'https://foo.bar',))

    async def test_infotech_query(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'root': core.auth.rootuser.iden}}
            nodes = await core.nodes('''
                [ it:exec:query=*
                    :text="SELECT * FROM threats"
                    :language="SQL"
                    :opts=({"foo": "bar"})
                    :api:url=https://vertex.link/api/v1.
                    :time=20220720
                    :offset=99
                    :account={[ syn:user=root ]}
                    :platform=* as inet:service:platform
                ]
            ''', opts=opts)
            self.propeq(nodes[0], 'time', 1658275200000000)
            self.propeq(nodes[0], 'offset', 99)
            self.propeq(nodes[0], 'language', 'SQL')
            self.propeq(nodes[0], 'opts', {"foo": "bar"})
            self.propeq(nodes[0], 'text', 'SELECT * FROM threats')
            self.propeq(nodes[0], 'account', core.auth.rootuser.iden, type='syn:user')
            self.len(1, await core.nodes('it:exec:query -> it:query +it:query="SELECT * FROM threats"'))

            self.len(1, await core.nodes('it:exec:query :account -> syn:user'))
            self.len(1, await core.nodes('it:exec:query :platform -> inet:service:platform'))

    async def test_infotech_softid(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('''
                [ it:softid=*
                    :id=Woot
                    :host=* as it:host
                    :software={[ it:software=* :name=beacon ]}
                    :software:name=beacon
                ]
            ''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'Woot')
            self.nn(nodes[0].get('host'))
            self.nn(nodes[0].get('software'))
            self.len(1, await core.nodes('it:host -> it:softid'))
            self.len(1, await core.nodes('it:software:name=beacon -> it:softid'))

    async def test_infotech_repo(self):

        async with self.getTestCore() as core:
            diff = s_common.guid()
            repo = s_common.guid()
            issue = s_common.guid()
            commit = s_common.guid()
            branch = s_common.guid()
            origin = s_common.guid()
            submod = s_common.guid()
            remote = s_common.guid()
            parent = s_common.guid()
            file = s_common.guid()

            props = {
                'name': 'synapse',
                'desc': 'Synapse Central Intelligence System',
                'url': 'https://github.com/vertexproject/synapse',
                'type': 'svn.',
                'submodules': (submod,),
            }
            q = '''[(it:dev:repo=$valu :name=$p.name :desc=$p.desc :url=$p.url :type=$p.type
                :submodules={ for $g in $p.submodules {[ it:dev:repo:commit=$g ]} } )]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': repo, 'p': props}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:dev:repo', repo))
            self.propeq(node, 'name', 'synapse')
            self.propeq(node, 'desc', 'Synapse Central Intelligence System')
            self.propeq(node, 'url', 'https://github.com/vertexproject/synapse')
            self.propeq(node, 'type', 'svn.')
            self.propeq(node, 'submodules', (submod,))

            props = {
                'name': 'origin',
                'repo': repo,
                'url': 'git://git.kernel.org/pub/scm/linux/kernel/git/gregkh/staging',
                'remote': origin,
            }
            q = '''[(it:dev:repo:remote=$valu :name=$p.name :repo=$p.repo as it:dev:repo :url=$p.url :remote=$p.remote as it:dev:repo)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': remote, 'p': props}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:dev:repo:remote', remote))
            self.propeq(node, 'name', 'origin')
            self.propeq(node, 'repo', repo),
            self.propeq(node, 'url', 'git://git.kernel.org/pub/scm/linux/kernel/git/gregkh/staging')
            self.propeq(node, 'remote', origin)

            props = {
                'repo': repo,
                'branch': branch,
                'parents': (parent,),
                'mesg': 'a fancy new release',
                'id': 'r12345',
                'url': 'https://github.com/vertexproject/synapse/commit/03c71e723bceedb38ef8fc14543c30b9e82e64cf',
            }
            q = '''[(it:dev:repo:commit=$valu :repo=$p.repo as it:dev:repo :branch=$p.branch as it:dev:repo:branch :parents={ for $g in $p.parents {[ it:dev:repo:commit=$g ]} } :mesg=$p.mesg
                :id=$p.id :url=$p.url)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': commit, 'p': props}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:dev:repo:commit', commit))
            self.propeq(node, 'repo', repo)
            self.propeq(node, 'branch', branch)
            self.propeq(node, 'parents', (parent,))
            self.propeq(node, 'mesg', 'a fancy new release')
            self.propeq(node, 'id', 'r12345')
            self.propeq(node, 'url', 'https://github.com/vertexproject/synapse/commit/03c71e723bceedb38ef8fc14543c30b9e82e64cf')

            nodes = await core.nodes('''
                [ it:dev:repo:entry=*
                    :repo={it:dev:repo | limit 1}
                    :file=* as file:bytes
                    :path=foo/bar/baz.exe
                    <(has)+ { it:dev:repo:commit | limit 1 }
                ]
            ''')
            self.nn(nodes[0].get('file'))
            self.nn(nodes[0].get('repo'))
            self.propeq(nodes[0], 'path', 'foo/bar/baz.exe')

            # it:dev:repo:entry and it:dev:repo:diff get file/path from the file:entry interface
            self.true(core.model.form('it:dev:repo:entry').implements('file:entry'))
            self.true(core.model.form('it:dev:repo:diff').implements('file:entry'))

            # it:dev:repo:entry overrides the inherited file/path docs without restating their types
            entry = core.model.form('it:dev:repo:entry')
            self.eq(entry.prop('file').info.get('doc'), 'The file included in the repository.')
            self.eq(entry.prop('path').info.get('doc'), 'The path of the file included in the repository.')

            self.len(1, await core.nodes('it:dev:repo:entry <(has)- it:dev:repo:commit'))

            props = {
                'commit': commit,
                'file': file,
                'path': 'synapse/tets/test_model_infotech.py',
                'url': 'https://github.com/vertexproject/synapse/compare/it_dev_repo_models?expand=1',
            }
            q = '''[(it:dev:repo:diff=$valu :commit=$p.commit as it:dev:repo:commit :file=$p.file as file:bytes :path=$p.path :url=$p.url)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': diff, 'p': props}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:dev:repo:diff', diff))
            self.propeq(node, 'commit', commit)
            self.propeq(node, 'file', file)
            self.propeq(node, 'path', 'synapse/tets/test_model_infotech.py')
            self.propeq(node, 'url', 'https://github.com/vertexproject/synapse/compare/it_dev_repo_models?expand=1')

            props = {
                'repo': repo,
                'name': 'a fancy new release',
                'desc': 'Gonna be a big release friday',
                'updated': 1,
                'id': '1234',
                'url': 'https://github.com/vertexproject/synapse/issues/2821',
                'status': 'open',
                'priority': 'highest',
            }
            q = '''[(it:dev:repo:issue=$valu :repo=$p.repo as it:dev:repo :name=$p.name :desc=$p.desc
                :updated=$p.updated :id=$p.id :url=$p.url
                :status=$p.status :priority=$p.priority :due=20250101 :created=20240101
                :assignee={[ syn:user=root ]}
                :creator={[ inet:service:account=* ]}
                :parent={[ proj:ticket=* ]})]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': issue, 'p': props}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:dev:repo:issue', issue))
            self.propeq(node, 'repo', repo)
            self.propeq(node, 'name', 'a fancy new release')
            self.propeq(node, 'desc', 'Gonna be a big release friday')
            self.propeq(node, 'updated', 1)
            self.propeq(node, 'id', '1234')
            self.propeq(node, 'url', 'https://github.com/vertexproject/synapse/issues/2821')

            # meta:task interface props
            self.propeq(node, 'status', 'open')
            self.propeq(node, 'priority', 50)
            self.nn(node.get('due'))
            self.nn(node.get('created'))
            self.nn(node.get('assignee'))
            self.nn(node.get('parent'))
            # :creator stays an inet:service:account (not widened to entity:actor)
            self.len(1, await core.nodes('it:dev:repo:issue :creator -> inet:service:account'))
            self.len(1, await core.nodes('it:dev:repo:issue :assignee -> syn:user'))
            self.len(1, await core.nodes('it:dev:repo:issue :parent -> proj:ticket'))

            props = {
                'parent': parent,
                'start': commit,
                'name': 'IT_dev_repo_models',
                'url': 'https://github.com/vertexproject/synapse/tree/it_dev_repo_models',
                'merged': 1,
            }
            q = '''[(it:dev:repo:branch=$valu :parent=$p.parent as it:dev:repo:branch :start=$p.start as it:dev:repo:commit :name=$p.name
                :url=$p.url :merged=$p.merged)]'''
            nodes = await core.nodes(q, opts={'vars': {'valu': branch, 'p': props}})
            self.len(1, nodes)
            node = nodes[0]
            self.eq(node.ndef, ('it:dev:repo:branch', branch))
            self.propeq(node, 'parent', parent)
            self.propeq(node, 'start', commit)
            self.propeq(node, 'name', 'IT_dev_repo_models')
            self.propeq(node, 'url', 'https://github.com/vertexproject/synapse/tree/it_dev_repo_models')
            self.propeq(node, 'merged', 1)

            nodes = await core.nodes('it:dev:repo')
            self.len(2, nodes)

            nodes = await core.nodes('it:dev:repo <- *')
            self.len(5, nodes)

            nodes = await core.nodes('it:dev:repo:commit')
            self.len(3, nodes)

            nodes = await core.nodes('it:dev:repo:type:taxonomy')
            self.len(1, nodes)

            # the repo comment forms were folded into the generic inet:service:comment form
            self.none(core.model.form('it:dev:repo:issue:comment'))
            self.none(core.model.form('it:dev:repo:diff:comment'))
            self.true(core.model.form('it:dev:repo:issue').implements('inet:service:commentable'))
            self.true(core.model.form('it:dev:repo:diff').implements('inet:service:commentable'))

            # the repo label forms were generalized into inet:service:label / inet:service:labeled
            self.none(core.model.form('it:dev:repo:label'))
            self.none(core.model.form('it:dev:repo:issue:label'))
            self.true(core.model.form('it:dev:repo:issue').implements('inet:service:labelable'))

            nodes = await core.nodes('it:dev:repo:remote')
            self.len(1, nodes)

            nodes = await core.nodes('it:dev:repo:remote :repo -> it:dev:repo')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:dev:repo', repo))

            nodes = await core.nodes('it:dev:repo:remote :remote -> it:dev:repo')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('it:dev:repo', origin))

            nodes = await core.nodes('it:dev:repo:branch=$guid :parent -> *', {'vars': {'guid': branch}})
            self.len(1, nodes)

    async def test_infotech_vulnscan(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('''
                [ it:sec:vuln:scan=*
                    :time=202308180819
                    :desc="Woot Woot"
                    :id=FOO-10
                    :ext:url=https://vertex.link/scans/FOO-10
                    :software:name=nessus
                    :software={[ it:software=* :name=nessus ]}
                    :operator={[ entity:contact=* :name=visi ]}
                ]
            ''')
            self.len(1, nodes)

            self.propeq(nodes[0], 'time', 1692346740000000)
            self.propeq(nodes[0], 'software:name', 'nessus')
            self.propeq(nodes[0], 'desc', 'Woot Woot')
            self.propeq(nodes[0], 'id', 'FOO-10')
            self.propeq(nodes[0], 'ext:url', 'https://vertex.link/scans/FOO-10')

            self.nn(nodes[0].get('operator'))
            self.nn(nodes[0].get('software'))

            self.len(1, await core.nodes('it:sec:vuln:scan -> entity:contact +:name=visi'))
            self.len(1, await core.nodes('it:sec:vuln:scan -> it:software +:name=nessus'))

            nodes = await core.nodes('''
                [ it:sec:vuln:scan:result=*
                    :scan={it:sec:vuln:scan}
                    :vuln={[ risk:vuln=* :name="nucsploit9k" ]}
                    :desc="Network service is vulnerable to nucsploit9k"
                    :id=FOO-10.0
                    :ext:url=https://vertex.link/scans/FOO-10/0
                    :time=2023081808190828
                    :mitigated=2023081808190930
                    :mitigation={[ risk:mitigation=* :name="mitigate this" ]}
                    :asset={[ inet:server=tcp://1.2.3.4:443 ]}
                    :priority=high
                    :severity=highest
                ]
            ''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'priority', 40)
            self.propeq(nodes[0], 'severity', 50)
            self.propeq(nodes[0], 'time', 1692346748280000)
            self.propeq(nodes[0], 'mitigated', 1692346749300000)
            self.propeq(nodes[0], 'desc', 'Network service is vulnerable to nucsploit9k')
            self.propeq(nodes[0], 'id', 'FOO-10.0')
            self.propeq(nodes[0], 'ext:url', 'https://vertex.link/scans/FOO-10/0')

            self.len(1, await core.nodes('it:sec:vuln:scan:result :asset -> * +inet:server'))
            self.len(1, await core.nodes('it:sec:vuln:scan:result -> risk:vuln +:name=nucsploit9k'))
            self.len(1, await core.nodes('it:sec:vuln:scan:result -> risk:mitigation +:name="mitigate this"'))

    async def test_infotech_it_sec_metrics(self):

        async with self.getTestCore() as core:
            nodes = await core.nodes('''
                [ it:sec:metrics=*

                    :org={ gen.org vertex }
                    :org:name=vertex
                    :org:fqdn=vertex.link

                    :period=(202307, 202308)

                    :alerts:count=100
                    :alerts:falsepos=90
                    :alerts:meantime:triage=2:00:00

                    :assets:users=13
                    :assets:hosts=123

                    :assets:vulns:count=4
                    :assets:vulns:mitigated=2
                    :assets:vulns:discovered=4
                    :assets:vulns:preexisting=2

                    :assets:vulns:meantime:mitigate="1D 2:37:00"

                ]
            ''')
            self.len(1, nodes)

            self.propeq(nodes[0], 'org:name', 'vertex')
            self.propeq(nodes[0], 'org:fqdn', 'vertex.link')
            self.propeq(nodes[0], 'period', (1688169600000000, 1690848000000000, 2678400000000))

            self.propeq(nodes[0], 'alerts:count', 100)
            self.propeq(nodes[0], 'alerts:falsepos', 90)
            self.propeq(nodes[0], 'alerts:meantime:triage', 7200000000)

            self.propeq(nodes[0], 'assets:users', 13)
            self.propeq(nodes[0], 'assets:hosts', 123)

            self.propeq(nodes[0], 'assets:vulns:count', 4)
            self.propeq(nodes[0], 'assets:vulns:mitigated', 2)
            self.propeq(nodes[0], 'assets:vulns:discovered', 4)
            self.propeq(nodes[0], 'assets:vulns:preexisting', 2)

            self.len(1, await core.nodes('it:sec:metrics -> ou:org +:name=vertex'))

    async def test_infotech_windows(self):

        async with self.getTestCore() as core:

            display = core.model.type('it:os:windows:registry:entry').info.get('display')
            self.eq(['key', 'name', 'value'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('''
                [ it:os:windows:service=*
                    :name=Woot
                    :host=* as it:host
                    :type=(0x20)
                    :start=(0x20)
                    :errorcontrol=(0x20)
                    :displayname="Foo Bar Baz"
                    :imagepath=c:/windows/system32/woot.exe
                    :description="Lorem ipsum dolor sit amet, consectetur adipiscing elit."
                ]
            ''')

            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'Woot')
            self.propeq(nodes[0], 'type', 0x20)
            self.propeq(nodes[0], 'start', 0x20)
            self.propeq(nodes[0], 'errorcontrol', 0x20)
            self.propeq(nodes[0], 'displayname', 'Foo Bar Baz')
            self.propeq(nodes[0], 'imagepath', 'c:/windows/system32/woot.exe')
            self.propeq(nodes[0], 'description', 'Lorem ipsum dolor sit amet, consectetur adipiscing elit.')

            self.len(1, await core.nodes('it:os:windows:service -> it:host'))
            self.len(1, await core.nodes('it:os:windows:service -> file:path'))
            self.len(1, await core.nodes('it:host:activity:host'))

            # service configuration is host metadata, not execution
            for name in ('exe', 'sandbox:file'):
                prop = core.model.prop(f'it:os:windows:service:{name}')
                self.eq({'eoldate': '2027-01-01'}, prop.deprecated)
                self.eq([f'it:host:exec:{name}', f'it:host:activity:{name}'], prop.ifaces)

            self.false(core.model.prop('it:exec:proc:exe').deprecated)
            self.false(core.model.prop('it:exec:command:exe').deprecated)

            msgs = await core.stormlist('it:os:windows:service [ :exe=* as file:bytes :sandbox:file=* as file:bytes ]')
            self.stormIsInWarn('The property it:os:windows:service:exe is deprecated and will be removed on or after 2027-01-01.', msgs)
            self.stormIsInWarn('The property it:os:windows:service:sandbox:file is deprecated and will be removed on or after 2027-01-01.', msgs)
            self.len(1, await core.nodes('it:os:windows:service :exe -> file:bytes'))

            self.len(1, await core.nodes('[ it:exec:proc=* <(ledto)+ { it:os:windows:service } ]'))

            nodes = await core.nodes('[ it:exec:windows:service:add=* :target={ it:os:windows:service } ]')
            self.len(1, nodes)
            self.nn(nodes[0].get('target'))
            self.len(1, await core.nodes('it:exec:windows:service:add -> it:os:windows:service'))

            nodes = await core.nodes('[ it:exec:windows:service:del=* :target={ it:os:windows:service } ]')
            self.len(1, nodes)
            self.nn(nodes[0].get('target'))
            self.len(1, await core.nodes('it:exec:windows:service:del -> it:os:windows:service'))

            nodes = await core.nodes('''[
                it:os:windows:registry:entry=*
                    :key=foo/bar/baz
                    :name=faz
                    :value={[ it:dev:int=0xf0 ]}
                    :seen=2022
            ]''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'key', 'foo/bar/baz')
            self.propeq(nodes[0], 'name', 'faz')
            self.propeq(nodes[0], 'value', 0xf0, type='it:dev:int')
            self.nn(nodes[0].get('seen'))
            self.len(1, await core.nodes('it:dev:int=0xf0 -> it:os:windows:registry:entry'))
            self.len(1, await core.nodes('it:os:windows:registry:entry [ :value={[ file:bytes=* ]} ]'))
            self.len(1, await core.nodes('it:os:windows:registry:entry [ :value={[ it:dev:str=woot ]} ]'))
            self.len(1, await core.nodes('it:os:windows:registry:entry -> it:os:windows:registry:key'))

    async def test_infotech_windows_task(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'uri': '\\Microsoft\\Windows\\Woot\\Telemetry'}}

            nodes = await core.nodes('''
                [ it:os:windows:task=*
                    :host=* as it:host
                    :cmds=("cmd.exe /c woot.bat", "PowerShell.exe -Enc ZgBvAG8A", "cmd.exe /c woot.bat")
                    :account=* as it:host:windows:account
                    :period=(2020-01-01, 2021-01-01)
                    :desc="Daily telemetry upload"
                    :uri=$uri
                    :path=c:/windows/system32/tasks/woot.xml
                    :file=* as file:bytes
                    :activity={[ it:os:posix:cron=* ]}
                ]
            ''', opts=opts)

            self.len(1, nodes)
            self.propeq(nodes[0], 'desc', 'Daily telemetry upload')
            self.propeq(nodes[0], 'uri', '/Microsoft/Windows/Woot/Telemetry')
            self.propeq(nodes[0], 'path', 'c:/windows/system32/tasks/woot.xml')
            self.propeq(nodes[0], 'period', (1577836800000000, 1609459200000000, 31622400000000))
            self.nn(nodes[0].get('host'))
            self.nn(nodes[0].get('account'))
            self.nn(nodes[0].get('file'))
            self.nn(nodes[0].get('activity'))

            # the commands stay in order and the repeat is preserved, so the
            # pivot walks three entries but resolves only two distinct nodes
            self.propeq(nodes[0], 'cmds', ('cmd.exe /c woot.bat',
                                           'PowerShell.exe -Enc ZgBvAG8A',
                                           'cmd.exe /c woot.bat'))

            self.len(1, await core.nodes('it:os:windows:task -> it:host'))
            self.len(3, await core.nodes('it:os:windows:task -> it:cmd'))
            self.len(2, await core.nodes('it:cmd'))
            self.len(1, await core.nodes('it:os:windows:task :account -> it:host:windows:account'))
            self.len(1, await core.nodes('it:os:windows:task -> file:bytes'))
            self.len(2, await core.nodes('it:os:windows:task -> file:path'))
            self.len(1, await core.nodes('it:os:windows:task :activity -> it:os:posix:cron'))
            self.len(1, await core.nodes('it:os:windows:task:desc="daily telemetry upload"'))
            self.len(1, await core.nodes('it:os:windows:task:period@=2020'))

            # meta:causal arrives via base:activity rather than being declared
            form = core.model.form('it:os:windows:task')
            self.true(form.implements('file:entry'))
            self.true(form.implements('meta:usable'))
            self.true(form.implements('base:activity'))
            self.true(form.implements('meta:causal'))

    async def test_infotech_posix_cron(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('''
                [ it:os:posix:cron=*
                    :host=* as it:host
                    :cmd="/usr/bin/backup.sh --full"
                    :schedule="*/5 * * * *"
                    :account=* as it:host:posix:account
                    :period=(2020-01-01, 2021-01-01)
                    :desc="nightly backup"
                    :path=/etc/cron.d/backup
                    :file=* as file:bytes
                ]
            ''')

            self.len(1, nodes)
            self.propeq(nodes[0], 'cmd', '/usr/bin/backup.sh --full')
            self.propeq(nodes[0], 'schedule', '*/5 * * * *')
            self.propeq(nodes[0], 'desc', 'nightly backup')
            self.propeq(nodes[0], 'path', '/etc/cron.d/backup')
            self.propeq(nodes[0], 'period', (1577836800000000, 1609459200000000, 31622400000000))
            self.nn(nodes[0].get('host'))
            self.nn(nodes[0].get('account'))
            self.nn(nodes[0].get('file'))

            self.len(1, await core.nodes('it:os:posix:cron -> it:host'))
            self.len(1, await core.nodes('it:os:posix:cron -> it:cmd'))
            self.len(1, await core.nodes('it:os:posix:cron :account -> it:host:posix:account'))
            self.len(1, await core.nodes('it:os:posix:cron -> file:bytes'))
            self.len(1, await core.nodes('it:os:posix:cron -> file:path'))
            self.len(1, await core.nodes('it:os:posix:cron:schedule="*/5 * * * *"'))
            self.len(1, await core.nodes('it:os:posix:cron:period@=2020'))

    async def test_infotech_mitre(self):

        async with self.getTestCore() as core:

            nodes = await core.nodes('[ it:mitre:attack:group:id=G0100 ]')
            self.len(1, nodes)
            self.eq('G0100', nodes[0].ndef[1])
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ it:mitre:attack:group:id=foo ]')

            nodes = await core.nodes('[ it:mitre:attack:tactic:id=TA0040 ]')
            self.len(1, nodes)
            self.eq('TA0040', nodes[0].ndef[1])
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ it:mitre:attack:tactic:id=foo ]')

            nodes = await core.nodes('[ it:mitre:attack:technique:id=T1548.123 ]')
            self.len(1, nodes)
            self.eq('T1548.123', nodes[0].ndef[1])
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ it:mitre:attack:technique:id=foo ]')

            nodes = await core.nodes('[ it:mitre:attack:mitigation:id=M1036 ]')
            self.len(1, nodes)
            self.eq('M1036', nodes[0].ndef[1])
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ it:mitre:attack:mitigation:id=foo ]')

            nodes = await core.nodes('[ it:mitre:attack:software:id=S0154 ]')
            self.len(1, nodes)
            self.eq('S0154', nodes[0].ndef[1])
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ it:mitre:attack:software:id=foo ]')

            nodes = await core.nodes('[ it:mitre:attack:campaign:id=C0028 ]')
            self.len(1, nodes)
            self.eq('C0028', nodes[0].ndef[1])
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[ it:mitre:attack:campaign:id=foo ]')

            # Test that MITRE ATT&CK IDs can be set on :id/:ids properties of related forms
            nodes = await core.nodes('[ risk:threat=* :id=G0100 :ids=(G0101,) ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'G0100', type='it:mitre:attack:group:id')
            self.eq((('it:mitre:attack:group:id', 'G0101'),), nodes[0].get('ids'))

            nodes = await core.nodes('[ entity:campaign=* :id=C0028 :ids=(C0029,) ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'C0028', type='it:mitre:attack:campaign:id')
            self.eq((('it:mitre:attack:campaign:id', 'C0029'),), nodes[0].get('ids'))

            nodes = await core.nodes('[ it:software=* :id=S0154 :ids=(S0155,) ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'S0154', type='it:mitre:attack:software:id')
            self.eq((('it:mitre:attack:software:id', 'S0155'),), nodes[0].get('ids'))

            nodes = await core.nodes('[ meta:technique=* :id=T1548 :ids=(T1549,) ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'T1548', type='it:mitre:attack:technique:id')
            self.eq((('it:mitre:attack:technique:id', 'T1549'),), nodes[0].get('ids'))

            nodes = await core.nodes('[ risk:mitigation=* :id=M1036 :ids=(M1037,) ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'M1036', type='it:mitre:attack:mitigation:id')
            self.eq((('it:mitre:attack:mitigation:id', 'M1037'),), nodes[0].get('ids'))

            nodes = await core.nodes('[ plan:phase=* :id=TA0040 :ids=(TA0041,) ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'TA0040', type='it:mitre:attack:tactic:id')
            self.eq((('it:mitre:attack:tactic:id', 'TA0041'),), nodes[0].get('ids'))
