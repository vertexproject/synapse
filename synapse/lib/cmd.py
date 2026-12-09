import sys
import asyncio
import argparse
import contextlib

import synapse.exc as s_exc

import synapse.lib.coro as s_coro
import synapse.lib.output as s_output
import synapse.lib.logging as s_logging

class Parser(argparse.ArgumentParser):
    '''
    argparse.ArgumentParser helper class.

    - exit() is overriden to raise a SynErr ( ParserExit )
    - _print_message prints to an outp object
    - description formatter uses argparse.RawDescriptionHelpFormatter
    '''
    def __init__(self, prog=None, outp=s_output.stdout, **kwargs):
        self.outp = outp
        self.exited = False

        argparse.ArgumentParser.__init__(self,
                                         prog=prog,
                                         formatter_class=argparse.RawDescriptionHelpFormatter,
                                         **kwargs)

    def exit(self, status=0, message=None):
        '''
        Argparse expects exit() to be a terminal function and not return.
        As such, this function must raise an exception instead.
        '''
        self.exited = True
        self.status = status

        if message is not None:
            self.outp.printf(message)

        raise s_exc.ParserExit(mesg=message, exitcode=status)

    def _print_message(self, text, fd=None):
        '''
        Note:  this overrides an existing method in ArgumentParser
        '''
        self.outp.printf(text)

@contextlib.contextmanager
def wrapSynErr():
    '''
    Raise an exception other than a SynErr from the block as a SynErr, named by its type and text.

    Notes:
        A SynErr, or a BaseException which is not an Exception ( such as asyncio.CancelledError ),
        is raised as is.

    Raises:
        synapse.exc.SynErr: If the block raised an Exception other than a SynErr.
    '''
    try:
        yield

    except s_exc.SynErr:
        raise

    except Exception as e:

        mesg = type(e).__name__
        if (text := str(e)):
            mesg = f'{mesg}: {text}'

        raise s_exc.SynErr(mesg=mesg) from e

async def wrapmain(func, logconf=None): # pragma: no cover

    if logconf is None:
        logconf = {'level': 'DEBUG'}

    s_logging.setup(**logconf)

    try:
        return await func(sys.argv[1:])

    except s_exc.ParserExit as e:
        return e.get('exitcode', 1)

    except Exception as e:
        print(f'ERROR: {s_exc.reprexc(e)}')
        return 1

    finally:
        await s_logging.shutdown()
        await s_coro.await_bg_tasks(timeout=10)

def exitmain(func, logconf=None): # pragma: no cover
    sys.exit(asyncio.run(wrapmain(func, logconf=logconf)))
