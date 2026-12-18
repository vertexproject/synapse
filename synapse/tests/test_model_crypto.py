import hashlib

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.tests.utils as s_t_utils


BITS = 2048
HEXSTR_MODULUS = 'abbd407f417fe8d6632aae1c6d09b271416bef9244e61f7c7c2856ddfde3ecf93cd50b3eaea5c9b8cb9bfb5a317bf50925a' \
                 'b500a06247ec2f3294891a8e62c317ee648f933ec1bf760a9d7e9a5ea4706b2a2c3f6376079114ddcc7a15d3fecf001458f' \
                 '22f0551802a25ef95cf464aabeb0514ea3849583bc09022730c44a2ff5f893fc6885add69c103d75114dd2f11436f617fbf' \
                 'b0af2978802aabf35483bbfcc470d50d6afb4283c1d06d2bf27efe9d7c09f226895633a46c3d77173bf0db8634299462b5f' \
                 '29629ad3b0470c76ddfd331ed0207d4dbd5fd44a2f66ca5f802ac0130e4a4bb2c149b5baa7a373188823ee21fe2950a76c8' \
                 '18586919f7914453d'
HEXSTR_PUBLIC_EXPONENT = 0x10001
HEXSTR_PRIVATE_EXPONENT = '9db58a80120f3b2b7d1f998a231b8f916fa985f4456f2a24f0033f5a56a7b35b61e0a695e65dfab3c7ceb2f0ad' \
                          '968e7bdaeac9f29a97730ce5add8a5627c14c3532c7880d88c8f56099f8ed65275a4c9e2cb93b70c3d7c904677' \
                          '639fac7962c537f5bfaf2f12859d0dacb7c403ee59da0922715bba0a6f5202d7c653833e39715f04664c2396c4' \
                          '7bdf3f09f5486d8f6aea767ba011f1a5a10c8b57f079aea58abfd5e50ef20aa5e09b1082f6af98e806c9aeeb89' \
                          '4148a7d82cd6e1443c6115eb567fba0eacf5b7178518b8ba312da6ace22238d1ed19f3e703652576a6152ba60d' \
                          '4d4c6bc75b3ee7c8efeadee0c5ed7c14bf2930a6c4f13137becf38912f49c5'
HEXSTR_PRIVATE_PRIME_P = 'dee90ee63c12729a3fe7d38c581abf7e1c784ec0bd4bfdd1282286ea9996673942a24c7c98b31c6cd12db8ba96d' \
                         'a785c4392569d7bfc2be9d9907c3b7fbf40d31891642952a0e5a23dfbe721a746588df9a246ea4936a1958f66fd' \
                         '3a32c08008a0f6ed9b516fa869fb08a57ef31c0ec217f173e489a2f8f111e25c25c961c2b7'
HEXSTR_PRIVATE_PRIME_Q = 'c53b9c8dfb3dda04d16c7f779a02b3b8c7b44bf876dc88ad562778eafaded9ade882ccfb887761515a251c22476' \
                         '1bef7207fa489e398041787cfbd155f1034a207d517f06bc76a044262484f82f0c6a887f776b1dce837408999d8' \
                         '8dd33a96c7f80e23719e77a11075d337bf9cc47d7dbf98e341b81c23f165dd15ccfd2973ab'

TEST_MD5 = hashlib.md5(b'test', usedforsecurity=False).hexdigest()
TEST_SHA1 = hashlib.sha1(b'test', usedforsecurity=False).hexdigest()
TEST_SHA256 = hashlib.sha256(b'test').hexdigest()
TEST_SHA384 = hashlib.sha384(b'test').hexdigest()
TEST_SHA512 = hashlib.sha512(b'test').hexdigest()

class CryptoModelTest(s_t_utils.SynTest):

    async def test_model_crypto_keys(self):

        async with self.getTestCore() as core:
            display = core.model.type('crypto:key:rsa').info.get('display')
            self.eq(['bits', 'public:exponent', 'public:modulus'],
                    [col['opts']['name'] for col in display['columns']])

            opts = {
                'vars': {
                    'sha1': TEST_SHA1,
                    'sha256': TEST_SHA256,
                }
            }
            nodes = await core.nodes('''
                [ crypto:key:base=*
                    :bits=2048
                    :algorithm={[ meta:algorithm=* :name=rsa ]}
                    :public:hashes=(
                        {[crypto:hash:sha1=$sha1]},
                        {[crypto:hash:sha256=$sha256]},
                        {[crypto:hash:sha1=$sha1]},
                    )
                    :private:hashes=(
                        {[crypto:hash:sha1=$sha1]},
                    )
                    :seen=2022
                ]
            ''', opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'bits', 2048)
            self.nn(nodes[0].get('algorithm'))
            self.len(2, nodes[0].get('public:hashes'))
            self.len(1, nodes[0].get('private:hashes'))
            self.nn(nodes[0].get('seen'))

            self.len(1, await core.nodes('crypto:key:base -> meta:algorithm'))
            self.len(1, await core.nodes('crypto:key:base :public:hashes -> crypto:hash:sha1'))
            self.len(1, await core.nodes('crypto:key:base :public:hashes -> crypto:hash:sha256'))
            self.len(1, await core.nodes('crypto:key:base :private:hashes -> crypto:hash:sha1'))

            nodes = await core.nodes('''
                [ crypto:key:secret=*
                    :mode=CBC
                    :iv=AAAA
                    :value=BBBB
                    :algorithm={[ meta:algorithm=* :name=aes256 ]}
                    :seed:passwd=s3cret
                    :seed:algorithm={[ meta:algorithm=* :name=pbkdf2 ]}
                    +(decrypts)> {[ file:bytes=* ]}
                ]
            ''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'mode', 'CBC')
            self.nn(nodes[0].get('algorithm'))
            self.propeq(nodes[0], 'seed:passwd', 's3cret')
            self.nn(nodes[0].get('seed:algorithm'))
            self.propeq(nodes[0], 'iv', 'aaaa')
            self.propeq(nodes[0], 'value', 'bbbb')

            self.len(2, await core.nodes('crypto:key:secret -> meta:algorithm'))
            self.len(1, await core.nodes('crypto:key:secret -(decrypts)> file:bytes'))

            nodes = await core.nodes('''
                [ crypto:key:rsa=*
                    :bits=2048
                    :algorithm={[ meta:algorithm=* :name=rsa ]}
                    :public:modulus=AAAA
                    :public:exponent=CCCC
                    :private:exponent=BB:BB
                    :private:coefficient=DDDD
                    :private:primes = {[ crypto:key:rsa:prime=({"value": "aaaa", "exponent": "bbbb"}) ]}
                    :public:hashes = { crypto:hash:sha1=$sha1 }
                    :private:hashes = { crypto:hash:sha256=$sha256 }
                ]
            ''', opts=opts)
            self.len(1, nodes)
            self.propeq(nodes[0], 'bits', 2048)
            self.nn(nodes[0].get('algorithm'))
            self.propeq(nodes[0], 'public:modulus', 'aaaa')
            self.propeq(nodes[0], 'public:exponent', 'cccc')
            self.propeq(nodes[0], 'private:exponent', 'bbbb')
            self.propeq(nodes[0], 'private:coefficient', 'dddd')
            self.propeq(nodes[0], 'public:hashes', [TEST_SHA1])
            self.propeq(nodes[0], 'private:hashes', [TEST_SHA256])

            self.len(1, await core.nodes('crypto:key:rsa -> meta:algorithm'))
            self.len(1, await core.nodes('crypto:key:rsa -> crypto:key:rsa:prime'))

            nodes = await core.nodes('''
                [ crypto:key:dsa=*
                    :algorithm={[ meta:algorithm=* :name=dsa ]}
                    :public=aaaa
                    :private=bbbb

                    :public:p=cccc
                    :public:q=dddd
                    :public:g=eeee

                    :public:hashes = { crypto:hash:sha1=$sha1 }
                    :private:hashes = { crypto:hash:sha256=$sha256 }
                ]
            ''', opts=opts)
            self.len(1, nodes)
            self.nn(nodes[0].get('algorithm'))
            self.propeq(nodes[0], 'public', 'aaaa')
            self.propeq(nodes[0], 'private', 'bbbb')
            self.propeq(nodes[0], 'public:p', 'cccc')
            self.propeq(nodes[0], 'public:q', 'dddd')
            self.propeq(nodes[0], 'public:g', 'eeee')
            self.propeq(nodes[0], 'public:hashes', [TEST_SHA1])
            self.propeq(nodes[0], 'private:hashes', [TEST_SHA256])

            self.len(1, await core.nodes('crypto:key:dsa -> meta:algorithm'))

            nodes = await core.nodes('''
                [ crypto:key:ecdsa=*
                    :algorithm={[ meta:algorithm=* :name=ecdsa ]}
                    :curve=p-256
                    :private=ffff
                    :public=aaaa
                    :public:p=aaab
                    :public:a=aaac
                    :public:b=aaad
                    :public:gx=aaae
                    :public:gy=aaaf
                    :public:n=aaba
                    :public:h=aaca
                    :public:x=aada
                    :public:y=aaea
                    :public:hashes={crypto:hash:sha1=$sha1}
                    :private:hashes={ crypto:hash:sha256=$sha256}
                ]
            ''', opts=opts)
            self.len(1, nodes)
            self.nn(nodes[0].get('algorithm'))
            self.propeq(nodes[0], 'private', 'ffff')
            self.propeq(nodes[0], 'public', 'aaaa')
            self.propeq(nodes[0], 'public:p', 'aaab')
            self.propeq(nodes[0], 'public:a', 'aaac')
            self.propeq(nodes[0], 'public:b', 'aaad')
            self.propeq(nodes[0], 'public:gx', 'aaae')
            self.propeq(nodes[0], 'public:gy', 'aaaf')
            self.propeq(nodes[0], 'public:n', 'aaba')
            self.propeq(nodes[0], 'public:h', 'aaca')
            self.propeq(nodes[0], 'public:x', 'aada')
            self.propeq(nodes[0], 'public:y', 'aaea')
            self.propeq(nodes[0], 'public:hashes', [TEST_SHA1])
            self.propeq(nodes[0], 'private:hashes', [TEST_SHA256])

    async def test_model_crypto_currency(self):

        async with self.getTestCore() as core:

            display = core.model.type('crypto:currency:address').info.get('display')
            self.eq(['chain::symbol', 'iden'],
                    [col['opts']['name'] for col in display['columns']])

            display = core.model.type('crypto:currency:chain').info.get('display')
            self.eq(['symbol', 'id'],
                    [col['opts']['name'] for col in display['columns']])

            nodes = await core.nodes('[ crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"}) :name=Bitcoin ]')
            self.len(1, nodes)
            btciden = nodes[0].ndef[1]

            nodes = await core.nodes('[ crypto:currency:chain=({"symbol": "eth", "id": "eip155:1"}) :name=Ethereum ]')
            self.len(1, nodes)
            ethiden = nodes[0].ndef[1]

            opts = {'vars': {'btciden': btciden}}
            # the crypto:currency:chain field must be supplied as a node reference.
            nodes = await core.nodes('[ crypto:currency:client=(1.2.3.4, ({crypto:currency:chain=$btciden}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)) ]', opts=opts)
            self.len(1, nodes)

            nodes = await core.nodes('''
                crypto:currency:address=({crypto:currency:chain=$btciden}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                [ :seed={[ crypto:key:secret=(asdf,) ]} ]
            ''', opts=opts)
            self.propeq(nodes[0], 'seed', '91a14b40da052cb388bf6b6d7723adee', type='crypto:key:secret')
            self.len(1, await core.nodes('crypto:currency:address -> crypto:currency:chain +:id="bip122:000000000019d6689c085ae165831e93" +:name=bitcoin +:symbol=btc'))

            nodes = await core.nodes('inet:client=1.2.3.4 -> crypto:currency:client -> crypto:currency:address')
            self.propeq(nodes[0], 'chain', btciden)
            self.propeq(nodes[0], 'iden', '1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2')

            # these would explode if the model was wrong
            self.len(1, await core.nodes('crypto:currency:address [ :desc="woot woot" :contact={[ entity:contact=* ]} ] -> entity:contact'))
            self.len(1, await core.nodes('crypto:currency:address:iden=1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2'))
            self.len(1, await core.nodes(f'crypto:currency:address:chain={btciden}'))
            self.len(1, await core.nodes('crypto:currency:client:inetaddr=1.2.3.4'))

            opts = {'vars': {
                'input': hashlib.sha256(b'asdf').hexdigest(),
                'output': hashlib.sha256(b'qwer').hexdigest(),
            }}

            payors = await core.nodes('[ crypto:payment:input=* :index=0 :transaction=(t1,) as crypto:currency:transaction :address=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2) :value=30 ]')
            self.propeq(payors[0], 'value', '30')
            self.propeq(payors[0], 'index', 0)
            self.propeq(payors[0], 'address', (btciden, '1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2'))

            payees = await core.nodes('[ crypto:payment:output=* :index=0 :transaction=(t1,) as crypto:currency:transaction :address=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2) :value=30 ]')
            self.propeq(payees[0], 'value', '30')
            self.propeq(payees[0], 'index', 0)
            self.propeq(payees[0], 'address', (btciden, '1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2'))

            payfees = await core.nodes('[ crypto:payment:fee=(t1, feepayer) :transaction=(t1,) as crypto:currency:transaction :address=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2) :value=0.0001 ]')
            self.len(1, payfees)
            self.propeq(payfees[0], 'value', '0.0001')
            self.propeq(payfees[0], 'address', (btciden, '1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2'))
            self.len(1, await core.nodes('crypto:payment:fee -> crypto:currency:transaction'))
            self.len(1, await core.nodes('crypto:payment:fee -> crypto:currency:address'))

            payor = payors[0].ndef[1]
            payee = payees[0].ndef[1]

            nodes = await core.nodes('''
                [
                    crypto:currency:transaction=(t1,)
                        :hash=0x01020304
                        :desc="Woot Woot"
                        :block=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 998877)
                        :block:chain={[ crypto:currency:chain=* :name=bitcoin ]}
                        :success=1
                        :status:code=10
                        :status:message=success
                        :to = ({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                        :from = ({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                        :fee = 0.0001
                        :fee:limit = 0.001
                        :fee:asked = 0.0002
                        :value = 30
                        :time = 20211031
                        :contract:input = {[ file:bytes=({"sha256": $input}) ]}
                        :contract:output = {[ file:bytes=({"sha256": $output}) ]}
                ]
            ''', opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'hash', '01020304')
            self.propeq(node, 'desc', 'Woot Woot')
            self.propeq(node, 'block', (btciden, 998877))
            self.nn(node.get('block:chain'))
            self.propeq(node, 'success', True)
            self.propeq(node, 'status:code', 10)
            self.propeq(node, 'status:message', 'success')
            self.propeq(node, 'to', (btciden, '1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2'))
            self.propeq(node, 'from', (btciden, '1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2'))
            self.propeq(node, 'fee', '0.0001')
            self.propeq(node, 'fee:limit', '0.001')
            self.propeq(node, 'fee:asked', '0.0002')
            self.propeq(node, 'value', '30')
            self.propeq(node, 'time', 1635638400000000)
            self.propeq(node, 'contract:input', 'c7b0fb6229283d0f30a360f8b81d63e5')
            self.propeq(node, 'contract:output', '074ce17fabf0f083843f83246533deb3')

            q = 'crypto:currency:transaction=(t1,) | tee { -> crypto:payment:input } { -> crypto:payment:output }'
            nodes = await core.nodes(q)
            self.eq({n.ndef[1] for n in nodes}, {payor, payee})

            # Adding a node from a property dict routes the secondary prop subs
            # through the bulk ProtoNode.getSubSetOps() op builder rather than the
            # ProtoNode.set() path. A sub which itself carries declared sub props
            # (block -> block:chain) must be resolved and set via that path.
            nodes = await core.nodes('''
                $chain = {[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}
                $block = ($chain, 778899)
                $valu = ({"block": $block})
                [ crypto:currency:transaction=$valu ]
            ''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'block', (btciden, 778899))
            self.propeq(node, 'block:chain', btciden)

            nodes = await core.nodes('''
                [
                    crypto:currency:block=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 12345)
                        :hash=0x01020304
                        :minedby = ({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                        :time=20211130
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'chain', btciden)
            self.propeq(node, 'offset', 12345)
            self.propeq(node, 'hash', '01020304')
            self.propeq(node, 'time', 1638230400000000)

            nodes = await core.nodes('''
                [
                    crypto:smart:contract=*
                        :transaction=* as crypto:currency:transaction
                        :bytecode={[ file:bytes=({"sha256": $input}) ]}
                        :address = ({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                        :token:name=Foo
                        :token:symbol=Bar
                        :token:totalsupply=300
                ]''', opts=opts)
            self.len(1, nodes)
            node = nodes[0]
            self.nn(node.get('transaction'))
            self.propeq(node, 'bytecode', 'c7b0fb6229283d0f30a360f8b81d63e5')
            self.propeq(node, 'address', (btciden, '1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2'))
            self.propeq(node, 'token:name', 'Foo')
            self.propeq(node, 'token:symbol', 'BAR')
            self.propeq(node, 'token:totalsupply', '300')

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:transfertoken=*
                        :token=({[crypto:smart:contract=2bdea834252a220b61aadf592cc0de66]}, 30)
                        :to=({[crypto:currency:chain=({"symbol": "eth", "id": "eip155:1"})]}, bbbb)
                        :from=({[crypto:currency:chain=({"symbol": "eth", "id": "eip155:1"})]}, aaaa)
                        :transaction=* as crypto:currency:transaction
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.nn(node.get('token'))
            self.nn(node.get('transaction'))
            self.propeq(node, 'to', (ethiden, 'bbbb'))
            self.propeq(node, 'from', (ethiden, 'aaaa'))
            self.len(1, await core.nodes('crypto:smart:effect:transfertoken -> crypto:smart:token'))
            self.len(1, await core.nodes('crypto:smart:effect:transfertoken -> crypto:currency:transaction'))

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:transfertokens=*
                        :to=({[crypto:currency:chain=({"symbol": "eth", "id": "eip155:1"})]}, bbbb)
                        :from=({[crypto:currency:chain=({"symbol": "eth", "id": "eip155:1"})]}, aaaa)
                        :amount=20
                        :transaction=* as crypto:currency:transaction
                        :contract=* as crypto:smart:contract
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.nn(node.get('transaction'))
            self.nn(node.get('contract'))
            self.propeq(node, 'to', (ethiden, 'bbbb'))
            self.propeq(node, 'from', (ethiden, 'aaaa'))
            self.propeq(node, 'amount', '20')
            self.len(1, await core.nodes('crypto:smart:effect:transfertokens -> crypto:smart:contract'))
            self.len(1, await core.nodes('crypto:smart:effect:transfertokens -> crypto:currency:transaction'))

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:edittokensupply=*
                        :amount=20
                        :contract=* as crypto:smart:contract
                        :transaction=* as crypto:currency:transaction
                        :totalsupply=1020
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.nn(node.get('contract'))
            self.nn(node.get('transaction'))
            self.propeq(node, 'amount', '20')
            self.propeq(node, 'totalsupply', '1020')
            self.len(1, await core.nodes('crypto:smart:effect:edittokensupply -> crypto:smart:contract'))
            self.len(1, await core.nodes('crypto:smart:effect:edittokensupply -> crypto:currency:transaction'))

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:minttoken=*
                        :index=0
                        :token=({[crypto:smart:contract=2bdea834252a220b61aadf592cc0de66]}, 30)
                        :transaction=* as crypto:currency:transaction
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'index', 0)
            self.nn(node.get('token'))
            self.nn(node.get('transaction'))
            self.len(1, await core.nodes('crypto:smart:effect:minttoken -> crypto:smart:token'))
            self.len(1, await core.nodes('crypto:smart:effect:minttoken -> crypto:currency:transaction'))

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:burntoken=*
                        :index=0
                        :token=({[crypto:smart:contract=2bdea834252a220b61aadf592cc0de66]}, 30)
                        :transaction=* as crypto:currency:transaction
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'index', 0)
            self.nn(node.get('token'))
            self.nn(node.get('transaction'))
            self.len(1, await core.nodes('crypto:smart:effect:burntoken -> crypto:smart:token'))
            self.len(1, await core.nodes('crypto:smart:effect:burntoken -> crypto:currency:transaction'))

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:proxytoken=*
                        :index=0
                        :token=({[crypto:smart:contract=2bdea834252a220b61aadf592cc0de66]}, 30)
                        :transaction=* as crypto:currency:transaction
                        :owner=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                        :proxy=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'index', 0)
            self.nn(node.get('token'))
            self.nn(node.get('owner'))
            self.nn(node.get('proxy'))
            self.len(1, await core.nodes('crypto:smart:effect:minttoken -> crypto:smart:token'))
            self.len(1, await core.nodes('crypto:smart:effect:minttoken -> crypto:currency:transaction'))

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:proxytokenall=*
                        :index=0
                        :transaction=* as crypto:currency:transaction
                        :contract=* as crypto:smart:contract
                        :owner=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                        :proxy=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                        :approval=true
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'index', 0)
            self.nn(node.get('owner'))
            self.nn(node.get('proxy'))
            self.nn(node.get('contract'))
            self.true(node.get('approval'))
            self.len(2, await core.nodes('crypto:smart:effect:proxytokenall -> crypto:currency:address'))
            self.len(1, await core.nodes('crypto:smart:effect:proxytokenall -> crypto:currency:transaction'))
            self.len(1, await core.nodes('crypto:smart:effect:proxytokenall -> crypto:smart:contract'))

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:proxytokens=*
                        :index=0
                        :transaction=* as crypto:currency:transaction
                        :contract=* as crypto:smart:contract
                        :owner=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                        :proxy=({[crypto:currency:chain=({"symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"})]}, 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2)
                        :amount=0xff
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'index', 0)
            self.nn(node.get('owner'))
            self.nn(node.get('proxy'))
            self.nn(node.get('contract'))
            self.propeq(node, 'amount', '255')
            self.len(2, await core.nodes('crypto:smart:effect:proxytokens -> crypto:currency:address'))
            self.len(1, await core.nodes('crypto:smart:effect:proxytokens -> crypto:currency:transaction'))
            self.len(1, await core.nodes('crypto:smart:effect:proxytokens -> crypto:smart:contract'))

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:freeze=*
                        :index=0
                        :transaction=* as crypto:currency:transaction
                        :contract=* as crypto:smart:contract
                        :address=({[crypto:currency:chain=({"symbol": "eth", "id": "eip155:1"})]}, 0xd73d44149deb8aabd4b53197654a286dedfda827)
                        :frozen=true
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'index', 0)
            self.nn(node.get('contract'))
            self.nn(node.get('address'))
            self.true(node.get('frozen'))
            self.len(1, await core.nodes('crypto:smart:effect:freeze -> crypto:currency:address'))
            self.len(1, await core.nodes('crypto:smart:effect:freeze -> crypto:currency:transaction'))
            self.len(1, await core.nodes('crypto:smart:effect:freeze -> crypto:smart:contract'))

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:seize=*
                        :index=0
                        :transaction=* as crypto:currency:transaction
                        :contract=* as crypto:smart:contract
                        :address=({[crypto:currency:chain=({"symbol": "eth", "id": "eip155:1"})]}, 0xd73d44149deb8aabd4b53197654a286dedfda827)
                        :amount=960007.90
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'index', 0)
            self.nn(node.get('contract'))
            self.nn(node.get('address'))
            self.propeq(node, 'amount', '960007.9')
            self.len(1, await core.nodes('crypto:smart:effect:seize -> crypto:currency:address'))
            self.len(1, await core.nodes('crypto:smart:effect:seize -> crypto:currency:transaction'))
            self.len(1, await core.nodes('crypto:smart:effect:seize -> crypto:smart:contract'))

            nodes = await core.nodes('''
                [
                    crypto:smart:effect:swaptokens=*
                        :index=179
                        :transaction=* as crypto:currency:transaction
                        :contract=* as crypto:smart:contract
                        :address=({[crypto:currency:chain=({"symbol": "eth", "id": "eip155:1"})]}, 0x241ebd14e40899ddb1191c140f85c37917b0505b)
                        :sent:contract=* as crypto:smart:contract
                        :sent:amount=0.025194371619325567
                        :received:contract=* as crypto:smart:contract
                        :received:amount=22574.721
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'index', 179)
            self.nn(node.get('contract'))
            self.nn(node.get('address'))
            self.nn(node.get('sent:contract'))
            self.propeq(node, 'sent:amount', '0.025194371619325567')
            self.nn(node.get('received:contract'))
            self.propeq(node, 'received:amount', '22574.721')
            self.len(1, await core.nodes('crypto:smart:effect:swaptokens -> crypto:currency:address'))
            self.len(1, await core.nodes('crypto:smart:effect:swaptokens -> crypto:currency:transaction'))
            self.len(3, await core.nodes('crypto:smart:effect:swaptokens -> crypto:smart:contract'))

            nodes = await core.nodes('''
                [
                    crypto:currency:bridge:swap=(bridge1,)
                        :name="deBridge.finance"
                        :matched=true
                        :source:transaction=(otxn,) as crypto:currency:transaction
                        :source:address=({[crypto:currency:chain=({"symbol": "eth", "id": "eip155:1"})]}, 0xaaaa)
                        :source:contract=* as crypto:smart:contract
                        :source:amount=1.5
                        :target:transaction=(dtxn,) as crypto:currency:transaction
                        :target:address=({[crypto:currency:chain=({"symbol": "bsc", "id": "eip155:56"})]}, 0xbbbb)
                        :target:contract=* as crypto:smart:contract
                        :target:amount=1490.0
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.propeq(node, 'name', 'deBridge.finance')
            self.propeq(node, 'matched', True)
            self.nn(node.get('source:contract'))
            self.propeq(node, 'source:amount', '1.5')
            self.nn(node.get('target:contract'))
            self.propeq(node, 'target:amount', '1490')

            # the swap is reachable from either leg via its indexed transaction prop, and bridges to the other leg
            self.len(1, await core.nodes('crypto:currency:bridge:swap:source:transaction=(otxn,)'))
            self.len(1, await core.nodes('crypto:currency:bridge:swap:target:transaction=(dtxn,)'))
            self.len(2, await core.nodes('crypto:currency:bridge:swap=(bridge1,) -> crypto:currency:transaction'))
            nodes = await core.nodes('crypto:currency:bridge:swap:source:transaction=(otxn,) :target:transaction -> crypto:currency:transaction')
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('crypto:currency:transaction', s_common.guid(('dtxn',))))

            # is:matched does not imply the target leg is populated
            nodes = await core.nodes('''
                [
                    crypto:currency:bridge:swap=(bridge2,)
                        :matched=true
                        :source:transaction=(otxn2,) as crypto:currency:transaction
                        :source:amount=2.0
                        :target:transaction=(dtxn2,) as crypto:currency:transaction
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.nn(node.get('target:transaction'))
            self.none(node.get('target:address'))
            self.none(node.get('target:contract'))
            self.none(node.get('target:amount'))

            nodes = await core.nodes('''
                [
                    crypto:smart:token=({[crypto:smart:contract=2bdea834252a220b61aadf592cc0de66]}, 30)
                        :owner=({[crypto:currency:chain=({"symbol": "eth", "id": "eip155:1"})]}, aaaa)
                        :nft:url = https://coin.vertex.link/nfts/30
                        :nft:meta = ({'name':'WootWoot'})
                        :nft:meta:name = WootWoot
                        :nft:meta:description = LoLoL
                        :nft:meta:image = https://vertex.link/favicon.ico
                ]''')
            self.len(1, nodes)
            node = nodes[0]
            self.eq((('crypto:smart:contract', '2bdea834252a220b61aadf592cc0de66'), ('hugenum', '30')), node.ndef[1])
            self.propeq(node, 'contract', '2bdea834252a220b61aadf592cc0de66')
            self.propeq(node, 'tokenid', '30')
            self.propeq(node, 'owner', (ethiden, 'aaaa'))
            self.propeq(node, 'nft:url', 'https://coin.vertex.link/nfts/30')
            self.propeq(node, 'nft:meta', {'name': 'WootWoot'})
            self.propeq(node, 'nft:meta:name', 'WootWoot')
            self.propeq(node, 'nft:meta:description', 'LoLoL')
            self.propeq(node, 'nft:meta:image', 'https://vertex.link/favicon.ico')

            nodes = await core.nodes('''
                [ crypto:currency:transaction=*
                    :value = '1e-24'
                ]''')
            self.len(1, nodes)
            self.propeq(nodes[0], 'value', '0.000000000000000000000001')

            nodes = await core.nodes('''
                [ crypto:currency:transaction=*
                    :value = 0.000000000000000000000002
                ]''')
            self.len(1, await core.nodes('crypto:currency:transaction:value=1e-24'))
            self.len(1, await core.nodes('crypto:currency:transaction:value=0.000000000000000000000001'))

            huge = '730750818665451459101841.000000000000000000000002'
            huge2 = '730750818665451459101841.0000000000000000000000015'
            huge3 = '730750818665451459101841.000000000000000000000001'

            self.len(1, await core.nodes(f'[ crypto:currency:transaction=* :value={huge} ]'))
            self.len(1, await core.nodes(f'[ crypto:currency:transaction=* :value={huge2} ]'))
            self.len(2, await core.nodes(f'crypto:currency:transaction:value={huge}'))

            self.len(1, await core.nodes(f'[ crypto:currency:transaction=* :value={huge3} ]'))
            self.len(2, await core.nodes(f'crypto:currency:transaction:value={huge}'))
            self.len(2, await core.nodes(f'crypto:currency:transaction:value={huge2}'))
            self.len(1, await core.nodes(f'crypto:currency:transaction:value={huge3}'))

    async def test_norm_ssdeep(self):
        async with self.getTestCore() as core:  # type: s_cortex.Cortex

            t = core.model.type('crypto:hash:ssdeep')

            # Valid hashes norm cleanly; leading/trailing whitespace is stripped and case sensitivity is maintained
            testvectors = [
                ('98304:PYZdVAWWlLuKn4messQdqSqkxbpYlXLL:iglLlsHSfxVYVL',
                 '98304:PYZdVAWWlLuKn4messQdqSqkxbpYlXLL:iglLlsHSfxVYVL'),
                ('98304:PYZdVAWWlLuKn4messQdqSqkxbpYlXLLo:iglLlsHSfxVYVLs',
                 '98304:PYZdVAWWlLuKn4messQdqSqkxbpYlXLLo:iglLlsHSfxVYVLs'),
                ('24:eMPMHYRQBUuJT+Xv51ivpeaxWbktsgWXfSY+Xv51ivpeaxWb00XVFfOrzWXfS:eMPEPUuiUeaOMSqDUeaO0YOOK',
                 '24:eMPMHYRQBUuJT+Xv51ivpeaxWbktsgWXfSY+Xv51ivpeaxWb00XVFfOrzWXfS:eMPEPUuiUeaOMSqDUeaO0YOOK'),
                ('3:YC/OQWPDJCp2UDXV8JlB3I/eL3Ju3KOS:YCGfVCilaU3AS',
                 '3:YC/OQWPDJCp2UDXV8JlB3I/eL3Ju3KOS:YCGfVCilaU3AS'),
                # Leading/trailing whitespace is stripped
                ('  98304:PYZdVAWWlLuKn4messQdqSqkxbpYlXLL:iglLlsHSfxVYVL  ',
                 '98304:PYZdVAWWlLuKn4messQdqSqkxbpYlXLL:iglLlsHSfxVYVL'),
                # Spec boundary: hash1 max 64 chars (SPAMSUM_LENGTH)
                # hash2 max 64 chars (SPAMSUM_LENGTH) when FUZZY_FLAG_NOTRUNC is set,
                # or 32 chars (SPAMSUM_LENGTH/2) in default truncated mode
                ('6:' + 'A' * 64 + ':' + 'B' * 32,
                 '6:' + 'A' * 64 + ':' + 'B' * 32),
                ('6:' + 'A' * 64 + ':' + 'B' * 64,
                 '6:' + 'A' * 64 + ':' + 'B' * 64),
                # Empty hash segments are valid (SYN-11217); the empty file's ssdeep is 3::
                ('3::', '3::'),
                ('3:A:', '3:A:'),
                ('3::A', '3::A'),
            ]

            for valu, expected in testvectors:
                norm, subs = await t.norm(valu)
                self.eq(norm, expected, f'{valu=}')

            # Invalid hashes raise BadTypeValu
            badvectors = [
                'notanssdeep',
                'abc:hash1:hash2',
                '98304:hash1',
                '0:PYZd:iglL',
                '2:PYZd:iglL',
                # Invalid characters in hash segments
                '98304:PYZd!VAlXLL:iglL',
                # hash1 exceeds SPAMSUM_LENGTH (64)
                '98304:' + 'A' * 65 + ':iglL',
                # hash2 exceeds SPAMSUM_LENGTH (64)
                '98304:iglL:' + 'A' * 65,
                # Extra segment
                '98304:A:B:C',
            ]

            for valu in badvectors:
                with self.raises(s_exc.BadTypeValu):
                    await t.norm(valu)

    async def test_forms_crypto_simple(self):
        async with self.getTestCore() as core:  # type: s_cortex.Cortex

            nodes = await core.nodes('[crypto:hash:md5=$valu]', opts={'vars': {'valu': TEST_MD5.upper()}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('crypto:hash:md5', TEST_MD5))
            self.true(nodes[0].form.implements('meta:usable'))
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[crypto:hash:md5=$valu]', opts={'vars': {'valu': TEST_SHA1}})

            nodes = await core.nodes('[crypto:hash:sha1=$valu]', opts={'vars': {'valu': TEST_SHA1.upper()}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('crypto:hash:sha1', TEST_SHA1))
            self.true(nodes[0].form.implements('meta:usable'))
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[crypto:hash:sha1=$valu]', opts={'vars': {'valu': TEST_SHA256}})

            nodes = await core.nodes('[crypto:hash:sha256=$valu]', opts={'vars': {'valu': TEST_SHA256.upper()}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('crypto:hash:sha256', TEST_SHA256))
            self.true(nodes[0].form.implements('meta:usable'))
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[crypto:hash:sha256=$valu]', opts={'vars': {'valu': TEST_SHA384}})

            nodes = await core.nodes('[crypto:hash:sha384=$valu]', opts={'vars': {'valu': TEST_SHA384.upper()}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('crypto:hash:sha384', TEST_SHA384))
            self.true(nodes[0].form.implements('meta:usable'))
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[crypto:hash:sha384=$valu]', opts={'vars': {'valu': TEST_SHA512}})

            nodes = await core.nodes('[crypto:hash:sha512=$valu]', opts={'vars': {'valu': TEST_SHA512.upper()}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('crypto:hash:sha512', TEST_SHA512))
            self.true(nodes[0].form.implements('meta:usable'))
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[crypto:hash:sha512=$valu]', opts={'vars': {'valu': TEST_MD5}})

            lmhash = 'aad3b435b51404eeaad3b435b51404ee'
            nodes = await core.nodes('[crypto:hash:lm=$valu]', opts={'vars': {'valu': lmhash.upper()}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('crypto:hash:lm', lmhash))
            self.true(nodes[0].form.implements('crypto:hash'))
            self.false(nodes[0].form.implements('meta:usable'))
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[crypto:hash:lm=$valu]', opts={'vars': {'valu': TEST_SHA1}})

            ntlmhash = '31d6cfe0d16ae931b73c59d7e0c089c0'
            nodes = await core.nodes('[crypto:hash:ntlm=$valu]', opts={'vars': {'valu': ntlmhash.upper()}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('crypto:hash:ntlm', ntlmhash))
            self.true(nodes[0].form.implements('crypto:hash'))
            self.false(nodes[0].form.implements('meta:usable'))
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[crypto:hash:ntlm=$valu]', opts={'vars': {'valu': 'zz' * 16}})

            nodes = await core.nodes('''
                [ crypto:salthash=*
                    :hash={[ crypto:hash:ntlm=$valu ]}
                    :value={[ auth:passwd="" ]}
                ]
            ''', opts={'vars': {'valu': ntlmhash}})
            self.len(1, nodes)
            self.propeq(nodes[0], 'hash', ntlmhash)
            self.len(1, await core.nodes('crypto:salthash :hash -> crypto:hash:ntlm'))

            ssdeep_hash = '98304:PYZdVAWWlLuKn4messQdqSqkxbpYlXLL:iglLlsHSfxVYVL'
            nodes = await core.nodes('[(crypto:hash:ssdeep=$valu)]', opts={'vars': {'valu': ssdeep_hash}})
            self.len(1, nodes)
            self.eq(nodes[0].ndef, ('crypto:hash:ssdeep', ssdeep_hash))
            self.false(nodes[0].form.implements('meta:usable'))
            with self.raises(s_exc.BadTypeValu):
                await core.nodes('[(crypto:hash:ssdeep=$valu)]', opts={'vars': {'valu': 'notanssdeep'}})

    async def test_model_x509(self):

        async with self.getTestCore() as core:

            cols = {
                'crypto:x509:cert': ['sha1', 'issuer', 'subject', 'validity:notbefore', 'validity:notafter'],
                'crypto:x509:signedfile': ['cert::sha1', 'cert::subject', 'file::sha256'],
            }
            for form, names in cols.items():
                display = core.model.type(form).info.get('display')
                self.eq(names, [col['opts']['name'] for col in display['columns']])

            crl = s_common.guid()
            cert = s_common.guid()
            icert = s_common.guid()
            fileguid = s_common.guid()

            nodes = await core.nodes('''
                [ crypto:x509:cert=$icert
                    :subject="CN=issuer.link"
                    :issuer:cert=$icert as crypto:x509:cert
                    :selfsigned=true
                    :seen=(2022, 2023)
                ]
            ''', opts={'vars': {'icert': icert}})
            self.eq(nodes[0].ndef, ('crypto:x509:cert', icert))
            self.propeq(nodes[0], 'subject', "CN=issuer.link")
            self.propeq(nodes[0], 'issuer:cert', icert)
            self.propeq(nodes[0], 'selfsigned', True)
            self.eq('2022-01-01T00:00:00Z - 2023-01-01T00:00:00Z', nodes[0].repr('seen'))

            nodes = await core.nodes('''
                [ crypto:x509:cert=$cert

                    :subject="CN=vertex.link"
                    :subject:rdns=((CN, "vertex.link"), (O, "Vertex  Project"))
                    :issuer="DN FOO THING"
                    :issuer:rdns=((CN, "Some  CA"), (cn, "Some  CA"))
                    :issuer:cert=$icert as crypto:x509:cert

                    :serial=0000000000000000000000000000000000003039
                    :version=v3

                    :validity:notafter=2019
                    :validity:notbefore=2015

                    :md5=$md5
                    :sha1=$sha1
                    :sha256=$sha256

                    :algo=1.2.840.113549.1.1.11
                    :signature=ff00ff00

                    :ext:sans=((dns, vertex.link), (dns, "*.vertex.link"))
                    :ext:crls = ((dns, http://vertex.link/crls),)
                    :crl:urls = ("http://vertex.link/crls",)

                    :identities:urls=(http://woot.com/1, http://woot.com/2)
                    :identities:fqdns=(vertex.link, woot.com)
                    :identities:ips=(1.2.3.4, 5.5.5.5, ff::11, ff::aa)
                    :identities:emails=(visi@vertex.link, v@vtx.lk)
                ]
            ''', opts={'vars': {'icert': icert, 'cert': cert, 'md5': TEST_MD5, 'sha1': TEST_SHA1, 'sha256': TEST_SHA256}})

            self.eq(nodes[0].ndef, ('crypto:x509:cert', cert))
            self.propeq(nodes[0], 'subject', "CN=vertex.link")
            self.propeq(nodes[0], 'issuer', "DN FOO THING")
            self.propeq(nodes[0], 'issuer:cert', icert)
            self.propeq(nodes[0], 'serial', "0000000000000000000000000000000000003039")
            self.propeq(nodes[0], 'version', 2)

            self.propeq(nodes[0], 'validity:notafter', 1546300800000000)
            self.propeq(nodes[0], 'validity:notbefore', 1420070400000000)

            self.propeq(nodes[0], 'md5', TEST_MD5)
            self.propeq(nodes[0], 'sha1', TEST_SHA1)
            self.propeq(nodes[0], 'sha256', TEST_SHA256)

            self.propeq(nodes[0], 'algo', '1.2.840.113549.1.1.11')
            self.propeq(nodes[0], 'signature', 'ff00ff00')
            self.propeq(nodes[0], 'ext:crls', (('dns', 'http://vertex.link/crls'),))
            self.propeq(nodes[0], 'crl:urls', ('http://vertex.link/crls',))
            self.propeq(nodes[0], 'ext:sans', (('dns', '*.vertex.link'), ('dns', 'vertex.link')))

            # attr is case-folded (str:upper), value is case-preserving (title); the array is sorted and uniqued.
            self.propeq(nodes[0], 'subject:rdns', (('CN', 'vertex.link'), ('O', 'Vertex Project')))
            self.propeq(nodes[0], 'issuer:rdns', (('CN', 'Some CA'),))

            self.len(1, await core.nodes('crypto:x509:cert:subject:rdns*[=(CN, vertex.link)]'))
            self.len(1, await core.nodes('crypto:x509:cert:issuer:rdns*[=(cn, "Some CA")]'))

            # the = separator allows the string form name=value (name is still case-folded).
            self.len(1, await core.nodes('crypto:x509:cert:subject:rdns*[="cn=vertex.link"]'))
            self.len(1, await core.nodes('crypto:x509:cert:issuer:rdns*[="CN=Some CA"]'))

            # crypto:x509:rdn is a form: the array auto-creates the part nodes with name/value props.
            rdns = await core.nodes('crypto:x509:rdn=(O, "Vertex Project")')
            self.len(1, rdns)
            self.eq(rdns[0].ndef, ('crypto:x509:rdn', (('str:upper', 'O'), ('title', 'Vertex Project'))))
            self.propeq(rdns[0], 'name', 'O')
            self.propeq(rdns[0], 'value', 'Vertex Project')
            # the title comp field folds case for identity/index
            self.len(1, await core.nodes('crypto:x509:rdn=(O, "vertex project")'))
            self.eq((await core.nodes('crypto:x509:rdn=(O, "vertex project")'))[0].nid, rdns[0].nid)
            self.len(1, await core.nodes('crypto:x509:rdn:name=cn +:value=vertex.link'))
            self.propeq(nodes[0], 'identities:urls', ('http://woot.com/1', 'http://woot.com/2'))
            self.propeq(nodes[0], 'identities:fqdns', ('vertex.link', 'woot.com'))

            ip3 = (6, 0xff0000000000000000000000000011)
            ip4 = (6, 0xff00000000000000000000000000aa)
            self.propeq(nodes[0], 'identities:ips', ((4, 0x01020304), (4, 0x05050505), ip3, ip4))

            # :subject and :issuer are title types: case-preserving storage with
            # onespace/strip normalization and case-insensitive lift.
            tcert = s_common.guid()
            nodes = await core.nodes('''
                [ crypto:x509:cert=$cert
                    :subject="  CN=Mixed   Case  "
                    :issuer="O=Vertex  Project, CN=CA"
                ]
            ''', opts={'vars': {'cert': tcert}})
            self.len(1, nodes)
            self.propeq(nodes[0], 'subject', 'CN=Mixed Case')
            self.propeq(nodes[0], 'issuer', 'O=Vertex Project, CN=CA')

            self.len(1, await core.nodes('crypto:x509:cert:subject="cn=mixed case"'))
            self.len(1, await core.nodes('crypto:x509:cert:issuer="o=vertex project, cn=ca"'))

            nodes = await core.nodes('[ crypto:x509:cert=* :serial=(1234) ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'serial', '00000000000000000000000000000000000004d2')

            nodes = await core.nodes('[ crypto:x509:cert=* :serial=(-1234) ]')
            self.len(1, nodes)
            self.propeq(nodes[0], 'serial', 'fffffffffffffffffffffffffffffffffffffb2e')

            for form in ('crypto:key:rsa', 'crypto:key:dsa', 'crypto:key:ecdsa'):
                kiden = s_common.guid()
                opts = {'vars': {'cert': tcert, 'kiden': kiden, 'form': form}}
                nodes = await core.nodes('crypto:x509:cert=$cert [ :key={[ *$form=$kiden ]} ]', opts=opts)
                self.len(1, nodes)
                self.propeq(nodes[0], 'key', kiden, type=form)
                self.len(1, await core.nodes('crypto:x509:cert=$cert :key -> $form', opts=opts))

            with self.raises(s_exc.BadTypeValu):
                await core.nodes('crypto:x509:cert=$cert [ :key={[ crypto:key:secret=* ]} ]', opts={'vars': {'cert': tcert}})

            nodes = await core.nodes('''
                [
                    crypto:x509:crl=$crl
                        :url=http://vertex.link/crls
                        :file=* as file:bytes
                ]
            ''', opts={'vars': {'crl': crl}})

            self.eq(nodes[0].ndef, ('crypto:x509:crl', crl))
            self.nn(nodes[0].get('file'))
            self.propeq(nodes[0], 'url', 'http://vertex.link/crls')

            opts = {'vars': {'cert': cert, 'file': fileguid}}
            # guid-form comp fields must be supplied as node references.
            nodes = await core.nodes('[ crypto:x509:signedfile = ({[crypto:x509:cert=$cert]}, {[file:bytes=$file]}) ]', opts=opts)

            self.eq(nodes[0].ndef, ('crypto:x509:signedfile', (('crypto:x509:cert', cert), ('file:bytes', fileguid))))
            self.propeq(nodes[0], 'cert', cert)
            self.nn(nodes[0].get('file'), fileguid)

            opts = {'vars': {'cert': cert, 'crl': crl}}
            nodes = await core.nodes('[ crypto:x509:revoked = ({[crypto:x509:crl=$crl]}, {[crypto:x509:cert=$cert]}) ]', opts=opts)

            self.eq(nodes[0].ndef, ('crypto:x509:revoked', (('crypto:x509:crl', crl), ('crypto:x509:cert', cert))))
            self.propeq(nodes[0], 'crl', crl)
            self.nn(nodes[0].get('cert'), cert)

            # odd-length serials
            serials = [
                '1' * 7,
                '2' * 9,
                '3' * 15,
                '4' * 17,
                '5' * 31,
                '6' * 33,
                '7' * 39,
            ]

            for serial in serials:
                msgs = await core.stormlist(f'[crypto:x509:cert=* :serial={serial}]')
                self.stormHasNoErr(msgs)

    async def test_crypto_salthash(self):

        async with self.getTestCore() as core:

            opts = {'vars': {'md5': TEST_MD5}}
            nodes = await core.nodes('''
                [ crypto:salthash=*
                    :salt=4141
                    :hash={[ crypto:hash:md5=$md5 ]}
                    :value={[ auth:passwd=woot ]}
                ]
            ''', opts=opts)

            self.len(1, nodes)
            self.propeq(nodes[0], 'salt', '4141')
            self.propeq(nodes[0], 'hash', '098f6bcd4621d373cade4e832627b4f6', type='crypto:hash:md5')
            self.propeq(nodes[0], 'value', 'woot', type='auth:passwd')

            self.len(1, await core.nodes('crypto:salthash -> auth:passwd'))
            self.len(1, await core.nodes('crypto:salthash -> crypto:hash:md5'))
