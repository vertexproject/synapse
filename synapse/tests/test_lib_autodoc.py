import re
import copy
import textwrap


import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.cell as s_cell
import synapse.lib.parser as s_parser
import synapse.lib.autodoc as s_autodoc
import synapse.lib.schemas as s_schemas
import synapse.lib.stormtypes as s_stormtypes

import synapse.tests.files as s_t_files
import synapse.tests.utils as s_t_utils

class _FakeDocHelp:
    '''
    A minimal stand-in for autodoc.DocHelp, for tests that exercise a single
    processXMd() function directly with hand-built data rather than a live
    Cortex's full data model.
    '''
    def __init__(self, ctors=None, types=None, forms=None, formhelp=None, props=None):
        self.ctors = ctors or {}
        self.types = types or {}
        self.forms = forms or {}
        self.formhelp = formhelp or {}
        self.props = props or {}

def _stripTestPolyNames(text):
    # the test model has a prop and a type named poly, which are not the poly type itself
    return re.sub(r'`:poly`|test[:-]poly\b', '', text)

class _ExtendedDescConfCell(s_cell.Cell):
    confdefs = {
        'extra': {
            'type': 'string',
            'default': 'stuff',
            'description': 'An extra option.',
            'extended_description': 'This option has additional detail beyond the summary line.',
        },
    }

class _FakeTelepathApi:
    '''
    A fake API class.

    Used only to exercise docApiMd() against a hand-written Google-style
    docstring, mirroring the shape of a real CellApi subclass without the
    overhead of standing one up.
    '''

    async def has(self, sha256):
        '''
        Check if a file is present.

        Args:
            sha256 (bytes): The sha256 hash of the file in bytes.

        Returns:
            boolean: True if the file is present; false otherwise.
        '''
        return True

    async def get(self, sha256, *, offs=None):
        '''
        Get bytes of a file.

        Args:
            sha256 (bytes): The sha256 hash of the file in bytes.
            offs (int): The offset to start reading from.

        Yields:
            bytes: Chunks of the file bytes.

        Raises:
            synapse.exc.NoSuchFile: If the file does not exist.
        '''
        yield b''

    async def cancel(self, iden, timeout=None):
        '''
        Send a cancel request.

        Args:
            iden (str): The iden of the channel.
            timeout (int): Optional timeout in seconds.

        Returns:
            bool, str: Whether the cancel request was successfully sent and a message.
        '''
        return True, 'ok'

    def status(self):
        '''No frills status, with no sections at all.'''
        return {}

    async def example(self):
        '''
        A method with an Examples section.

        Examples:

            Get the bytes from an Axon and process them::

                buf = b''
                async for bytz in axon.get(sha256):
                    buf += bytz
        '''
        return None

    async def undocumented(self, x):
        return x

    async def _private(self):
        '''Not part of the public API and must never be documented.'''
        return None

    # re-wrapped from a base class, so it is documented there rather than here
    getCellInfo = s_cell.CellApi.getCellInfo

class AutodocTest(s_t_utils.SynTest):

    def test_autodoc_helpers(self):

        # callsig
        rtype = {
            'args': (
                {'name': 'foo',
                 'type': 'str',
                 'desc': 'The foos!'},
                {'name': 'bar',
                 'type': ['str', 'int'],
                 'desc': 'The bar.',
                 'default': None},
                {'name': '**kwargs',
                 'type': 'any',
                 'desc': 'Extra foobars.',
                 },
            )
        }
        callsig = s_autodoc.genCallsig(rtype)
        self.eq(callsig, '(foo, bar=(null), **kwargs)')
        self.eq(s_autodoc.genCallsig({}), '()')
        self.eq(s_autodoc.genCallsig({'args': ({'name': 'beep'},)}), '(beep)')

    def test_autodoc_callsig_defaults(self):

        def callsig(defv):
            return s_autodoc.genCallsig({'args': ({'name': 'types', 'default': defv},)})

        # scalar defaults are rendered as their storm literals
        self.eq('(types=(null))', callsig(None))
        self.eq('(types=(true))', callsig(True))
        self.eq('(types=(false))', callsig(False))
        self.eq('(types=(10))', callsig(10))

        # a string is always quoted. a bare token is valid storm for many values but
        # not all of them, and an unquoted "=" renders as the confusing types==
        self.eq("(types='A')", callsig('A'))
        self.eq("(types='=')", callsig('='))
        self.eq("(types='')", callsig(''))
        self.eq("(types=' ')", callsig(' '))
        self.eq("(types='hello world')", callsig('hello world'))
        self.eq("(types='a,b')", callsig('a,b'))

        # $lib.undef is declared as a string but documents the undef constant, which
        # is a variable reference rather than a value, so it stays bare
        self.eq('(types=$lib.undef)', callsig('$lib.undef'))

        # a single quoted storm string is raw, so a value holding a single quote uses
        # the double quoted form. the triple quoted form is raw too, so it could not
        # hold a value containing ''' or ending in a single quote.
        self.eq('(types="it\'s here")', callsig("it's here"))
        self.eq('(types="it\'s \'\'\'here\'\'\'")', callsig("it's '''here'''"))
        self.eq('(types="ends with quote\'")', callsig("ends with quote'"))

        # a control character is only representable in the double quoted form, so
        # it never reaches the docs as itself and never breaks the rendered heading
        self.eq('(types="\\n")', callsig('\n'))
        self.eq('(types="\\r\\n")', callsig('\r\n'))
        self.eq('(types="\\u0001")', callsig('\x01'))
        self.eq('(types="a\\\\b\\n")', callsig('a\\b\n'))
        self.eq('(types="a\\"b\\n")', callsig('a"b\n'))

        # a double quote is raw in the single quoted form and escaped in the other
        self.eq("(types='say \"hi\"')", callsig('say "hi"'))
        self.eq('(types="it\'s \\"quoted\\"")', callsig('it\'s "quoted"'))

        self.eq("(types=('hello world',))", callsig(['hello world']))
        self.eq("(types=('', 'A'))", callsig(['', 'A']))
        self.eq('(types=("it\'s here",))', callsig(["it's here"]))

        # a list default is rendered as a storm list literal. a single item
        # list requires the trailing comma, since ('A') is not a list.
        self.eq("(types=('A',))", callsig(['A']))
        self.eq("(types=('A', 'AAAA'))", callsig(['A', 'AAAA']))
        self.eq('(types=())', callsig([]))
        self.eq("(types=('A', (null), (true), (1)))", callsig(['A', None, True, 1]))

        # the docs are rendered from the msgpack deepcopy of the declaration,
        # which converts the declared list back into a tuple.
        self.eq("(types=('A',))", callsig(('A',)))
        self.eq("(types=('A', 'AAAA'))", callsig(('A', 'AAAA')))

        # everything genCallsig() renders must be valid storm
        for defv in (None, True, False, 10, 'A', ['A'], ['A', 'AAAA'], [], ['A', None, True, 1],
                     '', ' ', '=', 'hello world', 'a,b', '\n', '\x01', 'a\\b\n', 'a"b\n', "it's here",
                     [''], ['='], ['hello world'], ['\n'], ["it's here"]):
            s_parser.parseQuery(f'function foo{callsig(defv)} {{ }}')

        with self.raises(s_exc.BadArg):
            callsig({'newp': 'newp'})

    def test_autodoc_callsig_str_roundtrip(self):

        # Rendering a string default is total rather than an enumeration of the cases
        # someone has thought of, so assert the property directly: every string comes
        # back out of the parser as itself. parseEval() returns the decoded Const.

        # every codepoint that can stand alone, including the control characters and
        # both quote characters
        valus = [chr(indx) for indx in range(0x0300)]
        valus.extend(('\U0001f600', '￿'))

        # the delimiters of each storm string form, alone and embedded
        valus.extend(("'", "''", "'''", '"', '""', '"""', '\\', '\\\\',
                      "it's here", "it's '''here'''", "ends with quote'",
                      'trailing backslash\\', '"""\'\'\'"""', 'say "hi" now'))

        # values that are syntax in some other storm context
        valus.extend(('$lib.undef', '$foo', '${foo}', '`backtick`', '{brace}', '(paren)',
                      '=', ',', '', ' ', 'a,b', 'hello world'))

        # every pairing of the characters that terminate or escape a literal
        valus.extend([a + b for a in ('"', "'", '\\', '\n') for b in ('"', "'", '\\', 'x')])

        for valu in valus:
            text = s_autodoc._genCallsigStr(valu)

            # the undef constant is a variable reference, not a string literal
            if valu == '$lib.undef':
                self.eq('$lib.undef', text)
                continue

            self.eq(valu, s_parser.parseEval(text).valu)

    def test_autodoc_schema_defaults(self):

        def doc(defv):
            return {
                'path': ('lib', 'test'),
                'desc': 'A test library.',
                'locals': [
                    {'name': 'lookup', 'desc': 'Look it up.',
                     'type': {'type': 'function', '_funcname': 'lookup',
                              'args': ({'name': 'types', 'type': 'list', 'default': defv,
                                        'desc': 'The types to look up.'},),
                              'returns': {'type': 'list', 'desc': 'The records.'}}},
                ],
            }

        # scalar defaults and arrays of scalars are valid
        for defv in (None, True, False, 10, 'A', ['A'], ['A', 'AAAA'], [], ('A',), ('A', None, True, 1)):
            s_autodoc.reqValidStormTypeDoc(doc(defv))

        # a default may not contain nested containers
        for defv in ([['A']], [{'newp': 'newp'}], {'newp': 'newp'}):
            with self.raises(s_exc.SchemaViolation):
                s_autodoc.reqValidStormTypeDoc(doc(defv))

    def test_mdslugify(self):
        self.eq('hello-world', s_autodoc.mdSlugify('Hello World'))
        self.eq('inet-fqdn', s_autodoc.mdSlugify('inet:fqdn'.replace(':', ' ')))
        seen = {}
        self.eq('dup', s_autodoc.mdSlugify('dup', seen))
        self.eq('dup-1', s_autodoc.mdSlugify('dup', seen))
        self.eq('dup-2', s_autodoc.mdSlugify('dup', seen))

    def test_mdhelp_addhead_with_anchor(self):
        page = s_autodoc.MdHelp()
        page.addHead('Types', lvl=0, anchor='dm-types')
        page.addHead('inet:fqdn', lvl=1, anchor='dm-type-inet-fqdn')
        page.addLines('Some body text.')
        text = page.getMdText()
        self.isin('<a id="dm-types"></a>', text)
        self.isin('# Types', text)
        self.isin('<a id="dm-type-inet-fqdn"></a>', text)
        self.isin('## inet:fqdn', text)
        self.isin('Some body text.', text)

    def test_mdhelp_addhead_no_anchor(self):
        page = s_autodoc.MdHelp()
        page.addHead('No Anchor', lvl=0)
        text = page.getMdText()
        self.notin('<a id=', text)
        self.isin('# No Anchor', text)

    def test_getmdlink_and_ref(self):
        anchorid = s_autodoc.getMdLink('inet:fqdn', 'dm-type')
        self.eq('dm-type-inet-fqdn', anchorid)

        anchorid_suffixed = s_autodoc.getMdLink('inet:fqdn', 'stormprims', suffix='f527')
        self.eq('stormprims-inet-fqdn-f527', anchorid_suffixed)

        ref = s_autodoc.mdRef('inet:fqdn', anchorid)
        self.eq('[`inet:fqdn`](#dm-type-inet-fqdn)', ref)

        xref = s_autodoc.mdRef('inet:fqdn', anchorid, mdfile='datamodel_types.md')
        self.eq('[`inet:fqdn`](datamodel_types.md#dm-type-inet-fqdn)', xref)

    def test_getreturnlinesmd_and_getarglinesmd(self):
        rtype = {'type': 'function', '_funcname': 'foo',
                 'args': ({'name': 'x', 'desc': 'the x', 'type': 'str'},),
                 'returns': {'type': 'int', 'desc': 'the answer'}}
        arglines = s_autodoc.getArgLinesMd(rtype)
        self.isin('- `x` (`str`): the x', '\n'.join(arglines))

        retlines = s_autodoc.getReturnLinesMd(rtype)
        self.isin('**Returns:**', '\n'.join(retlines))
        self.isin('the answer', '\n'.join(retlines))

    def test_gendeprecationwarningmd(self):
        depr = {'eolvers': '3.0.0', 'mesg': 'use $lib.newthing instead.'}
        lines = s_autodoc.genDeprecationWarningMd('$lib.oldthing', depr)
        text = '\n'.join(lines)
        self.isin('> [!WARNING]', text)
        self.isin('has been deprecated and will be removed in version 3.0.0', text)
        self.isin('use $lib.newthing instead.', text)

        depr2 = {'eoldate': '8080-08-08'}
        lines2 = s_autodoc.genDeprecationWarningMd('$lib.olderthing', depr2)
        text2 = '\n'.join(lines2)
        self.isin('has been deprecated and will be removed on or after 8080-08-08.', text2)

    def test_getrtypestrmd(self):
        known = {'inet:fqdn'}
        s = s_autodoc.getRtypeStrMd('inet:fqdn', known, 'dm-type', None)
        self.eq(s, '[`inet:fqdn`](#dm-type-inet-fqdn)')

        s2 = s_autodoc.getRtypeStrMd('str', known, 'dm-type', None)
        self.eq(s2, '`str`')

    def test_getarglinesmd_variants(self):
        self.eq(s_autodoc.getArgLinesMd({}), [])

        rtype = {'args': (
            {'name': 'foo', 'type': 'str', 'desc': 'The foos!'},
            {'name': 'bar', 'type': ['str', 'int'], 'desc': 'The bar.'},
            {'name': 'cmplx', 'type': {}, 'desc': 'unsupported'},
        )}
        lines = s_autodoc.getArgLinesMd(rtype)
        text = '\n'.join(lines)
        self.isin('- `foo` (`str`): The foos!', text)
        self.isin('- `bar`: The bar. The input type may be one of the following: `str`, `int`.', text)
        self.isin('- `cmplx`: unsupported The input type is derived from the declarative type `{}`.', text)

        with self.raises(s_exc.BadArg):
            s_autodoc.getArgLinesMd({'args': ({'name': 'newp', 'type': 1234, 'desc': 'newp'},)})

    def test_getreturnlinesmd_variants(self):
        lines = s_autodoc.getReturnLinesMd('str')
        text = '\n'.join(lines)
        self.isin('**Returns:**', text)
        self.isin('The type is `str`.', text)

        lines = s_autodoc.getReturnLinesMd(('str', 'int'))
        text = '\n'.join(lines)
        self.isin('The type may be one of the following: `str`, `int`.', text)

        lines = s_autodoc.getReturnLinesMd({'returns': {'type': ['str', 'bool']}})
        text = '\n'.join(lines)
        self.isin('The return type may be one of the following: `str`, `bool`.', text)

        lines = s_autodoc.getReturnLinesMd({'returns': {'type': {}}})
        text = '\n'.join(lines)
        self.isin('The return type is derived from the declarative type `{}`.', text)

        lines = s_autodoc.getReturnLinesMd({'returns': {'type': 'str'}}, isstor=True)
        text = '\n'.join(lines)
        self.isin('When this is used to set the value, it does not have a return type.', text)

        with self.raises(s_exc.BadArg):
            s_autodoc.getReturnLinesMd({'returns': {'type': 1234}})

        # A full type-definition dict missing its 'returns' key is a genuine
        # upstream data bug and must raise loudly, not silently fall back to
        # treating the outer dict as the returns spec.
        with self.raises(s_exc.BadArg):
            s_autodoc.getReturnLinesMd({'type': 'function', 'args': ()})

    def test_preparemdlines(self):
        text = '''
        Hello

        Notes:
            Beep beep goes the docs
        '''
        lines = s_autodoc.prepareMdLines(text)
        self.eq(lines, ['Hello', '', 'Notes:', '    Beep beep goes the docs', ''])

    def test_docstormtypesmd_lib(self):
        # Exercise docStormTypesMd directly (not through the registry-level
        # wrappers) so the known_types=None default-init branch and the
        # per-local deprecation-warning branches (a locl-level 'deprecated'
        # key, and a library-level 'deprecated' key applied to a
        # non-deprecated locl) are hit.
        libtst = s_t_utils.LibTst

        locls = copy.deepcopy(libtst._storm_locals)
        [obj.get('type', {}).pop('_funcname', None) for obj in locls]
        doc = {
            'desc': s_stormtypes.getDoc(libtst, "err"),
            'path': ('lib',) + libtst._storm_lib_path,
            'locals': locls,
        }
        md = s_autodoc.MdHelp()
        md.addHead('Test', lvl=0)
        md.addLines('I am a line.')
        # known_types omitted entirely -- hits the `if known_types is None`
        # default-init branch.
        s_autodoc.docStormTypesMd(md, (doc,), linkprefix='test')
        text = md.getMdText()

        self.isin('# Test', text)
        self.isin('lib.test', text)
        self.isin('> [!WARNING]', text)
        self.isin('`$lib.test.beep` has been deprecated and will be removed on or after 8080-08-08.', text)
        self.isin('`$lib.test.someargs` has been deprecated and will be removed in version v3.0.0.', text)

        # Now as a library, with a library-level (not locl-level) deprecation,
        # to hit the `elif libdepr is not None` branch for a locl that has no
        # 'deprecated' key of its own.
        libdepr = s_t_utils.LibDepr
        locls = copy.deepcopy(libdepr._storm_locals)
        [obj.get('type', {}).pop('_funcname', None) for obj in locls]
        doc = {
            'desc': s_stormtypes.getDoc(libdepr, "err"),
            'path': ('lib',) + libdepr._storm_lib_path,
            'locals': locls,
            'deprecated': libdepr._storm_lib_deprecation,
        }
        md = s_autodoc.MdHelp()
        s_autodoc.docStormTypesMd(md, (doc,), linkprefix='test', islib=True, known_types=None)
        text = md.getMdText()

        self.isin('$lib.depr', text)
        self.isin('$lib.depr.boop', text)
        self.isin('> [!WARNING]', text)
        self.isin('`$lib.depr.boop` has been deprecated and will be removed in version v3.0.0.', text)

    def test_docstormtypesmd_runtime_help(self):
        # Exercise the runtime-help-only knobs of docStormTypesMd (no
        # linkprefix, oneline, addheader, preamble, group), used by the
        # Storm runtime `help` command rather than by the built doc pages.
        doc = {
            'path': ('lib', 'test3'),
            'desc': 'A test library for runtime help coverage.',
            'locals': [
                {'name': 'dofunc', 'desc': 'Do the func thing.',
                 'type': {'type': 'function', '_funcname': 'dofunc',
                          'args': ({'name': 'x', 'type': 'str', 'desc': 'the x'},),
                          'returns': {'type': 'null'}}},
                {'name': 'refthing', 'desc': 'A reference thing.', 'type': 'str'},
            ],
        }

        # linkprefix omitted -- no anchors, since runtime help has no page to
        # anchor into.
        md = s_autodoc.MdHelp()
        s_autodoc.docStormTypesMd(md, (doc,), islib=True)
        text = md.getMdText()
        self.notin('<a id=', text)
        self.isin('# $lib.test3', text)

        # group=True with more than one local splits functions from
        # references, with a lead-in for each.
        md = s_autodoc.MdHelp()
        s_autodoc.docStormTypesMd(md, (doc,), islib=True, group=True)
        text = md.getMdText()
        self.isin('The following functions are available:', text)
        self.isin('The following references are available:', text)
        self.lt(text.index('dofunc'), text.index('refthing'))

        # group=True with a single local skips the "following .../are
        # available" lead-in entirely.
        onedoc = copy.deepcopy(doc)
        onedoc['locals'] = onedoc['locals'][:1]
        md = s_autodoc.MdHelp()
        s_autodoc.docStormTypesMd(md, (onedoc,), islib=True, group=True)
        text = md.getMdText()
        self.notin('are available:', text)
        self.isin('dofunc', text)

        # oneline shows only the first description line, with no per-local
        # heading and no Args/Returns sections.
        md = s_autodoc.MdHelp()
        s_autodoc.docStormTypesMd(md, (doc,), islib=True, oneline=True)
        text = md.getMdText()
        self.isin('$lib.test3.dofunc(x)\nDo the func thing.', text)
        self.notin('$lib.test3.dofunc(x)\n\n', text)
        self.notin('**Args:**', text)
        self.notin('**Returns:**', text)

        # addheader=False skips the section header and its description
        # entirely, used when help is scoped to a single bound method.
        md = s_autodoc.MdHelp()
        s_autodoc.docStormTypesMd(md, (doc,), islib=True, addheader=False)
        text = md.getMdText()
        self.notin('A test library for runtime help coverage.', text)
        self.isin('dofunc', text)

        # preamble lines land after the header and before the locals.
        md = s_autodoc.MdHelp()
        s_autodoc.docStormTypesMd(md, (doc,), islib=True, preamble=['The following libraries are available:', ''])
        text = md.getMdText()
        self.lt(text.index('The following libraries are available:'), text.index('dofunc'))

    def test_parseapidocstring_empty(self):
        self.eq(('', []), s_autodoc.parseApiDocstring(''))
        self.eq(('', []), s_autodoc.parseApiDocstring(None))

    def test_parseapidocstring_summary_only(self):
        summary, sections = s_autodoc.parseApiDocstring('Just a summary line.')
        self.eq('Just a summary line.', summary)
        self.eq([], sections)

    def test_parseapidocstring_multiple_sections(self):
        doc = '\n'.join((
            'Summary line.',
            '',
            'Args:',
            '    x (int): the x value.',
            '',
            'Returns:',
            '    int: the result.',
        ))
        summary, sections = s_autodoc.parseApiDocstring(doc)
        self.eq('Summary line.', summary)
        self.eq(['Args', 'Returns'], [head for head, _ in sections])

    def test_apisectionitems_continuation_line(self):
        # a wrapped description line, indented further than the item's own
        # first line, folds into that item's desc rather than becoming a
        # separate (unparseable) item
        lines = [
            '    x (int): the x value',
            '        that wraps onto a second line.',
        ]
        items = s_autodoc._apiSectionItems(lines)
        self.len(1, items)
        self.eq('the x value that wraps onto a second line.', items[0]['desc'])

    def test_apisectionitems_unparseable_line_before_any_item(self):
        # a line that never matches "name: desc" and precedes any item is dropped
        lines = ['not a valid item line at all']
        self.eq([], s_autodoc._apiSectionItems(lines))

    def test_apisectionitems_unparseable_line_after_item(self):
        # an unparseable, same-or-lesser-indent line after an item folds
        # into that item's desc rather than being dropped
        lines = [
            'x (int): the x value.',
            'a stray line with no colon',
        ]
        items = s_autodoc._apiSectionItems(lines)
        self.len(1, items)
        self.eq('the x value. a stray line with no colon', items[0]['desc'])

    def test_renderapireturnmd_unexpected_name_and_type(self):
        # "name (type): desc" is not the expected Returns/Yields shape (no
        # bare name expected), but renders faithfully rather than dropping the type
        lines = ['thing (int): an unexpected named+typed return.']
        rendered = s_autodoc.renderApiReturnMd(lines)
        self.eq(['*thing (int)*: an unexpected named+typed return.'], rendered)

    def test_renderapipassthroughmd_trims_blank_lines(self):
        lines = ['', '', 'Some example text.', '', 'More text.', '', '']
        rendered = s_autodoc.renderApiPassthroughMd(lines)
        self.eq(['Some example text.', '', 'More text.'], rendered)

    def test_renderapipassthroughmd_literal_blocks(self):
        # a literal block keeps its relative indentation and is followed by prose
        lines = [
            'Get the rows::',
            '',
            '    async for row in rows:',
            '        await dostuff(row)',
            '',
            'Then do more::',
            '    stuff()',
            '',
            'Final words.',
        ]
        rendered = s_autodoc.renderApiPassthroughMd(lines)
        self.eq([
            'Get the rows:',
            '',
            '```python',
            'async for row in rows:',
            '    await dostuff(row)',
            '```',
            '',
            'Then do more:',
            '',
            '```python',
            'stuff()',
            '```',
            '',
            'Final words.',
        ], rendered)

        # a standalone marker is dropped, and a literal block may end the section
        rendered = s_autodoc.renderApiPassthroughMd(['Intro.', '', '::', '', '    a = 1', '    b = 2'])
        self.eq(['Intro.', '', '```python', 'a = 1', 'b = 2', '```'], rendered)

        rendered = s_autodoc.renderApiPassthroughMd(['::', '  x'])
        self.eq(['```python', 'x', '```'], rendered)

        # a marker with nothing indented beneath it is just prose
        rendered = s_autodoc.renderApiPassthroughMd(['Nothing follows::', '', 'Next.'])
        self.eq(['Nothing follows:', '', 'Next.'], rendered)

        rendered = s_autodoc.renderApiPassthroughMd(['Nothing follows::'])
        self.eq(['Nothing follows:'], rendered)

    def test_process_interfaces_md(self):
        md = s_autodoc.MdHelp()
        s_autodoc.processInterfacesMd(md, [
            ('no:doc', {}),
            ('has:doc', {'doc': 'Has a doc string.'}),
            ('has:depr', {'doc': 'Has deprecated props.', 'props': (
                ('date', ('str', {}), {'doc': 'A date prop.', 'deprecated': {'eoldate': '2027-01-01'}}),
                ('mesg', ('str', {}), {'doc': 'A mesg prop.', 'deprecated': {'eolvers': 'v4.0.0', 'mesg': 'Use :newp instead.'}}),
                ('nodot', ('str', {}), {'doc': 'A nodot prop.', 'deprecated': {'eolvers': 'v4.0.0', 'mesg': 'Use :newp instead'}}),
                ('flag', ('str', {}), {'doc': 'A flag prop.', 'deprecated': True}),
                ('live', ('str', {}), {'doc': 'A live prop.', 'deprecated': False}),
            )}),
        ])
        s = md.getMdText()
        self.isin('The `no:doc` interface.', s)
        self.isin('Has a doc string.', s)
        self.isin('- `:date` (`str`) - A date prop. Deprecated: removed on or after 2027-01-01.', s)
        self.isin('- `:mesg` (`str`) - A mesg prop. Deprecated: removed in v4.0.0. Use :newp instead.', s)
        self.isin('- `:nodot` (`str`) - A nodot prop. Deprecated: removed in v4.0.0. Use :newp instead.', s)
        self.notin('..', s)
        self.isin('- `:flag` (`str`) - A flag prop. Deprecated.', s)
        self.isin('- `:live` (`str`) - A live prop.\n', s)

    def test_dochelp_formhelp_ctor_only_form(self):
        # a form built directly from a base ctor (e.g. a bare guid/str form)
        # has no separate entry in the model's "types" dict -- formhelp must
        # fall back to the ctor's own "ex", not just a derived type's.
        ctors = [('test:ctor', 'synapse.tests.utils.TestType', {}, {'ex': 'ctorexample'})]
        types = {}
        forms = [('test:ctor', {}, [])]
        dochelp = s_autodoc.DocHelp(ctors, types, forms, {})
        self.eq('ctorexample', dochelp.formhelp['test:ctor'])

    def test_process_ctors_md(self):
        md = s_autodoc.MdHelp()
        dochelp = _FakeDocHelp(ctors={'test:ctor': 'Docstring missing a period'})
        ctors = [
            ('test:ctor', 'synapse.tests.utils.TestType', {}, {}),
        ]
        types = {'test:ctor': {'virts': None, 'lift_cmprs': ()}}
        s_autodoc.processCtorsMd(md, dochelp, ctors, types)
        s = md.getMdText()
        self.isin('Docstring missing a period.', s)

    def test_process_types_md(self):
        md = s_autodoc.MdHelp()
        dochelp = _FakeDocHelp(types={'test:type': 'Docstring missing a period'})
        types = {
            'test:type': {'info': {'bases': ['test:ctorbase']}},
        }
        s_autodoc.processTypesMd(md, dochelp, types)
        s = md.getMdText()
        self.isin('Docstring missing a period.', s)

    def test_lookupedgesforform_all_branches(self):
        # src/dst may each be None, == form, or != form -- 9 states, per the
        # table in lookupedgesforform's docstring comment.
        generic = ((None, 'generic', None), {})
        src_none_dst_other = ((None, 'srcnonedstother', 'other:form'), {})
        src_none_dst_form = ((None, 'srcnonedstform', 'test:form'), {})
        src_other_dst_none = (('other:form', 'srcotherdstnone', None), {})
        src_form_dst_none = (('test:form', 'srcformdstnone', None), {})
        src_other_dst_form = (('other:form', 'srcotherdstform', 'test:form'), {})
        src_form_dst_other = (('test:form', 'srcformdstother', 'other:form'), {})
        src_other_dst_other = (('other:form', 'srcotherdstother', 'other:form'), {})
        src_form_dst_form = (('test:form', 'srcformdstform', 'test:form'), {})

        edges = [generic, src_none_dst_other, src_none_dst_form, src_other_dst_none,
                src_form_dst_none, src_other_dst_form, src_form_dst_other,
                src_other_dst_other, src_form_dst_form]

        ret = s_autodoc.lookupedgesforform('test:form', edges)

        self.eq(ret['generic'], [generic])
        self.eq(ret['source'], [src_none_dst_other, src_form_dst_none, src_form_dst_other, src_form_dst_form])
        self.eq(ret['target'], [src_none_dst_form, src_other_dst_none, src_other_dst_form, src_form_dst_form])
        # src != form and dst != form is a no-op -- appears in neither list
        self.notin(src_other_dst_other, ret['source'])
        self.notin(src_other_dst_other, ret['target'])

    def test_lookupedgesforform_names(self):
        # an edge declared against an interface or a parent form matches any
        # of the names in the given set, not just the form name itself.
        iface_src = ((None, 'srciface', 'meta:observable'), {})
        iface_dst = (('meta:observable', 'dstiface', None), {})
        parent_src = ((None, 'srcparent', 'meta:rule'), {})
        unrelated = (('other:form', 'unrelated', 'other:form2'), {})

        edges = [iface_src, iface_dst, parent_src, unrelated]
        names = {'it:app:yara:rule', 'meta:rule', 'meta:observable'}

        ret = s_autodoc.lookupedgesforform('it:app:yara:rule', edges, names=names)

        self.eq(ret['target'], [iface_src, parent_src])
        self.eq(ret['source'], [iface_dst])
        self.notin(unrelated, ret.get('source', []))
        self.notin(unrelated, ret.get('target', []))

        # names defaults to {form} when omitted -- src/dst are then never in
        # names, so the interface/parent-form edges no longer resolve to target
        default = s_autodoc.lookupedgesforform('it:app:yara:rule', edges)
        self.notin(iface_src, default.get('target', []))
        self.notin(parent_src, default.get('target', []))

    def test_getformedgenames(self):
        modeldict = {
            'forms': {'it:app:yara:rule': {}, 'meta:rule': {}},
            'types': {
                'it:app:yara:rule': {
                    'info': {
                        'bases': ('base', 'guid', 'meta:rule'),
                        'interfaces': (('meta:usable', {}), ('meta:observable', {})),
                    },
                },
            },
            'interfaces': {
                'meta:usable': {'interfaces': ()},
                'meta:observable': {'interfaces': (('meta:havable', {}),)},
                'meta:havable': {'interfaces': ()},
            },
        }

        names = s_autodoc.getFormEdgeNames('it:app:yara:rule', modeldict)

        self.eq(names, {'it:app:yara:rule', 'meta:rule', 'meta:usable', 'meta:observable', 'meta:havable'})
        # base types that are not forms (e.g. 'base', 'guid') are excluded
        self.notin('base', names)
        self.notin('guid', names)

    def test_process_forms_props_md(self):
        md = s_autodoc.MdHelp()
        dochelp = _FakeDocHelp(forms={'test:form': 'Docstring missing a period'})
        forms = [('test:form', {}, [])]
        alledges = [
            (('test:form', 'refs', None), {'doc': 'An edge.', 'extra': 'unhandled'}),
        ]
        s_autodoc.processFormsPropsMd(md, dochelp, forms, alledges)
        s = md.getMdText()
        self.isin('Docstring missing a period.', s)
        self.isin('**Source Edges:**', s)
        self.isin('| `test:form` | `-(refs)>` | `*` | An edge. |', s)

        md = s_autodoc.MdHelp()
        dochelp = _FakeDocHelp(forms={'test:form': 'A form.'}, props={
            ('test:form', 'old'): 'An old prop.',
            ('test:form', 'older'): 'An older prop.',
            ('test:form', 'oldest'): 'The oldest prop.',
        })
        forms = [('test:form', {}, [
            ('old', ('str', {}), {'deprecated': {'eolvers': 'v4.0.0'}}),
            ('older', ('str', {}), {'deprecated': {'eoldate': '2027-01-01'}}),
            ('oldest', ('str', {}), {'deprecated': {'eolvers': 'v4.0.0', 'mesg': 'Use :new | :newer instead.'}}),
        ])]
        s_autodoc.processFormsPropsMd(md, dochelp, forms, [])
        s = md.getMdText()
        self.isin('| `:old` | [`str`](datamodel_types.md#dm-type-str) | An old prop. | Deprecated: removed in v4.0.0. |', s)
        self.isin('| `:older` | [`str`](datamodel_types.md#dm-type-str) | An older prop. | Deprecated: removed on or after 2027-01-01. |', s)
        self.isin('| `:oldest` | [`str`](datamodel_types.md#dm-type-str) | The oldest prop. | Deprecated: removed in v4.0.0. Use :new \\| :newer instead. |', s)

        forms = [('test:form', {}, [
            ('old', ('str', {}), {'deprecated': {}}),
        ])]
        with self.raises(KeyError):
            s_autodoc.processFormsPropsMd(s_autodoc.MdHelp(), dochelp, forms, [])

    def test_process_forms_props_md_generic_edge_doc_both_sections(self):
        # a generic edge's info dict is shared between the source and target
        # buckets when the form has both -- rendering it in one section must
        # not blank out its doc for the other section.
        md = s_autodoc.MdHelp()
        dochelp = _FakeDocHelp(forms={'test:form': 'Docstring missing a period'})
        forms = [('test:form', {}, [])]
        alledges = [
            (('test:form', 'srcedge', None), {'doc': 'source specific.'}),
            (('other:form', 'dstedge', 'test:form'), {'doc': 'target specific.'}),
            ((None, 'generic', None), {'doc': 'generic doc.'}),
        ]
        s_autodoc.processFormsPropsMd(md, dochelp, forms, alledges)
        s = md.getMdText()

        srcidx = s.index('**Source Edges:**')
        dstidx = s.index('**Target Edges:**')
        srctext = s[srcidx:dstidx]
        dsttext = s[dstidx:]

        self.isin('| `*` | `-(generic)>` | `*` | generic doc. |', srctext)
        self.isin('| `*` | `-(generic)>` | `*` | generic doc. |', dsttext)

    def test_process_forms_props_md_modeldict(self):
        # an edge declared against test:form's interface still shows up when a
        # modeldict is given, so lookupedgesforform() can expand the form's names.
        md = s_autodoc.MdHelp()
        dochelp = _FakeDocHelp(forms={'test:form': 'Docstring missing a period'})
        forms = [('test:form', {}, [])]
        alledges = [
            (('test:iface', 'refs', None), {'doc': 'An edge.'}),
        ]
        modeldict = {
            'forms': {'test:form': {}},
            'types': {
                'test:form': {'info': {'bases': (), 'interfaces': (('test:iface', {}),)}},
            },
            'interfaces': {
                'test:iface': {'interfaces': ()},
            },
        }
        s_autodoc.processFormsPropsMd(md, dochelp, forms, alledges, modeldict=modeldict)
        s = md.getMdText()
        self.isin('**Source Edges:**', s)
        self.isin('| `test:iface` | `-(refs)>` | `*` | An edge. |', s)

    def test_render_deconflict_md(self):
        strats = (
            {'name': 'by a|b', 'props': ('a', 'b'), 'unsets': ()},
            {'name': 'by a', 'props': ('a',), 'unsets': ('b', 'c:d')},
        )
        self.eq([
            '',
            'Guid deconfliction strategies, in precedence order:',
            '',
            '| name | props | unsets |',
            '|---|---|---|',
            '| by a\\|b | `:a`, `:b` | |',
            '| by a | `:a` | `:b`, `:c:d` |',
            '',
        ], s_autodoc._renderDeconflictMd(strats))

    def test_get_poly_type_names(self):
        # a typedef naming a single type is not a poly
        self.none(s_autodoc._getPolyTypeNames(('inet:fqdn', {})))

        # a prop typedef converted by the model, single and multiple members
        self.eq(('inet:fqdn',), s_autodoc._getPolyTypeNames(('poly', {'types': ('inet:fqdn',)})))
        self.eq(('entity:actor',), s_autodoc._getPolyTypeNames(('poly', {'interfaces': ('entity:actor',)})))

        typedef = ('poly', {'interfaces': ('entity:actor',), 'types': ('ou:org',), 'docs': {'ou:org': 'An org.'}})
        self.eq(('ou:org', 'entity:actor'), s_autodoc._getPolyTypeNames(typedef))

        # a typedef with a tuple of constituents keeps the declared order
        typedef = (('ps:person', {}), ('ou:org', {'doc': 'An org.'}))
        self.eq(('ps:person', 'ou:org'), s_autodoc._getPolyTypeNames(typedef))

class AutodocMdGeneratorsTest(s_t_utils.SynTest):

    async def test_docmodeltypesmd(self):
        async with self.getTestCore() as core:
            typesmd = await s_autodoc.docModelTypesMd(core)
            typestext = typesmd.getMdText()

            self.isin('# Synapse Data Model - Types', typestext)
            self.isin('## Base Types', typestext)
            self.isin('## Types', typestext)
            self.isin('## Interfaces', typestext)
            self.isin('<a id="dm-type-inet-fqdn"></a>', typestext)

            # the unset deconflict option is not listed on base types or types derived from them
            guididx = typestext.index('<a id="dm-type-guid"></a>')
            guidtext = typestext[guididx:typestext.index('<a id="dm-type-', guididx + 1)]
            self.isin('The base GUID type.', guidtext)
            self.notin('deconflict', guidtext)
            self.notin('default options', guidtext)
            self.notin('deconflict: `None`', typestext)
            self.notin('deconflict: `()`', typestext)
            self.notin("{'name':", typestext)

            # a type declaring strategies renders them as a table instead of an option
            polidx = typestext.index('<a id="dm-type-pol-country"></a>')
            poltext = typestext[polidx:typestext.index('<a id="dm-type-', polidx + 1)]
            self.notin('options set', poltext)
            self.isin('\n\nGuid deconfliction strategies, in precedence order:\n\n'
                      '| name | props | unsets |\n'
                      '|---|---|---|\n'
                      '| by code | `:code` | |\n'
                      '| by name | `:name` | |\n\n', poltext)

            # an interface declaring strategies renders them after its properties
            repidx = typestext.index('<a id="dm-type-meta-reported"></a>')
            reptext = typestext[repidx:typestext.index('<a id="dm-type-', repidx + 1)]
            self.isin('| by reporter and id | `:reporter:name`, `:id` | |\n'
                      '| by reporter and name | `:reporter:name`, `:name` | |\n', reptext)
            self.gt(reptext.index('| by reporter and id |'), reptext.index('- `:names`'))

            # an interface without strategies has no table
            discidx = typestext.index('<a id="dm-type-meta-discoverable"></a>')
            disctext = typestext[discidx:typestext.index('<a id="dm-type-', discidx + 1)]
            self.notin('deconfliction', disctext)

    async def test_docmodelformsmd(self):
        async with self.getTestCore() as core:
            formsmd = await s_autodoc.docModelFormsMd(core)
            formstext = formsmd.getMdText()

            self.isin('# Synapse Data Model - Forms', formstext)
            self.isin('## Forms', formstext)
            self.isin('<a id="dm-form-inet-fqdn"></a>', formstext)
            # a form links back to its type definition in the sibling file
            self.isin(f'({s_autodoc._TYPES_MD_FILE}#dm-type-inet-fqdn)', formstext)

            def _formText(name):
                idx = formstext.index(f'<a id="dm-form-{s_autodoc._mdAnchorName(name)}"></a>')
                return formstext[idx:formstext.index('<a id="dm-form-', idx + 1)]

            # strategies from the type option, after the properties and before the edges
            softtext = _formText('it:software')
            self.isin('\n\n**Deconfliction Strategies:**\n\n'
                      'Guid deconfliction strategies, in precedence order:\n\n'
                      '| name | props | unsets |\n'
                      '|---|---|---|\n'
                      '| by reporter, id, and version | `:reporter:name`, `:id`, `:version` | |\n'
                      '| by reporter, name, and version | `:reporter:name`, `:name`, `:version` | |\n'
                      '| by reporter and id | `:reporter:name`, `:id` | `:version` |\n'
                      '| by reporter and name | `:reporter:name`, `:name` | `:version` |\n\n', softtext)
            deconfidx = softtext.index('**Deconfliction Strategies:**')
            self.lt(softtext.index('**Properties:**'), deconfidx)
            self.gt(softtext.index('**Source Edges:**'), deconfidx)

            # strategies inherited only from the meta:reported interface
            self.isin('**Deconfliction Strategies:**\n\n'
                      'Guid deconfliction strategies, in precedence order:\n\n'
                      '| name | props | unsets |\n'
                      '|---|---|---|\n'
                      '| by reporter and id | `:reporter:name`, `:id` | |\n'
                      '| by reporter and name | `:reporter:name`, `:name` | |\n\n', _formText('risk:threat'))

            # a guid form without strategies
            self.notin('Deconfliction Strategies', _formText('meta:note'))
            self.notin('deconfliction', _formText('meta:note'))

    async def test_docmodelformsmd_form_properties_table(self):
        async with self.getTestCore() as core:
            formsmd = await s_autodoc.docModelFormsMd(core)
            text = formsmd.getMdText()

            self.isin('| name | type | doc |', text)
            self.isin('| `:zone` |', text)

    async def test_docmodelformsmd_iface_and_parent_form_edges(self):
        async with self.getTestCore() as core:
            formsmd = await s_autodoc.docModelFormsMd(core)
            text = formsmd.getMdText()

            # it:host implements risk:targetable, which is an edge n2 (entity:actor -(targeted)>)
            hostidx = text.index('<a id="dm-form-it-host"></a>')
            nexthead = text.index('<a id="dm-form-', hostidx + 1)
            hosttext = text[hostidx:nexthead]
            self.isin('**Target Edges:**', hosttext)
            # edges declared against risk:targetable keep showing the edge as
            # declared, not substituted with the matched form name
            self.isin('| `entity:actor` | `-(targeted)>` | `risk:targetable` |', hosttext)

            # it:app:yara:rule inherits from meta:rule, which is an edge n1 (meta:rule -(detects)>)
            ruleidx = text.index('<a id="dm-form-it-app-yara-rule"></a>')
            nexthead = text.index('<a id="dm-form-', ruleidx + 1)
            ruletext = text[ruleidx:nexthead]
            self.isin('**Source Edges:**', ruletext)
            self.isin('| `meta:rule` | `-(detects)>` | `meta:observable` |', ruletext)

    async def test_docmodelformsmd_no_poly(self):
        async with self.getTestCore() as core:
            text = (await s_autodoc.docModelFormsMd(core)).getMdText()

            # poly is how the model stores a prop type, and is never named to a user
            self.none(re.search(r'\bpoly\b', _stripTestPolyNames(text)))

            tfile = s_autodoc._TYPES_MD_FILE

            # a prop declared with a single type shows that type
            self.isin(f'| `:zone` | [`inet:fqdn`]({tfile}#dm-type-inet-fqdn) |', text)

            # a prop with several member types shows each of them
            self.isin(f'| `:key` | [`crypto:key:rsa`]({tfile}#dm-type-crypto-key-rsa) or '
                      f'[`crypto:key:dsa`]({tfile}#dm-type-crypto-key-dsa) or '
                      f'[`crypto:key:ecdsa`]({tfile}#dm-type-crypto-key-ecdsa) |', text)

            # a prop declared with an interface shows the interface
            self.isin(f'| `:issuer` | [`entity:actor`]({tfile}#dm-type-entity-actor) |', text)

            # an array prop with several member types
            self.isin(f'| `:ids` | array of [`it:mitre:attack:campaign:id`]({tfile}#dm-type-it-mitre-attack-campaign-id) or '
                      f'[`base:id`]({tfile}#dm-type-base-id) |', text)

    async def test_docmodeltypesmd_no_poly(self):
        async with self.getTestCore() as core:
            text = (await s_autodoc.docModelTypesMd(core)).getMdText()

            self.none(re.search(r'\bpoly\b', _stripTestPolyNames(text)))

            # an interface prop with several member types
            self.isin('- `:resolved` ([`ou:org`](#dm-type-ou-org) or [`ps:person`](#dm-type-ps-person)) - ', text)

            # a type which may be one of several types lists them rather than a base type
            self.isin('The `entity:individual` type may be any of the following types: '
                      '[`ps:person`](#dm-type-ps-person) or [`entity:contact`](#dm-type-entity-contact) or '
                      '[`inet:service:account`](#dm-type-inet-service-account).', text)

    async def test_docconfdefsmd(self):
        confdocs = await s_autodoc.docConfdefsMd('synapse.cortex.Cortex')
        text = confdocs.getMdText()
        self.isin('###', text)  # at least one h3-level conf entry heading
        self.isin('**Type**', text)

    async def test_docconfdefsmd_properties_and_negatives(self):
        confdocs = await s_autodoc.docConfdefsMd(
            'synapse.tests.test_lib_stormsvc.StormvarServiceCell')
        text = confdocs.getMdText()

        self.isin('### some:obj', text)
        self.isin('**Properties**', text)
        self.isin('The object expects the following properties', text)
        self.isin('```json', text)

        self.isin('### auth:passwd', text)
        self.isin('**Environment Variable**', text)
        self.isin('`SYN_STORMVARSERVICECELL_AUTH_PASSWD`', text)

        self.notin('`--mirror`', text)
        self.notin('SYN_STORMVARSERVICECELL_CELL_GUID', text)

    async def test_docconfdefsmd_extended_description(self):
        confdocs = await s_autodoc.docConfdefsMd(
            'synapse.tests.test_lib_autodoc._ExtendedDescConfCell')
        text = confdocs.getMdText()

        self.isin('This option has additional detail beyond the summary line.', text)

    async def test_docconfdefsmd_missing_confdefs_attr(self):
        with self.raises(s_exc.BadArg):
            await s_autodoc.docConfdefsMd('synapse.exc.SynErr')

    async def test_docapimd(self):
        apidocs = await s_autodoc.docApiMd('synapse.tests.test_lib_autodoc._FakeTelepathApi')
        text = apidocs.getMdText()

        # class-level docstring summary
        self.isin('A fake API class.', text)

        # methods are rendered in sorted order, each with its own heading + anchor
        idx_cancel = text.index('## cancel')
        idx_example = text.index('## example')
        self.lt(idx_cancel, idx_example)

        # self is stripped from the rendered signature
        self.isin('## cancel(iden, timeout=None)', text)
        self.isin('## get(sha256, *, offs=None)', text)
        self.notin('## get(self, sha256', text)

        # private methods are never documented, regardless of docstring
        self.notin('_private', text)
        self.notin('Not part of the public API', text)

        # methods defined in another module are left to that module's docs
        self.notin('getCellInfo', text)

        # Args section renders as a bullet list with type in parens
        self.isin('**Args**', text)
        self.isin('- **sha256** (*bytes*): The sha256 hash of the file in bytes.', text)
        self.isin('- **offs** (*int*): The offset to start reading from.', text)

        # Returns section renders without a bullet/bold parameter name
        self.isin('**Returns**', text)
        self.isin('*boolean*: True if the file is present; false otherwise.', text)

        # Yields section (async generator method) renders the same way as Returns
        self.isin('**Yields**', text)
        self.isin('*bytes*: Chunks of the file bytes.', text)

        # Raises section omits the type parens entirely
        self.isin('**Raises**', text)
        self.isin('- **synapse.exc.NoSuchFile**: If the file does not exist.', text)

        # a method with no docstring at all still gets a heading
        self.isin('## undocumented(x)', text)
        self.isin('No description available.', text)

        # a docstring with no recognized sections is rendered as a plain summary
        self.isin('No frills status, with no sections at all.', text)

        # an Examples section renders prose plus a fenced literal block
        self.isin('**Examples**', text)
        self.isin('Get the bytes from an Axon and process them:\n\n```python\nbuf = b\'\'\n'
                  'async for bytz in axon.get(sha256):\n    buf += bytz\n```', text)
        self.notin('> Get the bytes', text)

    async def test_docapimd_anchor_and_class_doc(self):
        apidocs = await s_autodoc.docApiMd('synapse.tests.test_lib_autodoc._FakeTelepathApi')
        text = apidocs.getMdText()

        self.isin('<a id="api-get"></a>', text)
        self.isin('<a id="api-has"></a>', text)

    async def test_docapimd_multiple_returns_types(self):
        apidocs = await s_autodoc.docApiMd('synapse.tests.test_lib_autodoc._FakeTelepathApi')
        text = apidocs.getMdText()

        # "bool, str: ..." has no parenthesized type, so the whole
        # "bool, str" label (spaces and all) is taken as the type.
        self.isin('*bool, str*: Whether the cancel request was successfully sent and a message.', text)

    async def test_docapimd_not_a_class(self):
        with self.raises(s_exc.BadArg):
            await s_autodoc.docApiMd('synapse.common.now')

    def test_stripselffromsignature_no_self(self):
        # a signature that never had "self" (e.g. a staticmethod) is returned unchanged
        self.eq('(x, y)', s_autodoc._stripSelfFromSignature('(x, y)'))
        self.eq('(x)', s_autodoc._stripSelfFromSignature('(self, x)'))
        self.eq('()', s_autodoc._stripSelfFromSignature('(self)'))

    async def test_processstormcmdsmd_and_modulesmd_perms_and_deprecated(self):
        ymlpath = s_t_files.getAssetPath('stormpkg/testpkg.yaml')
        pkgdef = s_common.yamlload(ymlpath)

        md = s_autodoc.MdHelp()
        await s_autodoc.processStormCmdsMd(md, 'foo', pkgdef.get('commands'))
        text = md.getMdText()

        exp = textwrap.dedent('''\
            The command is accessible to users with one or more of the following permissions:

            - `power-ups.testpkg.admin`
            - `power-ups.testpkg.user`
        ''').rstrip()
        self.isin(exp, text)

        # Regression: mdautodoc must not prepend a blank line after the ```text fence.
        self.notin('```text\n\n', text)
        # The command description must immediately follow the fence opener.
        self.isin('```text\ntestpkgcmd', text)

        md = s_autodoc.MdHelp()
        await s_autodoc.processStormModulesMd(md, 'foo', pkgdef.get('modules'))
        text = md.getMdText()

        self.isin('newp()', text)
        self.isin('`newp` has been deprecated and will be removed in version v2.300.4.', text)
        self.isin('Newp is no longer maintained. Use bar() instead.', text)

        # coverage for no apidefs
        md = s_autodoc.MdHelp()
        await s_autodoc.processStormModulesMd(md, 'foo', [])
        self.isin('This package does not export any Storm APIs.', md.getMdText())

    async def test_processstormmodulesmd_class(self):

        modules = [{
            'name': 'classmod',
            'storm': '',
            'apidefs': [
                {
                    'name': 'Tally',
                    'desc': 'Count things by key.',
                    'type': {
                        'type': 'class',
                        'args': [
                            {'name': 'name', 'type': 'str', 'desc': 'The name of the tally.'},
                            {'name': 'size', 'type': 'int', 'desc': 'The initial size.', 'default': 10},
                        ],
                        'methods': [
                            {
                                'name': 'add',
                                'desc': 'Count a key.',
                                'type': {
                                    'type': 'function',
                                    'args': [{'name': 'key', 'type': 'str', 'desc': 'The key to count.'}],
                                    'returns': {'type': 'null', 'desc': 'Returns nothing.'},
                                },
                            },
                            {
                                'name': 'keys',
                                'desc': 'The keys counted so far.',
                                'deprecated': {'eoldate': '2027-01-01', 'mesg': 'Use counts() instead.'},
                                'type': {
                                    'type': 'function',
                                    'returns': {'name': 'yields', 'type': 'str', 'desc': 'Yields each key.'},
                                },
                            },
                        ],
                    },
                },
                {
                    'name': 'open',
                    'desc': 'Open a tally.',
                    'type': {
                        'type': 'function',
                        'returns': {'type': 'Tally', 'desc': 'The tally.'},
                    },
                },
            ],
        }]

        # the pkgdef schema accepts a class apidef...
        pkgdef = {'name': 'classpkg', 'version': '0.0.1', 'modules': modules}
        s_schemas.reqValidPkgdef(pkgdef)

        md = s_autodoc.MdHelp()
        await s_autodoc.processStormModulesMd(md, 'foo', modules)
        text = md.getMdText()

        # the class heading carries its constructor signature, and its methods nest one level down
        self.isin('#### Tally(name, size=(10))', text)
        self.isin('Count things by key.', text)
        self.isin('- `name` (`str`): The name of the tally.', text)
        self.isin('##### add(key)', text)
        self.isin('- `key` (`str`): The key to count.', text)
        self.isin('##### keys()', text)
        self.isin('`keys` has been deprecated and will be removed on or after 2027-01-01.', text)
        self.isin('**Yields:**', text)

        # a function after the class is back at the module level
        self.isin('#### open()', text)

        # the class itself documents no returns
        clss = text.split('#### Tally(name, size=(10))', 1)[1]
        self.notin('**Returns:**', clss.split('##### add(key)', 1)[0])

        # ...and refuses a class without methods, a method which is itself a class, or a nested returns
        badclass = copy.deepcopy(modules)
        del badclass[0]['apidefs'][0]['type']['methods']
        with self.raises(s_exc.SchemaViolation) as cm:
            s_schemas.reqValidPkgdef({'name': 'classpkg', 'version': '0.0.1', 'modules': badclass})
        self.eq(cm.exception.get('mesg'), "data.modules[0].apidefs[0].type must contain ['methods'] properties")

        # a function error names the field, too
        badfunc = copy.deepcopy(modules)
        del badfunc[0]['apidefs'][1]['type']['returns']
        with self.raises(s_exc.SchemaViolation) as cm:
            s_schemas.reqValidPkgdef({'name': 'classpkg', 'version': '0.0.1', 'modules': badfunc})
        self.eq(cm.exception.get('mesg'), "data.modules[0].apidefs[1].type must contain ['returns'] properties")

        badfunc = copy.deepcopy(modules)
        badfunc[0]['apidefs'][1]['type']['type'] = 'newp'
        with self.raises(s_exc.SchemaViolation) as cm:
            s_schemas.reqValidPkgdef({'name': 'classpkg', 'version': '0.0.1', 'modules': badfunc})
        self.eq(cm.exception.get('mesg'), "data.modules[0].apidefs[1].type.type must be one of ['function']")

        badclass = copy.deepcopy(modules)
        badclass[0]['apidefs'][0]['type']['methods'][0]['type'] = {'type': 'class', 'methods': []}
        with self.raises(s_exc.SchemaViolation):
            s_schemas.reqValidPkgdef({'name': 'classpkg', 'version': '0.0.1', 'modules': badclass})

        badclass = copy.deepcopy(modules)
        badclass[0]['apidefs'][0]['type']['returns'] = {'type': 'null', 'desc': 'newp'}
        with self.raises(s_exc.SchemaViolation):
            s_schemas.reqValidPkgdef({'name': 'classpkg', 'version': '0.0.1', 'modules': badclass})

    async def test_docstormpkgmd(self):
        ymlpath = s_t_files.getAssetPath('stormpkg/testpkg.yaml')
        pkgdocs = await s_autodoc.docStormpkgMd(ymlpath)
        text = pkgdocs.getMdText()

        self.isin('# Storm Package: testpkg', text)

        # Dependencies, rendered as a markdown pipe table.
        self.isin('## Dependencies', text)
        self.isin('This package depends on the following packages.', text)
        self.isin('| Name | Version | Optional | Description |', text)
        self.isin('| synapse | >=3.0.0,<4.0.0 | no |  |', text)
        self.isin(
            '| testpkg-optdep | >=1.0.0,<2.0.0 | yes | Optional dependency used to enrich '
            'testpkg nodes with additional metadata. |', text)

        self.isin('This package implements the following Storm Commands.', text)
        self.isin('<a id="stormcmd-testpkg-testpkgcmd"></a>', text)
        self.isin('testpkgcmd does some stuff', text)

        self.isin('This package implements the following Storm Modules.', text)
        self.isin('<a id="stormmod-testpkg-apimod"></a>', text)
        self.notin('testmod', text)

        # modconf.endpoints, grouped by resolved base URL, at the bottom of
        # the doc, rendered as a markdown pipe table.
        self.isin('## Endpoints', text)
        self.isin('This package communicates with the following API endpoints.', text)
        self.isin('| Path | Description |', text)

        self.isin('### https://api.example.com', text)
        self.isin('| /v1/search | Run a search. |', text)

        self.isin('### https://enrich.example.com', text)
        self.isin('| /v1/enrich/{iden} | Enrich an item. |', text)

        self.isin('### (user-configured base URL)', text)
        self.isin('| /v1/noconf | An endpoint with no configured base. |', text)

        # coverage for no endpoints
        md = s_autodoc.MdHelp()
        await s_autodoc.processModEndpointsMd(md, 'foo', {})
        self.eq('', md.getMdText())

        # coverage for an endpoint with no desc
        md = s_autodoc.MdHelp()
        await s_autodoc.processModEndpointsMd(md, 'foo', {
            'nodesc': {'path': '/v1/nodesc'},
        })
        mdtext = md.getMdText()
        self.isin('| /v1/nodesc |  |', mdtext)

        # coverage for docStormpkgMd with no dependencies/commands/modules
        with self.getTestDir() as dirn:
            pkgpath = s_common.genpath(dirn, 'nodeps.yaml')
            s_common.yamlsave({'name': 'nodeps', 'version': '0.0.1'}, pkgpath)

            pkgdocs = await s_autodoc.docStormpkgMd(pkgpath)
            text = pkgdocs.getMdText()
            self.isin('# Storm Package: nodeps', text)
            self.notin('## Dependencies', text)
            self.notin('## Storm Commands', text)
            self.notin('## Storm Modules', text)
            self.notin('## Endpoints', text)

    async def test_docstormtypeslibsmd(self):
        libspage = await s_autodoc.docStormTypesLibsMd()
        libtext = libspage.getMdText()

        self.isin('# Storm Libraries', libtext)
        self.isin('$lib.', libtext)

    async def test_docstormtypesprimsmd(self):
        typespage = await s_autodoc.docStormTypesPrimsMd()
        typetext = typespage.getMdText()

        self.isin('# Storm Types', typetext)

    async def test_docstormtypes_cortex_registers(self):
        # A Cortex which embeds Storm libraries registers them by importing
        # their modules at its own module scope, so --cortex resolves the class
        # to get them into the registry. The page is then the whole Storm
        # surface of that Cortex: its own libraries AND the core ones.

        class TstExtLib(s_stormtypes.Lib):
            '''An embedded test lib.'''
            _storm_lib_path = ('tstext',)
            _storm_locals = (
                {'name': 'conn', 'desc': 'Open a connection.',
                 'type': {'type': 'function', '_funcname': '_methConn',
                          'args': (),
                          'returns': {'type': 'tstext:conn', 'desc': 'The connection.'}}},
                {'name': 'name', 'desc': 'Name the connection.',
                 'type': {'type': 'function', '_funcname': '_methName',
                          'args': (),
                          'returns': {'type': 'str', 'desc': 'The name.'}}},
            )

            async def _methConn(self):
                pass

            async def _methName(self):
                pass

        class TstExtType(s_stormtypes.Prim):
            '''An embedded test type.'''
            _storm_typename = 'tstext:conn'
            _storm_locals = ()

        reg = s_stormtypes.registry
        reg.registerLib(TstExtLib)
        reg.registerType(TstExtType)

        # the generator resolves these by name and reads their signature without
        # calling them, so exercise the bodies here rather than excluding them
        self.none(await TstExtLib._methConn(None))
        self.none(await TstExtLib._methName(None))

        try:
            libspage = await s_autodoc.docStormTypesLibsMd(cortex='synapse.cortex.Cortex')
            libtext = libspage.getMdText()

            self.isin('## $lib.tstext', libtext)
            self.isin('## $lib.time', libtext)

            # every documented type is linkable, core and embedded alike
            self.isin('[`tstext:conn`](stormtypes_prims.md#stormprims-tstext-conn-f527)', libtext)
            self.isin('[`str`](stormtypes_prims.md#stormprims-str-f527)', libtext)

            typespage = await s_autodoc.docStormTypesPrimsMd(cortex='synapse.cortex.Cortex')
            typetext = typespage.getMdText()

            self.isin('## tstext:conn', typetext)
            self.isin('## cronjob', typetext)

        finally:
            reg.delStormLib(('tstext',))
            reg.delStormType('TstExtType')

    async def test_cortex_edition_notes(self):
        # An item which is not part of every Cortex declares the edition that
        # provides it, and the reference marks it. A member with no edition of
        # its own inherits its parent's, since the nav lands a reader on a
        # member heading rather than the library's own.

        class TstEdLib(s_stormtypes.Lib):
            '''A test lib from another edition.'''
            _cortex_edition = 'Test Edition'
            _storm_lib_path = ('tsted',)
            _storm_locals = (
                {'name': 'thing', 'desc': 'Do the thing.',
                 'type': {'type': 'function', '_funcname': '_methThing',
                          'args': (),
                          'returns': {'type': 'str', 'desc': 'The thing.'}}},
            )

            async def _methThing(self):
                pass

        class TstEdType(s_stormtypes.Prim):
            '''A test type from another edition.'''
            _cortex_edition = 'Test Edition'
            _storm_typename = 'tsted:thing'
            _storm_locals = ()

        reg = s_stormtypes.registry
        reg.registerLib(TstEdLib)
        reg.registerType(TstEdType)

        # see test_docstormtypes_cortex_registers on why the body is called here
        self.none(await TstEdLib._methThing(None))

        try:
            libtext = (await s_autodoc.docStormTypesLibsMd()).getMdText()

            self.isin('> [!NOTE]\n> `$lib.tsted` is only available in Test Edition.', libtext)

            # the object's own note implies it for its members
            self.notin('`$lib.tsted.thing` is only available', libtext)

            # a library which declares no edition is left unmarked
            self.notin('`$lib.time` is only available', libtext)

            typetext = (await s_autodoc.docStormTypesPrimsMd()).getMdText()
            self.isin('> [!NOTE]\n> `tsted:thing` is only available in Test Edition.', typetext)

            # and the registry only carries the key for an item that set one
            libs = {'.'.join(d['path']): d for d in reg.getLibDocs()}
            self.eq('Test Edition', libs['lib.tsted'].get('edition'))
            self.none(libs['lib.time'].get('edition'))
            self.notin('edition', libs['lib.time'])

        finally:
            reg.delStormLib(('tsted',))
            reg.delStormType('TstEdType')

    async def test_stormcmd_edition_note(self):
        cdefs = (
            {'name': 'tsted.run', 'desc': 'Run it.', '_edition': 'Test Edition'},
            {'name': 'plain.run', 'desc': 'Run it plainly.'},
        )

        md = s_autodoc.MdHelp()
        await s_autodoc._renderStormCmdsMd(md, None, cdefs, 1)
        text = md.getMdText()

        self.isin('> [!NOTE]\n> `tsted.run` is only available in Test Edition.', text)
        self.notin('`plain.run` is only available', text)

    async def test_stormcmd_block_pkgname(self):
        cdefs = (
            {'name': 'tstext.run', 'desc': 'Run the test command.',
             'perms': (('tstext', 'run'),),
             'cmdargs': (('--name', {'help': 'A name.'}),)},
        )

        # a package reference namespaces a command's anchor with its package
        md = s_autodoc.MdHelp()
        await s_autodoc.processStormCmdsMd(md, 'tst:pkg', cdefs)
        text = md.getMdText()

        self.isin('<a id="stormcmd-tst-pkg-tstext-run"></a>', text)
        self.isin('### tstext.run', text)
        self.isin('Run the test command.', text)
        self.isin('- `tstext.run`', text)

        # ... while with no package there is nothing to namespace with
        md = s_autodoc.MdHelp()
        await s_autodoc._renderStormCmdsMd(md, None, cdefs, 1)
        self.isin('<a id="stormcmd-tstext-run"></a>', md.getMdText())
