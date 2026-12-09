import io
import os
import pathlib

from unittest import mock

import synapse.exc as s_exc

import synapse.tests.utils as s_t_utils
import synapse.lib.thisplat as s_thisplat
import synapse.lib.platforms.linux as s_linux

class LinuxTest(s_t_utils.SynTest):
    def test_mlocking(self):
        self.thisHostMust(hasmemlocking=True)
        with self.getTestDir() as dirn:
            fsize = 8 * 1024
            fn = pathlib.Path(dirn) / 'mapfile'
            with open(fn, 'wb') as f:
                f.write(b'x' * fsize)
                f.flush()
            with open(fn, 'r+b') as f:
                with s_thisplat.mmap(0, fsize, 0x1, 0x8001, f.fileno(), 0):
                    addr, size = s_thisplat.getFileMappedRegion(fn)
                    self.ne(addr, 0)
                    self.eq(size, fsize)
                    beforelock = s_thisplat.getCurrentLockedMemory()
                    maxlocked = s_thisplat.getMaxLockedMemory()
                    self.ge(maxlocked, beforelock)
                    self.ge(s_thisplat.getTotalMemory(), beforelock)
                    self.ge(s_thisplat.getAvailableMemory(), beforelock)
                    s_thisplat.mlock(addr, size)
                    locktotal = s_thisplat.getCurrentLockedMemory()
                    self.ge(locktotal, size)
                    self.ge(locktotal, beforelock)
                    maxlocked = s_thisplat.getMaxLockedMemory()
                    self.ge(maxlocked, locktotal)
                    s_thisplat.munlock(addr, size)
                    locktotal = s_thisplat.getCurrentLockedMemory()
                    self.eq(locktotal, beforelock)

                    # Make sure we get the largest mapped region
                    with s_thisplat.mmap(0, int(fsize / 2), 0x1, 0x8001, f.fileno(), 0):
                        addr, size = s_thisplat.getFileMappedRegion(fn)
                        self.eq(size, fsize)

            # Sad tests
            bfn = pathlib.Path(dirn) / 'mapfile.newp'
            self.raises(s_exc.NoSuchFile, s_thisplat.getFileMappedRegion, bfn)

        # Sad tests
        with self.raises(OSError) as cm:
            s_thisplat.mlock(0x01, 16)
        # Cannot allocate memory to lock
        self.eq(cm.exception.errno, 12)

        with self.raises(OSError) as cm:
            s_thisplat.munlock(0xFF, 16)
        # Cannot allocate memory to unlock
        self.eq(cm.exception.errno, 12)

    def test_totalmem(self):

        v1fp = '/sys/fs/cgroup/memory/memory.limit_in_bytes'
        v2fp = '/sys/fs/cgroup/memory.max'
        infofp = '/proc/meminfo'

        pagesize = os.sysconf('SC_PAGESIZE')
        nolimit = ((2 ** 63 - 1) // pagesize) * pagesize

        meminfo = 'MemTotal:       16000000 kB\nMemFree:         1000000 kB\nMemAvailable:    8000000 kB\n'

        def getTotal(files):

            def isfile(fp):
                return fp in files

            def fopen(fp, *args, **kwargs):
                return io.StringIO(files[fp])

            with mock.patch('os.path.isfile', isfile), mock.patch('builtins.open', fopen):
                return s_linux.getTotalMemory()

        # cgroup v1 limit
        self.eq(1073741824, getTotal({v1fp: '1073741824\n', v2fp: 'max\n', infofp: meminfo}))

        # cgroup v1 "no limit" value falls through to the cgroup v2 limit
        self.eq(2147483648, getTotal({v1fp: f'{nolimit}\n', v2fp: '2147483648\n', infofp: meminfo}))

        with mock.patch.object(s_linux, 'meminfo_total_fallback_log', False):

            # no cgroup limit reports MemTotal, not MemAvailable
            self.eq(16000000 * 1024, getTotal({v1fp: f'{nolimit}\n', v2fp: 'max\n', infofp: meminfo}))
            self.true(s_linux.meminfo_total_fallback_log)

            # fallback log has already fired
            self.eq(16000000 * 1024, getTotal({infofp: meminfo}))

    def test_sysctls(self):
        self.thisHostMust(hassysctls=True)
        ret = s_thisplat.getSysctls()
        self.isinstance(ret, dict)
        self.isin('vm.swappiness', ret)
        self.isinstance(ret['vm.swappiness'], int)
        self.isin('vm.dirty_bytes', ret)
        self.isinstance(ret['vm.dirty_bytes'], int)
        self.isin('vm.dirty_background_bytes', ret)
        self.isinstance(ret['vm.dirty_background_bytes'], int)
