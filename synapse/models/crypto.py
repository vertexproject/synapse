ex_md5 = 'd41d8cd98f00b204e9800998ecf8427e'
ex_sha1 = 'da39a3ee5e6b4b0d3255bfef95601890afd80709'
ex_sha256 = 'ad9f4fe922b61e674a09530831759843b1880381de686a43460a76864ca0340c'
ex_sha384 = 'd425f1394e418ce01ed1579069a8bfaa1da8f32cf823982113ccbef531fa36bda9987f389c5af05b5e28035242efab6c'
ex_sha512 = 'ca74fe2ff2d03b29339ad7d08ba21d192077fece1715291c7b43c20c9136cd132788239189f3441a87eb23ce2660aa243f334295902c904b5520f6e80ab91f11'

x509vers = (
    (0, 'v1'),
    (2, 'v3'),
)

modeldefs = (
    {
        'types': (

            ('crypto:currency:chain', ('guid', {}), {
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'symbol'}},
                        {'type': 'prop', 'opts': {'name': 'id'}},
                    ),
                },
                'props': (
                    ('id', ('base:id', {}), {
                        'ex': 'eip155:8453',
                        'doc': 'An ID for the chain.'}),

                    ('name', ('base:name', {}), {
                        'ex': 'ethereum',
                        'doc': 'The name of the chain.'}),

                    ('symbol', ('econ:currency', {}), {
                        'ex': 'eth',
                        'doc': 'The symbol associated with the native currency of the chain.'}),
                ),
                'doc': 'A crypto currency chain.'}),

            ('crypto:currency:transaction', ('guid', {}), {
                'props': (
                    ('hash', ('hex', {}), {
                        'doc': 'The unique transaction hash for the transaction.'}),
                    ('desc', ('text', {}), {
                        'doc': 'An analyst specified description of the transaction.'}),
                    ('block', ('crypto:currency:block', {}), {
                        'doc': 'The block which records the transaction.'}),
                    ('block:chain', ('crypto:currency:chain', {}), {
                        'doc': 'The chain where the transaction is recorded.'}),
                    ('success', ('bool', {}), {
                        'doc': 'Set to true if the transaction was successfully executed and recorded.'}),
                    ('status:code', ('int', {}), {
                        'doc': 'A coin specific status code which may represent an error reason.'}),
                    ('status:message', ('text', {}), {
                        'doc': 'A coin specific status message which may contain an error reason.'}),

                    ('to', ('crypto:currency:address', {}), {
                        'doc': 'The destination address of the transaction.'}),
                    ('from', ('crypto:currency:address', {}), {
                        'doc': 'The source address of the transaction.'}),
                    ('fee', ('econ:price', {}), {
                        'doc': 'The total fee paid to execute the transaction.'}),
                    ('fee:limit', ('econ:price', {}), {
                        'doc': 'The maximum fee allowed to execute the transaction.'}),
                    ('fee:asked', ('econ:price', {}), {
                        'doc': 'The fee requested to execute the transaction.'}),
                    ('value', ('econ:price', {}), {
                        'doc': 'The total value of the transaction.'}),
                    ('time', ('time', {}), {
                        'doc': 'The time this transaction was initiated.'}),

                    ('contract:input', ('file:bytes', {}), {
                        'doc': 'Input value to a smart contract call.'}),
                    ('contract:output', ('file:bytes', {}), {
                        'doc': 'Output value of a smart contract call.'}),
                    # TODO break out args/retvals and maybe make humon repr?
                ),
                'doc': 'An individual crypto currency transaction recorded on the blockchain.'}),

            ('crypto:currency:bridge:swap', ('guid', {}), {
                'props': (

                    ('name', ('base:name', {}), {
                        'doc': 'The name of the bridge protocol which executed the swap.'}),

                    ('matched', ('bool', {}), {
                        'doc': 'Set to true if the two transactions were matched together by an external observer.'}),

                    ('source:transaction', ('crypto:currency:transaction', {}), {
                        'doc': 'The transaction which sent the bridged value.'}),

                    ('source:address', ('crypto:currency:address', {}), {
                        'doc': 'The address which sent the bridged value.'}),

                    ('source:contract', ('crypto:smart:contract', {}), {
                        'doc': 'The contract which defines the sent tokens. This is not set if the sent value was a native currency.'}),

                    ('source:amount', ('hugenum', {}), {
                        'doc': 'The amount of tokens or currency sent.'}),

                    ('target:transaction', ('crypto:currency:transaction', {}), {
                        'doc': 'The transaction which received the bridged value.'}),

                    ('target:address', ('crypto:currency:address', {}), {
                        'doc': 'The address which received the bridged value.'}),

                    ('target:contract', ('crypto:smart:contract', {}), {
                        'doc': 'The contract which defines the received tokens. This is not set if the received value was a native currency.'}),

                    ('target:amount', ('hugenum', {}), {
                        'doc': 'The amount of tokens or currency received.'}),
                ),
                'doc': 'A cross-chain swap which bridges value between two transactions on different chains.'}),

            ('crypto:currency:block', ('comp', {'fields': (
                                                    ('chain', 'crypto:currency:chain'),
                                                    ('offset', 'int'),
                                               ), 'sepr': '/'}), {
                'props': (

                    ('chain', ('crypto:currency:chain', {}), {
                        'computed': True,
                        'doc': 'The chain where the block is recorded.'}),

                    ('offset', ('int', {}), {
                        'computed': True,
                        'doc': 'The index of this block.'}),

                    ('hash', ('hex', {}), {
                        'doc': 'The unique hash for the block.'}),

                    ('minedby', ('crypto:currency:address', {}), {
                        'doc': 'The address which mined the block.'}),

                    ('time', ('time', {}), {
                        'doc': 'Time timestamp embedded in the block by the miner.'}),
                ),
                'doc': 'An individual crypto currency block record on the blockchain.'}),

            ('crypto:smart:contract', ('guid', {}), {
                'props': (
                    ('transaction', ('crypto:currency:transaction', {}), {
                        'doc': 'The transaction which created the contract.'}),
                    ('address', ('crypto:currency:address', {}), {
                        'doc': 'The address of the contract.'}),
                    ('bytecode', ('file:bytes', {}), {
                        'doc': 'The bytecode which implements the contract.'}),
                    ('token:name', ('base:name', {}), {
                        'doc': 'The ERC-20 token name.'}),
                    ('token:symbol', ('econ:currency', {}), {
                        'doc': 'The ERC-20 token symbol.'}),
                    ('token:totalsupply', ('hugenum', {}), {
                        'doc': 'The ERC-20 totalSupply value.'}),
                    # TODO methods, ABI conventions, source/disassembly
                ),
                'doc': 'A smart contract.'}),

            ('crypto:smart:effect:transfertoken', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (

                    ('token', ('crypto:smart:token', {}), {
                        'doc': 'The non-fungible token that was transferred.'}),

                    ('from', ('crypto:currency:address', {}), {
                        'doc': 'The address the NFT was transferred from.'}),

                    ('to', ('crypto:currency:address', {}), {
                        'doc': 'The address the NFT was transferred to.'}),
                ),
                'doc': 'A smart contract effect which transfers ownership of a non-fungible token.'}),

            ('crypto:smart:effect:transfertokens', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (

                    ('contract', ('crypto:smart:contract', {}), {
                        'doc': 'The contract which defines the tokens.'}),

                    ('from', ('crypto:currency:address', {}), {
                        'doc': 'The address the tokens were transferred from.'}),

                    ('to', ('crypto:currency:address', {}), {
                        'doc': 'The address the tokens were transferred to.'}),

                    ('amount', ('hugenum', {}), {
                        'doc': 'The number of tokens transferred.'}),
                ),
                'doc': 'A smart contract effect which transfers fungible tokens.'}),

            ('crypto:smart:effect:edittokensupply', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (

                    ('contract', ('crypto:smart:contract', {}), {
                        'doc': 'The contract which defines the tokens.'}),

                    ('amount', ('hugenum', {}), {
                        'doc': 'The number of tokens added or removed if negative.'}),

                    ('totalsupply', ('hugenum', {}), {
                        'doc': 'The total supply of tokens after this modification.'}),
                ),
                'doc': 'A smart contract effect which increases or decreases the supply of a fungible token.'}),

            ('crypto:smart:effect:minttoken', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (
                    ('token', ('crypto:smart:token', {}), {
                        'doc': 'The non-fungible token that was created.'}),
                ),
                'doc': 'A smart contract effect which creates a new non-fungible token.'}),

            ('crypto:smart:effect:burntoken', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (
                    ('token', ('crypto:smart:token', {}), {
                        'doc': 'The non-fungible token that was destroyed.'}),
                ),
                'doc': 'A smart contract effect which destroys a non-fungible token.'}),

            ('crypto:smart:effect:proxytoken', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (

                    ('owner', ('crypto:currency:address', {}), {
                        'doc': 'The address granting proxy authority to manipulate non-fungible tokens.'}),

                    ('proxy', ('crypto:currency:address', {}), {
                        'doc': 'The address granted proxy authority to manipulate non-fungible tokens.'}),

                    ('token', ('crypto:smart:token', {}), {
                        'doc': 'The specific token being granted access to.'}),
                ),
                'doc': 'A smart contract effect which grants a non-owner address the ability to manipulate a specific non-fungible token.'}),

            ('crypto:smart:effect:proxytokenall', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (

                    ('contract', ('crypto:smart:contract', {}), {
                        'doc': 'The contract which defines the tokens.'}),

                    ('owner', ('crypto:currency:address', {}), {
                        'doc': 'The address granting/denying proxy authority to manipulate all non-fungible tokens of the owner.'}),

                    ('proxy', ('crypto:currency:address', {}), {
                        'doc': 'The address granted/denied proxy authority to manipulate all non-fungible tokens of the owner.'}),

                    ('approval', ('bool', {}), {
                        'doc': 'The approval status.'}),
                ),
                'doc': 'A smart contract effect which grants a non-owner address the ability to manipulate all non-fungible tokens of the owner.'}),

            ('crypto:smart:effect:proxytokens', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (

                    ('contract', ('crypto:smart:contract', {}), {
                        'doc': 'The contract which defines the tokens.'}),

                    ('owner', ('crypto:currency:address', {}), {
                        'doc': 'The address granting proxy authority to manipulate fungible tokens.'}),

                    ('proxy', ('crypto:currency:address', {}), {
                        'doc': 'The address granted proxy authority to manipulate fungible tokens.'}),

                    ('amount', ('hugenum', {}), {
                        'doc': 'The amount of tokens the proxy is allowed to manipulate.'}),
                ),
                'doc': 'A smart contract effect which grants a non-owner address the ability to manipulate fungible tokens.'}),

            ('crypto:smart:effect:freeze', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (

                    ('contract', ('crypto:smart:contract', {}), {
                        'doc': 'The contract which enforces the freeze.'}),

                    ('address', ('crypto:currency:address', {}), {
                        'doc': 'The address which was frozen or unfrozen.'}),

                    ('frozen', ('bool', {}), {
                        'doc': 'Set to true if the address was frozen or false if it was unfrozen.'}),
                ),
                'doc': 'A smart contract effect which freezes or unfreezes an address on an issuer blocklist.'}),

            ('crypto:smart:effect:seize', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (

                    ('contract', ('crypto:smart:contract', {}), {
                        'doc': 'The contract which defines the tokens.'}),

                    ('address', ('crypto:currency:address', {}), {
                        'doc': 'The address whose tokens were destroyed.'}),

                    ('amount', ('hugenum', {}), {
                        'doc': 'The amount of tokens destroyed.'}),
                ),
                'doc': 'A smart contract effect which destroys the tokens held by an address.'}),

            ('crypto:smart:effect:swaptokens', ('guid', {}), {
                'interfaces': (
                    ('crypto:smart:effect', {}),
                ),
                'props': (

                    ('contract', ('crypto:smart:contract', {}), {
                        'doc': 'The pool or router contract which executed the swap.'}),

                    ('address', ('crypto:currency:address', {}), {
                        'doc': 'The address which swapped the tokens.'}),

                    ('sent:contract', ('crypto:smart:contract', {}), {
                        'doc': 'The contract which defines the sent tokens. This is not set if the sent value was a native currency.'}),

                    ('sent:amount', ('hugenum', {}), {
                        'doc': 'The amount of tokens or currency sent by the address.'}),

                    ('received:contract', ('crypto:smart:contract', {}), {
                        'doc': 'The contract which defines the received tokens. This is not set if the received value was a native currency.'}),

                    ('received:amount', ('hugenum', {}), {
                        'doc': 'The amount of tokens or currency received by the address.'}),
                ),
                'doc': 'A smart contract effect which swaps one token or currency for another.'}),

            # TODO crypto:smart:effect:call - call another smart contract
            # TODO crypto:smart:effect:giveproxy - grant your proxy for a token based vote
            ('crypto:payment:input', ('guid', {}), {
                'props': (
                    ('index', ('int', {}), {
                        'doc': 'The index of this input in the array of inputs for the transaction.'}),
                    ('transaction', ('crypto:currency:transaction', {}), {
                        'doc': 'The transaction the payment was input to.'}),
                    ('address', ('crypto:currency:address', {}), {
                        'doc': 'The address which paid into the transaction.'}),
                    ('value', ('econ:price', {}), {
                        'doc': 'The value of the currency paid into the transaction.'}),
                ),
                'doc': 'A payment made into a transaction.'}),

            ('crypto:payment:output', ('guid', {}), {
                'props': (
                    ('index', ('int', {}), {
                        'doc': 'The index of this output in the array of outputs for the transaction.'}),
                    ('transaction', ('crypto:currency:transaction', {}), {
                        'doc': 'The transaction the payment was output from.'}),
                    ('address', ('crypto:currency:address', {}), {
                        'doc': 'The address which received payment from the transaction.'}),
                    ('value', ('econ:price', {}), {
                        'doc': 'The value of the currency received from the transaction.'}),
                ),
                'doc': 'A payment received from a transaction.'}),

            ('crypto:payment:fee', ('guid', {}), {
                'props': (
                    ('transaction', ('crypto:currency:transaction', {}), {
                        'doc': 'The transaction the fee was paid for.'}),
                    ('address', ('crypto:currency:address', {}), {
                        'doc': 'The address which paid the fee.'}),
                    ('value', ('econ:price', {}), {
                        'doc': 'The value of the fee paid to execute the transaction.'}),
                ),
                'doc': 'A fee paid to execute a transaction.'}),

            ('crypto:smart:token', ('comp', {'fields': (('contract', 'crypto:smart:contract'), ('tokenid', 'hugenum'))}), {
                'props': (

                    ('contract', ('crypto:smart:contract', {}), {
                        'computed': True,
                        'doc': 'The smart contract which defines and manages the token.'}),

                    ('tokenid', ('hugenum', {}), {
                        'computed': True,
                        'doc': 'The token ID.'}),

                    ('owner', ('crypto:currency:address', {}), {
                        'doc': 'The address which currently owns the token.'}),

                    ('nft:url', ('inet:url', {}), {
                        'doc': 'The URL which hosts the NFT metadata.'}),

                    ('nft:meta', ('data', {}), {
                        'doc': 'The raw NFT metadata.'}),

                    ('nft:meta:name', ('base:name', {}), {
                        'doc': 'The name field from the NFT metadata.'}),

                    ('nft:meta:description', ('text', {}), {
                        'doc': 'The description field from the NFT metadata.'}),

                    ('nft:meta:image', ('inet:url', {}), {
                        'doc': 'The image URL from the NFT metadata.'}),
                ),
                'doc': 'A token managed by a smart contract.'}),

            ('crypto:currency:address', ('comp', {'fields': (('chain', 'crypto:currency:chain'), ('iden', 'str')), 'sepr': '/'}), {

                'template': {'title': 'crypto currency address'},
                'interfaces': (
                    ('econ:pay:instrument', {}),
                    ('meta:observable', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'chain::symbol'}},
                        {'type': 'prop', 'opts': {'name': 'iden'}},
                    ),
                },
                'props': (

                    ('chain', ('crypto:currency:chain', {}), {
                        'computed': True,
                        'doc': 'The chain where the address is defined.'}),

                    ('iden', ('str', {}), {
                        'computed': True,
                        'doc': 'The chain specific address identifier.'}),

                    ('seed', ('crypto:key', {}), {
                        'doc': 'The cryptographic key and or password used to generate the address.'}),

                    ('desc', ('text', {}), {
                        'doc': 'A free-form description of the address.'}),

                    ('contact', ('entity:contactable', {}), {
                        'doc': 'The primary contact information associated with the crypto currency address.'}),
                ),
                'doc': 'An individual crypto currency address.'}),

            ('crypto:currency:client', ('comp', {'fields': (
                                                    ('inetaddr', 'inet:client'),
                                                    ('coinaddr', 'crypto:currency:address')
                                                )}), {
                'template': {'title': 'crypto currency address and Internet client'},
                'interfaces': (
                    ('meta:observable', {}),
                ),
                'ex': '(1.2.3.4, (({"$as": "crypto:currency:chain", "symbol": "btc", "id": "bip122:000000000019d6689c085ae165831e93"}), 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2))',
                'props': (

                    ('inetaddr', ('inet:client', {}), {
                        'doc': 'The Internet client address observed using the crypto currency address.', 'computed': True, }),

                    ('coinaddr', ('crypto:currency:address', {}), {
                        'doc': 'The crypto currency address observed in use by the Internet client.', 'computed': True, }),
                ),
                'doc': 'A fused node representing a crypto currency address used by an Internet client.'}),

            ('crypto:hash:md5', ('hex', {'size': 32}), {
                'ex': ex_md5,
                'template': {'title': 'MD5'},
                'interfaces': (
                    ('crypto:hash', {}),
                    ('meta:usable', {}),
                    ('meta:observable', {}),
                ),
                'props': (),
                'doc': 'A hex encoded MD5 hash.'}),

            ('crypto:hash:sha1', ('hex', {'size': 40}), {
                'ex': ex_sha1,
                'template': {'title': 'SHA1'},
                'interfaces': (
                    ('crypto:hash', {}),
                    ('meta:usable', {}),
                    ('meta:observable', {}),
                ),
                'props': (),
                'doc': 'A hex encoded SHA1 hash.'}),

            ('crypto:hash:sha256', ('hex', {'size': 64}), {
                'ex': ex_sha256,
                'template': {'title': 'SHA256'},
                'interfaces': (
                    ('crypto:hash', {}),
                    ('meta:usable', {}),
                    ('meta:observable', {}),
                ),
                'props': (),
                'doc': 'A hex encoded SHA256 hash.'}),

            ('crypto:hash:sha384', ('hex', {'size': 96}), {
                'ex': ex_sha384,
                'template': {'title': 'SHA384'},
                'interfaces': (
                    ('crypto:hash', {}),
                    ('meta:usable', {}),
                    ('meta:observable', {}),
                ),
                'props': (),
                'doc': 'A hex encoded SHA384 hash.'}),

            ('crypto:hash:sha512', ('hex', {'size': 128}), {
                'ex': ex_sha512,
                'template': {'title': 'SHA512'},
                'interfaces': (
                    ('crypto:hash', {}),
                    ('meta:usable', {}),
                    ('meta:observable', {}),
                ),
                'props': (),
                'doc': 'A hex encoded SHA512 hash.'}),

            ('crypto:hash:lm', ('hex', {'size': 32}), {
                'ex': 'aad3b435b51404eeaad3b435b51404ee',
                'template': {'title': 'LM hash'},
                'interfaces': (
                    ('crypto:hash', {}),
                    ('meta:observable', {}),
                ),
                'props': (),
                'doc': 'A hex encoded Microsoft LAN Manager (LM) password hash.'}),

            ('crypto:hash:ntlm', ('hex', {'size': 32}), {
                'ex': '31d6cfe0d16ae931b73c59d7e0c089c0',
                'template': {'title': 'NTLM hash'},
                'interfaces': (
                    ('crypto:hash', {}),
                    ('meta:observable', {}),
                ),
                'props': (),
                'doc': 'A hex encoded Microsoft NT LAN Manager (NTLM) password hash.'}),

            ('crypto:hash:ssdeep', ('str', {'strip': True,
                                            'regex': r'^([3-9]|[1-9]\d+):[A-Za-z0-9+/]{0,64}:[A-Za-z0-9+/]{0,64}$'}), {
                'ex': '98304:PYZdVAWWlLuKn4messQdqSqkxbpYlXLL:iglLlsHSfxVYVL',
                'template': {'title': 'ssdeep'},
                'interfaces': (
                    ('crypto:hash', {}),
                    ('meta:observable', {}),
                ),
                'props': (),
                'doc': 'A fuzzy hash of a file in ssdeep format.',
            }),

            ('crypto:salthash', ('guid', {}), {
                'template': {'title': 'salted hash'},
                'interfaces': (
                    ('auth:credential', {}),
                    ('meta:observable', {}),
                ),
                'props': (

                    ('salt', ('hex', {}), {
                        'doc': 'The salt value encoded as a hexadecimal string.'}),

                    ('hash', ('crypto:hash', {}), {
                        'doc': 'The hash value.'}),

                    ('value', ('crypto:hashable', {}), {
                        'doc': 'The value that was used to compute the salted hash.'}),
                ),
                'doc': 'A salted hash computed for a value.'}),

            ('crypto:key:base', ('guid', {}), {
                'template': {'title': 'key'},
                'interfaces': (
                    ('crypto:key', {}),
                    ('meta:observable', {}),
                ),
                'props': (

                    ('public:hashes', ('crypto:hash', {}), {
                        'array': {},
                        'doc': 'An array of hashes for the public key.'}),

                    ('private:hashes', ('crypto:hash', {}), {
                        'array': {},
                        'doc': 'An array of hashes for the private key.'}),
                ),
                'doc': 'A generic cryptographic key.'}),

            # TODO DH / ECDH / ECDHE
            ('crypto:key:rsa', ('guid', {}), {
                'template': {'title': 'RSA key pair'},
                'interfaces': (
                    ('crypto:key', {}),
                    ('meta:observable', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'bits'}},
                        {'type': 'prop', 'opts': {'name': 'public:exponent'}},
                        {'type': 'prop', 'opts': {'name': 'public:modulus'}},
                    ),
                },
                'props': (

                    ('public:modulus', ('hex', {}), {
                        'doc': 'The public modulus of the RSA key.'}),

                    ('public:exponent', ('hex', {}), {
                        'doc': 'The public exponent of the RSA key.'}),

                    ('private:exponent', ('hex', {}), {
                        'doc': 'The private exponent of the RSA key.'}),

                    ('private:primes', ('crypto:key:rsa:prime', {}), {
                        'array': {},
                        'doc': 'The prime number and exponent combinations used to generate the RSA key.'}),

                    ('private:coefficient', ('hex', {}), {
                        'doc': 'The private coefficient of the RSA key.'}),

                    ('public:hashes', ('crypto:hash', {}), {
                        'array': {},
                        'doc': 'An array of hashes for the public key.'}),

                    ('private:hashes', ('crypto:hash', {}), {
                        'array': {},
                        'doc': 'An array of hashes for the private key.'}),
                ),
                'doc': 'An RSA public/private key pair.'}),

            ('crypto:key:rsa:prime', ('guid', {}), {
                'props': (

                    ('value', ('hex', {}), {
                        'doc': 'The hex encoded prime number.'}),

                    ('exponent', ('hex', {}), {
                        'doc': 'The hex encoded exponent.'}),
                ),
                'doc': 'A prime value and exponent used to generate an RSA key.'}),

            ('crypto:key:dsa', ('guid', {}), {
                'template': {'title': 'DSA key pair'},
                'interfaces': (
                    ('crypto:key', {}),
                    ('meta:observable', {}),
                ),
                'props': (

                    ('public', ('hex', {}), {
                        'doc': 'The HEX encoded public portion of the DSA key.'}),

                    ('public:p', ('hex', {}), {
                        'doc': 'The HEX encoded public modulus or "P" component of the DSA key.'}),

                    ('public:q', ('hex', {}), {
                        'doc': 'The HEX encoded subgroup order or "Q" component of the DSA key.'}),

                    ('public:g', ('hex', {}), {
                        'doc': 'The HEX encoded generator or "G" component of the DSA key.'}),

                    ('private', ('hex', {}), {
                        'doc': 'The HEX encoded private portion of the DSA key.'}),

                    ('public:hashes', ('crypto:hash', {}), {
                        'array': {},
                        'doc': 'An array of hashes for the public key.'}),

                    ('private:hashes', ('crypto:hash', {}), {
                        'array': {},
                        'doc': 'An array of hashes for the private key.'}),
                ),
                'doc': 'A DSA public/private key pair.'}),

            ('crypto:key:ecdsa', ('guid', {}), {
                'template': {'title': 'ECDSA key pair'},
                'interfaces': (
                    ('crypto:key', {}),
                    ('meta:observable', {}),
                ),
                'props': (
                    ('curve', ('base:name', {}), {
                        'doc': 'The curve standard in use.'}),

                    ('public', ('hex', {}), {
                        'doc': 'The HEX encoded public portion of the ECDSA key.'}),

                    ('public:p', ('hex', {}), {
                        'doc': 'The HEX encoded prime modulus or "p" component of the ECDSA key.'}),

                    ('public:a', ('hex', {}), {
                        'doc': 'The HEX encoded first coefficient or "a" component of the ECDSA key.'}),

                    ('public:b', ('hex', {}), {
                        'doc': 'The HEX encoded second coefficient or "b" component of the ECDSA key.'}),

                    ('public:gx', ('hex', {}), {
                        'doc': 'The HEX encoded x-coordinate of the generator or "Gx" component of the ECDSA key.'}),

                    ('public:gy', ('hex', {}), {
                        'doc': 'The HEX encoded y-coordinate of the generator or "Gy" component of the ECDSA key.'}),

                    ('public:n', ('hex', {}), {
                        'doc': 'The HEX encoded order of the generator or "n" component of the ECDSA key.'}),

                    ('public:h', ('hex', {}), {
                        'doc': 'The HEX encoded cofactor or "h" component of the ECDSA key.'}),

                    ('public:x', ('hex', {}), {
                        'doc': 'The HEX encoded x-coordinate of the public key point or "x" component of the ECDSA key.'}),

                    ('public:y', ('hex', {}), {
                        'doc': 'The HEX encoded y-coordinate of the public key point or "y" component of the ECDSA key.'}),

                    ('private', ('hex', {}), {
                        'doc': 'The HEX encoded private portion of the ECDSA key.'}),

                    ('public:hashes', ('crypto:hash', {}), {
                        'array': {},
                        'doc': 'An array of hashes for the public key.'}),

                    ('private:hashes', ('crypto:hash', {}), {
                        'array': {},
                        'doc': 'An array of hashes for the private key.'}),
                ),
                'doc': 'An ECDSA public/private key pair.'}),

            ('crypto:key:secret', ('guid', {}), {
                'template': {'title': 'secret key'},
                'interfaces': (
                    ('crypto:key', {}),
                    ('meta:observable', {}),
                ),
                'props': (

                    ('iv', ('hex', {}), {
                        'doc': 'The hex encoded initialization vector.'}),

                    ('mode', ('base:name', {}), {
                        'doc': 'The algorithm specific mode in use.'}),

                    ('value', ('hex', {}), {
                        'doc': 'The hex encoded secret key.'}),

                    ('seed:passwd', ('auth:passwd', {}), {
                        'doc': 'The seed password used to generate the key material.'}),

                    ('seed:algorithm', ('meta:algorithm', {}), {
                        'doc': 'The algorithm used to generate the key from the seed password.'})
                ),
                'doc': 'A secret key with an optional initialiation vector.'}),

            ('crypto:x509:cert', ('guid', {}), {
                'template': {'title': 'X.509 certificate'},
                'interfaces': (
                    ('meta:observable', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'sha1'}},
                        {'type': 'prop', 'opts': {'name': 'issuer'}},
                        {'type': 'prop', 'opts': {'name': 'subject'}},
                        {'type': 'prop', 'opts': {'name': 'validity:notbefore'}},
                        {'type': 'prop', 'opts': {'name': 'validity:notafter'}},
                    ),
                },
                'props': (

                    ('key', (
                            ('crypto:key:rsa', {}),
                            ('crypto:key:dsa', {}),
                            ('crypto:key:ecdsa', {})
                        ), {
                        'doc': 'The public key embedded in the certificate.'}),

                    ('file', ('file:bytes', {}), {
                        'doc': 'The file that the certificate metadata was parsed from.',
                    }),

                    ('subject', ('title', {}), {
                        'doc': 'The subject identifier, commonly in X.500/LDAP format, to which the certificate was issued.',
                    }),

                    ('subject:rdns', ('crypto:x509:rdn', {}), {
                        'array': {},
                        'doc': 'The decomposed RDN parts of the certificate subject Distinguished Name (DN).',
                    }),

                    ('issuer', ('title', {}), {
                        'doc': 'The Distinguished Name (DN) of the Certificate Authority (CA) which issued the certificate.',
                    }),

                    ('issuer:rdns', ('crypto:x509:rdn', {}), {
                        'array': {},
                        'doc': 'The decomposed RDN parts of the certificate issuer Distinguished Name (DN).',
                    }),

                    ('issuer:cert', ('crypto:x509:cert', {}), {
                        'doc': 'The certificate used by the issuer to sign this certificate.',
                    }),

                    ('serial', ('crypto:x509:serial', {}), {
                        'doc': 'The certificate serial number as a big endian hex value.',
                    }),

                    ('version', ('crypto:x509:version', {}), {
                        'doc': 'The version integer in the certificate. (ex. 2 == v3 ).',
                    }),

                    ('validity:notbefore', ('time', {}), {
                        'doc': 'The timestamp for the beginning of the certificate validity period.',
                    }),

                    ('validity:notafter', ('time', {}), {
                        'doc': 'The timestamp for the end of the certificate validity period.',
                    }),

                    ('md5', ('crypto:hash:md5', {}), {
                        'doc': 'The MD5 fingerprint for the certificate.',
                    }),

                    ('sha1', ('crypto:hash:sha1', {}), {
                        'doc': 'The SHA1 fingerprint for the certificate.',
                    }),

                    ('sha256', ('crypto:hash:sha256', {}), {
                        'doc': 'The SHA256 fingerprint for the certificate.',
                    }),

                    ('algo', ('iso:oid', {}), {
                        'doc': 'The X.509 signature algorithm OID.',
                    }),

                    ('signature', ('hex', {}), {
                        'doc': 'The hexadecimal representation of the digital signature.',
                    }),

                    ('ext:sans', ('crypto:x509:san', {}), {
                        'array': {},
                        'doc': 'The Subject Alternate Names (SANs) listed in the certificate.',
                    }),

                    ('ext:crls', ('crypto:x509:san', {}), {
                        'array': {},
                        'doc': 'A list of Subject Alternate Names (SANs) for Distribution Points.',
                    }),

                    ('identities:fqdns', ('inet:fqdn', {}), {
                        'array': {},
                        'doc': 'The fused list of FQDNs identified by the cert CN and SANs.',
                    }),

                    ('identities:emails', ('inet:email', {}), {
                        'array': {},
                        'doc': 'The fused list of email addresses identified by the cert CN and SANs.',
                    }),

                    ('identities:ips', ('inet:ip', {}), {
                        'array': {},
                        'doc': 'The fused list of IP addresses identified by the cert CN and SANs.'}),

                    ('identities:urls', ('inet:url', {}), {
                        'array': {},
                        'doc': 'The fused list of URLs identified by the cert CN and SANs.',
                    }),

                    ('crl:urls', ('inet:url', {}), {
                        'array': {},
                        'doc': 'The extracted URL values from the CRLs extension.',
                    }),

                    ('selfsigned', ('bool', {}), {
                        'doc': 'Set to true if the certificate is self-signed.',
                    }),

                ),
                'doc': 'A unique X.509 certificate.'}),

            ('crypto:x509:serial', ('hex', {'zeropad': 40}), {
                'doc': 'A certificate serial number as a big endian hex value.'}),

            ('crypto:x509:san', ('comp', {'fields': (('type', 'str'), ('value', 'str'))}), {
                'doc': 'An X.509 Subject Alternative Name (SAN).'}),

            ('crypto:x509:rdn', ('comp', {'fields': (('name', 'str:upper'), ('value', 'title')), 'sepr': '='}), {
                'props': (
                    ('name', ('str:upper', {}), {
                        'doc': 'The RDN attribute name.', 'computed': True}),
                    ('value', ('title', {}), {
                        'doc': 'The RDN attribute value.', 'computed': True}),
                ),
                'doc': 'An X.509 Relative Distinguished Name (RDN) attribute and value pair.'}),

            ('crypto:x509:crl', ('guid', {}), {
                'props': (
                    ('file', ('file:bytes', {}), {
                        'doc': 'The file containing the CRL.'}),
                    ('url', ('inet:url', {}), {
                        'doc': 'The URL where the CRL was published.'}),
                ),
                'doc': 'A unique X.509 Certificate Revocation List.'}),

            ('crypto:x509:revoked', ('comp', {'fields': (('crl', 'crypto:x509:crl'), ('cert', 'crypto:x509:cert'))}), {
                'props': (
                    ('crl', ('crypto:x509:crl', {}), {
                        'doc': 'The CRL which revoked the certificate.', 'computed': True, }),
                    ('cert', ('crypto:x509:cert', {}), {
                        'doc': 'The certificate revoked by the CRL.', 'computed': True, }),
                ),
                'doc': 'A revocation relationship between a CRL and an X.509 certificate.'}),

            ('crypto:x509:signedfile', ('comp', {'fields': (('cert', 'crypto:x509:cert'), ('file', 'file:bytes'))}), {
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'cert::sha1'}},
                        {'type': 'prop', 'opts': {'name': 'cert::subject'}},
                        {'type': 'prop', 'opts': {'name': 'file::sha256'}},
                    ),
                },
                'props': (
                    ('cert', ('crypto:x509:cert', {}), {
                        'doc': 'The certificate for the key which signed the file.', 'computed': True, }),
                    ('file', ('file:bytes', {}), {
                        'doc': 'The file which was signed by the certificates key.', 'computed': True, }),
                ),
                'doc': 'A digital signature relationship between an X.509 certificate and a file.'}),

            ('crypto:x509:version', ('int', {'enums': x509vers}), {
                'doc': 'An X.509 certificate version.'}),
        ),

        'interfaces': (

            ('crypto:key', {
                'props': (
                    ('bits', ('size', {}), {
                        'doc': 'The number of bits of key material.'}),

                    ('algorithm', ('meta:algorithm', {}), {
                        'doc': 'The algorithm which uses the key material.'}),
                ),
                'doc': 'An interface implemented by all cryptographic keys.'}),

            ('crypto:hash', {
                'doc': 'An interface implemented by all cryptographic hashes.'}),

            ('crypto:hashable', {
                'doc': 'An interface implemented by types which are frequently hashed.'}),

            ('crypto:smart:effect', {
                'doc': 'Properties common to the effects of a crypto smart contract transaction.',
                'props': (
                    ('index', ('int', {}), {
                        'doc': 'The order of the effect within the effects of one transaction.'}),
                    ('transaction', ('crypto:currency:transaction', {}), {
                        'doc': 'The transaction where the smart contract was called.'}),
                ),
            }),
        ),

        'edges': (
            (('crypto:key:secret', 'decrypts', 'file:bytes'), {
                'doc': 'The key is used to decrypt the file.'}),
        ),

    },
)
