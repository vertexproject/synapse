import synapse.exc as s_exc

import synapse.lib.json as s_json
import synapse.lib.time as s_time
import synapse.lib.msgpack as s_msgpack

import synapse.lookup.cvss as s_cvss

import synapse.tests.utils as s_test
import synapse.tests.files as s_test_files

VECTORS = [
    (
        # Simple CVSS 3.x
        # https://nvd.nist.gov/vuln-metrics/cvss/v3-calculator?vector=AV:A/AC:L/PR:H/UI:R/S:C/C:H/I:N/A:L/E:P/RL:T/RC:U/CR:H/IR:L/AR:M/MAV:X/MAC:H/MPR:L/MUI:N/MS:U/MC:H/MI:L/MA:N&version=3.1
        'AV:A/AC:L/PR:H/UI:R/S:C/C:H/I:N/A:L/E:P/RL:T/RC:U/CR:H/IR:L/AR:M/MAV:X/MAC:H/MPR:L/MUI:N/MS:U/MC:H/MI:L/MA:N',
        {'version': '3.1', 'base': 6.5, 'temporal': 5.4, 'environmental': 5.6, 'score': 5.6}
    ),
    (
        # Simple CVSS 3.x
        # https://nvd.nist.gov/vuln-metrics/cvss/v3-calculator?vector=AV:A/AC:L/PR:H/UI:R/S:U/C:H/I:N/A:L/E:P/RL:T/RC:U/CR:H/IR:L/AR:M/MAV:X/MAC:H/MPR:L/MUI:N/MS:C/MC:H/MI:L/MA:N&version=3.1
        'AV:A/AC:L/PR:H/UI:R/S:U/C:H/I:N/A:L/E:P/RL:T/RC:U/CR:H/IR:L/AR:M/MAV:X/MAC:H/MPR:L/MUI:N/MS:C/MC:H/MI:L/MA:N',
        {'version': '3.1', 'base': 4.9, 'temporal': 4.1, 'environmental': 6.6, 'score': 6.6}
    ),
    (
        # no temporal; partial environmental
        # https://nvd.nist.gov/vuln-metrics/cvss/v3-calculator?vector=AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L/CR:L/IR:X/AR:X/MAV:X/MAC:X/MPR:X/MUI:X/MS:X/MC:X/MI:X/MA:X&version=3.1
        'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L/CR:L/IR:X/AR:X/MAV:X/MAC:X/MPR:X/MUI:X/MS:X/MC:X/MI:X/MA:X',
        {'version': '3.1', 'base': 4.6, 'temporal': None, 'environmental': 4.2, 'score': 4.2}
    ),
    (
        # temporal fully populated; partial environmental (only CR)
        # https://nvd.nist.gov/vuln-metrics/cvss/v3-calculator?vector=AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L/E:U/RL:O/RC:U/CR:L/IR:X/AR:X/MAV:X/MAC:X/MPR:X/MUI:X/MS:X/MC:X/MI:X/MA:X&version=3.1
        'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L/E:U/RL:O/RC:U/CR:L/IR:X/AR:X/MAV:X/MAC:X/MPR:X/MUI:X/MS:X/MC:X/MI:X/MA:X',
        {'version': '3.1', 'base': 4.6, 'temporal': 3.7, 'environmental': 3.4, 'score': 3.4}
    ),
    (
        # https://nvd.nist.gov/vuln-metrics/cvss/v2-calculator?vector=(AV:L/AC:L/Au:M/C:P/I:C/A:N/E:ND/RL:TF/RC:ND/CDP:N/TD:ND/CR:ND/IR:ND/AR:ND)
        '(AV:L/AC:L/Au:M/C:P/I:C/A:N/E:ND/RL:TF/RC:ND/CDP:N/TD:ND/CR:ND/IR:ND/AR:ND)',
        {'version': '2', 'base': 5.0, 'temporal': 4.5, 'environmental': 4.5, 'score': 4.5}
    ),
    (
        # https://nvd.nist.gov/vuln-metrics/cvss/v2-calculator?vector=(AV:L/AC:L/Au:M/C:P/I:C/A:N/E:ND/RL:OF/RC:ND/CDP:N/TD:ND/CR:ND/IR:ND/AR:ND)
        '(AV:L/AC:L/Au:M/C:P/I:C/A:N/E:ND/RL:OF/RC:ND/CDP:N/TD:ND/CR:ND/IR:ND/AR:ND)',
        {'version': '2', 'base': 5.0, 'temporal': 4.4, 'environmental': 4.3, 'score': 4.3}
    ),
    (
        # https://nvd.nist.gov/vuln-metrics/cvss/v2-calculator?vector=(AV:N/AC:L/Au:N/C:N/I:N/A:C/E:F/RL:OF/RC:C/CDP:H/TD:H/CR:M/IR:M/AR:H)
        '(AV:N/AC:L/Au:N/C:N/I:N/A:C/E:F/RL:OF/RC:C/CDP:H/TD:H/CR:M/IR:M/AR:H)',
        {'version': '2', 'base': 7.8, 'temporal': 6.4, 'environmental': 9.1, 'score': 9.1}
    ),
    (
        # CVSS2 format #1
        # https://nvd.nist.gov/vuln-metrics/cvss/v2-calculator?vector=AV:L/AC:L/Au:M/C:P/I:C/A:N
        'CVSS2#AV:L/AC:L/Au:M/C:P/I:C/A:N',
        {'version': '2', 'base': 5.0, 'temporal': None, 'environmental': None, 'score': 5.0}
    ),
    (
        # CVSS2 format #2
        # https://nvd.nist.gov/vuln-metrics/cvss/v2-calculator?vector=AV:L/AC:L/Au:M/C:P/I:C/A:N
        '(AV:L/AC:L/Au:M/C:P/I:C/A:N)',
        {'version': '2', 'base': 5.0, 'temporal': None, 'environmental': None, 'score': 5.0}
    ),
    (
        # CVSS2 format #3
        # https://nvd.nist.gov/vuln-metrics/cvss/v2-calculator?vector=AV:L/AC:L/Au:M/C:P/I:C/A:N
        'AV:L/AC:L/Au:M/C:P/I:C/A:N',
        {'version': '2', 'base': 5.0, 'temporal': None, 'environmental': None, 'score': 5.0}
    ),
    (
        # CVSS 3.0
        # https://nvd.nist.gov/vuln-metrics/cvss/v3-calculator?vector=AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L&version=3.0
        'CVSS:3.0/AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L',
        {'version': '3.0', 'base': 4.6, 'temporal': None, 'environmental': None, 'score': 4.6}
    ),
    (
        # CVSS 3.1 format #1 (same vector as CVSS 3.0 above)
        # https://nvd.nist.gov/vuln-metrics/cvss/v3-calculator?vector=AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L&version=3.1
        'CVSS:3.1/AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L',
        {'version': '3.1', 'base': 4.6, 'temporal': None, 'environmental': None, 'score': 4.6}
    ),
    (
        # CVSS 3.1 format #2 (same vector as CVSS 3.0 above)
        # https://nvd.nist.gov/vuln-metrics/cvss/v3-calculator?vector=(AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L)&version=3.1
        '(AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L)',
        {'version': '3.1', 'base': 4.6, 'temporal': None, 'environmental': None, 'score': 4.6}
    ),
    (
        # CVSS 3.1 format #3 (same vector as CVSS 3.0 above)
        # https://nvd.nist.gov/vuln-metrics/cvss/v3-calculator?vector=AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L&version=3.1
        'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L',
        {'version': '3.1', 'base': 4.6, 'temporal': None, 'environmental': None, 'score': 4.6}
    ),
    (
        # Scores are all zeroes
        # https://nvd.nist.gov/vuln-metrics/cvss/v3-calculator?vector=AV:N/AC:H/PR:H/UI:R/S:C/C:N/I:N/A:N/E:H/RL:U/RC:C/CR:H/IR:H/AR:H/MAV:A/MAC:H/MPR:H/MUI:R/MS:C/MC:N/MI:N/MA:N&version=3.1
        'AV:N/AC:H/PR:H/UI:R/S:C/C:N/I:N/A:N/E:H/RL:U/RC:C/CR:H/IR:H/AR:H/MAV:A/MAC:H/MPR:H/MUI:R/MS:C/MC:N/MI:N/MA:N',
        {'version': '3.1', 'base': 0.0, 'temporal': 0.0, 'environmental': 0.0, 'score': 0.0}
    ),
    (
        # Base and temporal are zero, environmental and overall non-zero
        # https://nvd.nist.gov/vuln-metrics/cvss/v2-calculator?vector=(AV:N/AC:L/Au:N/C:N/I:N/A:N/E:U/RL:OF/RC:UC/CDP:H/TD:H/CR:H/IR:H/AR:H)
        '(AV:N/AC:L/Au:N/C:N/I:N/A:N/E:U/RL:OF/RC:UC/CDP:H/TD:H/CR:H/IR:H/AR:H)',
        {'version': '2', 'base': 0.0, 'temporal': 0.0, 'environmental': 5.0, 'score': 5.0}
    ),
    (
        # CVSS 2, no temporal score, overall from environmental
        # https://nvd.nist.gov/vuln-metrics/cvss/v2-calculator?vector=(AV:N/AC:L/Au:N/C:N/I:N/A:N/CDP:H/TD:H/CR:H/IR:H/AR:H)
        '(AV:N/AC:L/Au:N/C:N/I:N/A:N/CDP:H/TD:H/CR:H/IR:H/AR:H)',
        {'version': '2', 'base': 0.0, 'temporal': None, 'environmental': 5.0, 'score': 5.0}
    ),
    (
        # CVSS 3.x, no environmental score, overall from temporal
        # https://nvd.nist.gov/vuln-metrics/cvss/v3-calculator?vector=AV:A/AC:H/PR:H/UI:R/S:C/C:H/I:H/A:L/E:F/RL:U/RC:C&version=3.1
        'CVSS:3.1/AV:A/AC:H/PR:H/UI:R/S:C/C:H/I:H/A:L/E:F/RL:U/RC:C',
        {'version': '3.1', 'base': 7.2, 'temporal': 7.0, 'environmental': None, 'score': 7.0}
    ),
    (
        # CVSS 2, no environmental score, overall from temporal
        # https://nvd.nist.gov/vuln-metrics/cvss/v2-calculator?vector=(AV:N/AC:L/Au:N/C:N/I:N/A:N/CDP:H/TD:H/CR:H/IR:H/AR:H)
        '(AV:N/AC:L/Au:N/C:C/I:N/A:N/E:POC/RL:ND/RC:ND)',
        {'version': '2', 'base': 7.8, 'temporal': 7.0, 'environmental': None, 'score': 7.0}
    )
]

VECTORS_BAD_VERSION = [
    ('CVSS2#AV:L/Au:L/C:P/I:C/A:N', '3.1', 'CVSS2#AV, Au'),
    ('(AV:L/AC:L/Au:M/I:C/A:N)', '3.1', 'Au'),
    ('AV:L/AC:L/Au:M/C:P/A:N', '3.1', 'Au'),
    ('CVSS:3.0/AV:N/AC:H/UI:R/S:U/C:L/I:L/A:L', '2', 'CVSS, UI, S'),
    ('CVSS:3.1/AV:N/AC:H/PR:L/S:U/C:L/I:L/A:L', '2', 'CVSS, PR, S'),
    ('(AV:N/AC:H/PR:L/UI:R/S:U/I:L/A:L)', '2', 'PR, UI, S'),
    ('AV:N/PR:L/UI:R/S:U/C:L/I:L/A:L', '2', 'PR, UI, S'),
]

VECTORS_MISSING_MANDATORY = [
    ('CVSS2#AV:L/Au:L/C:P/I:C/A:N', 'AC'),
    ('(AV:L/AC:L/Au:M/I:C/A:N)', 'C'),
    ('AV:L/AC:L/Au:M/C:P/A:N', 'I'),
    ('CVSS:3.0/AV:N/AC:H/UI:R/S:U/C:L/I:L/A:L', 'PR'),
    ('CVSS:3.1/AV:N/AC:H/PR:L/S:U/C:L/I:L/A:L', 'UI'),
    ('(AV:N/AC:H/PR:L/UI:R/S:U/I:L/A:L)', 'C'),
    ('AV:N/PR:L/UI:R/S:U/C:L/I:L/A:L', 'AC'),
    ('PR:L/UI:R/S:U/C:L/I:L/A:L', 'AV, AC'),
    ('UI:R/S:U/C:L/I:L/A:L', 'AV, AC, PR'),
]

VECTORS_INVALID_VALUE = [
    ('CVSS2#AV:L/AC:L/Au:Z/C:P/I:C/A:N', 'Au:Z'),
    ('(AV:L/AC:L/Au:M/C:Z/I:C/A:N)', 'C:Z'),
    ('AV:L/AC:L/Au:M/C:P/I:Z/A:N', 'I:Z'),
    ('CVSS:3.0/AV:N/AC:H/PR:Z/UI:R/S:U/C:L/I:L/A:L', 'PR:Z'),
    ('CVSS:3.1/AV:N/AC:Z/PR:L/UI:R/S:U/C:L/I:L/A:L', 'AC:Z'),
    ('(AV:N/AC:H/PR:L/UI:Z/S:U/C:L/I:L/A:L)', 'UI:Z'),
    ('AV:N/AC:H/PR:L/UI:R/S:Z/C:L/I:L/A:L', 'S:Z'),
    ('AV:N/AC:H/PR:L/UI:R/S:Z/C:Z/I:L/A:L', 'S:Z, C:Z'),
    ('AV:N/AC:H/PR:L/UI:R/S:Z/C:Z/I:Z/A:L', 'S:Z, C:Z, I:Z'),
]

VECTORS_DUPLICATE_METRIC = [
    ('CVSS2#AV:L/AC:L/Au:M/Au:M/C:P/I:C/A:N', 'Au'),
    ('(AV:L/AC:L/Au:M/C:P/C:P/I:C/A:N)', 'C'),
    ('AV:L/AC:L/Au:M/C:P/I:C/I:C/A:N', 'I'),
    ('CVSS:3.0/AV:N/AC:H/PR:L/PR:L/UI:R/S:U/C:L/I:L/A:L', 'PR'),
    ('CVSS:3.1/AV:N/AC:H/PR:L/UI:R/UI:R/S:U/C:L/I:L/A:L', 'UI'),
    ('(AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L/A:L)', 'A'),
    ('AV:N/AC:H/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L', 'AC'),
    ('AV:N/AC:H/AC:H/PR:L/PR:L/UI:R/S:U/C:L/I:L/A:L', 'AC, PR'),
    ('AV:N/AC:H/AC:H/PR:L/PR:L/UI:R/UI:R/S:U/C:L/I:L/A:L', 'AC, PR, UI'),
]

VECTORS_MALFORMED = [
    # Double /
    'CVSS2#AV:L//AC:L/Au:M/C:P/I:C/A:N',
    '(AV:L/AC:L//Au:M/C:P/I:C/A:N)',
    'AV:L/AC:L//Au:M/C:P/I:C/A:N',
    'CVSS:3.0//AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L',
    'CVSS:3.1/AV:N//AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L',
    '(AV:N/AC:H/PR:L//UI:R/S:U/C:L/I:L/A:L)',
    'AV:N/AC:H/PR:L//UI:R/S:U/C:L/I:L/A:L',

    # Double :
    'CVSS2#AV:L/AC::L/Au:M/C:P/I:C/A:N',
    '(AV:L/AC:L/Au:M/C::P/I:C/A:N)',
    'AV:L/AC:L/Au:M/C:P/I::C/A:N',
    'CVSS:3.0/AV:N/AC:H/PR::L/UI:R/S:U/C:L/I:L/A:L',
    'CVSS:3.1/AV:N/AC:H/PR:L/UI::R/S:U/C:L/I:L/A:L',
    '(AV:N/AC:H/PR:L/UI:R/S:U/C:L/I::L/A:L)',
    'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A::L',

    # Missing /
    'CVSS2#AV:LAC:L/Au:M/C:P/I:C/A:N',
    '(AV:L/AC:L/Au:MC:P/I:C/A:N)',
    'AV:L/AC:L/Au:M/C:PI:C/A:N',
    'CVSS:3.0/AV:N/AC:H/PR:LUI:R/S:U/C:L/I:L/A:L',
    'CVSS:3.1/AV:N/AC:H/PR:L/UI:RS:U/C:L/I:L/A:L',
    '(AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:LA:L)',
    'AV:NAC:H/PR:L/UI:R/S:U/C:L/I:L/A:L',

    # Missing :
    'CVSS2#AV:L/ACL/Au:M/C:P/I:C/A:N',
    '(AV:L/AC:L/Au:M/CP/I:C/A:N)',
    'AV:L/AC:L/Au:M/C:P/IC/A:N',
    'CVSS:3.0/AV:N/AC:H/PRL/UI:R/S:U/C:L/I:L/A:L',
    'CVSS:3.1/AV:N/AC:H/PR:L/UIR/S:U/C:L/I:L/A:L',
    '(AV:N/AC:H/PR:L/UI:R/S:U/C:L/IL/A:L)',
    'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/AL',
]

VECTORS_UNNORMAL = [
    (
        'S:C/C:H/I:N/A:L/E:P/RL:T/AV:A/AC:L/PR:H/UI:R/RC:U/CR:H/IR:L/AR:M/MAV:X/MAC:H/MPR:L/MUI:N/MS:U/MC:H/MI:L/MA:N',
        'AV:A/AC:L/PR:H/UI:R/S:C/C:H/I:N/A:L/E:P/RL:T/RC:U/CR:H/IR:L/AR:M/MAC:H/MPR:L/MUI:N/MS:U/MC:H/MI:L/MA:N'
    ),
    (
        'AV:A/AC:L/PR:H/UI:R/S:U/RC:U/CR:H/IR:L/AR:M/MAV:X/C:H/I:N/A:L/E:P/RL:T/MAC:H/MPR:L/MUI:N/MS:C/MC:H/MI:L/MA:N',
        'AV:A/AC:L/PR:H/UI:R/S:U/C:H/I:N/A:L/E:P/RL:T/RC:U/CR:H/IR:L/AR:M/MAC:H/MPR:L/MUI:N/MS:C/MC:H/MI:L/MA:N'
    ),
    (
        'MAV:X/MAC:X/MPR:X/MUI:X/MS:X/MC:X/MI:X/MA:X/AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L/CR:L/IR:X/AR:X',
        'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L/CR:L'
    ),
    (
        'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L/E:U/RL:O/RC:U/CR:L/IR:X/AR:X/MAV:X/MAC:X/MPR:X/MUI:X/MS:X/MC:X/MI:X/MA:X',
        'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L/E:U/RL:O/RC:U/CR:L'
    ),
    (
        '(AV:L/AC:L/Au:M/C:P/I:C/A:N/E:ND/RL:TF/RC:ND/CDP:N/TD:ND/CR:ND/IR:ND/AR:ND)',
        'AV:L/AC:L/Au:M/C:P/I:C/A:N/RL:TF/CDP:N'
    ),
    (
        '(AV:L/AC:L/Au:M/C:P/I:C/A:N/E:ND/RL:OF/RC:ND/CDP:N/TD:ND/CR:ND/IR:ND/AR:ND)',
        'AV:L/AC:L/Au:M/C:P/I:C/A:N/RL:OF/CDP:N'
    ),
    (
        '(AV:N/AC:L/Au:N/C:N/I:N/A:C/E:F/RL:OF/RC:C/CDP:H/TD:H/CR:M/IR:M/AR:H)',
        'AV:N/AC:L/Au:N/C:N/I:N/A:C/E:F/RL:OF/RC:C/CDP:H/TD:H/CR:M/IR:M/AR:H'
    ),
    (
        'CVSS2#AV:L/AC:L/Au:M/C:P/I:C/A:N',
        'AV:L/AC:L/Au:M/C:P/I:C/A:N'
    ),
    (
        '(AV:L/AC:L/Au:M/I:C/C:P/A:N)',
        'AV:L/AC:L/Au:M/C:P/I:C/A:N'
    ),
    (
        'A:N/I:C/C:P/Au:M/AC:L/AV:L/IR:ND',
        'AV:L/AC:L/Au:M/C:P/I:C/A:N'
    ),
    (
        'A:N/I:C/C:P/Au:M/AC:L/AV:L',
        'AV:L/AC:L/Au:M/C:P/I:C/A:N'
    ),
    (
        'CVSS:3.0/AV:N/AC:H/PR:L/A:L/UI:R/S:U/C:L/I:L',
        'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L'
    ),
    (
        'CVSS:3.1/AV:N/AC:H/PR:L/A:L/UI:R/S:U/C:L/I:L',
        'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L'
    ),
    (
        '(AV:N/AC:H/UI:R/PR:L/S:U/C:L/I:L/A:L)',
        'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L'
    ),
    (
        'AV:N/AC:H/UI:R/PR:L/S:U/C:L/I:L/A:L',
        'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L'
    ),
    (
        '(AV:N/AC:L/Au:N/C:C/I:N/A:N/E:POC/RL:ND/RC:ND)',
        'AV:N/AC:L/Au:N/C:C/I:N/A:N/E:POC'
    )
]

class InfoSecTest(s_test.SynTest):

    async def test_stormlib_infosec_vectToScore(self):

        async with self.getTestCore() as core:

            cmd = 'return($lib.infosec.cvss.vectToScore($vect, $vers))'

            for vect, score in VECTORS:
                valu = await core.callStorm(cmd, opts={'vars': {'vect': vect, 'vers': None}})
                valu.pop('normalized')
                self.eq(score, valu)

            # test for invalid version being specified
            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm(cmd, opts={'vars': {'vect': 'DOESNT_MATTER', 'vers': '1.0'}})
            self.isin(f'Valid values for vers are: {s_cvss.versions + [None]}, got 1.0', exc.exception.get('mesg'))

            # test for vector/version mismatches
            for vect, vers, err in VECTORS_BAD_VERSION:
                with self.raises(s_exc.BadDataValu) as exc:
                    await core.callStorm(cmd, opts={'vars': {'vect': vect, 'vers': vers}})
                self.isin(f'Provided vector {vect} contains invalid metrics: {err}', exc.exception.get('mesg'))

            # test for missing mandatory metrics
            for vect, err in VECTORS_MISSING_MANDATORY:
                with self.raises(s_exc.BadDataValu) as exc:
                    await core.callStorm(cmd, opts={'vars': {'vect': vect, 'vers': None}})
                self.isin(f'Provided vector {vect} missing mandatory metric(s): {err}', exc.exception.get('mesg'))

            # test for invalid metric values
            for vect, err in VECTORS_INVALID_VALUE:
                with self.raises(s_exc.BadDataValu) as exc:
                    await core.callStorm(cmd, opts={'vars': {'vect': vect, 'vers': None}})
                self.isin(f'Provided vector {vect} contains invalid metric value(s): {err}', exc.exception.get('mesg'))

            # test for duplicate metrics
            for vect, err in VECTORS_DUPLICATE_METRIC:
                with self.raises(s_exc.BadDataValu) as exc:
                    await core.callStorm(cmd, opts={'vars': {'vect': vect, 'vers': None}})
                self.isin(f'Provided vectors {vect} contains duplicate metrics: {err}', exc.exception.get('mesg'))

            # test for malformed vector string
            for vect in VECTORS_MALFORMED:
                with self.raises(s_exc.BadDataValu) as exc:
                    await core.callStorm(cmd, opts={'vars': {'vect': vect, 'vers': None}})
                self.isin(f'Provided vector {vect} malformed', exc.exception.get('mesg'))

            # test for vector normalization
            for vect, norm in VECTORS_UNNORMAL:
                valu = await core.callStorm(cmd, opts={'vars': {'vect': vect, 'vers': None}})
                self.eq(norm, valu.get('normalized'))

            # test building vectors from metrics
            cmd = 'return($lib.infosec.cvss.metricsToVect($metrics))'
            for vect, _ in VECTORS:
                if vect.startswith('(') or vect.endswith(')'):
                    continue

                # Shuffle the metric order, vectToScore normalization is the expected result
                norm = (await core.callStorm('return($lib.infosec.cvss.vectToScore($vect))',
                                             opts={'vars': {'vect': vect}})).get('normalized')

                for tag in s_cvss.tags.values():
                    vect = vect.removeprefix(tag)

                metrics = dict(m.split(':') for m in vect.split('/'))
                metrics = dict(reversed(list(metrics.items())))

                self.eq(norm, await core.callStorm(cmd, opts={'vars': {'metrics': metrics}}))

            # undefined values are dropped
            metrics = {'AV': 'N', 'AC': 'L', 'Au': 'N', 'C': 'N', 'I': 'N', 'A': 'P', 'E': 'ND'}
            self.eq('AV:N/AC:L/Au:N/C:N/I:N/A:P', await core.callStorm(cmd, opts={'vars': {'metrics': metrics}}))

            metrics = {'A': 'H', 'I': 'N', 'C': 'N', 'S': 'U', 'UI': 'N', 'PR': 'N', 'AC': 'L', 'AV': 'N', 'E': 'X'}
            self.eq('AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H', await core.callStorm(cmd, opts={'vars': {'metrics': metrics}}))

            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm(cmd, opts={'vars': {'metrics': 'AV:N'}})
            self.isin('metricsToVect requires a dictionary, got str.', exc.exception.get('mesg'))

            with self.raises(s_exc.BadArg) as exc:
                await core.callStorm(cmd, opts={'vars': {'metrics': True}})
            self.isin('metricsToVect requires a dictionary, got boolean.', exc.exception.get('mesg'))

            for metrics in ({'AV': 1}, {1: 'N'}, {'AV': None}):
                with self.raises(s_exc.BadArg) as exc:
                    await core.callStorm(cmd, opts={'vars': {'metrics': metrics}})
                self.isin('requires string metric names and values', exc.exception.get('mesg'))

            # Au selects CVSS2, so the CVSS3 only metrics are invalid
            metrics = {'AV': 'N', 'AC': 'L', 'Au': 'N', 'C': 'N', 'I': 'N', 'A': 'P', 'PR': 'N'}
            with self.raises(s_exc.BadDataValu) as exc:
                await core.callStorm(cmd, opts={'vars': {'metrics': metrics}})
            self.isin('contains invalid metrics: PR', exc.exception.get('mesg'))

            with self.raises(s_exc.BadDataValu) as exc:
                await core.callStorm(cmd, opts={'vars': {'metrics': {'AV': 'N', 'AC': 'L', 'C': 'N', 'I': 'N'}}})
            self.isin('missing mandatory metric(s): PR, UI, S, A', exc.exception.get('mesg'))

            with self.raises(s_exc.BadDataValu) as exc:
                await core.callStorm(cmd, opts={'vars': {'metrics': {'AV': 'Z', 'AC': 'L', 'PR': 'N', 'UI': 'N',
                                                                     'S': 'U', 'C': 'N', 'I': 'N', 'A': 'N'}}})
            self.isin('contains invalid metric value(s): AV:Z', exc.exception.get('mesg'))

            # delimiters in a name or value cannot be used to smuggle in additional metrics
            for metrics in ({'AV': 'N/AC:L'}, {'AV:N': 'N'}):
                with self.raises(s_exc.BadDataValu) as exc:
                    await core.callStorm(cmd, opts={'vars': {'metrics': metrics}})
                self.isin('contains an invalid character', exc.exception.get('mesg'))

    async def test_stormlib_infosec_attack_flow(self):

        flow = s_json.loads(s_test_files.getAssetStr('attack_flow/CISA AA22-138B VMWare Workspace (Alt).json'))
        async with self.getTestCore() as core:

            await core.nodes('[ meta:technique=* :id=T1203 :name="exploitation for client execution" ]')

            opts = {'vars': {'flow': flow}}
            msgs = await core.stormlist('$lib.infosec.mitre.attack.flow.ingest($flow)', opts=opts)
            self.stormHasNoWarnErr(msgs)

            opts = {'vars': {'flow': flow}}
            msgs = await core.stormlist('$lib.infosec.mitre.attack.flow.ingest($flow)', opts=opts)
            self.stormHasNoWarnErr(msgs)

            norm = await core.callStorm('return($lib.infosec.mitre.attack.flow.norm($flow))', opts=opts)
            self.nn(norm)
            self.eq(flow.get('id'), norm.get('id'))

            nodes = await core.nodes('entity:contact')
            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'Lauren Parker')
            self.propeq(nodes[0], 'email', 'lparker@mitre.org')
            self.propeq(nodes[0], 'type', 'mitre.attackflow.')
            self.propeq(nodes[0], 'id', 'identity--f258633c-c033-474c-bf81-de5ee1334830')
            contact = nodes[0]

            nodes = await core.nodes('plan:system')
            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'mitre att&ck flow')
            system = nodes[0]

            nodes = await core.nodes('plan:procedure')
            self.len(1, nodes)
            proc = nodes[0]
            self.propeq(proc, 'id', 'attack-flow--ca2783d5-ddf2-441d-af82-9cfa68abead0')
            self.propeq(proc, 'title', 'CISA AA22-138B VMWare Workspace (Alt)')
            self.propeq(proc, 'desc', 'Alternative method used to exploit VMWare Workspace ONE Access')
            self.propeq(proc, 'created', s_time.parse('2023-02-21T14:51:27.768Z'))
            self.propeq(proc, 'updated', s_time.parse('2023-03-10T19:54:29.098Z'))
            self.propeq(proc, 'system', system.repr())
            self.propeq(proc, 'creator', contact.repr())
            self.eq(norm, await proc.getData('mitre:attack:flow'))

            self.len(11, await core.nodes('plan:procedure:step'))
            self.len(10, await core.nodes('plan:procedure:link'))
            self.len(0, await core.nodes('plan:procedure:link:condition'))

            nodes = await core.nodes('plan:procedure :firststep -> plan:procedure:step')
            self.len(1, nodes)
            self.propeq(nodes[0], 'title', 'Exploitation for Client Execution')
            self.propeq(nodes[0], 'procedure', proc.repr())
            self.propeq(nodes[0], 'id', 'attack-action--84454574-3ed2-43eb-979f-66c3d343a71a')

            nodes = await core.nodes('plan:procedure :firststep -> plan:procedure:step :links -> plan:procedure:link :next -> plan:procedure:step')
            self.len(1, nodes)
            self.propeq(nodes[0], 'title', 'Exploitation for Privilege Escalation')

            nodes = await core.nodes('plan:procedure:step -(uses)> meta:technique')
            self.len(1, nodes)
            self.propeq(nodes[0], 'id', 'T1203')

            # Conditions and operators are steps. Links from a condition carry the branch,
            # and a reference to an object which is not in the flow is skipped.
            tmp = s_msgpack.deepcopy(flow)
            actions = {k['name']: k for k in tmp['objects'] if k['type'] == 'attack-action'}
            base = {
                'spec_version': '2.1',
                'created': '2023-02-21T14:51:27.768Z',
                'modified': '2023-02-21T14:51:27.768Z',
                'extensions': s_msgpack.deepcopy(actions['Discovery']['extensions']),
            }
            cond = {
                'type': 'attack-condition',
                'id': 'attack-condition--c6dc2e05-6a8e-4f5c-b5c6-1d1d5d7d2a30',
                'description': 'Script execution succeeded',
                'on_true_refs': [actions['Discovery']['id']],
                'on_false_refs': ['attack-operator--5d1e9a1b-9c1c-4f8e-a3a5-0e4a4f0a8e44'],
                **base,
            }
            oper = {
                'type': 'attack-operator',
                'id': 'attack-operator--5d1e9a1b-9c1c-4f8e-a3a5-0e4a4f0a8e44',
                'operator': 'AND',
                'effect_refs': [
                    actions['Archive Collected Data']['id'],
                    'attack-action--0f6d4b6e-3a52-4c0e-8b0e-6e2d2b8a1f77',
                ],
                **base,
            }
            first = actions['Exploitation for Client Execution']
            first['effect_refs'] = [*first['effect_refs'], cond['id']]
            tmp['objects'] = [*tmp['objects'], cond, oper]

            opts = {'vars': {'flow': tmp}}
            msgs = await core.stormlist('$lib.infosec.mitre.attack.flow.ingest($flow)', opts=opts)
            self.stormHasNoWarnErr(msgs)

            self.len(1, await core.nodes('plan:procedure'))
            self.len(13, await core.nodes('plan:procedure:step'))
            # the operator link to an existing next step shares that step's link node
            self.len(13, await core.nodes('plan:procedure:link'))
            self.len(1, await core.nodes('plan:procedure:link:condition=(true)'))
            self.len(1, await core.nodes('plan:procedure:link:condition=(false)'))
            self.len(1, await core.nodes('plan:procedure:step:title="AND" :links -> plan:procedure:link'))

            query = 'plan:procedure:step:title="Script execution succeeded" :links -> plan:procedure:link +:condition=%s :next -> plan:procedure:step'

            nodes = await core.nodes(query % 'true')
            self.len(1, nodes)
            self.propeq(nodes[0], 'title', 'Discovery')

            nodes = await core.nodes(query % 'false')
            self.len(1, nodes)
            self.propeq(nodes[0], 'title', 'AND')

            # Contact information which is not an email address is skipped, and a flow
            # without a creator is still ingested.
            def reflow(flowid, **props):
                ret = s_msgpack.deepcopy(flow)
                for k in ret['objects']:
                    if k['type'] == 'attack-flow':
                        k['id'] = flowid
                        k.update(props)
                return ret

            idenid = 'identity--0d7c3e52-1f6b-4a8e-b3c9-6a4e2f1b9d10'
            flowid = 'attack-flow--8b2f6a4e-5c1d-4e0b-9a77-2f1c5d6e7a01'
            ident = s_msgpack.deepcopy([k for k in flow['objects'] if k.get('contact_information')][0])
            ident.update({'id': idenid, 'name': 'Test Author', 'contact_information': 'call 555-0100'})

            tmp = reflow(flowid, created_by_ref=idenid)
            tmp['objects'] = [*tmp['objects'], ident]
            opts = {'vars': {'flow': tmp}}
            msgs = await core.stormlist('$lib.infosec.mitre.attack.flow.ingest($flow)', opts=opts)
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes(f'plan:procedure:id={flowid} :creator -> entity:contact')
            self.len(1, nodes)
            self.propeq(nodes[0], 'name', 'Test Author')
            self.propeq(nodes[0], 'type', 'mitre.attackflow.')
            self.none(nodes[0].get('email'))

            flowid = 'attack-flow--4c9e1d2a-7b3f-4a65-8e0d-5b6a7c8d9e02'
            tmp = reflow(flowid)
            [k.pop('created_by_ref') for k in tmp['objects'] if k['type'] == 'attack-flow']
            opts = {'vars': {'flow': tmp}}
            msgs = await core.stormlist('$lib.infosec.mitre.attack.flow.ingest($flow)', opts=opts)
            self.stormHasNoWarnErr(msgs)

            nodes = await core.nodes(f'plan:procedure:id={flowid}')
            self.len(1, nodes)
            self.none(nodes[0].get('creator'))

            # Remove a mandatory property from the bundle
            tmp = s_msgpack.deepcopy(flow)
            tmp.pop('spec_version')
            opts = {'vars': {'flow': tmp}}
            msgs = await core.stormlist('$lib.infosec.mitre.attack.flow.ingest($flow)', opts=opts)
            self.stormIsInErr("data must contain ['spec_version'] properties", msgs)

            # Remove the mandatory attack-flow object
            tmp = s_msgpack.deepcopy(flow)
            objects = [k for k in tmp['objects'] if k['type'] != 'attack-flow']
            tmp['objects'] = objects
            opts = {'vars': {'flow': tmp}}
            msgs = await core.stormlist('$lib.infosec.mitre.attack.flow.ingest($flow)', opts=opts)
            self.stormIsInErr('data.objects must contain one of contains definition', msgs)

            # Remove a mandatory property from attack-flow types
            tmp = s_msgpack.deepcopy(flow)
            objects = [k for k in tmp['objects'] if k['type'] != 'attack-flow']
            attack_flows = [k for k in tmp['objects'] if k['type'] == 'attack-flow']
            [k.pop('scope') for k in attack_flows]
            tmp['objects'] = objects + attack_flows
            opts = {'vars': {'flow': tmp}}
            msgs = await core.stormlist('$lib.infosec.mitre.attack.flow.ingest($flow)', opts=opts)
            self.stormIsInErr("data.objects[33] must contain ['scope'] properties", msgs)

            # Change a fixed property value from attack-flow types
            tmp = s_msgpack.deepcopy(flow)
            objects = [k for k in tmp['objects'] if k['type'] != 'attack-flow']
            attack_flows = [k for k in tmp['objects'] if k['type'] == 'attack-flow']
            [k.update({'spec_version': '2.2'}) for k in attack_flows]
            tmp['objects'] = objects + attack_flows
            opts = {'vars': {'flow': tmp}}
            msgs = await core.stormlist('$lib.infosec.mitre.attack.flow.ingest($flow)', opts=opts)
            self.stormIsInErr("data.objects[33].spec_version must be one of ['2.0', '2.1']", msgs)

            # Remove a mandatory property from attack-action types
            tmp = s_msgpack.deepcopy(flow)
            objects = [k for k in tmp['objects'] if k['type'] != 'attack-action']
            attack_actions = [k for k in tmp['objects'] if k['type'] == 'attack-action']
            [k.pop('extensions') for k in attack_actions]
            tmp['objects'] = objects + attack_actions
            opts = {'vars': {'flow': tmp}}
            msgs = await core.stormlist('$lib.infosec.mitre.attack.flow.ingest($flow)', opts=opts)
            self.stormIsInErr("data.objects[23] must contain ['extensions'] properties", msgs)
