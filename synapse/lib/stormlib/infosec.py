import math
import decimal

import synapse.exc as s_exc
import synapse.data as s_data
import synapse.common as s_common

import synapse.lib.chop as s_chop
import synapse.lib.coro as s_coro
import synapse.lib.config as s_config
import synapse.lib.stormtypes as s_stormtypes

import synapse.lookup.cvss as s_cvss


CTX = decimal.Context(rounding=decimal.ROUND_HALF_UP)

def CVSS2_round(x):
    d = decimal.Decimal(str(x))
    return float(d.quantize(decimal.Decimal('0.1'), context=CTX))

def CVSS3_0_round(x):
    '''
    Round up to the nearest one decimal place. From the JS reference implementation:
    https://www.first.org/cvss/calculator/cvsscalc30.js
    '''
    return (math.ceil(x * 10) / 10.0)

def CVSS3_1_round(x):
    '''
    Round up to the nearest one decimal place. From the JS reference implementation:
    https://www.first.org/cvss/calculator/cvsscalc31.js
    '''
    i = int(x * 100000)

    if i % 10000 == 0:
        return i / 100000

    return (math.floor(i / 10000) + 1) / 10.0

CVSS_ROUND = {
    s_cvss.cvss2: CVSS2_round,
    s_cvss.cvss3_0: CVSS3_0_round,
    s_cvss.cvss3_1: CVSS3_1_round,
}

def CVSS_get_coefficients(vdict, vers):
    ret = {}

    metrics = s_cvss.metrics[vers]
    undefined = s_cvss.undefined[vers]

    Scope = None
    ModifiedScope = None

    if vers in (s_cvss.cvss3_0, s_cvss.cvss3_1):
        Scope = vdict['S']

        ModifiedScope = vdict.get('MS', undefined)
        if ModifiedScope == undefined:
            ModifiedScope = Scope

    for metric in metrics:
        # These are special case lookups using the Scope/ModifiedScope value,
        # handle them later
        if metric in ('PR', 'MPR'):
            continue

        val = vdict.get(metric, undefined)
        ret[metric] = metrics[metric][2][val]

    # This block handles the special case lookups in CVSS3.0/CVSS3.1. Specifically:
    #   - The extra Scope/ModifiedScope extra lookup for PR/MPR
    #   - The "modified" values in the environment metrics that (if
    #     present) modify the base metrics.
    if vers in (s_cvss.cvss3_0, s_cvss.cvss3_1):
        PR = vdict.get('PR')
        ret['PR'] = metrics['PR'][2][Scope][PR]

        MPR = vdict.get('MPR', undefined)
        if MPR == undefined:
            ret['MPR'] = ret['PR']
        else:
            ret['MPR'] = metrics['MPR'][2][ModifiedScope][MPR]

        def set_modval(metric, base_metric):
            val = vdict.get(metric, undefined)
            if val == undefined:
                ret[metric] = ret[base_metric]
            else:
                ret[metric] = metrics[metric][2][val]

        set_modval('MAV', 'AV')
        set_modval('MAC', 'AC')
        set_modval('MUI', 'UI')
        set_modval('MC', 'C')
        set_modval('MI', 'I')
        set_modval('MA', 'A')

    return ret

def CVSS2_calc(vdict):
    round = CVSS_ROUND[s_cvss.cvss2]
    undefined = s_cvss.undefined[s_cvss.cvss2]
    coeffs = CVSS_get_coefficients(vdict, s_cvss.cvss2)

    OverallScore = None

    def _base(Impact):
        AccessVector = coeffs['AV']
        AccessComplexity = coeffs['AC']
        Authentication = coeffs['Au']

        Exploitability = 20 * AccessVector * AccessComplexity * Authentication

        fImpact = 1.176
        if Impact == 0:
            fImpact = 0.0

        return ((0.6 * Impact) + (0.4 * Exploitability) - 1.5) * fImpact

    # Calculate the base score per the equation listed here:
    # https://www.first.org/cvss/v2/guide#3-2-1-Base-Equation
    ConfImpact = coeffs['C']
    IntegImpact = coeffs['I']
    AvailImpact = coeffs['A']

    Impact = 10.41 * (1 - (1 - ConfImpact) * (1 - IntegImpact) * (1 - AvailImpact))

    BaseScore = round(_base(Impact))
    OverallScore = BaseScore

    # Calculate the temporal score per the equation listed here:
    # https://www.first.org/cvss/v2/guide#3-2-2-Temporal-Equation
    Exploitability = coeffs['E']
    RemediationLevel = coeffs['RL']
    ReportConfidence = coeffs['RC']

    E = vdict.get('E', undefined)
    RL = vdict.get('RL', undefined)
    RC = vdict.get('RC', undefined)

    TemporalMetrics = (E, RL, RC)

    if TemporalMetrics.count(undefined) == len(TemporalMetrics):
        TemporalScore = None
    else:
        TemporalScore = round(BaseScore * Exploitability * RemediationLevel * ReportConfidence)

    '''
    Calculate the environmental score per the equation listed here:
    https://www.first.org/cvss/v2/guide#3-2-3-Environmental-Equation
    '''
    ConfImpact = coeffs['C']
    IntegImpact = coeffs['I']
    AvailImpact = coeffs['A']

    ConfReq = coeffs['CR']
    IntegReq = coeffs['IR']
    AvailReq = coeffs['AR']

    AdjustedImpact = min(
        10.0,
        10.41 * (1.0 - (1.0 - ConfImpact * ConfReq) * (1.0 - IntegImpact * IntegReq) * (1.0 - AvailImpact * AvailReq))
    )

    Exploitability = coeffs['E']
    RemediationLevel = coeffs['RL']
    ReportConfidence = coeffs['RC']

    AdjustedTemporal = _base(AdjustedImpact) * Exploitability * RemediationLevel * ReportConfidence

    CollateralDamagePotential = coeffs['CDP']
    TargetDistribution = coeffs['TD']

    CDP = vdict.get('CDP', undefined)
    TD = vdict.get('TD', undefined)
    CR = vdict.get('CR', undefined)
    IR = vdict.get('IR', undefined)
    AR = vdict.get('AR', undefined)

    EnvironmentalMetrics = (CDP, TD, CR, IR, AR)

    if EnvironmentalMetrics.count(undefined) == len(EnvironmentalMetrics):
        EnvironmentalScore = None
    else:
        EnvironmentalScore = round((AdjustedTemporal + (10 - AdjustedTemporal) * CollateralDamagePotential) * TargetDistribution)

    if TemporalScore:
        OverallScore = TemporalScore

    if EnvironmentalScore:
        OverallScore = EnvironmentalScore

    return BaseScore, TemporalScore, EnvironmentalScore, OverallScore

def _CVSS3_calc(vdict, vers):

    round = CVSS_ROUND[vers]
    undefined = s_cvss.undefined[vers]
    coeffs = CVSS_get_coefficients(vdict, vers)

    # Calculate the base score per the equation listed here:
    # https://www.first.org/cvss/v3.1/specification-document#7-1-Base-Metrics-Equations

    # We use the CVSS3.1 spec because it's more clear than the CVSS3.0 spec
    # but the equations are the same.
    _Scope = vdict['S']

    _ModifiedScope = vdict.get('MS', undefined)
    if _ModifiedScope == undefined:
        _ModifiedScope = _Scope

    Confidentiality = coeffs['C']
    Integrity = coeffs['I']
    Availability = coeffs['A']

    ISS = 1 - ((1 - Confidentiality) * (1 - Integrity) * (1 - Availability))

    if _Scope == 'U':
        Impact = 6.42 * ISS
    else:
        Impact = 7.52 * (ISS - 0.029) - 3.25 * (ISS - 0.02) ** 15

    AttackVector = coeffs['AV']
    AttackComplexity = coeffs['AC']
    PrivilegesRequired = coeffs['PR']
    UserInteraction = coeffs['UI']

    Exploitability = 8.22 * AttackVector * AttackComplexity * PrivilegesRequired * UserInteraction

    if Impact <= 0:
        BaseScore = 0.0
    else:
        if _Scope == 'U':
            BaseScore = round(min(Impact + Exploitability, 10.0))
        else:
            BaseScore = round(min(1.08 * (Impact + Exploitability), 10.0))

    OverallScore = BaseScore

    # Calculate the base score per the equation listed here:
    # https://www.first.org/cvss/v3.1/specification-document#7-2-Temporal-Metrics-Equations

    # We use the CVSS3.1 spec because it's more clear than the CVSS3.0 spec
    # but the equations are the same.

    E = vdict.get('E', undefined)
    RL = vdict.get('RL', undefined)
    RC = vdict.get('RC', undefined)

    TemporalMetrics = (E, RL, RC)

    if TemporalMetrics.count(undefined) == len(TemporalMetrics):
        TemporalScore = None

    else:
        ExploitCodeMaturity = coeffs['E']
        RemediationLevel = coeffs['RL']
        ReportConfidence = coeffs['RC']

        TemporalScore = round(BaseScore * ExploitCodeMaturity * RemediationLevel * ReportConfidence)

    # Calculate the base score per the equation listed here:
    # https://www.first.org/cvss/v3.1/specification-document#7-3-Environmental-Metrics-Equations

    # We use the CVSS3.1 spec because it's more clear than the CVSS3.0 spec
    # but the equations are the same.

    ConfidentialityRequirement = coeffs['CR']
    ModifiedConfidentiality = coeffs['MC']
    IntegrityRequirement = coeffs['IR']
    ModifiedIntegrity = coeffs['MI']
    AvailabilityRequirement = coeffs['AR']
    ModifiedAvailability = coeffs['MA']

    MISS = min(
        1.0 - ((1.0 - ConfidentialityRequirement * ModifiedConfidentiality) *
                (1.0 - IntegrityRequirement * ModifiedIntegrity) *
                (1.0 - AvailabilityRequirement * ModifiedAvailability)
        ),
        0.915
    )

    if _ModifiedScope == 'U':
        ModifiedImpact = 6.42 * MISS
    else:
        ModifiedImpact = 7.52 * (MISS - 0.029) - 3.25 * (MISS * 0.9731 - 0.02) ** 13

    ModifiedAttackVector = coeffs['MAV']
    ModifiedAttackComplexity = coeffs['MAC']
    ModifiedPrivilegesRequired = coeffs['MPR']
    ModifiedUserInteraction = coeffs['MUI']

    ModifiedExploitability = (
        8.22 *
        ModifiedAttackVector *
        ModifiedAttackComplexity *
        ModifiedPrivilegesRequired *
        ModifiedUserInteraction
    )

    MAV = vdict.get('MAV', undefined)
    MAC = vdict.get('MAC', undefined)
    MPR = vdict.get('MPR', undefined)
    MUI = vdict.get('MUI', undefined)
    MS = vdict.get('MS', undefined)
    MC = vdict.get('MC', undefined)
    MI = vdict.get('MI', undefined)
    MA = vdict.get('MA', undefined)
    CR = vdict.get('CR', undefined)
    IR = vdict.get('IR', undefined)
    AR = vdict.get('AR', undefined)

    EnvironmentalMetrics = (MAV, MAC, MPR, MUI, MS, MC, MI, MA, CR, IR, AR)

    if EnvironmentalMetrics.count(undefined) == len(EnvironmentalMetrics):
        EnvironmentalScore = None

    elif ModifiedImpact <= 0:
        EnvironmentalScore = 0.0

    else:
        ExploitCodeMaturity = coeffs['E']
        RemediationLevel = coeffs['RL']
        ReportConfidence = coeffs['RC']

        if _ModifiedScope == 'U':
            EnvironmentalScore = round(
                round(
                    min(ModifiedImpact + ModifiedExploitability, 10)) *
                ExploitCodeMaturity *
                RemediationLevel *
                ReportConfidence
            )

        else:
            EnvironmentalScore = round(
                round(
                    min(1.08 * (ModifiedImpact + ModifiedExploitability), 10)) *
                ExploitCodeMaturity *
                RemediationLevel *
                ReportConfidence
            )

    if TemporalScore:
        OverallScore = TemporalScore

    if EnvironmentalScore:
        OverallScore = EnvironmentalScore

    return BaseScore, TemporalScore, EnvironmentalScore, OverallScore

def CVSS3_0_calc(vdict):
    return _CVSS3_calc(vdict, s_cvss.cvss3_0)

def CVSS3_1_calc(vdict):
    return _CVSS3_calc(vdict, s_cvss.cvss3_1)

CVSS_CALC = {
    s_cvss.cvss2: CVSS2_calc,
    s_cvss.cvss3_0: CVSS3_0_calc,
    s_cvss.cvss3_1: CVSS3_1_calc,
}

def roundup(x):
    return (math.ceil(x * 10) / 10.0)

@s_stormtypes.registry.registerLib
class MitreAttackFlowLib(s_stormtypes.Lib):
    '''
    A Storm library which implements modeling MITRE ATT&CK Flow diagrams.
    '''
    _storm_lib_path = ('infosec', 'mitre', 'attack', 'flow')
    _storm_locals = (
        {'name': 'norm', 'desc': 'Normalize a MITRE ATT&CK Flow diagram in JSON format.',
         'type': {'type': 'function', '_funcname': '_norm',
                  'args': (
                      {'name': 'flow', 'type': 'dict',
                       'desc': 'The MITRE ATT&CK Flow diagram in JSON format to normalize (flatten and sort).'},
                  ),
                  'returns': {'type': 'dict', 'desc': 'The normalized MITRE ATT&CK Flow diagram.', }
        }},
        {'name': 'ingest', 'desc': 'Ingest a MITRE ATT&CK Flow diagram in JSON format.',
         'type': {'type': 'function', '_funcname': '_storm_query',
                  'args': (
                      {'name': 'flow', 'type': 'any', 'desc': 'The JSON data to ingest.'},
                  ),
                  'returns': {'type': ['node', 'null'], 'desc': 'The plan:procedure node representing the ingested attack flow diagram.'}}},

    )
    _storm_query = '''
        function _genStep(proc, obj) {
            $title = $obj.name
            $desc = $obj.description

            if ($obj.type = "attack-condition") {
                $title = $obj.description
                $desc = (null)
            } elif ($obj.type = "attack-operator") {
                $title = $obj.operator
            }

            [ plan:procedure:step ?= ({
                "procedure": $proc,
                "id": $obj.id,
                "$try": true,
                "$props": {"title": $title, "desc": $desc},
            }) ]

            if $obj.technique_id {
                [ +(uses)> { yield $lib.lift.byPropAlts(meta:technique:id, $obj.technique_id) } ]
            }

            return()
        }

        function _linkSteps(proc, obj) {
            $step = {plan:procedure:step=({"procedure": $proc, "id": $obj.id})}

            $refs = ([
                [$obj.effect_refs, null],
                [$obj.on_true_refs, true],
                [$obj.on_false_refs, false],
            ])

            for ($ids, $cond) in $refs {
                if (not $ids) { continue }

                for $id in $ids {
                    $next = {plan:procedure:step=({"procedure": $proc, "id": $id})}
                    if (not $next) { continue }

                    $ctor = ({"procedure": $proc, "next": $next})
                    if ($cond != null) {
                        $ctor.condition = $cond
                    }

                    $link = {[ plan:procedure:link = $ctor ]}
                    yield $step [ :links += $link ]
                }
            }

            fini { return() }
        }

        function ingest(flow) {
            // norm (validate, flatten, and sort)
            $flow = $lib.infosec.mitre.attack.flow.norm($flow)

            $objs_byid = ({})
            $objs_bytype = ({})

            for $obj in $flow.objects {
                $id = $obj.id
                $objs_byid.$id = $obj

                $type = $obj.type
                if (not $objs_bytype.$type) {
                    $objs_bytype.$type = ([])
                }
                $objs_bytype.$type.append($obj)
            }

            $attack_flow = $objs_bytype."attack-flow".0
            $contact = (null)
            $created_by = $objs_byid.($attack_flow.created_by_ref)
            if $created_by {
                $contact = {[ entity:contact ?= ({
                    "id": $created_by.id,
                    "type": "mitre.attackflow",
                    "$try": true,
                    "$props": {
                        "name": $created_by.name,
                        "email": $created_by.contact_information,
                    },
                }) ]}
            }

            $system = {[ plan:system = ({
                "name": "mitre att&ck flow",
                "$props": {"url": "https://center-for-threat-informed-defense.github.io/attack-flow/"},
            }) ]}

            $proc = {[ plan:procedure = ({
                "system": $system,
                "id": $attack_flow.id,
                "$try": true,
                "$props": {
                    "title": $attack_flow.name,
                    "desc": $attack_flow.description,
                    "created": $attack_flow.created,
                    "creator": $contact,
                },
            })
                :updated*max ?= $attack_flow.modified
            ]}

            $proc.data.set("mitre:attack:flow", $flow)

            $steptypes = (["attack-action", "attack-condition", "attack-operator"])

            for $obj in $flow.objects {
                if ($obj.type in $steptypes) {
                    $_genStep($proc, $obj)
                }
            }

            for $obj in $flow.objects {
                if ($obj.type in $steptypes) {
                    $_linkSteps($proc, $obj)
                }
            }

            $first = {plan:procedure:step=({"procedure": $proc, "id": $attack_flow.start_refs.0})}
            yield $proc [ :firststep ?= $first ]

            return($proc)
        }
    '''
    _validator = None

    def getObjLocals(self):
        return {
            'norm': self._norm,
        }

    @s_stormtypes.stormfunc(readonly=True)
    async def _norm(self, flow):
        flow = await s_stormtypes.toprim(flow)

        if self.__class__._validator is None:
            schema = s_data.getJSON('attack-flow/attack-flow-schema-2.0.0')
            self.__class__._validator = s_config.getJsValidator(schema)

        flow = await s_coro.executor(self.__class__._validator, flow)
        flow = s_common.flatten(flow)
        flow['objects'] = sorted(flow.get('objects'), key=lambda x: x.get('id'))

        return flow

@s_stormtypes.registry.registerLib
class CvssLib(s_stormtypes.Lib):
    '''
    A Storm library which implements CVSS score calculations.
    '''
    _storm_locals = (
        {'name': 'vectToScore',
         'desc': '''
            Compute CVSS scores from a vector string.

            Takes a CVSS vector string, attempts to automatically detect the version
            (defaults to CVSS3.1 if it cannot), and calculates the base, temporal,
            and environmental scores.

            Raises:
                - BadArg: An invalid `vers` string is provided
                - BadDataValu: The vector string is invalid in some way.
                  Possible reasons are malformed string, duplicated
                  metrics, missing mandatory metrics, and invalid metric
                  values.''',
         'type': {'type': 'function', '_funcname': 'vectToScore',
                  'args': (
                      {'name': 'vect', 'type': 'str',
                       'desc': '''
                            A valid CVSS vector string.

                            The following examples are valid formats:

                                - CVSS 2 with version: `CVSS2#AV:L/AC:L/Au:M/C:P/I:C/A:N`
                                - CVSS 2 with parentheses: `(AV:L/AC:L/Au:M/C:P/I:C/A:N)`
                                - CVSS 2 without parentheses: `AV:L/AC:L/Au:M/C:P/I:C/A:N`
                                - CVSS 3.0 with version: `CVSS:3.0/AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L`
                                - CVSS 3.1 with version: `CVSS:3.1/AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L`
                                - CVSS 3.0/3.1 with parentheses: `(AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L)`
                                - CVSS 3.0/3.1 without parentheses: `AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L`'''},
                      {'name': 'vers',
                       'type': 'str',
                       'desc': f'''
                            A valid version string or None to autodetect the
                            version from the vector string. Accepted values
                            are: {', '.join(s_cvss.versions)}, None.''',
                       'default': None}
                  ),
                  'returns': {'type': 'dict',
                              'desc': '''
                                A dictionary with the detected version, base score, temporal score,
                                environmental score, overall score, and normalized vector string.
                                The normalized vector string will have metrics ordered in
                                specification order and metrics with undefined values will be
                                removed. Example::

                                    {
                                        'version': '3.1',
                                        'score': 4.3,
                                        'base': 5.0,
                                        'temporal': 4.4,
                                        'environmental': 4.3,
                                        'normalized': 'AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L'
                                    }

                              '''}
        }},
        {'name': 'metricsToVect',
         'desc': '''
            Build a normalized CVSS vector string from a dictionary of metrics.

            The version is detected from the metrics provided. A dictionary containing
            the CVSS2 `Au` metric is treated as CVSS2, otherwise it is treated as
            CVSS3. CVSS3.0 and CVSS3.1 share the same metrics and values, so the
            resulting vector string is the same for both.

            Raises:
                - BadArg: The metrics are not a dictionary, or a metric name or
                  value is not a string.
                - BadDataValu: The metrics are invalid in some way. Possible
                  reasons are invalid metrics, missing mandatory metrics, and
                  invalid metric values.''',
         'type': {'type': 'function', '_funcname': 'metricsToVect',
                  'args': (
                      {'name': 'metrics', 'type': 'dict',
                       'desc': '''
                            A dictionary of CVSS metric abbreviations to metric values.

                            The following examples are valid:

                                - CVSS 2: `({"AV": "N", "AC": "L", "Au": "N", "C": "N", "I": "N", "A": "P"})`
                                - CVSS 3.x: `({"AV": "N", "AC": "L", "PR": "N", "UI": "N", "S": "U", "C": "N", "I": "N", "A": "H"})`'''},
                  ),
                  'returns': {'type': 'str',
                              'desc': '''
                                The normalized vector string. The metrics are ordered in
                                specification order and metrics with undefined values are
                                removed. Example: `AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H`'''}
        }},
    )
    _storm_lib_path = ('infosec', 'cvss',)

    def getObjLocals(self):
        return {
            'vectToScore': self.vectToScore,
            'metricsToVect': self.metricsToVect,
        }

    @s_stormtypes.stormfunc(readonly=True)
    async def metricsToVect(self, metrics):
        metrics = await s_stormtypes.toprim(metrics)

        if not isinstance(metrics, dict):
            mesg = f'metricsToVect requires a dictionary, got {await s_stormtypes.totype(metrics)}.'
            raise s_exc.BadArg(mesg=mesg)

        vers = s_cvss.cvss2 if 'Au' in metrics else s_cvss.cvss3_1

        parts = []
        for name, valu in metrics.items():
            if not isinstance(name, str) or not isinstance(valu, str):
                mesg = f'metricsToVect requires string metric names and values, got {name!r}: {valu!r}.'
                raise s_exc.BadArg(mesg=mesg)

            if any(c in item for c in '/:' for item in (name, valu)):
                mesg = f'Metric {name}:{valu} contains an invalid character.'
                raise s_exc.BadDataValu(mesg=mesg)

            parts.append(f'{name}:{valu}')

        vect = '/'.join(parts)

        vdict = s_chop.cvss_validate(vect, vers)
        return s_chop.cvss_normalize(vdict, vers)

    @s_stormtypes.stormfunc(readonly=True)
    async def vectToScore(self, vect, vers=None):
        vers = await s_stormtypes.tostr(vers, noneok=True)

        if vers not in s_cvss.versions + [None]:
            raise s_exc.BadArg(mesg=f'Valid values for vers are: {s_cvss.versions + [None]}, got {vers}')

        detected = s_cvss.cvss3_1

        if vers is None:
            if 'Au:' in vect or vect.startswith('CVSS#2'):
                detected = s_cvss.cvss2

            elif vect.startswith('CVSS:3.0/'):
                detected = s_cvss.cvss3_0

            elif vect.startswith('CVSS:3.1/'):
                detected = s_cvss.cvss3_1

        else:
            detected = vers

        vdict = s_chop.cvss_validate(vect, detected)

        calc = CVSS_CALC[detected]
        base, temporal, environmental, overall = calc(vdict)

        return {
            'version': detected,
            'score': overall,

            'base': base,
            'temporal': temporal,
            'environmental': environmental,
            'normalized': s_chop.cvss_normalize(vdict, detected)
        }
