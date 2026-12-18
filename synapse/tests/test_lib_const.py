import synapse.tests.utils as s_t_utils

import synapse.lib.const as s_const
import synapse.lib.version as s_version

class ConstTest(s_t_utils.SynTest):
    def test_const_kilos(self):
        self.eq(s_const.kilobyte, 10 ** 3)
        self.eq(s_const.megabyte, 10 ** 6)
        self.eq(s_const.gigabyte, 10 ** 9)
        self.eq(s_const.terabyte, 10 ** 12)
        self.eq(s_const.petabyte, 10 ** 15)
        self.eq(s_const.exabyte, 10 ** 18)
        self.eq(s_const.zettabyte, 10 ** 21)
        self.eq(s_const.yottabyte, 10 ** 24)

    def test_const_kibis(self):
        self.eq(s_const.kibibyte, 2 ** 10)
        self.eq(s_const.mebibyte, 2 ** 20)
        self.eq(s_const.gibibyte, 2 ** 30)
        self.eq(s_const.tebibyte, 2 ** 40)
        self.eq(s_const.pebibyte, 2 ** 50)
        self.eq(s_const.exbibyte, 2 ** 60)
        self.eq(s_const.zebibyte, 2 ** 70)
        self.eq(s_const.yobibyte, 2 ** 80)

    def test_const_v3_ready_pkg_versions(self):
        for name, vers in s_const.V3_READY_PKG_VERSIONS.items():
            self.nn(s_version.parseSemver(vers), msg=name)

    def test_const_v3_retired_pkgs(self):
        self.isinstance(s_const.V3_RETIRED_PKGS, frozenset)
        self.isin('vertex', s_const.V3_RETIRED_PKGS)
        self.isin('synapse-mandiant', s_const.V3_RETIRED_PKGS)
        self.isin('synapse-passivetotal', s_const.V3_RETIRED_PKGS)
        self.isin('synapse-google-ct', s_const.V3_RETIRED_PKGS)
        self.isin('synapse-mitre-cve', s_const.V3_RETIRED_PKGS)
        self.isin('synapse-utils', s_const.V3_RETIRED_PKGS)
        self.isin('vertex-triage', s_const.V3_RETIRED_PKGS)
        self.isin('vertex-threat-intel', s_const.V3_RETIRED_PKGS)
        self.isin('synapse-sidepocket', s_const.V3_RETIRED_PKGS)
        self.isin('synapse-swarm', s_const.V3_RETIRED_PKGS)
        self.isin('synapse-nettools', s_const.V3_RETIRED_PKGS)
        self.isin('synapse-databricks', s_const.V3_RETIRED_PKGS)

        # a retired Power-Up never has a 3.x ready version
        self.len(0, s_const.V3_RETIRED_PKGS & s_const.V3_READY_PKG_VERSIONS.keys())

    def test_const_v3_renamed_pkgs(self):
        self.isinstance(s_const.V3_RENAMED_PKGS, dict)
        self.eq({
            'optic': 'synapse-enterprise-optic',
            'synapse-backup': 'synapse-enterprise-backup',
            'synapse-fileparser': 'synapse-enterprise-fileparser',
            'synapse-maxmind': 'synapse-enterprise-maxmind',
            'synapse-metrics': 'synapse-enterprise-metrics',
            'synapse-playwright': 'synapse-enterprise-playwright',
            'synapse-search': 'synapse-enterprise-search',
            'synapse-yara': 'synapse-enterprise-fileparser',
        }, s_const.V3_RENAMED_PKGS)

        # a renamed Power-Up is neither retired nor held to a 3.x ready version
        self.len(0, s_const.V3_RENAMED_PKGS.keys() & s_const.V3_RETIRED_PKGS)
        self.len(0, s_const.V3_RENAMED_PKGS.keys() & s_const.V3_READY_PKG_VERSIONS.keys())
