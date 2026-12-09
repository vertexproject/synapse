import os
import asyncio
import pathlib
import threading
import multiprocessing
import synapse.exc as s_exc
import synapse.glob as s_glob
import synapse.common as s_common

from unittest.mock import patch

import synapse.lib.base as s_base
import synapse.lib.coro as s_coro
import synapse.lib.const as s_const
import synapse.lib.msgpack as s_msgpack
import synapse.lib.lmdbslab as s_lmdbslab

from synapse.tests.utils import alist
import synapse.tests.utils as s_t_utils

def getFileMapCount(filename):
    filename = str(filename)
    count = 0
    with open(f'/proc/{os.getpid()}/maps') as maps:
        for line in maps:
            if len(line) < 50:
                continue
            if line.rstrip().endswith(filename):
                count += 1
    return count

class LmdbSlabTest(s_t_utils.SynTest):

    def setUp(self):
        super().setUp()
        self._nowtime = 1000

    async def test_lmdbslab_scankeys(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path) as slab:

                testdb = slab.initdb('test')
                dupsdb = slab.initdb('dups', dupsort=True)
                editdb = slab.initdb('edit')

                self.eq((), list(slab.scanKeys(db=testdb)))
                self.eq((), list(slab.scanByDupsBack(b'asdf', db=dupsdb)))

                await slab.put(b'hehe', b'haha', db=dupsdb)
                await slab.put(b'hehe', b'lolz', db=dupsdb)
                await slab.put(b'hoho', b'asdf', db=dupsdb)

                self.eq((), list(slab.scanByDupsBack(b'h\x00', db=dupsdb)))

                await slab.put(b'hehe', b'haha', db=testdb)
                await slab.put(b'hoho', b'haha', db=testdb)

                testgenr = slab.scanKeys(db=testdb)
                dupsgenr = slab.scanKeys(db=dupsdb)
                nodupsgenr = slab.scanKeys(db=dupsdb, nodup=True)

                testlist = [next(testgenr)]
                dupslist = [next(dupsgenr)]
                nodupslist = [next(nodupsgenr)]

                await slab.put(b'derp', b'derp', db=editdb)

                # bump them both...
                await s_lmdbslab.Slab.syncLoopOnce()

                testlist.extend(testgenr)
                dupslist.extend(dupsgenr)
                nodupslist.extend(nodupsgenr)

                self.eq(testlist, (b'hehe', b'hoho'))
                self.eq(dupslist, (b'hehe', b'hehe', b'hoho'))
                self.eq(nodupslist, (b'hehe', b'hoho'))

                self.eq([b'hehe', b'hehe', b'hoho'], list(slab.scanKeysByPref(b'h', db=dupsdb)))
                self.eq([b'hehe', b'hoho'], list(slab.scanKeysByPref(b'h', db=dupsdb, nodup=True)))

                self.eq(3, await slab.countByPref(b'h', db=dupsdb))
                self.eq(2, await slab.countByPref(b'h', db=testdb))

                # maxsize stops the count early once it is reached; a dupsort key whose count jumps
                # past maxsize in one step still stops (count >= maxsize, not == maxsize)
                self.eq(1, await slab.countByPref(b'h', db=testdb, maxsize=1))
                self.eq(2, await slab.countByPref(b'h', db=dupsdb, maxsize=1))

                # now lets delete the key we're on
                testgenr = slab.scanKeys(db=testdb)
                dupsgenr = slab.scanKeys(db=testdb)
                nodupsgenr = slab.scanKeys(db=testdb, nodup=True)

                testlist = [next(testgenr)]
                dupslist = [next(dupsgenr)]
                nodupslist = [next(nodupsgenr)]

                slab.delete(b'hehe', db=testdb)
                for lkey, lval in slab.scanByDups(b'hehe', db=dupsdb):
                    slab.delete(lkey, lval, db=dupsdb)

                await s_lmdbslab.Slab.syncLoopOnce()

                testlist.extend(testgenr)
                dupslist.extend(dupsgenr)
                nodupslist.extend(nodupsgenr)

                self.eq(testlist, (b'hehe', b'hoho'))
                self.eq(dupslist, (b'hehe', b'hoho'))
                self.eq(nodupslist, (b'hehe', b'hoho'))

                # by pref
                self.eq([b'hoho'], list(slab.scanKeysByPref(b'h', db=dupsdb)))
                self.eq([], list(slab.scanKeysByPref(b'z', db=dupsdb)))

    async def test_lmdbslab_multiscan(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path) as slab:

                testdb = slab.initdb('test')

                pref = b'tpref'
                multilen = 8

                self.eq((), await s_t_utils.alist(slab.multiScanByPref(pref, multilen, b'newp', db=testdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanByPrefBack(pref, multilen, b'\xff', db=testdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanByPrefBack(b'\xff', multilen, b'\xff', db=testdb)))

                await slab.put(pref + s_common.int64en(0) + b'abar', b'haha', db=testdb)
                await slab.put(pref + s_common.int64en(0) + b'afoo', b'haha', db=testdb)
                await slab.put(pref + s_common.int64en(0) + b'bfoo', b'haha', db=testdb)
                await slab.put(pref + s_common.int64en(0) + b'cfuz', b'haha', db=testdb)
                await slab.put(pref + s_common.int64en(0) + b'dfoo', b'haha', db=testdb)
                await slab.put(pref + s_common.int64en(2) + b'afaz', b'haha', db=testdb)
                await slab.put(pref + (b'\xff' * 8) + b'bfoo', b'haha', db=testdb)

                exp = (
                    (pref + s_common.int64en(0) + b'abar', b'haha'),
                    (pref + s_common.int64en(2) + b'afaz', b'haha'),
                    (pref + s_common.int64en(0) + b'afoo', b'haha'),
                )
                self.eq(exp, await s_t_utils.alist(slab.multiScanByPref(pref, multilen, b'a', db=testdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanByPref(pref, multilen, b'afuz', db=testdb)))

                await slab.put(b'zpref' + s_common.int64en(2) + b'afaz', b'haha', db=testdb)
                self.eq((), await s_t_utils.alist(slab.multiScanByPref(pref, multilen, b'afuz', db=testdb)))

                self.eq(exp, await s_t_utils.alist(slab.multiScanByPref(pref, multilen, b'a', db=testdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanByPref(pref, multilen, b'afuz', db=testdb)))

                self.eq(exp[::-1], await s_t_utils.alist(slab.multiScanByPrefBack(pref, multilen, b'a', db=testdb)))

                self.eq((), await s_t_utils.alist(slab.multiScanByPrefBack(pref, multilen, b'0', db=testdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanByPrefBack(pref, multilen, b'abaq', db=testdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanByPrefBack(pref, multilen, b'\xff', db=testdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanByPrefBack(pref, multilen, b'\xfe', db=testdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanByPrefBack(pref, multilen, b'\xfe', db=testdb)))

                exp = (
                    (pref + s_common.int64en(0) + b'abar', b'haha'),
                    (pref + s_common.int64en(2) + b'afaz', b'haha'),
                    (pref + s_common.int64en(0) + b'afoo', b'haha'),
                    (pref + s_common.int64en(0) + b'bfoo', b'haha'),
                    (pref + (b'\xff' * 8) + b'bfoo', b'haha'),
                    (pref + s_common.int64en(0) + b'cfuz', b'haha'),
                    (pref + s_common.int64en(0) + b'dfoo', b'haha'),
                )
                self.eq(exp, await s_t_utils.alist(slab.multiScanByRange(pref, multilen, b'abar', db=testdb)))
                self.eq(exp[3:], await s_t_utils.alist(slab.multiScanByRange(pref, multilen, b'bfoo', db=testdb)))
                self.eq(exp[:3], await s_t_utils.alist(slab.multiScanByRange(pref, multilen, b'abar', db=testdb, lmax=b'afoo')))
                self.eq(exp[:1], await s_t_utils.alist(slab.multiScanByRange(pref, multilen, b'abar', db=testdb, lmax=b'afaa')))

                self.eq(exp[4::-1], await s_t_utils.alist(slab.multiScanByRangeBack(pref, multilen, b'bfoo', db=testdb)))
                self.eq(exp[2::-1], await s_t_utils.alist(slab.multiScanByRangeBack(pref, multilen, b'afoo', db=testdb, lmin=b'abar')))
                self.eq(exp[0::-1], await s_t_utils.alist(slab.multiScanByRangeBack(pref, multilen, b'afaa', db=testdb, lmin=b'abar')))
                self.eq(exp[2:1:-1], await s_t_utils.alist(slab.multiScanByRangeBack(pref, multilen, b'afoo', db=testdb, lmin=b'afbz')))
                self.eq(exp[1:0:-1], await s_t_utils.alist(slab.multiScanByRangeBack(pref, multilen, b'afaz', db=testdb, lmin=b'abaz')))
                self.eq((), await s_t_utils.alist(slab.multiScanByRangeBack(pref, multilen, b'aa', db=testdb)))

                dupsdb = slab.initdb('dups', dupsort=True)

                await slab.put(pref + s_common.int64en(0) + b'abar', b'haha', db=dupsdb)
                await slab.put(pref + s_common.int64en(0) + b'abar', b'hoho', db=dupsdb)
                await slab.put(pref + s_common.int64en(0) + b'afoo', b'haha', db=dupsdb)
                await slab.put(pref + s_common.int64en(0) + b'bfoo', b'haha', db=dupsdb)
                await slab.put(pref + s_common.int64en(0) + b'cfuz', b'haha', db=dupsdb)
                await slab.put(pref + s_common.int64en(0) + b'dfoo', b'haha', db=dupsdb)
                await slab.put(pref + s_common.int64en(2) + b'afaz', b'haha', db=dupsdb)
                await slab.put(pref + (b'\xff' * 8) + b'bfoo', b'haha', db=dupsdb)

                exp = (
                    (pref + s_common.int64en(0) + b'abar', b'haha'),
                    (pref + s_common.int64en(0) + b'abar', b'hoho'),
                    (pref + s_common.int64en(2) + b'afaz', b'haha'),
                    (pref + s_common.int64en(0) + b'afoo', b'haha'),
                )
                self.eq(exp, await s_t_utils.alist(slab.multiScanByPref(pref, multilen, b'a', db=dupsdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanByPref(pref, multilen, b'afuz', db=dupsdb)))

                await slab.put(b'zpref' + s_common.int64en(2) + b'afaz', b'haha', db=dupsdb)
                self.eq((), await s_t_utils.alist(slab.multiScanByPref(pref, multilen, b'afuz', db=dupsdb)))

                exp = [e[0] for e in exp]
                self.eq(exp, await s_t_utils.alist(slab.multiScanKeysByPref(pref, multilen, b'a', db=dupsdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanKeysByPref(pref, multilen, b'afuz', db=dupsdb)))

                self.eq(exp, await s_t_utils.alist(slab.multiScanKeysByRange(pref, multilen, b'abar', lmax=b'afoo', db=dupsdb)))

                exp = (
                    pref + s_common.int64en(0) + b'abar',
                    pref + s_common.int64en(2) + b'afaz',
                    pref + s_common.int64en(0) + b'afoo',
                )
                self.eq(exp, await s_t_utils.alist(slab.multiScanKeysByPref(pref, multilen, b'a', db=dupsdb, nodup=True)))
                self.eq(exp, await s_t_utils.alist(slab.multiScanKeysByRange(pref, multilen, b'abar', lmax=b'afoo', db=dupsdb, nodup=True)))

                await slab.put(pref + s_common.int64en(2) + b'abar', b'haha', db=dupsdb)
                await slab.put(pref + s_common.int64en(5) + b'abar', b'hoho', db=dupsdb)
                await slab.put(pref + (b'\xff' * 8) + b'abar', b'haha', db=dupsdb)

                exp = (
                    (pref + s_common.int64en(0) + b'abar', b'haha'),
                    (pref + s_common.int64en(0) + b'abar', b'hoho'),
                    (pref + s_common.int64en(2) + b'abar', b'haha'),
                    (pref + s_common.int64en(5) + b'abar', b'hoho'),
                    (pref + (b'\xff' * 8) + b'abar', b'haha'),
                )
                self.eq(exp, await s_t_utils.alist(slab.multiScanByDups(pref, multilen, b'abar', db=dupsdb)))
                self.eq(exp[::-1], await s_t_utils.alist(slab.multiScanByDupsBack(pref, multilen, b'abar', db=dupsdb)))

                self.eq((), await s_t_utils.alist(slab.multiScanByDupsBack(pref, multilen, b'zz', db=dupsdb)))
                self.eq((), await s_t_utils.alist(slab.multiScanByDupsBack(pref, multilen, b'aa', db=dupsdb)))

                exp = [e[0] for e in exp]
                self.eq(exp, await s_t_utils.alist(slab.multiScanKeysByDups(pref, multilen, b'abar', db=dupsdb)))
                self.eq(exp[1:], await s_t_utils.alist(slab.multiScanKeysByDups(pref, multilen, b'abar', db=dupsdb, nodup=True)))

                self.eq((), await s_t_utils.alist(slab.multiScanKeysByDups(pref, multilen, b'afuz', db=dupsdb)))

                # multifilt restricts a scan to the selected multikey sections.
                # the filtered result must equal the unfiltered result restricted
                # to those multikeys, and an empty filter must yield nothing.
                s0 = s_common.int64en(0)
                s2 = s_common.int64en(2)
                sff = b'\xff' * 8

                def bymk(items, mks):
                    return tuple(it for it in items if (it[0] if isinstance(it, tuple) else it)[len(pref):len(pref) + multilen] in mks)

                async def checkfilt(scan, *args, **kwargs):
                    full = await s_t_utils.alist(scan(*args, **kwargs))
                    for mks in ({s0}, {s2}, {s0, sff}, {s0, s2, sff}):
                        self.eq(bymk(full, mks), await s_t_utils.alist(scan(*args, multifilt=mks, **kwargs)))
                    self.eq((), await s_t_utils.alist(scan(*args, multifilt=set(), **kwargs)))

                await checkfilt(slab.multiScanByPref, pref, multilen, b'a', db=testdb)
                await checkfilt(slab.multiScanByPrefBack, pref, multilen, b'a', db=testdb)
                await checkfilt(slab.multiScanByRange, pref, multilen, b'abar', db=testdb)
                await checkfilt(slab.multiScanByRangeBack, pref, multilen, b'bfoo', db=testdb)
                await checkfilt(slab.multiScanByDups, pref, multilen, b'abar', db=dupsdb)
                await checkfilt(slab.multiScanByDupsBack, pref, multilen, b'abar', db=dupsdb)
                await checkfilt(slab.multiScanKeysByPref, pref, multilen, b'a', db=dupsdb)
                await checkfilt(slab.multiScanKeysByRange, pref, multilen, b'abar', lmax=b'afoo', db=dupsdb)
                await checkfilt(slab.multiScanKeysByDups, pref, multilen, b'abar', db=dupsdb)

    async def test_lmdbslab_base(self):

        with self.getTestDir() as dirn0, self.getTestDir(startdir=dirn0) as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            with self.raises(s_exc.BadArg):
                await s_lmdbslab.Slab.anit(path, map_size=None)

            slab = await s_lmdbslab.Slab.anit(path, map_size=1000000)

            slabs = slab.getSlabsInDir(dirn)
            self.eq(slabs, [slab])

            slabs = slab.getSlabsInDir(pathlib.Path(dirn) / 'nowhere')
            self.len(0, slabs)

            slabs = slab.getSlabsInDir(pathlib.Path(dirn).parent)
            self.ge(1, len(slabs))

            foo = slab.initdb('foo')
            baz = slab.initdb('baz')
            bar = slab.initdb('bar', dupsort=True)
            empty = slab.initdb('empty')
            barfixed = slab.initdb('barfixed', dupsort=True, dupfixed=True)

            await slab.put(b'\x00\x01', b'hehe', db=foo)
            await slab.put(b'\x00\x02', b'haha', db=foo)
            await slab.put(b'\x01\x03', b'hoho', db=foo)

            for db in (bar, barfixed):
                await slab.put(b'\x00\x01', b'hehe', dupdata=True, db=db)
                await slab.put(b'\x00\x02', b'haha', dupdata=True, db=db)
                await slab.put(b'\x00\x02', b'visi', dupdata=True, db=db)
                await slab.put(b'\x00\x02', b'zomg', dupdata=True, db=db)
                await slab.put(b'\x00\x03', b'hoho', dupdata=True, db=db)

            await slab.put(b'\x00\x01', b'hehe', db=baz)
            await slab.put(b'\xff', b'haha', db=baz)

            await slab.put(b'\xff\xff', b'hoho', append=True, db=baz)  # Should succeed
            await slab.put(b'\xaa\xff', b'hoho', append=True, db=baz)  # Should fail (not the last key)

            self.true(slab.dirty)

            self.true(slab.forcecommit())
            self.false(slab.dirty)

            self.eq(b'\x00\x01', slab.firstkey(db=foo))
            self.none(slab.firstkey(db=empty))
            self.eq(b'\x01\x03', slab.lastkey(db=foo))
            self.none(slab.lastkey(db=empty))

            self.eq(b'hehe', slab.get(b'\x00\x01', db=foo))

            items = list(slab.scanByPref(b'\x00', db=foo))
            self.eq(items, ((b'\x00\x01', b'hehe'), (b'\x00\x02', b'haha')))

            items = list(slab.scanByRange(b'\x00\x02', b'\x01\x03', db=foo))
            self.eq(items, ((b'\x00\x02', b'haha'), (b'\x01\x03', b'hoho')))

            for db in (bar, barfixed):
                items = list(slab.scanByDups(b'\x00\x02', db=db))
                self.eq(items, ((b'\x00\x02', b'haha'), (b'\x00\x02', b'visi'), (b'\x00\x02', b'zomg')))

                items = list(slab.scanByDups(b'\x00\x04', db=db))
                self.eq(items, ())

            # Test scanByPref startkey, startvalu
            items = list(slab.scanByPref(b'\x00', db=bar))
            alld = [(b'\x00\x01', b'hehe'),
                    (b'\x00\x02', b'haha'),
                    (b'\x00\x02', b'visi'),
                    (b'\x00\x02', b'zomg'),
                    (b'\x00\x03', b'hoho')]
            self.eq(alld, items)

            items = list(slab.scanByPref(b'\x00', startkey=b'\x02', db=bar))
            self.eq(alld[1:], items)

            items = list(slab.scanByPref(b'\x00', startkey=b'\x02', startvalu=b'vaaa', db=bar))
            self.eq(alld[2:], items)

            self.true(slab.prefexists(b'\x00', db=baz))
            self.true(slab.prefexists(b'\x00\x01', db=baz))
            self.false(slab.prefexists(b'\x00\x03', db=baz))
            self.false(slab.prefexists(b'\x02', db=baz))
            self.true(slab.prefexists(b'\xff\xff', db=baz))
            self.false(slab.prefexists(b'\xff\xff', db=foo))
            self.false(slab.prefexists(b'\xaa\xff', db=baz))

            self.true(slab.rangeexists(b'\x00', b'\x01', db=baz))
            self.true(slab.rangeexists(b'\x00\x00', b'\x00\x04', db=baz))
            self.false(slab.rangeexists(b'\x00\x04', b'\x01', db=baz))
            self.true(slab.rangeexists(b'\x05', None, db=baz))
            self.false(slab.rangeexists(b'\xfa', b'\xfc', db=baz))
            self.false(slab.rangeexists(b'\x00\x00', b'\x00\x00', db=foo))
            self.false(slab.rangeexists(b'\x01\x04', b'\x01\x05', db=foo))

            # backwards scan tests
            items = list(slab.scanByRangeBack(b'\x00', db=foo))
            self.eq(items, ())

            items = list(slab.scanByPrefBack(b'\x00', db=foo))
            self.eq(items, ((b'\x00\x02', b'haha'), (b'\x00\x01', b'hehe')))

            items = list(slab.scanByPrefBack(b'\x01', db=foo))
            self.eq(items, ((b'\x01\x03', b'hoho'),))

            items = list(slab.scanByPrefBack(b'\xff', db=baz))
            self.eq(items, ((b'\xff\xff', b'hoho'), (b'\xff', b'haha')))

            items = list(slab.scanByRangeBack(b'\x00\x03', db=foo))
            self.eq(items, ((b'\x00\x02', b'haha'), (b'\x00\x01', b'hehe')))

            items = list(slab.scanByRangeBack(b'\x00\x03', b'\x00\x02', db=foo))
            self.eq(items, ((b'\x00\x02', b'haha'), ))

            items = list(slab.scanByRangeBack(b'\x01\x03', b'\x00\x02', db=foo))
            self.eq(items, ((b'\x01\x03', b'hoho'), (b'\x00\x02', b'haha')))

            items = list(slab.scanByRangeBack(b'\x01\x05', b'\x00\x02', db=foo))
            self.eq(items, ((b'\x01\x03', b'hoho'), (b'\x00\x02', b'haha')))

            for db in (bar, barfixed):
                items = list(slab.scanByDupsBack(b'\x00\x02', db=db))
                self.eq(items, ((b'\x00\x02', b'zomg'), (b'\x00\x02', b'visi'), (b'\x00\x02', b'haha')))

                items = list(slab.scanByDupsBack(b'\x00\x04', db=db))
                self.eq(items, ())

                with s_lmdbslab.ScanBack(slab, db=db) as scan:
                    scan.first()
                    self.eq(scan.atitem, (b'\x00\x03', b'hoho'))

            items = list(slab.scanByFullBack(db=foo))
            self.eq(items, ((b'\x01\x03', b'hoho'), (b'\x00\x02', b'haha'), (b'\x00\x01', b'hehe')))

            with s_lmdbslab.ScanBack(slab, db=foo) as scan:
                scan.set_key(b'\x00\x02')
                self.eq(scan.atitem, (b'\x00\x02', b'haha'))

            # test scans on emptydb

            emptydb = slab.initdb('empty')

            items = list(slab.scanByPrefBack(b'\x00\x01', db=emptydb))
            self.eq(items, ())

            items = list(slab.scanByPrefBack(b'\xff\xff', db=emptydb))
            self.eq(items, ())

            items = list(slab.scanByRangeBack(b'\x00\x01', db=emptydb))
            self.eq(items, ())

            items = list(slab.scanByFullBack(db=emptydb))
            self.eq(items, ())

            # ok... lets start a scan and then rip out the xact...
            scan = slab.scanByPref(b'\x00', db=foo)
            self.eq((b'\x00\x01', b'hehe'), next(scan))

            slab.forcecommit()

            items = list(scan)
            self.eq(items, ((b'\x00\x02', b'haha'),))

            for db in (bar, barfixed):
                # to test iternext_dup, lets do the same with a dup scan
                scan = slab.scanByDups(b'\x00\x02', db=db)
                self.eq((b'\x00\x02', b'haha'), next(scan))

            slab.forcecommit()

            items = list(scan)
            self.eq(items, ((b'\x00\x02', b'visi'), (b'\x00\x02', b'zomg')))

            # do the same with backwards scanning
            scan = slab.scanByRangeBack(b'\x01\x03', db=foo)
            self.eq((b'\x01\x03', b'hoho'), next(scan))

            slab.forcecommit()

            items = list(scan)
            self.eq(items, ((b'\x00\x02', b'haha'), (b'\x00\x01', b'hehe')))

            # Copy a database inside the same slab
            with self.raises(s_exc.DataAlreadyExists):
                await slab.copydb(foo, slab, 'bar')
            self.eq(3, await slab.copydb(foo, slab, 'foo2'))

            # Increase the size of the new source DB to trigger a resize on the next copydb
            foo2 = slab.initdb('foo2')
            await slab.put(b'bigkey', b'x' * 1024 * 1024, dupdata=True, db=foo2)

            vardict = {}

            def progfunc(count):
                vardict['prog'] = count

            # Copy a database to a different slab
            path2 = os.path.join(dirn, 'test2.lmdb')
            async with await s_lmdbslab.Slab.anit(path2, map_size=512 * 1024) as slab2:
                with patch('synapse.lib.lmdbslab.PROGRESS_PERIOD', 2):

                    self.eq(4, await slab.copydb(foo2, slab2, destdbname='foo2', progresscb=progfunc))
                    self.gt(vardict.get('prog', 0), 0)

            # Test slab.drop and slab.dbexists
            self.true(slab.dbexists('foo2'))
            slab.dropdb('foo2')
            self.false(slab.dbexists('foo2'))

            self.none(slab.dropdb('notadb'))

            # start a scan and then fini the whole db...
            scan = slab.scanByPref(b'\x00', db=foo)
            self.eq((b'\x00\x01', b'hehe'), next(scan))

            scanback = slab.scanByPrefBack(b'\x00', db=foo)
            self.eq((b'\x00\x02', b'haha'), next(scanback))

            await slab.fini()

            self.raises(s_exc.IsFini, next, scan)
            self.raises(s_exc.IsFini, next, scanback)

            slabs = s_lmdbslab.Slab.getSlabsInDir(dirn)
            self.len(0, slabs)

    def simplenow(self):
        self._nowtime += 1000
        return self._nowtime

    async def test_lmdbslab_commit_warn(self):
        with self.getTestDir() as dirn, patch('synapse.lib.lmdbslab.Slab.WARN_COMMIT_TIME_MICROS', 1), \
                patch('synapse.common.now', self.simplenow):
            path = os.path.join(dirn, 'test.lmdb')
            with self.getLoggerStream('synapse.lib.lmdbslab') as stream:
                async with await s_lmdbslab.Slab.anit(path, map_size=100000) as slab:
                    foo = slab.initdb('foo', dupsort=True)
                    byts = b'\x00' * 256
                    for i in range(10):
                        await slab.put(b'\xff\xff\xff\xff' + s_common.guid(i).encode('utf8'), byts, db=foo)
                await stream.expect('Commit with', timeout=1)

            msgs = stream.jsonlines()
            self.gt(len(msgs), 0)
            self.nn(msgs[0]['params'].get('delta'))
            self.nn(msgs[0]['params'].get('path'))
            self.nn(msgs[0]['params'].get('xactopslen'))
            self.sorteq([
                'vm.swappiness',
                'vm.dirty_expire_centisecs',
                'vm.dirty_writeback_centisecs',
                'vm.dirty_background_ratio',
                'vm.dirty_background_bytes',
                'vm.dirty_ratio',
                'vm.dirty_bytes',
            ], msgs[0]['params'].get('sysctls', {}).keys())

    async def test_lmdbslab_commit_over_max_xactops(self):

        # Make sure that we don't confuse the periodic commit with the max replay log commit
        with (self.getTestDir() as dirn,
              patch('synapse.lib.lmdbslab.Slab.WARN_COMMIT_TIME_MICROS', 1),
              patch('synapse.lib.lmdbslab.Slab.COMMIT_PERIOD', 100)
              ):
            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path, max_replay_log=100, map_size=100_000_000) as slab:
                foo = slab.initdb('foo', dupsort=True)

                byts = b'\x00' * 256
                for i in range(1000):
                    await slab.put(b'\xff\xff\xff\xff' + s_common.guid(i).encode('utf8'), byts, db=foo)

            # Let the slab close and then grab its stats
            stats = slab.statinfo()
            commitstats = stats.get('commitstats', ())
            self.gt(len(commitstats), 0)
            commitstats = [x[1] for x in commitstats if x[1] != 0]
            self.eq(commitstats, (100, 100, 100, 100, 100, 100, 100, 100, 100, 100))

    async def test_lmdbslab_commitpulse(self):
        # a commitpulse=False slab opts out of the periodic sync loop and does
        # not fire the 'commit' event; its owner is responsible for committing.
        with self.getTestDir() as dirn:
            pulsepath = os.path.join(dirn, 'pulse.lmdb')
            nopulsepath = os.path.join(dirn, 'nopulse.lmdb')

            async with await s_lmdbslab.Slab.anit(pulsepath, map_size=100000) as pulse, \
                       await s_lmdbslab.Slab.anit(nopulsepath, map_size=100000, commitpulse=False) as nopulse:

                self.true(pulse.commitpulse)
                self.false(nopulse.commitpulse)

                # a 'commit' listener fires for the pulsing slab but never for the
                # commitpulse=False one.
                pulsed = []
                nopulsed = []
                pulse.on('commit', lambda mesg: pulsed.append(True))
                nopulse.on('commit', lambda mesg: nopulsed.append(True))

                foo = pulse.initdb('foo')
                bar = nopulse.initdb('bar')

                await pulse.put(b'k', b'v', db=foo)
                await nopulse.put(b'k', b'v', db=bar)

                self.true(pulse.dirty)
                self.true(nopulse.dirty)

                # the periodic loop commits only the pulsing slab
                await s_lmdbslab.Slab.syncLoopOnce()

                self.false(pulse.dirty)
                self.true(nopulse.dirty)
                self.eq(pulsed, [True])
                self.eq(nopulsed, [])

                # the owner commits the commitpulse=False slab itself; sync() is a
                # pure forcecommit and still does not fire 'commit'.
                await nopulse.sync()
                self.false(nopulse.dirty)
                self.eq(nopulsed, [])

    async def test_lmdbslab_commit_callbacks(self):
        # a buffered writer registers its flush on the slab, so its values are committed
        # with the writes around them without anything flushing it by hand - in either
        # commit mode, and for a writer registered directly by a caller.
        with self.getTestDir() as dirn:

            for commitpulse in (True, False):

                path = os.path.join(dirn, f'test{commitpulse}.lmdb')

                async with await s_lmdbslab.Slab.anit(path, map_size=1000000,
                                                      commitpulse=commitpulse) as slab:

                    hot = await slab.getHotCount('hot')
                    keyval = await s_lmdbslab.HotKeyVal.anit(slab, 'keyval')
                    lru = await slab.getLruHotCount('lru')

                    called = []
                    slab.addCommitCallback(lambda: called.append(True))

                    hot.inc('bumped', valu=3)
                    keyval.set('buffered', 'valu')
                    lru.inc(b'lrukey', valu=2)

                    # buffered, so nothing has reached the slab yet
                    self.none(hot.getFresh('bumped'))

                    # the commit alone makes all three durable
                    await slab.sync()

                    self.eq([True], called)
                    self.eq(3, hot.getFresh('bumped'))
                    self.eq('valu', keyval.getFresh('buffered'))
                    self.eq(2, s_common.signedint64un(slab.get(b'lrukey', db=lru.db)))

                    self.len(0, hot.dirty)
                    self.len(0, keyval.dirty)
                    self.len(0, lru.dirty)

    async def test_lmdbslab_hotcount_buffered(self):
        # set() and inc() only mark the key dirty; the flush the slab runs at commit is
        # what puts the value into the transaction, so nothing has to call sync().
        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path, map_size=100000, commitpulse=False) as slab:
                hot = await slab.getHotCount('counts')

                hot.set('buffered', 10)
                hot.inc('bumped')
                hot.inc('bumped', valu=4)

                # readable from cache immediately, but not yet in the txn
                self.eq(10, hot.get('buffered'))
                self.eq(5, hot.get('bumped'))
                self.none(hot.getFresh('buffered', defv=None))
                self.none(hot.getFresh('bumped', defv=None))
                self.isin(b'buffered', hot.dirty)
                self.isin(b'bumped', hot.dirty)

                # the commit alone persists both, with the repeated bumps collapsed into
                # the one write the flush makes
                slab.forcecommit()
                self.eq(10, hot.getFresh('buffered'))
                self.eq(5, hot.getFresh('bumped'))
                self.len(0, hot.dirty)

    async def test_lmdbslab_hotcount_inc_dirty(self):
        # inc() must dirty the slab, or the buffered value is skipped by both the sync
        # loop and Slab.commitDirtyNow() and is silently lost until fini.
        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path, map_size=100000) as slab:
                hot = await slab.getHotCount('counts')

                slab.forcecommit()
                self.false(slab.dirty)

                hot.inc('woot')

                self.true(slab.dirty)

                await s_lmdbslab.Slab.commitDirtyNow()
                self.eq(1, hot.getFresh('woot'))

    async def test_lmdbslab_max_replay_nopulse(self):
        # a process whose slabs are all commitpulse=False never starts the sync loop, so
        # there is no syncevnt to nudge when a transaction overflows the replay log.
        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path, map_size=1000000, max_replay_log=100,
                                                 commitpulse=False) as slab:

                foo = slab.initdb('foo', dupsort=True)
                byts = b'\x00' * 256

                # pin the class attr rather than asserting on it, so an unrelated open
                # slab elsewhere in the process cannot mask what is under test here.
                with patch.object(s_lmdbslab.Slab, 'syncevnt', None):

                    for i in range(150):
                        slab._put(b'\xff\xff\xff\xff' + s_common.guid(i).encode('utf8'), byts, db=foo)

                    # the owner commits it per nexus transaction instead
                    await slab.sync()

                self.false(slab.dirty)

    async def test_lmdbslab_mapfull_nocommit(self):
        '''
        Growing the map must not commit the transaction it grew for. A commitpulse=False
        slab is committed by its owner once the nexus transaction it belongs to is
        applied, so a write which happens to fill the map cannot make a partial edit
        durable ahead of the rest of it.
        '''
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            byts = b'\x00' * 512

            async with await s_lmdbslab.Slab.anit(path, map_size=32000, growsize=5000,
                                                  commitpulse=False) as slab:

                foo = slab.initdb('foo')

                before = slab.mapsize
                commits = len(slab.commitstats)

                for i in range(200):
                    slab._put(i.to_bytes(4, 'big'), byts, db=foo)

                # the map grew, and nothing was committed on the way
                self.gt(slab.mapsize, before)
                self.eq(commits, len(slab.commitstats))
                self.true(slab.dirty)

                # so a crash here loses the whole edit rather than half of it
                await slab.sync()

                self.eq(commits + 1, len(slab.commitstats))
                self.false(slab.dirty)

                for i in range(200):
                    self.eq(byts, slab.get(i.to_bytes(4, 'big'), db=foo))

    async def test_lmdbslab_max_replay(self):
        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'test.lmdb')

            my_maxlen = 100

            # Make sure that we don't confuse the periodic commit with the max replay log commit

            with patch('synapse.lib.lmdbslab.Slab.COMMIT_PERIOD', 10):
                async with await s_lmdbslab.Slab.anit(path, map_size=100000, max_replay_log=my_maxlen) as slab:
                    foo = slab.initdb('foo', dupsort=True)
                    byts = b'\x00' * 256

                    waiter = s_base.Waiter(slab, 1, 'commit')

                    for i in range(150):
                        slab._put(b'\xff\xff\xff\xff' + s_common.guid(i).encode('utf8'), byts, db=foo)

                    self.true(slab.syncevnt.is_set())

                    retn = await waiter.wait(timeout=1)
                    self.nn(retn)
                    self.len(1, retn)

    async def test_lmdbslab_maxsize(self):
        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'test.lmdb')

            my_maxsize = 400000
            async with await s_lmdbslab.Slab.anit(path, map_size=100000, maxsize=my_maxsize) as slab:
                foo = slab.initdb('foo', dupsort=True)
                byts = b'\x00' * 256

                # Trigger an out-of-space
                with self.raises(s_exc.DbOutOfSpace):

                    for i in range(1000):
                        await slab.put(b'\xff\xff\xff\xff' + s_common.guid(i).encode('utf8'), byts, db=foo)

            # reopened writable, the map is opened at maxsize so writes which fit succeed
            async with await s_lmdbslab.Slab.anit(path, map_size=100000) as slab:

                self.eq(my_maxsize, slab.mapsize)
                self.eq(my_maxsize, slab.lenv.info()['map_size'])

                foo = slab.initdb('foo', dupsort=True)
                for i in range(400):
                    await slab.put(b'\xff\xff\xff\xff' + s_common.guid(i).encode('utf8'), byts, db=foo)

                await slab.sync()

                self.eq(400, sum(1 for _ in slab.scanByFull(db=foo)))
                self.eq(my_maxsize, slab.mapsize)

            # lets ensure our maxsize persisted and it caps the mapsize
            async with await s_lmdbslab.Slab.anit(path, map_size=100000, readonly=True) as newdb:
                self.eq(my_maxsize, newdb.mapsize)
                self.eq(my_maxsize, newdb.maxsize)

    async def test_lmdbslab_scanbump(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path, map_size=100000, growsize=10000) as slab:

                foo = slab.initdb('foo', dupsort=True)
                foo2 = slab.initdb('foo2', dupsort=False)
                bar = slab.initdb('bar', dupsort=True)

                multikey = b'\xff\xff\xff\xfe' + s_common.guid(2000).encode('utf8')

                byts = b'\x00' * 256
                for i in range(10):
                    await slab.put(multikey, s_common.int64en(i), dupdata=True, db=foo)
                    await slab.put(s_common.int64en(i), byts, db=foo2)

                iter1 = slab.scanByDups(multikey, db=foo)
                iter2 = slab.scanByFull(db=foo2)

                for _ in range(6):
                    next(iter1)
                    next(iter2)

                iterback = slab.scanByDupsBack(multikey, db=foo)
                next(iterback)

                iterback2 = slab.scanByFullBack(db=foo2)
                next(iterback2)

                iterback3 = slab.scanByDupsBack(multikey, db=foo)
                iterback4 = slab.scanByFullBack(db=foo2)

                for _ in range(8):
                    next(iterback3)
                    next(iterback4)

                iterback5 = slab.scanByDupsBack(multikey, db=foo)
                next(iterback5)

                iterback6 = slab.scanByFullBack(db=foo2)
                next(iterback6)

                # Delete keys to cause set_range in iternext to fail
                for i in range(5):
                    slab.delete(multikey, s_common.int64en(i + 5), db=foo)
                    slab.delete(s_common.int64en(i + 5), db=foo2)

                slab.forcecommit()

                self.raises(StopIteration, next, iter1)
                self.raises(StopIteration, next, iter2)
                self.len(5, iterback)
                self.len(5, iterback2)

                # Delete all the keys in front of a backwards scan
                for i in range(4):
                    slab.delete(multikey, s_common.int64en(i), db=foo)
                    slab.delete(s_common.int64en(i), db=foo2)

                self.raises(StopIteration, next, iterback3)
                self.raises(StopIteration, next, iterback4)

                # Delete remaining keys so curs.last fails
                slab.delete(multikey, s_common.int64en(4), db=foo)
                slab.delete(s_common.int64en(4), db=foo2)

                self.raises(StopIteration, next, iterback5)
                self.raises(StopIteration, next, iterback6)

                await slab.put(b'\x00', b'asdf', dupdata=True, db=bar)
                await slab.put(b'\x01', b'qwer', dupdata=True, db=bar)
                iterback = slab.scanByRangeBack(b'\x00', db=bar)
                self.eq((b'\x00', b'asdf'), next(iterback))
                slab.delete(b'\x00', b'asdf', db=bar)
                slab.forcecommit()
                self.raises(StopIteration, next, iterback)

                # range scan where we delete the entry we're on
                # and it's the only thing in the slab.
                iterrange = slab.scanByRange(b'\x00', db=bar)
                self.eq((b'\x01', b'qwer'), next(iterrange))
                slab.delete(b'\x01', b'qwer', db=bar)
                slab.forcecommit()
                self.raises(StopIteration, next, iterrange)

    async def test_lmdbslab_scanbump2(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path, map_size=100000, growsize=10000) as slab:

                dupydb = slab.initdb('dup', dupsort=True)
                dupndb = slab.initdb('ndup', dupsort=False)

                for db in (dupndb, dupydb):
                    await slab.put(b'1', b'', db=db)
                    await slab.put(b'2', b'', db=db)
                    await slab.put(b'3', b'', db=db)

                    # forwards, bump after 2nd entry
                    it = slab.scanByFull(db=db)
                    self.eq((b'1', b''), next(it))
                    self.eq((b'2', b''), next(it))
                    slab.forcecommit()
                    self.eq((b'3', b''), next(it))
                    self.raises(StopIteration, next, it)

                    # backwards, bump after 2nd entry
                    it = slab.scanByFullBack(db=db)
                    self.eq((b'3', b''), next(it))
                    self.eq((b'2', b''), next(it))
                    slab.forcecommit()
                    self.eq((b'1', b''), next(it))
                    self.raises(StopIteration, next, it)

                    # forwards, bump/delete after 2nd entry
                    it = slab.scanByFull(db=db)
                    self.eq((b'1', b''), next(it))
                    self.eq((b'2', b''), next(it))
                    slab.forcecommit()
                    slab.delete(b'2', db=db)
                    self.eq((b'3', b''), next(it))
                    self.raises(StopIteration, next, it)

                    it = slab.scanByFull(db=db)
                    self.eq((b'1', b''), next(it))
                    slab.forcecommit()
                    slab.delete(b'3', db=db)
                    self.raises(StopIteration, next, it)

                    await slab.put(b'2', b'', db=db)
                    await slab.put(b'3', b'', db=db)

                    # backwards, bump/delete after 2nd entry
                    it = slab.scanByFullBack(db=db)
                    self.eq((b'3', b''), next(it))
                    self.eq((b'2', b''), next(it))
                    slab.forcecommit()
                    slab.delete(b'2', db=db)
                    self.eq((b'1', b''), next(it))
                    self.raises(StopIteration, next, it)

                    it = slab.scanByFullBack(db=db)
                    slab.forcecommit()
                    slab.delete(b'3', db=db)
                    self.eq((b'1', b''), next(it))
                    self.raises(StopIteration, next, it)

                slab.delete(b'1', db=dupydb)
                slab.delete(b'2', db=dupydb)
                slab.delete(b'3', db=dupydb)
                await slab.put(b'0', b'', db=dupydb)
                await slab.put(b'1', b'1', db=dupydb)
                await slab.put(b'1', b'2', db=dupydb)
                await slab.put(b'1', b'3', db=dupydb)
                await slab.put(b'2', b'', db=dupydb)

                # dupsort=yes, forwards, same keys, bump after 2nd entry
                it = slab.scanByFull(db=dupydb)
                self.eq((b'0', b''), next(it))
                self.eq((b'1', b'1'), next(it))
                self.eq((b'1', b'2'), next(it))
                slab.forcecommit()
                self.eq((b'1', b'3'), next(it))
                self.eq((b'2', b''), next(it))
                self.raises(StopIteration, next, it)

                # forwards, bump/delete after 2nd entry
                it = slab.scanByFull(db=dupydb)
                self.eq((b'0', b''), next(it))
                self.eq((b'1', b'1'), next(it))
                slab.forcecommit()
                slab.delete(b'1', val=b'2', db=dupydb)
                self.eq((b'1', b'3'), next(it))
                self.eq((b'2', b''), next(it))
                self.raises(StopIteration, next, it)

                it = slab.scanByFull(db=dupydb)
                self.eq((b'0', b''), next(it))
                self.eq((b'1', b'1'), next(it))
                self.eq((b'1', b'3'), next(it))
                slab.forcecommit()
                slab.delete(b'1', val=b'3', db=dupydb)
                self.eq((b'2', b''), next(it))
                self.raises(StopIteration, next, it)

                await slab.put(b'1', b'2', db=dupydb)
                await slab.put(b'1', b'3', db=dupydb)

                # dupsort=yes, backwards, same keys, bump after 2nd entry
                it = slab.scanByFullBack(db=dupydb)
                self.eq((b'2', b''), next(it))
                self.eq((b'1', b'3'), next(it))
                self.eq((b'1', b'2'), next(it))
                slab.forcecommit()
                self.eq((b'1', b'1'), next(it))
                self.eq((b'0', b''), next(it))
                self.raises(StopIteration, next, it)

                # dupsort=yes, backwards, same keys, bump/delete after 2nd entry
                it = slab.scanByFullBack(db=dupydb)
                self.eq((b'2', b''), next(it))
                self.eq((b'1', b'3'), next(it))
                self.eq((b'1', b'2'), next(it))
                slab.forcecommit()
                slab.delete(b'1', val=b'2', db=dupndb)
                self.eq((b'1', b'1'), next(it))
                self.eq((b'0', b''), next(it))
                self.raises(StopIteration, next, it)

                await slab.put(b'1', b'2', db=dupydb)
                await slab.put(b'1', b'3', db=dupydb)

                # single key, forwards, bump after 2nd entry
                it = slab.scanByDups(db=dupydb, lkey=b'1')
                self.eq((b'1', b'1'), next(it))
                self.eq((b'1', b'2'), next(it))
                slab.forcecommit()
                self.eq((b'1', b'3'), next(it))
                self.raises(StopIteration, next, it)

                # single key, forwards, bump/delete after 2nd entry
                it = slab.scanByDups(db=dupydb, lkey=b'1')
                self.eq((b'1', b'1'), next(it))
                slab.forcecommit()
                slab.delete(b'1', val=b'2', db=dupydb)
                self.eq((b'1', b'3'), next(it))
                self.raises(StopIteration, next, it)

                it = slab.scanByDups(db=dupydb, lkey=b'1')
                self.eq((b'1', b'1'), next(it))
                slab.forcecommit()
                slab.delete(b'1', val=b'3', db=dupydb)
                self.raises(StopIteration, next, it)

                await slab.put(b'1', b'2', db=dupydb)
                await slab.put(b'1', b'3', db=dupydb)

                # dupsort=yes, backwards, same keys, bump after 2nd entry
                it = slab.scanByDupsBack(db=dupydb, lkey=b'1')
                self.eq((b'1', b'3'), next(it))
                self.eq((b'1', b'2'), next(it))
                slab.forcecommit()
                self.eq((b'1', b'1'), next(it))
                self.raises(StopIteration, next, it)

                # dupsort=yes, backwards, same keys, bump/delete after 2nd entry
                it = slab.scanByDupsBack(db=dupydb, lkey=b'1')
                self.eq((b'1', b'3'), next(it))
                self.eq((b'1', b'2'), next(it))
                slab.forcecommit()
                slab.delete(b'1', val=b'2', db=dupndb)
                self.eq((b'1', b'1'), next(it))
                self.raises(StopIteration, next, it)

    async def test_lmdbslab_scan_delete_noreyield(self):

        # Deleting unrelated entries from a db while a scan iterates it must not
        # disrupt the live cursor and re-emit rows. The slab bumps
        # active scans on delete/pop so they resume cleanly on the next step.
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path) as slab:

                dupsdb = slab.initdb('dups', dupsort=True)

                async def scan_deleting(genr, decode, *unrelated):
                    # add unrelated rows (sorting before/after the scanned range)
                    # and delete one per yielded row to perturb the live cursor
                    for lkey, lval in unrelated:
                        await slab.put(lkey, lval, dupdata=True, db=dupsdb)

                    todel = list(unrelated)
                    seen = []
                    async for lkey, lval in genr:
                        seen.append(decode(lkey, lval))
                        if todel:
                            dkey, dval = todel.pop()
                            slab.delete(dkey, dval, db=dupsdb)

                    return seen

                # scanByDups: four dups under one key
                key = b'\x10key'
                for i in range(4):
                    await slab.put(key, s_common.int64en(i), dupdata=True, db=dupsdb)

                seen = await scan_deleting(
                    s_coro.agen(slab.scanByDups(key, db=dupsdb)),
                    lambda lkey, lval: s_common.int64un(lval),
                    (b'\x00aaa', s_common.int64en(0)), (b'\xffzzz', s_common.int64en(0)))
                self.eq([0, 1, 2, 3], seen)

                # scanByPref: four keys sharing a prefix
                pref = b'\x20pref'
                for i in range(4):
                    await slab.put(pref + s_common.int64en(i), b'v', db=dupsdb)

                seen = await scan_deleting(
                    s_coro.agen(slab.scanByPref(pref, db=dupsdb)),
                    lambda lkey, lval: s_common.int64un(lkey[len(pref):]),
                    (b'\x00bbb', s_common.int64en(0)), (b'\xffyyy', s_common.int64en(0)))
                self.eq([0, 1, 2, 3], seen)

                # multiScanByDups: the poly-index lift path that exposed the bug
                mpref = b'\x30mpref'
                mval = b'val'
                full = mpref + s_common.int64en(0) + mval
                for i in range(4):
                    await slab.put(full, s_common.int64en(i), dupdata=True, db=dupsdb)

                seen = await scan_deleting(
                    slab.multiScanByDups(mpref, 8, mval, db=dupsdb),
                    lambda lkey, lval: s_common.int64un(lval),
                    (b'\x00ccc', s_common.int64en(0)), (b'\xffxxx', s_common.int64en(0)))
                self.eq([0, 1, 2, 3], seen)

    async def test_lmdbslab_scanback(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path, map_size=100000, growsize=10000) as slab:

                foodup = slab.initdb('foodup', dupsort=True)
                foonodup = slab.initdb('foonodup', dupsort=False)

                for db in (foodup, foonodup):
                    await slab.put(b'\x01', b'foo', db=db)
                    await slab.put(b'\x01\x01', b'bar', db=db)
                    await slab.put(b'\x01\x03', b'baz', db=db)
                    await slab.put(b'\x02', b'faz', db=db)

                items = list(slab.scanByPrefBack(b'\x01', db=foonodup))
                self.eq(items, (
                    (b'\x01\x03', b'baz'),
                    (b'\x01\x01', b'bar'),
                    (b'\x01', b'foo')
                ))

                self.eq((), list(slab.scanByPrefBack(b'\x00', db=foonodup)))

                await slab.put(b'\x01\x03', b'waz', db=foodup)

                items = list(slab.scanByPrefBack(b'\x01', db=foodup))
                self.eq(items, (
                    (b'\x01\x03', b'waz'),
                    (b'\x01\x03', b'baz'),
                    (b'\x01\x01', b'bar'),
                    (b'\x01', b'foo')
                ))

    async def test_lmdbslab_count_empty(self):

        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path, map_size=100000, growsize=10000) as slab:
                self.eq(0, await slab.countByPref(b'asdf'))

    async def test_lmdbslab_grow(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path, map_size=100000, growsize=10000) as slab:

                foo = slab.initdb('foo', dupsort=True)
                foo2 = slab.initdb('foo2', dupsort=False)

                byts = b'\x00' * 256
                for i in range(100):
                    await slab.put(s_common.guid(i).encode('utf8'), byts, db=foo)
                    await slab.put(s_common.guid(1000 + i).encode('utf8'), byts, db=foo2)

                count = 0
                for _, _ in slab.scanByRange(b'', db=foo):
                    count += 1
                self.eq(count, 100)

                count = 0
                for _, _ in slab.scanByRangeBack(b'ffffffffffffffffffffffffffffffff', db=foo):
                    count += 1
                self.eq(count, 100)

                # Trigger a grow/bump in the middle of a scan; make sure new nodes come after current scan position
                iter = slab.scanByRange(b'', db=foo)
                for _ in range(50):
                    next(iter)

                iterback = slab.scanByRangeBack(b'ffffffffffffffffffffffffffffffff', db=foo)
                for _ in range(50):
                    next(iterback)

                multikey = b'\xff\xff\xff\xfe' + s_common.guid(2000).encode('utf8')
                mapsize = slab.mapsize
                count = 0

                # Write until we grow
                while mapsize == slab.mapsize:
                    count += 1
                    rv = await slab.put(multikey, s_common.guid(count + 100000).encode('utf8') + byts, dupdata=True, db=foo)
                    self.true(rv)

                self.eq(50 + count, sum(1 for _ in iter))
                self.eq(50, sum(1 for _ in iterback))

                self.true(os.path.isfile(slab.optspath))

                # Trigger a grow/bump in the middle of a dup scan
                iter = slab.scanByDups(multikey, db=foo)
                next(iter)

                iter2 = slab.scanByFull(db=foo2)
                next(iter2)

                iterback = slab.scanByDupsBack(multikey, db=foo)
                next(iterback)

                iterback2 = slab.scanByFullBack(db=foo2)
                next(iterback2)

                multikey = b'\xff\xff\xff\xff' + s_common.guid(i + 150000).encode('utf8')
                for i in range(200):
                    await slab.put(multikey, s_common.guid(i + 200000).encode('utf8') + byts, dupdata=True, db=foo)

                self.eq(count - 1, sum(1 for _ in iter))
                self.eq(99, sum(1 for _ in iter2))

                self.eq(count - 1, sum(1 for _ in iterback))
                self.eq(99, sum(1 for _ in iterback2))

                grownsize = slab.mapsize

            # reopening with the original map_size keeps the grown map, and its headroom
            async with await s_lmdbslab.Slab.anit(path, map_size=100000) as slab:

                mapsize = slab.mapsize
                self.ge(mapsize, grownsize)
                self.eq(mapsize, slab.lenv.info()['map_size'])

                fulls = []
                realfull = slab._handle_mapfull

                def countfull():
                    fulls.append(True)
                    return realfull()

                slab._handle_mapfull = countfull

                foo = slab.initdb('foo', dupsort=True)
                await slab.put(b'\xff\xff\xff\xfd', byts, db=foo)
                await slab.sync()

                self.len(0, fulls)
                self.eq(mapsize, slab.mapsize)

            # lets ensure our mapsize / growsize persisted, and make sure readonly works
            async with await s_lmdbslab.Slab.anit(path, map_size=100000, readonly=True) as newdb:

                self.eq(10000, newdb.growsize)
                foo = newdb.initdb('foo', dupsort=True)
                for _, _ in newdb.scanByRange(b'', db=foo):
                    count += 1
                self.gt(count, 200)

                # Make sure readonly is really readonly
                self.raises(s_exc.IsReadOnly, newdb.dropdb, 'foo')
                self.raises(s_exc.IsReadOnly, newdb.replace, b'1234', b'3456')
                self.raises(s_exc.IsReadOnly, newdb.pop, b'1234')
                self.raises(s_exc.IsReadOnly, newdb.delete, b'1234')
                with self.raises(s_exc.IsReadOnly):
                    await newdb.putmulti((b'1234', b'3456'))
                    await newdb.put(b'1234', b'3456')

                # While we have the DB open in readonly, have another process write a bunch of data to cause the
                # map size to be increased

                ctx = multiprocessing.get_context('spawn')
                proc = ctx.Process(target=_writeproc, args=(path, ))
                proc.start()
                proc.join()

                # Now trigger a remap for me
                newdb.get(multikey, db=foo)

    async def test_lmdbslab_grow_putmulti(self):
        '''
        Test for a regression where putmulti's across a grow could corrupt the database

        Test for a regression where a generator being passed into a putmulti would result in a partial write
        '''
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            data = [i.to_bytes(4, 'little') for i in range(1000)]

            async with await s_lmdbslab.Slab.anit(path, map_size=10000) as slab:
                # A putmulti across a grow
                before_mapsize = slab.mapsize
                kvpairs = [(x, x) for x in data]
                retn = await slab.putmulti(kvpairs)
                self.eq(retn, (1000, 1000))

                after_mapsize1 = slab.mapsize
                self.gt(after_mapsize1, before_mapsize)

                # A putmulti across a grow with a generator passed in
                kvpairs = ((b' ' + x, x) for x in data)
                retn = await slab.putmulti(kvpairs)
                self.eq(retn, (1000, 1000))
                after_mapsize2 = slab.mapsize
                self.gt(after_mapsize2, after_mapsize1)

    async def test_lmdbslab_grow_replays_every_write(self):
        '''
        A mapfull aborts the transaction and replays it from the xactops journal, so every
        write must journal arguments its own method can be called back with.
        '''
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            byts = b'\x00' * 512

            async with await s_lmdbslab.Slab.anit(path, map_size=32000, growsize=5000) as slab:

                foo = slab.initdb('foo')
                dup = slab.initdb('dup', dupsort=True)

                before = slab.mapsize

                # the caller reuses its putmulti list, so the journal must hold what was written
                rows = []

                # one of each write in a single transaction, so the replay re-runs them all
                for i in range(200):
                    ikey = i.to_bytes(4, 'big')
                    slab._put(ikey, byts, db=foo)
                    slab._put(b'dup' + ikey, ikey, db=dup)  # dupsort caps the value size
                    slab.replace(ikey, byts + ikey, db=foo)
                    rows.append((b'mul' + ikey, ikey))
                    slab._putmulti(rows, db=foo)
                    rows.clear()

                    if i % 2:
                        self.eq(byts + ikey, slab.pop(ikey, db=foo))
                    else:
                        self.true(slab.delete(b'dup' + ikey, db=dup))

                # the writes grew the map, so the journal really was replayed
                self.gt(slab.mapsize, before)

                await slab.sync()

                # and the replay left the surviving rows exactly as the writes intended
                for i in range(200):
                    ikey = i.to_bytes(4, 'big')
                    self.eq(ikey, slab.get(b'mul' + ikey, db=foo))

                    if i % 2:
                        self.none(slab.get(ikey, db=foo))
                    else:
                        self.eq(byts + ikey, slab.get(ikey, db=foo))
                        self.none(slab.get(b'dup' + ikey, db=dup))

    async def test_lmdbslab_remove_mapfull(self):
        '''
        A delete or a pop can be the write which trips the mapfull: lmdb copies every page
        it touches, so removing rows needs free space of its own. The abort and replay must
        leave the removal applied, with its return value, and the rows around it intact.
        '''
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            byts = b'\x00' * 512

            async with await s_lmdbslab.Slab.anit(path, map_size=32000, growsize=5000) as slab:

                foo = slab.initdb('foo')

                before = slab.mapsize
                realfull = slab._handle_mapfull

                def counter(fulls):
                    def countfull():
                        fulls.append(True)
                        return realfull()
                    return countfull

                delfulls = []
                popfulls = []

                indx = 0
                dead = []
                for _ in range(6):

                    # each burst removes rows the puts ahead of it just wrote, so it starts
                    # with the map at its edge and has to grow it. Only the burst runs while
                    # its counter is in place, so anything counted is a mapfull that burst's
                    # own write raised.
                    for fulls, remove in ((delfulls, slab.delete), (popfulls, slab.pop)):

                        live = []
                        for _ in range(100):
                            ikey = indx.to_bytes(4, 'big')
                            indx += 1
                            slab._put(ikey, byts, db=foo)
                            live.append(ikey)

                        # commit the puts so the removals start with the map at its edge:
                        # a mapfull on the way past no longer commits for us
                        await slab.sync()

                        slab._handle_mapfull = counter(fulls)

                        for ikey in live:
                            # delete returns True, pop returns the row it removed
                            self.nn(remove(ikey, db=foo))

                        slab._handle_mapfull = realfull
                        dead.extend(live)

                self.gt(len(delfulls), 0)
                self.gt(len(popfulls), 0)
                self.gt(slab.mapsize, before)

                # a row written after the last replay, to show it neither resurrected the
                # deleted rows nor lost the writes which followed them
                last = indx.to_bytes(4, 'big')
                slab._put(last, byts, db=foo)

                await slab.sync()

                self.eq(byts, slab.get(last, db=foo))
                for ikey in dead:
                    self.none(slab.get(ikey, db=foo))

    async def test_lmdbslab_iternext_repeat_regression(self):
        '''
        Test for a scan being bumped in an iternext where the cursor is in the middle of a list of values with the same
        key
        '''

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            my_maxsize = 500000

            async with await s_lmdbslab.Slab.anit(path, map_size=100000, growsize=50000, maxsize=my_maxsize) as slab:
                foo = slab.initdb('foo', dupsort=True)

                key = b'foo'
                for i in range(100):
                    await slab.put(key, s_common.guid(i).encode('utf8'), db=foo)

                count = 0
                for _, _ in slab.scanByRange(b'', db=foo):
                    count += 1
                self.eq(count, 100)

                # Partially read through scan
                iter = slab.scanByRange(lmin=key, lmax=key, db=foo)
                for _ in range(60):
                    next(iter)

                # Trigger a bump by writing a bunch; make sure we're not writing into the middle of the scan
                multikey = b'\xff\xff\xff\xff' + s_common.guid(200).encode('utf8')
                mapsize = slab.mapsize
                count = 0
                while mapsize == slab.mapsize:
                    count += 1
                    await slab.put(multikey, s_common.guid(count).encode('utf8') + b'0' * 256, dupdata=True, db=foo)

                # we wrote 100, read 60.  We should read only another 40
                self.len(40, list(iter))

    async def test_slab_guid_stor(self):

        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'slab.lmdb')
            async with await s_lmdbslab.Slab.anit(path) as slab:
                guidstor = s_lmdbslab.GuidStor(slab, 'guids')

                self.false(guidstor.has('aaaa'))
                info0 = guidstor.gen('aaaa')
                self.false(guidstor.has('aaaa'))
                info0.set('hehe', 20)
                self.true(guidstor.has('aaaa'))
                self.eq(20, info0.get('hehe'))
                self.none(info0.get('haha'))

                info0.set('woot', {'woot': 1})
                self.eq((('hehe', 20), ('woot', {'woot': 1})), info0.items())

                self.eq({'woot': 1}, info0.get('woot'))
                self.eq({'woot': 1}, info0.pop('woot'))
                self.none(info0.get('woot'))
                self.none(info0.pop('woot'))
                self.true(info0.pop('woot', s_common.novalu) is s_common.novalu)

                iden1 = s_common.guid()
                info1 = guidstor.gen(iden1)
                self.false(guidstor.has(iden1))
                info1.set('weeee', 'wowie')
                self.true(guidstor.has(iden1))
                await guidstor.del_(iden1)
                self.false(guidstor.has(iden1))

                # Sad path case
                self.raises(s_exc.NotMsgpackSafe, info0.set, 'newp', {1, 2, 3})

            async with await s_lmdbslab.Slab.anit(path) as slab:
                guidstor = s_lmdbslab.GuidStor(slab, 'guids')
                info1 = guidstor.gen('aaaa')
                self.eq(20, info1.get('hehe'))
                self.none(info1.pop('woot'))
                self.len(1, info1.items())
                self.eq((('hehe', 20), ), info1.items())
                self.true(guidstor.has('aaaa'))
                self.false(guidstor.has(iden1))

    async def test_slab_initdb_grow(self):
        self.thisHostMust(platform='linux')

        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'slab.lmdb')
            async with await s_lmdbslab.Slab.anit(path, map_size=1024) as slab:
                mapcount = getFileMapCount('slab.lmdb/data.mdb')
                self.eq(1, mapcount)

                mapsize = slab.mapsize
                [slab.initdb(str(i)) for i in range(10)]
                self.gt(slab.mapsize, mapsize)

                mapcount = getFileMapCount('slab.lmdb/data.mdb')
                self.eq(1, mapcount)

    def test_slab_math(self):
        self.eq(s_lmdbslab._mapsizeround(100), 128)
        self.eq(s_lmdbslab._mapsizeround(s_const.mebibyte), s_const.mebibyte)
        self.eq(s_lmdbslab._mapsizeround(s_const.mebibyte + 1), 2 * s_const.mebibyte)
        self.eq(s_lmdbslab._mapsizeround(65 * s_const.gibibyte), 100 * s_const.gibibyte)
        self.eq(s_lmdbslab._mapsizeround(472 * s_const.gibibyte), 500 * s_const.gibibyte)
        self.eq(s_lmdbslab._mapsizeround(1000 * s_const.gibibyte), 1000 * s_const.gibibyte)

    async def test_slab_infinite_loop(self):
        '''
        Trigger a map full when replaying the log from a prior map full.
        '''
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            byts = b'\x00' * 256

            count = 0
            async with await s_lmdbslab.Slab.anit(path, map_size=32000, growsize=5000) as slab:
                foo = slab.initdb('foo')
                await slab.put(b'abcd', s_common.guid(count).encode('utf8') + byts, db=foo)
                await asyncio.sleep(1.1)
                count += 1
                await slab.put(b'abcd', s_common.guid(count).encode('utf8') + byts, db=foo)

            # If we got here we're good
            self.true(True)

    async def test_slab_mapfull_runsyncloop(self):
        '''
        forcecommit in runSyncLoop can very occasionally trigger a mapfull
        '''
        with patch('synapse.lib.lmdbslab.Slab.DEFAULT_MAPSIZE', s_const.mebibyte), \
                patch('synapse.lib.lmdbslab.Slab.DEFAULT_GROWSIZE', 128 * s_const.kibibyte):
            batchsize = 4000
            numbatches = 2
            async with self.getTestCore() as core:
                before_mapsize = core.view.layers[0].layrslab.mapsize
                for i in range(numbatches):
                    q = 'for $i in $vals { [test:int=$i :loc=us] } | spin'
                    await core.nodes(q, opts={'vars': {'vals': list(range(batchsize))}})
                    await asyncio.sleep(1.1)

                # Verify that it hit
                self.gt(core.view.layers[0].layrslab.mapsize, before_mapsize)

    async def test_slab_mapfull_drop(self):
        '''
        Test a mapfull in the middle of a dropdb
        '''
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            data = [i.to_bytes(4, 'little') for i in range(400)]

            async with await s_lmdbslab.Slab.anit(path, map_size=32000, growsize=5000) as slab:
                slab.initdb('foo')
                kvpairs = [(x, x) for x in data]
                await slab.putmulti(kvpairs)

                # the commit grows the map just enough to fit, leaving it at its edge
                await slab.sync()
                before_mapsize = slab.mapsize

                fulls = []
                realfull = slab._handle_mapfull

                def countfull():
                    fulls.append(True)
                    return realfull()

                slab._handle_mapfull = countfull

                slab.dropdb('foo')
                self.false(slab.dbexists('foo'))
                self.gt(len(fulls), 0)
                self.gt(slab.mapsize, before_mapsize)

    @staticmethod
    def make_slab(path):
        '''
        Multiprocessing target for expanding an existing slab
        '''
        async def workloop():
            s_glob.iAmLoop()
            data = [i.to_bytes(4, 'little') for i in range(400)]
            async with await s_lmdbslab.Slab.anit(path, map_size=32000, growsize=5000) as slab:
                slab.initdb('foo')
                kvpairs = [(x, x) for x in data]
                await slab.putmulti(kvpairs)
                slab.forcecommit()

        asyncio.run(workloop())

    async def test_slab_mapfull_initdb(self):
        '''
        Test a mapfull in the middle of an initdb
        '''
        mpctx = multiprocessing.get_context('spawn')
        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path, map_size=32000) as slab:
                pass
            async with await s_lmdbslab.Slab.anit(path, map_size=32000, readonly=True) as slab:

                proc = mpctx.Process(target=self.make_slab, args=(path,))
                proc.start()
                proc.join(20)
                self.nn(proc.exitcode)
                slab.initdb('foo')
                self.true(True)

    async def test_slab_readonly_reads(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path) as slab:
                testdb = slab.initdb('test')
                dupsdb = slab.initdb('dups', dupsort=True)
                await slab.put(b'foo', b'bar', db=testdb)
                await slab.put(b'hehe', b'haha', db=dupsdb)
                await slab.put(b'hehe', b'lolz', db=dupsdb)

            async with await s_lmdbslab.Slab.anit(path, readonly=True) as slab:
                testdb = slab.initdb('test')
                dupsdb = slab.initdb('dups', dupsort=True)

                self.true(slab.has(b'foo', db=testdb))
                self.false(slab.has(b'nope', db=testdb))

                self.true(slab.hasdup(b'hehe', b'haha', db=dupsdb))
                self.false(slab.hasdup(b'hehe', b'nope', db=dupsdb))

                self.eq(2, slab.count(b'hehe', db=dupsdb))
                self.eq(1, slab.count(b'foo', db=testdb))
                self.eq(0, slab.count(b'nope', db=testdb))

                self.true(slab.prefexists(b'fo', db=testdb))
                self.false(slab.prefexists(b'zz', db=testdb))

                self.true(slab.rangeexists(b'a', b'z', db=testdb))
                self.false(slab.rangeexists(b'x', b'z', db=testdb))

    async def test_lmdbslab_refresh_read_xact(self):
        '''
        A readonly slab's read transaction can be re-seated onto the writer's
        latest committed snapshot (_refreshReadXact), so a reader pinning the
        txn (e.g. an in-flight scan) observes commits made after it acquired.
        The refresh is a no-op on a writer slab (nothing to re-seat).
        '''
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'reader.lmdb')

            # a writer creates the slab + db so the readonly opener can attach
            async with await s_lmdbslab.Slab.anit(path, map_size=1000000) as slab:
                slab.initdb('foo')
                slab.forcecommit()

            # a writer slab is not readonly: refresh is a no-op
            async with await s_lmdbslab.Slab.anit(path, map_size=1000000) as wslab:
                pre = wslab.xact
                wslab._refreshReadXact()
                self.eq(pre, wslab.xact)

            async with await s_lmdbslab.Slab.anit(path, map_size=1000000, readonly=True) as slab:
                slab.initdb('foo')

                # pin a read txn (as an in-flight scan would) then refresh: the
                # transaction is re-opened onto a fresh committed snapshot
                slab._acqXactForReading()
                try:
                    self.nn(slab.xact)
                    oldxact = slab.xact
                    slab._refreshReadXact()
                    self.nn(slab.xact)
                    self.ne(oldxact, slab.xact)
                finally:
                    slab._relXactForReading()

    async def test_lmdbslab_readonly_kv_tripwire(self):
        '''
        The KV-wrapper helpers (HotKeyVal / HotCount / LruHotCount / SafeKeyVal)
        are readable read-through on a readonly slab but raise IsReadOnly on any
        durable write rather than silently no-op'ing it, and never write on cache
        eviction, sync, or fini. SlabDict and MultiQueue expose their own readonly
        paths.
        '''
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'kvtrip.lmdb')

            async with await s_lmdbslab.Slab.anit(path, map_size=1000000) as slab:
                async with await s_lmdbslab.HotKeyVal.anit(slab, 'kv') as kv:
                    kv.set('foo', {'val': 42})

                hotc = await slab.getHotCount('counts')
                hotc.set('a', 5)

                # a small LRU written past capacity so eviction commits each value
                async with await s_lmdbslab.LruHotCount.anit(slab, 'lru', size=3, commitsize=1) as lru:
                    for valu in range(6):
                        lru.set(str(valu).encode(), valu)

                skv = slab.getSafeKeyVal('skv')
                skv.set('c', 'hehe')

                # a SlabDict and a MultiQueue to exercise their readonly paths
                sd = s_lmdbslab.SlabDict(slab, db=slab.initdb('sd'))
                sd.set('foo', 10)
                sd.set('bar', 'baz')

                mque = await slab.getMultiQueue('q')
                await mque.add('hehe', {})
                await mque.put('hehe', 'item0')

                slab.forcecommit()

            async with await s_lmdbslab.Slab.anit(path, map_size=1000000, readonly=True) as slab:

                # HotKeyVal: reads read-through, writes trip, and sync()/fini
                # never attempt a durable write
                kv = await s_lmdbslab.HotKeyVal.anit(slab, 'kv')
                self.eq({'val': 42}, kv.get('foo'))
                self.raises(s_exc.IsReadOnly, kv.set, 'foo', 1)
                kv.sync()  # no-op on a readonly slab (does not raise)
                await kv.fini()

                hotc = await slab.getHotCount('counts')
                lru = await s_lmdbslab.LruHotCount.anit(slab, 'lru', size=3, commitsize=1)
                skv = slab.getSafeKeyVal('skv')

                # reads return the committed values read-through
                self.eq(5, hotc.get('a'))
                self.eq('hehe', skv.get('c'))

                # every durable write trips IsReadOnly (no silent no-op)
                self.raises(s_exc.IsReadOnly, hotc.set, 'a', 9)
                self.raises(s_exc.IsReadOnly, hotc.inc, 'a')
                self.raises(s_exc.IsReadOnly, lru.set, b'0', 9)
                self.raises(s_exc.IsReadOnly, lru.inc, b'0')
                self.raises(s_exc.IsReadOnly, skv.set, 'c', 'newp')
                self.raises(s_exc.IsReadOnly, skv.pop, 'c')
                self.raises(s_exc.IsReadOnly, skv.delete, 'c')

                # reads that overflow the LRU must not attempt a write on eviction
                for valu in range(6):
                    self.eq(valu, lru.get(str(valu).encode()))
                await lru.fini()

                # a SlabDict on a readonly slab reads through to the committed
                # slab rather than a cache populated once at construction
                sd = s_lmdbslab.SlabDict(slab, db=slab.initdb('sd'))
                self.eq(('bar', 'foo'), tuple(sorted(sd.keys())))
                self.eq({'foo': 10, 'bar': 'baz'}, dict(sd.items()))
                self.eq(10, sd.get('foo'))
                self.none(sd.get('nope'))
                self.eq('def', sd.get('nope', 'def'))

                # MultiQueue.puts is a durable write and trips IsReadOnly like the
                # rest. The readonly-safe path is wake(): it makes no durable write,
                # returns the current offset, and wakes any local gets(wait=True)
                # waiter (which re-scans the slab).
                mque = await slab.getMultiQueue('q')

                with self.raises(s_exc.IsReadOnly):
                    await mque.puts('hehe', ('x',))

                # no local waiter registered: wake() just returns the current offset
                self.eq(mque.offset('hehe'), mque.wake('hehe'))

                # a registered waiter (a blocked local getter) is woken
                evnt = mque.waiters['hehe']
                self.false(evnt.is_set())
                self.eq(mque.offset('hehe'), mque.wake('hehe'))
                self.true(evnt.is_set())

                # wake() on a queue that does not exist raises NoSuchName
                with self.raises(s_exc.NoSuchName):
                    mque.wake('nope')

    async def test_lmdb_multiqueue(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path) as slab:

                mque = await slab.getMultiQueue('test')

                self.false(mque.exists('woot'))

                with self.raises(s_exc.NoSuchName):
                    await mque.rem('woot')

                with self.raises(s_exc.NoSuchName):
                    await mque.get('woot', 0)

                with self.raises(s_exc.NoSuchName):
                    await mque.put('woot', 'lulz')

                with self.raises(s_exc.NoSuchName):
                    mque.status('woot')

                with self.raises(s_exc.NoSuchName):
                    await mque.cull('woot', -1)

                with self.raises(s_exc.NoSuchName):
                    await mque.dele('woot', 1, 1)

                with self.raises(s_exc.NoSuchName):
                    await mque.sets('woot', 1, ('lols',))

                qdef = {'name': 'woot', 'creator': s_common.guid(), 'some': 'info'}
                await mque.add('woot', qdef)
                with self.raises(s_exc.DupName):
                    await mque.add('woot', qdef)

                self.true(mque.exists('woot'))

                self.eq(0, await mque.put('woot', 'hehe'))
                self.eq(1, await mque.put('woot', 'haha'))
                self.eq(2, await mque.put('woot', 'hoho'))

                self.eq(3, mque.size('woot'))

                self.eq(3, await mque.put('woot', 'lol', reqid='foo'))
                self.eq(4, await mque.put('woot', 'lol', reqid='foo'))
                self.eq(4, await mque.put('woot', 'lol', reqid='foo'))

                self.eq(4, await mque.puts('woot', ('lol2', 'lol3'), reqid='foo2'))
                self.eq(6, await mque.puts('woot', ('lol2', 'lol3'), reqid='foo2'))
                self.eq(6, await mque.puts('woot', ('lol2', 'lol3'), reqid='foo2'))

                # the dedupe marker is committed with the items it guards - the slab
                # flushes it into the transaction ahead of the commit - so a replay after
                # that commit cannot re-append them.
                self.none(mque.lastreqid.getFresh('woot'))
                slab.forcecommit()
                self.eq('foo2', mque.lastreqid.getFresh('woot'))

                self.eq((0, 'hehe'), await mque.get('woot', 0))
                self.eq((1, 'haha'), await mque.get('woot', 1))
                self.eq((1, 'haha'), await mque.get('woot', 0))

                self.eq((-1, None), await mque.get('woot', 1000, cull=False))

                self.eq(5, mque.size('woot'))

                status = mque.list()
                self.len(1, status)
                self.eq(status[0], {'name': 'woot',
                                    'creator': qdef['creator'],
                                    'some': 'info',
                                    })
                self.eq(5, mque.size('woot'))
                self.eq(6, mque.offset('woot'))

                await mque.cull('woot', -1)
                self.eq(mque.status('woot'), status[0])

            async with await s_lmdbslab.Slab.anit(path) as slab:

                mque = await slab.getMultiQueue('test')

                self.eq(5, mque.size('woot'))
                self.eq(6, mque.offset('woot'))

                self.eq(((1, 'haha'), ), [x async for x in mque.gets('woot', 0, size=1)])

                correct = ((1, 'haha'), (2, 'hoho'), (3, 'lol'), (4, 'lol2'), (5, 'lol3'))
                self.eq(correct, [x async for x in mque.gets('woot', 0)])

                data = []
                evnt = asyncio.Event()

                async def getswait():
                    async for item in mque.gets('woot', 0, wait=True):

                        if item[1] is None:
                            break

                        data.append(item)

                        if item[1] == 'hoho':
                            evnt.set()

                task = slab.schedCoro(getswait())

                await asyncio.wait_for(evnt.wait(), 5)

                self.eq(data, correct)

                await mque.put('woot', 'lulz')
                await mque.put('woot', None)

                await asyncio.wait_for(task, 2)

                self.eq(data, (*correct, (6, 'lulz')))

                self.true(mque.exists('woot'))

                self.eq((2, 'hoho'), await mque.get('woot', 2))

                await mque.put('woot', 'huhu')

                await mque.rem('woot')

                self.false(mque.exists('woot'))

                await mque.add('woot', {'some': 'info'})
                self.eq(0, await mque.put('woot', 'hehe'))
                self.eq(1, await mque.put('woot', 'haha'))
                self.eq(2, await mque.put('woot', 'hoho'))

                self.eq(3, mque.size('woot'))
                self.eq(3, mque.offset('woot'))

                # Replace one item in the queue
                await mque.sets('woot', 1, ('lol',))
                self.eq(3, mque.size('woot'))
                self.eq(3, mque.offset('woot'))

                correct = ((0, 'hehe'), (1, 'lol'), (2, 'hoho'))
                self.eq(correct, [x async for x in mque.gets('woot', 0)])

                # Replace multiple items in the queue
                await mque.sets('woot', 1, ('lol2', 'lol3'))
                self.eq(3, mque.size('woot'))
                self.eq(3, mque.offset('woot'))

                correct = ((0, 'hehe'), (1, 'lol2'), (2, 'lol3'))
                self.eq(correct, [x async for x in mque.gets('woot', 0)])

                # Replace items going past the end of the current queue
                await mque.sets('woot', 2, ('lol4', 'lol5', 'lol6'))
                self.eq(5, mque.size('woot'))
                self.eq(5, mque.offset('woot'))

                correct = ((0, 'hehe'), (1, 'lol2'), (2, 'lol4'), (3, 'lol5'), (4, 'lol6'))
                self.eq(correct, [x async for x in mque.gets('woot', 0)])

                # Delete from the middle of the queue
                await mque.dele('woot', 1, 3)
                self.eq(2, mque.size('woot'))
                self.eq(5, mque.offset('woot'))

                correct = ((0, 'hehe'), (4, 'lol6'))
                self.eq(correct, [x async for x in mque.gets('woot', 0)])

                # Add items in the gap we created
                await mque.sets('woot', 2, ('lol7', 'lol8'))
                self.eq(4, mque.size('woot'))
                self.eq(5, mque.offset('woot'))

                correct = ((0, 'hehe'), (2, 'lol7'), (3, 'lol8'), (4, 'lol6'))
                self.eq(correct, [x async for x in mque.gets('woot', 0)])

                # Delete a partially empty range
                await mque.dele('woot', 3, 10)
                self.eq(2, mque.size('woot'))
                self.eq(5, mque.offset('woot'))

                correct = ((0, 'hehe'), (2, 'lol7'))
                self.eq(correct, [x async for x in mque.gets('woot', 0)])

                # Delete a completely empty range
                await mque.dele('woot', 100, 150)
                self.eq(2, mque.size('woot'))
                self.eq(5, mque.offset('woot'))

                correct = ((0, 'hehe'), (2, 'lol7'))
                self.eq(correct, [x async for x in mque.gets('woot', 0)])

                # Set items past the end of the current queue
                await mque.sets('woot', 200, ('lol9', 'lol0'))
                self.eq(4, mque.size('woot'))
                self.eq(202, mque.offset('woot'))

                correct = ((0, 'hehe'), (2, 'lol7'), (200, 'lol9'), (201, 'lol0'))
                self.eq(correct, [x async for x in mque.gets('woot', 0)])

                # Adding items past the current end of queue should wake waiters
                data = []

                async def getswait():
                    async for item in mque.gets('woot', 0, wait=True):

                        data.append(item)

                        if item[1] == 'lol0':
                            break

                task = slab.schedCoro(getswait())

                await mque.sets('woot', 201, ('lol9', 'lol0'))
                await asyncio.wait_for(task, 2)

                self.eq(5, mque.size('woot'))
                self.eq(203, mque.offset('woot'))

                correct = ((0, 'hehe'), (2, 'lol7'), (200, 'lol9'), (201, 'lol9'), (202, 'lol0'))
                self.eq(data, correct)

                # Invalid offsets that won't do anything
                await mque.dele('woot', -1, 20)
                await mque.dele('woot', -5, -1)
                await mque.dele('woot', 5, 1)
                await mque.dele('woot', 5, -1)
                await mque.sets('woot', -1, ('lolz', 'lol'))

                self.eq(5, mque.size('woot'))
                self.eq(203, mque.offset('woot'))

                correct = ((0, 'hehe'), (2, 'lol7'), (200, 'lol9'), (201, 'lol9'), (202, 'lol0'))
                self.eq(correct, [x async for x in mque.gets('woot', 0)])

    async def test_slababrv(self):
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path) as slab:
                abrv = s_lmdbslab.SlabAbrv(slab, 'test')

                valu = abrv.setBytsToAbrv('hehe'.encode())
                self.eq(valu, b'\x00\x00\x00\x00\x00\x00\x00\x00')
                valu = abrv.setBytsToAbrv('haha'.encode())
                self.eq(valu, b'\x00\x00\x00\x00\x00\x00\x00\x01')

                name = abrv.abrvToByts(b'\x00\x00\x00\x00\x00\x00\x00\x01')
                self.eq(name, b'haha')

                self.raises(s_exc.NoSuchAbrv, abrv.abrvToByts, b'\x00\x00\x00\x00\x00\x00\x00\x02')

            # And persistence
            async with await s_lmdbslab.Slab.anit(path) as slab:
                abrv = s_lmdbslab.SlabAbrv(slab, 'test')
                # recall first
                name = abrv.abrvToByts(b'\x00\x00\x00\x00\x00\x00\x00\x00')
                self.eq(name, b'hehe')

                name = abrv.abrvToByts(b'\x00\x00\x00\x00\x00\x00\x00\x01')
                self.eq(name, b'haha')
                # Remaking them makes the values we already had
                valu = abrv.nameToAbrv('hehe')
                self.eq(valu, b'\x00\x00\x00\x00\x00\x00\x00\x00')

                valu = abrv.nameToAbrv('haha')
                self.eq(valu, b'\x00\x00\x00\x00\x00\x00\x00\x01')

                self.eq('haha', abrv.abrvToName(b'\x00\x00\x00\x00\x00\x00\x00\x01'))

                # And we still have no valu for 02
                self.raises(s_exc.NoSuchAbrv, abrv.abrvToByts, b'\x00\x00\x00\x00\x00\x00\x00\x02')

                # And we don't overwrite existing values on restart
                valu = abrv.setBytsToAbrv('hoho'.encode())
                self.eq(valu, b'\x00\x00\x00\x00\x00\x00\x00\x02')

                valu = abrv.nameToAbrv('haha')
                self.eq(valu, b'\x00\x00\x00\x00\x00\x00\x00\x01')

                long1 = b'\x00' * 1024

                valu = abrv.setBytsToAbrv(long1)
                self.eq(valu, b'\x00\x00\x00\x00\x00\x00\x00\x03')

                valu = abrv.bytsToAbrv(long1)
                self.eq(valu, b'\x00\x00\x00\x00\x00\x00\x00\x03')

                self.eq(long1, abrv.abrvToByts(b'\x00\x00\x00\x00\x00\x00\x00\x03'))

                # Fake a hash collision
                long2 = b'\x00' * 1023 + b'\x01'
                long3 = b'\x00' * 1023 + b'\x02'

                def badhash(valu):
                    return b'\x00' * 8

                with patch('xxhash.xxh64_digest', badhash):
                    valu = abrv.setBytsToAbrv(long2)
                    self.eq(valu, b'\x00\x00\x00\x00\x00\x00\x00\x04')

                    valu = abrv.setBytsToAbrv(long3)
                    self.eq(valu, b'\x00\x00\x00\x00\x00\x00\x00\x05')

                    self.eq(2, abrv.slab.count(b'\x00' * 256, db=abrv.name2abrv))

                    allitems = [
                        (long2, b'\x00\x00\x00\x00\x00\x00\x00\x04'),
                        (long3, b'\x00\x00\x00\x00\x00\x00\x00\x05'),
                        (long1, b'\x00\x00\x00\x00\x00\x00\x00\x03'),
                        (b'haha', b'\x00\x00\x00\x00\x00\x00\x00\x01'),
                        (b'hehe', b'\x00\x00\x00\x00\x00\x00\x00\x00'),
                        (b'hoho', b'\x00\x00\x00\x00\x00\x00\x00\x02'),
                    ]
                    self.eq(allitems, list(abrv.items()))

                    self.eq(allitems[:3], list(abrv.iterByPref(b'\x00' * 248)))

    async def test_lmdbslab_hotkeyval(self):
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path, map_size=1000000) as slab, \
                    await s_lmdbslab.HotKeyVal.anit(slab, 'counts') as ctr:
                self.eq(None, ctr.get('foo'))
                self.eq({}, ctr.pack())
                ctr.set('foo', 1)
                ctr.set('bar', {'val': 42})
                self.eq({'foo': 1, 'bar': {'val': 42}}, ctr.pack())
                ctr.set('baz', 42)
                ctr.delete('baz')
                self.eq(None, ctr.get('baz'))

            async with await s_lmdbslab.Slab.anit(path, map_size=1000000) as slab, \
                    await s_lmdbslab.HotKeyVal.anit(slab, 'counts') as ctr:
                self.eq({'foo': 1, 'bar': {'val': 42}}, ctr.pack())
                self.eq({'val': 42}, ctr.get('bar'))

    async def test_lmdbslab_hotcount(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path, map_size=1000000) as slab, \
                    await s_lmdbslab.HotCount.anit(slab, 'counts') as ctr:
                self.eq(0, ctr.get('foo'))
                self.eq({}, ctr.pack())
                ctr.inc('foo')
                self.eq({'foo': 1}, ctr.pack())
                self.eq(1, ctr.get('foo'))
                ctr.set('bar', 42)
                self.eq({'foo': 1, 'bar': 42}, ctr.pack())
                ctr.sync()
                self.eq({'foo': 1, 'bar': 42}, ctr.pack())

                ctr.inc('foo')
                ctr.inc('foo')
                ctr.set('bar', 37)
                ctr.set('bar', -42)
                ctr.sync()

                cache = []
                for lkey, lval in slab.scanByFull(db='counts'):
                    cache.append((lkey, s_common.int64un(lval)))

                self.len(1, [k for k, v in cache if k == b'foo'])
                self.len(1, [k for k, v in cache if k == b'bar'])

    async def test_lmdbslab_lruhotcount(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path) as slab:
                async with await s_lmdbslab.LruHotCount.anit(slab, 'counts', size=5, commitsize=2) as ctr:

                    self.len(0, ctr.cache)
                    for valu in range(5):
                        ctr.set(str(valu).encode(), 3)

                    self.len(5, ctr.cache)
                    self.eq(3, ctr.get('2'.encode()))
                    self.len(5, ctr.cache)

                    self.eq(5, ctr.set('5'.encode(), 5))
                    self.len(4, ctr.cache)
                    self.eq([b'3', b'4', b'2', b'5'], list(ctr.cache.keys()))

                    self.eq(3, ctr.get('4'.encode()))
                    self.eq(0, ctr.get('6'.encode()))
                    self.eq(0, ctr.get('7'.encode()))
                    self.len(4, ctr.cache)
                    self.eq([b'5', b'4', b'6', b'7'], list(ctr.cache.keys()))

                    self.eq(3, ctr.get('2'.encode()))

    async def test_lmdbslab_doubleopen(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path) as slab:
                foo = slab.initdb('foo')
                await slab.put(b'\x00\x01', b'hehe', db=foo)

            # Can close and re-open fine
            async with await s_lmdbslab.Slab.anit(path) as slab:
                foo = slab.initdb('foo')
                self.eq(b'hehe', slab.get(b'\x00\x01', db=foo))

                # Can't re-open while already open
                with self.raises(s_exc.SlabAlreadyOpen):
                    await s_lmdbslab.Slab.anit(path)

    async def test_lmdbslab_copyslab(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            copypath = os.path.join(dirn, 'copy.lmdb')

            async with await s_lmdbslab.Slab.anit(path) as slab:
                foo = slab.initdb('foo')
                await slab.put(b'\x00\x01', b'hehe', db=foo)

                await slab.copyslab(copypath)

                self.true(pathlib.Path(copypath).with_suffix('.opts.yaml').exists())

                async with await s_lmdbslab.Slab.anit(copypath) as slabcopy:
                    foo = slabcopy.initdb('foo')
                    self.eq(b'hehe', slabcopy.get(b'\x00\x01', db=foo))

                with self.raises(s_exc.DataAlreadyExists):
                    await slab.copyslab(copypath)

    async def test_lmdbbackup_saveto_yields(self):

        with self.getTestDir() as dirn:

            srcpath = os.path.join(dirn, 'src.lmdb')
            dstpath = os.path.join(dirn, 'dst')

            async with await s_lmdbslab.Slab.anit(srcpath) as slab:
                foo = slab.initdb('foo')
                await slab.put(b'\x00', b'bar', db=foo)

            os.makedirs(dstpath)

            ran = threading.Event()
            copied = {}

            async def marker():
                ran.set()

            class Proxy:

                def __init__(self, lenv):
                    self.lenv = lenv

                def copy(self, *args, **kwargs):
                    copied['thrd'] = threading.get_ident()
                    copied['ran'] = ran.wait(timeout=10)
                    return self.lenv.copy(*args, **kwargs)

            loopthrd = threading.get_ident()

            async with await s_lmdbslab.LmdbBackup.anit(srcpath) as backup:

                with patch.object(backup, 'lenv', Proxy(backup.lenv)):
                    task = asyncio.get_running_loop().create_task(marker())
                    await backup.saveto(dstpath)
                    await task

            # the copy ran off the loop thread and the loop stayed free to run
            # marker() while the copy was waiting
            self.ne(loopthrd, copied['thrd'])
            self.true(copied['ran'])

            self.true(os.path.isfile(os.path.join(dstpath, 'data.mdb')))

    async def test_lmdbslab_statinfo(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path) as slab:

                foo = slab.initdb('foo')

                await slab.put(b'\x00\x01', b'hehe', db=foo)
                await slab.put(b'\x00\x02', b'haha', db=foo)
                await slab.sync()

                stats = slab.statinfo()

                commitstats = stats['commitstats']
                self.len(2, commitstats)
                self.eq(2, commitstats[-1][1])

    async def test_lmdbslab_iter_and_delete(self):
        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path, map_size=1000000) as slab:
                bar = slab.initdb('bar', dupsort=True)
                await slab.put(b'\x00\x01', b'hehe', dupdata=True, db=bar)
                await slab.put(b'\x00\x02', b'haha', dupdata=True, db=bar)
                scan = slab.scanByDups(b'\x00\x02', db=bar)
                self.eq((b'\x00\x02', b'haha'), next(scan))
                slab.delete(b'\x00\x01', b'hehe', db=bar)
                self.raises(StopIteration, next, scan)

    async def test_lmdbslab_hist(self):
        with self.getTestDir() as dirn:
            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path, map_size=1000000) as slab:
                now = s_common.now()
                hist = s_lmdbslab.Hist(slab, 'history')
                hist.add('foo')
                await asyncio.sleep(0.1)
                hist.add('bar')
                then = s_common.now()

                items = []
                for item in hist.carve(now, then):
                    items.append(item)
                self.len(2, items)
                self.eq([item[1] for item in items], ['foo', 'bar'])

                # Carve from an arbitrary point forward to the end
                tick = items[1][0]
                await asyncio.sleep(0.1)
                hist.add('baz')
                items = []
                for item in hist.carve(tick):
                    items.append(item)
                self.len(2, items)
                self.eq([item[1] for item in items], ['bar', 'baz'])

                # Add a item at given tick and carve it
                hist.add('timewarp', tick=now - 10)

                items = []
                for item in hist.carve(now - 15, then):
                    items.append(item)
                self.len(3, items)
                self.eq([item[1] for item in items], ['timewarp', 'foo', 'bar'])

                # boundary conditions

                # Minimum values
                hist.add('bot', tick=0)
                with self.raises(OverflowError):
                    hist.add('bot', tick=-1)

                # Maximum value we can store
                hist.add('eot', tick=(2 * 9223372036854775807) + 1)
                with self.raises(OverflowError):
                    hist.add('eot', tick=(2 * 9223372036854775807) + 2)

                # Tablescan
                items = []
                for item in hist.carve(0):
                    items.append(item[1])
                self.len(6, items)
                self.eq(items, ['bot', 'timewarp', 'foo', 'bar', 'baz', 'eot'])

    async def test_lmdbslab_count(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path) as slab:

                testdb = slab.initdb('test')
                dupsdb = slab.initdb('dups', dupsort=True)

                self.eq(0, slab.count(b'newp', db=testdb))
                self.eq(0, slab.count(b'newp', db=dupsdb))

                await slab.put(b'foo', b'bar', db=testdb)

                self.eq(1, slab.count(b'foo', db=testdb))

                await slab.put(b'foo', b'bar', db=dupsdb)
                await slab.put(b'foo', b'baz', db=dupsdb)
                await slab.put(b'foo', b'faz', db=dupsdb)

                self.eq(3, slab.count(b'foo', db=dupsdb))

    async def test_safekeyval(self):
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            async with await s_lmdbslab.Slab.anit(path) as slab:

                safekv = slab.getSafeKeyVal('test')

                subkv1 = safekv.getSubKeyVal('pref1')
                subkv2 = subkv1.getSubKeyVal('pref2')

                self.eq(subkv2.prefix, 'pref1pref2')

                subkv2.set('foo', 'bar')
                subkv2.set('baz', 'faz')

                self.eq(list(subkv2.keys()), ['baz', 'foo'])
                self.eq(list(safekv.keys()), ['pref1pref2baz', 'pref1pref2foo'])
                self.eq(list(safekv.values()), ['faz', 'bar'])

                await safekv.truncate()
                self.len(0, safekv.items())

                subkv2.set('wow', 'guys')

                newp = 'a' * 512

                with self.raises(s_exc.BadArg):
                    safekv.getSubKeyVal(newp)

                with self.raises(s_exc.BadArg):
                    safekv.get(newp)

                with self.raises(s_exc.BadArg):
                    safekv.set(newp, 'newp')

                with self.raises(s_exc.BadArg):
                    safekv.pop(newp)

                with self.raises(s_exc.BadArg):
                    safekv.delete(newp)

                with self.raises(s_exc.BadArg):
                    list(safekv.keys(pref=newp))

                with self.raises(s_exc.BadArg):
                    list(safekv.items(pref=newp))

                with self.raises(s_exc.BadArg):
                    list(safekv.values(pref=newp))

                with self.raises(s_exc.BadArg):
                    await safekv.truncate(pref=newp)

                with self.raises(s_exc.BadArg):
                    safekv.getSubKeyVal('')

                for badn in (None, 1):

                    with self.raises(s_exc.BadArg) as cm:
                        safekv.get(badn)
                    self.eq(cm.exception.get('name'), repr(badn))
                    self.isin(type(badn).__name__, cm.exception.get('mesg'))

                    with self.raises(s_exc.BadArg):
                        safekv.set(badn, 'newp')

                    with self.raises(s_exc.BadArg):
                        subkv2.get(badn)

                    with self.raises(s_exc.BadArg):
                        subkv2.set(badn, 'newp')

                    with self.raises(s_exc.BadArg):
                        list(safekv.keys(pref=badn))

                    with self.raises(s_exc.BadArg):
                        list(subkv2.items(pref=badn))

                with self.raises(s_exc.BadArg):
                    slab.getSafeKeyVal('newp', create=False)

            async with await s_lmdbslab.Slab.anit(path) as slab:
                safekv = slab.getSafeKeyVal('test', create=False)
                subkv1 = safekv.getSubKeyVal('pref1')
                subkv2 = subkv1.getSubKeyVal('pref2')
                self.eq(list(subkv2.keys()), ['wow'])

    async def test_lmdbslab_scan_grow(self):
        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')

            mapsize = s_const.kibibyte * 32
            async with await s_lmdbslab.Slab.anit(path, map_size=mapsize) as slab:

                self.eq(slab.mapsize, mapsize)

                def slabset(key, valu):
                    slab.replace(s_msgpack.en(key), s_msgpack.en(valu))

                def slabitems():
                    for lkey, lval in slab.scanByFull():
                        yield s_msgpack.un(lkey), s_msgpack.un(lval)

                slabset('one', [1, 2, 3])
                slabset('two', [2, 3, 4])

                seen = set()
                for key, valu in slabitems():
                    self.notin(key, seen)
                    seen.add(key)

                    valu += ('A' * mapsize,)
                    slabset(key, valu)

                self.gt(slab.mapsize, mapsize)

    async def test_lmdbslab_scankeysbyhierpref(self):

        with self.getTestDir() as dirn:

            path = os.path.join(dirn, 'test.lmdb')
            async with await s_lmdbslab.Slab.anit(path) as slab:

                testdb = slab.initdb('test')

                # Test invalid sepr values
                with self.raises(s_exc.BadArg):
                    await alist(slab.scanKeysByHierPref(b'foo', sepr=b'..', db=testdb))

                with self.raises(s_exc.BadArg):
                    await alist(slab.scanKeysByHierPref(b'foo', sepr=b'\xff', db=testdb))

                # Test invalid depth
                with self.raises(s_exc.BadArg):
                    await alist(slab.scanKeysByHierPref(b'foo', depth=-1, db=testdb))

                # Test empty db returns nothing
                self.eq([], await alist(slab.scanKeysByHierPref(b'foo', db=testdb)))

                # Populate with hierarchical tag-like keys
                await slab.put(b'foo', b'v1', db=testdb)
                await slab.put(b'foo.bar', b'v2', db=testdb)
                await slab.put(b'foo.bar.baz', b'v3', db=testdb)
                await slab.put(b'foo.bar.baz.faz', b'v4', db=testdb)
                await slab.put(b'foo.cat', b'v5', db=testdb)
                await slab.put(b'foo.cat.dog', b'v6', db=testdb)
                await slab.put(b'goo', b'v7', db=testdb)

                # depth=0: yield keys with zero additional separators after prefix
                vals = await alist(slab.scanKeysByHierPref(b'foo.', depth=0, db=testdb))
                self.eq(vals, [b'foo.bar', b'foo.cat'])

                # depth=1: allow one additional separator
                vals = await alist(slab.scanKeysByHierPref(b'foo.', depth=1, db=testdb))
                self.eq(vals, [b'foo.bar', b'foo.bar.baz', b'foo.cat', b'foo.cat.dog'])

                # depth=2: allows two more separators - returns everything
                vals = await alist(slab.scanKeysByHierPref(b'foo.', depth=2, db=testdb))
                self.eq(vals, [b'foo.bar', b'foo.bar.baz', b'foo.bar.baz.faz', b'foo.cat', b'foo.cat.dog'])

                # Prefix that doesn't match anything in range
                vals = await alist(slab.scanKeysByHierPref(b'zzz', db=testdb))
                self.eq(vals, [])

                # Prefix where set_range finds a key but prefix doesn't match
                vals = await alist(slab.scanKeysByHierPref(b'goo.', db=testdb))
                self.eq(vals, [])

                # Skip logic with deep hierarchies
                await slab.put(b'xx.a', b'v', db=testdb)
                await slab.put(b'xx.a.b.c', b'v', db=testdb)
                await slab.put(b'xx.a.b.d', b'v', db=testdb)
                await slab.put(b'xx.a.b.e', b'v', db=testdb)
                await slab.put(b'xx.z', b'v', db=testdb)

                vals = await alist(slab.scanKeysByHierPref(b'xx.', depth=0, db=testdb))
                self.eq(vals, [b'xx.a', b'xx.z'])

                # set_range after skip goes past end of db
                await slab.put(b'yy.a.b', b'v', db=testdb)
                await slab.put(b'yy.a.c', b'v', db=testdb)
                vals = await alist(slab.scanKeysByHierPref(b'yy.', depth=0, db=testdb))
                self.eq(vals, [])

                # After skip, next key has a different prefix
                await slab.put(b'mm.a.b', b'v', db=testdb)
                await slab.put(b'nn.x', b'v', db=testdb)
                vals = await alist(slab.scanKeysByHierPref(b'mm.', depth=0, db=testdb))
                self.eq(vals, [])

                # Custom separator
                await slab.put(b'aa:bb', b'v', db=testdb)
                await slab.put(b'aa:bb:cc', b'v', db=testdb)
                await slab.put(b'aa:dd', b'v', db=testdb)
                vals = await alist(slab.scanKeysByHierPref(b'aa:', sepr=b':', depth=0, db=testdb))
                self.eq(vals, [b'aa:bb', b'aa:dd'])

                # Skip lands on another too-deep key (no shallow keys exist)
                await slab.put(b'pp.a.b', b'v', db=testdb)
                await slab.put(b'pp.c.d', b'v', db=testdb)
                await slab.put(b'pp.e', b'v', db=testdb)
                vals = await alist(slab.scanKeysByHierPref(b'pp.', depth=0, db=testdb))
                self.eq(vals, [b'pp.e'])

                # nodup on a dupsort db
                dupsdb = slab.initdb('dups', dupsort=True)
                await slab.put(b'tt.a', b'v1', db=dupsdb)
                await slab.put(b'tt.a', b'v2', db=dupsdb)
                await slab.put(b'tt.a.b', b'v1', db=dupsdb)
                await slab.put(b'tt.c', b'v1', db=dupsdb)
                vals = await alist(slab.scanKeysByHierPref(b'tt.', depth=0, db=dupsdb, nodup=True))
                self.eq(vals, [b'tt.a', b'tt.c'])

                # A slab commit during the inner await would bump the scan and close scan.curs,
                # ensure the next scan.set_range refreshes the cursor before calling set_range.
                orig = asyncio.sleep

                async def bumping_sleep(delay):
                    for sc in list(slab.scans):
                        sc.bump()
                    await orig(delay)

                with patch('synapse.lib.lmdbslab.asyncio.sleep', new=bumping_sleep):
                    vals = await alist(slab.scanKeysByHierPref(b'pp.', depth=0, db=testdb))

                self.eq(vals, [b'pp.e'])

                # If the slab is fini'd while the inner seek loop is sleeping,
                # the bumped scan must raise IsFini rather than touching the
                # closed transaction.
                async def bumping_fini_sleep(delay):
                    for sc in list(slab.scans):
                        sc.bump()
                    slab.isfini = True
                    await orig(delay)

                with patch('synapse.lib.lmdbslab.asyncio.sleep', new=bumping_fini_sleep):
                    with self.raises(s_exc.IsFini):
                        await alist(slab.scanKeysByHierPref(b'pp.', depth=0, db=testdb))

                slab.isfini = False

    async def test_math(self):
        self.eq(16, s_lmdbslab._florpo2(16))
        self.eq(16, s_lmdbslab._florpo2(17))
        self.eq(16, s_lmdbslab._florpo2(31))

        self.eq(16, s_lmdbslab._ceilpo2(16))
        self.eq(16, s_lmdbslab._ceilpo2(15))
        self.eq(16, s_lmdbslab._ceilpo2(9))

        self.eq(4, s_lmdbslab._roundup(4, 2))
        self.eq(4, s_lmdbslab._roundup(3, 2))

def _writeproc(path):

    async def lotsofwrites(path):
        byts = b'\x00' * 256
        os.remove(pathlib.Path(path).with_suffix('.opts.yaml'))
        async with await s_lmdbslab.Slab.anit(path, map_size=100000) as slab:
            foo = slab.initdb('foo', dupsort=True)
            mapsize = slab.mapsize
            count = 0
            while mapsize == slab.mapsize:
                count += 1
                await slab.put(b'abcd', s_common.guid(count).encode('utf8') + byts, dupdata=True, db=foo)
    asyncio.run(lotsofwrites(path))
