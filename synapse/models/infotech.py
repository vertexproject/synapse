import copy
import string
import logging

import regex

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.chop as s_chop
import synapse.lib.layer as s_layer
import synapse.lib.types as s_types
import synapse.lib.scrape as s_scrape
import synapse.lib.version as s_version

logger = logging.getLogger(__name__)

# This is the regular expression pattern for CPE 2.2. It's kind of a hybrid
# between compatible binding and preferred binding. Differences are here:
# - Use only the list of percent encoded values specified by preferred binding.
#   This is to ensure it converts properly to CPE 2.3.
# - Add tilde (~) to the UNRESERVED list which removes the need to specify the
#   PACKED encoding specifically.
ALPHA = '[A-Za-z]'
DIGIT = '[0-9]'
UNRESERVED = r'[A-Za-z0-9\-\.\_~]'
SPEC1 = '%01'
SPEC2 = '%02'
# This is defined in the ABNF but not actually referenced
# SPECIAL = f'(?:{SPEC1}|{SPEC2})'
SPEC_CHRS = f'(?:{SPEC1}+|{SPEC2})'
PCT_ENCODED = '%(?:21|22|23|24|25|26|27|28|28|29|2a|2b|2c|2f|3a|3b|3c|3d|3e|3f|40|5b|5c|5d|5e|60|7b|7c|7d|7e)'
STR_WO_SPECIAL = f'(?:{UNRESERVED}|{PCT_ENCODED})*'
STR_W_SPECIAL = f'{SPEC_CHRS}? (?:{UNRESERVED}|{PCT_ENCODED})+ {SPEC_CHRS}?'
STRING = f'(?:{STR_W_SPECIAL}|{STR_WO_SPECIAL})'
REGION = f'(?:{ALPHA}{{2}}|{DIGIT}{{3}})'
LANGTAG = rf'(?:{ALPHA}{{2,3}}(?:\-{REGION})?)'
PART = '[hoa]?'
VENDOR = STRING
PRODUCT = STRING
VERSION = STRING
UPDATE = STRING
EDITION = STRING
LANG = f'{LANGTAG}?'
COMPONENT_LIST = f'''
    (?:
        {PART}:{VENDOR}:{PRODUCT}:{VERSION}:{UPDATE}:{EDITION}:{LANG} |
        {PART}:{VENDOR}:{PRODUCT}:{VERSION}:{UPDATE}:{EDITION} |
        {PART}:{VENDOR}:{PRODUCT}:{VERSION}:{UPDATE} |
        {PART}:{VENDOR}:{PRODUCT}:{VERSION} |
        {PART}:{VENDOR}:{PRODUCT} |
        {PART}:{VENDOR} |
        {PART}
    )
'''

cpe22_regex = regex.compile(f'cpe:/{COMPONENT_LIST}', regex.VERBOSE | regex.IGNORECASE)
cpe23_regex = regex.compile(s_scrape._cpe23_regex, regex.VERBOSE | regex.IGNORECASE)

def isValidCpe22(text):
    rgx = cpe22_regex.fullmatch(text)
    return rgx is not None

def isValidCpe23(text):
    rgx = cpe23_regex.fullmatch(text)
    return rgx is not None

def cpesplit(text):
    part = ''
    parts = []

    genr = iter(text)
    try:
        while True:

            c = next(genr)

            if c == '\\':
                c += next(genr)

            if c == ':':
                parts.append(part)
                part = ''
                continue

            part += c

    except StopIteration:
        parts.append(part)

    return [part.strip() for part in parts]

# Formatted String Binding characters that need to be escaped
FSB_ESCAPE_CHARS = [
    '!', '"', '#', '$', '%', '&', "'", '(', ')',
    '+', ',', '/', ':', ';', '<', '=', '>', '@',
    '[', ']', '^', '`', '{', '|', '}', '~',
    '\\', '?', '*'
]

FSB_VALID_CHARS = ['-', '.', '_']
FSB_VALID_CHARS.extend(string.ascii_letters)
FSB_VALID_CHARS.extend(string.digits)
FSB_VALID_CHARS.extend(FSB_ESCAPE_CHARS)

def fsb_escape(text):
    ret = ''
    if text in ('*', '-'):
        return text

    # Check validity of text first
    if (invalid := [char for char in text if char not in FSB_VALID_CHARS]):
        badchars = ', '.join(invalid)
        mesg = f'Invalid CPE 2.3 character(s) ({badchars}) detected.'
        raise s_exc.BadTypeValu(mesg=mesg, valu=text)

    textlen = len(text)

    for idx, char in enumerate(text):
        if char not in FSB_ESCAPE_CHARS:
            ret += char
            continue

        escchar = f'\\{char}'

        # The only character in the string
        if idx == 0 and idx == textlen - 1:
            ret += escchar
            continue

        # Handle the backslash as a special case
        if char == '\\':
            if idx == 0:
                # Its the first character and escaping another special character
                if text[idx + 1] in FSB_ESCAPE_CHARS:
                    ret += char
                else:
                    ret += escchar

                continue

            if idx == textlen - 1:
                # Its the last character and being escaped
                if text[idx - 1] == '\\':
                    ret += char
                else:
                    ret += escchar

                continue

            # The backslash is in the middle somewhere

            # It's already escaped or it's escaping a special char
            if text[idx - 1] == '\\' or text[idx + 1] in FSB_ESCAPE_CHARS:
                ret += char
                continue

            # Lone backslash, escape it and move on
            ret += escchar
            continue

        # First char, no look behind
        if idx == 0:
            # Escape the first character and go around
            ret += escchar
            continue

        escaped = text[idx - 1] == '\\'

        if not escaped:
            ret += escchar
            continue

        ret += char

    return ret

def fsb_unescape(text):
    ret = ''
    textlen = len(text)

    for idx, char in enumerate(text):
        # The last character so we can't look ahead
        if idx == textlen - 1:
            ret += char
            continue

        if char == '\\' and text[idx + 1] in FSB_ESCAPE_CHARS:
            continue

        ret += char

    return ret

# URI Binding characters that can be encoded in percent format
URI_PERCENT_CHARS = [
    # Do the percent first so we don't double encode by accident
    ('%25', '%'),
    ('%21', '!'), ('%22', '"'), ('%23', '#'), ('%24', '$'), ('%26', '&'), ('%27', "'"),
    ('%28', '('), ('%29', ')'), ('%2a', '*'), ('%2b', '+'), ('%2c', ','), ('%2f', '/'), ('%3a', ':'),
    ('%3b', ';'), ('%3c', '<'), ('%3d', '='), ('%3e', '>'), ('%3f', '?'), ('%40', '@'), ('%5b', '['),
    ('%5c', '\\'), ('%5d', ']'), ('%5e', '^'), ('%60', '`'), ('%7b', '{'), ('%7c', '|'), ('%7d', '}'),
    ('%7e', '~'),
]

def uri_quote(text):
    for (pct, char) in URI_PERCENT_CHARS:
        text = text.replace(char, pct)
    return text

def uri_unquote(text):
    # iterate backwards so we do the % last to avoid double unquoting
    # example: "%2521" would turn into "%21" which would then replace into "!"
    for (pct, char) in URI_PERCENT_CHARS[::-1]:
        text = text.replace(pct, char)
    return text

UNSPECIFIED = ('', '*')
def uri_pack(edition, sw_edition, target_sw, target_hw, other):
    # If the four extended attributes are unspecified, only return the edition value
    if (sw_edition in UNSPECIFIED and target_sw in UNSPECIFIED and target_hw in UNSPECIFIED and other in UNSPECIFIED):
        return edition

    ret = [edition, '', '', '', '']

    if sw_edition not in UNSPECIFIED:
        ret[1] = sw_edition

    if target_sw not in UNSPECIFIED:
        ret[2] = target_sw

    if target_hw not in UNSPECIFIED:
        ret[3] = target_hw

    if other not in UNSPECIFIED:
        ret[4] = other

    return '~' + '~'.join(ret)

def uri_unpack(edition):
    if edition.startswith('~') and edition.count('~') == 5:
        return edition[1:].split('~', 5)
    return None

class Cpe22Str(s_types.Str):
    '''
    CPE 2.2 Formatted String
    https://cpe.mitre.org/files/cpe-specification_2.2.pdf
    '''
    def postTypeInit(self):
        self.opts['lower'] = True
        s_types.Str.postTypeInit(self)
        self.setNormFunc(list, self._normPyList)
        self.setNormFunc(tuple, self._normPyList)

    async def _normPyStr(self, valu, opts):

        text = valu.lower()

        if text.startswith('cpe:/'):

            if not isValidCpe22(text):
                mesg = 'CPE 2.2 string appears to be invalid.'
                raise s_exc.BadTypeValu(mesg=mesg, valu=valu)

            parts = chopCpe22(text)
        elif text.startswith('cpe:2.3:'):

            if not isValidCpe23(text):
                mesg = 'CPE 2.3 string appears to be invalid.'
                raise s_exc.BadTypeValu(mesg=mesg, valu=valu)

            parts = cpesplit(text[8:])
        else:
            mesg = 'CPE 2.2 string is expected to start with "cpe:/"'
            raise s_exc.BadTypeValu(valu=valu, mesg=mesg)

        v2_2 = zipCpe22(parts)

        if not isValidCpe22(v2_2): # pragma: no cover
            mesg = 'CPE 2.2 string appears to be invalid.'
            raise s_exc.BadTypeValu(mesg=mesg, valu=valu)

        return v2_2, {}

    async def _normPyList(self, parts, opts):
        return zipCpe22(parts), {}

def zipCpe22(parts):
    parts = list(parts)
    while parts and parts[-1] in ('', '*'):
        parts.pop()
    text = ':'.join(parts[:7])
    return f'cpe:/{text}'

def chopCpe22(text):
    '''
    CPE 2.2 Formatted String
    https://cpe.mitre.org/files/cpe-specification_2.2.pdf
    '''
    if not text.startswith('cpe:/'): # pragma: no cover
        mesg = 'CPE 2.2 string is expected to start with "cpe:/"'
        raise s_exc.BadTypeValu(valu=text, mesg=mesg)

    _, text = text.split(':/', 1)
    parts = cpesplit(text)
    if len(parts) > 7:
        mesg = f'CPE 2.2 string has {len(parts)} parts, expected <= 7.'
        raise s_exc.BadTypeValu(valu=text, mesg=mesg)

    return parts

PART_IDX_PART = 0
PART_IDX_VENDOR = 1
PART_IDX_PRODUCT = 2
PART_IDX_VERSION = 3
PART_IDX_UPDATE = 4
PART_IDX_EDITION = 5
PART_IDX_LANG = 6
PART_IDX_SW_EDITION = 7
PART_IDX_TARGET_SW = 8
PART_IDX_TARGET_HW = 9
PART_IDX_OTHER = 10

class Cpe23Str(s_types.Str):
    '''
    CPE 2.3 Formatted String

    ::

        https://nvlpubs.nist.gov/nistpubs/Legacy/IR/nistir7695.pdf

        (Section 6.2)

        cpe:2.3: part : vendor : product : version : update : edition :
            language : sw_edition : target_sw : target_hw : other

        * = "any"
        - = N/A
    '''
    def postTypeInit(self):
        self.opts['lower'] = True
        s_types.Str.postTypeInit(self)

        self.cpe22 = self.modl.type('it:sec:cpe:v2_2')
        self.strtype = self.modl.type('str').clone({'lower': True})
        self.entname = self.modl.type('entity:name')

    async def _normPyStr(self, valu, opts):
        text = valu.lower()
        if text.startswith('cpe:2.3:'):

            # Validate the CPE 2.3 string immediately
            if not isValidCpe23(text):
                mesg = 'CPE 2.3 string appears to be invalid.'
                raise s_exc.BadTypeValu(mesg=mesg, valu=valu)

            parts = cpesplit(text[8:])
            if len(parts) > 11:
                mesg = f'CPE 2.3 string has {len(parts)} fields, expected up to 11.'
                raise s_exc.BadTypeValu(valu=valu, mesg=mesg)

            extsize = 11 - len(parts)
            parts.extend(['*' for _ in range(extsize)])

            v2_3 = 'cpe:2.3:' + ':'.join(parts)

            v2_2 = copy.copy(parts)
            for idx, part in enumerate(v2_2):
                if part == '*':
                    v2_2[idx] = ''
                    continue

                if idx in (PART_IDX_PART, PART_IDX_LANG) and part == '-':
                    v2_2[idx] = ''
                    continue

                part = fsb_unescape(part)
                v2_2[idx] = uri_quote(part)

            v2_2[PART_IDX_EDITION] = uri_pack(
                v2_2[PART_IDX_EDITION],
                v2_2[PART_IDX_SW_EDITION],
                v2_2[PART_IDX_TARGET_SW],
                v2_2[PART_IDX_TARGET_HW],
                v2_2[PART_IDX_OTHER]
            )

            v2_2 = zipCpe22(v2_2[:7])

            # Now validate the downconvert
            if not isValidCpe22(v2_2): # pragma: no cover
                mesg = 'Invalid CPE 2.3 to CPE 2.2 conversion.'
                raise s_exc.BadTypeValu(mesg=mesg, valu=valu, v2_2=v2_2)

            parts = [fsb_unescape(k) for k in parts]

        elif text.startswith('cpe:/'):

            # Validate the CPE 2.2 string immediately
            if not isValidCpe22(text):
                mesg = 'CPE 2.2 string appears to be invalid.'
                raise s_exc.BadTypeValu(mesg=mesg, valu=valu)

            v2_2 = text
            # automatically normalize CPE 2.2 format to CPE 2.3
            parts = chopCpe22(text)

            # Account for blank fields
            for idx, part in enumerate(parts):
                if not part:
                    parts[idx] = '*'

            extsize = 11 - len(parts)
            parts.extend(['*' for _ in range(extsize)])

            # URI bindings can pack extended attributes into the
            # edition field, handle that here.
            unpacked = uri_unpack(parts[PART_IDX_EDITION])
            if unpacked:
                (edition, sw_edition, target_sw, target_hw, other) = unpacked

                if edition:
                    parts[PART_IDX_EDITION] = edition
                else:
                    parts[PART_IDX_EDITION] = '*'

                if sw_edition:
                    parts[PART_IDX_SW_EDITION] = sw_edition

                if target_sw:
                    parts[PART_IDX_TARGET_SW] = target_sw

                if target_hw:
                    parts[PART_IDX_TARGET_HW] = target_hw

                if other:
                    parts[PART_IDX_OTHER] = other

            parts = [uri_unquote(part) for part in parts]

            # This feels a little uninuitive to escape parts for "escaped" and
            # unescape parts for "parts" but values in parts could be incorrectly
            # escaped or incorrectly unescaped so just do both.
            escaped = [fsb_escape(part) for part in parts]
            parts = [fsb_unescape(part) for part in parts]

            v2_3 = 'cpe:2.3:' + ':'.join(escaped)

            # Now validate the upconvert
            if not isValidCpe23(v2_3): # pragma: no cover
                mesg = 'Invalid CPE 2.2 to CPE 2.3 conversion.'
                raise s_exc.BadTypeValu(mesg=mesg, valu=valu, v2_3=v2_3)

        else:
            mesg = 'CPE 2.3 string is expected to start with "cpe:2.3:"'
            raise s_exc.BadTypeValu(valu=valu, mesg=mesg)

        styp = self.strtype.typehash

        subs = {
            'part': (styp, parts[PART_IDX_PART], {}),
            'vendor': (self.entname.typehash, parts[PART_IDX_VENDOR], {}),
            'product': (styp, parts[PART_IDX_PRODUCT], {}),
            'version': (styp, parts[PART_IDX_VERSION], {}),
            'update': (styp, parts[PART_IDX_UPDATE], {}),
            'edition': (styp, parts[PART_IDX_EDITION], {}),
            'language': (styp, parts[PART_IDX_LANG], {}),
            'sw_edition': (styp, parts[PART_IDX_SW_EDITION], {}),
            'target_sw': (styp, parts[PART_IDX_TARGET_SW], {}),
            'target_hw': (styp, parts[PART_IDX_TARGET_HW], {}),
            'other': (styp, parts[PART_IDX_OTHER], {}),
            'v2_2': (self.cpe22.typehash, v2_2, {}),
        }

        return v2_3, {'subs': subs}

class SemVer(s_types.Int):
    '''
    Provides support for parsing a semantic version string into a single
    sortable integer. Major, minor and patch levels are packed as 20-bit
    integers, followed by a 4-bit pre/release rank, so that integer ordering
    matches SemVer 2.0.0 precedence -- including that a final release sorts
    above its pre-releases (e.g. 1.0.0-alpha < 1.0.0-beta < 1.0.0-rc < 1.0.0).

    Only the pre-release *tier* (alpha/beta/rc vs release) participates in the
    ordering; intra-tier detail (e.g. -alpha.1 vs -alpha.2) and build metadata
    are not encoded, so those compare equal. A purely-numeric pre-release
    identifier (e.g. the 0.3.7 in 1.0.0-0.3.7) sorts below alpha, matching
    SemVer's rule that numeric identifiers rank below alphanumeric ones. A
    pre-release tag that isn't one of the recognized tiers still sorts as a
    pre-release, above rc rather than colliding with alpha (e.g. 1.0.0-z sorts
    above 1.0.0-rc but below 1.0.0). This type is an internal building block for
    it:version; PEP 440 concepts (epoch/dev/post) are intentionally handled by
    it:version, not here.
    '''
    _rankreprs = {
        s_version.RANK_DEV: 'dev',
        s_version.RANK_PRE_NUMERIC: 'numeric',
        s_version.RANK_ALPHA: 'alpha',
        s_version.RANK_BETA: 'beta',
        s_version.RANK_RC: 'rc',
        s_version.RANK_PRE_OTHER: 'other',
        s_version.RANK_POST: 'post',
    }

    def postTypeInit(self):
        s_types.Int.postTypeInit(self)
        # packVersionCore() has no epoch, so it fits U64. it:version's own
        # 'index' virt additionally carries epoch (via packVersionFull()) and
        # is sized U128 -- see ItVersion.postTypeInit's indextype.
        self.stortype = s_layer.STOR_TYPE_U64
        self.setNormFunc(str, self._normPyStr)
        self.setNormFunc(int, self._normPyInt)

    async def _normPyStr(self, valu, opts):
        valu = valu.strip()
        if not valu:
            raise s_exc.BadTypeValu(valu=valu, name=self.name,
                                    mesg='No text left after stripping whitespace')

        info = s_version.parseSemver(valu)
        if info is None:
            info = s_version.parseVersionParts(valu)
            if info is None:
                raise s_exc.BadTypeValu(valu=valu, name=self.name,
                                        mesg='Unable to parse string as a semver.')

        major = info.get('major')
        minor = info.get('minor', 0)
        patch = info.get('patch', 0)
        rank = s_version.semverRank(info.get('pre'))

        return s_version.packVersionCore(major, minor, patch, rank), {}

    async def _normPyInt(self, valu, opts):
        if valu < 0:
            raise s_exc.BadTypeValu(valu=valu, name=self.name,
                                    mesg='Cannot norm a negative integer as a semver.')
        if valu > s_version.mask60:
            raise s_exc.BadTypeValu(valu=valu, name=self.name,
                                    mesg='Cannot norm a integer larger than 1152921504606846975 as a semver.')
        # an integer input is a legacy packVersion() major.minor.patch value
        major, minor, patch = s_version.unpackVersion(valu)
        return s_version.packVersionCore(major, minor, patch), {}

    def repr(self, valu):
        major, minor, patch, rank = s_version.unpackVersionCore(valu)
        ret = f'{major}.{minor}.{patch}'
        if (tag := self._rankreprs.get(rank)) is not None:
            ret += f'-{tag}'
        return ret

class ItVersion(s_types.Str):
    '''
    A version string. The primary value is the full (unmodified) version string,
    so pre-release/build/PEP 440 metadata is always preserved. Ordered and range
    comparisons (<, >, <=, >=, range=) are version-aware: the storage type
    (StorTypeVers) lifts a coarse superset from a sortable-integer side index
    (encoding a PEP 440 subset of epoch/major/minor/patch/rank) and then refines
    each candidate against its real stored string via an exact
    packaging.version.Version comparison supplied by this type. Equality and
    membership (=, !=, in=, ~=, ^=) remain plain string comparisons on the full
    string.
    '''
    def postTypeInit(self):

        s_types.Str.postTypeInit(self)
        self.semver = self.modl.type('it:semver')

        # the coarse sortable version integer is indexed and lifted by
        # StorTypeVers via a dedicated side index; the string primary value is
        # the it:version value itself.
        self.stortype = s_layer.STOR_TYPE_VERS

        # an unsigned 128 bit int type used only to feed setVirtInfo (for the
        # internal '_index' virt) with a stortype; never exposed as a model type.
        self.indextype = self.modl.type('int').clone({'size': 16, 'signed': False})

        self.virtindx |= {
            'semver': 'semver',
        }

        self.virts |= {
            'semver': (self.semver, self._getSemVer),
        }

        self.setCmprCtor('>=', self._ctorCmprVerGe)
        self.setCmprCtor('<=', self._ctorCmprVerLe)
        self.setCmprCtor('>', self._ctorCmprVerGt)
        self.setCmprCtor('<', self._ctorCmprVerLt)
        self.setCmprCtor('range=', self._ctorCmprVerRange)

    async def getStorCmprs(self, cmpr, valu, virt=None):
        # version-aware ordered/range comparisons on the bare value pack a coarse
        # sortable-int bound plus a refine predicate into the cmprval; StorTypeVers
        # uses the bound for a coarse lift and the predicate to refine each
        # candidate against its real string. Strict >,< are widened to inclusive
        # >=,<= because the coarse int is non-injective (a strict lift could miss
        # true matches that share a coarse band); the refine removes the resulting
        # false positives. Everything else stays a plain string comparison.
        if virt is None and cmpr in ('>=', '<=', '>', '<', 'range='):
            refine = await self.getCmprCtor(cmpr)(valu)

            if cmpr == 'range=':
                minb = self._idxFromVer(self._reqVerParse(valu[0]))
                maxb = self._idxFromVer(self._reqVerParse(valu[1]))
                return (('range=', ((minb, maxb), refine), self.stortype),)

            bound = self._idxFromVer(self._reqVerParse(valu))
            widened = {'>': '>=', '<': '<='}.get(cmpr, cmpr)
            return ((widened, (bound, refine), self.stortype),)

        return await s_types.Str.getStorCmprs(self, cmpr, valu, virt=virt)

    def _verParse(self, valu):
        try:
            return s_version.parse(valu)
        except Exception:
            return None

    def _reqVerParse(self, valu):
        try:
            return s_version.parse(valu)
        except Exception:
            mesg = f'Invalid version for comparison: {s_common.trimText(repr(valu))}'
            raise s_exc.BadTypeValu(name=self.name, valu=valu, mesg=mesg) from None

    def _idxFromVer(self, ver):
        rel = list(ver.release) + [0, 0, 0]
        return s_version.packVersionFull(ver.epoch, rel[0], rel[1], rel[2], s_version.pep440Rank(ver))

    def getSortKey(self, valu, virts=None, reverse=False):
        # some runt props (such as syn:cmd:deprecated:version) carry an unnormalized
        # packVersion() int rather than a version string. Those are already sortable,
        # so use them as-is rather than re-parsing them as a version string.
        if not isinstance(valu, str):
            return valu

        # order by the same coarse sortable integer that StorTypeVers indexes, so
        # min/max agree with the ordered comparisons. The '_index' virt is used when
        # present to avoid re-parsing; a value which does not parse has no ordering.
        if virts is not None and (indx := virts.get('_index')) is not None:
            return indx[0]

        if (ver := self._verParse(valu)) is None:
            return s_common.novalu

        return self._idxFromVer(ver)

    def _getSemVer(self, valu):

        if (virts := valu[2]) is None:
            return None

        if (semv := virts.get('semver')) is None: # pragma: no cover
            return None

        return semv[0]

    async def _ctorCmprVerGe(self, text):
        rhs = self._reqVerParse(text)
        async def cmpr(valu):
            ver = self._verParse(valu)
            return ver is not None and ver >= rhs
        return cmpr

    async def _ctorCmprVerLe(self, text):
        rhs = self._reqVerParse(text)
        async def cmpr(valu):
            ver = self._verParse(valu)
            return ver is not None and ver <= rhs
        return cmpr

    async def _ctorCmprVerGt(self, text):
        rhs = self._reqVerParse(text)
        async def cmpr(valu):
            ver = self._verParse(valu)
            return ver is not None and ver > rhs
        return cmpr

    async def _ctorCmprVerLt(self, text):
        rhs = self._reqVerParse(text)
        async def cmpr(valu):
            ver = self._verParse(valu)
            return ver is not None and ver < rhs
        return cmpr

    async def _ctorCmprVerRange(self, vals):
        if not isinstance(vals, (list, tuple)) or len(vals) != 2:
            mesg = f'Range comparison requires a 2-tuple: {s_common.trimText(repr(vals))}'
            raise s_exc.BadTypeValu(name=self.name, valu=vals, mesg=mesg)

        minv = self._reqVerParse(vals[0])
        maxv = self._reqVerParse(vals[1])
        async def cmpr(valu):
            ver = self._verParse(valu)
            return ver is not None and minv <= ver <= maxv
        return cmpr

    async def _normPyStr(self, valu, opts):

        norm, info = await s_types.Str._normPyStr(self, valu, opts)

        try:
            semv, semvinfo = await self.semver.norm(norm)
            subs = info.setdefault('subs', {})
            subs['semver'] = (self.semver.typehash, semv, semvinfo)
            self.setVirtInfo(info, 'semver', semv, self.semver, semvinfo)
        except s_exc.BadTypeValu:
            # It's ok for a version to not be semver compatible.
            pass

        # '_index' is an internal, underscore-prefixed virt: the coarse sortable
        # version integer. StorTypeVers reads it in _editPropSet/_editPropDel to
        # populate its side index. The '_' prefix keeps it out of the generic
        # per-virt packer (StorTypePoly.getVirtIndxVals skips '_' names), and it
        # is intentionally absent from virts/virtindx so it is neither
        # deref-able nor documented -- comparison is transparent on the bare value.
        if (ver := self._verParse(norm)) is not None:
            self.setVirtInfo(info, '_index', self._idxFromVer(ver), self.indextype)

        return norm, info


loglevels = (
    (10, 'debug'),
    (20, 'info'),
    (30, 'notice'),
    (40, 'warning'),
    (50, 'err'),
    (60, 'crit'),
    (70, 'alert'),
    (80, 'emerg'),
)

tlplevels = (
    (10, 'clear'),
    (20, 'green'),
    (30, 'amber'),
    (40, 'amber-strict'),
    (50, 'red'),
)

suslevels = (
    (10, 'benign'),
    (20, 'unknown'),
    (30, 'suspicious'),
    (40, 'malicious'),
)

versionedreported = (
    {'name': 'by reporter, id, and version', 'props': ('reporter:name', 'id', 'version')},
    {'name': 'by reporter, name, and version', 'props': ('reporter:name', 'name', 'version')},
    {'name': 'by reporter and id', 'props': ('reporter:name', 'id'), 'unsets': ('version',)},
    {'name': 'by reporter and name', 'props': ('reporter:name', 'name'), 'unsets': ('version',)},
)

modeldefs = (
    {
        'types': (
            ('it:semver', (None, {'ctor': 'synapse.models.infotech.SemVer'}), {
                'doc': 'Semantic Version type.'}),

            ('it:version', (None, {'ctor': 'synapse.models.infotech.ItVersion'}), {
                'virts': (
                    ('semver', ('it:semver', {}), {
                        'computed': True,
                        'doc': 'The semver value if the version string is compatible.'}),
                ),
                'doc': 'A version string.'}),

            ('it:sec:cpe', (None, {'ctor': 'synapse.models.infotech.Cpe23Str'}), {
                'props': (
                    ('v2_2', ('it:sec:cpe:v2_2', {}), {
                        'doc': 'The CPE 2.2 string which is equivalent to the primary property.'}),

                    ('part', ('str:lower', {}), {
                        'computed': True,
                        'doc': 'The "part" field from the CPE 2.3 string.'}),

                    ('vendor', ('entity:name', {}), {
                        'computed': True,
                        'doc': 'The "vendor" field from the CPE 2.3 string.'}),

                    ('product', ('str:lower', {}), {
                        'computed': True,
                        'doc': 'The "product" field from the CPE 2.3 string.'}),

                    ('version', ('str:lower', {}), {
                        'computed': True,
                        'doc': 'The "version" field from the CPE 2.3 string.'}),

                    ('update', ('str:lower', {}), {
                        'computed': True,
                        'doc': 'The "update" field from the CPE 2.3 string.'}),

                    ('edition', ('str:lower', {}), {
                        'computed': True,
                        'doc': 'The "edition" field from the CPE 2.3 string.'}),

                    ('language', ('str:lower', {}), {
                        'computed': True,
                        'doc': 'The "language" field from the CPE 2.3 string.'}),

                    ('sw_edition', ('str:lower', {}), {
                        'computed': True,
                        'doc': 'The "sw_edition" field from the CPE 2.3 string.'}),

                    ('target_sw', ('str:lower', {}), {
                        'computed': True,
                        'doc': 'The "target_sw" field from the CPE 2.3 string.'}),

                    ('target_hw', ('str:lower', {}), {
                        'computed': True,
                        'doc': 'The "target_hw" field from the CPE 2.3 string.'}),

                    ('other', ('str:lower', {}), {
                        'computed': True,
                        'doc': 'The "other" field from the CPE 2.3 string.'}),
                ),
                'doc': 'A NIST CPE 2.3 Formatted String.'}),

            ('it:sec:cpe:v2_2', (None, {'ctor': 'synapse.models.infotech.Cpe22Str'}), {
                'doc': 'A NIST CPE 2.2 Formatted String.'}),

            ('it:hostname', ('base:name', {}), {
                'template': {'title': 'hostname'},
                'interfaces': (
                    ('meta:observable', {}),
                ),
                'props': (),
                'doc': 'The name of a host or system.'}),

            ('it:host', ('guid', {}), {
                'template': {'title': 'host'},
                'interfaces': (
                    ('it:component', {}),
                    ('risk:targetable', {}),
                ),
                'props': (
                    ('name', ('it:hostname', {}), {
                        'doc': 'The name of the host or system.'}),

                    ('desc', ('text', {}), {
                        'doc': 'A free-form description of the host.'}),

                    ('ip', ('inet:ip', {}), {
                        'doc': 'The last known IP address for the host.'}),

                    ('os', ('it:software', {}), {
                        'doc': 'The operating system of the host.'}),

                    ('os:name', ('it:softwarename', {}), {
                        'doc': 'A software product name for the host operating system. Used for entity resolution.'}),

                    ('operator', ('entity:contact', {}), {
                        'doc': 'The operator of the host.'}),

                    ('org', ('ou:org', {}), {
                        'doc': 'The org that operates the given host.'}),

                    ('domain', ('inet:service:platform', {}), {
                        'doc': 'The authentication domain that the host is a member of.'}),

                    ('id', ('base:id', {}), {
                        'doc': 'An external identifier for the host.'}),

                    ('identifiers', ('it:host:identifier', {}), {
                        'array': {},
                        'doc': 'Additional identifiers for the host.'}),

                    ('keyboard:layout', ('base:name', {}), {
                        'doc': 'The primary keyboard layout configured on the host.'}),

                    ('keyboard:language', ('lang:language', {}), {
                        'doc': 'The primary keyboard input language configured on the host.'}),

                    ('image', ('it:software:image', {}), {
                        'doc': 'The container image or OS image running on the host.'}),
                ),
                'doc': 'A GUID that represents a host or system.'}),

            ('it:physical:host', ('it:host', {}), {
                'template': {'title': 'host'},
                'interfaces': (
                    ('phys:object', {}),
                    ('biz:manufactured', {}),
                ),
                'props': (),
                'doc': 'A host which consists of dedicated physical hardware.'}),

            ('it:virtual:host', ('it:host', {}), {
                'template': {'title': 'virtual host'},
                'props': (
                    ('parent', ('it:host', {}), {
                        'doc': 'The host which runs the {title}.'}),
                ),
                'doc': 'A host which runs as a virtualized instance.'}),

            ('it:cloud:host', ('it:virtual:host', {}), {
                'template': {'title': 'cloud host'},
                'interfaces': (
                    ('inet:service:object', {}),
                ),
                'props': (),
                'doc': 'A virtual host instance which runs within a cloud service platform.'}),

            ('it:log:event:type:taxonomy', ('taxonomy', {}), {
                'interfaces': (
                    ('meta:taxonomy', {}),
                ),
                'props': (),
                'doc': 'A hierarchical taxonomy of log event types.'}),

            ('it:log:event', ('guid', {}), {
                'template': {'title': 'log event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'service:platform::name'}},
                        {'type': 'prop', 'opts': {'name': 'mesg'}},
                    ),
                },
                'props': (
                    ('mesg', ('text', {}), {
                        'doc': 'The log message text.'}),

                    ('type', ('it:log:event:type:taxonomy', {}), {
                        'ex': 'windows.eventlog.securitylog',
                        'doc': 'The type of log event.'}),

                    ('severity', ('it:log:severity', {}), {
                        'doc': 'A log level integer that increases with severity.'}),

                    ('data', ('data', {}), {
                        'doc': 'A raw JSON record of the log event.'}),

                    ('id', ('base:id', {}), {
                        'doc': 'An external id that uniquely identifies this log entry.'}),

                    ('host:name', ('it:hostname', {}), {
                        'doc': 'The name of the host which generated the log event.'}),

                    ('product', ('it:software', {}), {
                        'doc': 'The software which produced the log entry.'}),

                    ('service:platform', ('inet:service:platform', {}), {
                        'doc': 'The service platform which generated the log event.'}),

                    ('service:account', ('inet:service:account', {}), {
                        'doc': 'The service account which generated the log event.'}),
                ),
                'doc': 'A GUID representing an individual log event.'}),

            ('it:log:severity', ('int', {'enums': loglevels}), {
                'doc': 'A log severity level.'}),

            ('it:network', ('guid', {}), {
                'interfaces': (
                    ('meta:havable', {}),
                ),
                'props': (
                    ('name', ('base:name', {}), {
                        'doc': 'The name of the network.'}),

                    ('desc', ('text', {}), {
                        'doc': 'A brief description of the network.'}),

                    ('type', ('it:network:type:taxonomy', {}), {
                        'doc': 'The type of network.'}),

                    ('period', ('ival', {}), {
                        'doc': 'The period when the network existed.'}),

                    ('net', ('inet:net', {}), {
                        'doc': 'The optional contiguous IP address range of this network.'}),

                    ('dns:resolvers', ('inet:server', {}), {
                        'array': {'sorted': False, 'uniq': False},
                        'doc': 'An array of DNS servers configured to resolve requests for hosts on the network.'})
                ),
                'doc': 'A GUID that represents a logical network.'}),

            ('it:network:type:taxonomy', ('taxonomy', {}), {
                'interfaces': (
                    ('meta:taxonomy', {}),
                ),
                'props': (),
                'doc': 'A hierarchical taxonomy of network types.'}),

            ('it:host:account', ('guid', {}), {
                'props': (
                    ('id', ('base:id', {}), {
                        'doc': 'The unique OS specific identifier for the account.'}),

                    ('username', ('entity:name', {}), {
                        'doc': 'The username associated with the account.'}),

                    ('period', ('ival', {}), {
                        'doc': 'The period where the account existed.'}),

                    ('profile', ('entity:contact', {}), {
                        'doc': 'Current contact information for the account.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host where the account is registered.'}),

                    ('service:account', ('inet:service:account', {}), {
                        'doc': 'The optional service account which the local account maps to.'}),

                    ('home', ('file:path', {}), {
                        'doc': "The path to the account's home directory."}),
                ),
                'doc': 'A local account on a host.'}),

            ('it:host:posix:account', ('it:host:account', {}), {
                'props': (
                    ('id', ('it:os:posix:id', {}), {
                        'ex': '1001',
                        'doc': 'The POSIX user ID of the account.'}),

                    ('gid', ('it:os:posix:id', {}), {
                        'ex': '1001',
                        'doc': 'The primary group ID of the account.'}),

                    ('gecos', ('title', {}), {
                        'doc': 'The GECOS field for the account.'}),

                    ('shell', ('file:path', {}), {
                        'ex': '/bin/bash',
                        'doc': "The path to the account's default shell."}),
                ),
                'doc': 'A POSIX account on a host.'}),

            ('it:host:windows:account', ('it:host:account', {}), {
                'props': (
                    ('id', ('it:os:windows:sid', {}), {
                        'doc': 'The Microsoft Windows Security Identifier of the account.'}),
                ),
                'doc': 'A Windows account on a host.'}),

            ('it:host:group', ('guid', {}), {
                'props': (
                    ('id', ('base:id', {}), {
                        'doc': 'The unique OS specific identifier for the group.'}),

                    ('name', ('base:name', {}), {
                        'doc': 'The name of the group.'}),

                    ('desc', ('text', {}), {
                        'doc': 'A brief description of the group.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host where the group was created.'}),

                    ('service:role', ('inet:service:role', {}), {
                        'doc': 'The optional service role which the local group maps to.'}),
                ),
                'doc': 'A local group on a host.'}),

            ('it:host:posix:group', ('it:host:group', {}), {
                'props': (
                    ('id', ('it:os:posix:id', {}), {
                        'ex': '1001',
                        'doc': 'The POSIX ID of the group.'}),
                ),
                'doc': 'A POSIX group on a host.'}),

            ('it:host:windows:group', ('it:host:group', {}), {
                'props': (
                    ('id', ('it:os:windows:sid', {}), {
                        'doc': 'The Microsoft Windows Security Identifier of the group.'}),
                ),
                'doc': 'A Windows group on a host.'}),

            ('it:host:group:membership', ('guid', {}), {
                'props': (
                    ('member', (('it:host:account', {}), ('it:host:group', {})), {
                        'doc': 'The account or group that was a member of the group.'}),

                    ('group', ('it:host:group', {}), {
                        'doc': 'The group which had the member.'}),

                    ('period', ('ival', {}), {
                        'doc': 'The time period where the membership was active.'}),
                ),
                'doc': 'A host account or group being a member of a host group during a period.'}),

            ('it:host:login', ('guid', {}), {
                'template': {'title': 'host login'},
                'interfaces': (
                    ('inet:proto:login', {}),
                ),
                'props': (

                    ('account', ('it:host:account', {}), {
                        'doc': 'The account that logged in.'}),
                ),
                'doc': 'A login event on a host.'}),

            ('it:host:session', ('guid', {}), {
                'template': {'title': 'host login session'},
                'interfaces': (
                    ('inet:proto:session', {}),
                ),
                'props': (

                    ('account', ('it:host:account', {}), {
                        'doc': 'The account whose {title} this is.'}),
                ),
                'doc': 'An authenticated session on a host.'}),

            ('it:host:hosted:url', ('comp', {'fields': (('host', 'it:host'), ('url', 'inet:url'))}), {
                'template': {'title': 'host at this URL'},
                'interfaces': (
                    ('meta:observable', {}),
                ),
                'props': (
                    ('host', ('it:host', {}), {
                        'computed': True,
                        'doc': 'Host serving a url.'}),

                    ('url', ('inet:url', {}), {
                        'computed': True,
                        'doc': 'URL available on the host.'}),
                ),
                'doc': 'A URL hosted on or served by a specific host.'}),

            ('it:exec:screenshot', ('guid', {}), {
                'template': {'title': 'screenshot event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'image::sha256'}},
                    ),
                },
                'props': (
                    ('image', ('file:bytes', {}), {
                        'doc': 'The image file.'}),

                    ('desc', ('text', {}), {
                        'doc': 'A brief description of the screenshot.'})
                ),
                'doc': 'A screenshot of a host.'}),

            ('it:host:telem', ('guid', {}), {
                'template': {'title': 'telemetry sample'},
                'interfaces': (
                    ('it:host:event', {}),
                    ('geo:locatable', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'place:country:code'}},
                        {'type': 'prop', 'opts': {'name': 'place:latlong'}},
                    ),
                },
                'props': (

                    ('request', ('inet:proto:request', {}), {
                        'doc': 'The request that the telemetry was extracted from.'}),

                    # interface data
                    ('nic', ('it:nic', {}), {
                        'doc': 'The NIC associated with the telemetry sample.'}),

                    ('nic:link', ('inet:data:link', {}), {
                        'doc': 'The data link associated with the telemetry sample.'}),

                    ('nic:mac', ('inet:mac', {}), {
                        'doc': 'The MAC address of the device associated with the telemetry sample.'}),

                    ('nic:ip', ('inet:ip', {}), {
                        'doc': 'The IP address of the device associated with the telemetry sample.'}),

                    # User related data
                    ('contact', ('entity:contact', {}), {
                        'doc': 'The contact information associated with the telemetry sample.'}),

                    ('contact:name', ('entity:name', {}), {
                        'doc': 'The user name associated with the telemetry sample.'}),

                    ('contact:email', ('inet:email', {}), {
                        'doc': 'The email address associated with the telemetry sample.'}),

                    ('contact:phone', ('tel:phone', {}), {
                        'doc': 'The phone number of the device associated with the telemetry sample.'}),

                    ('contact:identifiers', ('entity:identifier', {}), {
                        'array': {},
                        'doc': 'Identifiers associated with the telemetry sample.'}),

                    ('account', (
                            ('inet:service:account', {}),
                            ('it:host:account', {}),
                        ), {
                        'doc': 'The service or host account associated with the telemetry sample.'}),

                    # reporting related data
                    ('app', ('it:software', {}), {
                        'doc': 'The app used to report the telemetry sample.'}),
                ),
                'doc': 'A telemetry measurement taken from a host.'}),

           ('it:sec:cve', ('base:id', {'upper': True, 'replace': s_chop.unicode_dashes_replace,
                                   'regex': r'(?i)^CVE-[0-9]{4}-[0-9]{4,}$'}), {
               'ex': 'CVE-2012-0158',
               'props': (),
               'doc': 'A vulnerability as designated by a Common Vulnerabilities and Exposures (CVE) number.'}),


            ('it:sec:cwe', ('base:id', {'regex': r'^CWE-[0-9]{1,8}$'}), {
                'ex': 'CWE-120',
                'template': {'title': 'CWE'},
                'interfaces': (
                    ('meta:observable', {}),
                ),
                'props': (
                    ('name', ('title', {}), {
                        'doc': 'The CWE name.',
                        'ex': 'Buffer Copy without Checking Size of Input (Classic Buffer Overflow)'}),

                    ('desc', ('text', {}), {
                        'doc': 'The CWE description field.'}),

                    ('url', ('inet:url', {}), {
                        'doc': 'A URL linking this CWE to a full description.'}),

                    ('parents', ('it:sec:cwe', {}), {
                        'array': {'split': ','},
                        'doc': 'An array of ChildOf CWE Relationships.'}),
                ),
                'doc': 'NIST NVD Common Weaknesses Enumeration Specification.'}),

            ('it:sec:tlp', ('int', {'enums': tlplevels}), {
                'doc': 'The US CISA Traffic-Light-Protocol used to designate information sharing boundaries.',
                'ex': 'green'}),

            ('it:sec:metrics', ('guid', {}), {
                'props': (
                    ('org', ('ou:org', {}), {
                        'doc': 'The organization whose security program is being measured.'}),

                    ('org:name', ('entity:name', {}), {
                        'doc': 'The organization name. Used for entity resolution.'}),

                    ('org:fqdn', ('inet:fqdn', {}), {
                        'doc': 'The organization FQDN. Used for entity resolution.'}),

                    ('period', ('ival', {}), {
                        'doc': 'The time period used to compute the metrics.'}),

                    ('alerts:meantime:triage', ('duration', {}), {
                        'doc': 'The mean time to triage alerts generated within the time period.'}),

                    ('alerts:count', ('int', {}), {
                        'doc': 'The total number of alerts generated within the time period.'}),

                    ('alerts:falsepos', ('int', {}), {
                        'doc': 'The number of alerts generated within the time period that were determined to be false positives.'}),

                    ('assets:hosts', ('int', {}), {
                        'doc': 'The total number of hosts within scope for the information security program.'}),

                    ('assets:users', ('int', {}), {
                        'doc': 'The total number of users within scope for the information security program.'}),

                    ('assets:vulns:count', ('int', {}), {
                        'doc': 'The number of asset vulnerabilities being tracked at the end of the time period.'}),

                    ('assets:vulns:preexisting', ('int', {}), {
                        'doc': 'The number of asset vulnerabilities being tracked at the beginning of the time period.'}),

                    ('assets:vulns:discovered', ('int', {}), {
                        'doc': 'The number of asset vulnerabilities discovered during the time period.'}),

                    ('assets:vulns:mitigated', ('int', {}), {
                        'doc': 'The number of asset vulnerabilities mitigated during the time period.'}),

                    ('assets:vulns:meantime:mitigate', ('duration', {}), {
                        'doc': 'The mean time to mitigate for vulnerable assets mitigated during the time period.'}),
                ),
                'doc': "A node used to track metrics of an organization's infosec program."}),

            ('it:sec:vuln:scan', ('guid', {}), {
                'props': (
                    ('time', ('time', {}), {
                        'doc': 'The time that the scan was started.'}),

                    ('desc', ('text', {}), {
                        'doc': 'Description of the scan and scope.'}),

                    ('id', ('base:id', {}), {
                        'doc': 'An externally generated ID for the scan.'}),

                    ('ext:url', ('inet:url', {}), {
                        'doc': 'An external URL which documents the scan.'}),

                    ('software', ('it:software', {}), {
                        'doc': 'The scanning software used.'}),

                    ('software:name', ('it:softwarename', {}), {
                        'doc': 'The name of the scanner software.'}),

                    ('operator', ('entity:contact', {}), {
                        'doc': 'Contact information for the scan operator.'}),
                ),
                'doc': "An instance of running a vulnerability scan."}),

            ('it:sec:vuln:scan:result', ('guid', {}), {
                'props': (
                    ('scan', ('it:sec:vuln:scan', {}), {
                        'doc': 'The scan that discovered the vulnerability in the asset.'}),

                    ('vuln', ('risk:vuln', {}), {
                        'doc': 'The vulnerability detected in the asset.'}),

                    ('asset', ('risk:exploitable', {}), {
                        'doc': 'The node which is vulnerable.'}),

                    ('desc', ('text', {}), {
                        'doc': 'A description of the vulnerability and how it was detected in the asset.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time that the scan result was produced.'}),

                    ('id', ('base:id', {}), {
                        'doc': 'An externally generated ID for the scan result.'}),

                    ('ext:url', ('inet:url', {}), {
                        'doc': 'An external URL which documents the scan result.'}),

                    ('mitigation', ('meta:technique', {}), {
                        'doc': 'The mitigation used to address this asset vulnerability.'}),

                    ('mitigated', ('time', {}), {
                        'doc': 'The time that the vulnerability in the asset was mitigated.'}),

                    ('priority', ('meta:score', {}), {
                        'doc': 'The priority of mitigating the vulnerability.'}),

                    ('severity', ('meta:score', {}), {
                        'doc': 'The severity of the vulnerability in the asset. Use "none" for no vulnerability discovered.'}),
                ),
                'doc': "A vulnerability scan result for an asset."}),

            ('it:mitre:attack:group:id', ('base:id', {'regex': r'^G[0-9]{4}$'}), {
                'interfaces': (('entity:identifier', {}),),
                'props': (),
                'doc': 'A MITRE ATT&CK Group ID.',
                'ex': 'G0100',
            }),

            ('it:mitre:attack:tactic:id', ('base:id', {'regex': r'^TA[0-9]{4}$'}), {
                'props': (),
                'doc': 'A MITRE ATT&CK Tactic ID.',
                'ex': 'TA0040',
            }),

            ('it:mitre:attack:technique:id', ('base:id', {'regex': r'^T[0-9]{4}(\.[0-9]{3})?$'}), {
                'props': (),
                'doc': 'A MITRE ATT&CK Technique ID.',
                'ex': 'T1548',
            }),

            ('it:mitre:attack:mitigation:id', ('base:id', {'regex': r'^M[0-9]{4}$'}), {
                'props': (),
                'doc': 'A MITRE ATT&CK Mitigation ID.',
                'ex': 'M1036',
            }),

            ('it:mitre:attack:software:id', ('base:id', {'regex': r'^S[0-9]{4}$'}), {
                'props': (),
                'doc': 'A MITRE ATT&CK Software ID.',
                'ex': 'S0154',
            }),

            ('it:mitre:attack:campaign:id', ('base:id', {'regex': r'^C[0-9]{4}$'}), {
                'props': (),
                'doc': 'A MITRE ATT&CK Campaign ID.',
                'ex': 'C0028',
            }),

            ('it:dev:function', ('guid', {}), {
                'props': (
                    ('id', ('base:id', {}), {
                        'doc': 'An identifier for the function.'}),

                    ('name', ('it:dev:str', {}), {
                        'doc': 'The name of the function.'}),

                    ('desc', ('text', {}), {
                        'doc': 'A description of the function.'}),

                    ('impcalls', ('str:lower', {}), {
                        'array': {},
                        'doc': 'Calls to imported library functions within the scope of the function.'}),

                    ('strings', ('it:dev:str', {}), {
                        'array': {},
                        'doc': 'An array of strings referenced within the function.'}),
                ),
                'doc': 'A function defined by code.'}),

            ('it:dev:function:sample', ('guid', {}), {
                'interfaces': (
                    ('file:mime:meta', {'template': {'metadata': 'function'}}),
                ),
                'props': (
                    ('file', ('file:bytes', {}), {
                        'doc': 'The file which contains the function.'}),

                    ('function', ('it:dev:function', {}), {
                        'doc': 'The function contained within the file.'}),

                    ('va', ('int', {}), {
                        'doc': 'The virtual address of the first codeblock of the function.'}),

                    ('complexity', ('meta:score', {}), {
                        'doc': 'The complexity of the function.'}),

                    ('calls', ('it:dev:function:sample', {}), {
                        'array': {},
                        'doc': 'Other function calls within the scope of the function.'}),
                ),
                'doc': 'An instance of a function in an executable.'}),

            ('it:dev:str', ('str', {'strip': False}), {
                'template': {'title': 'string'},
                'interfaces': (
                    ('meta:usable', {}),
                    ('meta:observable', {}),
                ),
                'props': (),
                'doc': 'A developer selected string.'}),

            ('it:dev:int', ('int', {}), {
                'props': (),
                'doc': 'A developer selected integer constant.'}),

            ('it:os:windows:registry:key', ('str', {}), {
                'template': {'title': 'registry key'},
                'interfaces': (
                    ('meta:observable', {}),
                ),
                'ex': 'HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run',
                'props': (
                    ('parent', ('it:os:windows:registry:key', {}), {
                        'doc': 'The parent key.'}),
                ),
                'doc': 'A Windows registry key.'}),

            ('it:os:windows:registry:entry', ('guid', {}), {
                'template': {'title': 'registry entry'},
                'interfaces': (
                    ('meta:observable', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'key'}},
                        {'type': 'prop', 'opts': {'name': 'name'}},
                        {'type': 'prop', 'opts': {'name': 'value'}},
                    ),
                },
                'props': (
                    ('key', ('it:os:windows:registry:key', {}), {
                        'doc': 'The Windows registry key.'}),

                    ('name', ('it:dev:str', {}), {
                        'doc': 'The name of the registry value within the key.'}),

                    ('value', (
                            ('file:bytes', {}),
                            ('it:dev:int', {}),
                            ('it:dev:str', {})
                        ), {
                        'doc': 'The value assigned to the name within the key.'}),
                ),
                'doc': 'A Windows registry key, name, and value.'}),

            ('it:dev:repo:type:taxonomy', ('taxonomy', {}), {
                'interfaces': (
                    ('meta:taxonomy', {}),
                ),
                'props': (),
                'doc': 'A hierarchical taxonomy of repository types.'}),

            ('it:lifespan', ('ival', {'names': {'min': 'created', 'max': 'removed'}}), {
                'doc': 'An interval representing the lifespan of an object, from creation to removal.'}),

            ('it:dev:repo', ('guid', {}), {
                'interfaces': (
                    ('inet:service:object', {
                        'template': {'service:base': 'repository'}}),
                ),
                'props': (
                    ('name', ('title', {}), {
                        'doc': 'The name of the repository.'}),

                    ('desc', ('text', {}), {
                        'doc': 'A free-form description of the repository.'}),

                    ('url', ('inet:url', {}), {
                        'doc': 'The URL where the repository is hosted.'}),

                    ('type', ('it:dev:repo:type:taxonomy', {}), {
                        'doc': 'The type of the version control system used.',
                        'ex': 'svn'}),

                    ('submodules', ('it:dev:repo:commit', {}), {
                        'array': {},
                        'doc': "An array of other repos that this repo has as submodules, pinned at specific commits."}),
                ),
                'doc': 'A version control system instance.'}),

            ('it:dev:repo:remote', ('guid', {}), {
                'props': (
                    ('name', ('base:name', {}), {
                        'ex': 'origin',
                        'doc': 'The name the repo is using for the remote repo.'}),

                    ('url', ('inet:url', {}), {
                        'doc': 'The URL the repo is using to access the remote repo.'}),

                    ('repo', ('it:dev:repo', {}), {
                        'doc': 'The repo that is tracking the remote repo.'}),

                    ('remote', ('it:dev:repo', {}), {
                        'doc': 'The instance of the remote repo.'}),
                ),
                'doc': 'A remote repo that is tracked for changes/branches/etc.'}),

            ('it:dev:repo:branch', ('guid', {}), {
                'interfaces': (
                    ('inet:service:object', {
                        'template': {'service:base': 'repository branch'}}),
                ),
                'props': (
                    ('parent', ('it:dev:repo:branch', {}), {
                        'doc': 'The branch this branch was branched from.'}),

                    ('start', ('it:dev:repo:commit', {}), {
                        'doc': 'The commit in the parent branch this branch was created at.'}),

                    ('name', ('base:name', {}), {
                        'doc': 'The name of the branch.'}),

                    ('url', ('inet:url', {}), {
                        'doc': 'The URL where the branch is hosted.'}),

                    ('merged', ('time', {}), {
                        'doc': 'The time this branch was merged back into its parent.'}),
                ),
                'doc': 'A branch in a version control system instance.'}),

            ('it:dev:repo:commit', ('guid', {}), {
                'interfaces': (
                    ('inet:service:object', {
                        'template': {'service:base': 'repository commit'}}),
                ),
                'props': (
                    ('repo', ('it:dev:repo', {}), {
                        'doc': 'The repository the commit lives in.'}),

                    ('parents', ('it:dev:repo:commit', {}), {
                        'array': {'sorted': False},
                        'doc': 'The commit or commits this commit is immediately based on.'}),

                    ('branch', ('it:dev:repo:branch', {}), {
                        'doc': 'The name of the branch the commit was made to.'}),

                    ('mesg', ('text', {}), {
                        'doc': 'The commit message describing the changes in the commit.'}),

                    ('id', ('base:id', {}), {
                        'doc': 'The version control system specific commit identifier.'}),

                    ('url', ('inet:url', {}), {
                        'doc': 'The URL where the commit is hosted.'}),
                ),
                'doc': 'A commit to a repository.'}),

            ('it:dev:repo:diff', ('guid', {}), {
                'template': {'title': 'repo diff'},
                'interfaces': (
                    ('file:entry', {}),
                    ('inet:service:commentable', {}),
                ),
                'props': (
                    ('commit', ('it:dev:repo:commit', {}), {
                        'doc': 'The commit that produced this diff.'}),

                    ('url', ('inet:url', {}), {
                        'doc': 'The URL where the diff is hosted.'}),
                ),
                'doc': 'A diff of a file being applied in a single commit.'}),

            ('it:dev:repo:entry', ('guid', {}), {
                'template': {'title': 'repo file entry'},
                'interfaces': (
                    ('file:entry', {}),
                ),
                'props': (
                    ('repo', ('it:dev:repo', {}), {
                        'doc': 'The repository which contains the file.'}),

                    ('file', None, {
                        'doc': 'The file included in the repository.'}),

                    ('path', None, {
                        'doc': 'The path of the file included in the repository.'}),
                ),
                'doc': 'A file included in a repository.'}),

            ('it:dev:repo:issue', ('guid', {}), {
                'template': {'title': 'issue'},
                'interfaces': (
                    ('inet:service:object', {
                        'template': {'service:base': 'repository issue'}}),
                    ('meta:task', {}),
                    ('inet:service:labelable', {}),
                    ('inet:service:commentable', {}),
                ),
                'props': (
                    ('repo', ('it:dev:repo', {}), {
                        'doc': 'The repo where the issue was logged.'}),

                    ('name', ('title', {}), {
                        'doc': 'The name of the issue.'}),

                    ('desc', ('text', {}), {
                        'doc': 'The text describing the issue.'}),

                    ('updated', ('time', {}), {
                        'doc': 'The time the issue was updated.'}),

                    ('url', ('inet:url', {}), {
                        'doc': 'The URL where the issue is hosted.'}),

                    ('id', ('base:id', {}), {
                        'doc': 'The ID of the issue in the repository system.'}),
                ),
                'doc': 'An issue raised in a repository.'}),

            ('it:software', ('guid', {
                    'deconflict': versionedreported,
                }), {
                'template': {'title': 'software'},
                'interfaces': (
                    ('meta:usable', {}),
                    ('meta:reported', {}),
                    ('doc:authorable', {}),
                    ('meta:observable', {}),
                    ('risk:exploitable', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'name'}},
                        {'type': 'prop', 'opts': {'name': 'names'}},
                        {'type': 'prop', 'opts': {'name': 'reporter:name'}},
                        {'type': 'prop', 'opts': {'name': 'tag'}},
                    ),
                },
                'props': (
                    ('id', (
                        ('it:mitre:attack:software:id', {}),
                        ('base:id', {}),
                    ), {
                        'alts': ('ids',),
                        'doc': 'A unique ID given to the software.'}),

                    ('ids', (('it:mitre:attack:software:id', {}), ('base:id', {})), {
                        'array': {},
                        'doc': 'An array of alternate IDs given to the software.'}),

                    ('type', ('it:software:type:taxonomy', {}), {
                        'doc': 'The type of software.'}),

                    ('parent', ('it:software', {}), {
                        'doc': 'The parent software version or family.'}),

                    ('tag', ('syn:tag', {}), {
                        'doc': 'The tag used to annotate nodes that are associated with the software.'}),

                    ('name', ('it:softwarename', {}), {
                        'alts': ('names',),
                        'doc': 'The name of the software.'}),

                    ('names', ('it:softwarename', {}), {
                        'array': {},
                        'doc': 'Observed/variant names for this software version.'}),

                    ('released', ('time', {}), {
                        'doc': 'Timestamp for when the software was released.'}),

                    ('cpe', ('it:sec:cpe', {}), {
                        'doc': 'The NIST CPE 2.3 string specifying this software version.'}),

                    ('availability', ('title', {}), {
                        'doc': "The source's assessed availability of the software."}),

                    ('sophistication', ('meta:score', {}), {
                        'doc': "The source's assessed sophistication of the software."}),

                    ('risk:score', ('meta:score', {}), {
                        'doc': 'The risk posed by the software.'}),
                ),
                'doc': 'A software product, tool, or script.'}),

            ('it:softwarename', ('base:name', {}), {
                'template': {'title': 'software name'},
                'interfaces': (
                    ('meta:observable', {}),
                ),
                'modes': {
                    'lookup': [
                        {'cmpr': '^='}
                    ]
                },
                'props': (),
                'doc': 'The name of a software product or tool.'}),

            ('it:software:type:taxonomy', ('taxonomy', {}), {
                'interfaces': (
                    ('meta:taxonomy', {}),
                ),
                'props': (),
                'doc': 'A hierarchical taxonomy of software types.'}),

            ('it:softid', ('guid', {}), {
                'template': {'title': 'software identifier'},
                'interfaces': (
                    ('meta:observable', {}),
                ),
                'props': (
                    ('id', ('base:id', {}), {
                        'doc': 'The ID issued by the software to the host.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host which was issued the ID by the software.'}),

                    ('software', ('it:software', {}), {
                        'doc': 'The software which issued the ID to the host.'}),

                    ('software:name', ('it:softwarename', {}), {
                        'doc': 'The name of the software which issued the ID to the host.'}),
                ),
                'doc': 'An identifier issued to a given host by a specific software application.'}),

            ('it:hardware', ('guid', {
                    'deconflict': versionedreported,
                }), {
                'template': {'title': 'hardware'},
                'interfaces': (
                    ('meta:usable', {}),
                    ('meta:reported', {}),
                    ('meta:observable', {}),
                    ('biz:manufactured', {}),
                    ('risk:exploitable', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'name'}},
                        {'type': 'prop', 'opts': {'name': 'reporter:name'}},
                        {'type': 'prop', 'opts': {'name': 'type'}},
                    ),
                },
                'props': (
                    ('type', ('it:hardware:type:taxonomy', {}), {
                        'doc': 'The type of hardware.'}),

                    ('desc', ('text', {}), {
                        'doc': 'A brief description of the hardware.'}),

                    ('cpe', ('it:sec:cpe', {}), {
                        'doc': 'The NIST CPE 2.3 string specifying this hardware.'}),

                    ('manufacturer', ('entity:actor', {}), {
                        'doc': 'The organization that manufactures this hardware.'}),

                    ('manufacturer:name', ('entity:name', {}), {
                        'doc': 'The name of the organization that manufactures this hardware.'}),

                    ('version', ('it:version', {}), {
                        'doc': 'Version string associated with this hardware specification.'}),

                    ('released', ('time', {}), {
                        'doc': 'The initial release date for this hardware.'}),

                    ('parts', ('it:hardware', {}), {
                        'array': {},
                        'doc': 'An array of it:hardware parts included in this hardware specification.'}),
                ),
                'doc': 'A specification for a piece of IT hardware.'}),

            ('it:host:component', ('guid', {}), {
                'props': (
                    ('hardware', ('it:hardware', {}), {
                        'doc': 'The hardware specification of this component.'}),

                    ('serial', ('base:id', {}), {
                        'doc': 'The serial number of this component.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The it:host which has this component installed.'}),

                    ('period', ('ival', {}), {
                        'doc': 'The time period when the component was part of the host.'}),
                ),
                'doc': 'Hardware components which are part of a host.'}),

            ('it:installed', ('guid', {}), {
                'template': {'title': 'installation', 'verb': 'performed'},
                'interfaces': (
                    ('entity:activity', {}),
                ),
                'props': (

                    ('on', ('it:component', {}), {
                        'doc': 'The component which the item was installed on.'}),

                    ('item', (
                            ('it:component', {}),
                            ('it:software', {}),
                        ), {
                        'doc': 'The component or software which was installed.'}),
                ),
                'doc': 'The installation of a component or software on a host component.'}),

            ('it:nic', ('guid', {}), {
                'template': {'title': 'NIC'},
                'interfaces': (
                    ('it:component', {}),
                ),
                'props': (

                    ('name', ('title', {}), {
                        'ex': 'eth0',
                        'doc': 'The name of the {title}.'}),

                    ('network', ('it:network', {}), {
                        'doc': 'The network that the {title} is connected to.'}),

                    ('mac', ('inet:mac', {}), {
                        'doc': 'The ethernet (MAC) address of the {title}.'}),

                    ('ip', ('inet:ip', {}), {
                        'doc': 'The IP address of the {title}.'}),
                ),
                'doc': 'A Network Interface Card (NIC).'}),

            ('it:wifi:nic', ('it:nic', {}), {
                'template': {'title': 'Wi-Fi NIC'},
                'props': (

                    ('ssid', ('inet:wifi:ssid', {}), {
                        'doc': 'The SSID associated with the {title}.'}),
                ),
                'doc': 'A wireless Network Interface Card (NIC).'}),

            ('it:sim:slot', ('guid', {}), {
                'template': {'title': 'SIM slot'},
                'interfaces': (
                    ('it:component', {}),
                ),
                'props': (

                    ('imei', ('tel:mob:imei', {}), {
                        'doc': 'The IMEI of the device associated with the {title}.'}),
                ),
                'doc': 'A SIM slot.'}),

            ('it:sim:card', ('guid', {}), {
                'template': {'title': 'SIM card'},
                'interfaces': (
                    ('it:component', {}),
                ),
                'props': (

                    ('imsi', ('tel:mob:imsi', {}), {
                        'doc': 'The IMSI of the subscriber associated with the {title}.'}),

                    ('phone', ('tel:phone', {}), {
                        'doc': 'The phone number associated with the {title}.'}),
                ),
                'doc': 'A SIM card.'}),

            ('it:hardware:type:taxonomy', ('taxonomy', {}), {
                'interfaces': (
                    ('meta:taxonomy', {}),
                ),
                'props': (),
                'doc': 'A hierarchical taxonomy of IT hardware types.'}),

            ('it:adid', ('base:id', {}), {
                'template': {'title': 'advertising ID'},
                'interfaces': (
                    ('meta:observable', {}),
                    ('entity:identifier', {}),
                    ('it:host:identifier', {}),
                ),
                'props': (),
                'doc': 'An advertising identification string.'}),

            # https://learn.microsoft.com/en-us/windows-hardware/drivers/install/hklm-system-currentcontrolset-services-registry-tree
            ('it:os:windows:service', ('guid', {}), {
                'interfaces': (
                    ('it:host:activity', {}),
                ),
                'props': (
                    ('host', ('it:host', {}), {
                        'doc': 'The host that the service was configured on.'}),

                    ('name', ('base:name', {}), {
                        'doc': 'The name of the service from the registry key within Services.'}),

                    ('type', ('uint32', {}), {
                        'doc': 'The type of service from the Type registry key.'}),

                    ('start', ('uint32', {}), {
                        'doc': 'The start configuration of the service from the Start registry key.'}),

                    ('errorcontrol', ('uint32', {}), {
                        'doc': 'The service error handling behavior from the ErrorControl registry key.'}),

                    ('displayname', ('base:name', {}), {
                        'doc': 'The friendly name of the service from the DisplayName registry key.'}),

                    ('description', ('text', {}), {
                        'doc': 'The description of the service from the Description registry key.'}),

                    ('imagepath', ('file:path', {}), {
                        'doc': 'The path to the service binary from the ImagePath registry key.'}),
                ),
                'doc': 'A Microsoft Windows service configuration on a host.'}),

            ('it:exec:windows:service:add', ('guid', {}), {
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'target::displayname'}},
                        {'type': 'prop', 'opts': {'name': 'target::imagepath'}},
                    ),
                },
                'props': (
                    ('target', ('it:os:windows:service', {}), {
                        'doc': 'The service which was added.'}),
                ),
                'doc': 'An event where a Microsoft Windows service configuration was added to a host.'}),

            ('it:exec:windows:service:del', ('guid', {}), {
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'target::displayname'}},
                        {'type': 'prop', 'opts': {'name': 'target::imagepath'}},
                    ),
                },
                'props': (
                    ('target', ('it:os:windows:service', {}), {
                        'doc': 'The service which was removed.'}),
                ),
                'doc': 'An event where a Microsoft Windows service configuration was removed from a host.'}),

            ('it:os:windows:task', ('guid', {}), {
                'template': {'title': 'task'},
                'interfaces': (
                    ('file:entry', {}),
                    ('meta:usable', {}),
                    ('base:activity', {}),
                ),
                'props': (
                    ('host', ('it:host', {}), {
                        'doc': 'The host on which the task was configured.'}),

                    ('cmds', ('it:cmd', {}), {
                        'array': {'sorted': False, 'uniq': False},
                        'doc': 'A set of ordered commands executed by the task.'}),

                    ('account', ('it:host:windows:account', {}), {
                        'doc': 'The account which the task runs as.'}),

                    ('period', ('it:lifespan', {}), {
                        'doc': 'The period when the task entry existed.'}),

                    ('desc', ('text', {}), {
                        'doc': 'The description of the task.'}),

                    ('uri', ('file:path', {}), {
                        'doc': 'The location of the task within the Windows Task Scheduler.'}),

                    ('path', None, {
                        'doc': 'The path of the task metadata file.'}),

                    ('file', None, {
                        'doc': 'The file containing the task metadata.'}),
                ),
                'doc': 'A Windows Scheduled Task entry.'}),

            ('it:os:posix:id', ('uint32', {}), {
                'ex': '1001',
                'doc': 'A POSIX user or group ID.'}),

            ('it:os:posix:cron', ('guid', {}), {
                'template': {'title': 'cron job'},
                'interfaces': (
                    ('file:entry', {}),
                    ('meta:usable', {}),
                    ('base:activity', {}),
                ),
                'props': (
                    ('host', ('it:host', {}), {
                        'doc': 'The host on which the cron job was configured.'}),

                    ('cmd', ('it:cmd', {}), {
                        'doc': 'The command which the cron job runs.'}),

                    ('schedule', ('it:dev:str', {}), {
                        'doc': 'The cron schedule string.'}),

                    ('account', ('it:host:posix:account', {}), {
                        'doc': 'The account which the cron job runs as.'}),

                    ('period', ('it:lifespan', {}), {
                        'doc': 'The period when the cron job entry existed.'}),

                    ('desc', ('text', {}), {
                        'doc': 'A description of the cron job entry.'}),

                    ('path', None, {
                        'doc': 'The path to the cron file which contained the job.'}),

                    ('file', None, {
                        'doc': 'The cron file which contains the job definition.'}),
                ),
                'doc': 'A cron job entry configured on a host.'}),

            # https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-dtyp/c92a27b1-c772-4fa7-a432-15df5f1b66a1
            ('it:os:windows:sid', ('str', {'regex': r'^S-1-(?:\d{1,10}|0x[0-9a-fA-F]{12})(?:-(?:\d+|0x[0-9a-fA-F]{2,}))*$'}), {
                'ex': 'S-1-5-21-1220945662-1202665555-839525555-5555',
                'doc': 'A Microsoft Windows Security Identifier.'}),

            ('it:os:android:perm', ('str', {}), {
                'props': (),
                'doc': 'An android permission string.'}),

            ('it:os:android:intent', ('str', {}), {
                'props': (),
                'doc': 'An android intent string.'}),

            ('it:os:android:reqperm', ('comp', {'fields': (
                                                    ('app', 'it:software'),
                                                    ('perm', 'it:os:android:perm'))}), {
                'props': (
                    ('app', ('it:software', {}), {'computed': True,
                        'doc': 'The android app which requests the permission.'}),

                    ('perm', ('it:os:android:perm', {}), {'computed': True,
                        'doc': 'The android permission requested by the app.'}),
                ),
                'doc': 'The given software requests the android permission.'}),

            ('it:os:android:ilisten', ('comp', {'fields': (
                                                    ('app', 'it:software'),
                                                    ('intent', 'it:os:android:intent'))}), {
                'props': (
                    ('app', ('it:software', {}), {'computed': True,
                        'doc': 'The app software which listens for the android intent.'}),

                    ('intent', ('it:os:android:intent', {}), {'computed': True,
                        'doc': 'The android intent which is listened for by the app.'}),
                ),
                'doc': 'The given software listens for an android intent.'}),

            ('it:os:android:ibroadcast', ('comp', {'fields': (
                                                    ('app', 'it:software'),
                                                    ('intent', 'it:os:android:intent')
                                          )}), {
                'props': (
                    ('app', ('it:software', {}), {'computed': True,
                        'doc': 'The app software which broadcasts the android intent.'}),

                    ('intent', ('it:os:android:intent', {}), {'computed': True,
                        'doc': 'The android intent which is broadcast by the app.'}),
                ),
                'doc': 'The given software broadcasts the given Android intent.'}),

            ('it:av:signame', ('base:name', {}), {
                'props': (),
                'doc': 'An antivirus signature name.'}),

            ('it:av:scan:result', ('guid', {}), {
                'props': (
                    ('time', ('time', {}), {
                        'doc': 'The time the scan was run.'}),

                    ('verdict', ('it:av:verdict', {}), {
                        'doc': 'The scanner provided verdict for the scan.'}),

                    ('scanner', ('it:software', {}), {
                        'doc': 'The scanner software used to produce the result.'}),

                    ('scanner:name', ('it:softwarename', {}), {
                        'doc': 'The name of the scanner software.'}),

                    ('signame', ('it:av:signame', {}), {
                        'doc': 'The name of the signature returned by the scanner.'}),

                    ('categories', ('base:name', {}), {
                        'array': {},
                        'doc': 'A list of categories for the result returned by the scanner.'}),

                    ('target', (
                            ('file:bytes', {}),
                            ('it:exec:proc', {}),
                            ('it:host', {}),
                            ('inet:fqdn', {}),
                            ('inet:url', {}),
                            ('inet:ip', {})
                        ), {
                        'doc': 'The target of the scan.'}),

                    ('multi:scan', ('it:av:scan:result', {}), {
                        'doc': 'Set if this result was part of running multiple scanners.'}),

                    ('multi:count', ('size', {}), {
                        'doc': 'The total number of scanners which were run by a multi-scanner.'}),

                    ('multi:count:benign', ('size', {}), {
                        'doc': 'The number of scanners which returned a benign verdict.'}),

                    ('multi:count:unknown', ('size', {}), {
                        'doc': 'The number of scanners which returned an unknown/unsupported verdict.'}),

                    ('multi:count:suspicious', ('size', {}), {
                        'doc': 'The number of scanners which returned a suspicious verdict.'}),

                    ('multi:count:malicious', ('size', {}), {
                        'doc': 'The number of scanners which returned a malicious verdict.'}),
                ),
                'doc': 'The result of running an antivirus scanner.'}),

            ('it:av:verdict', ('int', {'enums': suslevels}), {
                'doc': 'An antivirus scan verdict.'}),

            ('it:av:pattern:type', ('str', {'lower': True, 'enums': 'stix,pcre,sigma,snort,suricata,yara'}), {
                'doc': 'An antivirus signature pattern type.'}),

            ('it:exec:proc', ('guid', {}), {
                'template': {'title': 'process'},
                'interfaces': (
                    ('it:host:activity', {}),
                ),
                'props': (
                    ('host', ('it:host', {}), {
                        'doc': 'The host that executed the process.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The main executable file for the process.'}),

                    ('cmd', ('it:cmd', {}), {
                        'doc': 'The command string used to launch the process.'}),

                    ('pid', ('int', {}), {
                        'doc': 'The process ID.'}),

                    ('name', ('str', {}), {
                        'doc': 'The display name specified by the process.'}),

                    ('exitcode', ('int', {}), {
                        'doc': 'The exit code for the process.'}),

                    ('account', ('it:host:account', {}), {
                        'doc': 'The account of the process owner.'}),

                    ('path', ('file:path', {}), {
                        'doc': 'The path to the executable of the process.'}),

                    ('parent', ('it:exec:proc', {}), {
                        'doc': 'The parent process which created this process.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'A process executing on a host.'}),

            ('it:exec:proc:create', ('guid', {}), {
                'template': {'title': 'process creation event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'proc::name'}},
                        {'type': 'prop', 'opts': {'name': 'target::name'}},
                    ),
                },
                'props': (
                    ('target', ('it:exec:proc', {}), {
                        'doc': 'The process which was created.'}),
                ),
                'doc': 'A process creation event.'}),

            ('it:exec:proc:signal', ('guid', {}), {
                'template': {'title': 'process signal event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'proc::name'}},
                        {'type': 'prop', 'opts': {'name': 'target::name'}},
                    ),
                },
                'props': (
                    ('signal', ('int', {}), {
                        'doc': 'The POSIX signal which was sent to the target process.'}),

                    ('target', ('it:exec:proc', {}), {
                        'doc': 'The process which was sent the signal.'}),
                ),
                'doc': 'An event where a process was sent a POSIX signal.'}),

            ('it:exec:proc:terminate', ('guid', {}), {
                'template': {'title': 'process termination event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'proc::name'}},
                        {'type': 'prop', 'opts': {'name': 'target::name'}},
                    ),
                },
                'props': (
                    ('target', ('it:exec:proc', {}), {
                        'doc': 'The process which was terminated.'}),
                ),
                'doc': 'A process termination event.'}),

            ('it:exec:thread', ('guid', {}), {
                'template': {'title': 'thread'},
                'interfaces': (
                    ('it:host:activity', {}),
                ),
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The process which contains the thread.'}),

                    ('exitcode', ('int', {}), {
                        'doc': 'The exit code or return value for the thread.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The executable file which caused the thread.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'A thread executing in a process.'}),

            ('it:exec:thread:create', ('guid', {}), {
                'template': {'title': 'thread creation event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'props': (
                    ('target', ('it:exec:thread', {}), {
                        'doc': 'The thread which was created.'}),
                ),
                'doc': 'A thread creation event.'}),

            ('it:exec:thread:terminate', ('guid', {}), {
                'template': {'title': 'thread termination event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'props': (
                    ('target', ('it:exec:thread', {}), {
                        'doc': 'The thread which was terminated.'}),
                ),
                'doc': 'A thread termination event.'}),

            ('it:exec:lib:load', ('guid', {}), {
                'template': {'title': 'library load event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'path'}},
                        {'type': 'prop', 'opts': {'name': 'file::sha256'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The process where the library was loaded.'}),

                    ('va', ('int', {}), {
                        'doc': 'The base memory address where the library was loaded in the process.'}),

                    ('path', ('file:path', {}), {
                        'doc': 'The path that the library was loaded from.'}),

                    ('file', ('file:bytes', {}), {
                        'doc': 'The library file that was loaded.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'A library load event in a process.'}),

            ('it:exec:lib:unload', ('guid', {}), {
                'template': {'title': 'library unload event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'path'}},
                        {'type': 'prop', 'opts': {'name': 'file::sha256'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The process where the library was unloaded.'}),

                    ('va', ('int', {}), {
                        'doc': 'The base memory address where the library was loaded in the process.'}),

                    ('path', ('file:path', {}), {
                        'doc': 'The path that the library was unloaded from.'}),

                    ('file', ('file:bytes', {}), {
                        'doc': 'The library file that was unloaded.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'A library unload event in a process.'}),

            ('it:exec:mmap:add', ('guid', {}), {
                'template': {'title': 'memory map event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The process where the memory was mapped.'}),

                    ('va', ('int', {}), {
                        'doc': 'The base memory address where the map was created in the process.'}),

                    ('size', ('int', {}), {
                        'doc': 'The size of the memory map in bytes.'}),

                    ('perms:read', ('bool', {}), {
                        'doc': 'True if the memory is mapped with read permissions.'}),

                    ('perms:write', ('bool', {}), {
                        'doc': 'True if the memory is mapped with write permissions.'}),

                    ('perms:execute', ('bool', {}), {
                        'doc': 'True if the memory is mapped with execute permissions.'}),

                    ('created', ('time', {}), {
                        'doc': 'The time the memory map was created.'}),

                    ('deleted', ('time', {}), {
                        'doc': 'The time the memory map was deleted.'}),

                    ('path', ('file:path', {}), {
                        'doc': 'The file path if the memory is a mapped view of a file.'}),

                    ('hash:sha256', ('crypto:hash:sha256', {}), {
                        'doc': 'A SHA256 hash of the memory map.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'A memory mapped segment located in a process.'}),

            ('it:cmd', ('str', {}), {
                'interfaces': (
                    ('meta:usable', {}),
                ),
                'props': (),
                'doc': 'A unique command-line string.',
                'ex': 'foo.exe --dostuff bar'}),

            ('it:cmd:session', ('guid', {}), {
                'template': {'title': 'command line session', 'verb': 'ran'},
                'interfaces': (
                    ('entity:activity', {}),
                ),
                'props': (
                    ('host', ('it:host', {}), {
                        'doc': 'The host where the command line session was executed.'}),

                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The process which was interpreting this command line session.'}),

                    ('file', ('file:bytes', {}), {
                        'doc': 'The file containing the command history such as a .bash_history file.'}),

                    ('actor', (
                            ('it:host:account', {}),
                            ('inet:service:account', {}),
                            ('inet:service:agent', {}),
                        ), {
                        'doc': 'The account or agent which executed the commands in the session.'}),
                ),
                'doc': 'A command line session with multiple commands run over time.'}),

            ('it:exec:command', ('guid', {}), {
                'template': {'title': 'command execution'},
                'interfaces': (
                    ('it:host:activity', {}),
                ),
                'props': (
                    ('cmd', ('it:cmd', {}), {
                        'doc': 'The command that was executed.'}),

                    ('session', ('it:cmd:session', {}), {
                        'doc': 'The session that contains this command execution.'}),

                    ('index', ('int', {}), {
                        'doc': 'Used to order the commands when times are not available.'}),

                    ('output', ('text', {}), {
                        'doc': 'The output of the command.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The executable file which caused the command execution.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'A single command executed within a session.'}),

            ('it:query', ('str', {}), {
                'props': (),
                'doc': 'A unique query string.'}),

            ('it:exec:query', ('guid', {}), {
                'template': {'title': 'query event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'text'}},
                        {'type': 'prop', 'opts': {'name': 'api:url'}},
                    ),
                },
                'props': (
                    ('text', ('it:query', {}), {
                        'doc': 'The query string that was executed.'}),

                    ('opts', ('data', {}), {
                        'doc': 'An opaque JSON object containing query parameters and options.'}),

                    ('api:url', ('inet:url', {}), {
                        'doc': 'The URL of the API endpoint the query was sent to.'}),

                    ('language', ('base:name', {}), {
                        'doc': 'The name of the language that the query is expressed in.'}),

                    ('offset', ('int', {}), {
                        'doc': 'The offset of the last record consumed from the query.'}),

                    ('account', (
                            ('syn:user', {}),
                            ('it:host:account', {}),
                            ('inet:service:account', {})
                        ), {
                        'doc': 'The account which executed the query.'}),

                    ('platform', ('inet:service:platform', {}), {
                        'doc': 'The service platform which was queried.'}),
                ),
                'doc': 'An instance of an executed query.'}),

            ('it:exec:mutex:add', ('guid', {}), {
                'template': {'title': 'mutex creation event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'name'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The process that created the mutex.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host running the process that created the mutex.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The specific file containing code that created the mutex.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time the mutex was created.'}),

                    ('name', ('it:dev:str', {}), {
                        'doc': 'The mutex string.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An event where a process created a mutex.'}),

            ('it:exec:pipe:add', ('guid', {}), {
                'template': {'title': 'pipe creation event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'name'}},
                    ),
                },
                'props': (
                    ('proc', None, {
                        'doc': 'The main process executing code that created the named pipe.'}),

                    ('host', None, {
                        'doc': 'The host running the process that created the named pipe.'}),

                    ('exe', None, {
                        'doc': 'The specific file containing code that created the named pipe.'}),

                    ('time', None, {
                        'doc': 'The time the named pipe was created.'}),

                    ('name', ('it:dev:str', {}), {
                        'doc': 'The named pipe string.'}),
                ),
                'doc': 'A named pipe created by a process at runtime.'}),

            ('it:exec:pipe:del', ('guid', {}), {
                'template': {'title': 'pipe deletion event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'name'}},
                    ),
                },
                'props': (
                    ('proc', None, {
                        'doc': 'The main process executing code that deleted the named pipe.'}),

                    ('host', None, {
                        'doc': 'The host running the process that deleted the named pipe.'}),

                    ('exe', None, {
                        'doc': 'The specific file containing code that deleted the named pipe.'}),

                    ('time', None, {
                        'doc': 'The time the named pipe was deleted.'}),

                    ('name', ('it:dev:str', {}), {
                        'doc': 'The named pipe string.'}),
                ),
                'doc': 'An event where a process deleted a named pipe.'}),

            ('it:exec:pipe:read', ('guid', {}), {
                'template': {'title': 'pipe read event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'name'}},
                    ),
                },
                'props': (
                    ('proc', None, {
                        'doc': 'The main process executing code that read from the named pipe.'}),

                    ('host', None, {
                        'doc': 'The host running the process that read from the named pipe.'}),

                    ('exe', None, {
                        'doc': 'The specific file containing code that read from the named pipe.'}),

                    ('time', None, {
                        'doc': 'The time the named pipe was read from.'}),

                    ('name', ('it:dev:str', {}), {
                        'doc': 'The named pipe string.'}),
                ),
                'doc': 'An event where a process read from a named pipe.'}),

            ('it:exec:pipe:write', ('guid', {}), {
                'template': {'title': 'pipe write event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'name'}},
                    ),
                },
                'props': (
                    ('proc', None, {
                        'doc': 'The main process executing code that wrote to the named pipe.'}),

                    ('host', None, {
                        'doc': 'The host running the process that wrote to the named pipe.'}),

                    ('exe', None, {
                        'doc': 'The specific file containing code that wrote to the named pipe.'}),

                    ('time', None, {
                        'doc': 'The time the named pipe was written to.'}),

                    ('name', ('it:dev:str', {}), {
                        'doc': 'The named pipe string.'}),
                ),
                'doc': 'An event where a process wrote to a named pipe.'}),

            ('it:exec:fetch', ('guid', {}), {
                'template': {'title': 'fetch event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'url'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The main process executing code that requested the URL.'}),

                    ('browser', ('it:software', {}), {
                        'doc': 'The software version of the browser.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host running the process that requested the URL.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The specific file containing code that requested the URL.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time the URL was requested.'}),

                    ('url', ('inet:url', {}), {
                        'doc': 'The URL that was requested.'}),

                    ('page:pdf', ('file:bytes', {}), {
                        'doc': 'The rendered DOM saved as a PDF file.'}),

                    ('page:html', ('file:bytes', {}), {
                        'doc': 'The rendered DOM saved as an HTML file.'}),

                    ('page:image', ('file:bytes', {}), {
                        'doc': 'The rendered DOM saved as an image.'}),

                    ('page:title', ('it:dev:str', {}), {
                        'doc': 'The title of the rendered page.'}),

                    ('page:favicon', ('file:bytes', {}), {
                        'doc': 'The favicon of the rendered page.'}),

                    ('page:components', ('it:softwarename', {}), {
                        'array': {'uniq': True, 'sorted': True},
                        'doc': 'The software components included in the rendered page.'}),

                    ('request', ('inet:proto:request', {}), {
                        'doc': 'The request made to retrieve the initial URL contents.'}),

                    ('client', ('inet:client', {}), {
                        'doc': 'The address of the client during the URL retrieval.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An instance of a host requesting a URL using any protocol scheme.'}),

            ('it:exec:bind', ('guid', {}), {
                'template': {'title': 'bind event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'server'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The main process executing code that bound the listening port.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host running the process that bound the listening port.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The specific file containing code that bound the listening port.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time the port was bound.'}),

                    ('server', ('inet:server', {}), {
                        'doc': 'The socket address of the server when binding the port.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An instance of a host binding a listening port.'}),

            ('it:exec:file:add', ('guid', {}), {
                'template': {'title': 'file add event'},
                'interfaces': (
                    ('file:entry', {}),
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'path'}},
                        {'type': 'prop', 'opts': {'name': 'file::sha256'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The main process executing code that created the new file.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host running the process that created the new file.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The specific file containing code that created the new file.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time the file was created.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An instance of a host adding a file to a filesystem.'}),

            ('it:exec:file:del', ('guid', {}), {
                'template': {'title': 'file delete event'},
                'interfaces': (
                    ('file:entry', {}),
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'path'}},
                        {'type': 'prop', 'opts': {'name': 'file::sha256'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The main process executing code that deleted the file.', }),

                    ('host', ('it:host', {}), {
                        'doc': 'The host running the process that deleted the file.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The specific file containing code that deleted the file.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time the file was deleted.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An instance of a host deleting a file from a filesystem.'}),

            ('it:exec:file:read', ('guid', {}), {
                'template': {'title': 'file read event'},
                'interfaces': (
                    ('file:entry', {}),
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'path'}},
                        {'type': 'prop', 'opts': {'name': 'file::sha256'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The main process executing code that read the file.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host running the process that read the file.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The specific file containing code that read the file.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time the file was read.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An instance of a host reading a file from a filesystem.'}),

            ('it:exec:file:write', ('guid', {}), {
                'template': {'title': 'file write event'},
                'interfaces': (
                    ('file:entry', {}),
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'path'}},
                        {'type': 'prop', 'opts': {'name': 'file::sha256'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The main process executing code that wrote to / modified the existing file.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host running the process that wrote to the file.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The specific file containing code that wrote to the file.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time the file was written to/modified.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An instance of a host writing a file to a filesystem.'}),

            ('it:exec:windows:registry:get', ('guid', {}), {
                'template': {'title': 'registry get event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'entry::key'}},
                        {'type': 'prop', 'opts': {'name': 'entry::name'}},
                        {'type': 'prop', 'opts': {'name': 'entry::value'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The main process executing code that read the registry.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host running the process that read the registry.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The specific file containing code that read the registry.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time the registry was read.'}),

                    ('entry', ('it:os:windows:registry:entry', {}), {
                        'doc': 'The registry key or value that was read.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An instance of a host getting a registry key.', }),

            ('it:exec:windows:registry:set', ('guid', {}), {
                'template': {'title': 'registry set event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'entry::key'}},
                        {'type': 'prop', 'opts': {'name': 'entry::name'}},
                        {'type': 'prop', 'opts': {'name': 'entry::value'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The main process executing code that wrote to the registry.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host running the process that wrote to the registry.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The specific file containing code that wrote to the registry.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time the registry was written to.'}),

                    ('entry', ('it:os:windows:registry:entry', {}), {
                        'doc': 'The registry key or value that was written to.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An instance of a host creating or setting a registry key.', }),

            ('it:exec:windows:registry:del', ('guid', {}), {
                'template': {'title': 'registry delete event'},
                'interfaces': (
                    ('it:host:event', {}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'host::name'}},
                        {'type': 'prop', 'opts': {'name': 'entry::key'}},
                        {'type': 'prop', 'opts': {'name': 'entry::name'}},
                        {'type': 'prop', 'opts': {'name': 'entry::value'}},
                    ),
                },
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The main process executing code that deleted data from the registry.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host running the process that deleted data from the registry.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The specific file containing code that deleted data from the registry.'}),

                    ('time', ('time', {}), {
                        'doc': 'The time the data from the registry was deleted.'}),

                    ('entry', ('it:os:windows:registry:entry', {}), {
                        'doc': 'The registry entry that was deleted.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An instance of a host deleting a registry key.', }),

            ('it:app:yara:rule', ('meta:rule', {}), {

                'template': {'title': 'YARA rule', 'syntax': 'yara'},
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'name'}},
                        {'type': 'prop', 'opts': {'name': 'created'}},
                        {'type': 'prop', 'opts': {'name': 'updated'}},
                        {'type': 'prop', 'opts': {'name': 'creator:name'}},
                        {'type': 'prop', 'opts': {'name': 'text'}},
                    ),
                },
                'props': (),
                'doc': 'A YARA rule.'}),

            ('it:app:yara:target', (
                    ('file:bytes', {}),
                    ('it:exec:proc', {}),
                    ('inet:ip', {}),
                    ('inet:fqdn', {}),
                    ('inet:url', {})
                ), {
                'doc': 'A type which is limited to forms which YARA rules can match.'}),

            ('it:app:yara:matched', ('guid', {}), {
                'interfaces': (
                    ('base:matched', {'template': {'rule': 'YARA rule',
                                                    'rule:type': 'it:app:yara:rule',
                                                    'target:type': 'it:app:yara:target'}}),
                ),
                'props': (),
                'doc': 'An instance of a YARA rule matching a target.'}),

            ('it:sec:stix:bundle', ('guid', {}), {
                'props': (
                    ('id', ('base:id', {}), {
                        'doc': 'The id field from the STIX bundle.'}),
                ),
                'doc': 'A STIX bundle.'}),

            ('it:sec:stix:confidence', ('int', {'min': 0, 'max': 100}), {
                'doc': 'A confidence score from STIX.'}),

            ('it:sec:stix:indicator', ('guid', {}), {
                'props': (
                    ('id', ('base:id', {}), {
                        'doc': 'The STIX id field from the indicator pattern.'}),

                    ('name', ('str', {}), {
                        'doc': 'The name of the STIX indicator pattern.'}),

                    ('confidence', ('it:sec:stix:confidence', {}), {
                        'doc': 'The confidence field from the STIX indicator.'}),

                    ('revoked', ('bool', {}), {
                        'doc': 'The revoked field from the STIX indicator.'}),

                    ('desc', ('text', {}), {
                        'doc': 'The description field from the STIX indicator.'}),

                    ('pattern', ('str', {}), {
                        'doc': 'The STIX indicator pattern text.'}),

                    ('pattern_type', ('it:av:pattern:type', {}), {
                        'doc': 'The STIX indicator pattern type.'}),

                    ('created', ('time', {}), {
                        'doc': 'The time that the indicator pattern was first created.'}),

                    ('updated', ('time', {}), {
                        'doc': 'The time that the indicator pattern was last modified.'}),

                    ('labels', ('str', {}), {
                        'array': {},
                        'doc': 'The label strings embedded in the STIX indicator pattern.'}),

                    ('valid_from', ('time', {}), {
                        'doc': 'The valid_from field from the STIX indicator.'}),

                    ('valid_until', ('time', {}), {
                        'doc': 'The valid_until field from the STIX indicator.'}),
                ),
                'doc': 'A STIX indicator pattern.'}),

            ('it:app:sigma:rule', ('meta:rule', {}), {
                'template': {'title': 'Sigma rule', 'syntax': 'yaml'},
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'name'}},
                        {'type': 'prop', 'opts': {'name': 'created'}},
                        {'type': 'prop', 'opts': {'name': 'updated'}},
                        {'type': 'prop', 'opts': {'name': 'creator:name'}},
                        {'type': 'prop', 'opts': {'name': 'text'}},
                    ),
                },
                'props': (),
                'doc': 'A Sigma rule.'}),

            ('it:app:sigma:matched', ('guid', {}), {
                'interfaces': (
                    ('base:matched', {'template': {'rule': 'Sigma rule',
                                       'rule:type': 'it:app:sigma:rule',
                                       'target:type': 'it:log:event'}}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'sensor::name'}},
                        {'type': 'prop', 'opts': {'name': 'target::product::name'}},
                        {'type': 'prop', 'opts': {'name': 'rule::name'}},
                        {'type': 'prop', 'opts': {'name': 'target::host:name'}},
                        {'type': 'prop', 'opts': {'name': 'target::mesg'}},
                    ),
                },
                'props': (
                    ('sensor', ('it:host', {}), {
                        'doc': 'The sensor host node that produced the match.'}),
                ),
                'doc': 'An instance of a Sigma rule hit.'}),

            ('it:app:snort:rule', ('meta:rule', {}), {
                'template': {'title': 'Snort rule', 'syntax': 'snort'},
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'name'}},
                        {'type': 'prop', 'opts': {'name': 'created'}},
                        {'type': 'prop', 'opts': {'name': 'updated'}},
                        {'type': 'prop', 'opts': {'name': 'creator:name'}},
                        {'type': 'prop', 'opts': {'name': 'text'}},
                    ),
                },
                'props': (
                    ('engine', ('int', {}), {
                        'doc': 'The snort engine ID which can parse and evaluate the rule text.'}),
                ),
                'doc': 'A snort rule.'}),

            ('it:app:snort:matched', ('guid', {}), {
                'interfaces': (
                    ('base:matched', {'template': {'rule': 'Snort rule',
                                       'rule:type': 'it:app:snort:rule',
                                       'target:type': 'inet:flow'}}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'sensor::name'}},
                        {'type': 'prop', 'opts': {'name': 'rule::name'}},
                        {'type': 'prop', 'opts': {'name': 'target::client'}},
                        {'type': 'prop', 'opts': {'name': 'target::server'}},
                    ),
                },
                'props': (
                    ('sensor', ('it:host', {}), {
                        'doc': 'The sensor host node that produced the match.'}),

                    ('dropped', ('bool', {}), {
                        'doc': 'Set to true if the network traffic was dropped due to the match.'}),
                ),
                'doc': 'An instance of a snort rule hit.'}),

            ('it:app:suricata:rule', ('meta:rule', {}), {
                'template': {'title': 'Suricata rule', 'syntax': 'suricata'},
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'name'}},
                        {'type': 'prop', 'opts': {'name': 'created'}},
                        {'type': 'prop', 'opts': {'name': 'updated'}},
                        {'type': 'prop', 'opts': {'name': 'creator:name'}},
                        {'type': 'prop', 'opts': {'name': 'text'}},
                    ),
                },
                'props': (),
                'doc': 'A suricata rule.'}),

            ('it:app:suricata:matched', ('guid', {}), {
                'interfaces': (
                    ('base:matched', {'template': {'rule': 'Suricata rule',
                                       'rule:type': 'it:app:suricata:rule',
                                       'target:type': 'inet:flow'}}),
                ),
                'display': {
                    'columns': (
                        {'type': 'prop', 'opts': {'name': 'time'}},
                        {'type': 'prop', 'opts': {'name': 'sensor::name'}},
                        {'type': 'prop', 'opts': {'name': 'rule::name'}},
                        {'type': 'prop', 'opts': {'name': 'target::client'}},
                        {'type': 'prop', 'opts': {'name': 'target::server'}},
                    ),
                },
                'props': (
                    ('sensor', ('it:host', {}), {
                        'doc': 'The sensor host node that produced the match.'}),

                    ('dropped', ('bool', {}), {
                        'doc': 'Set to true if the network traffic was dropped due to the match.'}),
                ),
                'doc': 'An instance of a suricata rule hit.'}),

            ('it:sec:c2:config', ('guid', {}), {
                'props': (
                    ('family', ('it:softwarename', {}), {
                        'doc': 'The name of the software family which uses the config.'}),

                    ('file', ('file:bytes', {}), {
                        'doc': 'The file that the C2 config was extracted from.'}),

                    ('decoys', ('inet:url', {}), {
                        'array': {'uniq': False, 'sorted': False},
                        'doc': 'An array of URLs used as decoy connections to obfuscate the C2 servers.'}),

                    ('servers', ('inet:url', {}), {
                        'array': {'uniq': False, 'sorted': False},
                        'doc': 'An array of connection URLs built from host/port/passwd combinations.'}),

                    ('proxies', ('inet:url', {}), {
                        'array': {'uniq': False, 'sorted': False},
                        'doc': 'An array of proxy URLs used to communicate with the C2 server.'}),

                    ('listens', ('inet:url', {}), {
                        'array': {'uniq': False, 'sorted': False},
                        'doc': 'An array of listen URLs that the software should bind.'}),

                    ('dns:resolvers', ('inet:server', {}), {
                        'array': {'uniq': False, 'sorted': False},
                        'doc': 'An array of inet:servers to use when resolving DNS names.'}),

                    ('mutex', ('it:dev:str', {}), {
                        'doc': 'The mutex that the software uses to prevent multiple-installations.'}),

                    ('campaigncode', ('it:dev:str', {}), {
                        'doc': 'The operator selected string used to identify the campaign or group of targets.'}),

                    ('crypto:key', ('crypto:key', {}), {
                        'doc': 'Static key material used to encrypt C2 communications.'}),

                    ('connect:delay', ('duration', {}), {
                        'doc': 'The time delay from first execution to connecting to the C2 server.'}),

                    ('connect:interval', ('duration', {}), {
                        'doc': 'The configured duration to sleep between connections to the C2 server.'}),

                    ('raw', ('data', {}), {
                        'doc': 'A JSON blob containing the raw config extracted from the binary.'}),

                    ('http:headers', ('inet:http:header', {}), {
                        'array': {'uniq': False, 'sorted': False},
                        'doc': 'An array of HTTP headers that the sample should transmit to the C2 server.'}),
                ),
                'doc': 'An extracted C2 config from an executable.'}),

            ('it:host:tenancy', ('guid', {}), {
                'props': (
                    ('parent', ('it:host', {}), {
                        'doc': 'The host which provides runtime resources to the tenant host.'}),

                    ('tenant', ('it:host', {}), {
                        'doc': 'The host which is run within the resources provided by the parent.'}),

                    ('period', ('ival', {}), {
                        'doc': 'The period when the host tenancy was active.'}),
                ),
                'doc': 'A time window where a host was a tenant run by another host.'}),

            ('it:software:image:type:taxonomy', ('taxonomy', {}), {
                'interfaces': (
                    ('meta:taxonomy', {}),
                ),
                'props': (),
                'doc': 'A hierarchical taxonomy of software image types.'}),

            ('it:software:image', ('guid', {}), {
                'interfaces': (
                    ('inet:service:object', {
                        'template': {'service:base': 'software image'}}),
                ),
                'props': (
                    ('name', ('it:softwarename', {}), {
                        'doc': 'The name of the image.'}),

                    ('type', ('it:software:image:type:taxonomy', {}), {
                        'doc': 'The type of software image.'}),

                    ('published', ('time', {}), {
                        'doc': 'The time the image was published.'}),

                    ('publisher', ('entity:contact', {}), {
                        'doc': 'The contact information of the org or person who published the image.'}),

                    ('parents', ('it:software:image', {}), {
                        'array': {'uniq': False, 'sorted': False},
                        'doc': 'An array of parent images in precedence order.'}),
                ),
                'doc': 'The base image used to create a container or OS.'}),

            ('it:storage:mount', ('guid', {}), {
                'props': (
                    ('host', ('it:host', {}), {
                        'doc': 'The host that has mounted the volume.'}),

                    ('volume', ('it:storage:volume', {}), {
                        'doc': 'The volume that the host has mounted.'}),

                    ('path', ('file:path', {}), {
                        'doc': 'The path where the volume is mounted in the host filesystem.'}),
                ),
                'doc': 'A storage volume that has been attached to an image.'}),

            ('it:storage:volume', ('guid', {}), {
                'props': (
                    ('id', ('base:id', {}), {
                        'doc': 'The unique volume ID.'}),

                    ('name', ('base:name', {}), {
                        'doc': 'The name of the volume.'}),

                    ('type', ('it:storage:volume:type:taxonomy', {}), {
                        'doc': 'The type of storage volume.'}),

                    ('size', ('size', {}), {
                        'doc': 'The size of the volume in bytes.'}),
                ),
                'doc': 'A physical or logical storage volume that can be attached to a physical/virtual machine or container.'}),

            ('it:storage:volume:type:taxonomy', ('taxonomy', {}), {
                'ex': 'network.smb',
                'interfaces': (
                    ('meta:taxonomy', {}),
                ),
                'props': (),
                'doc': 'A hierarchical taxonomy of storage volume types.'}),
        ),
        'interfaces': (

            ('it:component', {
                'template': {'title': 'component'},
                'interfaces': (
                    ('meta:havable', {}),
                    ('geo:locatable', {}),
                    ('meta:observable', {}),
                    ('entity:creatable', {}),
                    ('risk:exploitable', {}),
                ),
                'props': (

                    ('hardware', ('it:hardware', {}), {
                        'doc': 'The hardware specification of the {title}.'}),

                    ('parent', ('it:component', {}), {
                        'doc': 'The parent {title} which this {title} is part of.'}),

                    ('serial', ('base:id', {}), {
                        'doc': 'The serial number of the {title}.'}),

                    ('period', ('phys:lifespan', {}), {
                        'doc': 'The period when the {title} existed, from its creation until it was retired or destroyed.'}),
                ),
                'doc': 'Properties common to hardware components.'}),

            ('it:host:identifier', {
                'doc': 'An interface which is implemented by host identifier forms.'}),

            ('it:host:exec', {
                'template': {'title': 'activity'},
                'props': (

                    ('exe', ('file:bytes', {}), {
                        'deprecated': {'eoldate': '2027-01-01'},
                        'doc': 'The executable file which caused the {title}.'}),

                    ('host', ('it:host', {}), {
                        'doc': 'The host on which the {title} occurred.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'deprecated': {'eoldate': '2027-01-01'},
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'Properties common to runtime events and activity on a host.'}),

            ('it:host:event', {
                'template': {'title': 'event'},
                'interfaces': (
                    ('base:event', {}),
                    ('it:host:exec', {}),
                ),
                'props': (
                    ('proc', ('it:exec:proc', {}), {
                        'doc': 'The process which caused the {title}.'}),

                    ('thread', ('it:exec:thread', {}), {
                        'doc': 'The thread which caused the {title}.'}),

                    ('exe', ('file:bytes', {}), {
                        'doc': 'The executable file which caused the {title}.'}),

                    ('sandbox:file', ('file:bytes', {}), {
                        'doc': 'The initial sample given to a sandbox environment to analyze.'}),
                ),
                'doc': 'An event which occurred on a host.'}),

            ('it:host:activity', {
                'template': {'title': 'activity'},
                'interfaces': (
                    ('base:activity', {}),
                    ('it:host:exec', {}),
                ),
                'doc': 'Activity which occurred on a host.'}),
        ),
        'edges': (

            (('it:sec:stix:indicator', 'detects', 'entity:campaign'), {
                'doc': 'The STIX indicator detects the campaign.'}),

            (('it:sec:stix:indicator', 'detects', 'entity:contact'), {
                'doc': 'The STIX indicator detects the entity.'}),

            (('it:sec:stix:indicator', 'detects', 'it:software'), {
                'doc': 'The STIX indicator detects the software.'}),

            (('it:sec:stix:indicator', 'detects', 'meta:technique'), {
                'doc': 'The STIX indicator detects the technique.'}),

            (('it:sec:stix:indicator', 'detects', 'ou:org'), {
                'doc': 'The STIX indicator detects the organization.'}),

            (('it:software', 'runson', 'it:software'), {
                'doc': 'The source software can be run within the target software.'}),

            (('it:software', 'runson', 'it:hardware'), {
                'doc': 'The source software can be run on the target hardware.'}),

            (('it:software', 'uses', 'meta:technique'), {
                'doc': 'The software uses the technique.'}),

            (('it:software', 'uses', 'risk:vuln'), {
                'doc': 'The software uses the vulnerability.'}),

            (('it:software', 'uses', 'inet:service:platform'), {
                'doc': 'The software uses the platform.'}),

            (('it:software', 'creates', 'file:exemplar:entry'), {
                'doc': 'The software creates the file entry.'}),

            (('it:software', 'creates', 'it:os:windows:registry:entry'), {
                'doc': 'The software creates the Microsoft Windows registry entry.'}),

            (('it:software', 'creates', 'it:os:windows:service'), {
                'doc': 'The software creates the Microsoft Windows service.'}),

            (('it:exec:query', 'found', None), {
                'doc': 'The target node was returned as a result of running the query.'}),

            (('it:app:sigma:rule', 'detects', 'risk:vuln'), {
                'doc': 'The Sigma rule detects use of the vulnerability.'}),

            (('it:app:sigma:rule', 'detects', 'it:software'), {
                'doc': 'The Sigma rule detects use of the software.'}),

            (('it:app:sigma:rule', 'detects', 'meta:technique'), {
                'doc': 'The Sigma rule detects use of the technique.'}),

            (('it:app:sigma:rule', 'detects', 'it:softwarename'), {
                'doc': 'The Sigma rule detects the named software.'}),

            (('it:app:snort:rule', 'detects', 'risk:vuln'), {
                'doc': 'The snort rule detects use of the vulnerability.'}),

            (('it:app:snort:rule', 'detects', 'it:software'), {
                'doc': 'The snort rule detects use of the software.'}),

            (('it:app:snort:rule', 'detects', 'meta:technique'), {
                'doc': 'The snort rule detects use of the technique.'}),

            (('it:app:snort:rule', 'detects', 'it:softwarename'), {
                'doc': 'The snort rule detects the named software.'}),

            (('it:app:suricata:rule', 'detects', 'risk:vuln'), {
                'doc': 'The suricata rule detects use of the vulnerability.'}),

            (('it:app:suricata:rule', 'detects', 'it:software'), {
                'doc': 'The suricata rule detects use of the software.'}),

            (('it:app:suricata:rule', 'detects', 'meta:technique'), {
                'doc': 'The suricata rule detects use of the technique.'}),

            (('it:app:suricata:rule', 'detects', 'it:softwarename'), {
                'doc': 'The suricata rule detects the named software.'}),

            (('it:app:yara:rule', 'detects', 'it:software'), {
                'doc': 'The YARA rule detects the software.'}),

            (('it:app:yara:rule', 'detects', 'meta:technique'), {
                'doc': 'The YARA rule detects the technique.'}),

            (('it:app:yara:rule', 'detects', 'risk:vuln'), {
                'doc': 'The YARA rule detects the vulnerability.'}),

            (('it:app:yara:rule', 'detects', 'it:softwarename'), {
                'doc': 'The YARA rule detects the named software.'}),

            (('it:dev:repo', 'has', 'inet:url'), {
                'doc': 'The repo has content hosted at the URL.'}),

            (('it:dev:repo:commit', 'has', 'it:dev:repo:entry'), {
                'doc': 'The file entry is present in the commit version of the repository.'}),

            (('it:log:event', 'about', None), {
                'doc': 'The it:log:event is about the target node.'}),

            (('it:software', 'uses', 'it:software'), {
                'doc': 'The source software uses the target software.'}),

            (('it:software', 'has', 'it:software'), {
                'doc': 'The source software directly includes the target software.'}),

            (('it:sec:stix:indicator', 'detects', None), {
                'doc': 'The STIX indicator can detect evidence of the target node.'}),

            (('it:os:windows:service', 'ledto', 'it:exec:proc'), {
                'doc': 'The service configuration caused the process to be created.'}),
        ),
    },
)
