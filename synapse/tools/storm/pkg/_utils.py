'''
Shared helpers private to the synapse.tools.storm.pkg tools.
'''
import regex

import synapse.exc as s_exc
import synapse.common as s_common

import synapse.lib.const as s_const

# the layout of a saved package bundle
PKGDEF_NAME = 'pkgdef.json'
FILES_PREFIX = 'files/'

sha256re = regex.compile('[0-9a-f]{64}')

def reqPkgFilePath(path):
    '''
    Require a package file path which stays within the directory it is relative to.

    Args:
        path (str): A package file path, using / separators.

    Returns:
        str: The path.

    Raises:
        synapse.exc.BadArg: If the path is absolute, or has an empty, . or .. part,
                            or contains a backslash or NUL.
    '''
    if '\\' in path or '\x00' in path:
        raise s_exc.BadArg(mesg=f'Invalid package file path: {path!r}', path=path)

    # a leading / yields an empty first part
    for part in path.split('/'):
        if part in ('', '.', '..'):
            raise s_exc.BadArg(mesg=f'Invalid package file path: {path!r}', path=path)

    return path

def reqPkgFiles(pkgdef):
    '''
    Get the files a package definition declares, requiring a valid path and SHA256 for each.

    Args:
        pkgdef (dict): A Storm package definition.

    Returns:
        dict: Maps each file's package relative path to its SHA256.

    Raises:
        synapse.exc.BadArg: If a file path is not valid ( see reqPkgFilePath ).
        synapse.exc.BadPkgDef: If the files section, or a file's SHA256, is malformed.
    '''
    files = pkgdef.get('files')
    if files is None:
        return {}

    if not isinstance(files, dict):
        raise s_exc.BadPkgDef(mesg='The package files section must be a dictionary.')

    retn = {}
    for (path, filedef) in files.items():

        reqPkgFilePath(path)

        sha256 = None
        if isinstance(filedef, dict):
            sha256 = filedef.get('sha256')

        if not isinstance(sha256, str) or sha256re.fullmatch(sha256) is None:
            mesg = f'Package file {path} does not declare a valid SHA256.'
            raise s_exc.BadPkgDef(mesg=mesg, path=path)

        retn[path] = sha256

    return retn

async def uploadPkgFile(outp, core, name, sha256, opener):
    '''
    Upload a Storm Package file into a Cortex Axon, unless the Axon already has it.

    Args:
        outp (s_output.OutPut): The output object.
        core: A Cortex telepath proxy, or an s_http.HttpCortex client.
        name (str): The name of the file shown in messages.
        sha256 (str): The SHA256 the package declares for the file.
        opener: A callable which takes no arguments and returns a readable binary file
                object, usable as a context manager, with the file contents. It is only
                called if the file is uploaded.

    Raises:
        synapse.exc.BadPkgDef: If the uploaded contents do not match the SHA256.
    '''
    # the files are content addressed, so an existing upload needs no repeat
    if await core.callStorm('return($lib.axon.has($sha256))', opts={'vars': {'sha256': sha256}}):
        outp.printf(f'Skipping existing file: {name} ({sha256})')
        return

    outp.printf(f'Uploading file: {name} ({sha256})')

    async with await core.getAxonUpload() as upfd:

        with opener() as fd:
            while (byts := fd.read(s_const.mebibyte)):
                await upfd.write(byts)

        size, gotbyts = await upfd.save()

    # the package would reference a file the Axon does not have
    if (gotsha256 := s_common.ehex(gotbyts)) != sha256:
        mesg = f'Package file {name} uploaded as {gotsha256}, expected {sha256}.'
        raise s_exc.BadPkgDef(mesg=mesg, sha256=sha256, gotsha256=gotsha256)
