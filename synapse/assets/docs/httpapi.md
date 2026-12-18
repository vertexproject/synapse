<a id="http-api"></a>


# Synapse HTTP/REST API

Many components within the Synapse ecosystem provide HTTP/REST APIs to provide a portable interface. Some of these APIs are RESTful, while other (streaming data) APIs are technically not.

<a id="http-api-conventions"></a>


## HTTP/REST API Conventions

All Synapse RESTful APIs use HTTP GET/POST methods to retrieve and modify data. All POST requests expect a JSON body. Each RESTful API call will return a result wrapper dictionary with one of two conventions.

For a successful API call:

```json
{"status": "ok", "result": "some api result here"}
```

or for an unsuccessful API call:

```text
{"status": "err": "code": "ErrCodeString", "mesg": "A human friendly message."}
```

Streaming HTTP API endpoints, such as the interface provided to retrieve nodes from a Synapse Cortex, provide newline delimited JSON results with the content type `application/jsonl`.

The client example code in these docs is given with the Python "aiohttp" and "requests" modules. They should be enough to understand the basic operation of the APIs.

For additional examples, see the code examples at [HTTPAPI Examples](https://github.com/vertexproject/synapse/tree/main/examples/httpapi).

<a id="http-api-authentication"></a>


## Authentication

Most Synapse HTTP APIs require an authenticated user. HTTP API endpoints requiring authentication may be accessed using either HTTP Basic authentication via the HTTP "Authorization" header, using an API Key with the "X-API-KEY" header, or as part of an authenticated session. An API key may also be provided as the HTTP Basic authentication username, in which case the password is ignored.

> [!NOTE]
> The Storm and model query endpoints (`/api/v3/storm`, `/api/v3/storm/call`, `/api/v3/storm/export`, `/api/v3/model`, `/api/v3/model/norm`), the MCP endpoint (`/api/v3/mcp`), the Cortex vault endpoints (`/api/v3/vault/*`), the user defined `/api/ext/*` endpoints, and the Cortex file endpoints (`/api/v3/axon/files/*`) accept **API Key authentication only**. Session cookies and username/password HTTP Basic authentication are not accepted for these endpoints; the API key may still be provided via the "X-API-KEY" header or as the HTTP Basic authentication username.

<a id="http-api-apikey"></a>

### API Key Support

A Cortex user can create their own API key via Storm. The following is an example of generating a user API key:

```stormdoc
storm> ($key, $info)= $lib.auth.users.byname($lib.auth.users.get().name).genApiKey('Test Key') $lib.print($key)
syn-XauBgBIUKgWJEm7VyvkmcuaGZbIl6M2nmueWjRtnYtA=
```

This API Key can then be used to make HTTP API calls. The following example shows the use of `curl` and `jq` to make a Storm call with the API key and then format the response:

```text
$ curl -k -s -H "X-API-KEY: syn-XauBgBIUKgWJEm7VyvkmcuaGZbIl6M2nmueWjRtnYtA=" \
--data '{"query": "return($lib.auth.users.get().name)"}' \
https://localhost:4443/api/v3/storm/call | jq

{
  "status": "ok",
  "result": "root"
}
```

The API key may also be supplied as the username of an HTTP Basic authentication header (the password is ignored). This is convenient for clients that only support HTTP Basic authentication, such as embedding the key in the request URL:

```text
$ curl -k -s \
--data '{"query": "return($lib.auth.users.get().name)"}' \
https://syn-XauBgBIUKgWJEm7VyvkmcuaGZbIl6M2nmueWjRtnYtA=@localhost:4443/api/v3/storm/call | jq
```

The following Python examples create a client session that sends the API key via the `X-API-KEY` header on every request. The remaining endpoint examples in this document assume a session created this way.

```python3
import aiohttp

apikey = 'syn-XauBgBIUKgWJEm7VyvkmcuaGZbIl6M2nmueWjRtnYtA='

def getApiKeySess():
    headers = {'X-API-KEY': apikey}
    return aiohttp.ClientSession(headers=headers)
```

```python3
import requests

apikey = 'syn-XauBgBIUKgWJEm7VyvkmcuaGZbIl6M2nmueWjRtnYtA='

def getApiKeySess():
    sess = requests.session()
    sess.headers.update({'X-API-KEY': apikey})
    return sess
```

### /api/v3/login

The login API endpoint may be used to create an authenticated session. To create and use an authenticated session, the HTTP client library must support cookies. This session may then be used to call other HTTP API endpoints as the authenticated user. This expects a `user` and `passwd` provided in the body of a `POST` request. The reusable session cookie is returned in a `Set-Cookie` header.

Both of the Python examples use session managers which manage the session cookie automatically.

```python3
import aiohttp

async def logInExample(ssl=False):

    async with aiohttp.ClientSession() as sess:

        info = {'user': 'visi', 'passwd': 'secret'}
        async with sess.post('https://localhost:4443/api/v3/login', json=info, ssl=ssl) as resp:
            item = await resp.json()
            if item.get('status') != 'ok':
                code = item.get('code')
                mesg = item.get('mesg')
                raise Exception(f'Login error ({code}): {mesg}')

            # we are now clear to make additional HTTP API calls using sess
```

```python3
import requests

def logInExample(ssl=False):

    sess = requests.session()

    url = 'https://localhost:4443/api/v3/login'
    info = {'user': 'visi', 'passwd': 'secret'}
    resp = sess.post(url, json=info, verify=ssl)
    item = resp.json()

    if item.get('status') != 'ok':
        code = item.get('code')
        mesg = item.get('mesg')
        raise Exception(f'Login error ({code}): {mesg}')

    # we are now clear to make additional HTTP API calls using sess
```

### /api/v3/logout

The logout API endpoint may be used to end an authenticated session. This invalidates the session, and any further requests to authenticated endpoints will fail on authentication failed errors.

Both of the Python examples use session managers which manage the session cookie automatically.

```python3
import aiohttp

def logoutExample(sess, ssl):
    url = 'https://localhost:4443/api/v3/logout'
    resp = sess.get(url, ssl=ssl)
    item = resp.json()
    if item.get('status') != 'ok':
        code = item.get('code')
        mesg = item.get('mesg')
        raise Exception(f'Logout error ({code}): {mesg}')
```

```python3
import requests

def logoutExample(sess, ssl):
    url = 'https://localhost:4443/api/v3/logout'
    resp = sess.get(url, verify=ssl)
    item = resp.json()
    if item.get('status') != 'ok':
        code = item.get('code')
        mesg = item.get('mesg')
        raise Exception(f'Logout error ({code}): {mesg}')
```

### /api/v3/active

*Method*

:   GET

:   This is an unauthenticated API that returns the leader status of Cell.

    *Returns*

    :   A dictionary with the `active` key set to True or False.

### /api/v3/auth/users

*Method*

:   GET

    *Returns*

    :   A list of dictionaries, each of which represents a user on the system.

### /api/v3/auth/roles

*Method*

:   GET

    *Returns*

    :   A list of dictionaries, each of which represents a role on the system.

### /api/v3/auth/adduser

*Method*

:   POST

:   This API endpoint allows the caller to add a user to the system.

    *Input*

    :   This API expects the following JSON body:

        ```json
        { "name": "myuser" }
        ```

    :   Any additional "user dictionary" fields (other than "iden") may be specified.

    *Returns*

    :   The newly created user dictionary.

### /api/v3/auth/addrole

*Method*

:   POST

:   This API endpoint allows the caller to add a role to the system.

    *Input*

    :   This API expects the following JSON body:

        ```json
        { "name": "myrole" }
        ```

    :   Any additional "role dictionary" fields (other than "iden") may be specified.

    *Returns*

    :   The newly created role dictionary.

### /api/v3/auth/delrole

*Method*

:   POST

:   This API endpoint allows the caller to delete a role from the system.

    *Input*

    :   This API expects the following JSON body:

        ```json
        { "name": "myrole" }
        ```

    *Returns*

    :   null

### /api/v3/auth/user/\<id\>

*Method*

:   POST

:   This API allows the caller to modify specified elements of a user dictionary.

    *Input*

    :   This API expects a JSON dictionary. The following keys are supported:

        `name`

        :   (optional) A string to rename the user.

        `email`

        :   (optional) A string to set the user's email address.

        `passwd`

        :   (optional) A string to set the user's password.

        `locked`

        :   (optional) A boolean to lock or unlock the user.

        `archived`

        :   (optional) A boolean to archive or unarchive the user.

        `rules`

        :   (optional) A list of rules to set on the user. If `gate` is also specified, the rules are applied to that auth gate rather than globally.

        `admin`

        :   (optional) A boolean to grant or revoke admin privileges. If `gate` is also specified, the admin privilege is applied to that auth gate rather than globally.

        `gate`

        :   (optional) A gate iden string. When present, `rules` and `admin` are applied to the specified auth gate rather than globally on the user.

    *Returns*

    :   The updated user dictionary.

*Method*

:   GET

:   This API allows the caller to retrieve a user dictionary.

    *Returns*

    :   A user dictionary.

### /api/v3/auth/password/\<id\>

*Method*

:   POST

:   This API allows the caller to change a user's password. The authenticated user must either be an admin or the user whose password is being changed.

    *Input*

    :   This API expects a JSON dictionary containing the key `passwd` with the new password string.

    *Returns*

    :   The updated user dictionary.

### /api/v3/auth/role/\<id\>

*Method*

:   POST

:   This API allows the caller to modify specified elements of a role dictionary.

    *Input*

    :   This API expects a JSON dictionary. The following keys are supported:

        `rules`

        :   (optional) A list of rules to set on the role. If `gate` is also specified, the rules are applied to that auth gate rather than globally.

        `gate`

        :   (optional) A gate iden string. When present, `rules` is applied to the specified auth gate rather than globally on the role.

    *Returns*

    :   The updated role dictionary.

*Method*

:   GET

:   This API allows the caller to retrieve a role dictionary.

    *Returns*

    :   A role dictionary.

### /api/v3/auth/grant

*Method*

:   POST

:   This API allows the caller to grant a role to a given user.

    *Input*

    :   This API expects the following JSON body:

        ```json
        {
            "user": "<id>",
            "role": "<id>"
        }
        ```

    *Returns*

    :   The updated user dictionary.

### /api/v3/auth/revoke

*Method*

:   POST

:   This API allows the caller to revoke a role which was previously granted to a user.

    *Input*

    :   This API expects the following JSON body:

        ```json
        {
            "user": "<id>",
            "role": "<id>"
        }
        ```

    *Returns*

    :   The updated user dictionary.

<a id="http-api-cortex"></a>


## Cortex

A Synapse Cortex implements an HTTP API for interacting with the hypergraph and data model. Some of the provided APIs are pure REST APIs for simple data model operations and single/simple node modification. However, many of the HTTP APIs provided by the Cortex are streaming APIs which deliver results as they become available.

The Cortex also implements the [Axon](glossary.md#gloss-axon) HTTP API. Permissions are checked within the Cortex, and then the request is executed on the Axon.

### /api/v3/feed

The Cortex feed API endpoint allows the caller to add nodes in bulk.

*Method*

:   POST

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "items": [ <node>, ... ],
            # and optionally...
            "view": <iden>,
        }
        ```

    :   Each `<node>` is expected to be in packed tuple form:

        ```text
        [ [<formname>, <formvalu>], {...} ]
        ```

    *Returns*

    :   The API returns `{"status": "ok", "result": null}` on success and any failures are returned using the previously mentioned REST API convention.

### /api/v3/storm

The Storm API endpoint allows the caller to execute a Storm query on the Cortex and stream back the messages generated during the Storm runtime execution. In addition to returning nodes, these messages include events for node edits, tool console output, etc. This streaming API has back-pressure, and will handle streaming millions of results as the reader consumes them. For more information about Storm APIs, including opts behavior, see [Storm API Guide](devguides/storm_api.md#dev_storm_api).

*Method*

:   GET

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "query": "a storm query here",

            # optional
            "opts": {
               ...
            }
        }
        ```

    *Returns*

    :   The API returns a series of messages generated by the Storm runtime. The response has the content type `application/jsonl`, where each message is a JSON object followed by a newline, allowing readers to consume the resulting messages as a stream.

    :   Readers should consume the response one line at a time, as the following examples do.

    *Examples*

    :   The following two examples show querying the `api/v3/storm` endpoint and receiving multiple message types.

    :   aiohttp example:

        ```python3
        import json
        import pprint

        # Assumes sess was created with the X-API-KEY header (see API Key Support)

        query = '.created $lib.print($node.repr(".created")) | limit 3'
        data = {'query': query, 'opts': {'node:opts': {'repr': True}}}
        url = 'https://localhost:4443/api/v3/storm'

        async with sess.get(url, json=data) as resp:
            async for line in resp.content:
                mesg = json.loads(line)
                pprint.pprint(mesg)
        ```

    :   requests example:

        ```python3
        import json
        import pprint
        # Assumes sess was created with the X-API-KEY header (see API Key Support)

        query = '.created $lib.print($node.repr(".created")) | limit 3'
        data = {'query': query, 'opts': {'node:opts': {'repr': True}}}
        url = 'https://localhost:4443/api/v3/storm'

        resp = sess.get(url, json=data, stream=True)
        for line in resp.iter_lines():
            mesg = json.loads(line)
            pprint.pprint(mesg)
        ```

### /api/v3/storm/call

The Storm Call API endpoint allows the caller to execute a Storm query on the Cortex and get a single return value back from the runtime. This is analogous to using the `callStorm()` Telepath API. This expects to return a value from the Storm query using the Storm `return( )` syntax. For more information about Storm APIs, including opts behavior, see [Storm API Guide](devguides/storm_api.md#dev_storm_api).

*Method*

:   GET

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "query": "a storm query here",

            # optional
            "opts": {
                ...
            }
        }
        ```

    *Returns*

    :   The API returns `{"status": "ok", "result": return_value}` on success and any failures are returned using the previously mentioned REST API convention.

    *Examples*

    :   The following two examples show querying the `api/v3/storm/call` endpoint and receiving a return value.

    :   aiohttp example:

        ```python3
        import pprint

        # Assumes sess was created with the X-API-KEY header (see API Key Support)

        query = '$valu = "world" $foo = `hello {$valu}` return ($foo)'
        data = {'query': query}
        url = 'https://localhost:4443/api/v3/storm/call'

        async with sess.get(url, json=data) as resp:
            info = await resp.json()
            pprint.pprint(info)
        ```

    :   requests example:

        ```python3
        import pprint
        # Assumes sess was created with the X-API-KEY header (see API Key Support)

        query = '$valu = "world" $foo = `hello {$valu}` return ($foo)'
        data = {'query': query}
        url = 'https://localhost:4443/api/v3/storm/call'

        resp = sess.get(url, json=data)
        info = resp.json()
        pprint.pprint(info)
        ```

### /api/v3/storm/export

The Storm export API endpoint allows the caller to execute a Storm query on the Cortex and export the resulting nodes in msgpack format such that they can be directly ingested with the `syn.nodes` feed function.

*Method*

:   GET

    *Input*

    :   See /api/v3/storm for expected JSON body input.

    *Returns*

    :   The API returns the resulting nodes from the input Storm query. This API yields nodes after an initial complete lift in order to limit exported edges.

    :   Each exported node will be in msgpack format.

    :   There is no Content-Length header returned, since the API cannot predict the volume of data a given query may produce.

### /api/v3/model

*Method*

:   GET

:   This API allows the caller to retrieve the current Cortex data model.

    *Input*

    :   The API takes no input.

    *Returns*

    :   The API returns the model in a dictionary, including the types, forms and tagprops. Secondary property information is also included for each form:

        ```text
        {
            "types": {
                ...  # dictionary of type definitions
            },
            "forms": {
                ...  # dictionary of form definitions, including secondary properties
            },
            "tagprops": {
                ...  # dictionary of tag property definitions
            }
        }
        ```

### /api/v3/model/norm

*Method*

:   GET, POST

:   This API allows the caller to normalize a value based on the Cortex data model. This may be called via a GET or POST requests.

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "prop": "prop:name:here",
            "value": <value>,
        }
        ```

    *Returns*

    :   The API returns the normalized value as well as any parsed subfields or type specific info:

        ```text
        {
            "norm": <value>,
            "info": {
                "subs": {},
                ...
            }
        }
        ```

### /api/v3/storm/vars/get

*Method*

:   GET

:   This API allows the caller to retrieve a storm global variable.

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "name": "varnamehere",
            "default": null,
        }
        ```

    *Returns*

    :   The API returns the global variable value or the specified default using the REST API convention described earlier.

### /api/v3/storm/vars/set

*Method*

:   POST

:   This API allows the caller to set a storm global variable.

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "name": "varnamehere",
            "value": <value>,
        }
        ```

    *Returns*

    :   The API returns <span class="title-ref">true</span> using the REST API convention described earlier.

### /api/v3/storm/vars/pop

*Method*

:   POST

:   This API allows the caller to pop/delete a storm global variable.

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "name": "varnamehere",
            "default": <value>,
        }
        ```

    *Returns*

    :   The API returns the current value of the variable or default using the REST API convention described earlier.

### /api/v3/vault/list

The `/api/v3/vault/*` APIs accept API key authentication only, and enforce the vault permissions described in [Vaults](userguides/storm_adv_vaults.md#storm-vaults-perms). A caller without the required permission receives an `AuthDeny` error with a 403 status code, and an invalid request body receives a `SchemaViolation` or `BadArg` error with a 400 status code.

*Method*

:   GET

:   This API allows the caller to list the vaults they have `read` permission on. The `secrets` of a vault are only included if the caller has `edit` permission on it.

    *Input*

    :   The API takes no input.

    *Returns*

    :   The API returns a list of vault definitions using the REST API convention described earlier.

### /api/v3/vault/get

*Method*

:   GET, POST

:   This API allows the caller to get a vault by iden, name, or type. It requires `read` permission on the vault, and the `secrets` of the vault are only included if the caller has `edit` permission on it.

    *Input*

    :   The API expects a JSON body with exactly one of `iden`, `name`, or `type`. The optional `scope` (`user`, `role`, or `global`) may only be used with `type`; if it is omitted, the `user`, `role`, and `global` scopes of the caller are searched in that order:

        ```text
        {
            "iden": "<iden>",
            "name": "<name>",
            "type": "<type>",
            "scope": "<scope>",
        }
        ```

    *Returns*

    :   The API returns the vault definition using the REST API convention described earlier. A missing vault returns a `NoSuchIden` or `NoSuchName` error with a 404 status code.

### /api/v3/vault/add

*Method*

:   POST

:   This API allows the caller to add a vault. A user who is not an admin may only add unscoped vaults, and `user` vaults which they own.

    *Input*

    :   The API expects the following JSON body. The `scope` may be `user`, `role`, `global`, or `null` for an unscoped vault. The `owner` is the iden of the user or role which owns the vault, and may only be `null` for a `global` vault:

        ```text
        {
            "name": "<name>",
            "type": "<type>",
            "scope": "<scope>",
            "owner": "<iden>",
            "secrets": { ... },
            "configs": { ... },
        }
        ```

    *Returns*

    :   The API returns the new vault definition using the REST API convention described earlier. The `secrets` of the new vault are only included if the caller has `edit` permission on it. A vault with the same name, or the same type, scope, and owner, returns a `DupName` error with a 409 status code.

### /api/v3/vault/mod

*Method*

:   POST

:   This API allows the caller to replace a vault with a full vault definition. Changing the `name`, `secrets`, or `configs` requires `edit` permission on the vault, and changing the `permissions` requires `admin` permission on it. The `type`, `scope`, and `owner` of a vault cannot be changed.

    *Input*

    :   The API expects a full vault definition, such as one returned by `/api/v3/vault/get` to a user with `edit` permission:

        ```text
        {
            "iden": "<iden>",
            "name": "<name>",
            "type": "<type>",
            "scope": "<scope>",
            "owner": "<iden>",
            "permissions": { ... },
            "secrets": { ... },
            "configs": { ... },
        }
        ```

    *Returns*

    :   The API returns the updated vault definition using the REST API convention described earlier. A missing vault returns a `NoSuchIden` error with a 404 status code. Permission levels must be between 0 and 3. A user or role that is added to or changed in the `permissions` must exist, or the API returns a `NoSuchUser` or `NoSuchRole` error with a 404 status code.

### /api/v3/vault/del

*Method*

:   POST

:   This API allows the caller to delete a vault. It requires `admin` permission on the vault.

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "iden": "<iden>",
        }
        ```

    *Returns*

    :   The API returns `null` using the REST API convention described earlier, including when the vault does not exist.

### /api/v3/core/info

*Method*

:   GET

:   This API allows the caller to retrieve the current Cortex version, data model definitions, and Storm information.

    *Input*

    :   The API takes no input.

    *Returns*

    :   The API returns the model in a dictionary, including the types, forms and tagprops. Secondary property information is also included for each form:

        ```text
        {
            "version": [ <major>, <minor>, <patch> ], # Version tuple 
            "modeldict": {
                ...  # dictionary of model definitions
            },
            "stormdocs": {
                "libraries": [
                    ... # list of information about Storm libraries.
                ],
                "types": [
                    ... # list of information about Storm types.
                ]
            }
        }
        ```

### /api/v3/mcp

This endpoint implements a [Model Context Protocol](https://modelcontextprotocol.io/) (MCP) server over the MCP Streamable HTTP transport, using JSON-RPC 2.0 messages. It exposes the Cortex to MCP clients (such as LLM agents) as a set of tools and resources for running, validating and linting Storm queries, browsing the Synapse data model, and managing views.

The server provides the following tools:

- `storm`, `storm_continue`, `storm_cancel` - Run a Storm query and page through its messages.
- `call_storm` - Run a Storm query and return the value of its `return()` statement.
- `storm_validate`, `storm_lint` - Check the syntax of a Storm query, or lint it against the data model, without running it.
- `model_find` - Search the data model for types, forms, properties and interfaces by name or doc.
- `view_list`, `view_get`, `view_fork`, `view_del`, `view_merge` - List views, get the user's default view, and fork, delete and merge views.
- `get_service_info` - Return metadata about the Cortex.

It also provides the following resources: `syn://model` (the data model), `syn://model/form/{name}` (a single form definition, with completion of form names), `syn://stormdocs` (Storm library, type and command documentation), `syn://storm/grammar` (the Storm grammar), `skill://storm/SKILL.md` (a skill describing the Storm syntax), and `syn://cellinfo` (metadata about the Cortex).

The endpoint accepts **API Key authentication only**, provided via the "X-API-KEY" header or as the HTTP Basic authentication username (see [API Key Support](#http-api-apikey)). Session cookies and username/password HTTP Basic authentication are not accepted. Tools run as the authenticated user, with that user's permissions and default view.

*Method*

:   POST

:   This API sends an MCP message to the server. An MCP client first sends an `initialize` request. The response carries an `Mcp-Session-Id` header, which the client must send on every later request, starting with the `notifications/initialized` notification. A request without the header is rejected with `400 Bad Request`, and a request with an unknown or expired session is rejected with `404 Not Found`. A session is bound to the user who created it and expires after an hour without requests.

    *Input*

    :   The API expects a single JSON-RPC 2.0 message; batches are not supported.

    :   The server supports MCP protocol versions `2025-06-18` (the default) and `2025-03-26`. A client may send an `MCP-Protocol-Version` header; an unsupported version is rejected with `400 Bad Request`.

    *Returns*

    :   A request receives a single JSON-RPC 2.0 response with the content type `application/json`, and a notification receives an empty `202 Accepted` response. The server does not stream responses as Server-Sent Events.

    :   The `storm` tool returns the messages of a query in pages. When its result has a non-null `cursor`, the client calls `storm_continue` with the cursor until it is null, or `storm_cancel` to release the query.

*Method*

:   GET

:   The server does not offer a server-initiated event stream, so this returns `405 Method Not Allowed`.

*Method*

:   DELETE

:   This API ends the session named by the `Mcp-Session-Id` header and releases any Storm queries it still holds open. It returns `200 OK`, or `404 Not Found` for an unknown or expired session.

A user can generate an API key for an MCP client with Storm. The secret key is only shown once:

```stormdoc
storm> ($key, $info) = $lib.auth.users.get().genApiKey(mcp) $lib.print($key)
syn-XauBgBIUKgWJEm7VyvkmcuaGZbIl6M2nmueWjRtnYtA=
```

An API key may also be generated with the `synapse.tools.service.apikey` tool. Its `--url` option defaults to `cell:///vertex/storage`, so by default it is run inside the Cortex container:

```text
$ python -m synapse.tools.service.apikey add mcp
Successfully added API key with name=mcp.
Iden: 2e08ec00f252a1f3ffedbec1eb30de37
  API Key: syn-XauBgBIUKgWJEm7VyvkmcuaGZbIl6M2nmueWjRtnYtA=
  Name: mcp
  Created: 2026-10-29T11:53:21.434536Z
  Updated: 2026-10-29T11:53:21.434536Z
```

The `--username` option adds a key for another user, which requires the `auth.user.set.apikey` permission:

```text
$ python -m synapse.tools.service.apikey add --username visi mcp
```

The endpoint may be registered with an MCP client such as Claude Code using the `claude mcp add` command, with the `--header` option supplying the API key:

```text
claude mcp add --transport http synapse \
    https://cortex.intel-sharing.vertex.link/api/v3/mcp \
    --header "X-API-KEY: syn-XauBgBIUKgWJEm7VyvkmcuaGZbIl6M2nmueWjRtnYtA="
```

For an MCP client which only supports HTTP Basic authentication, the API key may be given as the username instead, with any password.

### /api/ext/\*

This API endpoint is used as the Base URL for Extended HTTP API endpoints which are user defined. See [Extended HTTP API](devopsguide.md#devops-svc-cortex-ext-http) for additional information about this endpoint.

## AHA

A Synapse AHA service implements an HTTP API for assisting with devops.

### /api/v3/aha/provision/service

*Method*

:   POST

:   This API allows the caller to generate an AHA provisioning URL.

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "name": " ... name of the service being provisioned",
            "provinfo": {
                "dmon:port": # optional integer, default Telepath listening port.
                "https:port": # optional integer, default HTTPS listening port.
                "conf": {
                    ... # optional, default service configuration values.
                }
            }
        }
        ```

    *Returns*

    :   The API returns the following provisioning information. The data is returned using the REST API convention described earlier:

        ```text
        {
            "url": "< the AHA provisioning URL >",
        }
        ```

### /api/v3/aha/services

*Method*

:   GET

:   This API allows the caller to get a list of all the registered services.

    *Input*

    :   The API accepts the following **optional** JSON body:

        ```text
        {
            "network": " ... name of the aha network to list",
        }
        ```

    *Returns*

    :   The API returns the following provisioning information. The data is returned using the REST API convention described earlier:

        ```text
        [
            {
                "name": "< the full service name >",
                "info": {
                    "run": "< runtime service identifier >",
                    "iden": "< persistent service identifier >",
                    "urlinfo": {
                        "scheme": "< listening scheme >",
                        "port": listening port,
                        "path": "< listening path >",
                        "host": "< listening IP address >"
                    },
                    "ready": < boolean indicating the service is either an active leader or in the realtime change event window >,
                    "online": < runtime aha identifier if the service is connected >
                }
            },
            ...
        ]
        ```

### /api/v3/aha/certs/revoke

*Method*

:   POST

:   This API allows an admin user to permanently revoke a TLS certificate. Services registered with AHA refuse Telepath links which use a revoked certificate.

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "certhash": "< lowercase hex SHA256 hash of the certificate DER bytes >",
            "reason": "< optional reason the certificate is being revoked >"
        }
        ```

        The `reason` may be at most 1024 characters.

    *Returns*

    :   The API returns the revoked certificate record, or `null` if the certificate was already revoked. The data is returned using the REST API convention described earlier:

        ```text
        {
            "certhash": "< lowercase hex SHA256 hash of the certificate DER bytes >",
            "time": < epoch time the certificate was revoked >,
            "user": "< iden of the user who revoked the certificate >",
            "reason": "< reason the certificate was revoked or null >",
            "offs": < AHA Nexus offset of the revocation >
        }
        ```

### /api/v3/aha/certs/revoked

*Method*

:   GET

:   This API allows an admin user to list the revoked TLS certificates.

    *Returns*

    :   The API returns a list of revoked certificate records, as described for `/api/v3/aha/certs/revoke`. The data is returned using the REST API convention described earlier.

## Axon

A Synapse Axon implements an HTTP API for uploading and downloading files. The HTTP APIs use HTTP chunked encoding for handling large files.

### /api/v3/axon/files/del

This API allows the caller to delete multiple files from the Axon by the SHA-256.

*Method*

:   POST

    *Input*

    :   The API expects the following JSON body:

        ```text
        {
            "sha256s": [<sha256>, ...],
        }
        ```

    *Returns*

    :   The API returns an array of SHA-256 and boolean values representing whether each was found in the Axon and deleted. The array is returned using the REST API convention described earlier.

### /api/v3/axon/files/put

This API allows the caller to upload and save a file to the Axon. This may be called via a PUT or POST request.

*Method*

:   PUT, POST

    *Input*

    :   The API expects a stream of byte chunks.

    *Returns*

    :   On successful upload, or if the file already existed, the API returns information about the file:

        ```text
        {
          "md5": "<the md5sum value of the uploaded bytes>",
          "sha1": "<the sha1 value of the uploaded bytes>",
          "sha256": "<the sha256 value of the uploaded bytes>",
          "sha512": "<the sha512 value of the uploaded bytes>",
          "size": <the size of the uploaded bytes>
        }
        ```

### /api/v3/axon/files/has/sha256/\<SHA-256\>

This API allows the caller to check if a file exists in the Axon as identified by the SHA-256.

*Method*

:   GET

    *Returns*

    :   True if the file exists; False if the file does not exist.

### /api/v3/axon/files/by/sha256/\<SHA-256\>

This API allows the caller to retrieve or remove a file from the Axon as identified by the SHA-256. If the file does not exist a 404 will be returned.

*Method*

:   GET

    *Returns*

    :   If the file exists a stream of byte chunks will be returned to the caller. A `Range` header with a single `bytes` value can be provided to get a subset of a file.

*Method*

:   HEAD

    *Returns*

    :   If the file exists, the `Content-Length` header will be set for the size of the file. If a `Range` header with a single `bytes` value is provided, the `Content-Length` header will describe the size of the range, and the `Content-Range` header will also be set to describe the range of the requested bytes.

*Method*

:   DELETE

    *Returns*

    :   Boolean via the REST API convention described earlier. If the file is not found an error is returned.
